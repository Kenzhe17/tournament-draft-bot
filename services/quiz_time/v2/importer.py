"""Quiz Time 2.0 — универсальный импортёр SIQ v4/v5 -> typed IR.

Читает ``.siq`` (ZIP + ``content.xml``) и строит ``PackageIR`` /
``AssetManifestEntry`` / ``CompatReport`` по контракту
``docs/QUIZ_TIME_V2_CONTRACT.md``. Store, renderer и session engine не
затрагиваются — этот модуль только парсит и классифицирует.

Семантика формата (нормативно — VladimirKhil/SI, ``SIPackages``):

- Иерархия ``package -> round -> theme -> question``; ``info``
  (authors/sources/comments/showmanComments) наследуется вниз по
  дереву; ``@id``/``@id#spec`` — linked-refs в global authors/sources
  (v4: ``Texts/*.xml``, v5: ``<global>``).
- v5: ``<params><param name type>``; типы ``simple``/``content``/
  ``group``/``numberSet``. ``question`` — тело вопроса, ``answer`` —
  контент экрана ответа, ``answerType`` — ``text``/``number``/``point``/
  ``select``/``client``, ``answerOptions`` (group) — варианты select,
  ``answerDeviation`` — допуск числового ответа.
- v4: ``<scenario><atom>``; ``marker``-атом отделяет вопрос от ответа
  (C# ``Question.Upgrade``); ``say``/``oral`` -> text+replic,
  ``voice``/``audio`` -> audio+background, ``@``-префикс -> isRef.
- ``<right>/<wrong><answer>`` — это ВСЕГДА альтернативы (aliases), а не
  обязательные части составного ответа: в SIGame ``Answers`` —
  ``List<string>`` равноправных вариантов. Отдельной конструкции
  «ответ из обязательных частей» в формате нет; ``AnswerSpec.composite``
  импортёром не производится.
- ``price`` вопроса -> ``QuestionIR.cost`` (не влияет на скоринг V2).

Безопасность: лимиты siq.py (ZIP bomb/slip, размеры, defusedxml)
переиспользуются; внешние URL в пакете НЕ скачиваются; HTML — только
неисполняемый ``ItemKind.HTML``.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

import defusedxml.ElementTree as ET  # type: ignore

from services.quiz_time import siq as _siq
from services.quiz_time.v2 import contracts as C

#: Версия парсера для ``quiz_v2_revisions.parser_version``
#: (идемпотентность reimport по (pack_id, source_digest, parser_version)).
PARSER_VERSION = "siq-importer/1"


class SiqV2ImportError(C.V2Error):
    """Фатальная ошибка импорта пакета (битый архив, нет content.xml)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason, detail)
        self.reason = reason
        self.detail = detail


@dataclass
class SiqV2ImportResult:
    """Результат импорта: IR + манифест активов + compat-отчёт.

    ``media_files`` — ``archive_path -> bytes`` для локальных медиа,
    когда ``media_dir`` не задан (файл-вариант пишет на диск и тогда
    ``media_files`` пуст). Внешние URL сюда не попадают никогда.
    """

    package: C.PackageIR
    assets: tuple[C.AssetManifestEntry, ...] = ()
    report: C.CompatReport = field(
        default_factory=lambda: C.CompatReport(status=C.CompatStatus.UNSUPPORTED))
    media_files: dict[str, bytes] = field(default_factory=dict)
    source_name: str = ""


# ------------------------------------------------------------------ helpers

def _strip(tag: str) -> str:
    return _siq._strip_xml_name(tag)


def _children(elem: Any, name: str) -> list[Any]:
    return _siq._children_named(elem, name)


def _first(elem: Any, name: str) -> Any | None:
    return _siq._first_named(elem, name)


def _all(elem: Any, name: str) -> list[Any]:
    return _siq._all_named(elem, name)


def _text(elem: Any) -> str:
    return _siq._text_of(elem)


def _attr(elem: Any, name: str, default: str = "") -> str:
    return _siq._attr(elem, name, default)


def _clean(value: str | None) -> str:
    return _siq._clean_text(value)


def _norm_txt(value: str) -> str:
    return _siq._norm_answer(value)


def _bool(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"true", "1", "yes", "on"}


def _is_external(value: str) -> bool:
    v = value.strip()
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", v)) or v.startswith("//")


_MEDIA_TYPE_MAP = {
    "text": C.ItemKind.TEXT,
    "image": C.ItemKind.IMAGE,
    "audio": C.ItemKind.AUDIO,
    "voice": C.ItemKind.AUDIO,
    "sound": C.ItemKind.AUDIO,
    "video": C.ItemKind.VIDEO,
    "html": C.ItemKind.HTML,
    "htm": C.ItemKind.HTML,
}

_ATOM_MAP = {  # v4 atom type -> (item kind, placement override or None)
    "text": (C.ItemKind.TEXT, None),
    "say": (C.ItemKind.TEXT, C.Placement.REPLIC),
    "oral": (C.ItemKind.TEXT, C.Placement.REPLIC),
    "image": (C.ItemKind.IMAGE, None),
    "voice": (C.ItemKind.AUDIO, C.Placement.BACKGROUND),
    "audio": (C.ItemKind.AUDIO, C.Placement.BACKGROUND),
    "video": (C.ItemKind.VIDEO, None),
    "html": (C.ItemKind.HTML, None),
    "marker": (None, None),
}

# Типы вопросов SIGame, которые наша плоская механика «все отвечают,
# первый верный» выразить не может (ставки, секретные отвечающие,
# выбор цены и т.п.). "" / "simple" / "text" — обычный вопрос.
_SUPPORTED_QTYPES = {"", "simple", "text"}

_ANSWER_TYPES_SUPPORTED = {"", "text", "number", "select"}


@dataclass
class _ItemSpec:
    """Сырой content item до резолва медиа."""

    kind: C.ItemKind
    value: str = ""
    is_ref: bool = False
    duration_ms: int | None = None
    placement: C.Placement | None = None
    wait_for_finish: bool = True
    parallel_group: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class _MediaHit:
    archive_path: str = ""
    info: zipfile.ZipInfo | None = None
    ambiguous: bool = False


# ------------------------------------------------------- zip entry index

