# ruff: noqa: BLE001, S110
"""Безопасный импортёр пакетов SIGame (.siq v4/v5).

Пакет — ZIP-архив с ``content.xml`` и медиа в ``Images``/``Audio``/
``Video``/``Html`` (v5) плюс ``Texts/authors.xml`` и
``Texts/sources.xml`` (v4). Импортёр только читает архив и извлекает
локальные файлы в staging-каталог; внешние URL не скачиваются.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import unicodedata
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

import defusedxml.ElementTree as ET  # type: ignore
from PIL import Image

# Лимиты защищают от ZIP Slip, ZIP bomb, XXE и гигантских пакетов.
MAX_ZIP_BYTES = int(os.getenv("QUIZ_SIQ_MAX_ZIP_BYTES", str(200 * 1024 * 1024)))
MAX_ZIP_ENTRIES = int(os.getenv("QUIZ_SIQ_MAX_ENTRIES", "5000"))
MAX_TOTAL_UNCOMPRESSED = int(os.getenv("QUIZ_SIQ_MAX_UNCOMPRESSED", str(1024 * 1024 * 1024)))
MAX_FILE_BYTES = int(os.getenv("QUIZ_SIQ_MAX_FILE_BYTES", str(150 * 1024 * 1024)))
MAX_XML_BYTES = int(os.getenv("QUIZ_SIQ_MAX_XML_BYTES", str(20 * 1024 * 1024)))
MAX_QUESTIONS = int(os.getenv("QUIZ_SIQ_MAX_QUESTIONS", "5000"))

_ALLOWED_MEDIA_EXT = {
    ".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".gif", ".webp", ".bmp",
    ".svg",
    ".mp3", ".mpeg", ".ogg", ".opus", ".wav", ".m4a", ".flac",
    ".mp4", ".webm", ".mov", ".mkv", ".wmv", ".m4v", ".3gp",
    ".html", ".htm",
}
_MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".jpe": "image/jpeg", ".jfif": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".mp3": "audio/mpeg", ".mpeg": "audio/mpeg",
    ".ogg": "audio/ogg", ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4", ".flac": "audio/flac",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".wmv": "video/x-ms-wmv",
    ".m4v": "video/mp4", ".3gp": "video/3gpp",
    ".html": "text/html", ".htm": "text/html",
}
# Типы вопросов, которые Quiz Time умеет безопасно показывать в Discord.
# Всё сложное/интерактивное помечаем unsupported и исключаем из пула.
_SUPPORTED_TYPES = {
    "text", "common", "chipped", "answer", "picture", "voice", "music",
    "video", "combination", "secret", "sport", "sport2", "sport3",
    "marker", "markup", "layout", "onebyone", "onebyone2", "cards",
}
_UNSAFE_TYPE_TOKENS = {
    "button", "click", "table", "slot", "drag", "hotspot", "form",
    "order", "matching", "editor", "choice", "field", "keyboard",
    "sequence", "game", "arcade", "command", "external",
}


class SiqImportError(Exception):
    """Ошибка импорта пакета (пользовательский/валидационный отказ)."""


@dataclass
class SiqMedia:
    kind: str  # image | audio | video | html
    original_name: str
    archive_name: str
    relative_path: str
    mime: str
    size: int
    sha256: str
    is_ref: bool = True
    external_url: str | None = None
    phash: str | None = None


@dataclass
class SiqQuestion:
    ordinal: int
    round_name: str
    theme_name: str
    question_type: str
    text: str
    right_answers: list[str]
    wrong_answers: list[str]
    cost: int | None
    comments: str
    showman_comments: str
    sources: list[dict[str, Any]]
    media: list[SiqMedia] = field(default_factory=list)
    raw_xml: str = ""
    fingerprint: str = ""
    status: str = "active"  # active | excluded | archived
    exclude_reason: str | None = None
    image_phash: str | None = None


@dataclass
class SiqPack:
    name: str
    version: int
    package_id: str
    language: str
    difficulty: int | None
    publisher: str
    restriction: str
    date: str
    authors: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    comments: str
    tags: list[str]
    questions: list[SiqQuestion]
    media_files: dict[str, bytes]  # relative_path -> bytes
    zip_sha256: str
    zip_size: int
    warnings: list[str] = field(default_factory=list)


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFC", value)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _strip_xml_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _iter(elem: Any) -> Iterable[Any]:
    yield elem
    for child in list(elem):
        yield from _iter(child)


def _children_named(elem: Any, name: str) -> list[Any]:
    return [c for c in list(elem) if _strip_xml_name(c.tag) == name]


def _first_named(elem: Any, name: str) -> Any | None:
    for c in list(elem):
        if _strip_xml_name(c.tag) == name:
            return c
    return None


def _all_named(elem: Any, name: str) -> list[Any]:
    return [e for e in _iter(elem) if _strip_xml_name(e.tag) == name]


def _text_of(elem: Any) -> str:
    parts: list[str] = []
    if elem.text:
        parts.append(elem.text)
    for child in list(elem):
        parts.append(_text_of(child))
        if child.tail:
            parts.append(child.tail)
    return _clean_text("".join(parts))


def _attr(elem: Any, name: str, default: str = "") -> str:
    for k, v in elem.attrib.items():
        if _strip_xml_name(k) == name:
            return str(v)
    return default


def _safe_join(root: Path, rel: str) -> Path | None:
    """Защита от ZIP Slip: путь должен остаться внутри root."""
    try:
        rel_norm = unquote(rel).replace("\\", "/")
        p = PurePosixPath(rel_norm)
        if p.is_absolute() or ".." in p.parts or not rel_norm:
            return None
        target = (root / Path(*p.parts)).resolve()
        root_resolved = root.resolve()
        if root_resolved not in target.parents and target != root_resolved:
            return None
        return target
    except Exception:
        return None


def _media_kind(name: str, atom_type: str = "") -> str:
    ext = Path(name).suffix.lower()
    t = atom_type.lower()
    if ext in {".html", ".htm"} or t == "html":
        return "html"
    if t in {"voice", "audio", "music"} or ext in {".mp3", ".ogg", ".wav", ".m4a", ".flac"}:
        return "audio"
    if t in {"video"} or ext in {".mp4", ".webm", ".mov", ".mkv"}:
        return "video"
    return "image"


def _phash_image(data: bytes) -> str | None:
    """Простой perceptual hash (average hash 8x8) для изображений."""
    try:
        img = Image.open(io.BytesIO(data)).convert("L").resize((8, 8))
        pixels = list(img.getdata())
        avg = sum(pixels) / len(pixels)
        bits = "".join("1" if p >= avg else "0" for p in pixels)
        return format(int(bits, 2), "016x")
    except Exception:
        return None


def _is_valid_image(data: bytes) -> bool:
    """Проверка, что blob — реально открываемое изображение (Pillow)."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        return True
    except Exception:
        return False


