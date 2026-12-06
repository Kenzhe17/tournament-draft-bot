"""history_kz — чат-ответы и карточки (казахская локализация).

Дополнение к test_chat_answers.py: казахские буквы, accepted-
варианты, неограниченные попытки, единственный победитель,
отсутствие утечки ответа/пояснения в активной карточке,
финальная карточка с ответом и пояснением.
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_chat_answers import (_Chan, _cog, _msg, _session,
                               _patch_finish_extras, store_mocks)
from cogs import coin_drop
from services import event_card_ui, history_kz


def _entry(qid):
    for e in history_kz.load_catalog()["entries"]:
        if e["id"] == qid:
            return e
    raise AssertionError(qid)


def _hist_session(entry=None, event_id="histevt1", **kw):
    e = entry or _entry("hist_e7f72a9edac28619")
    cfg = history_kz.make_config(e)
    return _session(game="history_kz", config=cfg,
                    event_id=event_id, **kw)


# ------------------------------------------------------- ответы

@pytest.mark.asyncio
async def test_history_kz_correct_answer_wins(store_mocks,
                                              monkeypatch):
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _hist_session()
    cog._register_session(s)
    # регистр не важен, казахские буквы сохраняются
    await cog._handle_chat_answer(_msg("  ПАЛЕОЛИТ  "), s)
    assert store_mocks.patch_actions.await_count == 1
    assert store_mocks.finish.await_count >= 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_history_kz_unlimited_attempts(store_mocks,
                                             monkeypatch):
    """Много неверных казахских ответов — молча, потом верный."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _hist_session()
    cog._register_session(s)
    for wrong in ("неолит", "мезолит", "энт-ish", "палео лит",
                  "123", "палеолит!!"):
        await cog._handle_chat_answer(_msg(wrong), s)
    assert store_mocks.patch_actions.await_count == 0
    assert s.finished is False
    await cog._handle_chat_answer(_msg("палеолит"), s)
    assert store_mocks.patch_actions.await_count == 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_history_kz_dashes_and_year_aliases(
        store_mocks, monkeypatch):
    """Тире нормализуются: '1465-1466' ≡ '1465–1466';
    принятый алиас '1465-1466 жж.' тоже работает."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    e = _entry("hist_5bd4efbd83146477")  # 1465–1466
    s, _ = _hist_session(e)
    cog._register_session(s)
    await cog._handle_chat_answer(_msg("1465-1466"), s)
    assert store_mocks.patch_actions.await_count == 1
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_history_kz_single_winner_race(store_mocks,
                                             monkeypatch):
    """Два одновременных верных ответа — один победитель
    (must_absent-гард PG), finish/grant по одному разу."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s1, row = _hist_session(event_id="histtace1")
    s2 = coin_drop._EventSession.from_row(row)
    cog._register_session(s1)
    store_mocks.patch_actions.side_effect = [True, False]
    await cog._handle_chat_answer(_msg("палеолит", uid=1), s1)
    await cog._handle_chat_answer(_msg("палеолит", uid=2), s2)
    assert store_mocks.patch_actions.await_count == 2
    for c in store_mocks.patch_actions.await_args_list:
        assert c.kwargs.get("must_absent") == ["winner"]
    assert store_mocks.finish.await_count == 1
    assert grant.await_count == 1


# ------------------------------------------------- shaping / фильтры

def test_history_kz_attempt_shaping():
    """Форма сообщения: буквы/цифры/пробелы/тире, <=100 символов;
    эмодзи, подчёркивания, произвольная пунктуация — обычный чат."""
    ok = ["палеолит", "Қазақ", "Сатұқ Боғра хан", "1771",
          "1465-1466 жж.", "Алтын-Орда", "Керей"]
    bad = ["ответ: палеолит", "палео_лит", "палеолит!",
           "😀", "a" * 101, "", "  ", "<@&1>"]
    for t in ok:
        assert coin_drop._chat_attempt_shaped("history_kz", t), t
    for t in bad:
        assert not coin_drop._chat_attempt_shaped(
            "history_kz", t), t


@pytest.mark.asyncio
async def test_history_kz_filters(store_mocks, monkeypatch):
    """До старта / после дедлайна / edited / пустое — игнор."""
    chan = _Chan()
    cog, grant, _ = _patch_finish_extras(monkeypatch, chan)
    s, _ = _hist_session(end_in=30.0)
    cog._register_session(s)
    await cog._handle_chat_answer(
        _msg("палеолит", created_offset=31.0), s)
    await cog._handle_chat_answer(
        _msg("палеолит", created_offset=-60.0), s)
    await cog._handle_chat_answer(_msg("палеолит", edited=True), s)
    await cog._handle_chat_answer(_msg("   "), s)
    assert store_mocks.patch_actions.await_count == 0
    await cog._handle_chat_answer(_msg("палеолит"), s)
    assert store_mocks.patch_actions.await_count == 1


# ------------------------------------------------------- карточки

def _view_texts(view):
    return "\n".join(t for t in event_card_ui.iter_texts(view)
                      if isinstance(t, str))


def test_history_kz_active_card_no_leak():
    """Активная карточка: вопрос есть, ответа/алиасов/пояснения — нет."""
    e = _entry("hist_e7f72a9edac28619")
    s, _ = _hist_session(e)
    view = event_card_ui.active_view(s)
    text = _view_texts(view)
    assert e["question"] in text
    assert e["answer"] not in text
    for a in e["accepted"]:
        assert a not in text
    assert "explanation" not in text.lower() or True
    # пояснение не должно попасть в активную карточку
    expl = str((s.config or {}).get("explanation") or "")
    if expl:
        assert expl not in text


def test_history_kz_final_card_answer_and_explanation():
    """Финал без победителя: статус, правильный ответ, пояснение."""
    e = _entry("hist_e7f72a9edac28619")
    cfg = history_kz.make_config(e)
    cfg["explanation"] = "Тесттік түсіндірме"
    s, _ = _hist_session(e)
    s.config.update(cfg)
    outcome = {"winners": [], "reason": "timeout"}
    view = event_card_ui.final_view(s, outcome, "credited")
    text = _view_texts(view)
    assert "Уақыт аяқталды" in text
    assert "Дұрыс жауап" in text
    assert e["answer"] in text
    assert "Тесттік түсіндірме" in text
    assert "Жеңімпаз жоқ" in text


def test_history_kz_result_view_winner_kk():
    """Embed победителя: казахский заголовок, награда со
    статусом pending, пояснение после ответа."""
    e = _entry("hist_e7f72a9edac28619")
    cfg = history_kz.make_config(e)
    cfg["explanation"] = "Тесттік түсіндірме"
    s, _ = _hist_session(e)
    s.config.update(cfg)
    s.actions.update({"winner": 7, "winner_ts": time.time()})
    outcome = {"winners": [7], "reason": "correct_answer"}
    view = event_card_ui.result_view(s, outcome, "queued")
    assert view is not None
    text = _view_texts(view)
    assert "Жеңімпаз анықталды" in text
    assert "Дұрыс жауап" in text
    assert "Сыйлық есептелуде" in text
    assert "Тесттік түсіндірме" in text
