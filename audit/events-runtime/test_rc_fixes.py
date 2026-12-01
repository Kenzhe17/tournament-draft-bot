"""RC audit regression: memory_quiz conceal must be confirmed by
a durable phase-edit marker, not by wall-clock alone.

Defect (pre-fix): conceal_status_effective returned 'done' purely
on elapsed>=show_seconds. If both Discord card edits failed, the
public card kept showing the sequence while answers opened and
the winner was paid — answer publicly visible.
"""
import time

from services.event_types import memory_quiz as mq


def _cfg(start_ts):
    return {
        "kind": mq.GAME_ID,
        "style": "alnum",
        "sequence": ["a", "b", "c", "d"],
        "length": 4,
        "answer": "abcd",
        "show_seconds": mq.SHOW_SECONDS,
        "started_ts": start_ts,
    }


def _ctx(cfg, actions, text, now):
    from services.event_types.spec import ActionContext
    import random
    return ActionContext(
        game_id=mq.GAME_ID, event_id="e1", guild_id=1,
        channel_id=2, user_id=42, kind="chat", action=None,
        text=text, now=now, config=cfg, actions=actions,
        prize={"type": "coins", "amount": 100},
        rng=random.Random(0))


def test_conceal_not_done_without_edit_marker():
    start = time.time() - mq.SHOW_SECONDS - 10
    cfg = _cfg(start)
    now = time.time()
    # Время вышло, но phase_edit_ok маркера нет → concealed НЕ done.
    assert mq.conceal_status_effective(cfg, now, {}) == "pending"
    assert not mq.answers_open(cfg, now, {})
    out = mq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 100}, now)
    assert out["winners"] == [] and out["reason"] == "conceal_pending"


def test_conceal_done_with_marker_allows_answer_and_payout():
    start = time.time() - mq.SHOW_SECONDS - 10
    cfg = _cfg(start)
    now = time.time()
    actions = {"phase_edit_ok:20": 1}
    assert mq.conceal_status_effective(cfg, now, actions) == "done"
    assert mq.answers_open(cfg, now, actions)
    # Правильный ответ принимается.
    v = mq.validate_action(_ctx(cfg, actions, "a b c d", now))
    assert v is not None and v.ok and v.finish == "correct_answer"
    out = mq.compute_outcome(cfg, {"winner": 42, **actions},
                             {"type": "coins", "amount": 100}, now)
    assert out["winners"] == [42] and out["payout"] == 100


def test_answers_rejected_during_show_window():
    start = time.time()
    cfg = _cfg(start)
    now = time.time()
    v = mq.validate_action(_ctx(cfg, {}, "abcd", now))
    assert v is None  # show-фаза: молча игнорируем


def test_failed_markers_do_not_confirm_conceal():
    start = time.time() - mq.SHOW_SECONDS - 30
    cfg = _cfg(start)
    now = time.time()
    actions = {"phase_edit_failed:20": 1, "phase_edit_failed:23": 1}
    assert mq.conceal_status_effective(cfg, now, actions) == "pending"
    out = mq.compute_outcome(cfg, {"winner": 42, **actions},
                             {"type": "coins", "amount": 100}, now)
    assert out["winners"] == []
