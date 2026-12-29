"""Целостность каталога шаблонов Presence (16 шаблонов, schema v2).

Без БД: templates.json + build_activity + файлы ассетов.
"""

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "presence"))
sys.path.insert(0, str(ROOT))

from app import catalog, presence  # noqa: E402
from app.editor_presets import validate_payload  # noqa: E402
from services.presence_status_policy import validate_catalog  # noqa: E402

ASSETS = ROOT / "presence" / "web" / "assets"
INVITE = "https://discord.gg/r-z3-1196165488565289012"

PRESERVED = {"silver_bloom", "only_you", "fallen_angel"}
MIWA = {
    "moonlight", "gta_vi", "daydream", "meow_meow", "life_is_a_dream",
    "angel", "white_silence", "heavenly", "hell_sings", "my_heart",
    "where_to_find_me", "starry_night", "winter_wonderland",
}


def test_catalog_has_16_unique_templates():
    assert len(catalog.TEMPLATES) == 16
    ids = [t.id for t in catalog.TEMPLATES]
    names = [t.display_name for t in catalog.TEMPLATES]
    assert len(set(ids)) == 16
    assert len(set(names)) == 16
    assert {t.id for t in catalog.TEMPLATES} == MIWA | PRESERVED


def test_templates_json_schema_and_assets():
    data = json.loads(
        (ROOT / "presence" / "templates.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == 2
    for t in data["templates"]:
        for key in ("large_image_file", "small_image_file"):
            f = t.get(key)
            if f:
                assert (ROOT / "presence" / "web" / f).exists(), f"{t['id']}:{f}"
        for b in t.get("buttons") or []:
            assert b["url_env"] == "RIZ3_SERVER_INVITE_URL"
        assert t.get("emoji_name", "").startswith("pz_")
        assert (ASSETS / f"emoji_{t['id']}.png").exists()


def test_activity_name_length_within_discord_limits():
    # Discord требует name длиной 2–128 символов; односимвольные
    # activity_name отклоняются headless-session API (400/50035).
    for t in catalog.TEMPLATES:
        assert 2 <= len(t.activity_name) <= 128, t.id


def test_public_list_validates_and_has_images():
    cat = validate_catalog(
        {"kill_switch": False,
         "templates": catalog.public_list("https://p.example.com")})
    assert len(cat["templates"]) == 16
    for t in cat["templates"]:
        assert t["image"].startswith("https://p.example.com/assets/")
        assert Path(t["image"]).suffix in {".png", ".jpg", ".jpeg", ".gif"}


@pytest.mark.parametrize("tpl", catalog.TEMPLATES, ids=lambda t: t.id)
def test_build_activity_all_templates(tpl):
    user = {"template_id": tpl.id, "discord_id": "123456789"}
    act = presence.build_activity(
        user, "https://p.example.com", INVITE, start_ts=1_700_000_000.0)
    assert act["name"] and len(act["name"]) <= 128
    assert act["type"] in (0, 1, 2, 3, 5)
    assert act["platform"] in {"desktop", "xbox", "ps5", "ios", "android"}
    assert act["assets"]["large_image"].startswith("https://p.example.com/assets/")
    # Все URL-поля ведут только на инвайт сервера.
    urls = [b["url"] for b in act.get("buttons", [])]
    urls += [act.get("details_url"), act.get("state_url")]
    for u in urls:
        if u:
            assert u == INVITE
    ts = act.get("timestamps")
    if tpl.timer == "none":
        assert ts is None
    elif tpl.timer == "elapsed":
        start = int(ts["start"])
        # offset сдвигает старт назад, но не в прошлое-время-ноль
        assert start > 0
        assert start <= int(1_700_000_000.0 * 1000)
    elif tpl.timer == "progress":
        assert int(ts["end"]) > int(ts["start"]) > 0


def test_elapsed_offset_and_progress_windows():
    user = {"template_id": "moonlight", "discord_id": "1"}
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=1_700_000_000.0)
    # offset 60 мин: start = base - 3600s
    assert act["timestamps"]["start"] == str(int((1_700_000_000.0 - 3600) * 1000))

    user["template_id"] = "heavenly"
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=1_700_000_000.0,
        now=1_700_000_000.0)
    assert act["timestamps"]["end"] == str(int((1_700_000_000.0 + 210) * 1000))

    user["template_id"] = "only_you"
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=1_700_000_000.0)
    assert act["timestamps"]["start"] == str(int(1_700_000_000.0 * 1000))


