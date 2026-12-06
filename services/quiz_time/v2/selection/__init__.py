"""Quiz Time V2 selection & question history (Agent 09).

Isolated core: versioned question fingerprint, deterministic
selection policy (random/sequential/seeded/manual), frozen
candidate snapshots, and PG reservation/history store contract.

Runtime wiring (host/cogs/migrations activation) is intentionally
absent — see ``docs/quiz-time-v2/selection/``.
"""

from services.quiz_time.v2.selection.core import (
    SELECTION_ALGO_VERSION,
    Candidate,
    CandidateSnapshot,
    HistoryHit,
    RejectedItem,
    SelectionCounts,
    SelectionError,
    SelectionFilters,
    SelectionItem,
    SelectionPlan,
    SelectionPolicy,
    SelectionResult,
    StalePreview,
    select,
)
from services.quiz_time.v2.selection.fingerprint import (
    FINGERPRINT_VERSION,
    fingerprint_question,
    fingerprint_version,
    normalize_text,
)
from storage.quiz_time_v2_selection_store import ReservationItem

__all__ = [
    "FINGERPRINT_VERSION",
    "SELECTION_ALGO_VERSION",
    "Candidate",
    "CandidateSnapshot",
    "HistoryHit",
    "RejectedItem",
    "ReservationItem",  # re-exported from storage store (DTO)
    "SelectionCounts",
    "SelectionError",
    "SelectionFilters",
    "SelectionItem",
    "SelectionPlan",
    "SelectionPolicy",
    "SelectionResult",
    "StalePreview",
    "fingerprint_question",
    "fingerprint_version",
    "normalize_text",
    "select",
]
