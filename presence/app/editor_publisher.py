"""Custom Presence Publisher: публикация конфигурации Editor в Discord.

Отдельный контур от шаблонов (presence.py + presence.users): токены
берутся из presence.editor_auth, состояние — в presence.editor_presence.

Гарантии:
- scope sdk.social_layer_presence проверяется до любой публикации;
  старые токены identify+guilds → reauthorization_required.
- Публикация сериализована общим advisory lock `presence-publish:{id}` —
  тем же, что у template publish: два источника не гонятся.
- Идемпотентность: тот же config_hash не создаёт новую сессию.
- Version guard: результат пишется только если version не устарела.
- Токены и session token — только в зашифрованном виде, в логи не идут.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import time
from datetime import UTC, datetime, tzinfo
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import crypto, db, discord_api
from .config import SETTINGS

logger = logging.getLogger(__name__)

PUBLISH_SCOPE = "sdk.social_layer_presence"
TOKEN_REFRESH_MARGIN = 300

STATES = (
    "idle", "publishing", "active", "failed", "boost_lost", "paused_offline",
)

# Worker heartbeat: Discord headless-session живёт ~20 минут.
HEARTBEAT_INTERVAL_SECONDS = 14 * 60
# 'publishing' старше этого возраста — результат apply потерян (крэш),
# worker репаблишит по stale-правилу.
STALE_PUBLISHING_SECONDS = 10 * 60
# Access re-check (member-гейт) не чаще раза в час; при ошибке
# member API — повтор через ~5 минут (last_boost_check_at сдвигается
# назад; имя колонки legacy — boost-era).
ACCESS_RECHECK_SECONDS = 60 * 60
ACCESS_RECHECK_RETRY_SECONDS = 5 * 60

# Custom Presence подавляет template lifecycle, пока он «владеет»
# присутствием. 'failed' НЕ подавляет: шаблон возобновляется, а
# custom продолжает retry по backoff — последний успешный publish
# побеждает. 'paused_offline' подавляет: на online-переходе custom
# имеет приоритет и восстанавливается через resume-путь, шаблон
# не должен занять его место. 'boost_lost' (legacy-имя: потеря
# member-доступа, т.е. подтверждённый выход с сервера)/'idle' —
# template работает как обычно.
CUSTOM_SUPPRESS_STATES = ("active", "publishing", "paused_offline")

_ACTIVITY_TYPES = {"playing": 0, "streaming": 1, "listening": 2, "watching": 3, "competing": 5}
_PLATFORMS = {"desktop", "ios", "android", "xbox", "ps5", "ps4"}
_PROGRESS_TYPES = {"listening", "watching"}


class PublishError(Exception):
    """Ошибка публикации с HTTP-семантикой для API-слоя."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ------------------------------------------------------------- scope/token


def has_publish_scope(scope: str | None) -> bool:
    return bool(scope) and PUBLISH_SCOPE in scope.split()


async def ensure_editor_token(auth: dict[str, Any]) -> str | None:
    """Валидный plaintext access token из editor_auth (зеркало
    presence.ensure_fresh_token, но для editor-таблицы)."""
    expires_at = auth.get("token_expires_at")
    exp_ts = expires_at.timestamp() if expires_at else 0
    access_enc = auth.get("access_token") or ""
    refresh_enc = auth.get("refresh_token") or ""

    if access_enc and exp_ts - time.time() > TOKEN_REFRESH_MARGIN:
        try:
            return crypto.decrypt(access_enc)
        except RuntimeError:
            pass

    if not refresh_enc:
        return crypto.decrypt(access_enc) if access_enc else None

    try:
        refresh_token = crypto.decrypt(refresh_enc)
        tokens = await discord_api.refresh(refresh_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("editor token refresh failed for %s: %s", auth["discord_id"], exc.error)
        return None
    except Exception:  # noqa: BLE001
        logger.exception("editor token refresh crashed for %s", auth["discord_id"])
        return None

    await db.execute(
        """UPDATE presence.editor_auth
           SET access_token = $2, refresh_token = COALESCE($3, refresh_token),
               token_expires_at = to_timestamp($4), updated_at = now()
           WHERE discord_id = $1""",
        auth["discord_id"],
        crypto.encrypt(tokens.access_token),
        crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
        tokens.expires_at,
    )
    return tokens.access_token


async def _editor_auth(discord_id: str) -> dict[str, Any] | None:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_auth WHERE discord_id = $1", discord_id
    )
    return dict(row) if row else None


# ------------------------------------------------------- activity builder


