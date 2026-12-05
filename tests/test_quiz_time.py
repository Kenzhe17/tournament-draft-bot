"""Unit-тесты r!z3 QUIZ TIME: SIQ importer, score/matching engine,
AutoMod policy и slowmode helpers."""
from __future__ import annotations

import base64
import io
import zipfile
from types import SimpleNamespace

import pytest

from services.quiz_time import automod as qm_automod
from services.quiz_time import engine as qm_engine
from services.quiz_time import fetch as qm_fetch
from services.quiz_time import restrictions as qm_restrictions
from services.quiz_time.siq import SiqImportError, import_siq, import_siq_file


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


_PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
            "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _png() -> bytes:
    return base64.b64decode(_PNG_B64)


_V4_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="p1" name="Test Pack" version="4" language="ru" difficulty="1"
         publisher="Pub" restriction="" date="2024-01-01">
  <info><author>Author One</author><comments>pack comments</comments></info>
  <tag>quiz</tag>
  <round name="R1">
    <theme name="T1">
      <question type="text">
        <scenario>
          <atom type="text" value="Столица Франции?"/>
          <atom type="image" value="@Images/paris.png"/>
        </scenario>
        <right><answer>Париж</answer></right>
        <wrong><answer>Лондон</answer></wrong>
        <info><comments>because</comments></info>
      </question>
      <question type="button_click">
        <scenario><atom type="text" value="bad"/></scenario>
        <right><answer>x</answer></right>
      </question>
    </theme>
  </round>
</package>
"""

_V5_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="p2" name="V5 Pack" version="5" language="ru">
  <round name="R"><theme name="T">
    <question type="text">
      <param name="question" type="content">
        <item type="text" value="2+2?"/>
        <item type="image" value="@Images/two.png" isref="true"/>
      </param>
      <right><answer>4</answer></right>
    </question>
  </theme></round>
</package>
"""


def test_import_siq_v4_extracts_questions_media_and_excludes_unsafe():
    data = _zip_bytes({
        "content.xml": _V4_XML.encode("utf-8"),
        "Images/paris.png": _png(),
    })
    pack = import_siq(data)
    assert pack.version == 4
    assert pack.name == "Test Pack"
    assert len(pack.questions) == 2
    q1, q2 = pack.questions
    assert q1.status == "active"
    assert q1.text == "Столица Франции?"
    assert q1.right_answers == ["Париж"]
    assert q1.wrong_answers == ["Лондон"]
    assert q1.round_name == "R1" and q1.theme_name == "T1"
    assert q1.fingerprint
    assert q1.media and q1.media[0].kind == "image"
    assert q1.media[0].relative_path == "Images/paris.png"
    assert pack.media_files["Images/paris.png"] == _png()
    assert q2.status == "excluded"
    assert q2.exclude_reason.startswith("unsupported_type")


def test_import_siq_v5_params_and_local_media():
    data = _zip_bytes({
        "content.xml": _V5_XML.encode("utf-8"),
        "Images/two.png": _png(),
    })
    pack = import_siq(data)
    assert pack.version == 5
    assert len(pack.questions) == 1
    q = pack.questions[0]
    assert q.status == "active"
    assert q.text == "2+2?"
    assert q.right_answers == ["4"]
    assert q.media[0].relative_path == "Images/two.png"


def test_import_siq_rejects_zip_slip_and_xxe():
    with pytest.raises(SiqImportError, match="unsafe_path"):
        import_siq(_zip_bytes({"../evil.txt": b"x"}))
    with pytest.raises(SiqImportError, match="unsafe_xml"):
        import_siq(_zip_bytes({
            "content.xml":
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "y">]>'
            b'<package version="4"/>'
        }))


def test_import_siq_excludes_external_media_and_missing_answer():
    xml = _V4_XML.replace('value="@Images/paris.png"',
                          'value="https://evil.example/x.png"')
    data = _zip_bytes({"content.xml": xml.encode("utf-8")})
    pack = import_siq(data)
    assert pack.questions[0].status == "excluded"
    assert pack.questions[0].exclude_reason == "external_media"

    xml2 = _V4_XML.replace("<right><answer>Париж</answer></right>", "<right/>")
    pack2 = import_siq(_zip_bytes({"content.xml": xml2.encode("utf-8")}))
    assert pack2.questions[0].status == "excluded"
    assert pack2.questions[0].exclude_reason == "no_right_answer"


