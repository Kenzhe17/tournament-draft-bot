"""Smart Answers — L2 deterministic equivalents.

Generates candidate aliases from canonical/alias text using ONLY
verified rules (docs: ANSWER_CLASSES.md §2, amendment G numeric
safety). Every candidate carries provenance ``layer="L2"`` + rule id.
Generators NEVER decide acceptance — the compiler validates each
candidate (dedupe, class guards, collisions) before it enters the
AcceptedAnswerSet.

Scope P0: RU + EN number words, date format variants, version/edition
surface variants, verified transliteration (reuses engine._TRANSIT).
Kazakh number-word table is present but GATED behind
``KZ_WORDS_ENABLED=False`` until linguistic validation (owner
amendment 1).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from services.quiz_time.engine import _TRANSIT  # verified RU/KZ->LAT
from services.quiz_time.v2.smart import normalize as N

# Owner amendment: Kazakh linguistic tables require validated coverage
# before activation. Flip only after native review + TEST_MATRIX G4.
KZ_WORDS_ENABLED = False

MAX_CANDIDATES_PER_ALIAS = 24


@dataclass(frozen=True)
class Candidate:
    text: str
    rule: str


# ------------------------------------------------------------ number words

_ONES_RU = ["ноль", "один", "два", "три", "четыре", "пять", "шесть",
            "семь", "восемь", "девять", "десять", "одиннадцать",
            "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
            "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS_RU = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят",
            "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
_HUNDREDS_RU = ["", "сто", "двести", "триста", "четыреста", "пятьсот",
                "шестьсот", "семьсот", "восемьсот", "девятьсот"]

_ONES_EN = ["zero", "one", "two", "three", "four", "five", "six",
            "seven", "eight", "nine", "ten", "eleven", "twelve",
            "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
            "eighteen", "nineteen"]
_TENS_EN = ["", "", "twenty", "thirty", "forty", "fifty", "sixty",
            "seventy", "eighty", "ninety"]

_ONES_KZ = ["нөл", "бір", "екі", "үш", "төрт", "бес", "алты", "жеті",
            "сегіз", "тоғыз", "он", "он бір", "он екі", "он үш",
            "он төрт", "он бес", "он алты", "он жеті", "он сегіз",
            "он тоғыз"]
_TENS_KZ = ["", "", "жирма", "отыз", "қырық", "елу", "алтпыс",
            "жетпіс", "сексен", "тоқсан"]
_HUNDREDS_KZ = ["", "жүз", "екі жүз", "үш жүз", "төрт жүз",
                "бес жүз", "алты жүз", "жеті жүз", "сегіз жүз",
                "тоғыз жүз"]


def _ru_words(n: int) -> list[str]:
    """Cardinal RU forms for 0..999 (no ordinal — amendment G:
    ordinals are NOT interchangeable with cardinals)."""
    if n < 0 or n > 999:
        return []
    out: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        out.append(_HUNDREDS_RU[h])
    t, o = divmod(rem, 10)
    if t == 1:
        out.append(_ONES_RU[rem])          # 10..19 as one word
    else:
        if t:
            out.append(_TENS_RU[t])
        if o:
            out.append(_ONES_RU[o])
    if not out:
        return ["ноль"]
    return [" ".join(out)]


def _en_words(n: int) -> list[str]:
    if n < 0 or n > 999:
        return []
    out: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        out.append(_ONES_EN[h] + " hundred")
    t, o = divmod(rem, 10)
    if t == 1:
        out.append(_ONES_EN[rem])
    else:
        if t:
            w = _TENS_EN[t]
            if o:
                out.append(f"{w}-{_ONES_EN[o]}")   # twenty-one
            else:
                out.append(w)
        elif o:
            out.append(_ONES_EN[o])
    if not out:
        return ["zero"]
    return [" ".join(out)]


def _kz_words(n: int) -> list[str]:
    """KZ cardinals 0..999 — GATED, not emitted while
    KZ_WORDS_ENABLED=False."""
    if not KZ_WORDS_ENABLED or n < 0 or n > 999:
        return []
    out: list[str] = []
    h, rem = divmod(n, 100)
    if h:
        out.append(_HUNDREDS_KZ[h])
    t, o = divmod(rem, 10)
    if t == 1:
        out.append(_ONES_KZ[rem])
    else:
        if t:
            out.append(_TENS_KZ[t])
        if o:
            out.append(_ONES_KZ[o])
    return [" ".join(out)] if out else ["нөл"]


# ------------------------------------------------------------ detection

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?\d+[.,]\d+$")

# Version-ish: v1.2, 2.0, CS2 handled separately (has letters).
_VERSION_RE = re.compile(r"(?i)^(v|ver|version)?\s*\d+(\.\d+)*\s*[a-z]?$")

# Date-ish: contains date separators or month names.
_DATE_SEP_RE = re.compile(r"\d{1,4}[./\-]\d{1,2}([./\-]\d{2,4})?")
_MONTHS = re.compile(
    r"(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йя]\w*|июн\w*|июл\w*|"
    r"август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*|"
    r"january|february|march|april|may|june|july|august|september|"
    r"october|november|december|q[1-4])", re.IGNORECASE)


@dataclass(frozen=True)
class AnswerClass:
    name: str
    negation_sensitive: bool = False


_NEGATION_RE = re.compile(
    r"(^|\s)(не|нет|no|not|without|без|никогда|never)(\s|$|[,.!?])",
    re.IGNORECASE)


def classify(norm: N.NormalizedForm, *,
             answer_kind: str = "aliases") -> AnswerClass:
    """Compiler-side class assignment (ANSWER_CLASSES.md §1).
    Heuristic + kind-aware; organizer override lands in P2 via
    Library. ``multi_element`` is NOT inferred from word count alone
    (amendment F)."""
    s = norm.surface
    neg = bool(_NEGATION_RE.search(s))
    if not s:
        return AnswerClass("free_text", neg)
    # numeric / number_word / version / date / short_id
    if _INT_RE.match(s) or _DEC_RE.match(s):
        digits = s.lstrip("+-").replace(",", "").replace(".", "")
        # leading-zero integers are identifiers, not quantities
        # (007 != seven) — amendment G.
        intpart = s.lstrip("+-").split(".")[0].split(",")[0]
        if _INT_RE.match(s) and len(intpart) > 1 \
                and intpart.startswith("0"):
            return AnswerClass("short_id", neg)
        if len(digits) <= 2 and not _DEC_RE.match(s):
            # 0-99 ambiguous quantity/id — still `number`: word forms
            # are numeric-equal, and 42->«сорок два» is desired.
            return AnswerClass("number", neg)
        return AnswerClass("number", neg)
    if norm.punct_class in ("version", "date"):
        return AnswerClass(norm.punct_class, neg)
    if norm.punct_class == "numeric":
        return AnswerClass("number", neg)
    # word-form numbers: whole surface is a known number word seq
    words = set(s.split())
    known_num = (set(_ONES_RU + _TENS_RU + _HUNDREDS_RU[1:] +
                     [w for w in _ONES_EN + _TENS_EN if w] +
                     _ONES_EN[:20]) |
                 {"сто", "двести", "триста", "четыреста", "пятьсот",
                  "шестьсот", "семьсот", "восемьсот", "девятьсот",
                  "один", "одна", "одно", "два", "две", "три", "четыре",
                  "пять", "шесть", "семь", "восемь", "девять", "десять",
                  "одиннадцать", "двенадцать", "тринадцать",
                  "четырнадцать", "пятнадцать", "шестнадцать",
                  "семнадцать", "восемнадцать", "девятнадцать",
                  "двадцать", "тридцать", "сорок", "пятьдесят",
                  "шестьдесят", "семьдесят", "восемьдесят",
                  "девяносто", "hundred", "тысяча", "тысячи",
                  "тысяч", "million", "миллион", "миллиона",
                  "миллионов", "миллиард"})
    if words and words <= known_num:
        return AnswerClass("number_word", neg)
    if _DATE_SEP_RE.search(s) or _MONTHS.search(s):
        return AnswerClass("date", neg)
    if answer_kind == "composite":
        return AnswerClass("multi_element", neg)
    if len(norm.compact) <= 4 and not " " in s:
        return AnswerClass("short_id", neg)
    if len(s.split()) >= 2 and norm.script in (
            N.Script.CYRILLIC, N.Script.LATIN, N.Script.MIXED,
            N.Script.KAZAKH_EXTENDED):
        # multiword text — proper_name vs free_text vs term decided
        # conservatively: term only for known acronym-ish shapes;
        # else free_text (proper_name reserved for capitalized
        # source — norm/1 casefolds, so P0 cannot distinguish; class
        # stays free_text, typo policy = strictest anyway).
        return AnswerClass("free_text", neg)
    return AnswerClass("free_text", neg)


# ------------------------------------------------------------ generators

def _int_to_words_variants(n: int) -> list[Candidate]:
    """RU + EN cardinal word forms for integer n (0..999 per table;
    thousands composed for RU up to 999_999_999 conservatively —
    actually cap at 999 to keep patterns small; larger ints rely on
    pack aliases)."""
    if n < 0 or n > 999:
        return []
    out: list[Candidate] = []
    for w in _ru_words(n):
        out.append(Candidate(w, "num_word_ru"))
        # compact form «сорокдва» — players drop the space.
        out.append(Candidate(w.replace(" ", ""), "num_word_ru_compact"))
    for w in _en_words(n):
        out.append(Candidate(w, "num_word_en"))
        out.append(Candidate(w.replace(" ", ""), "num_word_en_compact"))
        out.append(Candidate(w.replace("-", " "), "num_word_en_nohyphen"))
    for w in _kz_words(n):
        out.append(Candidate(w, "num_word_kz"))
        out.append(Candidate(w.replace(" ", ""), "num_word_kz_compact"))
    return out


def _word_to_int(text: str) -> int | None:
    """Parse a pure number-word phrase back to int (RU/EN, gated KZ).
    Returns None when not purely numeric words."""
    t = N.normalize(text).surface
    if not t:
        return None
    toks = t.split()
    total = 0
    current = 0
    matched = True
    unit = {w: i for i, w in enumerate(_ONES_RU)}
    unit.update({w: i for i, w in enumerate(_ONES_EN)})
    tens = {w: i * 10 for i, w in enumerate(_TENS_RU) if w}
    tens.update({w: i * 10 for i, w in enumerate(_TENS_EN) if w})
    hundreds = {w: i * 100 for i, w in enumerate(_HUNDREDS_RU) if w}
    # EN "one hundred" style: hundred as separate token.
    for tok in toks:
        tok = tok.rstrip(".")
        if tok in unit:
            current += unit[tok]
        elif tok in tens:
            current += tens[tok]
        elif tok in hundreds:
            current += hundreds[tok]
        elif tok == "hundred":
            current = (current or 1) * 100
        elif tok in ("тысяча", "тысячи", "тысяч"):
            total += (current or 1) * 1000
            current = 0
        elif tok in ("million", "миллион", "миллиона", "миллионов"):
            total += (current or 1) * 1_000_000
            current = 0
        elif tok in ("миллиард", "миллиарда", "миллиардов"):
            total += (current or 1) * 1_000_000_000
            current = 0
        elif re.fullmatch(r"\d+", tok):
            # mixed word+digit («сорок 2») — treat digit literally.
            current += int(tok)
        else:
            matched = False
            break
    if not matched:
        return None
    return total + current


# Kazakh-specific letters whose _TRANSIT targets COLLIDE with other
# letters (ұ/ү->u=Russian у, ң->n=н, і->i=и, ә->a=а, ғ->g=г). Any
# transliteration involving them is ambiguous — «бүлік» and «бulik»
# would share a surface — so candidates are disabled unless a human
# verifies the specific question (L3 organizer alias, P2+).
_KZ_AMBIGUOUS = re.compile(r"[қғұүңіә]")


def _translit_unambiguous(text: str) -> bool:
    """True iff every distinct char in ``text`` maps to a DISTINCT
    non-empty Latin target under _TRANSIT. Catches many-to-one
    collapses (й/ы->y, и/і->i, …) and silent deletions mixing."""
    seen: dict[str, str] = {}
    for ch in text:
        tgt = ch.translate(_TRANSIT)
        if tgt == ch:          # already latin/digit/punct — fine
            continue
        if not tgt:            # ъ/ь deletion is standard, allow
            continue
        prev = seen.get(tgt)
        if prev is not None and prev != ch:
            return False
        seen[tgt] = ch
    return True


def _translit_variants(text: str) -> list[Candidate]:
    """Verified transliteration via engine._TRANSIT table — produces
    ONE deterministic LAT surface per input (the table is a function,
    not a generator of alternatives).

    Ambiguity policy (owner P0): KZ-specific letters disable the
    candidate outright; remaining Cyrillic must map injectively —
    distinct source chars may not collapse to the same Latin target.
    """
    if not re.search(r"[а-яёқғұүңіә]", text):
        return []
    if _KZ_AMBIGUOUS.search(text) or not _translit_unambiguous(text):
        return []
    out = []
    # _TRANSIT is a str.maketrans table (ord->str); input is already
    # casefolded norm surface so lowercase keys apply directly.
    lat = text.translate(_TRANSIT)
    if lat != text:
        out.append(Candidate(lat, "translit_table"))
        out.append(Candidate(lat.replace(" ", ""), "translit_table_compact"))
    return out


_MONTH_RU = {
    "января": "01", "февраля": "02", "марта": "03", "апреля": "04",
    "мая": "05", "июня": "06", "июля": "07", "августа": "08",
    "сентября": "09", "октября": "10", "ноября": "11", "декабря": "12",
    "январь": "01", "февраль": "02", "март": "03", "апрель": "04",
    "май": "05", "июнь": "06", "июль": "07", "август": "08",
    "сентябрь": "09", "октябрь": "10", "ноябрь": "11", "декабрь": "12",
}
_MONTH_EN = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11",
    "december": "12",
}


def _date_variants(text: str) -> list[Candidate]:
    """Enumerated date-format equivalents ONLY (never fuzzy):
    «5 мая 1945» <-> «05.05.1945» <-> «1945-05-05». Requires full
    parse; ambiguous/unparseable -> no candidates."""
    t = N.normalize(text).surface
    if not t:
        return []
    out: list[Candidate] = []
    # «D месяц YYYY» / «D месяц» (year optional -> cannot safely emit
    # numeric without year; still emit day-month numeric if year absent
    # is ambiguous -> require year for numeric form)
    m = re.fullmatch(
        r"(\d{1,2})\s+([а-яёa-z]+)\s+(\d{4})", t)
    if m:
        d, mon_raw, y = int(m.group(1)), m.group(2), m.group(3)
        mon = _MONTH_RU.get(mon_raw) or _MONTH_EN.get(mon_raw)
        if mon and 1 <= d <= 31:
            out.append(Candidate(f"{d:02d}.{mon}.{y}", "date_fmt_dmy"))
            out.append(Candidate(f"{d}.{int(mon)}.{y}", "date_fmt_dmy_nopad"))
            out.append(Candidate(f"{y}-{mon}-{d:02d}", "date_fmt_ymd"))
            out.append(Candidate(f"{y}/{mon}/{d}", "date_fmt_ymd_slash"))
            return out
    # numeric dates: normalize separator variants of the SAME date.
    m = re.fullmatch(r"(\d{1,2})[./\-](\d{1,2})[./\-](\d{2,4})", t)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if len(m.group(3)) == 2:
            y = 2000 + y if y < 50 else 1900 + y
        # assume D.M.Y (RU convention); emit ISO + slash + dot variants
        if 1 <= a <= 31 and 1 <= b <= 12:
            out.append(Candidate(f"{a:02d}.{b:02d}.{y}", "date_fmt_dmy"))
            out.append(Candidate(f"{y}-{b:02d}-{a:02d}", "date_fmt_ymd"))
            out.append(Candidate(f"{a}/{b}/{y}", "date_fmt_dmy_slash"))
            out.append(Candidate(f"{a}.{b}.{str(y)[2:]}",
                                 "date_fmt_dmy_2dig"))
    return out


def generate_candidates(text: str, cls: AnswerClass) -> list[Candidate]:
    """L2 candidates for one accepted string. Class-gated per
    ANSWER_CLASSES.md; returns [] for classes with no L2 policy."""
    norm = N.normalize(text)
    if not norm.surface:
        return []
    cands: list[Candidate] = []
    seen = {norm.key}

    def add(c: Candidate) -> None:
        if len(cands) >= MAX_CANDIDATES_PER_ALIAS:
            return
        k = N.normalize(c.text).key
        if not k or k in seen:
            return
        seen.add(k)
        cands.append(c)

    if cls.name in ("number", "number_word"):
        n = _word_to_int(norm.surface)
        if n is not None and 0 <= n <= 999:
            add(Candidate(str(n), "num_digits"))
            for c in _int_to_words_variants(n):
                add(c)
        m = _INT_RE.match(norm.surface.replace(" ", ""))
        if m:
            try:
                n = int(m.group(0))
            except ValueError:
                n = None
            if n is not None and 0 <= n <= 999:
                for c in _int_to_words_variants(n):
                    add(c)
        # decimal: keep exact, add word form of int part only when
        # fraction is zero — decimals are NOT word-expandable.
    if cls.name == "date":
        for c in _date_variants(norm.surface):
            add(c)
    if cls.name in ("proper_name", "term", "free_text", "multi_element"):
        for c in _translit_variants(norm.surface):
            add(c)
    # version: surface variants only (v-prefix optional, spacing) —
    # edition semantics NEVER generated (CS2 != CS:GO).
    if cls.name == "version":
        s = norm.surface
        m = re.fullmatch(r"(v|ver|version)\s*(.+)", s)
        if m:
            add(Candidate(m.group(2).strip(), "version_strip_prefix"))
        if re.fullmatch(r"[a-z]+\d+[a-z]*", s.replace(" ", "")):
            spaced = re.sub(r"([a-z]+)(\d+)", r"\1 \2",
                            s.replace(" ", ""))
            if spaced != s:
                add(Candidate(spaced, "version_space_split"))
    return cands
