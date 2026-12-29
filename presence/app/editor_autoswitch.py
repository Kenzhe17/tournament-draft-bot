"""Auto-switch Presets: автоматическое применение сохранённых пресетов
по времени/дням недели в timezone пользователя.

Архитектура:
- Настройки — одна строка presence.editor_autoswitch на пользователя:
  enabled, timezone (IANA), rules jsonb (порядок массива = приоритет),
  fallback_preset_id, active_preset_id, manual_override.
- Правила ссылаются на существующие editor_presets — копий нет.
- Выбор делает worker._tick через maybe_switch(): только для
  state='active' custom presence (Stop/idle, boost_lost,
  paused_offline, publishing, failed — не трогаем), под тем же
  advisory lock, что и остальные publish-операции (внутри
  apply_presence). Публикация идёт через editor_publisher —
  отдельного publisher/worker нет, REP не расходуется.
- Ручные действия (PUT/DELETE /api/editor/presence) выставляют
  manual_override ДО publish/stop — автоматизация не перезаписывает
  пользователя, пока он сам не сохранит настройки Auto-switch заново.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import db, editor, editor_presets, editor_publisher

logger = logging.getLogger(__name__)

MAX_RULES = 50
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_TIMEZONE = "UTC"


class AutoswitchError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------- validate


def _parse_hhmm(value: Any, field: str) -> int:
    """'HH:MM' → минуты от полуночи. None/невалидно → AutoswitchError."""
    if not isinstance(value, str) or not _TIME_RE.match(value):
        raise AutoswitchError(422, "invalid_rule")
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def _fmt_hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _valid_timezone(name: Any) -> str:
    if not isinstance(name, str) or not name or len(name) > 64:
        raise AutoswitchError(422, "invalid_timezone")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise AutoswitchError(422, "invalid_timezone") from None
    return name


def _preset_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AutoswitchError(422, "invalid_rule")
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise AutoswitchError(422, "invalid_rule") from None


def validate_settings(raw: Any) -> dict[str, Any]:
    """Нормализовать тело PUT /api/editor/autoswitch.

    Вход: {enabled, timezone, rules:[{preset_id,start,end,days}],
           fallback_preset_id}. Выход — каноническая структура для
    jsonb (start/end — минуты, days — список 0..6, Пн=0).
    """
    if not isinstance(raw, dict):
        raise AutoswitchError(422, "invalid_settings")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise AutoswitchError(422, "invalid_settings")
    timezone = _valid_timezone(raw.get("timezone") or DEFAULT_TIMEZONE)

    rules_raw = raw.get("rules")
    if rules_raw is None:
        rules_raw = []
    if not isinstance(rules_raw, list) or len(rules_raw) > MAX_RULES:
        raise AutoswitchError(422, "invalid_settings")

    rules: list[dict[str, Any]] = []
    for item in rules_raw:
        if not isinstance(item, dict):
            raise AutoswitchError(422, "invalid_rule")
        preset_id = _preset_id(item.get("preset_id"))
        if preset_id is None:
            raise AutoswitchError(422, "invalid_rule")
        start = _parse_hhmm(item.get("start"), "start")
        end = _parse_hhmm(item.get("end"), "end")
        if start == end:
            raise AutoswitchError(422, "invalid_rule")
        days_raw = item.get("days")
        if not isinstance(days_raw, list):
            raise AutoswitchError(422, "invalid_rule")
        days: list[int] = []
        for d in days_raw:
            if not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6:
                raise AutoswitchError(422, "invalid_rule")
            if d not in days:
                days.append(d)
        rules.append(
            {
                "preset_id": preset_id,
                "start": start,
                "end": end,
                "days": sorted(days),
            }
        )

    return {
        "enabled": enabled,
        "timezone": timezone,
        "rules": rules,
        "fallback_preset_id": _preset_id(raw.get("fallback_preset_id")),
    }


# -------------------------------------------------------------------- rows


def _decode_rules(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return raw if isinstance(raw, list) else []


def _settings_dict(row: Any) -> dict[str, Any]:
    """Строка БД → API-структура (время обратно в 'HH:MM')."""
    if row is None:
        return {
            "enabled": False,
            "timezone": DEFAULT_TIMEZONE,
            "rules": [],
            "fallback_preset_id": None,
            "active_preset_id": None,
            "manual_override": False,
        }
    rules = []
    for r in _decode_rules(row["rules"]):
        if not isinstance(r, dict):
            continue
        try:
            start = int(r["start"])
            end = int(r["end"])
        except (KeyError, TypeError, ValueError):
            continue
        rules.append(
            {
                "preset_id": str(r.get("preset_id") or ""),
                "start": _fmt_hhmm(start),
                "end": _fmt_hhmm(end),
                "days": [
                    d for d in (r.get("days") or [])
                    if isinstance(d, int) and 0 <= d <= 6
                ],
            }
        )
    return {
        "enabled": bool(row["enabled"]),
        "timezone": row["timezone"] or DEFAULT_TIMEZONE,
        "rules": rules,
        "fallback_preset_id": (
            str(row["fallback_preset_id"])
            if row["fallback_preset_id"] is not None
            else None
        ),
        "active_preset_id": (
            str(row["active_preset_id"])
            if row["active_preset_id"] is not None
            else None
        ),
        "manual_override": bool(row["manual_override"]),
    }


async def get_settings(discord_id: str) -> dict[str, Any]:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_autoswitch WHERE discord_id = $1",
        discord_id,
    )
    return _settings_dict(row)


async def save_settings(discord_id: str, raw: Any) -> dict[str, Any]:
    """Сохранить настройки. Все preset_id должны принадлежать
    пользователю — иначе 422. Сохранение снимает manual_override:
    пользователь явно пересматривает автоматизацию."""
    cfg = validate_settings(raw)
    ids = [r["preset_id"] for r in cfg["rules"]]
    if cfg["fallback_preset_id"]:
        ids.append(cfg["fallback_preset_id"])
    ids = list(dict.fromkeys(i for i in ids if i))
    if ids:
        rows = await db.fetch_all(
            """SELECT id::text AS id FROM presence.editor_presets
               WHERE discord_id = $1 AND id = ANY($2::uuid[])""",
            discord_id,
            ids,
        )
        owned = {r["id"] for r in rows}
        if any(i not in owned for i in ids):
            raise AutoswitchError(422, "unknown_preset")

    await db.execute(
        """INSERT INTO presence.editor_autoswitch
             (discord_id, enabled, timezone, rules, fallback_preset_id,
              manual_override, updated_at)
           VALUES ($1, $2, $3, $4::jsonb, $5::uuid, false, now())
           ON CONFLICT (discord_id) DO UPDATE SET
             enabled = EXCLUDED.enabled,
             timezone = EXCLUDED.timezone,
             rules = EXCLUDED.rules,
             fallback_preset_id = EXCLUDED.fallback_preset_id,
             manual_override = false,
             updated_at = now()""",
        discord_id,
        cfg["enabled"],
        cfg["timezone"],
        json.dumps(cfg["rules"], ensure_ascii=False),
        cfg["fallback_preset_id"],
    )
    return await get_settings(discord_id)


async def note_manual_action(discord_id: str) -> None:
    """Ручной Apply/Stop: приостановить включённую автоматизацию.

    Обновляем только существующую включённую строку: пользователи без
    Auto-switch не должны получать служебную запись. Вызов идёт ДО
    publish/stop — updated_at меняется, и уже выбранный maybe_switch
    отменяется guard'ом внутри apply_presence.
    """
    try:
        await db.execute(
            """UPDATE presence.editor_autoswitch
               SET manual_override = true, updated_at = now()
               WHERE discord_id = $1 AND enabled = true""",
            discord_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("autoswitch manual_override mark failed")


async def detach_preset(discord_id: str, preset_id: str) -> None:
    """Удалённый пресет не должен оставаться ссылкой в правилах:
    чистим rules, fallback и active_preset_id."""
    try:
        canonical_id = str(uuid.UUID(preset_id))
    except (ValueError, AttributeError, TypeError):
        return
    try:
        row = await db.fetch_one(
            "SELECT rules FROM presence.editor_autoswitch WHERE discord_id = $1",
            discord_id,
        )
        if row is None:
            return
        rules = [
            r for r in _decode_rules(row["rules"])
            if isinstance(r, dict) and str(r.get("preset_id")) != canonical_id
        ]
        await db.execute(
            """UPDATE presence.editor_autoswitch
               SET rules = $2::jsonb,
                   fallback_preset_id = CASE
                       WHEN fallback_preset_id = $3::uuid THEN NULL
                       ELSE fallback_preset_id END,
                   active_preset_id = CASE
                       WHEN active_preset_id = $3::uuid THEN NULL
                       ELSE active_preset_id END,
                   updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
            json.dumps(rules, ensure_ascii=False),
            canonical_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("autoswitch detach_preset failed")


# ------------------------------------------------------------------ choose


def _rule_matches(rule: dict[str, Any], now: datetime) -> bool:
    """Правило активно в локальное время now (tz-aware).

    days: 0=Пн..6=Вс (Python weekday). Интервал start>end переходит
    через полночь и принадлежит дню начала: 22:00–02:00 с days=[Пн]
    активно пн 22:00→вт 02:00.
    """
    days = rule.get("days") or []
    if not days:
        return False
    minute = now.hour * 60 + now.minute
    start, end = int(rule["start"]), int(rule["end"])
    wd = now.weekday()
    if start < end:
        return wd in days and start <= minute < end
    # через полночь
    if minute >= start:
        return wd in days
    if minute < end:
        return (wd - 1) % 7 in days
    return False


def choose_preset_id(
    settings: dict[str, Any], existing_ids: set[str], now: datetime
) -> str | None:
    """Первое совпавшее правило (порядок массива = приоритет) среди
    существующих пресетов; иначе fallback."""
    for rule in settings.get("rules") or []:
        pid = rule.get("preset_id") if isinstance(rule, dict) else None
        if pid in existing_ids:
            try:
                if _rule_matches(rule, now):
                    return pid
            except (KeyError, TypeError, ValueError):
                continue
    fb = settings.get("fallback_preset_id")
    if fb in existing_ids:
        return fb
    return None


def _local_now(timezone: str) -> datetime:
    try:
        return datetime.now(ZoneInfo(timezone))
    except Exception:  # noqa: BLE001 — битая tz не должна ронять worker
        return datetime.now(ZoneInfo(DEFAULT_TIMEZONE))


def _fill_missing_timezone(payload: dict[str, Any], pres_row: Any) -> None:
    """local_time считает полночь в timezone пользователя: если пресет
    сохранён без settings.timezone, подставляем timezone из последнего
    применённого конфига (туда её пишет клиент при каждом Apply)."""
    settings = payload.get("settings")
    if isinstance(settings, dict) and str(settings.get("timezone") or "").strip():
        return
    stored = editor_publisher._parse_stored_config(
        pres_row["config"] if pres_row is not None else None
    )
    stored_settings = stored.get("settings")
    tz = (
        stored_settings.get("timezone")
        if isinstance(stored_settings, dict)
        else None
    )
    if not (isinstance(tz, str) and tz.strip()):
        return
    if not isinstance(settings, dict):
        payload["settings"] = settings = {}
    settings["timezone"] = tz.strip()[:64]


# ------------------------------------------------------------------ worker


async def maybe_switch(discord_id: str, invite_url: str | None) -> None:
    """Один шаг Auto-switch для пользователя (вызывается из worker).

    Действует только при state='active': idle (Stop), boost_lost
    (потеря member-доступа), paused_offline, publishing и failed не
    трогаем. Идемпотентно:
    тот же пресет не репаблишится; гонка с ручным Apply закрыта
    expected_hash внутри apply_presence.
    """
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_autoswitch WHERE discord_id = $1",
        discord_id,
    )
    if row is None or not row["enabled"] or row["manual_override"]:
        return

    pres = await db.fetch_one(
        "SELECT state, config_hash, version, published_version, config "
        "FROM presence.editor_presence WHERE discord_id = $1",
        discord_id,
    )
    if pres is None or pres["state"] != "active":
        return

    preset_rows = await db.fetch_all(
        "SELECT id::text AS id FROM presence.editor_presets "
        "WHERE discord_id = $1",
        discord_id,
    )
    existing = {r["id"] for r in preset_rows}
    settings = {
        "rules": _decode_rules(row["rules"]),
        "fallback_preset_id": (
            str(row["fallback_preset_id"])
            if row["fallback_preset_id"] is not None else None
        ),
    }
    chosen = choose_preset_id(settings, existing, _local_now(row["timezone"]))
    if chosen is None:
        return

    payload = await editor_presets.get_preset_payload(discord_id, chosen)
    if payload is None:
        return  # пресет удалён между выборкой и чтением
    _fill_missing_timezone(payload, pres)

    chosen_hash = editor_publisher._config_hash(payload)
    if (
        pres["config_hash"] == chosen_hash
        and pres["published_version"] is not None
        and int(pres["published_version"]) == int(pres["version"])
    ):
        return  # уже опубликован этот пресет — не дублируем

    # Access-gate: автопереключение не обходит проверку членства.
    access = await editor.evaluate_access(discord_id)
    if not access.can_edit:
        return

    # current_hash=None не должен превращаться в manual apply без guard:
    # пустая строка гарантированно не совпадёт с config_hash в БД.
    current_hash = pres["config_hash"] or ""
    try:
        state = await editor_publisher.apply_presence(
            discord_id, payload, invite_url,
            expected_hash=current_hash,
            expected_autoswitch_updated_at=row["updated_at"],
            preset_id=chosen,
        )
    except editor_publisher.PublishError as exc:
        # kill_switch / reauthorization / прочие publish-отказы —
        # не ошибка автоматизации, просто пропускаем тик.
        logger.info("autoswitch apply skipped for %s: %s", discord_id, exc.detail)
        return
    if state.get("state") not in ("active", "publishing"):
        return
    # apply_presence может вернуть текущее состояние при abort guard'а
    # (Stop/ручной Apply/удаление пресета): active_preset_id обновляем
    # только если в presence действительно записан выбранный config.
    fresh = await db.fetch_one(
        "SELECT config_hash FROM presence.editor_presence WHERE discord_id = $1",
        discord_id,
    )
    if fresh is None or fresh["config_hash"] != chosen_hash:
        return
    await db.execute(
        """UPDATE presence.editor_autoswitch
           SET active_preset_id = $2::uuid, updated_at = now()
           WHERE discord_id = $1
             AND enabled = true
             AND manual_override = false""",
        discord_id,
        chosen,
    )
    logger.info("autoswitch applied preset %s for %s", chosen, discord_id)


async def due_discord_ids(limit: int = 200) -> list[str]:
    """Пользователи, у которых auto-switch включён и custom активен."""
    rows = await db.fetch_all(
        """SELECT a.discord_id FROM presence.editor_autoswitch a
           JOIN presence.editor_presence p ON p.discord_id = a.discord_id
           WHERE a.enabled = true
             AND a.manual_override = false
             AND p.state = 'active'
           LIMIT $1""",
        limit,
    )
    return [r["discord_id"] for r in rows]