def test_progress_timer_loops_cycles():
    # heavenly: duration 210s (3:30). Окно — текущий цикл от якоря.
    user = {"template_id": "heavenly", "discord_id": "1"}
    base = 1_700_000_000.0

    # t=base+100: середина первого цикла
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=base, now=base + 100)
    assert act["timestamps"]["start"] == str(int(base * 1000))
    assert act["timestamps"]["end"] == str(int((base + 210) * 1000))

    # t=base+215: 5 секунд во втором цикле — переход 3:30 → 0:00 → 0:05
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=base, now=base + 215)
    assert act["timestamps"]["start"] == str(int((base + 210) * 1000))
    assert act["timestamps"]["end"] == str(int((base + 420) * 1000))

    # t=base+500: третий цикл, позиция 80с
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=base, now=base + 500)
    assert act["timestamps"]["start"] == str(int((base + 420) * 1000))
    assert act["timestamps"]["end"] == str(int((base + 630) * 1000))


def test_progress_timer_resume_after_offline():
    # Якорь start_ts сдвигается на сумму пауз (считает publish_user):
    # после offline/online цикл продолжается от новой точки,
    # окно остаётся валидным и не застывает.
    user = {"template_id": "heavenly", "discord_id": "1"}
    resumed_anchor = 1_700_003_600.0  # base + 1ч оффлайн-компенсации
    act = presence.build_activity(
        user, "https://p", INVITE, start_ts=resumed_anchor,
        now=resumed_anchor + 30)
    assert act["timestamps"]["start"] == str(int(resumed_anchor * 1000))
    assert act["timestamps"]["end"] == str(int((resumed_anchor + 210) * 1000))


def test_progress_timer_all_templates_valid_window():
    for tpl in catalog.TEMPLATES:
        if tpl.timer != "progress" or not tpl.timer_duration_secs:
            continue
        user = {"template_id": tpl.id, "discord_id": "1"}
        base = 1_700_000_000.0
        for offset in (1.0, tpl.timer_duration_secs / 2,
                       tpl.timer_duration_secs + 7):
            act = presence.build_activity(
                user, "https://p", INVITE, start_ts=base, now=base + offset)
            start = int(act["timestamps"]["start"])
            end = int(act["timestamps"]["end"])
            assert end - start == int(tpl.timer_duration_secs * 1000)
            # окно содержит now (допуск на ms-усечение)
            assert start <= int((base + offset) * 1000) <= end + 1000


def test_buttons_never_empty_array():
    # Discord требует 1–2 кнопки: пустой список нельзя передавать —
    # поле должно отсутствовать вовсе (иначе 400/50035 в проде).
    for tpl in catalog.TEMPLATES:
        user = {"template_id": tpl.id, "discord_id": "1"}
        act = presence.build_activity(
            user, "https://p", INVITE, start_ts=time.time())
        buttons = act.get("buttons")
        if not tpl.button_labels:
            assert buttons is None, tpl.id
        else:
            assert buttons is not None, tpl.id
            assert 1 <= len(buttons) <= 2, tpl.id
            for b in buttons:
                assert b["url"] == INVITE
                assert 1 <= len(b["label"]) <= 32


