"""Extension-контракт спонтанных событий (EVENTS EXPANSION).

См. docs/EVENT_EXTENSION_CONTRACT.md — точная спецификация
для разработчиков 23 новых игр. Здесь — только реэкспорт
публичного API.
"""

from services.event_types.spec import (  # noqa: F401
    CONTRACT_VERSION,
    DIFFICULTIES,
    GAME_ID_RE,
    InputMode,
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    MediaSpec,
    UiButton,
    UiSpec,
)
from services.event_types import registry  # noqa: F401
from services.event_types.registry import (  # noqa: F401
    all_supported_ids,
    catalog_game_ids,
    discover,
    eligible_extensions,
    extension_ids,
    get_spec,
    is_extension,
    media_game_ids,
    register,
    reset_for_tests,
    spec_action_allowed,
    spec_attempt_shaped,
    spec_close_deadline,
    spec_compute_outcome,
    spec_phase_boundaries,
    spec_public_deadline,
    spec_public_payload,
    spec_result_extra,
    spec_reveal,
)