def _safe_https_url(value: Any) -> str | None:
    """Строгая проверка внешнего URL изображения: https, публичный
    хост, не localhost/IP-private. None — не использовать."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url.startswith("https://") or len(url) > 512:
        return None
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return None
    if not host or "." not in host or host.lower() in {"localhost"}:
        return None
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return None
    except ValueError:
        pass  # обычный домен — ок
    return url


def _ms(ts: float) -> str:
    return str(int(ts * 1000))


def _loop_window(phase0: float, duration: float) -> tuple[float, float]:
    """Окно текущего цикла зацикленного таймера: (start, end) unix.

    Таймеры с фиксированной длительностью (countdown, progress_bar)
    повторяются: после достижения конца цикл начинается заново.
    phase0 — момент начала отсчёта (для progress_bar за вычетом
    уже прошедших elapsedSeconds). Позиция в цикле считается по
    модулю — окно всегда покрывает «сейчас».
    """
    now = time.time()
    pos = (now - phase0) % duration
    start = now - pos
    return start, start + duration


def _loop_timer_end(config: dict[str, Any], anchor: float) -> float | None:
    """Unix-время конца текущего цикла для зацикленных таймеров.

    None — режим без повторяющегося окна (count_up, custom_elapsed,
    date_countdown, local_time, off или невалидная длительность).
    Используется для next_retry_at: worker репаблишит ровно на
    границе цикла, и Discord-клиент не видит «застывшего» таймера.
    """
    timer = config.get("timer") if isinstance(config.get("timer"), dict) else {}
    mode = timer.get("mode")
    duration = timer.get("durationSeconds")
    if (
        mode not in ("countdown", "progress_bar")
        or not isinstance(duration, int)
        or isinstance(duration, bool)
        or duration <= 0
    ):
        return None
    elapsed = timer.get("elapsedSeconds")
    offset = (
        max(0, elapsed)
        if mode == "progress_bar" and isinstance(elapsed, int)
        and not isinstance(elapsed, bool)
        else 0
    )
    _start, end = _loop_window(anchor - offset, float(duration))
    return end


def _config_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _parse_end_at(value: str) -> datetime | None:
    """ISO-8601 endAt → aware datetime.

    Значение с offset/Z — абсолютный момент. Legacy naive
    (YYYY-MM-DDTHH:mm из конфигов до этапа 5.8.1) трактуется как
    UTC: на production (Railway=UTC) это в точности прежнее
    поведение, а зависимость от timezone сервера убирается.
    """
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _user_timezone(name: Any) -> tzinfo:
    """IANA timezone пользователя → tzinfo; fallback UTC."""
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return UTC


async def _kill_switch_on() -> bool:
    """Kill switch (env PRESENCE_KILL_SWITCH или kv-флаг admin API).

    Проверяется внутри advisory lock перед каждой публикацией:
    ручной Apply не может обойти аварийную остановку. Вызывается
    только из publish-путей — stop/pause-операции не блокируются.
    """
    from . import presence

    return await presence.kill_switch_enabled()


# ------------------------------------------------------- offline marker
#
# Последний известный Discord-статус пользователя (presence-state
# события бота). Маркер — kv-запись без advisory lock: он виден
# publish-путям сразу, в т.ч. пока _publish_locked ждёт Discord API.
# Без него offline, обработанный до захвата lock'а публикацией,
# «терялся»: pause_for_offline видел idle/None и ничего не делал,
# а apply затем публиковал Activity оффлайн-пользователю.

_OFFLINE_KV_PREFIX = "editor_offline:"


async def mark_offline(discord_id: str) -> None:
    """Зафиксировать offline-статус (presence-state событие)."""
    await db.kv_set(_OFFLINE_KV_PREFIX + discord_id, time.time())


async def mark_online(discord_id: str) -> None:
    """Снять offline-маркер (presence-state online событие)."""
    await db.kv_set(_OFFLINE_KV_PREFIX + discord_id, False)


async def _offline_marked(discord_id: str) -> bool:
    return bool(await db.kv_get(_OFFLINE_KV_PREFIX + discord_id, False))


async def _offline_state(discord_id: str) -> str:
    """Три состояния маркера: 'offline' | 'online' | 'unknown'.

    'unknown' — события presence-state ещё не было (или kv-запись
    не удалась): для pause_for_offline это НЕ доказательство онлайна,
    паузу выполняем как раньше. Пропускаем паузу только при явном
    'online' — более новом online-событии.
    """
    value = await db.kv_get(_OFFLINE_KV_PREFIX + discord_id, None)
    if value is None:
        return "unknown"
    return "offline" if value else "online"


async def _user_offline(conn: Any, discord_id: str) -> bool:
    """Последний известный Discord-статус пользователя = offline.

    Источники: kv-маркер presence-state (все пользователи, включая
    editor-only) и paused_at template-контура — страховка на случай,
    если маркер не записался. Отсутствие обоих ≠ offline: сервис
    просто не знает статус (editor-only до первого события).
    """
    if await _offline_marked(discord_id):
        return True
    return await _online_status(conn, discord_id) is False


def _payload_hide_when_offline(payload: dict[str, Any]) -> bool:
    """Hide when Offline из применяемого payload.

    Зеркалит _hide_when_offline для сохранённой строки: default True
    (включая legacy-записи без settings).
    """
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        return True
    return settings.get("hideWhenOffline") is not False


async def _retire_session(access: str, session_token: str | None) -> None:
    """Best-effort удаление конкретной headless-сессии.

    Вызывается, когда publish завершился после смены lifecycle
    (offline/kill switch): удаляем именно токен, созданный этой
    публикацией, — более новая сессия не затрагивается. Ошибки
    Discord API глотаем: состояние уже переведено в безопасное,
    повторная попытка — следующим heartbeat.
    """
    if not session_token:
        return
    try:
        await discord_api.headless_delete(access, session_token)
    except Exception:  # noqa: BLE001
        logger.warning("editor retire session failed")


def build_custom_activity(
    config: dict[str, Any],
    discord_id: str,
    invite_url: str | None,
    timer_anchor: float,
    *,
    user_timezone: str | None = None,
) -> dict[str, Any]:
    """PresenceConfig (camelCase, уже провалидирован) → Discord payload.

    Правила: только whitelist-поля, timestamps строками ms,
    party.size объектом, кнопки — только с серверным invite URL,
    application_id — серверный, status_display_type не отправляем.
    """
    name = str(config.get("name") or "").strip()
    if not name:
        raise PublishError(422, "empty_name")
    activity: dict[str, Any] = {
        "name": name[:128],
        "type": _ACTIVITY_TYPES.get(config.get("activityType"), 0),
        "application_id": SETTINGS.discord_client_id,
    }
    platform = config.get("platform")
    if platform in _PLATFORMS:
        activity["platform"] = platform

    details = str(config.get("details") or "").strip()
    state = str(config.get("state") or "").strip()
    if details:
        activity["details"] = details[:128]
    if state:
        activity["state"] = state[:128]
    # Скрытая ссылка на сервер: details/state становятся кликабельными
    # (details_url/state_url), внешний вид текста не меняется.
    if invite_url:
        if details:
            activity["details_url"] = invite_url
        if state:
            activity["state_url"] = invite_url

    assets: dict[str, Any] = {}
    for key, url_key, cfg_text_key, text_key in (
        ("largeImage", "large_image", "largeText", "large_text"),
        ("smallImage", "small_image", "smallText", "small_text"),
    ):
        img = config.get(key)
        url = _safe_https_url(img.get("url")) if isinstance(img, dict) else None
        if url:
            assets[url_key] = url
            text = str(config.get(cfg_text_key) or "").strip()
            if text:
                assets[text_key] = text[:128]
    if assets:
        activity["assets"] = assets

    # Кнопки: только непустые label (≤32), URL — серверный invite,
    # клиентский URL никогда не используется.
    if invite_url:
        labels = []
        buttons = config.get("buttons")
        if isinstance(buttons, list):
            for b in buttons[:2]:
                if isinstance(b, dict):
                    label = str(b.get("label") or "").strip()[:32]
                    if label:
                        labels.append(label)
        if labels:
            activity["buttons"] = [
                {"label": label, "url": invite_url} for label in labels
            ]

    cur, mx = config.get("partyCurrent"), config.get("partyMax")
    if (
        isinstance(cur, int)
        and not isinstance(cur, bool)
        and isinstance(mx, int)
        and not isinstance(mx, bool)
        and 1 <= cur <= mx <= 1_000_000
    ):
        activity["party"] = {
            "id": str(discord_id),
            "size": {"current": cur, "max": mx},
        }

    timer = config.get("timer") if isinstance(config.get("timer"), dict) else {}
    mode = timer.get("mode")
    elapsed = timer.get("elapsedSeconds") if isinstance(timer.get("elapsedSeconds"), int) else 0
    duration = timer.get("durationSeconds") if isinstance(timer.get("durationSeconds"), int) else 0
    end_at = timer.get("endAt")
    ts: dict[str, str] = {}
    if mode == "count_up":
        ts["start"] = _ms(timer_anchor)
    elif mode == "custom_elapsed" and elapsed > 0:
        ts["start"] = _ms(timer_anchor - elapsed)
    elif mode == "countdown" and duration > 0:
        # Циклический отсчёт: окно текущего круга — после end
        # таймер начинается заново с полной длительности.
        start, end = _loop_window(timer_anchor, float(duration))
        ts["start"] = _ms(start)
        ts["end"] = _ms(end)
    elif mode == "date_countdown" and isinstance(end_at, str) and end_at:
        end_dt = _parse_end_at(end_at.strip())
        if end_dt is not None:
            ts["start"] = _ms(timer_anchor)
            ts["end"] = _ms(end_dt.timestamp())
    elif mode == "progress_bar" and duration > 0 and activity["type"] in (2, 3):
        # Прогресс зациклен: elapsedSeconds задаёт фазу внутри
        # первого круга, дальше окно повторяется по модулю duration.
        start, end = _loop_window(
            timer_anchor - max(0, elapsed), float(duration)
        )
        ts["start"] = _ms(start)
        ts["end"] = _ms(end)
    elif mode == "local_time":
        # Полночь в timezone пользователя (settings.timezone), а не
        # сервера. Пересчёт на каждой публикации: heartbeat ~14 мин
        # обновляет значение, на границе суток таймер корректно
        # сбрасывается. Fallback — UTC при отсутствии/невалидной tz.
        tz = _user_timezone(user_timezone)
        day_start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        ts["start"] = _ms(day_start.timestamp())
    if ts:
        activity["timestamps"] = ts
    return activity


# ------------------------------------------------------------- state read


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value)


def state_payload(row: dict[str, Any] | None) -> dict[str, Any]:
    if row is None:
        return {
            "state": "idle",
            "version": 0,
            "published_version": None,
            "last_error": None,
            "session_at": None,
            "updated_at": None,
        }
    return {
        "state": row["state"],
        "version": int(row["version"] or 0),
        "published_version": (
            int(row["published_version"]) if row["published_version"] is not None else None
        ),
        "last_error": row["last_error"],
        "session_at": _iso(row["session_at"]),
        "updated_at": _iso(row["updated_at"]),
        "boost_status": row.get("boost_status"),
    }


async def get_state(discord_id: str) -> dict[str, Any]:
    row = await db.fetch_one(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", discord_id
    )
    return state_payload(dict(row) if row else None)


async def custom_presence_suppresses(discord_id: str) -> bool:
    """True, если Custom Presence подавляет template lifecycle
    (active/publishing/paused_offline). Используется publish/toggle/
    online путями перед публикацией шаблона."""
    state = await db.fetch_val(
        "SELECT state FROM presence.editor_presence WHERE discord_id = $1",
        discord_id,
    )
    return state in CUSTOM_SUPPRESS_STATES


def _parse_stored_config(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _ts(value: Any) -> float:
    if value is None:
        return 0.0
    if hasattr(value, "timestamp"):
        return float(value.timestamp())
    return float(value)


def _heartbeat_due(row: dict[str, Any], now: float) -> bool:
    """Нужна ли републикация custom presence на этом тике."""
    state = row["state"]
    retry = row.get("next_retry_at")
    retry_due = retry is not None and _ts(retry) <= now
    if state == "active":
        session_ts = _ts(row.get("session_at"))
        session_stale = (
            row.get("session_at") is None
            or now - session_ts >= HEARTBEAT_INTERVAL_SECONDS
        )
        return session_stale or retry_due
    if state == "failed":
        # next_retry_at всегда выставлен при ошибке; NULL — репаблишим сразу.
        return retry is None or retry_due
    # 'paused_offline' и протухший 'publishing' — всегда due
    # (publishing дополнительно фильтруется по updated_at снаружи).
    return True


async def _delete_headless(discord_id: str, session_enc: str | None) -> None:
    """Best-effort удаление headless-сессии custom presence."""
    if not session_enc:
        return
    try:
        auth = await _editor_auth(discord_id)
        if auth is None or not has_publish_scope(auth.get("scope")):
            return
        access = await ensure_editor_token(auth)
        if access:
            await discord_api.headless_delete(access, crypto.decrypt(session_enc))
    except Exception:  # noqa: BLE001
        logger.warning("editor session delete failed for %s", discord_id)


async def _access_gate(
    conn: Any, discord_id: str, row: dict[str, Any], *, force_eval: bool = False
) -> str:
    """Периодическая проверка member-доступа для custom presence.

    Возвращает:
      "fresh"        — проверка была недавно, eval не выполнялся;
      "ok"           — членство подтверждено (буст не требуется);
      "check_failed" — временная ошибка Discord member API (не потеря);
      "lost"         — доступ подтверждённо потерян (пользователь
                       покинул сервер): сессия удалена,
                       state='boost_lost' (legacy-имя состояния).

    force_eval обходит троттлинг (resume из paused_offline без
    свежего 'active'-статуса доступа).
    """
    last = row.get("last_boost_check_at")
    now = time.time()
    if (
        not force_eval
        and last is not None
        and now - _ts(last) < ACCESS_RECHECK_SECONDS
    ):
        return "fresh"

    from . import editor  # локальный импорт: editor не зависит от publisher

    info = await editor.evaluate_access(discord_id)
    if info.reason == "check_failed":
        await conn.execute(
            """UPDATE presence.editor_presence
               SET last_boost_check_at = now() - make_interval(secs => $2),
                   boost_status = 'check_failed', updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
            ACCESS_RECHECK_RETRY_SECONDS,
        )
        return "check_failed"
    if info.can_edit:
        await conn.execute(
            """UPDATE presence.editor_presence
               SET last_boost_check_at = now(), boost_status = 'active',
                   updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
        )
        return "ok"

    # Подтверждённая потеря member-доступа (not_member — пользователь
    # покинул сервер): под общим lock удаляем сессию и паркуем custom
    # presence. Template lifecycle возобновляется сам — state больше
    # не suppress.
    await _delete_headless(discord_id, row.get("session_token"))
    await conn.execute(
        """UPDATE presence.editor_presence
           SET state = 'boost_lost', session_token = NULL, session_at = NULL,
               boost_status = 'lost', last_error = 'boost_lost',
               next_retry_at = NULL, fail_count = 0, updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )
    logger.info("editor presence access lost for %s", discord_id)
    return "lost"