def _norm_answer(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("ё", "е")
    s = re.sub(r"[^0-9a-zа-я]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _fingerprint(question: str, answers: Iterable[str]) -> str:
    payload = _norm_answer(question) + "|" + "|".join(sorted(_norm_answer(a) for a in answers))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _classify_question(qtype: str) -> str | None:
    t = (qtype or "text").strip().lower()
    if not t:
        t = "text"
    if any(tok in t for tok in _UNSAFE_TYPE_TOKENS):
        return f"unsupported_type:{t}"
    if t in _SUPPORTED_TYPES or t.startswith("text") or "answer" in t:
        return None
    # Неизвестные кастомные типы не публикуем: механика может быть несовместима.
    return f"unsupported_type:{t}"


def _parse_answers(elem: Any) -> tuple[list[str], list[str]]:
    right: list[str] = []
    wrong: list[str] = []
    for child in list(elem):
        name = _strip_xml_name(child.tag)
        if name == "right":
            for ans in _all_named(child, "answer"):
                txt = _text_of(ans)
                if txt:
                    right.append(txt)
            if not right:
                txt = _text_of(child)
                if txt:
                    right.append(txt)
        elif name == "wrong":
            for ans in _all_named(child, "answer"):
                txt = _text_of(ans)
                if txt:
                    wrong.append(txt)
            if not wrong:
                txt = _text_of(child)
                if txt:
                    wrong.append(txt)
    # Дедупликация с сохранением порядка.
    def dedup(xs: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for x in xs:
            n = _norm_answer(x)
            if n and n not in seen:
                seen.add(n)
                out.append(_clean_text(x))
        return out
    return dedup(right), dedup(wrong)


def _ancestors(elem: Any, parent_map: dict[Any, Any]) -> list[Any]:
    out: list[Any] = []
    cur = parent_map.get(elem)
    while cur is not None:
        out.append(cur)
        cur = parent_map.get(cur)
    return out


def _parse_info(elem: Any, ancestors: Iterable[Any] | None = None) -> dict[str, Any]:
    """authors/sources/comments/showmanComments с наследованием по предкам."""
    authors: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    comments_parts: list[str] = []
    showman_parts: list[str] = []
    chain = [elem, *(ancestors or [])]
    for node in chain:
        info = _first_named(node, "info")
        if info is None:
            continue
        for author in _all_named(info, "author"):
            txt = _text_of(author)
            if txt and not any(_text_of(a) == txt for a in authors):
                authors.append({"raw": txt})
        for source in _all_named(info, "source"):
            txt = _text_of(source)
            if txt and not any(_text_of(s) == txt for s in sources):
                sources.append({"raw": txt})
        for tag, acc in (("comments", comments_parts), ("showmancomments", showman_parts)):
            for c in _all_named(info, tag):
                txt = _text_of(c)
                if txt:
                    acc.append(txt)
    return {
        "authors": authors,
        "sources": sources,
        "comments": _clean_text("\n".join(comments_parts)),
        "showman_comments": _clean_text("\n".join(showman_parts)),
    }


def _question_text_v5(q: Any) -> tuple[str, list[SiqMedia], int | None]:
    texts: list[str] = []
    media: list[SiqMedia] = []
    cost = None
    for param in _all_named(q, "param"):
        pname = _attr(param, "name").lower()
        ptype = _attr(param, "type", "simple").lower()
        if pname == "cost" or pname.endswith("cost"):
            try:
                cost = int(_text_of(param) or 0)
            except Exception:
                cost = None
        if pname != "question" or ptype != "content":
            continue
        for item in _all_named(param, "item"):
            itype = _attr(item, "type", "text").lower()
            value = _attr(item, "value") or _text_of(item)
            if itype == "text":
                if value:
                    texts.append(value)
            elif itype in {"image", "audio", "video", "html"}:
                media.append(SiqMedia(
                    kind=itype if itype != "html" else "html",
                    original_name=Path(value).name if value else "",
                    archive_name="",
                    relative_path="",
                    mime=_MIME_BY_EXT.get(Path(value).suffix.lower(), "application/octet-stream"),
                    size=0,
                    sha256="",
                    is_ref=_attr(item, "isref").lower() == "true" or value.startswith("@"),
                    external_url=None if value.startswith("@") else value,
                ))
    return _clean_text("\n".join(texts)), media, cost


def _question_text_v4(q: Any) -> tuple[str, list[SiqMedia], int | None]:
    texts: list[str] = []
    media: list[SiqMedia] = []
    cost = None
    scenario = _first_named(q, "scenario")
    if scenario is not None:
        for atom in _all_named(scenario, "atom"):
            atype = _attr(atom, "type", "text").lower()
            value = _attr(atom, "value") or _text_of(atom)
            if atype == "marker":
                continue
            if atype in {"image", "voice", "audio", "video", "html"}:
                media.append(SiqMedia(
                    kind="audio" if atype == "voice" else atype,
                    original_name=Path(value).name if value else "",
                    archive_name="",
                    relative_path="",
                    mime=_MIME_BY_EXT.get(Path(value).suffix.lower(), "application/octet-stream"),
                    size=0,
                    sha256="",
                    is_ref=value.startswith("@"),
                    external_url=None if value.startswith("@") else value,
                ))
            elif value:
                texts.append(value)
    for param in _all_named(q, "param"):
        if _attr(param, "name").lower().endswith("cost"):
            try:
                cost = int(_text_of(param) or 0)
            except Exception:
                pass
    return _clean_text("\n".join(texts)), media, cost


def _resolve_media_ref(value: str) -> str | None:
    """Внутренняя ссылка @file -> путь внутри архива."""
    if not value:
        return None
    v = value.removeprefix("@")
    v = unquote(v).replace("\\", "/").lstrip("/")
    if not v or v.startswith("..") or "://" in v:
        return None
    return v


def _find_archive_file(zf: zipfile.ZipFile, ref: str) -> str | None:
    """Найти файл по ref без учёта регистра/префиксов Images|Audio|Video|Html.

    Имена внутри ZIP могут быть URL-encoded (%D0%BC...) — сравниваем
    обе формы: сырую и unquoted.
    """
    candidates = {ref.lower()}
    base = Path(ref).name.lower()
    candidates.add(base)
    for folder in ("Images", "Audio", "Video", "Html", "images", "audio", "video", "html"):
        candidates.add(f"{folder}/{base}")
        candidates.add(f"{folder}/{Path(ref).name}")
    names: dict[str, str] = {}
    for n in zf.namelist():
        key = n.replace("\\", "/")
        names.setdefault(key.lower(), n)
        names.setdefault(unquote(key).lower(), n)
    for cand in candidates:
        cand = unquote(cand).replace("\\", "/")
        hit = names.get(cand.lower())
        if hit is not None:
            return hit
    return None


def _collect_safe_entries(
        zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Проверки entries: пути, дубликаты, шифрование, размеры, bomb."""
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise SiqImportError("too_many_entries")
    total = 0
    safe: dict[str, zipfile.ZipInfo] = {}
    seen_lower: set[str] = set()
    for info in infos:
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in PurePosixPath(name).parts:
            raise SiqImportError("unsafe_path")
        lower = name.lower()
        if lower in seen_lower or name in safe:
            raise SiqImportError("duplicate_entry")
        if info.flag_bits & 0x1:
            raise SiqImportError("encrypted_entry")
        if info.file_size > MAX_FILE_BYTES:
            raise SiqImportError("file_too_large")
        # Подозрение на ZIP bomb: огромная распаковка при крошечном deflate.
        if (info.file_size > 1024 * 1024 and info.compress_size
                and info.file_size / max(1, info.compress_size) > 200):
            raise SiqImportError("zip_bomb_suspect")
        total += info.file_size
        if total > MAX_TOTAL_UNCOMPRESSED:
            raise SiqImportError("uncompressed_too_large")
        seen_lower.add(lower)
        safe[name] = info
    return safe


def _validate_zip(data: bytes) -> tuple[zipfile.ZipFile, dict[str, zipfile.ZipInfo]]:
    if not data:
        raise SiqImportError("empty_file")
    if len(data) > MAX_ZIP_BYTES:
        raise SiqImportError("zip_too_large")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise SiqImportError("bad_zip") from e
    try:
        return zf, _collect_safe_entries(zf)
    except Exception:
        zf.close()
        raise


def _read_xml(zf: zipfile.ZipFile, name: str) -> Any | None:
    try:
        raw = zf.read(name)
    except KeyError:
        return None
    if len(raw) > MAX_XML_BYTES:
        raise SiqImportError("xml_too_large")
    # defusedxml запрещает DTD/XXE; дополнительно отсекаем DOCTYPE вручную.
    head = raw[:2048].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise SiqImportError("unsafe_xml")
    try:
        return ET.fromstring(raw)
    except Exception as e:
        raise SiqImportError("bad_xml") from e


def _global_authors_v4(zf: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    root = _read_xml(zf, "Texts/authors.xml") or _read_xml(zf, "texts/authors.xml")
    if root is None:
        return out
    for a in _all_named(root, "author"):
        aid = _attr(a, "id")
        if aid:
            out[aid] = {k: _text_of(_first_named(a, k) or a) for k in ("name", "secondname", "surname", "country", "city")}
            out[aid]["id"] = aid
    return out


def _global_sources_v4(zf: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    root = _read_xml(zf, "Texts/sources.xml") or _read_xml(zf, "texts/sources.xml")
    if root is None:
        return out
    for s in _all_named(root, "source"):
        sid = _attr(s, "id")
        if sid:
            out[sid] = {k: _text_of(_first_named(s, k) or s) for k in ("author", "title", "year", "publish", "city")}
            out[sid]["id"] = sid
    return out


def _resolve_linked_entries(entries: list[dict[str, Any]], global_map: dict[str, dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in entries:
        raw = str(e.get("raw") or "").strip()
        if raw.startswith("@"):
            ref = raw[1:].split("#", 1)[0]
            spec = raw.split("#", 1)[1] if "#" in raw else ""
            linked = global_map.get(ref)
            if linked:
                item = dict(linked)
                item["ref"] = ref
                if spec:
                    item["spec"] = spec
                out.append(item)
            else:
                out.append({"raw": raw, "unresolved": True})
        else:
            out.append({"raw": raw})
    return out


def import_siq(data: bytes, *, extract_media: bool = True) -> SiqPack:
    """Импортировать .siq bytes в SiqPack. Media bytes складываются в
    ``pack.media_files`` только для локальных ref-файлов."""
    zf, safe = _validate_zip(data)
    try:
        return _import_zip(
            zf, safe,
            zip_sha256=hashlib.sha256(data).hexdigest(),
            zip_size=len(data),
            extract_media=extract_media)
    finally:
        zf.close()


def import_siq_file(
    zip_path: str | Path, *, media_dir: str | Path | None = None,
    progress_cb: Any = None, max_archive_bytes: int | None = None,
    zip_sha256: str | None = None,
) -> SiqPack:
    """Импортировать .siq с диска без загрузки архива в RAM.

    ``media_dir`` — каталог на volume, куда потоково пишутся медиа
    (не-image файлы пишутся чанками; images читаются целиком для
    валидации Pillow/phash — они ограничены MAX_FILE_BYTES).
    """
    p = Path(zip_path)
    try:
        size = p.stat().st_size
    except OSError as e:
        raise SiqImportError("unreadable_file") from e
    limit = (max_archive_bytes
             or int(os.getenv("QUIZ_SIQ_MAX_ARCHIVE_BYTES",
                              str(500 * 1024 * 1024))))
    if size == 0:
        raise SiqImportError("empty_file")
    if size > limit:
        raise SiqImportError("zip_too_large")
    if zip_sha256 is None:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        zip_sha256 = h.hexdigest()
    try:
        zf = zipfile.ZipFile(p)
    except zipfile.BadZipFile as e:
        raise SiqImportError("bad_zip") from e
    try:
        safe = _collect_safe_entries(zf)
    except Exception:
        zf.close()
        raise
    try:
        return _import_zip(
            zf, safe, zip_sha256=zip_sha256, zip_size=size,
            extract_media=media_dir is None, media_dir=media_dir,
            progress_cb=progress_cb)
    finally:
        zf.close()


def _import_zip(
    zf: zipfile.ZipFile, safe: dict[str, zipfile.ZipInfo], *,
    zip_sha256: str, zip_size: int,
    extract_media: bool = True,
    media_dir: str | Path | None = None,
    progress_cb: Any = None,
) -> SiqPack:
    """Парсинг content.xml и извлечение медиа из открытого ZipFile."""
    try:
        content_name = None
        for cand in ("content.xml", "Content.xml", "CONTENT.XML"):
            if cand in safe:
                content_name = cand
                break
        if content_name is None:
            for name in safe:
                if PurePosixPath(name).name.lower() == "content.xml":
                    content_name = name
                    break
        if content_name is None:
            raise SiqImportError("missing_content_xml")
        root = _read_xml(zf, content_name)
        if root is None:
            raise SiqImportError("missing_content_xml")
        version = int(_attr(root, "version", "4") or 4)
        if version not in (4, 5):
            raise SiqImportError(f"unsupported_version:{version}")

        package = root if _strip_xml_name(root.tag) == "package" else _first_named(root, "package")
        if package is None:
            raise SiqImportError("missing_package")

        global_authors = _global_authors_v4(zf) if version == 4 else {}
        global_sources = _global_sources_v4(zf) if version == 4 else {}

        # v5 global authors/sources внутри package/global.
        if version == 5:
            glob = _first_named(package, "global")
            if glob is not None:
                for a in _all_named(glob, "author"):
                    aid = _attr(a, "id")
                    if aid:
                        global_authors[aid] = {k: _text_of(_first_named(a, k) or a) for k in ("name", "surname", "country", "city")}
                        global_authors[aid]["id"] = aid
                for s in _all_named(glob, "source"):
                    sid = _attr(s, "id")
                    if sid:
                        global_sources[sid] = {k: _text_of(_first_named(s, k) or s) for k in ("author", "title", "year", "publish", "city")}
                        global_sources[sid]["id"] = sid

        parent_map: dict[Any, Any] = {
            child: parent for parent in root.iter() for child in list(parent)
        }
        pack_info = _parse_info(package, [])
        pack = SiqPack(
            name=_attr(package, "name") or _attr(package, "id") or "siq-pack",
            version=version,
            package_id=_attr(package, "id"),
            language=_attr(package, "language"),
            difficulty=int(_attr(package, "difficulty") or 0) or None,
            publisher=_attr(package, "publisher"),
            restriction=_attr(package, "restriction"),
            date=_attr(package, "date"),
            authors=_resolve_linked_entries(pack_info["authors"], global_authors, "author"),
            sources=_resolve_linked_entries(pack_info["sources"], global_sources, "source"),
            comments=pack_info["comments"],
            tags=[_text_of(t) for t in _all_named(package, "tag") if _text_of(t)],
            questions=[],
            media_files={},
            zip_sha256=zip_sha256,
            zip_size=zip_size,
        )

        # Собираем иерархию имён для контекста вопроса.
        questions: list[tuple[Any, str, str]] = []

        def walk(elem: Any, round_name: str, theme_name: str) -> None:
            name = _strip_xml_name(elem.tag)
            if name == "round":
                rname = _attr(elem, "name") or _first_named(elem, "name") is not None and _text_of(_first_named(elem, "name")) or round_name
                for child in list(elem):
                    walk(child, rname, theme_name)
                return
            if name == "theme":
                tname = _attr(elem, "name") or (_text_of(_first_named(elem, "name")) if _first_named(elem, "name") is not None else theme_name)
                for child in list(elem):
                    walk(child, round_name, tname)
                return
            if name == "question":
                questions.append((elem, round_name, theme_name))
                return
            # Пропускаем info/tags/global — они не содержат вопросов.
            if name in {"info", "tags", "tag", "global", "params", "right", "wrong", "script"}:
                return
            for child in list(elem):
                walk(child, round_name, theme_name)

        for child in list(package):
            walk(child, "", "")

        if not questions:
            # Fallback: все question в документе.
            for q in _all_named(package, "question"):
                questions.append((q, "", ""))
        if len(questions) > MAX_QUESTIONS:
            raise SiqImportError("too_many_questions")

        media_bytes: dict[str, bytes] = {}
        ordinal = 0
        for qelem, rname, tname in questions:
            ordinal += 1
            qtype = _attr(qelem, "type", "text") or "text"
            reason = _classify_question(qtype)
            if version == 5:
                qtext, qmedia, cost = _question_text_v5(qelem)
            else:
                qtext, qmedia, cost = _question_text_v4(qelem)
            right, wrong = _parse_answers(qelem)
            info = _parse_info(qelem, _ancestors(qelem, parent_map))
            # package-level info уже в pack; question info наследуется через ancestors
            # в _parse_info (включая theme/round/package).
            sources = _resolve_linked_entries(info["sources"], global_sources, "source")

            media_list: list[SiqMedia] = []
            for m in qmedia:
                ref = _resolve_media_ref(m.external_url or m.original_name)
                if ref:
                    arc = _find_archive_file(zf, ref)
                    if arc:
                        info_obj = safe.get(arc) or safe.get(arc.replace("\\", "/"))
                        if info_obj is not None:
                            ext = Path(arc).suffix.lower()
                            rel = unquote(arc).replace("\\", "/")
                            if ext not in _ALLOWED_MEDIA_EXT:
                                pack.warnings.append(f"question {ordinal}: disallowed media ext {ext}")
                                continue
                            if media_dir is not None and m.kind != "image":
                                # Потоковая запись на volume: не-image
                                # медиа не загружается в RAM целиком.
                                target = _safe_join(Path(media_dir), rel)
                                if target is None:
                                    pack.warnings.append(f"question {ordinal}: unsafe media path {ref}")
                                    continue
                                target.parent.mkdir(parents=True, exist_ok=True)
                                h = hashlib.sha256()
                                size = 0
                                ok = True
                                try:
                                    with zf.open(info_obj) as src, \
                                            target.open("wb") as out:
                                        while True:
                                            chunk = src.read(1024 * 1024)
                                            if not chunk:
                                                break
                                            size += len(chunk)
                                            if size > MAX_FILE_BYTES:
                                                ok = False
                                                break
                                            h.update(chunk)
                                            out.write(chunk)
                                except Exception:
                                    ok = False
                                if not ok or size == 0:
                                    try:
                                        target.unlink()
                                    except OSError:
                                        pass
                                    pack.warnings.append(f"question {ordinal}: media unreadable {ref}")
                                    continue
                                m.archive_name = PurePosixPath(rel).name
                                m.relative_path = rel
                                m.mime = _MIME_BY_EXT.get(ext, "application/octet-stream")
                                m.size = size
                                m.sha256 = h.hexdigest()
                                continue
                            try:
                                blob = zf.read(arc)
                            except Exception:
                                blob = b""
                            if blob and len(blob) <= MAX_FILE_BYTES:
                                if m.kind == "image" and not _is_valid_image(blob):
                                    pack.warnings.append(f"question {ordinal}: invalid image {ref}")
                                    continue
                                if media_dir is not None:
                                    target = _safe_join(Path(media_dir), rel)
                                    if target is None:
                                        pack.warnings.append(f"question {ordinal}: unsafe media path {ref}")
                                        continue
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    target.write_bytes(blob)
                                elif extract_media:
                                    media_bytes[rel] = blob
                                m.archive_name = PurePosixPath(rel).name
                                m.relative_path = rel
                                m.mime = _MIME_BY_EXT.get(ext, "application/octet-stream")
                                m.size = len(blob)
                                m.sha256 = hashlib.sha256(blob).hexdigest()
                                if m.kind == "image":
                                    m.phash = _phash_image(blob)
                        else:
                            pack.warnings.append(f"question {ordinal}: media not found {ref}")
                    else:
                        pack.warnings.append(f"question {ordinal}: media not found {ref}")
                else:
                    # Внешняя ссылка: не скачиваем, вопрос с обязательным медиа исключаем.
                    m.is_ref = False
            media_list = qmedia

            if not right:
                reason = reason or "no_right_answer"
            if not qtext and not media_list:
                reason = reason or "empty_question"
            # Локальный ref, который не резолвится в байты (нет файла,
            # битый/запрещённый ext, невалидная картинка) — вопрос исключаем,
            # иначе игроки увидят вопрос без обязательного медиа.
            if any(m.is_ref and not m.relative_path for m in media_list):
                reason = reason or "missing_media"
            if any(m.external_url for m in media_list):
                # Внешние медиа не загружаем автоматически — исключаем вопрос.
                reason = reason or "external_media"

            fp = _fingerprint(qtext or " ".join(m.original_name for m in media_list), right)
            q = SiqQuestion(
                ordinal=ordinal,
                round_name=_clean_text(rname),
                theme_name=_clean_text(tname),
                question_type=qtype,
                text=qtext,
                right_answers=right,
                wrong_answers=wrong,
                cost=cost,
                comments=info["comments"],
                showman_comments=info["showman_comments"],
                sources=sources,
                media=media_list,
                fingerprint=fp,
                status="excluded" if reason else "active",
                exclude_reason=reason,
            )
            pack.questions.append(q)
            if progress_cb is not None and ordinal % 25 == 0:
                progress_cb("questions", ordinal, len(questions))
        pack.media_files = media_bytes
        return pack
    finally:
        zf.close()


def question_needs_media(q: SiqQuestion) -> bool:
    return bool(q.media)