def test_party_size_is_object_schema():
    # Discord ожидает party.size = {"current": n, "max": m},
    # а не массив [current, max] (ошибка 50035 в проде).
    for tpl in catalog.TEMPLATES:
        user = {"template_id": tpl.id, "discord_id": "1"}
        act = presence.build_activity(
            user, "https://p", INVITE, start_ts=time.time())
        party = act.get("party")
        if not tpl.party_max:
            assert party is None, tpl.id
            continue
        assert isinstance(party["size"], dict), tpl.id
        assert isinstance(party["size"]["current"], int)
        assert isinstance(party["size"]["max"], int)
        assert party["size"]["max"] == int(tpl.party_max)


def test_unknown_template_falls_back_to_default():
    # Пользователи со старыми template_id не ломают publish:
    # catalog.get отдаёт DEFAULT_TEMPLATE.
    tpl = catalog.get("rainroom")
    assert tpl.id == catalog.DEFAULT_TEMPLATE
    act = presence.build_activity(
        {"template_id": "rainroom", "discord_id": "1"},
        "https://p", INVITE, start_ts=time.time())
    assert act["name"]


# ------------------------------------------------- editor mapping (6.4)


def test_editor_templates_has_exactly_16():
    items = catalog.editor_templates("https://presence.example.test")
    assert len(items) == 16
    assert [t["id"] for t in items] == [t.id for t in catalog.TEMPLATES]
    assert len({t["id"] for t in items}) == 16
    for t in items:
        assert t["name"] == catalog.get(t["id"]).display_name
        cfg = t["config"]
        # Каждая карточка проходит валидацию пресетов редактора.
        validate_payload({"config": cfg})


def test_editor_templates_timer_mapping():
    items = {t["id"]: t["config"]["timer"] for t in catalog.editor_templates("https://p")}
    tpl_by_id = {t.id: t for t in catalog.TEMPLATES}
    for tid, timer in items.items():
        src = tpl_by_id[tid]
        if src.timer == "elapsed":
            assert timer["mode"] == "custom_elapsed", tid
            assert timer["elapsedSeconds"] == src.timer_offset_mins * 60, tid
        elif src.timer == "progress":
            assert timer["mode"] == "progress_bar", tid
            assert timer["durationSeconds"] == src.timer_duration_secs, tid
        else:
            assert timer["mode"] == "off", tid


def test_editor_templates_fields_match_source():
    items = {t["id"]: t for t in catalog.editor_templates("https://presence.example.test")}
    for tid, item in items.items():
        src = catalog.get(tid)
        cfg = item["config"]
        assert cfg["name"] == src.activity_name[:128], tid
        assert cfg["details"] == (src.details or "")[:128], tid
        assert cfg["state"] == (src.state or "")[:128], tid
        assert cfg["platform"] == (src.platform or "desktop"), tid
        assert cfg["partyCurrent"] == src.party_current, tid
        assert cfg["partyMax"] == src.party_max, tid
        assert cfg["largeImage"]["url"].endswith(f"/assets/{src.image_file}"), tid
        if src.small_image_file:
            assert cfg["smallImage"]["url"].endswith(f"/assets/{src.small_image_file}"), tid
        else:
            assert cfg["smallImage"]["url"] == "", tid
        labels = [b["label"] for b in cfg["buttons"]]
        assert labels[: len(src.button_labels)] == [
            l[:32] for l in src.button_labels
        ], tid


def test_editor_templates_spot_check_moonlight():
    items = {t["id"]: t for t in catalog.editor_templates("https://p")}
    cfg = items["moonlight"]["config"]
    assert cfg["activityType"] == "playing"
    assert cfg["platform"] == "xbox"
    assert cfg["timer"] == {
        "mode": "custom_elapsed",
        "elapsedSeconds": 3600,
        "durationSeconds": 0,
        "endAt": "",
    }
    assert cfg["largeImage"]["url"] == "https://p/assets/moonlight.png"
    assert cfg["buttons"][0]["label"] == "𖤐"