# ---------------------------------------------------------------- publish


async def _publish_locked(
    conn: Any,
    discord_id: str,
    auth: dict[str, Any],
    payload: dict[str, Any],
    invite_url: str | None,
    version: int,
    timer_anchor: float,
) -> dict[str, Any]:
    """Выполнить headless publish внутри advisory lock.

    conn — соединение, держащее pg_advisory_lock. Все UPDATE state
    идут с version-guard: устаревший результат не перезапишет новый.
    """
    access = await ensure_editor_token(auth)
    if not access:
        await _set_state(
            conn, discord_id, version, "failed", "no_access_token",
            next_retry=600,
        )
        return state_payload(await _row(conn, discord_id))

    session_enc = auth.get("_session_token_enc") or ""
    session_token = None
    if session_enc:
        try:
            session_token = crypto.decrypt(session_enc)
        except RuntimeError:
            session_token = None

    settings = payload.get("settings")
    try:
        activity = build_custom_activity(
            payload["config"],
            discord_id,
            invite_url,
            timer_anchor,
            user_timezone=(
                settings.get("timezone") if isinstance(settings, dict) else None
            ),
        )
        activity_json = json.dumps(activity, ensure_ascii=False)
    except PublishError as exc:
        # Ошибка валидации конфига (напр. пустое имя) — паркуем в
        # 'failed', а не оставляем вечный 'publishing': stale-recovery
        # не должен зацикливаться на заведомо невалидном payload,
        # а 'failed' не входит в CUSTOM_SUPPRESS_STATES — обычный
        # шаблон возобновляется. Retry — раз в сутки до исправления.
        await _set_state(
            conn, discord_id, version, "failed", exc.detail,
            next_retry=86400, fail_count=99,
        )
        return state_payload(await _row(conn, discord_id))

    if await _kill_switch_on():
        # Kill switch мог включиться между проверкой вызывающего кода
        # и этой точкой — heartbeat/resume/retry приходят сюда без
        # pre-check. Не публикуем и не меняем состояние: 'publishing'
        # apply-пути разрешится stale-recovery после выключения.
        return state_payload(await _row(conn, discord_id))

    refreshed = False
    recreated = False
    fail_count = int(auth.get("_fail_count") or 0)

    for _ in range(3):
        try:
            result = await discord_api.headless_session(access, activity, session_token)
        except discord_api.DiscordAPIError as exc:
            logger.warning("editor publish discord error for %s: %s", discord_id, exc)
            await _set_state(
                conn, discord_id, version, "failed", "discord_unavailable",
                next_retry=120,
            )
            return state_payload(await _row(conn, discord_id))
        except Exception:  # noqa: BLE001
            logger.exception("editor publish crashed for %s", discord_id)
            await _set_state(
                conn, discord_id, version, "failed", "discord_unavailable",
                next_retry=120,
            )
            return state_payload(await _row(conn, discord_id))

        if result.ok:
            # Lifecycle revalidation: за время внешнего запроса
            # пользователь мог уйти offline (presence-state маркер
            # ставится без lock — виден здесь сразу) или включиться
            # kill switch. 'active' безусловно не пишем: созданную
            # именно этой публикацией сессию удаляем и паркуем
            # состояние — pause_for_offline/stop, ждущие lock,
            # увидят уже финальное состояние.
            if await _kill_switch_on():
                await _retire_session(
                    access, result.session_token or session_token
                )
                await _set_state(
                    conn, discord_id, version, "failed", "kill_switch",
                    next_retry=86400, fail_count=99,
                )
                return state_payload(await _row(conn, discord_id))
            if _payload_hide_when_offline(payload) and await _user_offline(
                conn, discord_id
            ):
                await _retire_session(
                    access, result.session_token or session_token
                )
                await conn.execute(
                    """UPDATE presence.editor_presence
                       SET state = 'paused_offline', session_token = NULL,
                           session_at = NULL, last_error = 'offline_paused',
                           next_retry_at = NULL, updated_at = now()
                       WHERE discord_id = $1 AND version = $2""",
                    discord_id,
                    version,
                )
                return state_payload(await _row(conn, discord_id))
            # Зацикленный таймер: next_retry_at = конец текущего
            # цикла — worker репаблишит точно на границе, и клиент
            # Discord видит новый круг без «зависания» на конце.
            loop_end = _loop_timer_end(
                payload.get("config") or {}, timer_anchor
            )
            await conn.execute(
                """UPDATE presence.editor_presence
                   SET session_token = $3, session_at = now(), state = 'active',
                       activity = $4::jsonb, published_version = version,
                       last_error = NULL, fail_count = 0,
                       next_retry_at = CASE WHEN $5::float8 IS NOT NULL
                           THEN to_timestamp($5) ELSE NULL END,
                       updated_at = now()
                   WHERE discord_id = $1 AND version = $2""",
                discord_id,
                version,
                crypto.encrypt(result.session_token or session_token or ""),
                activity_json,
                loop_end,
            )
            return state_payload(await _row(conn, discord_id))

        if result.unauthorized and not refreshed:
            refreshed = True
            # 50014 может относиться не только к access token, но и к
            # session token в payload: протухшая headless-сессия
            # даёт тот же invalid-token. Сбрасываем её — повторная
            # попытка создаст новую сессию вместо вечного 50014.
            session_token = None
            await db.execute(
                "UPDATE presence.editor_auth SET token_expires_at = now() - interval '1 hour' WHERE discord_id = $1",
                discord_id,
            )
            fresh = await _editor_auth(discord_id)
            if fresh:
                auth = fresh
                access = await ensure_editor_token(auth)
                if not access:
                    await _set_state(
                        conn, discord_id, version, "failed", "no_access_token",
                        next_retry=600,
                    )
                    return state_payload(await _row(conn, discord_id))
            continue

        if session_token and not recreated and result.status not in (202, 429, 400):
            recreated = True
            session_token = None
            continue

        if result.status == 400:
            await _set_state(
                conn, discord_id, version, "failed", result.error or "invalid_activity",
                next_retry=86400, fail_count=99,
            )
            return state_payload(await _row(conn, discord_id))

        retry_after = result.retry_after or 0
        backoff = min(retry_after + fail_count * 30, 300)
        fail_count += 1
        await _set_state(
            conn, discord_id, version, "failed", result.error or "publish_failed",
            next_retry=backoff, fail_count=fail_count,
        )
        return state_payload(await _row(conn, discord_id))

    await _set_state(
        conn, discord_id, version, "failed", "unknown", next_retry=300,
    )
    return state_payload(await _row(conn, discord_id))