def test_import_siq_percent_encoded_archive_names():
    """ZIP с URL-encoded именами (Images/%D0%BC...JPG) — refs с
    кириллицей должны резолвиться (реальный пак с 128 missing_media)."""
    from urllib.parse import quote
    fname = "Images/" + quote("Мииила.JPG")
    xml = _V4_XML.replace(
        'value="@Images/paris.png"',
        'value="@' + quote("Мииила.JPG") + '"')
    # ref в XML тоже может быть encoded — _resolve_media_ref unquote'ит.
    data = _zip_bytes({
        "content.xml": xml.encode("utf-8"),
        fname: _png(),
    })
    pack = import_siq(data)
    q = pack.questions[0]
    assert q.status == "active"
    assert q.media[0].relative_path == "Images/Мииила.JPG"
    assert "Images/Мииила.JPG" in pack.media_files


def test_import_siq_file_streams_media_to_volume(tmp_path):
    """File-import: архив не в RAM, медиа потоково на диск."""
    xml = _V4_XML.replace(
        'value="@Images/paris.png"',
        'value="@Images/paris.png"/><atom type="voice" '
        'value="@Audio/jingle.mp3"')
    mp3 = b"ID3" + b"\x00" * 64
    siq = tmp_path / "pack.siq"
    siq.write_bytes(_zip_bytes({
        "content.xml": xml.encode("utf-8"),
        "Images/paris.png": _png(),
        "Audio/jingle.mp3": mp3,
    }))
    media_dir = tmp_path / "media"
    pack = import_siq_file(siq, media_dir=media_dir,
                           zip_sha256="ab" * 32)
    assert pack.zip_sha256 == "ab" * 32
    assert pack.media_files == {}
    assert (media_dir / "Images" / "paris.png").read_bytes() == _png()
    assert (media_dir / "Audio" / "jingle.mp3").read_bytes() == mp3
    q = pack.questions[0]
    kinds = {m.kind: m.relative_path for m in q.media}
    assert kinds["image"] == "Images/paris.png"
    assert kinds["audio"] == "Audio/jingle.mp3"
    assert all(m.sha256 and m.size for m in q.media)


def test_import_siq_file_rejects_oversize_and_missing(tmp_path):
    siq = tmp_path / "empty.siq"
    siq.write_bytes(b"")
    with pytest.raises(SiqImportError, match="empty_file"):
        import_siq_file(siq)
    with pytest.raises(SiqImportError, match="unreadable_file"):
        import_siq_file(tmp_path / "nope.siq")
    siq.write_bytes(b"not a zip")
    with pytest.raises(SiqImportError, match="bad_zip"):
        import_siq_file(siq)


# ------------------------------------------------------------- fetch/SSRF

def test_fetch_rejects_private_and_bad_urls():
    for bad in ("http://127.0.0.1/x.siq", "http://localhost/x",
                "http://192.168.1.1/x", "http://[::1]/x",
                "ftp://example.com/x", "file:///etc/passwd",
                "https://user:pass@example.com/x"):
        with pytest.raises(qm_fetch.FetchError):
            qm_fetch._check_url(bad)
    # Публичный IP-литерал проходит без DNS.
    assert qm_fetch._check_url("https://8.8.8.8/x.siq")


def test_fetch_google_drive_normalization():
    fid = "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    for url in (
            f"https://drive.google.com/file/d/{fid}/view",
            f"https://drive.google.com/uc?id={fid}&export=download",
            f"https://drive.google.com/open?id={fid}",
            (f"https://drive.usercontent.google.com/download?id={fid}"
             "&export=download"),
            f"https://docs.google.com/document/d/{fid}/edit"):
        out = qm_fetch.normalize_url(url)
        assert "drive.usercontent.google.com/download" in out
        assert f"id={fid}" in out
        assert "confirm=t" in out
    # Обычная ссылка не меняется.
    assert qm_fetch.normalize_url("https://example.com/a.siq") == \
        "https://example.com/a.siq"


