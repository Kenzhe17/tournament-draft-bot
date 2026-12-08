"""Explicit unsafe-spec exclusions for the LEGACY answer contract.

WM-2 corpus gate (``scripts/qt2_corpus_diff.py``) found 27
``misses_admitted`` against the production SIQ corpus — all under the
legacy flex contract (``QT2_ANSWER_CONTRACT`` unset). Each miss is a
spec whose accepted-answer surface cannot be hidden by AutoMod
coverage without either (a) the engine accepting messages that are
not the answer (short/subsequence aliases like ``i``, ``Ра``,
``Томь``, ``GTA 5`` inside a long sentence) or (b) legitimate answer
variants (transliteration ``Мортал Комбат``↔``Mortal Kombat``,
separator variants ``x``/``–``/``_`` in CS commands, parenthesized
forms) that the coverage regexes cannot express safely.

These specs are excluded from admission — ``build_answer_coverage``
returns ``rejected`` for them, which fails closed through the same
``automod_uncoverable`` path as every other uncoverable spec. The
questions simply never become playable; nothing is weakened.

The exclusion applies ONLY to the legacy contract. Under
``QT2_ANSWER_CONTRACT=wm-2`` the whole-message artifact makes engine
matching and AutoMod hiding the same compiled patterns, so these
specs are safe again and stay playable — the wm-2 early return in
``build_answer_coverage`` runs before this registry is consulted.

Keys are ``spec_fingerprint`` — a content-derived sha256 over the
canonical AnswerSpec fields, stable across re-imports (unlike
``question_key``, which may be a random UUID per import).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

# fingerprint -> human-readable exclusion reason
EXCLUDED_SPECS: dict[str, str] = {
    # rev4 fp_10640 q90 — 'Splir/Сплит' accepted via translit/fuzzy,
    # AutoMod cannot hide the variant without false positives.
    "32e4f7f74977a4beea2063c0175864b794bcb9a614fb1c333536cc8bb4bfd5c7":
        "legacy_translit_variant_uncoverable",
    # rev6 fp_10677 q110 — alias 'Ра' substring-matches inside
    # unrelated words ('FJØRA - Déjà Vu').
    "f76c36686352819d3026a1c1ede28f8c6f24ca8f3a2ff07afaafb43ff53640fa":
        "unsafe_short_alias_substring",
    # rev17 fp_11826 q23 — 'Томь' prefix-matches 'Том' inside
    # 'Том и Джерри' / 'Том Реддл'.
    "0c5c04f61aacb72447fef4fd0eec2fcac359b37ec700268a2840039ecf49eb47":
        "unsafe_prefix_alias_substring",
    # rev23 fp_12783 q198 — 'Мортал Комбат' transliteration of
    # 'Mortal Kombat' not coverable by legacy flex patterns.
    "7d01d7c16ca3818e333471da3b9ddbdc09d38ef646b47e885db9afc9dc927bd3":
        "legacy_translit_variant_uncoverable",
    # rev41 fp_27358 q12 — 'GTA 5' matched inside a long descriptive
    # message ('Чоп/Чопер (франклина из гта 5)').
    "49ae3b69f2b784e60f27ea0f77f413104b1e8180978d81273d9af5743e4d8941":
        "unsafe_subsequence_in_long_message",
    # rev51 fp_4673 q19 — 'Кіт-пес' (Ukrainian і) variant of 'Кит'.
    "c82f599f98e794b9b90310806844c6fdaca772ec87cc6ae681428f3b2933a634":
        "legacy_translit_variant_uncoverable",
    # rev53 fp_5002 q91 — 'Эмпресс' transliteration of 'Empress'.
    "e20580a4fd5e7d7f702dc268c355b58150f9c540669e139be28e2013fd873622":
        "legacy_translit_variant_uncoverable",
    # rev55 fp_5141 q3 — 'PES'~'пес' matches inside the phrase
    # 'Шкодливый пес'.
    "14a59d2757ab8797f226408f6b41f72f690ef2a01de928382404448986a03e03":
        "unsafe_subsequence_in_long_message",
    # rev69 fp_7960 q70 — CS command separator variants
    # ('De_dust x 2 winter', 'map de_...', 'ответ:' prefixes).
    "862c4c3c4a6a82ef517070cdf95f746afa40a380b5f0643968060395861262f4":
        "legacy_separator_variant_uncoverable",
    # rev69 fp_7960 q75 — same CS command separator family.
    "27e5fddc8b77ed671da1f8db24d76680e8e151e31689e98ecbf8e10fb550491b":
        "legacy_separator_variant_uncoverable",
    # rev69 fp_7960 q76 — same CS command separator family.
    "1f7dc82aea051b78dff32f1ad01925e6ef9c33bbfe2e9255b0fc520058755785":
        "legacy_separator_variant_uncoverable",
    # rev69 fp_7960 q77 — 'map de_...' with x/–/_/paren/case/prefix
    # variants; cannot be covered without over-blocking chat.
    "1db4353826f3555b21882254d25b9d0d973bbb51a66df95924782ce4aa05c6e6":
        "legacy_separator_variant_uncoverable",
    # rev125 sib_23334 q80 — 'Beyoncé x – 7_11' separator variant of
    # 'Beyoncé – 7_11'.
    "e6272ad7170f00aaf9c17c992471f3bbc4a9c82a299744fce9f0a89aed84ed96":
        "legacy_separator_variant_uncoverable",
    # rev131 sib_23346 q36 — single-char alias 'i' matches initials
    # and the conjunction 'и' inside unrelated messages.
    "6fbb810be67fa8195466c4a121142d91d5063fdd94e1bc3258562a010e138079":
        "unsafe_short_alias_substring",
    # rev133 sib_23348 q89 — 'Ch(l)en'~'Член' transliteration of a
    # profanity-adjacent surface; cannot hide safely.
    "aef28bd8eccd3fd49ac0e3512cbf056cad6f009d45b375e23bd4444d8f3f46a1":
        "legacy_translit_variant_uncoverable",
    # rev145 sib_23368 q35 — 'Байонетта' transliteration of
    # 'Bayonetta'.
    "f5805edf821ddb734440b8cd7ab8a00f30c9cd8796110c3ed70cfaf88fef0efc":
        "legacy_translit_variant_uncoverable",
    # rev175 sib_26085 q103 — 'Турбо' transliteration of 'Turbo'.
    "b2868e3f328973b081b3bdd3171c12294fe0136fe856f0e19cb60755c5adaec8":
        "legacy_translit_variant_uncoverable",
}


def _norm(value: Any) -> Any:
    import dataclasses

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _norm(getattr(value, f.name))
                for f in dataclasses.fields(value)}
    if isinstance(value, (list, tuple)):
        return [_norm(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _norm(v) for k, v in sorted(value.items())}
    return value


def spec_fingerprint(spec: Any) -> str:
    """Deterministic content fingerprint of an ``AnswerSpec``.

    Canonicalizes kind/case_sensitive/aliases/composite/numeric/
    choices/extra — identical specs fingerprint identically across
    imports and processes."""
    kind = getattr(getattr(spec, "kind", None), "value",
                   str(getattr(spec, "kind", "")))
    payload = {
        "kind": kind,
        "case_sensitive": bool(getattr(spec, "case_sensitive", False)),
        "aliases": sorted(str(a) for a in
                          (getattr(spec, "aliases", None) or [])),
        "composite": [str(p) for p in
                      (getattr(spec, "composite", None) or [])],
        "numeric": repr(getattr(spec, "numeric", None)),
        "choices": _norm(getattr(spec, "choices", None)),
        "extra": _norm(getattr(spec, "extra", None)),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def exclusion_reason(spec: Any) -> str | None:
    """Reason string if ``spec`` is excluded under the legacy
    contract, else None. Caller decides whether the active contract
    mode makes the exclusion applicable."""
    if spec is None:
        return None
    return EXCLUDED_SPECS.get(spec_fingerprint(spec))
