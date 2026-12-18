"""Тесты config.app_git_sha(): приоритет env -> deploy.sha -> unknown."""

import config


SHA_VARS = ("APP_GIT_SHA", "RAILWAY_GIT_COMMIT_SHA", "GIT_COMMIT_SHA")


def _clear_env(monkeypatch):
    for var in SHA_VARS:
        monkeypatch.delenv(var, raising=False)


def test_env_app_git_sha_wins(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("APP_GIT_SHA", "aaa111")
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "bbb222")
    monkeypatch.setenv("GIT_COMMIT_SHA", "ccc333")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("ddd444", encoding="ascii")
    assert config.app_git_sha() == "aaa111"


def test_env_railway_sha_second(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "bbb222")
    monkeypatch.setenv("GIT_COMMIT_SHA", "ccc333")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("ddd444", encoding="ascii")
    assert config.app_git_sha() == "bbb222"


def test_env_git_commit_sha_third(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setenv("GIT_COMMIT_SHA", "ccc333")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("ddd444", encoding="ascii")
    assert config.app_git_sha() == "ccc333"


def test_deploy_sha_file(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("9034d811742b", encoding="ascii")
    assert config.app_git_sha() == "9034d811742b"


def test_deploy_sha_file_strips_whitespace(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_bytes(b"9034d811742b\r\n")
    assert config.app_git_sha() == "9034d811742b"


def test_missing_file_falls_back_to_unknown(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    assert config.app_git_sha() == "unknown"


def test_empty_file_falls_back_to_unknown(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("   \n", encoding="ascii")
    assert config.app_git_sha() == "unknown"


def test_non_ascii_file_falls_back_to_unknown(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    (tmp_path / "deploy.sha").write_text("не-sha", encoding="utf-8")
    assert config.app_git_sha() == "unknown"


def test_committed_deploy_sha_is_ascii_unknown():
    data = (config.BASE_DIR / "deploy.sha").read_bytes()
    assert data == b"unknown" or data.strip() == b"unknown"
    data.decode("ascii")