async def _row(conn: Any, discord_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow(
        "SELECT * FROM presence.editor_presence WHERE discord_id = $1", discord_id
    )
    return dict(row) if row else None


async def _set_state(
    conn: Any,
    discord_id: str,
    version: int,
    state: str,
    error: str | None,
    *,
    next_retry: int | None = None,
    fail_count: int | None = None,
) -> None:
    await conn.execute(
        """UPDATE presence.editor_presence
           SET state = $3, last_error = $4,
               next_retry_at = CASE WHEN $5::int IS NOT NULL
                   THEN now() + make_interval(secs => $5) ELSE next_retry_at END,
               fail_count = COALESCE($6, fail_count),
               updated_at = now()
           WHERE discord_id = $1 AND version = $2""",
        discord_id,
        version,
        state,
        error,
        next_retry,
        fail_count,
    )


async def apply_presence(
    discord_id: str,
    payload: dict[str, Any],
    invite_url: str | None,
    *,
    expected_hash: str | None = None,
    expected_autoswitch_updated_at: datetime | None = None,
    preset_id: str | None = None,
) -> dict[str, Any]:
    """Применить конфигурацию: проверить scope, сохранить, опубликовать.

    Вызывается под _require_member в роутере; scope проверяется здесь —
    publish не должен зависеть от того, какой endpoint позвал.

    expected_hash (auto-switch): под lock сверяем state='active',
    config_hash и — если переданы — существование preset_id и
    updated_at строки editor_autoswitch. Если пользователь успел
    Apply/Stop/сменить настройки или удалить пресет, возвращаем
    текущее состояние без публикации (ручное действие важнее).
    """
    auth = await _editor_auth(discord_id)
    if auth is None:
        raise PublishError(401, "unauthenticated")
    if not has_publish_scope(auth.get("scope")):
        raise PublishError(403, "reauthorization_required")

    config_hash = _config_hash(payload)
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            existing = await _row(conn, discord_id)
            if expected_hash is not None:
                # Auto-switch публикует только поверх подтверждённого
                # 'active': idle (Stop), paused_offline, boost_lost,
                # failed и publishing не воскрешаем.
                if (
                    existing is None
                    or existing.get("state") != "active"
                    or existing.get("config_hash") != expected_hash
                ):
                    return state_payload(existing)
                if preset_id is not None:
                    preset_exists = await conn.fetchval(
                        """SELECT 1 FROM presence.editor_presets
                           WHERE id = $1::uuid AND discord_id = $2""",
                        preset_id,
                        discord_id,
                    )
                    if not preset_exists:
                        return state_payload(existing)
                if expected_autoswitch_updated_at is not None:
                    auto = await conn.fetchrow(
                        """SELECT enabled, manual_override, updated_at
                           FROM presence.editor_autoswitch
                           WHERE discord_id = $1""",
                        discord_id,
                    )
                    if (
                        auto is None
                        or not auto["enabled"]
                        or auto["manual_override"]
                        or auto["updated_at"] != expected_autoswitch_updated_at
                    ):
                        return state_payload(existing)
            now = time.time()
            if (
                existing is not None
                and existing["state"] == "active"
                and existing.get("config_hash") == config_hash
                and existing.get("published_version") == existing.get("version")
            ):
                # Идемпотентно: та же конфигурация уже активна.
                return state_payload(existing)

            if await _kill_switch_on():
                # Аварийная остановка: новый Apply не публикует.
                # Состояние не меняем — пользователь повторит после
                # выключения kill switch.
                raise PublishError(503, "kill_switch")

            same_config = (
                existing is not None and existing.get("config_hash") == config_hash
            )
            if same_config and existing is not None:
                version = int(existing["version"])
            elif existing is not None:
                version = int(existing["version"]) + 1
            else:
                version = 1
            # Таймер: новый отсчёт только при смене конфигурации;
            # повторная публикация той же — сохраняет якорь.
            timer_anchor = (
                existing["timer_started_at"].timestamp()
                if same_config
                and existing is not None
                and existing.get("timer_started_at") is not None
                else now
            )

            if _payload_hide_when_offline(payload) and await _user_offline(
                conn, discord_id
            ):
                # Offline + Hide when Offline: новая публикация не
                # начинается — конфиг паркуется в 'paused_offline'
                # (та же семантика, что у pause_for_offline), а по
                # online-событию resume-путь опубликует его сам.
                # Живую сессию старого конфига (если была — например,
                # hide сменили false→true) удаляем best-effort.
                if existing is not None and existing.get("session_token"):
                    await _delete_headless(
                        discord_id, existing.get("session_token")
                    )
                # Image-lock протокол (6.6): config — источник
                # ссылок на hosted-изображения; под lock'ом
                # проверяем, что все ключи ещё существуют.
                from . import editor_images  # noqa: PLC0415

                async with conn.transaction():
                    missing = (
                        await editor_images.lock_and_check_payload_images(
                            conn, payload
                        )
                    )
                    if missing:
                        raise PublishError(422, "image_not_found")
                    await conn.execute(
                        """INSERT INTO presence.editor_presence
                             (discord_id, config, state, version, config_hash,
                              timer_started_at, last_boost_check_at,
                              boost_status, session_token, session_at,
                              last_error, next_retry_at, updated_at)
                           VALUES ($1, $2::jsonb, 'paused_offline', $3, $4,
                                   to_timestamp($5), now(), 'active',
                                   NULL, NULL, 'offline_paused', NULL, now())
                           ON CONFLICT (discord_id) DO UPDATE SET
                             config = EXCLUDED.config,
                             state = 'paused_offline',
                             version = EXCLUDED.version,
                             config_hash = EXCLUDED.config_hash,
                             timer_started_at = EXCLUDED.timer_started_at,
                             last_boost_check_at = now(),
                             boost_status = 'active',
                             session_token = NULL,
                             session_at = NULL,
                             last_error = 'offline_paused',
                             next_retry_at = NULL,
                             updated_at = now()""",
                        discord_id,
                        json.dumps(payload, ensure_ascii=False),
                        version,
                        config_hash,
                        timer_anchor,
                    )
                return state_payload(await _row(conn, discord_id))

            # Image-lock протокол (6.6) — как в paused_offline-ветке.
            from . import editor_images  # noqa: PLC0415

            async with conn.transaction():
                missing = await editor_images.lock_and_check_payload_images(
                    conn, payload
                )
                if missing:
                    raise PublishError(422, "image_not_found")
                await conn.execute(
                    """INSERT INTO presence.editor_presence
                         (discord_id, config, state, version, config_hash,
                          timer_started_at, last_boost_check_at, boost_status,
                          updated_at)
                       VALUES ($1, $2::jsonb, 'publishing', $3, $4,
                               to_timestamp($5), now(), 'active', now())
                       ON CONFLICT (discord_id) DO UPDATE SET
                         config = EXCLUDED.config,
                         state = 'publishing',
                         version = EXCLUDED.version,
                         config_hash = EXCLUDED.config_hash,
                         timer_started_at = EXCLUDED.timer_started_at,
                         -- PUT уже прошёл свежую проверку членства в роутере.
                         last_boost_check_at = now(),
                         boost_status = 'active',
                         last_error = NULL,
                         updated_at = now()""",
                    discord_id,
                    json.dumps(payload, ensure_ascii=False),
                    version,
                    config_hash,
                    timer_anchor,
                )
            fresh = await _row(conn, discord_id)
            if fresh is None:
                raise PublishError(503, "db_error")

            auth_row = dict(auth)
            auth_row["_session_token_enc"] = fresh.get("session_token") or ""
            auth_row["_fail_count"] = fresh.get("fail_count") or 0
            return await _publish_locked(
                conn, discord_id, auth_row, payload, invite_url, version, timer_anchor
            )
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


async def stop_presence(discord_id: str) -> dict[str, Any]:
    """Остановить Custom Presence: удалить headless-сессию, state=idle.
    Конфиг и пресеты сохраняются. Идемпотентно."""
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            row = await _row(conn, discord_id)
            if row is None or row["state"] == "idle":
                return state_payload(row)

            await _delete_headless(discord_id, row.get("session_token"))

            await conn.execute(
                """UPDATE presence.editor_presence
                   SET state = 'idle', session_token = NULL, session_at = NULL,
                       last_error = NULL, next_retry_at = NULL, updated_at = now()
                   WHERE discord_id = $1""",
                discord_id,
            )
            return state_payload(await _row(conn, discord_id))
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


def _hide_when_offline(row: dict[str, Any]) -> bool:
    """Настройка Hide when Offline из сохранённого payload.settings.

    True (или settings отсутствует — legacy-записи до появления
    настройки) → offline удаляет headless-сессию (paused_offline).
    Явный false → сессия продолжает жить и heartbeat'иться оффлайн:
    Discord Headless Sessions API не имеет флага скрытия, единственный
    реальный рычаг — удалить/сохранить сессию.
    """
    cfg = _parse_stored_config(row.get("config"))
    settings = cfg.get("settings")
    if not isinstance(settings, dict):
        return True
    return settings.get("hideWhenOffline") is not False


async def pause_for_offline(discord_id: str) -> dict[str, Any]:
    """Оффлайн-пауза custom presence (вызывается из presence-state).

    Зеркалит template lifecycle: headless-сессия удаляется, активность
    пропадает; config/config_hash/timer_started_at сохраняются.
    state → 'paused_offline' — отлично от 'idle' (явный Stop) и
    'boost_lost' (потеря member-доступа): при online custom
    возобновляется автоматически через resume-путь, без повторного
    Apply. Переходят 'active', 'failed' и протухший 'publishing'
    (под lock свежий publishing не виден — он держит lock до конца
    запроса, значит наблюдаемый всегда stale; paused_offline
    корректно резюмится online-событием); 'boost_lost'/'idle' не
    трогаем.
    При выключенной настройке Hide when Offline сессия сохраняется —
    статус остаётся опубликованным, пока пользователь офлайн.
    Идемпотентно. Если с момента offline-события пользователь уже
    вернулся online (маркер снят), паузу пропускаем — иначе
    запоздалый offline гасил бы свежую публикацию.
    """
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            row = await _row(conn, discord_id)
            if row is None or await _offline_state(discord_id) == "online":
                # 'online' — более новое online-событие сняло маркер:
                # запоздалый offline не должен гасить свежую сессию.
                # 'unknown'/'offline' — паузим как обычно.
                return state_payload(row)
            if row["state"] not in ("active", "failed", "publishing"):
                return state_payload(row)
            if not _hide_when_offline(row):
                return state_payload(row)
            await _delete_headless(discord_id, row.get("session_token"))
            await conn.execute(
                """UPDATE presence.editor_presence
                   SET state = 'paused_offline', session_token = NULL,
                       session_at = NULL, last_error = 'offline_paused',
                       next_retry_at = NULL, updated_at = now()
                   WHERE discord_id = $1""",
                discord_id,
            )
            return state_payload(await _row(conn, discord_id))
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


async def _online_status(conn: Any, discord_id: str) -> bool | None:
    """Online-статус пользователя по presence.users.paused_at.

    True — онлайн (paused_at NULL), False — на оффлайн-паузе,
    None — нет template-пользователя (editor-only): онлайн-статус
    сервису неизвестен, решения принимает presence-state событие.
    """
    row = await conn.fetchrow(
        "SELECT paused_at FROM presence.users WHERE discord_id = $1",
        discord_id,
    )
    if row is None:
        return None
    return row["paused_at"] is None


async def heartbeat_presence(
    discord_id: str,
    invite_url: str | None,
    *,
    force_online: bool = False,
) -> dict[str, Any] | None:
    """Worker heartbeat / resume для custom presence.

    Вызывается из worker._tick для due-строк и из presence-state
    online-события (force_online=True — событие само является
    сигналом онлайна, в т.ч. для editor-only пользователей).

    Под общим advisory lock: перепроверяет due и online-статус,
    делает access re-check членства (не чаще раза в час), при
    подтверждённом выходе с сервера паркует в 'boost_lost'
    (legacy-имя состояния), иначе репаблишит через _publish_locked
    с сохранением version guard и timer_started_at.

    'paused_offline' возобновляется только при подтверждённом онлайне
    (paused_at IS NULL у template-пользователя или force_online) и
    подтверждённом member-доступе: check_failed оставляет паузу,
    потеря доступа переводит в 'boost_lost' (автовосстановления нет —
    member-доступ восстанавливается миграцией boost_lost→paused_offline
    или ручным Apply).
    """
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            row = await _row(conn, discord_id)
            if row is None:
                return None
            state = row["state"]
            if state == "publishing":
                # Протухший 'publishing' (крэш посреди apply) —
                # репаблишим; свежий не трогаем.
                upd_ts = _ts(row.get("updated_at"))
                if upd_ts and time.time() - upd_ts < STALE_PUBLISHING_SECONDS:
                    return state_payload(row)
            elif state not in ("active", "failed", "paused_offline"):
                return state_payload(row)
            if not _heartbeat_due(row, time.time()):
                return state_payload(row)

            is_resume = state == "paused_offline"
            hide = _hide_when_offline(row)
            if not force_online and hide:
                online = await _online_status(conn, discord_id)
                if online is not False and await _offline_marked(discord_id):
                    # Editor-only пользователь: presence.users нет,
                    # paused_at неизвестен — offline зафиксирован
                    # kv-маркером presence-state. Консервативно
                    # считаем offline: не публикуем и не резюмим.
                    online = False
                if is_resume:
                    # Возобновляем только при подтверждённом онлайне:
                    # у editor-only пользователей worker не знает
                    # статуса — их resume делает online-событие.
                    if online is not True:
                        return state_payload(row)
                elif online is False:
                    # Оффлайн + Hide when Offline: не создаём сессию
                    # даже для due-строк (страховка поверх pause).
                    return state_payload(row)
            # hide=False: online-гейт отключён — heartbeat и resume
            # работают и пока пользователь офлайн (сессия живёт).

            gate = await _access_gate(
                conn, discord_id, row,
                force_eval=is_resume and row.get("boost_status") != "active",
            )
            if gate == "lost":
                return state_payload(await _row(conn, discord_id))
            if is_resume and (
                gate == "check_failed"
                or (gate == "fresh" and row.get("boost_status") != "active")
            ):
                # check_failed — не потеря доступа: пауза сохраняется,
                # повторная проверка позже (троттлинг/force_eval).
                return state_payload(await _row(conn, discord_id))

            auth = await _editor_auth(discord_id)
            if auth is None:
                await _set_state(
                    conn, discord_id, int(row["version"] or 0), "failed",
                    "unauthenticated", next_retry=3600,
                )
                return state_payload(await _row(conn, discord_id))
            if not has_publish_scope(auth.get("scope")):
                # Старый токен без publish-scope: не долбим Discord —
                # паркуем на сутки, template lifecycle продолжает жить
                # (state 'failed' не suppress).
                await _set_state(
                    conn, discord_id, int(row["version"] or 0), "failed",
                    "reauthorization_required", next_retry=86400, fail_count=99,
                )
                return state_payload(await _row(conn, discord_id))

            payload = _parse_stored_config(row.get("config"))
            if not payload.get("config"):
                await _set_state(
                    conn, discord_id, int(row["version"] or 0), "failed",
                    "invalid_config", next_retry=86400, fail_count=99,
                )
                return state_payload(await _row(conn, discord_id))

            auth_row = dict(auth)
            auth_row["_session_token_enc"] = row.get("session_token") or ""
            auth_row["_fail_count"] = row.get("fail_count") or 0
            anchor = _ts(row.get("timer_started_at")) or time.time()
            return await _publish_locked(
                conn, discord_id, auth_row, payload, invite_url,
                int(row["version"] or 0), anchor,
            )
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )
