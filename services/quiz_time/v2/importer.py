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
  ``answerDeviation`` — допуск числового ответа. Канонические имена
  params — ``SIPackages.Core.QuestionParameterNames`` (question,
  answer, answerType, answerOptions, answerDeviation, theme, price,
  selectionMode, answerDuration, completionMode); прочие top-level
  params — неизвестная семантика, fail-closed.
- v4: ``<scenario><atom>``; ``marker``-атом отделяет вопрос от ответа
  (C# ``Question.Upgrade``); ``say``/``oral`` -> text+replic,
  ``voice``/``audio`` -> audio+background, ``@``-префикс -> isRef.
- Механики вопроса (``QuestionTypes`` SIGame): playable только
  ``""``/``simple``/``forAll`` (default = simple; ``simple``
  нормализуется в default при upgrade). Известные, но неплейable
  механики — ``withButton``, ``stake``, ``stakeAll``, ``secret``,
  ``secretPublicPrice``, ``secretNoQuestion``, ``noRisk``,
  ``forYourself`` и legacy-имена ``auction``/``sponsored``/``cat``/
  ``bagcat`` (Question.Upgrade: auction->stake, sponsored->noRisk,
  cat/bagcat->secret*). Неизвестные имена — ``unsupported_qtype``.
- Playable answers — только open-text aliases
  (``PLAYABLE_ANSWER_KINDS``): ``answerType`` text/отсутствует ->
  ``ALIASES``; точные числа — обычные текстовые строки. ``number``
  (NumericRule/deviation), ``select`` (Choice) и прочие kinds
  сохраняются в IR для diagnostics, но playable admission их
  отклоняет (``answer_kind_not_playable``); ``point``/``client``/
  неизвестные -> ``unsupported_answer_kind``.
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
import shutil
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar
from urllib.parse import unquote

import defusedxml.ElementTree as ET  # type: ignore

from services.quiz_time import siq as _siq
from services.quiz_time.v2 import contracts as C

#: Версия парсера для ``quiz_v2_revisions.parser_version``
#: (идемпотентность reimport по (pack_id, source_digest, parser_version)).
#: v2: final scope baseline — playable admission, canonical R_* reasons,
#: typed Choice, version-specific mechanic normalization.
PARSER_VERSION = "siq-importer/2"

#: Дефолты квот (см. _Importer — читаются на каждый импорт, чтобы
#: env-override работал и в тестах).
IMPORT_QUOTA_BYTES_DEFAULT = 2 * 1024 * 1024 * 1024
MEDIA_RAM_LIMIT_BYTES_DEFAULT = 384 * 1024 * 1024
#: Защита от астрономических duration (24ч).
MAX_DURATION_MS = 24 * 3600 * 1000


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
    # ``_first`` может вернуть None (элемент без <name>) — missing
    # name это "", а не crash всего импорта (corpus: 8 паков).
    return _siq._text_of(elem) if elem is not None else ""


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

# Механики SIGame (SIPackages.Core.QuestionTypes + legacy-имена до
# Question.Upgrade). Playable — только ""/simple/forAll; остальные
# известные — unsupported_mechanic, неизвестные — unsupported_qtype.
_PLAYABLE_QTYPES = {"", "simple", "forall"}
_KNOWN_MECHANIC_QTYPES = {
    "withbutton", "stake", "stakeall",
    "secret", "secretpublicprice", "secretnoquestion",
    "norisk", "foryourself",
    # legacy pre-upgrade имена (Question.Upgrade -> stake/noRisk/secret*)
    "auction", "sponsored", "cat", "bagcat",
}
# Нормализация legacy-имён для diagnostics (как в C# Upgrade).
_QTYPE_UPGRADED = {
    "auction": "stake", "sponsored": "noRisk",
    "cat": "secret", "bagcat": "secret",
}

# Канонические top-level params v5 (SIPackages.Core.
# QuestionParameterNames). Неизвестное имя = неизвестная семантика.
_KNOWN_V5_PARAMS = {
    "question", "answer", "answertype", "answeroptions",
    "answerdeviation", "theme", "price", "selectionmode",
    "answerduration", "completionmode",
}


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

def _duration_ms(value: str | None) -> tuple[int | None, str | None]:
    """'HH:MM:SS' (XSD) или секунды -> (ms, None).
    Невалидное/отрицательное/слишком большое -> (None, raw) —
    вызывающий обязан зафиксировать ``invalid_duration``, тихой
    потери длительности быть не должно."""
    if value is None:
        return None, None
    v = str(value).strip()
    if not v:
        return None, None
    try:
        if ":" in v:
            parts = [float(p) for p in v.split(":")]
            while len(parts) < 3:
                parts.insert(0, 0.0)
            h, m, s = parts[-3], parts[-2], parts[-1]
            ms = round((h * 3600 + m * 60 + s) * 1000)
        else:
            ms = round(float(v) * 1000)
    except (TypeError, ValueError):
        return None, v
    if ms < 0 or ms > MAX_DURATION_MS:
        return None, v
    return ms, None


_MEDIA_KINDS = {C.ItemKind.IMAGE, C.ItemKind.AUDIO, C.ItemKind.VIDEO}


def _item_from_xml(el: Any, default_placement_audio_bg: bool = True
                   ) -> _ItemSpec:
    itype = (_attr(el, "type", "text") or "text").strip().lower()
    known_type = itype in _MEDIA_TYPE_MAP
    kind = _MEDIA_TYPE_MAP.get(itype, C.ItemKind.TEXT)
    value = _attr(el, "value") or _text(el)
    is_ref = _bool(_attr(el, "isref", ""), default=False)
    if is_ref and value.startswith("@"):
        value = value[1:]
    placement_raw = _attr(el, "placement").strip().lower()
    placement = None
    placement_invalid = ""
    extra_attrs = dict(el.attrib)
    if placement_raw:
        try:
            placement = C.Placement(placement_raw)
        except ValueError:
            placement_invalid = placement_raw
    if placement is None and itype in {"audio", "voice", "sound"}:
        placement = C.Placement.BACKGROUND
    wff = el.attrib.get("waitForFinish", el.attrib.get("wait_for_finish"))
    parallel = (el.attrib.get("parallelGroup")
                or el.attrib.get("parallel_group"))
    duration_ms, duration_invalid = _duration_ms(_attr(el, "duration"))
    known = {"type", "value", "isref", "isRef", "placement", "duration",
             "waitForFinish", "wait_for_finish", "parallelGroup",
             "parallel_group"}
    extra = {k: v for k, v in extra_attrs.items()
             if _strip(k) not in known}
    # Fail-closed флаги: неизвестная семантика не превращается молча
    # в обычный текст/дефолтный placement.
    if not known_type:
        extra["unknown_item_type"] = itype
    if placement_invalid:
        extra["unknown_placement"] = placement_invalid
    if duration_invalid is not None:
        extra["invalid_duration"] = duration_invalid
    is_external_val = _is_external(value)
    if kind in _MEDIA_KINDS and not is_ref and not is_external_val:
        if str(value).strip():
            extra["media_item_without_ref"] = True
        else:
            extra["empty_media_item"] = True
    if kind == C.ItemKind.TEXT and is_ref:
        extra["text_item_is_ref"] = True
    return _ItemSpec(
        kind=kind, value=_clean(value) if kind == C.ItemKind.TEXT
        else str(value).strip(),
        is_ref=is_ref,
        duration_ms=duration_ms,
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
        atom_time = None
        time_invalid = ""
        if time_attr is not None:
            try:
                atom_time = float(time_attr)
            except (TypeError, ValueError):
                time_invalid = str(time_attr)
            else:
                if atom_time != -1 and (atom_time < 0
                                        or atom_time * 1000 > MAX_DURATION_MS):
                    time_invalid = str(time_attr)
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
            # Неизвестный atom-тип: НЕ молчаливый текст — fail-closed
            # unsupported с точным типом (см. make_question).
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
            duration_ms = round(atom_time * 1000)
            wff = True
        elif atom_time == -1:
            wff = False
        atom_extra: dict[str, Any] = {"atom_type": atype}
        if unknown:
            atom_extra["unknown_atom"] = True
        if time_invalid:
            atom_extra["invalid_duration"] = time_invalid
        spec = _ItemSpec(
            kind=kind, value=value.strip(), is_ref=is_ref,
            duration_ms=duration_ms, placement=placement,
            wait_for_finish=wff,
            extra=atom_extra,
        )
        if is_ref and _is_external(value):
            spec.is_ref = False
            spec.extra["external_url"] = True
        # v4 media-atom без '@'-ref: значение не файл — fail-closed.
        if (kind in _MEDIA_KINDS and not spec.is_ref
                and not spec.extra.get("external_url")
                and not _is_external(value)):
            if value.strip():
                spec.extra["media_item_without_ref"] = True
            else:
                spec.extra["empty_media_item"] = True
        if kind == C.ItemKind.TEXT and spec.is_ref:
            spec.extra["text_item_is_ref"] = True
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


def _choice_options(group_el: Any) -> list[dict[str, Any]]:
    """answerOptions group -> полный список вариантов в порядке
    документа. Каждый вариант: ``label`` (A,B,…), ``index``,
    ``text`` (полный текст) и ``items`` (_ItemSpec контента, включая
    медиа). Правильность здесь НЕ определяется — маппинг на
    <right>-ответы делается в make_question, когда известны ответы."""
    opts: list[dict[str, Any]] = []
    for p in _children(group_el, "param"):
        label = _attr(p, "name")
        if not label:
            continue
        ptype = (_attr(p, "type", "simple") or "simple").lower()
        has_items = any(_strip(c.tag) == "item" for c in list(p))
        if ptype == "content" or has_items:
            specs = _param_items(p)
            text = _clean(" ".join(
                s.value for s in specs if s.kind == C.ItemKind.TEXT))
        else:
            specs = [_ItemSpec(kind=C.ItemKind.TEXT,
                               value=_param_simple(p))]
            text = _clean(_param_simple(p))
        opts.append({"label": label, "index": len(opts),
                     "text": text, "items": specs})
    return opts


def _build_answer_spec(
        right: list[str], answer_type: str, deviation: str,
        choice_options: list[dict[str, Any]] | None = None,
        ) -> tuple[C.AnswerSpec, str | None]:
    """Возвращает (AnswerSpec, unsupported_reason|None).

    ``choice_options`` — сериализованные варианты (без items):
    label/index/text/asset_keys/correct. Правильный вариант
    определяется сопоставлением текста варианта (или его label)
    с <right>-ответами; в QUESTION-фазе варианты идут без пометки
    правильного — соответствие живёт только в AnswerSpec.extra
    (server-side, в RenderPlan не попадает)."""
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
        right_norm = {_norm_txt(r) for r in right}
        serialized: list[dict[str, Any]] = []
        choices: list[C.Choice] = []
        for opt in choice_options or []:
            is_correct = (_norm_txt(opt["text"]) in right_norm
                          or _norm_txt(opt["label"]) in right_norm)
            keys = list(opt.get("asset_keys") or ())
            serialized.append({
                "label": opt["label"],
                "index": opt["index"],
                "text": opt["text"],
                "asset_keys": keys,
                "correct": is_correct,
            })
            # Typed Choice (контракт §8.10): correct — единственный
            # источник истины reveal; asset_key — вариант-картинка.
            choices.append(C.Choice(
                id=opt["label"], text=opt["text"],
                correct=is_correct,
                asset_key=keys[0] if keys else None,
                extra={"index": opt["index"],
                       "asset_keys": keys}))
        # Полный список вариантов — в AnswerSpec.extra["choice_options"]
        # (порядок/все media); typed choices — каноническая карта
        # корректности для Engine/reveal.
        return C.AnswerSpec(
            kind=C.AnswerKind.CHOICE,
            aliases=tuple(right),
            choices=tuple(choices),
            extra={"choice_options": serialized}), None
    # point / client / unknown — невыразимо в text-окне V2.
    return C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=tuple(right)), (
        C.R_UNSUPPORTED_ANSWER_KIND)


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
        # P0.5: квоты/резервация и атомарный staging.
        self._volume_reserved = 0
        self._ram_bytes = 0
        self.quota_bytes = int(os.getenv(
            "QUIZ_SIQ_IMPORT_QUOTA_BYTES",
            str(IMPORT_QUOTA_BYTES_DEFAULT)))
        self.ram_limit = int(os.getenv(
            "QUIZ_SIQ_MAX_MEDIA_RAM_BYTES",
            str(MEDIA_RAM_LIMIT_BYTES_DEFAULT)))
        self._staged: list[tuple[Path, str]] = []  # (stage_path, storage_rel)
        self._stored_rels: set[str] = set()  # storage_rel уже записан
        self._stage_root: Path | None = None
        if self.media_dir is not None:
            self.media_dir.mkdir(parents=True, exist_ok=True)
            # Изолированный каталог импорта ВНУТРИ media_dir —
            # commit = os.replace на ту же файловую систему.
            self._stage_root = (self.media_dir / ".qt2-staging"
                                / self.digest[:16])
            self._stage_root.mkdir(parents=True, exist_ok=True)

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
            return key, C.R_ASSET_NOT_READY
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
            return key, C.R_ASSET_NOT_READY
        if not hit.archive_path:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="missing_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, C.R_ASSET_NOT_READY
        arc = hit.archive_path.replace("\\", "/")
        ext = Path(arc).suffix.lower()
        # Пустое расширение допустимо: SIQ4-пакеты хранят media без
        # суффикса (Images/Карт_1). Тип всё равно верифицируется по
        # содержимому дальше — _is_valid_image для image, ffprobe
        # для audio/video (fail-closed). Непустой запрещённый ext
        # по-прежнему отклоняется.
        if ext and ext not in _siq._ALLOWED_MEDIA_EXT:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.REJECTED,
                extra={"disallowed_ext": ext}))
            self.issues.append(C.CompatIssue(
                code="disallowed_media_ext", severity="error",
                detail=f"{req.ref} ({ext})", question_key=qkey))
            return key, C.R_ASSET_NOT_READY
        info = self.safe.get(arc) or self.safe.get(arc.replace("/", "\\"))
        if info is None:
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="missing_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, C.R_ASSET_NOT_READY
        # Резервация места ДО распаковки: file_size известен из
        # ZipInfo; при превышении квоты/диска импорт падает,
        # частичных записей нет (staging ещё не тронут).
        self._reserve(info.file_size)
        try:
            blob = self.zf.read(info)
        except Exception:  # noqa: BLE001
            blob = b""
        if not blob or len(blob) > _siq.MAX_FILE_BYTES:
            self._volume_reserved -= int(info.file_size)
            self.assets.append(C.AssetManifestEntry(
                key=key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.MISSING))
            self.issues.append(C.CompatIssue(
                code="unreadable_media", severity="error",
                detail=req.ref, question_key=qkey))
            return key, C.R_ASSET_NOT_READY
        if req.item_kind == C.ItemKind.IMAGE and not _siq._is_valid_image(blob):
            self._volume_reserved -= int(info.file_size)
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
            return key, C.R_ASSET_NOT_READY
        return self._store_blob(req, arc, blob, qkey)

    # -- storage / quota / atomic commit -------------------------------

    def _reserve(self, size: int) -> None:
        """Резервирует ``size`` байт квоты ДО чтения blob.
        Квота — накопительная по импорту (не на файл)."""
        self._volume_reserved += int(size)
        if self._volume_reserved > self.quota_bytes:
            raise SiqV2ImportError(
                "import_quota_exceeded",
                f"{self._volume_reserved}>{self.quota_bytes}")
        if self.media_dir is not None:
            try:
                free = shutil.disk_usage(self.media_dir).free
            except OSError:
                free = 0
            # Свободное место минус уже зарезервированное.
            if free - self._volume_reserved < 0:
                raise SiqV2ImportError(
                    "disk_space_low",
                    f"free={free} reserved={self._volume_reserved}")

    def _decoded_rel(self, arc: str) -> str:
        """Единая нормализация storage-имени: URL-decode + '\\'->'/' +
        NFC. Это ФАКТИЧЕСКИЙ распакованный путь (не archive_path)."""
        import unicodedata
        rel = unquote(arc.replace("\\", "/"))
        return unicodedata.normalize("NFC", rel)

    def _store_blob(self, req: _AssetReq, arc: str, blob: bytes,
                    qkey: str) -> tuple[str | None, str | None]:
        """Сохраняет проверенный blob и добавляет STORED-entry.

        - ``archive_path`` — точное имя ZIP entry (raw, может быть
          percent-encoded);
        - ``storage_path`` — фактический распакованный путь
          ``{digest[:16]}/{decoded rel}`` — digest-scope гарантирует,
          что reimport не перезаписывает assets других ревизий;
        - prepared storage path — отдельный результат Media Engine
          (Agent 02), сюда не попадает.
        """
        sha = hashlib.sha256(blob).hexdigest()
        rel_dec = self._decoded_rel(arc)
        # Единая проверка безопасности декодированного пути — и для
        # staging, и для media_files ключей (decoded '%2e%2e' —
        # тоже traversal).
        if (not rel_dec or rel_dec.startswith("/")
                or "\\" in rel_dec
                or ".." in PurePosixPath(rel_dec).parts):
            self.assets.append(C.AssetManifestEntry(
                key=req.key, kind=req.item_kind, source_ref=req.ref,
                archive_path=arc, status=C.AssetStatus.REJECTED,
                extra={"unsafe_path": True}))
            self.issues.append(C.CompatIssue(
                code="unsafe_media_path", severity="error",
                detail=req.ref, question_key=qkey))
            return req.key, C.R_ASSET_NOT_READY
        storage_rel = f"{self.digest[:16]}/{rel_dec}"
        ext = Path(arc).suffix.lower()
        already_stored = storage_rel in self._stored_rels
        if self.media_dir is not None and self._stage_root is not None:
            if not already_stored:
                # staging: tmp+os.replace внутри stage_root, финальный
                # commit — в commit_media() после успешного импорта.
                stage_path = _siq._safe_join(self._stage_root, rel_dec)
                if stage_path is None:
                    self.assets.append(C.AssetManifestEntry(
                        key=req.key, kind=req.item_kind,
                        source_ref=req.ref,
                        archive_path=arc, status=C.AssetStatus.REJECTED,
                        extra={"unsafe_path": True}))
                    self.issues.append(C.CompatIssue(
                        code="unsafe_media_path", severity="error",
                        detail=req.ref, question_key=qkey))
                    return req.key, C.R_ASSET_NOT_READY
                stage_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = stage_path.with_name(
                    stage_path.name + f".tmp-{os.getpid()}")
                tmp.write_bytes(blob)
                os.replace(tmp, stage_path)
                self._staged.append((stage_path, storage_rel))
                self._stored_rels.add(storage_rel)
        elif not already_stored:
            # bytes-API: bounded RAM.
            self._ram_bytes += len(blob)
            if self._ram_bytes > self.ram_limit:
                raise SiqV2ImportError(
                    "media_ram_limit",
                    f"{self._ram_bytes}>{self.ram_limit}")
            self.media_files[storage_rel] = blob
            self._stored_rels.add(storage_rel)
        self._check_declared_hash(arc, rel_dec, sha, qkey)
        self.assets.append(C.AssetManifestEntry(
            key=req.key, kind=req.item_kind, source_ref=req.ref,
            archive_path=arc, storage_path=storage_rel,
            mime=_siq._MIME_BY_EXT.get(ext, "application/octet-stream"),
            size=len(blob), sha256=sha,
            status=C.AssetStatus.STORED,
            extra={"prepared": False}))
        return req.key, None

    def _check_declared_hash(self, arc: str, rel_dec: str, sha: str,
                             qkey: str) -> None:
        """<files><file hash> v5: name может быть archive-путём
        (raw/encoded) или decoded — проверяем все формы."""
        candidates = {arc, rel_dec, unquote(arc)}
        declared = ""
        for cand in candidates:
            declared = (self._file_hashes.get(cand)
                        or self._file_hashes.get(cand.casefold()))
            if declared:
                break
        if declared and declared.upper() != sha.upper():
            self.issues.append(C.CompatIssue(
                code="hash_mismatch", severity="warning",
                detail=f"{rel_dec}: declared {declared[:12]}… "
                       f"actual {sha[:12]}…",
                question_key=qkey))

    def commit_media(self) -> None:
        """Atomic-ish commit: staged файлы -> финальные storage_path.
        Вызывается только после успешной сборки PackageIR."""
        if self.media_dir is None or not self._staged:
            return
        for stage_path, storage_rel in self._staged:
            final = _siq._safe_join(self.media_dir, storage_rel)
            if final is None:
                raise SiqV2ImportError(
                    "unsafe_media_path", storage_rel)
            final.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage_path, final)
        # подчистить опустевшие каталоги staging (root удаляем,
        # если пуст — следующий импорт создаст заново).
        if self._stage_root is not None:
            for dirpath, dirnames, filenames in os.walk(
                    self._stage_root, topdown=False):
                for d in dirnames:
                    p = Path(dirpath) / d
                    try:
                        p.rmdir()
                    except OSError:
                        pass
            try:
                self._stage_root.rmdir()
                self._stage_root.parent.rmdir()
            except OSError:
                pass

    def abort_media(self) -> None:
        """Cleanup при ошибке/cancellation: удаляем ТОЛЬКО staging-
        каталог этого импорта (уникален по digest)."""
        if self._stage_root is None:
            return
        shutil.rmtree(self._stage_root, ignore_errors=True)
        try:
            self._stage_root.parent.rmdir()
        except OSError:
            pass

    # -- content items ---------------------------------------------------

    # fail-closed flags -> канонические reason codes (§12.3).
    # detail сохраняет исходную семантику (тип/значение) в CompatIssue.
    _FLAG_REASONS: ClassVar[dict[str, Any]] = {
        "unknown_atom": (C.R_UNSUPPORTED_MEDIA_KIND, "atom_type"),
        "unknown_item_type": (C.R_UNSUPPORTED_MEDIA_KIND, None),
        "unknown_placement": (C.R_UNSUPPORTED_MECHANIC, None),
        "media_item_without_ref": (C.R_INVALID_QUESTION, None),
        "empty_media_item": (C.R_INVALID_QUESTION, None),
        "text_item_is_ref": (C.R_INVALID_QUESTION, None),
    }

    def _build_items(self, specs: list[_ItemSpec],
                     qkey: str, media_counter: list[int]
                     ) -> tuple[tuple[C.ContentItem, ...],
                                list[tuple[str, str]]]:
        """-> (items, problems). problems — (canonical_reason, detail)
        пары; detail — человекочитаемая специфика для diagnostics."""
        items: list[C.ContentItem] = []
        problems: list[tuple[str, str]] = []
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
                if reason:
                    problems.append((reason, req.ref))
            # fail-closed: неизвестная семантика item/atom — точный
            # compatibility reason, вопрос не может остаться active.
            for flag, (code, _detail_key) in self._FLAG_REASONS.items():
                if flag in spec.extra:
                    detail = spec.extra.get(flag)
                    if flag == "unknown_atom":
                        detail = (f"atom:{spec.extra.get('atom_type', '?')}"
                                  f" value={str(detail)[:60]}")
                    elif flag in {"unknown_item_type",
                                  "unknown_placement"}:
                        detail = f"{flag.split('_')[1]}:{detail}"
                    else:
                        detail = f"{flag} value={str(value)[:60]}"
                    problems.append((code, detail))
            if spec.kind == C.ItemKind.HTML:
                # HTML/interactive контент — вне playable scope (§12.1),
                # но item сохраняется в IR без потери семантики.
                problems.append((C.R_UNSUPPORTED_MEDIA_KIND,
                                 f"html_item value={str(value)[:60]}"))
            if "invalid_duration" in spec.extra:
                self.issues.append(C.CompatIssue(
                    code="invalid_duration", severity="warning",
                    detail=f"{spec.extra['invalid_duration']}",
                    question_key=qkey))
            placement = spec.placement or (
                C.Placement.BACKGROUND
                if spec.kind == C.ItemKind.AUDIO else C.Placement.SCREEN)
            item_extra = dict(spec.extra)
            items.append(C.ContentItem(
                kind=spec.kind, value=value, asset_key=asset_key,
                duration_ms=spec.duration_ms, placement=placement,
                wait_for_finish=spec.wait_for_finish,
                parallel_group=spec.parallel_group,
                extra=item_extra))
        return tuple(items), problems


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
        "choice_options": [],
        "unknown_params": [],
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
                out["choice_options"] = _choice_options(p)
                out["choice_labels"] = [o["label"]
                                        for o in out["choice_options"]]
            elif pname not in _KNOWN_V5_PARAMS:
                # Неизвестный значимый param — fail-closed (§12.1/§12.3);
                # исходное значение сохранено в params_raw/extra.
                out["unknown_params"].append(pname or "?")
    # Варианты choice — часть QUESTION-контента: все пункты попадают в
    # QUESTION RenderPlan БЕЗ пометки правильного (correct живёт
    # только в AnswerSpec.extra — server-side).
    for opt in out["choice_options"]:
        for spec in opt["items"]:
            tagged = _ItemSpec(
                kind=spec.kind, value=spec.value, is_ref=spec.is_ref,
                duration_ms=spec.duration_ms, placement=spec.placement,
                wait_for_finish=spec.wait_for_finish,
                parallel_group=spec.parallel_group,
                extra={**spec.extra, "choice_option": opt["label"],
                       "choice_index": opt["index"]})
            out["q_specs"].append(tagged)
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
        except Exception:  # noqa: BLE001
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
    """Обёртка: создаёт _Importer, при любой ошибке/cancellation
    чистит staging-каталог (P0.5 cleanup)."""
    imp = _Importer(zf, safe, digest, source_name, media_dir)
    if imp.index._ambiguous_norms:
        imp.warnings.append(
            f"ambiguous_archive_entries:"
            f"{len(imp.index._ambiguous_norms)}")
    try:
        return _import_body(imp, zf, safe, digest=digest,
                            source_name=source_name)
    except BaseException:
        imp.abort_media()
        raise


def _import_body(imp: _Importer,
                 zf: zipfile.ZipFile,
                 safe: dict[str, zipfile.ZipInfo], *,
                 digest: str, source_name: str
                 ) -> SiqV2ImportResult:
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
        ref = logo_ref.removeprefix("@")
        hit = imp.index.resolve(ref)
        if hit.archive_path:
            arc = hit.archive_path.replace("\\", "/")
            key = f"{package_key}/logo"
            info = safe.get(arc)
            blob = b""
            if info is not None:
                imp._reserve(info.file_size)
                try:
                    blob = zf.read(info)
                except Exception:  # noqa: BLE001
                    blob = b""
            if not blob and info is not None:
                imp._volume_reserved -= int(info.file_size)
            if blob:
                req = _AssetReq(key=key, item_kind=C.ItemKind.IMAGE,
                                ref=ref, is_ref=True)
                stored_key, reason = imp._store_blob(req, arc, blob, "")
                if stored_key and reason is None:
                    logo_key = key
                else:
                    imp.issues.append(C.CompatIssue(
                        code="missing_media", severity="warning",
                        detail=f"logo:{ref}"))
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
            choice_options = parsed["choice_options"]
            unknown_params = parsed["unknown_params"]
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
            choice_options = []
            unknown_params = []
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
        if not right and version_is5:
            # SIQ5-вариант: <right><answer/></right> пуст, но param
            # name="answer" type=content несёт канонический текст
            # ответа (тот же, что показывается на reveal). Его
            # текстовые items становятся aliases; медиа-ответы
            # не типизируемы и остаются empty_answer.
            right = [s.value.strip() for s in a_specs
                     if s.kind == C.ItemKind.TEXT and s.value.strip()]
        auth_l, src_l, comments, showman = _info_entries(
            qelem, ancestors(qelem), g_authors, g_sources)

        media_counter = [0]
        q_items, q_problems = imp._build_items(
            q_specs, qkey, media_counter)

        # choice options: asset_keys уже известны после _build_items.
        serialized_options: list[dict[str, Any]] = []
        for opt in choice_options:
            keys = tuple(
                it.asset_key for it in q_items
                if it.extra.get("choice_index") == opt["index"]
                and it.asset_key)
            serialized_options.append({
                "label": opt["label"], "index": opt["index"],
                "text": opt["text"], "asset_keys": list(keys)})

        answer_spec, ans_unsupported = _build_answer_spec(
            right, answer_type, deviation,
            choice_options=serialized_options)

        a_specs_eff = list(a_specs)
        # ANSWER-фаза обязательна post-close для playable-вопроса с
        # right-ответами: при отсутствии answer-scenario контента
        # синтезируем reveal-only item (canonical display text).
        # Для неплейable kinds reveal всё равно строится из IR —
        # сохранение семантики важнее playable admission.
        if right and not a_specs_eff:
            try:
                reveal = C.answer_display_text(answer_spec)
            except Exception:  # noqa: BLE001
                reveal = ""
            if not reveal:
                reveal = right[0]
            a_specs_eff.append(_ItemSpec(
                kind=C.ItemKind.TEXT, value=reveal,
                extra={"synthetic_answer_reveal": True}))
        a_items, a_problems = imp._build_items(
            a_specs_eff, qkey, media_counter)

        phases: list[C.Phase] = []
        if q_items:
            phases.append(C.Phase(kind=C.PhaseKind.QUESTION,
                                  items=q_items))
        if a_items:
            phases.append(C.Phase(kind=C.PhaseKind.ANSWER,
                                  items=a_items))
        # P0.6: showman_comments — ТОЛЬКО серверные метаданные
        # (QuestionIR.showman_comments). Автоматической публичной
        # EXPLANATION-фазы из них НЕ создаём.

        cost = _question_cost(qelem)
        if cost is None:
            # v5: price может быть param name="price" (simple-значение).
            for p in params_raw:
                if p.get("name") == "price":
                    try:
                        cost = int(str(p.get("value") or "").strip())
                    except (TypeError, ValueError):
                        cost = None
                    break
        price_attr = _attr(qelem, "price")

        diagnostics: list[str] = []
        # reasons — канонические §12.3 коды (dedup, порядок-first-wins);
        # reason_details — первая человекочитаемая деталь на код.
        reasons: list[str] = []
        reason_details: dict[str, str] = {}

        def flag(code: str, detail: str = "") -> None:
            if code not in reasons:
                reasons.append(code)
                reason_details[code] = detail or code
            if detail:
                diagnostics.append(detail)

        # --- классификация (canonical reason codes §12.3) --------
        if cost == -1:
            flag(C.R_INVALID_QUESTION, "price=-1 (empty question slot)")
        if qtype not in _PLAYABLE_QTYPES:
            if qtype in _KNOWN_MECHANIC_QTYPES:
                up = _QTYPE_UPGRADED.get(qtype, qtype)
                flag(C.R_UNSUPPORTED_MECHANIC,
                     f"question type {qtype!r} -> {up!r} "
                     "(меняет механику)")
            else:
                flag(C.R_UNSUPPORTED_QTYPE, f"question type {qtype!r}")
        if has_script:
            flag(C.R_UNSUPPORTED_MEDIA_KIND, "custom <script> scenario")
        if saw_group:
            flag(C.R_UNSUPPORTED_MECHANIC,
                 "v4 groupStart/groupEnd choice atoms")
        if unknown_params:
            flag(C.R_UNSUPPORTED_MECHANIC,
                 f"unknown v5 params: {', '.join(unknown_params)}")
        if ans_unsupported:
            flag(ans_unsupported, f"answerType={answer_type!r}")
        # Playable admission (§12.1): kind обязан быть в
        # PLAYABLE_ANSWER_KINDS. IR-семантика (NumericRule/Choice)
        # сохранена выше — отказ только на уровне playable.
        if (answer_spec.kind not in C.PLAYABLE_ANSWER_KINDS
                and C.R_ANSWER_KIND_NOT_PLAYABLE not in reasons):
            flag(C.R_ANSWER_KIND_NOT_PLAYABLE,
                 f"answer kind {answer_spec.kind.value} "
                 "not in playable scope")
        if not right:
            flag(C.R_EMPTY_ANSWER, "no right answers")
        # Без полноценной QUESTION-фазы вопрос не playable.
        if not q_items:
            flag(C.R_MISSING_PHASE, "no question content items")
        for code, detail in q_problems + a_problems:
            flag(code, detail)
        # Итоговый status = пересечение уровней (§12.2): любой
        # unsupported-код -> unsupported; иначе любой отказ ->
        # excluded; иначе active (playable решает preflight 07).
        _UNSUPPORTED_CODES = {
            C.R_UNSUPPORTED_QTYPE, C.R_UNSUPPORTED_MECHANIC,
            C.R_UNSUPPORTED_ANSWER_KIND, C.R_ANSWER_KIND_NOT_PLAYABLE,
            C.R_UNSUPPORTED_MEDIA_KIND,
        }
        if any(c in _UNSUPPORTED_CODES for c in reasons):
            status = "unsupported"
        elif reasons:
            status = "excluded"
        else:
            status = "active"
        # media-only / text diagnostics — только QUESTION-фаза:
        # synth answer-reveal не должен маскировать media-only вопрос.
        has_text = any(i.kind == C.ItemKind.TEXT and i.value.strip()
                       for i in q_items)
        has_media = any(i.kind != C.ItemKind.TEXT for i in q_items)
        if has_media and not has_text:
            diagnostics.append("media_only_question")
        if answer_type and answer_type.lower() == "select":
            diagnostics.append("choice_answer_type")
            if not choice_labels:
                diagnostics.append("select_without_options")
        elif choice_options:
            diagnostics.append("choice_options_without_select")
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
        # Полный diagnostic report: ОДИН CompatIssue на каждый
        # канонический reason code вопроса (не склейка в одну строку).
        if status != "active":
            severity = ("error" if status == "unsupported"
                        else "warning")
            for code in reasons:
                imp.issues.append(C.CompatIssue(
                    code=code, severity=severity,
                    detail=reason_details.get(code, code),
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

    # Single-message модель: последовательные wait_for_finish media
    # без parallel_group получают синтетическую группу ``__seqN`` —
    # AssetPipeline компонует их в один файл (порядок/тайминг
    # сохраняются внутри композиции), resolver эмитит один attach.
    pack = _assign_seq_groups(pack)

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

    # P0.5: commit staged media только после успешной сборки IR.
    imp.commit_media()
    return SiqV2ImportResult(
        package=pack, assets=tuple(imp.assets), report=report,
        media_files=imp.media_files, source_name=source_name)


_SEQ_MEDIA_KINDS = (C.ItemKind.IMAGE, C.ItemKind.AUDIO, C.ItemKind.VIDEO)


def _is_seq_candidate(item: C.ContentItem) -> bool:
    """Элемент последовательной media-последовательности:
    media с asset_key, wait_for_finish, без parallel_group."""
    return (item.kind in _SEQ_MEDIA_KINDS and bool(item.asset_key)
            and item.parallel_group is None and item.wait_for_finish)


def _assign_seq_groups_to_phase(phase: C.Phase) -> C.Phase:
    """Runs of >=2 подряд идущих seq-кандидатов -> parallel_group
    ``__seqN`` (уникально внутри фазы). Любой другой элемент
    (text, grouped media, non-wait_for_finish) разрывает run —
    семантика порядка не переиначивается."""
    items = list(phase.items)
    out: list[C.ContentItem] = []
    run: list[C.ContentItem] = []
    run_no = 0
    au_no = 0

    def flush() -> None:
        nonlocal run, run_no, au_no
        if len(run) >= 2:
            run_no += 1
            g = f"__seq{run_no}"
            for m in run:
                out.append(replace(
                    m, parallel_group=g,
                    extra={**m.extra, "qt2_seq": True}))
        elif len(run) == 1 and run[0].kind == C.ItemKind.AUDIO:
            # Одиночное аудио -> ``__auN``: AssetPipeline компонует
            # его в MP4 с нейтральной обложкой (CV2 unified renderer —
            # audio никогда не идёт внешним attachment над карточкой).
            au_no += 1
            m = run[0]
            out.append(replace(
                m, parallel_group=f"__au{au_no}",
                extra={**m.extra, "qt2_au_cover": True}))
        else:
            out.extend(run)
        run = []

    for it in items:
        if _is_seq_candidate(it):
            run.append(it)
        else:
            flush()
            out.append(it)
    flush()
    if len(out) == len(items) and all(
            a is b for a, b in zip(out, items)):
        return phase
    return replace(phase, items=tuple(out))


def _assign_seq_groups(pack: C.PackageIR) -> C.PackageIR:
    """Проставить __seq группы последовательным media всех фаз
    всех вопросов пакета (single-message playback model)."""
    changed = False

    def fix_question(q: C.QuestionIR) -> C.QuestionIR:
        nonlocal changed
        phases = []
        q_changed = False
        for ph in q.phases:
            new_ph = _assign_seq_groups_to_phase(ph)
            if new_ph is not ph:
                changed = True
                q_changed = True
            phases.append(new_ph)
        return replace(q, phases=tuple(phases)) if q_changed else q

    new_rounds = []
    for r in pack.rounds:
        new_themes = []
        for t in r.themes:
            new_qs = tuple(fix_question(q) for q in t.questions)
            new_themes.append(replace(t, questions=new_qs))
        new_rounds.append(replace(r, themes=tuple(new_themes)))
    if not changed:
        return pack
    return replace(pack, rounds=tuple(new_rounds))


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