@pytest.mark.asyncio
async def test_pinned_resolver_rejects_private_at_connect():
    """DNS rebinding: resolver — вторая линия, на connect отбрасывает
    приватные адреса; публичный хост возвращает только публичные IP."""
    resolver = qm_fetch._PinnedPublicResolver()
    try:
        with pytest.raises(qm_fetch.FetchError, match="private_address"):
            await resolver.resolve("localhost", 443)
        # IP-литерал тоже проходит через фильтр.
        with pytest.raises(qm_fetch.FetchError, match="private_address"):
            await resolver.resolve("127.0.0.1", 443)
        # Публичный DNS-имя резолвится в публичные адреса.
        results = await resolver.resolve("example.com", 443)
        assert results
        for r in results:
            import ipaddress as _ip
            raw = r.get("host") if isinstance(r, dict) else r.host
            ip = _ip.ip_address(str(raw).split("%")[0])
            assert not qm_fetch._bad_ip(ip)
        # Pinning: повторный resolve возвращает кэш без нового DNS.
        assert await resolver.resolve("example.com", 443) == results
    finally:
        await resolver.close()


def test_score_for_elapsed_boundaries():
    assert qm_engine.score_for_elapsed(elapsed_ms=0, duration_ms=30000) == 1000
    assert qm_engine.score_for_elapsed(elapsed_ms=5000, duration_ms=30000) == 850
    assert qm_engine.score_for_elapsed(elapsed_ms=15000, duration_ms=30000) == 550
    assert qm_engine.score_for_elapsed(elapsed_ms=30000, duration_ms=30000) == 100
    assert qm_engine.score_for_elapsed(elapsed_ms=999999, duration_ms=30000) == 100
    assert qm_engine.score_for_elapsed(elapsed_ms=0, duration_ms=0) == 1000


def test_normalize_and_answer_matching_variants():
    assert qm_engine.normalize_answer("Санкт-Петербург") == "sankt peterburg"
    assert qm_engine.normalize_answer("Ёлка") == qm_engine.normalize_answer("Елка")
    assert qm_engine.answer_matches("санкт петербург", ["Санкт-Петербург"])
    assert qm_engine.answer_matches("sankt peterburg", ["Санкт-Петербург"])
    assert qm_engine.answer_matches("ПАРИЖ!!!", ["Париж"])
    assert qm_engine.answer_matches("ответ: Париж", ["Париж"])
    assert qm_engine.answer_matches("parizh", ["Париж"])
    # Длинный посторонний текст с ответом внутри не засчитывается.
    long_text = "ну вообще-то правильный ответ тут Париж но я просто пишу длинно"
    assert qm_engine.answer_matches(long_text, ["Париж"]) is None


def test_state_machine_transitions_and_terminal():
    assert qm_engine.can_transition("created", "announcement")
    assert qm_engine.can_transition("announcement", "preparing")
    assert qm_engine.can_transition("question_open", "question_closing")
    assert qm_engine.can_transition("intermission", "preparing")
    assert qm_engine.can_transition("finished", "preparing") is False
    assert qm_engine.is_terminal("cancelled")
    assert qm_engine.is_terminal("failed")
    assert qm_engine.is_terminal("question_open") is False


def test_select_questions_anti_repeat_dedup_and_filters():
    qs = [
        {"id": 1, "status": "active", "enabled": True, "pack_id": 10,
         "fingerprint": "a", "theme_name": "geo"},
        {"id": 2, "status": "active", "enabled": True, "pack_id": 10,
         "fingerprint": "a", "theme_name": "geo"},
        {"id": 3, "status": "active", "enabled": True, "pack_id": 11,
         "fingerprint": "b", "theme_name": "sport"},
        {"id": 4, "status": "excluded", "enabled": True, "pack_id": 10,
         "fingerprint": "c"},
        {"id": 5, "status": "active", "enabled": False, "pack_id": 10,
         "fingerprint": "d"},
        {"id": 6, "status": "active", "enabled": True, "pack_id": 10,
         "fingerprint": "e", "theme_name": "geo"},
    ]
    out = qm_engine.select_questions(
        qs, 10, shown_ids={6}, used_fingerprints=set(),
        pack_ids=[10], topic_filter=["geo"])
    assert [q["id"] for q in out] == [1]
    out2 = qm_engine.select_questions(
        qs, 10, shown_ids=set(), used_fingerprints={"a", "e"})
    assert [q["id"] for q in out2] == [3]


