# Acceptance Contract — `AcceptedAnswerSet` v1

One immutable, versioned object per question per revision. Both
consumers (AutoMod compiler, Answer Engine) read THIS object — never
the raw `AnswerSpec` independently.

## 1. Schema

```python
ACCEPTANCE_SPEC_VERSION = "acceptance/1"

@dataclass(frozen=True)
class AcceptedAlias:
    text: str                    # as accepted/displayed
    norm: NormalizedForm         # norm/1 output
    provenance: AliasProvenance  # see below
    answer_class: str            # from ANSWER_CLASSES.md
    display: bool                # shown in reveal? (L0/L3-approved only)

@dataclass(frozen=True)
class AliasProvenance:
    layer: Literal["L0","L2","L3","L4","L5"]
    source: str                  # "siq", "numeric_expand", "translit_table",
                                 # "organizer:<user_id>", "typo_gen:<policy>",
                                 # "ai_suggest:<model>:<prompt_ver>"
    rule: str                    # generator rule id, e.g. "num_word_ru"
    approved_by: str | None      # organizer id for L3/L5-accepted
    rejected_reason: str | None  # set on RejectedVariant records

@dataclass(frozen=True)
class RejectedVariant:
    candidate: str
    reason: str                  # canonical reason code
    provenance: AliasProvenance

@dataclass(frozen=True)
class CoverageVerdict:
    status: Literal["full","partial_budget","uncoverable","budget_overflow"]
    automod_patterns: int        # compiled pattern count
    automod_budget: int          # 10
    uncovered: tuple[str, ...]   # accepted texts with no pattern
    overflow_candidates: tuple[str, ...]  # dropped for budget

@dataclass(frozen=True)
class AcceptedAnswerSet:
    spec_version: str            # "acceptance/1"
    question_key: str
    revision_id: int
    canonical: str               # L0 canonical display answer
    answer_kind: AnswerKind      # aliases|composite|numeric|choice
    accepted: tuple[AcceptedAlias, ...]
    rejected: tuple[RejectedVariant, ...]
    display_aliases: tuple[str, ...]   # reveal-safe subset
    answer_class: str            # dominant class
    negation_sensitive: bool
    coverage: CoverageVerdict
    compiler_fingerprint: str    # sha256 over canonical+accepted keys+
                                 # policy versions+rule ids
```

## 2. Invariants

1. **Immutability**: frozen dataclass, persisted as JSONB in
   `quiz_v2_revisions.acceptance` at prepare time. Sessions pin
   revision → spec. Old revisions untouched (same rule as
   `asset_manifest`).
2. **Single interpretation**: `Answer Engine` matcher input =
   `accepted[].text`; AutoMod compiler input = same list. The
   `by_answer` second gate already binds scored submissions to the
   exact patterns that hid them — extended so each pattern maps to
   the `AcceptedAlias` it covers (provenance preserved end-to-end).
3. **No silent truncation**: if `len(accepted)` would overflow the
   10-pattern budget, compiler emits `coverage_budget_overflow`
   listing exact dropped candidates; question excluded at admission
   unless organizer approves reduced set in a NEW revision.
4. **Display secrecy**: `display_aliases ⊆ accepted` and contains
   only L0 + organizer-approved L3 texts. L2/L4/L5 variants never
   render.
5. **Fingerprint**: `compiler_fingerprint` covers spec version +
   normalization version + class policy version + every accepted
   key + provenance rule ids. Any regeneration with different code
   yields a different fingerprint → detectable drift, auditable.

## 3. AnswerKind mapping

- `ALIASES` → each `aliases[]` string becomes ≥1 `AcceptedAlias`
  (L0) + generated L2/L4 candidates.
- `COMPOSITE` → composite parts stay ordered; spec stores
  `accepted` at the *full-answer* level (canonical composite string)
  plus per-part alias sets used by `_composite_patterns`.
- `NUMERIC` → `NumericRule` enumeration stays authoritative; L2 adds
  word-forms per class policy; `numeric_canonical_key` retained.
- `CHOICE` → unchanged (non-playable for free-text windows).

## 4. Consumption points

| Consumer | Reads | Change |
|---|---|---|
| `v2/automod.build_answer_coverage` | `AcceptedAnswerSet.accepted` (was `AnswerSpec.aliases`) | signature takes spec; `by_answer` keys become accepted texts |
| `engine.answer_matches`/`match_answer_spec` (V2 admin path) | `accepted[].text` + `norm.key` | matcher compares norm keys, not raw strings |
| `preflight.classify_admission` | `coverage.status` + `uncovered`/`overflow` | fail-closed already; new codes: `acceptance_uncoverable:<q>`, `acceptance_budget_overflow:<q>` |
| Reveal renderer | `display_aliases` | new field; falls back to canonical |
| Quiz Library | whole spec + provenance | LIBRARY_INTEGRATION.md |

## 5. Storage

```sql
-- inside existing quiz_v2_revisions row (JSONB, immutable):
"acceptance": { <AcceptedAnswerSet JSON per question_key> }

-- audit (new, small):
quiz_v2_acceptance_audit (
  revision_id INT, question_key TEXT,
  spec_version TEXT, compiler_fingerprint TEXT,
  accepted_count INT, rejected_count INT,
  coverage_status TEXT, created_at TIMESTAMPTZ
);
```

No per-message writes; compile-time only.
