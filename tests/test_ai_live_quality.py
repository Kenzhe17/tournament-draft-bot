"""Opt-in проверка реальных ответов r!z3 AI (НЕ для CI).

Запускается только при AI_QUALITY_LIVE=1 и наличии бесплатного
ключа в env (AI_API_KEY для legacy Groq или AI_PROVIDER_CHAIN).
Использует существующий provider interface — без новых API,
без платных моделей. Расходует обычную квоту провайдера:
~40 коротких запросов, запускать вручную и редко.

Примеры:
    AI_QUALITY_LIVE=1 AI_API_KEY=... python -m pytest \
        tests/test_ai_live_quality.py -q
"""

from __future__ import annotations

import os

import pytest

from ai_chat.chain import build_provider_chain
from ai_chat.config import AIChatConfig
from ai_chat.personality import SYSTEM_PROMPT
from ai_chat.provider import get_provider

from ai_quality_scenarios import SCENARIOS

_LIVE = os.getenv("AI_QUALITY_LIVE", "").strip() == "1"

pytestmark = pytest.mark.skipif(
    not _LIVE, reason="opt-in: установите AI_QUALITY_LIVE=1"
)


@pytest.fixture(scope="module")
def provider():
    config = AIChatConfig.from_env()
    if config.provider_chain:
        chain = build_provider_chain(config)
    else:
        chain = None
    if chain is not None:
        yield chain
        return
    single = get_provider(config)
    if single is None:
        pytest.skip("нет сконфигурированного AI-провайдера")
    yield single


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS]
)
async def test_live_response_quality(provider, scenario):
    text = await provider.generate(
        system=SYSTEM_PROMPT,
        user=scenario["user"],
        max_tokens=512,
    )
    lowered = text.lower()
    for bad in scenario["forbid"]:
        assert bad not in lowered, (
            f"{scenario['id']}: недопустимая фраза «{bad}» "
            f"в ответе: {text!r}"
        )
    expect = scenario["expect_any"]
    if expect:
        assert any(e in lowered for e in expect), (
            f"{scenario['id']}: ответ не содержит ожидаемого смысла "
            f"{expect}; получено: {text!r}"
        )
    # Краткость: жёсткий потолок Discord-лимита.
    assert len(text) <= 1900, f"{scenario['id']}: ответ слишком длинный"