def test_automod_patterns_safe_and_bounded():
    cov = qm_automod.build_answer_coverage(
        ["Санкт-Петербург", "Париж", "x"])
    assert cov.patterns and not cov.rejected
    assert all(len(p) <= qm_automod.MAX_REGEX_LENGTH for p in cov.patterns)
    assert len(cov.patterns) <= qm_automod.MAX_REGEX_PATTERNS
    assert not qm_automod.validate_patterns(cov.patterns)
    assert any("x" in p for p in cov.patterns)
    joined = " ".join(cov.patterns)
    assert "(?<=" not in joined and "(?=" not in joined


def test_automod_coverage_matches_scoring_variants():
    cov = qm_automod.build_answer_coverage(["Санкт-Петербург", "Париж"])
    by_answer = dict(cov.by_answer)
    spb = by_answer["Санкт-Петербург"]
    par = by_answer["Париж"]
    # Регистр, ё/е, дефис/пробел, компакт и «разрядка» покрываются surface.
    for text in ("САНКТ-ПЕТЕРБУРГ", "санкт петербург",
                 "с а н к т п е т е р б у р г", "СанктПетербург"):
        assert qm_engine.answer_matches(text, ["Санкт-Петербург"])
        assert qm_automod.content_matches_any(text, spb), text
    for text in ("ПАРИЖ", "п а р и ж", "париж"):
        assert qm_engine.answer_matches(text, ["Париж"])
        assert qm_automod.content_matches_any(text, par), text
    # Транслитерация: compact-форма normalize_answer тоже должна покрываться.
    norm = qm_engine.normalize_answer("Париж")
    compact = "".join(ch for ch in norm if ch.isalnum())
    assert qm_engine.answer_matches(compact, ["Париж"])
    assert qm_automod.content_matches_any(compact, par)


def test_automod_coverage_fail_closed_on_budget_overflow():
    answers = [f"ответ номер {i} очень длинный уникальный" for i in range(12)]
    cov = qm_automod.build_answer_coverage(answers)
    assert cov.rejected and not cov.patterns and not cov.by_answer


def test_automod_exempt_channels_limit_and_isolation():
    assert qm_automod.compute_exempt_channels([1, 2, 3], 2) == [1, 3]
    with pytest.raises(qm_automod.AutoModPolicyError):
        qm_automod.compute_exempt_channels(
            list(range(1, 52)), 999)
    qm_automod.ensure_isolation_possible(10)
    with pytest.raises(qm_automod.AutoModPolicyError):
        qm_automod.ensure_isolation_possible(60)


def test_admin_or_guild_manager_detection():
    admin = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=True, manage_guild=False))
    manager = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=False, manage_guild=True))
    user = SimpleNamespace(guild_permissions=SimpleNamespace(
        administrator=False, manage_guild=False))
    assert qm_automod.is_admin_or_guild_manager(admin)
    assert qm_automod.is_admin_or_guild_manager(manager)
    assert not qm_automod.is_admin_or_guild_manager(user)


@pytest.mark.asyncio
async def test_message_channel_ids_cover_voice_and_game_threads():
    from cogs.quiz_time import QuizTimeCog

    cog = QuizTimeCog.__new__(QuizTimeCog)
    game = SimpleNamespace(id=10, guild=None)
    other_text = SimpleNamespace(id=11, type=SimpleNamespace(value=0))
    voice = SimpleNamespace(id=12, type=SimpleNamespace(value=2))
    forum = SimpleNamespace(id=13, type=SimpleNamespace(value=15))
    stage = SimpleNamespace(id=16, type=SimpleNamespace(value=13))
    category = SimpleNamespace(id=17, type=SimpleNamespace(value=4))
    game.type = SimpleNamespace(value=0)
    thread_other = SimpleNamespace(id=14, parent_id=11)
    thread_game = SimpleNamespace(id=15, parent_id=10)
    game.guild = SimpleNamespace(
        channels=[game, other_text, voice, forum, stage, category],
        threads=[thread_other, thread_game],
    )
    ids = await cog._message_channel_ids(game)
    assert set(ids) == {11, 12, 13, 15}
    assert 10 not in ids and 16 not in ids and 17 not in ids


class _FakeChannel:
    def __init__(self, slowmode_delay=7):
        self.slowmode_delay = slowmode_delay
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        if "slowmode_delay" in kwargs:
            self.slowmode_delay = kwargs["slowmode_delay"]


@pytest.mark.asyncio
async def test_slowmode_zero_and_restore():
    ch = _FakeChannel(slowmode_delay=12)
    original = await qm_restrictions.apply_slowmode_zero(ch)
    assert original == 12
    assert ch.slowmode_delay == 0
    ok = await qm_restrictions.restore_slowmode(ch, original)
    assert ok and ch.slowmode_delay == 12


@pytest.mark.asyncio
async def test_v1_contour_never_touches_v2_automod_states(monkeypatch):
    """P0 regression (session caa66049): V1 watchdog/_emergency_cleanup
    обязаны пропускать automod_state строки V2-сессий — V2 runtime'ы
    живут в _v2_host, поэтому без фильтра watchdog удалял живые
    AutoMod-правила посреди раунда и правильные ответы не скрывались."""
    import json as _json

    from cogs import quiz_time as qt_mod
    from cogs.quiz_time import QuizTimeCog

    cog = QuizTimeCog.__new__(QuizTimeCog)
    sessions = {
        "v2" + "0" * 29: {"id": "v2" + "0" * 29,
                          "config": _json.dumps({"engine": "quiz_time_v2"})},
        "v1" + "0" * 29: {"id": "v1" + "0" * 29, "config": "{}"},
    }

    async def fake_get_session(sid):
        return sessions.get(sid)

    monkeypatch.setattr(qt_mod.quiz_time_store, "get_session",
                        fake_get_session)
    states = [
        {"session_id": "v2" + "0" * 29, "rule_id": 1},
        {"session_id": "v1" + "0" * 29, "rule_id": 2},
        {"session_id": "gone" + "0" * 27, "rule_id": 3},
    ]
    v2s = await cog._v2_session_ids(states)
    assert v2s == {"v2" + "0" * 29}


@pytest.mark.asyncio
async def test_v1_protects_only_live_v2_resources(monkeypatch):
    """Coexistence: V1 защищает ресурсы только ЖИВЫХ V2-runtime'ов.

    Строки мёртвых V2-сессий (crash без рестарта, abort) —
    бесхозные obligations: watchdog/emergency обязаны добить их,
    иначе QuizTimeV2-* правила и overwrites утекли бы навсегда
    (guard_recovery не подключён к runtime-циклу)."""
    import json as _json
    from types import SimpleNamespace

    from cogs import quiz_time as qt_mod
    from cogs.quiz_time import QuizTimeCog

    cog = QuizTimeCog.__new__(QuizTimeCog)
    v2_live = "v2" + "l" * 29
    v2_dead = "v2" + "d" * 29
    sessions = {
        v2_live: {"id": v2_live,
                  "config": _json.dumps({"engine": "quiz_time_v2"})},
        v2_dead: {"id": v2_dead,
                  "config": _json.dumps({"engine": "quiz_time_v2"})},
    }

    async def fake_get_session(sid):
        return sessions.get(sid)

    monkeypatch.setattr(qt_mod.quiz_time_store, "get_session",
                        fake_get_session)
    # Живой runtime только у v2_live; v2_dead — в runtimes с
    # stopped=True (abort завершился, записи о правилах остались).
    cog._v2_host = SimpleNamespace(runtimes={
        v2_live: SimpleNamespace(stopped=False),
        v2_dead: SimpleNamespace(stopped=True),
    })

    states = [{"session_id": v2_live}, {"session_id": v2_dead},
              {"session_id": "v1" + "0" * 29}]
    v2s = await cog._v2_session_ids(states)
    assert v2s == {v2_live, v2_dead}
    live = v2s & cog._live_v2_runtime_ids()
    assert live == {v2_live}

    # Slowmode-строки (SELECT * quiz_sessions): живой V2 пропускаем,
    # мёртвый V2 и V1 — подлежaт восстановлению V1-контуром.
    sess_rows = [
        {"id": v2_live, "config": sessions[v2_live]["config"]},
        {"id": v2_dead, "config": sessions[v2_dead]["config"]},
        {"id": "v1" + "0" * 29, "config": "{}"},
    ]
    assert cog._live_v2_session_ids(sess_rows) == {v2_live}
