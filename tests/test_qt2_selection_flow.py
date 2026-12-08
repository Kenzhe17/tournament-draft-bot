"""Agent 00 selection wiring tests — feature flag + policy mapping."""
from __future__ import annotations

import pytest

from services.quiz_time.v2 import selection_flow as SF
from services.quiz_time.v2.selection import core as SC


def test_flag_off_by_default(monkeypatch):
    monkeypatch.delenv("QT2_SELECTION_MODE", raising=False)
    assert SF.SelectionConfig.from_env() is None


@pytest.mark.parametrize("mode", ["off", "0", "false", "disabled", ""])
def test_flag_off_values(monkeypatch, mode):
    monkeypatch.setenv("QT2_SELECTION_MODE", mode)
    assert SF.SelectionConfig.from_env() is None


def test_flag_unknown_mode_rejected(monkeypatch):
    monkeypatch.setenv("QT2_SELECTION_MODE", "bogus")
    with pytest.raises(SC.SelectionError):
        SF.SelectionConfig.from_env()


def test_flag_sequential(monkeypatch):
    monkeypatch.setenv("QT2_SELECTION_MODE", "sequential")
    cfg = SF.SelectionConfig.from_env()
    assert cfg is not None and cfg.mode == "sequential"


def test_flag_seeded_with_seed(monkeypatch):
    monkeypatch.setenv("QT2_SELECTION_MODE", "seeded")
    monkeypatch.setenv("QT2_SELECTION_SEED", "42")
    monkeypatch.setenv("QT2_SELECTION_HISTORY_DAYS", "7")
    monkeypatch.setenv("QT2_SELECTION_HISTORY_OVERRIDE", "1")
    cfg = SF.SelectionConfig.from_env()
    assert cfg is not None
    assert cfg.mode == "seeded" and cfg.seed == 42
    assert cfg.history_days == 7 and cfg.allow_history_override
    pol = SF.policy_from_config(cfg, 5)
    assert pol.mode == "seeded" and pol.count == 5
    assert pol.seed == 42 and pol.history_days == 7


def test_flag_string_seed(monkeypatch):
    monkeypatch.setenv("QT2_SELECTION_MODE", "seeded")
    monkeypatch.setenv("QT2_SELECTION_SEED", "fixture-a")
    cfg = SF.SelectionConfig.from_env()
    assert cfg is not None and cfg.seed == "fixture-a"


def test_policy_sequential_validates(monkeypatch):
    monkeypatch.setenv("QT2_SELECTION_MODE", "sequential")
    cfg = SF.SelectionConfig.from_env()
    pol = SF.policy_from_config(cfg, 3)
    pol.validate()   # no seed required, no error