class _EntryIndex:
    """Нормализованный индекс ZIP-entries.

    Нормализация: ``\\ -> /``, URL-decode, NFC, casefold. Одинаковый
    нормализованный ключ у РАЗНЫХ исходных имён — ambiguous match,
    резолв Such refs помечается, а не угадывается.
    """

    def __init__(self, names: list[str]) -> None:
        import unicodedata
        self._by_norm: dict[str, list[str]] = {}
        for raw in names:
            norm = self._norm(raw)
            self._by_norm.setdefault(norm, [])
            if raw not in self._by_norm[norm]:
                self._by_norm[norm].append(raw)
        self._ambiguous_norms = {
            k for k, v in self._by_norm.items() if len(v) > 1}

    @staticmethod
    def _norm(name: str) -> str:
        import unicodedata
        n = unquote(name.replace("\\", "/"))
        n = unicodedata.normalize("NFC", n)
        return n.casefold()

    def resolve(self, ref: str) -> _MediaHit:
        """ref — путь/имя из пакета (без '@'). Ищем: точный путь,
        basename в стандартных папках, basename в корне."""
        ref = unquote(ref.replace("\\", "/")).lstrip("/")
        if not ref or ".." in PurePosixPath(ref).parts:
            return _MediaHit()
        base = PurePosixPath(ref).name
        candidates: list[str] = [ref]
        for folder in ("Images", "Audio", "Video", "Html",
                       "images", "audio", "video", "html"):
            candidates.append(f"{folder}/{base}")
        candidates.append(base)
        hits: dict[str, str] = {}
        ambiguous = False
        for cand in candidates:
            originals = self._by_norm.get(self._norm(cand))
            if not originals:
                continue
            if (self._norm(cand) in self._ambiguous_norms
                    or len(originals) > 1):
                # Хотя бы один candidate совпал неоднозначно — не гадаем.
                ambiguous = True
                continue
            hits[self._norm(cand)] = originals[0]
        # Разные candidate-ключи могут указывать на один файл — это ок.
        uniq = {self._norm(v): v for v in hits.values()}
        if len(uniq) > 1:
            ambiguous = True
        if ambiguous or not uniq:
            return _MediaHit(ambiguous=ambiguous)
        path = next(iter(uniq.values()))
        return _MediaHit(archive_path=path)


# ------------------------------------------------------------- info/authors

def _field_text(parent: Any, name: str) -> str:
    """Текст первого дочернего элемента `name`; '' если нет.
    (Element без детей falsy — `or parent` здесь ловушка.)"""
    child = _first(parent, name)
    return _text(child) if child is not None else ""


def _global_maps_v4(zf: zipfile.ZipFile) -> tuple[dict[str, dict], dict[str, dict]]:
    authors: dict[str, dict[str, Any]] = {}
    sources: dict[str, dict[str, Any]] = {}
    root = _siq._read_xml(zf, "Texts/authors.xml") or _siq._read_xml(
        zf, "texts/authors.xml")
    if root is not None:
        for a in _all(root, "author"):
            aid = _attr(a, "id")
            if aid:
                authors[aid] = {
                    "id": aid,
                    "name": _field_text(a, "name"),
                    "secondname": _field_text(a, "secondname"),
                    "surname": _field_text(a, "surname"),
                    "country": _field_text(a, "country"),
                    "city": _field_text(a, "city"),
                }
    root = _siq._read_xml(zf, "Texts/sources.xml") or _siq._read_xml(
        zf, "texts/sources.xml")
    if root is not None:
        for s in _all(root, "source"):
            sid = _attr(s, "id")
            if sid:
                sources[sid] = {
                    "id": sid,
                    "author": _field_text(s, "author"),
                    "title": _field_text(s, "title"),
                    "year": _field_text(s, "year"),
                    "publish": _field_text(s, "publish"),
                    "city": _field_text(s, "city"),
                }
    return authors, sources


def _global_maps_v5(package: Any) -> tuple[dict[str, dict], dict[str, dict]]:
    """v5 <global><Authors><Author id>…</Author></Authors><Sources>…"""
    authors: dict[str, dict[str, Any]] = {}
    sources: dict[str, dict[str, Any]] = {}
    glob = _first(package, "global")
    if glob is None:
        return authors, sources
    for a in _all(glob, "author"):
        aid = _attr(a, "id")
        if aid:
            authors[aid] = {
                "id": aid,
                "name": _field_text(a, "name"),
                "secondname": _field_text(a, "secondname"),
                "surname": _field_text(a, "surname"),
                "country": _field_text(a, "country"),
                "city": _field_text(a, "city"),
            }
    for s in _all(glob, "source"):
        sid = _attr(s, "id")
        if sid:
            sources[sid] = {
                "id": sid,
                "author": _field_text(s, "author"),
                "title": _field_text(s, "title"),
                "year": _field_text(s, "year"),
                "publish": _field_text(s, "publish"),
                "city": _field_text(s, "city"),
            }
    return authors, sources


def _linked_ref(raw: str, kind: str,
                gmap: dict[str, dict[str, Any]]) -> C.SourceRef:
    """'@id#spec' -> SourceRef с resolved/unresolved linked-ref семантикой."""
    raw = raw.strip()
    if raw.startswith("@"):
        body = raw[1:]
        ref_id, _, spec = body.partition("#")
        resolved = gmap.get(ref_id)
        return C.SourceRef(
            kind=kind, raw=raw, ref_id=ref_id, spec=spec,
            resolved=dict(resolved or {}), unresolved=resolved is None)
    return C.SourceRef(kind=kind, raw=raw)


def _info_entries(elem: Any, ancestors: list[Any],
                  gmap_authors: dict[str, dict],
                  gmap_sources: dict[str, dict],
                  ) -> tuple[list[C.SourceRef], list[C.SourceRef],
                             str, str]:
    """authors/sources/comments/showmanComments элемента + наследование
    от предков (ближние записи первыми, дубликаты отбрасываются)."""
    authors: list[C.SourceRef] = []
    sources: list[C.SourceRef] = []
    comments: list[str] = []
    showman: list[str] = []
    seen_a: set[str] = set()
    seen_s: set[str] = set()
    for node in [elem, *ancestors]:
        info = _first(node, "info")
        if info is None:
            continue
        for a in _all(info, "author"):
            t = _clean(_text(a))
            if t and t not in seen_a:
                seen_a.add(t)
                authors.append(_linked_ref(t, "author", gmap_authors))
        for s in _all(info, "source"):
            t = _clean(_text(s))
            if t and t not in seen_s:
                seen_s.add(t)
                sources.append(_linked_ref(t, "source", gmap_sources))
        for c in _all(info, "comments"):
            t = _clean(_text(c))
            if t:
                comments.append(t)
        for c in _all(info, "showmancomments"):
            t = _clean(_text(c))
            if t:
                showman.append(t)
    return (authors, sources, _clean("\n".join(comments)),
            _clean("\n".join(showman)))


# ------------------------------------------------------------- xml parsing

def _duration_ms(value: str | None) -> int | None:
    """'HH:MM:SS' (XSD) или секунды -> ms. Невалидное -> None."""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    try:
        if ":" in v:
            parts = [float(p) for p in v.split(":")]
            while len(parts) < 3:
                parts.insert(0, 0.0)
            h, m, s = parts[-3], parts[-2], parts[-1]
            return int(round((h * 3600 + m * 60 + s) * 1000))
        return int(round(float(v) * 1000))
    except (TypeError, ValueError):
        return None


def _item_from_xml(el: Any, default_placement_audio_bg: bool = True
                   ) -> _ItemSpec:
    itype = (_attr(el, "type", "text") or "text").strip().lower()
    kind = _MEDIA_TYPE_MAP.get(itype, C.ItemKind.TEXT)
    value = _attr(el, "value") or _text(el)
    is_ref = _bool(_attr(el, "isref", ""), default=False)
    if is_ref and value.startswith("@"):
        value = value[1:]
    placement_raw = _attr(el, "placement").strip().lower()
    placement = None
    extra_attrs = dict(el.attrib)
    if placement_raw:
        try:
            placement = C.Placement(placement_raw)
        except ValueError:
            pass
    if placement is None and itype in {"audio", "voice", "sound"}:
        placement = C.Placement.BACKGROUND
    wff = el.attrib.get("waitForFinish", el.attrib.get("wait_for_finish"))
    parallel = (el.attrib.get("parallelGroup")
                or el.attrib.get("parallel_group"))
    known = {"type", "value", "isref", "isRef", "placement", "duration",
             "waitForFinish", "wait_for_finish", "parallelGroup",
             "parallel_group"}
    extra = {k: v for k, v in extra_attrs.items()
             if _strip(k) not in known}
    return _ItemSpec(
        kind=kind, value=_clean(value) if kind == C.ItemKind.TEXT
        else str(value).strip(),
        is_ref=is_ref,
        duration_ms=_duration_ms(_attr(el, "duration")),
        placement=placement,
        wait_for_finish=_bool(wff, default=True),
        parallel_group=str(parallel) if parallel else None,
        extra=extra,
    )


def _param_dict(el: Any) -> dict[str, Any]:
    """Полная сериализация <param> для QuestionIR.extra['params']:
    ничего не теряем, семантику не выдумываем."""
    ptype = (_attr(el, "type", "simple") or "simple").strip().lower()
    name = _attr(el, "name")
    out: dict[str, Any] = {
        "name": name, "type": ptype,
        "attrs": {k: v for k, v in el.attrib.items()
                  if _strip(k) not in {"name", "type"}},
    }
    if ptype == "group":
        out["params"] = [_param_dict(c) for c in _children(el, "param")]
    elif ptype == "numberset":
        ns = _first(el, "numberset")
        out["numberSet"] = ({
            "minimum": _attr(ns, "minimum"),
            "maximum": _attr(ns, "maximum"),
            "step": _attr(ns, "step"),
        } if ns is not None else None)
        txt = _clean(_text(el))
        if txt:
            out["value"] = txt
    else:
        items = [_item_xml_dict(c) for c in el if _strip(c.tag) == "item"]
        nested = [_param_dict(c) for c in _children(el, "param")]
        if items:
            out["items"] = items
        else:
            txt = _clean(_text(el))
            if txt:
                out["value"] = txt
        if nested:
            out["params"] = nested
    return out


def _item_xml_dict(el: Any) -> dict[str, Any]:
    spec = _item_from_xml(el)
    d: dict[str, Any] = {
        "type": spec.kind.value,
        "value": spec.value,
        "isRef": spec.is_ref,
        "duration_ms": spec.duration_ms,
        "waitForFinish": spec.wait_for_finish,
    }
    if spec.placement is not None:
        d["placement"] = spec.placement.value
    if spec.parallel_group:
        d["parallel_group"] = spec.parallel_group
    if spec.extra:
        d["attrs"] = spec.extra
    return d


def _param_items(param_el: Any) -> list[_ItemSpec]:
    """Content items <param type=content>: прямые <item> в порядке
    документа + items вложенных content-параметров (редкий случай)."""
    items: list[_ItemSpec] = []
    for child in list(param_el):
        name = _strip(child.tag)
        if name == "item":
            items.append(_item_from_xml(child))
    for child in _children(param_el, "param"):
        ptype = (_attr(child, "type", "simple") or "simple").lower()
        if ptype in {"content", ""}:
            items.extend(_param_items(child))
    return items


def _param_simple(param_el: Any) -> str:
    return _clean(_text(param_el))


# --------------------------------------------------------- v4 scenario

def _v4_atoms(qelem: Any) -> tuple[list[dict[str, Any]],
                                    list[_ItemSpec], list[_ItemSpec],
                                    bool]:
    """Разбор <scenario><atom>. Возвращает (raw_atoms, question_items,
    answer_items, saw_group_marker).

    Первый marker — граница question/answer; повторные marker'ы
    игнорируются (как в C# Upgrade). groupStart/groupEnd — старый
    выбор-формат, сохраняем в raw и флагаем.
    """
    raw: list[dict[str, Any]] = []
    q_items: list[_ItemSpec] = []
    a_items: list[_ItemSpec] = []
    saw_group = False
    scenario = _first(qelem, "scenario")
    if scenario is None:
        return raw, q_items, a_items, saw_group
    target = q_items
    for atom in _children(scenario, "atom"):
        atype = (_attr(atom, "type", "text") or "text").strip().lower()
        text = _text(atom)
        if not text:
            text = _attr(atom, "value")
        time_attr = atom.attrib.get("time")
        try:
            atom_time = float(time_attr) if time_attr is not None else None
        except (TypeError, ValueError):
            atom_time = None
        raw.append({
            "type": atype,
            "value": _clean(text),
            "time": atom_time,
            "attrs": {k: v for k, v in atom.attrib.items()
                      if _strip(k) not in {"type", "value", "time"}},
        })
        if atype == "marker":
            if target is q_items:
                target = a_items
            continue
        if atype in {"groupstart", "groupend"}:
            saw_group = True
            continue
        mapped = _ATOM_MAP.get(atype)
        if mapped is None or mapped[0] is None:
            # Неизвестный atom-тип: сохраняем как text+extra, флаг ниже.
            kind = C.ItemKind.TEXT
            placement = None
            unknown = True
        else:
            kind, placement = mapped
            unknown = False
        is_ref = text.startswith("@")
        value = text[1:] if is_ref else text
        duration_ms = None
        wff = True
        if atom_time is not None and atom_time != -1:
            duration_ms = int(round(atom_time * 1000))
            wff = True
        elif atom_time == -1:
            wff = False
        spec = _ItemSpec(
            kind=kind, value=value.strip(), is_ref=is_ref,
            duration_ms=duration_ms, placement=placement,
            wait_for_finish=wff,
            extra={"atom_type": atype, "unknown_atom": unknown}
            if unknown else {"atom_type": atype},
        )
        if is_ref and _is_external(value):
            spec.is_ref = False
            spec.extra["external_url"] = True
        target.append(spec)
    return raw, q_items, a_items, saw_group


# ------------------------------------------------------------- answers

def _parse_answers(qelem: Any) -> tuple[list[str], list[str]]:
    """State machine как в C# Question.ReadXml: ``right`` по умолчанию
    true; ``<right>``/``<wrong>`` переключают, ``<answer>`` — строка
    текущей коллекции. Покрывает и старый формат с прямым <answer>."""
    right: list[str] = []
    wrong: list[str] = []
    mode_right = True
    for el in qelem.iter():
        name = _strip(el.tag)
        if name == "right":
            mode_right = True
        elif name == "wrong":
            mode_right = False
        elif name == "answer":
            t = _clean(_text(el))
            if t:
                (right if mode_right else wrong).append(t)
    # dedup с сохранением порядка
    def dedup(xs: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for x in xs:
            n = _norm_txt(x)
            if n and n not in seen:
                seen.add(n)
                out.append(x)
        return out
    return dedup(right), dedup(wrong)


def _answer_options(group_el: Any) -> list[str]:
    """answerOptions group -> labels (A,B,C…) в порядке документа."""
    labels: list[str] = []
    for p in _children(group_el, "param"):
        labels.append(_attr(p, "name"))
    return [l for l in labels if l]


def _build_answer_spec(right: list[str], answer_type: str,
                       deviation: str, choice_labels: list[str],
                       ) -> tuple[C.AnswerSpec, str | None]:
    """Возвращает (AnswerSpec, unsupported_reason|None)."""
    at = (answer_type or "").strip().lower()
    if at in {"", "text"}:
        return C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=tuple(right)), None
    if at == "number":
        tol: float | None = None
        try:
            tol = float(deviation) if deviation not in (None, "") else 0.0
        except (TypeError, ValueError):
            tol = None
        numeric = C.NumericRule(tolerance=tol)
        return C.AnswerSpec(kind=C.AnswerKind.NUMERIC,
                            aliases=tuple(right), numeric=numeric), None
    if at == "select":
        return C.AnswerSpec(kind=C.AnswerKind.CHOICE,
                            aliases=tuple(right),
                            choices=tuple(choice_labels)), None
    # point / client / unknown — невыразимо в text-окне V2.
    return C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=tuple(right)), (
        f"unsupported_answer_type:{answer_type.strip() or 'unknown'}")


# --------------------------------------------------------- media resolve

@dataclass
class _AssetReq:
    key: str
    item_kind: C.ItemKind
    ref: str            # archive ref или external URL
    is_ref: bool
    external: bool = False


class _Importer:
    def __init__(self, zf: zipfile.ZipFile,
                 safe: dict[str, zipfile.ZipInfo],
                 digest: str, source_name: str,
                 media_dir: str | Path | None) -> None:
        self.zf = zf
        self.safe = safe
        self.digest = digest
        self.source_name = source_name
        self.media_dir = Path(media_dir) if media_dir else None
        self.index = _EntryIndex(list(safe.keys()))
        self.issues: list[C.CompatIssue] = []
        self.assets: list[C.AssetManifestEntry] = []
        self.media_files: dict[str, bytes] = {}
        self.warnings: list[str] = []
        self._file_hashes: dict[str, str] = {}

    # -- assets ---------------------------------------------------------

    def _register_asset(self, req: _AssetReq,
                        qkey: str) -> tuple[str | None, str | None]:
        """Резолвит media item в AssetManifestEntry.
        Возвращает (asset_key|None, exclude_reason|None)."""
        key = req.key
        if req.external or _is_external(req.ref):
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                status=C.AssetStatus.REJECTED,
                extra={"external_url": True}))
            self.issues.append(C.CompatIssue(
                code="external_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "external_media"
        if not req.is_ref:
            # inline-значение (напр. html source) — актива нет.
            return None, None
        hit = self.index.resolve(req.ref)
        if hit.ambiguous:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                status=C.AssetStatus.MISSING,
                extra={"ambiguous_match": True}))
            self.issues.append(C.CompatIssue(
                code="ambiguous_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "missing_media"
        if not hit.archive_path:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="missing_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "missing_media"
        arc = hit.archive_path.replace("\\", "/")
        ext = Path(arc).suffix.lower()
        if ext not in _siq._ALLOWED_MEDIA_EXT:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.REJECTED,
                extra={"disallowed_ext": ext}))
            self.issues.append(C.CompatIssue(
                code="disallowed_media_ext", severity="error",
                detail=f"{req.ref} ({ext})", question_key=qkey))
            return key, "missing_media"
        info = self.safe.get(arc) or self.safe.get(arc.replace("/", "\\"))
        if info is None:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="missing_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "missing_media"
        try:
            blob = self.zf.read(info)
        except Exception:
            blob = b""
        if not blob or len(blob) > _siq.MAX_FILE_BYTES:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="unreadable_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "missing_media"
        if req.item_kind == C.ItemKind.IMAGE and not _siq._is_valid_image(blob):
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.REJECTED,
                mime=_siq._MIME_BY_EXT.get(ext, ""),
                size=len(blob),
                sha256=hashlib.sha256(blob).hexdigest(),
                extra={"invalid_image": True}))
            self.issues.append(C.CompatIssue(
                code="invalid_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, "missing_media"
        sha = hashlib.sha256(blob).hexdigest()
        rel = unquote(arc).replace("\\", "/")
        storage_path = ""
        if self.media_dir is not None:
            target = _siq._safe_join(self.media_dir, rel)
            if target is None:
                self.assets.append(C.AssetManifestEntry(
                    key=key, kind=req.item_kind, source_ref=req.ref,
                    archive_path=arc, status=C.AssetStatus.REJECTED,
                    extra={"unsafe_path": True}))
                self.issues.append(C.CompatIssue(
                    code="unsafe_media_path", severity="error",
                    detail=req.ref, question_key=qkey))
                return key, "missing_media"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            storage_path = rel
        else:
            self.media_files[rel] = blob
            storage_path = rel
        self._check_declared_hash(rel, sha, qkey)
        self.assets.append(C.AssetManifestEntry(
            key=key, kind=req.item_kind, source_ref=req.ref,
            archive_path=arc, storage_path=storage_path,
            mime=_siq._MIME_BY_EXT.get(ext, "application/octet-stream"),
            size=len(blob), sha256=sha,
            status=C.AssetStatus.STORED))
        return key, None

    def _check_declared_hash(self, rel: str, sha: str,
                             qkey: str) -> None:
        declared = self._file_hashes.get(rel) or self._file_hashes.get(
            rel.casefold())
        if declared and declared.upper() != sha.upper():
            self.issues.append(C.CompatIssue(
                code="hash_mismatch", severity="warning",
                detail=f"{rel}: declared {declared[:12]}… "
                       f"actual {sha[:12]}…",
                question_key=qkey))

    # -- content items ---------------------------------------------------

    def _build_items(self, specs: list[_ItemSpec],
                     qkey: str, media_counter: list[int]
                     ) -> tuple[tuple[C.ContentItem, ...], str | None]:
        items: list[C.ContentItem] = []
        exclude: str | None = None
        for spec in specs:
            asset_key = None
            value = spec.value
            needs_asset = (spec.kind != C.ItemKind.TEXT
                           and (spec.is_ref or _is_external(spec.value)
                                or spec.extra.get("external_url")))
            if needs_asset:
                media_counter[0] += 1
                req = _AssetReq(
                    key=f"{qkey}/media/{media_counter[0]}",
                    item_kind=spec.kind, ref=spec.value,
                    is_ref=spec.is_ref,
                    external=(not spec.is_ref)
                    or bool(spec.extra.get("external_url"))
                    or _is_external(spec.value))
                asset_key, reason = self._register_asset(req, qkey)
                if reason and exclude is None:
                    exclude = reason
            placement = spec.placement or (
                C.Placement.BACKGROUND
                if spec.kind == C.ItemKind.AUDIO else C.Placement.SCREEN)
            item_extra = dict(spec.extra)
            if spec.extra.get("unknown_atom"):
                item_extra.setdefault("diagnostics",
                                      "unknown_atom_type")
            items.append(C.ContentItem(
                kind=spec.kind, value=value, asset_key=asset_key,
                duration_ms=spec.duration_ms, placement=placement,
                wait_for_finish=spec.wait_for_finish,
                parallel_group=spec.parallel_group,
                extra=item_extra))
        return tuple(items), exclude


# ------------------------------------------------------------- questions

def _question_cost(qelem: Any) -> int | None:
    raw = _attr(qelem, "price")
    if raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_v5_question(qelem: Any) -> dict[str, Any]:
    """Собирает question/answer контент и answer-параметры v5."""
    params_el = _first(qelem, "params")
    out: dict[str, Any] = {
        "q_specs": [],
        "a_specs": [],
        "params_raw": [],
        "answer_type": "",
        "deviation": "",
        "choice_labels": [],
        "has_script": _first(qelem, "script") is not None,
        "script_xml": "",
        "type_el": None,
    }
    if params_el is not None:
        for p in _children(params_el, "param"):
            out["params_raw"].append(_param_dict(p))
            pname = _attr(p, "name").strip().lower()
            ptype = (_attr(p, "type", "simple") or "simple").lower()
            has_items = any(_strip(c.tag) == "item"
                            for c in list(p))
            # content определяется типом ИЛИ наличием <item>-детей:
            # молчаливой потери медиа быть не должно.
            is_content = ptype == "content" or has_items
            if pname in {"question", "answer"}:
                target = (out["q_specs"] if pname == "question"
                          else out["a_specs"])
                if is_content:
                    found = _param_items(p)
                    target.extend(found)
                    if not found:
                        # content-параметр без <item>: не теряем текст.
                        txt = _param_simple(p)
                        if txt:
                            target.append(_ItemSpec(
                                kind=C.ItemKind.TEXT, value=txt))
                elif ptype == "simple":
                    target.append(_ItemSpec(
                        kind=C.ItemKind.TEXT, value=_param_simple(p)))
            elif pname == "answertype":
                out["answer_type"] = _param_simple(p)
            elif pname == "answerdeviation":
                out["deviation"] = _param_simple(p)
            elif pname == "answeroptions" and ptype == "group":
                out["choice_labels"] = _answer_options(p)
    type_el = _first(qelem, "type")
    if type_el is not None:
        out["type_el"] = {
            "name": _attr(type_el, "name"),
            "params": {(_attr(pp, "name")): _clean(_text(pp))
                       for pp in _children(type_el, "param")},
        }
    script = _first(qelem, "script")
    if script is not None:
        try:
            out["script_xml"] = ET.tostring(script, encoding="unicode")
        except Exception:
            out["script_xml"] = ""
    return out


def _fingerprint(text_bits: list[str], answers: list[str]) -> str:
    payload = _norm_txt(" ".join(text_bits)) + "|" + "|".join(
        sorted(_norm_txt(a) for a in answers))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ main

def _import_open_zip(zf: zipfile.ZipFile,
                     safe: dict[str, zipfile.ZipInfo], *,
                     digest: str, zip_size: int,
                     source_name: str,
                     media_dir: str | Path | None) -> SiqV2ImportResult:
    imp = _Importer(zf, safe, digest, source_name, media_dir)
    if imp.index._ambiguous_norms:
        imp.warnings.append(
            f"ambiguous_archive_entries:"
            f"{len(imp.index._ambiguous_norms)}")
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
        raise SiqV2ImportError("missing_content_xml")
    root = _siq._read_xml(zf, content_name)
    if root is None:
        raise SiqV2ImportError("missing_content_xml")
    version_f = float(_attr(root, "version", "4") or 4)
    if version_f not in (4.0, 5.0):
        raise SiqV2ImportError(
            f"unsupported_version:{version_f}")
    version = int(version_f)

    package = root if _strip(root.tag) == "package" else _first(
        root, "package")
    if package is None:
        raise SiqV2ImportError("missing_package")

    g_authors, g_sources = (_global_maps_v4(zf) if version == 4
                            else _global_maps_v5(package))
    # <files> hash-check (v5)
    files_el = _first(package, "files")
    if files_el is not None:
        for f in _children(files_el, "file"):
            fn = unquote(_attr(f, "name")).replace("\\", "/")
            fh = _attr(f, "hash")
            if fn and fh:
                imp._file_hashes[fn.casefold()] = fh

    # ---- package-level info -------------------------------------
    pack_authors_l: list[C.SourceRef] = []
    pack_sources_l: list[C.SourceRef] = []
    pack_comments_l: list[str] = []
    pack_showman_l: list[str] = []
    seen_a: set[str] = set()
    seen_s: set[str] = set()
    pinfo = _first(package, "info")
    if pinfo is not None:
        for a in _all(pinfo, "author"):
            t = _clean(_text(a))
            if t and t not in seen_a:
                seen_a.add(t)
                pack_authors_l.append(
                    _linked_ref(t, "author", g_authors))
        for s in _all(pinfo, "source"):
            t = _clean(_text(s))
            if t and t not in seen_s:
                seen_s.add(t)
                pack_sources_l.append(
                    _linked_ref(t, "source", g_sources))
        for c in _all(pinfo, "comments"):
            t = _clean(_text(c))
            if t:
                pack_comments_l.append(t)
        for c in _all(pinfo, "showmancomments"):
            t = _clean(_text(c))
            if t:
                pack_showman_l.append(t)

    tags_el = _first(package, "tags")
    tags: list[str] = []
    if tags_el is not None:
        tags = [_clean(_text(t)) for t in _children(tags_el, "tag")
                if _clean(_text(t))]
    else:
        for child in list(package):
            if _strip(child.tag) == "tag":
                t = _clean(_text(child))
                if t:
                    tags.append(t)

    package_id = _attr(package, "id")
    digest_key = f"sha256:{digest}"
    package_key = package_id or digest_key
    pkg_name = _attr(package, "name") or package_id or source_name \
        or "siq-pack"

    # logo -> asset entry (image)
    logo_key = None
    logo_ref = _attr(package, "logo")
    if logo_ref:
        ref = logo_ref[1:] if logo_ref.startswith("@") else logo_ref
        hit = imp.index.resolve(ref)
        if hit.archive_path:
            arc = hit.archive_path.replace("\\", "/")
            key = f"{package_key}/logo"
            info = safe.get(arc)
            blob = b""
            if info is not None:
                try:
                    blob = zf.read(info)
                except Exception:
                    blob = b""
            if blob:
                sha = hashlib.sha256(blob).hexdigest()
                rel = unquote(arc).replace("\\", "/")
                target = None
                if imp.media_dir is not None:
                    target = _siq._safe_join(imp.media_dir, rel)
                    if target is None:
                        imp.issues.append(C.CompatIssue(
                            code="unsafe_media_path",
                            severity="error",
                            detail=f"logo:{ref}"))
                if imp.media_dir is None or target is not None:
                    if imp.media_dir is not None:
                        target.parent.mkdir(parents=True,
                                            exist_ok=True)
                        target.write_bytes(blob)
                    else:
                        imp.media_files[rel] = blob
                    imp.assets.append(C.AssetManifestEntry(
                        key=key, kind=C.ItemKind.IMAGE,
                        source_ref=ref, archive_path=arc,
                        storage_path=rel,
                        mime=_siq._MIME_BY_EXT.get(
                            Path(arc).suffix.lower(),
                            "application/octet-stream"),
                        size=len(blob), sha256=sha,
                        status=C.AssetStatus.STORED))
                    logo_key = key
            else:
                imp.issues.append(C.CompatIssue(
                    code="missing_media", severity="warning",
                    detail=f"logo:{ref}"))
        else:
            imp.issues.append(C.CompatIssue(
                code="missing_media", severity="warning",
                detail=f"logo:{ref}"))

    # ---- hierarchy walk ------------------------------------------
    parent_map: dict[Any, Any] = {
        c: p for p in root.iter() for c in list(p)}

    def ancestors(el: Any) -> list[Any]:
        out: list[Any] = []
        cur = parent_map.get(el)
        while cur is not None:
            out.append(cur)
            cur = parent_map.get(cur)
        return out

    rounds: list[C.RoundIR] = []
    questions_flat: list[C.QuestionIR] = []
    processed_q: set[int] = set()
    ordinal = 0

    def make_question(qelem: Any, rname: str, tname: str,
                      rkey: str, tkey: str) -> None:
        nonlocal ordinal
        if id(qelem) in processed_q:
            return
        processed_q.add(id(qelem))
        ordinal += 1
        qkey = f"{package_key}#{ordinal}"
        qtype_raw = (_attr(qelem, "type", "") or "").strip()
        version_is5 = version == 5
        if version_is5:
            parsed = _parse_v5_question(qelem)
            q_specs = parsed["q_specs"]
            a_specs = parsed["a_specs"]
            params_raw = parsed["params_raw"]
            answer_type = parsed["answer_type"]
            deviation = parsed["deviation"]
            choice_labels = parsed["choice_labels"]
            has_script = parsed["has_script"]
            script_xml = parsed["script_xml"]
            type_el = parsed["type_el"]
            scenario_atoms: tuple[dict[str, Any], ...] = ()
            saw_group = False
        else:
            scenario_atoms_l, q_specs, a_specs, saw_group = (
                _v4_atoms(qelem))
            scenario_atoms = tuple(scenario_atoms_l)
            params_raw = []
            answer_type = ""
            deviation = ""
            choice_labels = []
            has_script = _first(qelem, "script") is not None
            script_xml = ""
            type_el = None
            # deprecated <type><param> v5-style внутри v4 question
            tel = _first(qelem, "type")
            if tel is not None:
                type_el = {
                    "name": _attr(tel, "name"),
                    "params": {_attr(pp, "name"): _clean(_text(pp))
                               for pp in _children(tel, "param")},
                }
                if not qtype_raw and type_el["name"]:
                    qtype_raw = type_el["name"]
        # v4: <type name> может задавать тип, если attr пуст.
        if not qtype_raw and isinstance(type_el, dict):
            qtype_raw = type_el.get("name") or ""
        qtype = qtype_raw.lower()

        right, wrong = _parse_answers(qelem)
        auth_l, src_l, comments, showman = _info_entries(
            qelem, ancestors(qelem), g_authors, g_sources)

        media_counter = [0]
        q_items, q_excl = imp._build_items(
            q_specs, qkey, media_counter)
        a_items, a_excl = imp._build_items(
            a_specs, qkey, media_counter)

        phases: list[C.Phase] = []
        if q_items:
            phases.append(C.Phase(kind=C.PhaseKind.QUESTION,
                                  items=q_items))
        if a_items:
            phases.append(C.Phase(kind=C.PhaseKind.ANSWER,
                                  items=a_items))
        if showman:
            phases.append(C.Phase(
                kind=C.PhaseKind.EXPLANATION,
                items=(C.ContentItem(
                    kind=C.ItemKind.TEXT, value=showman,
                    placement=C.Placement.REPLIC),)))

        answer_spec, ans_unsupported = _build_answer_spec(
            right, answer_type, deviation, choice_labels)

        cost = _question_cost(qelem)
        price_attr = _attr(qelem, "price")

        diagnostics: list[str] = []
        status = "active"
        reasons: list[str] = []
        qkey_issues_before = len(imp.issues)

        # --- классификация -------------------------------------
        if cost == -1:
            status = "excluded"
            reasons.append("invalid_price")
            diagnostics.append("price=-1 (empty question slot)")
        if qtype not in _SUPPORTED_QTYPES:
            status = "unsupported"
            reasons.append(f"unsupported_question_type:{qtype or '?'}")
            diagnostics.append(f"question type {qtype!r} меняет "
                               "механику (ставки/секрет/выбор)")
        if has_script:
            status = "unsupported"
            reasons.append("unsupported_scenario:script")
            diagnostics.append("custom <script> scenario")
        if saw_group:
            status = "unsupported"
            reasons.append("unsupported_scenario:group_atoms")
            diagnostics.append("v4 groupStart/groupEnd choice atoms")
        if ans_unsupported:
            status = "unsupported"
            reasons.append(ans_unsupported)
            diagnostics.append(f"answerType={answer_type!r}")
        if not right:
            if status == "active":
                status = "excluded"
            reasons.append("no_right_answer")
            diagnostics.append("no right answers")
        if not q_items and not a_items:
            if status == "active":
                status = "excluded"
            reasons.append("empty_question")
            diagnostics.append("no question/answer content")
        for r in (q_excl, a_excl):
            if r:
                if status == "active":
                    status = "excluded"
                if r not in reasons:
                    reasons.append(r)
        # media-only / text diagnostics
        has_text = any(i.kind == C.ItemKind.TEXT and i.value.strip()
                       for p in phases for i in p.items)
        has_media = any(i.kind != C.ItemKind.TEXT
                        for p in phases for i in p.items)
        if has_media and not has_text:
            diagnostics.append("media_only_question")
        if answer_type and answer_type.lower() == "select":
            diagnostics.append("choice_answer_type")
            if not choice_labels:
                diagnostics.append("select_without_options")
        if answer_type and answer_type.lower() == "number":
            diagnostics.append("numeric_answer_type")
        if cost is None and any(
                p.get("name") == "price" for p in params_raw):
            diagnostics.append("price_from_numberSet_param")
        if params_raw:
            diagnostics.append(f"params:{len(params_raw)}")

        # fingerprint по тексту вопроса + ответам
        text_bits = [i.value for i in q_items
                     if i.kind == C.ItemKind.TEXT]
        fp = _fingerprint(text_bits, right)

        extra_q: dict[str, Any] = {}
        if params_raw:
            extra_q["params"] = params_raw
        if type_el is not None:
            extra_q["type"] = type_el
        if script_xml:
            extra_q["script_xml"] = script_xml
        if deviation:
            extra_q["answer_deviation"] = deviation
        if answer_type:
            extra_q["answer_type"] = answer_type
        if wrong:
            extra_q["wrong_answers"] = list(wrong)
        if price_attr not in ("", None) and cost is None:
            extra_q["price_raw"] = price_attr

        # media_asset_keys — все resolved keys вопроса
        media_keys = tuple(
            i.asset_key for p in phases for i in p.items
            if i.asset_key)

        q = C.QuestionIR(
            question_key=qkey,
            ordinal=ordinal,
            fingerprint=fp,
            source_format="siq5" if version_is5 else "siq4",
            question_type=qtype_raw,
            round_name=_clean(rname),
            theme_name=_clean(tname),
            phases=tuple(sorted(phases, key=lambda p: p.sort_key())),
            answer=answer_spec,
            cost=cost,
            authors=tuple(auth_l),
            sources=tuple(src_l),
            comments=comments,
            showman_comments=showman,
            media_asset_keys=media_keys,
            status=status,
            exclude_reason=(reasons[0] if reasons else None),
            diagnostics=tuple(diagnostics),
            scenario_atoms=scenario_atoms,
            extra=extra_q,
        )
        questions_flat.append(q)
        # issues этого вопроса уже добавлены в _build_items;
        # добавим issue на уровне вопроса для status != active.
        if status != "active":
            imp.issues.append(C.CompatIssue(
                code=f"question_{status}",
                severity="error" if status == "unsupported"
                else "warning",
                detail=";".join(reasons),
                question_key=qkey))

    # walk rounds/themes/questions в порядке документа
    rounds_el = _first(package, "rounds")
    if rounds_el is not None:
        round_elems = _children(rounds_el, "round")
    else:
        # плоская структура: <round> прямо в <package>
        round_elems = [c for c in list(package)
                       if _strip(c.tag) == "round"]
    if not round_elems:
            qs = _all(package, "question")
            rkey = f"{package_key}/round/0"
            tkey = f"{rkey}/theme/0"
            for q in qs:
                make_question(q, "", "", rkey, tkey)
            if qs:
                rounds.append(C.RoundIR(
                    round_key=rkey, name="",
                    themes=(C.ThemeIR(theme_key=tkey, name="",
                                      questions=tuple(
                                          questions_flat)),)))
    else:
        for ri, rel in enumerate(round_elems):
            rname = _attr(rel, "name") or _clean(
                _text(_first(rel, "name")))
            rtype = _attr(rel, "type")
            rkey = f"{package_key}/round/{ri}"
            themes_el = _first(rel, "themes")
            theme_elems = (_children(themes_el, "theme")
                           if themes_el is not None else [])
            if not theme_elems:
                theme_elems = [c for c in list(rel)
                               if _strip(c.tag) == "theme"]
            themes: list[C.ThemeIR] = []
            for ti, tel in enumerate(theme_elems):
                tname = _attr(tel, "name") or _clean(
                    _text(_first(tel, "name")))
                tkey = f"{rkey}/theme/{ti}"
                qels = _first(tel, "questions")
                q_children = (_children(qels, "question")
                              if qels is not None else [])
                if not q_children:
                    q_children = [c for c in list(tel)
                                  if _strip(c.tag) == "question"]
                before = len(questions_flat)
                for q in q_children:
                    make_question(q, rname, tname, rkey, tkey)
                themes.append(C.ThemeIR(
                    theme_key=tkey, name=_clean(tname),
                    questions=tuple(questions_flat[before:])))
            # вопросы вне themes (прямые дети round) — собираем
            # в синтетическую theme, иначе они потеряются из IR.
            direct_q: list[Any] = []
            for c in list(rel):
                cn = _strip(c.tag)
                if cn == "question":
                    direct_q.append(c)
                elif cn == "questions":
                    direct_q.extend(
                        x for x in list(c)
                        if _strip(x.tag) == "question")
            if direct_q:
                dt_key = f"{rkey}/theme/direct"
                before = len(questions_flat)
                for q in direct_q:
                    make_question(q, rname, "", rkey, dt_key)
                themes.append(C.ThemeIR(
                    theme_key=dt_key, name="",
                    questions=tuple(questions_flat[before:])))
            r_extra = {"round_type": rtype} if rtype else {}
            rounds.append(C.RoundIR(
                round_key=rkey, name=_clean(rname),
                themes=tuple(themes), extra=r_extra))

    # Вопросы напрямую под <package> (вне rounds) — не теряем.
    loose_q: list[Any] = []
    for child in list(package):
        cname = _strip(child.tag)
        if cname == "question" and id(child) not in processed_q:
            loose_q.append(child)
        elif cname == "questions":
            loose_q.extend(
                c for c in list(child)
                if _strip(c.tag) == "question"
                and id(c) not in processed_q)
    if loose_q:
        lkey = f"{package_key}/round/loose"
        tkey = f"{lkey}/theme/0"
        before = len(questions_flat)
        for q in loose_q:
            make_question(q, "", "", lkey, tkey)
        rounds.append(C.RoundIR(
            round_key=lkey, name="",
            themes=(C.ThemeIR(
                theme_key=tkey, name="",
                questions=tuple(questions_flat[before:])),)))

    if not questions_flat:
        imp.issues.append(C.CompatIssue(
            code="no_questions", severity="error",
            detail="package has no questions"))

    # ---- PackageIR ----------------------------------------------
    diff_raw = _attr(package, "difficulty")
    try:
        difficulty = int(diff_raw) if diff_raw else None
    except (TypeError, ValueError):
        difficulty = None
    known_pkg_attrs = {"id", "name", "version", "restriction", "date",
                       "publisher", "difficulty", "logo", "language"}
    pkg_extra = {k: v for k, v in package.attrib.items()
                 if _strip(k) not in known_pkg_attrs}
    pack = C.PackageIR(
        package_key=package_key,
        name=_clean(pkg_name),
        siq_version=version,
        language=_attr(package, "language"),
        difficulty=difficulty,
        publisher=_attr(package, "publisher"),
        restriction=_attr(package, "restriction"),
        date=_attr(package, "date"),
        authors=tuple(pack_authors_l),
        sources=tuple(pack_sources_l),
        comments=_clean("\n".join(pack_comments_l)),
        tags=tuple(tags),
        logo_asset_key=logo_key,
        rounds=tuple(rounds),
        warnings=tuple(imp.warnings),
        source_digest=digest,
        extra=pkg_extra,
    )

    # ---- CompatReport -------------------------------------------
    active = sum(1 for q in questions_flat if q.status == "active")
    total = len(questions_flat)
    if total == 0 or active == 0:
        status = C.CompatStatus.UNSUPPORTED
    elif active == total:
        status = C.CompatStatus.SUPPORTED
    else:
        status = C.CompatStatus.PARTIAL
    report = C.CompatReport(status=status, issues=tuple(imp.issues))

    return SiqV2ImportResult(
        package=pack, assets=tuple(imp.assets), report=report,
        media_files=imp.media_files, source_name=source_name)


def import_siq_v2(data: bytes, *, source_name: str = ""
                   ) -> SiqV2ImportResult:
    """Импортировать .siq из bytes. Внешние ссылки не скачиваются."""
    if not data:
        raise SiqV2ImportError("empty_file")
    if len(data) > _siq.MAX_ZIP_BYTES:
        raise SiqV2ImportError("zip_too_large")
    digest = hashlib.sha256(data).hexdigest()
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise SiqV2ImportError("bad_zip") from e
    try:
        safe = _siq._collect_safe_entries(zf)
    except _siq.SiqImportError as e:
        zf.close()
        raise SiqV2ImportError(str(e)) from e
    try:
        return _import_open_zip(
            zf, safe, digest=digest, zip_size=len(data),
            source_name=source_name, media_dir=None)
    except _siq.SiqImportError as e:
        raise SiqV2ImportError(str(e)) from e
    finally:
        zf.close()


def import_siq_v2_file(path: str | Path, *,
                       media_dir: str | Path | None = None,
                       source_name: str | None = None
                       ) -> SiqV2ImportResult:
    """Импортировать .siq с диска. ``media_dir`` — volume-каталог для
    потоковой записи медиа (storage_path в манифесте)."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as e:
        raise SiqV2ImportError("unreadable_file") from e
    limit = int(os.getenv(
        "QUIZ_SIQ_MAX_ARCHIVE_BYTES", str(500 * 1024 * 1024)))
    if size == 0:
        raise SiqV2ImportError("empty_file")
    if size > limit:
        raise SiqV2ImportError("zip_too_large")
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    try:
        zf = zipfile.ZipFile(p)
    except zipfile.BadZipFile as e:
        raise SiqV2ImportError("bad_zip") from e
    try:
        safe = _siq._collect_safe_entries(zf)
    except _siq.SiqImportError as e:
        zf.close()
        raise SiqV2ImportError(str(e)) from e
    try:
        return _import_open_zip(
            zf, safe, digest=digest, zip_size=size,
            source_name=source_name or p.name, media_dir=media_dir)
    except _siq.SiqImportError as e:
        raise SiqV2ImportError(str(e)) from e
    finally:
        zf.close()
