"""Единый реестр динамических настроек Control Center.

Каждая настройка описывается SettingDef: ключ, тип, значение по
умолчанию, диапазон, область действия (global/guild), требуемое
разрешение панели и runtime_editable.

Правила:
- секреты (DISCORD_TOKEN, DATABASE_URL, OAuth secret, webhook'и)
  в реестр НЕ включаются никогда;
- настройка без подключённого consumer'а помечается
  consumers_pending=True — значение хранится, но помечается
  в API как «ожидает интеграции»;
- настройки, применяемые только к новым сущностям (матч,
  турнир), помечаются applies_to="new_only".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SettingDef:
    key: str
    type: str  # bool | int | float | str | json
    default: Any
    module: str
    description: str = ""
    scope: str = "global"  # global | guild | both
    min: float | None = None
    max: float | None = None
    permission: str = "settings.manage"
    runtime_editable: bool = True
    consumers_pending: bool = False
    applies_to: str = "immediate"  # immediate | new_only
    choices: tuple[Any, ...] | None = None


_REGISTRY: dict[str, SettingDef] = {}


def register(d: SettingDef) -> SettingDef:
    if d.key in _REGISTRY:
        raise ValueError(f"duplicate setting key: {d.key}")
    _REGISTRY[d.key] = d
    return d


def get(key: str) -> SettingDef | None:
    return _REGISTRY.get(key)


def all_defs() -> list[SettingDef]:
    return list(_REGISTRY.values())


def keys() -> list[str]:
    return sorted(_REGISTRY)


def _reg(**kw: Any) -> SettingDef:
    return register(SettingDef(**kw))


# ------------------------------------------------------------------
# Feature flags — централизованное вкл/выкл модулей.
# Политика отключения: не отменяет активные матчи и подтверждённые
# выплаты — блокирует только новые операции (реализуется в
# consumer'ах на этапе интеграции).
# ------------------------------------------------------------------

for _key, _desc in [
    ("feature.tournaments_enabled", "Турниры (создание и участие)"),
    ("feature.minigames_enabled", "Мини-игры"),
    ("feature.shop_enabled", "Магазин и косметика"),
    ("feature.welcome_enabled", "Приветствия новых участников"),
    ("feature.coin_drop_enabled", "Спонтанные ивенты с монетами"),
    ("feature.betting_enabled", "Ставки на матчи"),
    ("feature.betting_odds_enabled", "Динамические коэффициенты ставок"),
]:
    _reg(
        key=_key, type="bool", default=True, module="feature",
        description=_desc, permission="feature_flags.manage",
    )

# Experience 4.0 panels — default OFF (UI_CONTRACT F-1): включение
# только через Control Center/SettingsService на тестовом guild.
# Реальные consumers появятся в Session 05/06/07.
_reg(key="feature.tournament_hub_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Турнирный хаб (Experience 4.0, Session 05)")
_reg(key="feature.player_hub_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Игровой хаб игрока (Experience 4.0, Session 06)")
_reg(key="feature.info_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Информационные панели (Experience 4.0, Session 07)")

# Social Experience 5.0 — постоянные панели (SESSION 21, owner-
# approved финальная спецификация): Info Hub (#начало),
# Role Selection (#роли), Player Profile / Economy / Social
# (#профиль), Shop / Collection (#магазин), Squad Hub (#команды).
# Default OFF (fail-closed), включение через Control Center.
# ``feature.world_panel_enabled`` — DEPRECATED (устаревшая
# world_panel заменена тремя карточками #профиль); ключ оставлен
# для совместимости старых bindings — новые панели его не читают.
_reg(key="feature.world_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="DEPRECATED: панель «Мой мир» (заменена "
                 "profile/economy/social, S21)")
_reg(key="feature.profile_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Карточка «Player Profile» #профиль (Social 5.0, S21)")
_reg(key="feature.economy_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Карточка «Economy» #профиль (Social 5.0, S21)")
_reg(key="feature.social_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Карточка «Social» #профиль (Social 5.0, S21)")
_reg(key="feature.shop_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Карточка «Shop» #магазин (Social 5.0, S21)")
_reg(key="feature.collection_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Карточка «Collection» #магазин (Social 5.0, S21)")
_reg(key="feature.role_panel_enabled", type="bool", default=False,
     module="feature", permission="feature_flags.manage",
     description="Role Selection #роли — самовыдача allowlist-ролей "
                 "(Social 5.0, S21)")

# ------------------------------------------------------------------
# Social Experience 5.0 — migration gate (P0, fail-closed).
# Разрешает ОДНОРАЗОВЫЕ миграционные операции: drain сессий
# удалённых мини-игр, recovery pet/egg/wardrobe-операций,
# migration settlements (minigame_refund), компенсации.
# Обычный recovery сохранённых функций от флага НЕ зависит.
# Включение — только явным решением владельца (Control Center /
# settings.manage) или env MIGRATION_OPERATIONS_ENABLED=1 для
# изолированного ops-запуска. Default OFF.
# ------------------------------------------------------------------
_reg(key="migration.operations_enabled", type="bool", default=False,
     module="migration", scope="global", permission="settings.manage",
     description="Migration gate: одноразовые миграционные операции "
                 "Social Experience 5.0 (default OFF, fail-closed)")

# ------------------------------------------------------------------
# ELO / Skill Rating — зеркало utils/elo_config.py::ELO_CONFIG.
# Применяется к новым расчётам; завершённые матчи не пересчитываются.
# ------------------------------------------------------------------

_reg(key="elo.skill_rating_scale", consumers_pending=True, type="float", default=2.0,
     module="elo", min=0.1, max=100.0,
     description="Масштаб разницы Skill Rating для вероятности победы")
_reg(key="elo.min_match_elo", consumers_pending=True, type="int", default=20,
     module="elo", min=0, max=1000,
     description="Минимальное изменение ELO за матч")
_reg(key="elo.max_match_elo", consumers_pending=True, type="int", default=30,
     module="elo", min=0, max=1000,
     description="Максимальное изменение ELO за матч")
_reg(key="elo.kill_weight", consumers_pending=True, type="float", default=1.0,
     module="elo", min=0.0, max=100.0,
     description="Вес убийств в Performance Score")
_reg(key="elo.death_weight", consumers_pending=True, type="float", default=0.75,
     module="elo", min=0.0, max=100.0,
     description="Вес смертей в Performance Score")
for _name, _label in [
    ("best", "лучший"), ("above_average", "выше среднего"),
    ("average", "средний"), ("below_average", "ниже среднего"),
    ("worst", "худший"),
]:
    _default = {"best": 5, "above_average": 3, "average": 0,
                "below_average": -3, "worst": -5}[_name]
    _reg(key=f"elo.performance_{_name}", type="int", default=_default,
         consumers_pending=True,
         module="elo", min=-100, max=100,
         description=f"Поправка ELO за индивидуальный вклад ({_label})")
_reg(key="elo.rank_protection_enabled", consumers_pending=True, type="bool", default=True,
     module="elo", description="Защита игроков вне TOP-N ELO-лидерборда")
_reg(key="elo.rank_protection_top_limit", consumers_pending=True, type="int", default=10,
     module="elo", min=0, max=1000,
     description="Размер защищаемого TOP-N")
_reg(key="elo.rank_protection_bonus", consumers_pending=True, type="int", default=3,
     module="elo", min=-100, max=100,
     description="Бонус ELO для игроков вне TOP-N")

# ------------------------------------------------------------------
# Rating (CLASSIC ELO) — utils/rating_calculator.py.
# Базовые ±ELO и веса K/D — применяются к новым расчётам матчей.
# Инвариант: поражение не даёт положительный базовый результат.
# ------------------------------------------------------------------

_reg(key="rating.base_win_change", type="int", default=10,
     module="rating", min=-10000, max=10000, permission="rating.manage",
     description="Базовое изменение ELO за победу (CLASSIC)")
_reg(key="rating.base_loss_change", type="int", default=-10,
     module="rating", min=-10000, max=0, permission="rating.manage",
     description="Базовое изменение ELO за поражение (должно быть <= 0)")
_reg(key="rating.kill_weight", type="int", default=2,
     module="rating", min=-1000, max=1000, permission="rating.manage",
     description="Вес убийств в K/D-бонусе ELO")
_reg(key="rating.death_weight", type="int", default=1,
     module="rating", min=-1000, max=1000, permission="rating.manage",
     description="Вес смертей в K/D-бонусе ELO")
_reg(key="rating.weak_elo_threshold", type="int", default=1000,
     module="rating", min=0, max=100000, permission="rating.manage",
     description="ELO порог «слабого» игрока (множитель 1.5)")
_reg(key="rating.catch_up_enabled", type="bool", default=True,
     module="rating", permission="rating.manage",
     description="Catch-up бонус для игроков ниже среднего ELO")

# ------------------------------------------------------------------
# Economy — лимиты и суммы. Денежные операции игроков панелью
# выполняются только через транзакционные сервисы бота.
# ------------------------------------------------------------------

_reg(key="economy.max_balance", type="int", default=100000,
     module="economy", min=1, max=10**12, permission="economy.manage",
     description="Максимальный баланс в монетах")
_reg(key="economy.min_bet", type="int", default=10,
     module="economy", min=0, max=10**9, permission="economy.manage",
     description="Минимальная ставка", consumers_pending=True)
_reg(key="economy.max_bet", type="int", default=1000,
     module="economy", min=1, max=10**12, permission="economy.manage",
     description="Максимальная ставка (обычные игры)", consumers_pending=True)

# BLACKJACK 3.0 — ставки блэкджека (виртуальная валюта).
# По умолчанию ВЫКЛ: платный режим включается только явным
# решением владельца (Stage 2 rollout). Ошибка чтения настроек —
# fail-closed (_bets_enabled → False).
_reg(key="economy.blackjack_bets_enabled", type="bool", default=False,
     module="economy", permission="economy.manage",
     description="Ставки в блэкджеке (выкл — только бесплатная игра)")
_reg(key="economy.blackjack_min_bet", type="int", default=10,
     module="economy", min=10, max=10000, permission="economy.manage",
     description="Минимальная ставка блэкджека")
_reg(key="economy.blackjack_max_bet", type="int", default=10000,
     module="economy", min=10, max=10000, permission="economy.manage",
     description="Максимальная ставка блэкджека")

# ------------------------------------------------------------------
# Reputation 2.0 — суммы и проверки (env REP_* → runtime).
# ------------------------------------------------------------------

_reg(key="reputation.manual_amount", type="int", default=1,
     module="reputation", min=0, max=1000,
     description="REP за ручную выдачу (/rep)")
_reg(key="reputation.manual_cooldown_hours", type="int", default=24,
     module="reputation", min=0, max=8760,
     description="Cooldown ручной выдачи REP (часы)")
_reg(key="reputation.invite_amount", type="int", default=5,
     module="reputation", min=0, max=1000,
     description="REP за приглашение на сервер")
_reg(key="reputation.invite_verification_hours", type="int", default=72,
     module="reputation", min=0, max=87600,
     description="Срок верификации приглашения (часы)")
_reg(key="reputation.boost_amount", type="int", default=10,
     module="reputation", min=0, max=1000,
     description="REP за буст сервера")
_reg(key="reputation.boost_verification_days", type="int", default=7,
     module="reputation", min=0, max=3650,
     description="Срок верификации буста (дни)")
_reg(key="reputation.server_tag_amount", type="int", default=5,
     module="reputation", min=0, max=1000,
     description="REP за серверный тег")
_reg(key="reputation.one_invite_reward_per_invited_user", type="bool",
     default=True, module="reputation",
     description="Одна награда за приглашённого пользователя")
_reg(key="reputation.one_boost_reward_per_user", type="bool",
     default=True, module="reputation",
     description="Одна награда за буст на пользователя")
_reg(key="reputation.one_manual_rep_per_pair", type="bool",
     default=True, module="reputation",
     description="Одна ручная выдача REP на пару")

# ------------------------------------------------------------------
# Турниры — лимиты состава. Применяется к новым регистрациям
# (applies_to=new_only), чтобы не ломать идущие турниры.
# ------------------------------------------------------------------

_reg(key="tournament.max_captains", type="int", default=4,
     module="tournament", min=1, max=100, permission="tournament.manage",
     description="Максимум капитанов в турнире",
     applies_to="new_only", consumers_pending=True)
_reg(key="tournament.max_players_per_circle", type="int", default=4,
     module="tournament", min=1, max=100, permission="tournament.manage",
     description="Максимум игроков в круге",
     applies_to="new_only", consumers_pending=True)
_reg(key="tournament.circles", type="json", default=[2, 3, 4],
     module="tournament", permission="tournament.manage",
     description="Допустимые размеры кругов (JSON-массив)",
     applies_to="new_only", consumers_pending=True)

# ------------------------------------------------------------------
# VAC — блокировки участия в турнирах.
# ------------------------------------------------------------------

_reg(key="vac.max_days", type="int", default=365,
     module="vac", min=1, max=36500, permission="moderation.manage",
     description="Максимальный срок VAC-блокировки (дни)")
_reg(key="vac.decay_hours", type="int", default=24,
     module="vac", min=1, max=8760, permission="moderation.manage",
     description="Снижение уровня VAC за каждые N часов без нарушений")


# ------------------------------------------------------------------
# Спонтанные события 2.0 (cogs/coin_drop.py) — активити-гейт,
# кулдаун, веса типов/наград, границы призов, политика предметов.
# scope=both: guild override → global default. Читается через
# settings_service.peek на каждое сообщение — без рестарта.
# ------------------------------------------------------------------

_reg(key="events.cooldown_minutes", type="int", default=15,
     module="events", scope="both", min=1, max=1440,
     permission="settings.manage",
     description="Кулдаун после успешного старта события (мин)")
_reg(key="events.window_minutes", type="int", default=5,
     module="events", scope="both", min=1, max=60,
     permission="settings.manage",
     description="Скользящее окно активности (мин)")
_reg(key="events.min_unique_users", type="int", default=3,
     module="events", scope="both", min=1, max=50,
     permission="settings.manage",
     description="Мин. уникальных авторов credited-сообщений в окне")
_reg(key="events.min_messages", type="int", default=10,
     module="events", scope="both", min=1, max=500,
     permission="settings.manage",
     description="Мин. credited-сообщений в окне")
_reg(key="events.max_per_author", type="int", default=4,
     module="events", scope="both", min=1, max=50,
     permission="settings.manage",
     description="Макс. credited-сообщений одного автора в окне")
_reg(key="events.min_message_interval_seconds", type="int", default=10,
     module="events", scope="both", min=0, max=600,
     permission="settings.manage",
     description="Мин. секунд между credited-сообщениями автора")
_reg(key="events.min_active_authors_60s", type="int", default=2,
     module="events", scope="both", min=1, max=50,
     permission="settings.manage",
     description="Мин. авторов с credited-сообщением за последние 60с")
_reg(key="events.reward_weights", type="json",
     default={"coins": 50, "xp": 30, "rep": 15, "item": 5},
     module="events", scope="both", permission="settings.manage",
     description="Веса типов наград (coins/xp/rep/item), %")
_reg(key="events.type_weights", type="json", default={},
     module="events", scope="both", permission="settings.manage",
     description="Веса игровых типов ({} = равные), без немедленного повтора")
_reg(key="events.disabled_types", type="json", default=[],
     module="events", scope="both", permission="settings.manage",
     description="Отключённые типы событий (JSON-массив)")
_reg(key="events.coins_min", type="int", default=100,
     module="events", scope="both", min=1, max=10**9,
     permission="settings.manage",
     description="Мин. монет в призе")
_reg(key="events.coins_max", type="int", default=500,
     module="events", scope="both", min=1, max=10**9,
     permission="settings.manage",
     description="Макс. монет в призе")
_reg(key="events.xp_min", type="int", default=50,
     module="events", scope="both", min=1, max=10**9,
     permission="settings.manage",
     description="Мин. XP в призе")
_reg(key="events.xp_max", type="int", default=200,
     module="events", scope="both", min=1, max=10**9,
     permission="settings.manage",
     description="Макс. XP в призе")
_reg(key="events.rep_min", type="int", default=1,
     module="events", scope="both", min=1, max=10**6,
     permission="settings.manage",
     description="Мин. REP в призе")
_reg(key="events.rep_max", type="int", default=3,
     module="events", scope="both", min=1, max=10**6,
     permission="settings.manage",
     description="Макс. REP в призе")
_reg(key="events.item_exclude_categories", type="json",
     default=["roles", "access", "privilege", "admin"],
     module="events", scope="both", permission="settings.manage",
     description="Категории магазина, исключённые из призов-итемов")
_reg(key="events.growing_burn_min_seconds", type="int", default=15,
     module="events", scope="both", min=1, max=300,
     permission="settings.manage",
     description="Мин. скрытый дедлайн сгорания «Растущего куша» (сек)")
_reg(key="events.growing_burn_max_seconds", type="int", default=40,
     module="events", scope="both", min=1, max=300,
     permission="settings.manage",
     description="Макс. скрытый дедлайн сгорания «Растущего куша» (сек)")
_reg(key="events.item_dup_compensation_coins", type="int", default=100,
     module="events", scope="both", min=0, max=10**6,
     permission="settings.manage",
     description="Компенсация монетами при выпадении предмета, "
                 "который уже есть у победителя (0 = без компенсации)")
_reg(key="events.content_word_difficulty_weights", type="json",
     default={"easy": 40, "medium": 45, "hard": 15},
     module="events", scope="both", permission="settings.manage",
     description="Веса сложности каталога «Перепутанное слово» "
                 "(вероятность уровня при выборе)")
_reg(key="events.content_word_disabled_categories", type="json",
     default=[], module="events", scope="both",
     permission="settings.manage",
     description="Отключённые категории слов (JSON-массив)")
_reg(key="events.content_krokodil_difficulty_weights", type="json",
     default={"easy": 40, "medium": 45, "hard": 15},
     module="events", scope="both", permission="settings.manage",
     description="Веса сложности каталога «Крокодил»")
_reg(key="events.content_krokodil_disabled_categories", type="json",
     default=[], module="events", scope="both",
     permission="settings.manage",
     description="Отключённые категории загадок Крокодила "
                 "(JSON-массив)")
_reg(key="events.content_history_kz_difficulty_weights", type="json",
     default={"easy": 40, "medium": 45, "hard": 15},
     module="events", scope="both", permission="settings.manage",
     description="Веса сложности каталога «Қазақстан тарихы»")
_reg(key="events.content_history_kz_disabled_categories", type="json",
     default=[], module="events", scope="both",
     permission="settings.manage",
     description="Отключённые категории каталога "
                 "«Қазақстан тарихы» (JSON-массив)")

# ------------------------------------------------------------------
# Валидация значений по реестру.
# ------------------------------------------------------------------

class SettingValidationError(ValueError):
    pass


def coerce(d: SettingDef, raw: Any) -> Any:
    """Привести и провалидировать значение по типу SettingDef.

    Бросает SettingValidationError при несоответствии.
    JSON-значения из БД приходят уже распарсенными (JSONB→Python).
    """
    if d.type == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)) and raw in (0, 1):
            return bool(raw)
        if isinstance(raw, str):
            v = raw.strip().lower()
            if v in ("1", "true", "yes", "on"):
                return True
            if v in ("0", "false", "no", "off"):
                return False
        raise SettingValidationError(
            f"{d.key}: expected bool, got {raw!r}"
        )
    if d.type == "int":
        if isinstance(raw, bool):
            raise SettingValidationError(f"{d.key}: expected int")
        if isinstance(raw, int):
            value = raw
        elif isinstance(raw, float) and raw.is_integer():
            value = int(raw)
        elif isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
            value = int(raw.strip())
        else:
            raise SettingValidationError(
                f"{d.key}: expected int, got {raw!r}"
            )
    elif d.type == "float":
        if isinstance(raw, bool):
            raise SettingValidationError(f"{d.key}: expected float")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise SettingValidationError(
                f"{d.key}: expected float, got {raw!r}"
            ) from None
    elif d.type == "str":
        if not isinstance(raw, str):
            raise SettingValidationError(f"{d.key}: expected str")
        value = raw
    elif d.type == "json":
        value = raw  # JSONB → произвольный Python-объект
    else:
        raise SettingValidationError(f"{d.key}: unknown type {d.type!r}")

    if d.choices is not None and value not in d.choices:
        raise SettingValidationError(
            f"{d.key}: {value!r} not in {d.choices!r}"
        )
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if d.min is not None and value < d.min:
            raise SettingValidationError(
                f"{d.key}: {value} < min {d.min}"
            )
        if d.max is not None and value > d.max:
            raise SettingValidationError(
                f"{d.key}: {value} > max {d.max}"
            )
    return value


def describe() -> list[dict[str, Any]]:
    """Сериализация реестра для API."""
    return [
        {
            "key": d.key,
            "type": d.type,
            "default": d.default,
            "module": d.module,
            "description": d.description,
            "scope": d.scope,
            "min": d.min,
            "max": d.max,
            "permission": d.permission,
            "runtime_editable": d.runtime_editable,
            "consumers_pending": d.consumers_pending,
            "applies_to": d.applies_to,
            "choices": list(d.choices) if d.choices else None,
        }
        for d in all_defs()
    ]

# ------------------------------------------------------------------
# Discord Settings — ID каналов/ролей. Потребители читают через
# settings_service.peek в точках использования; снимок реальных
# каналов/ролей публикует бот (admin_snapshots → /api/admin/snapshot).
# ------------------------------------------------------------------

_reg(key="discord.tournament_channels", type="json", default=[],
     module="discord", permission="discord.manage",
     description="Каналы турниров (JSON-массив ID) (runtime через discord_cfg)")
_reg(key="discord.notification_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал уведомлений (runtime через discord_cfg)")
_reg(key="discord.log_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал логирования (runtime через discord_cfg)")
_reg(key="discord.rep_log_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал REP-лога (приоритет над bot_settings/env)")
_reg(key="discord.organizer_role_ids", type="json", default=[],
     module="discord", permission="discord.manage",
     description="Роли организаторов (JSON-массив ID) (runtime через discord_cfg)")
_reg(key="discord.welcome_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал приветствий (runtime через discord_cfg)")
_reg(key="discord.roles_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал ролей — навигация welcome-карточки (runtime через discord_cfg)")
_reg(key="discord.chat_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал общения — навигация welcome-карточки (runtime через discord_cfg)")
_reg(key="discord.squad_hub_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал публичной карточки Squad Hub (runtime через discord_cfg)")
_reg(key="discord.recruitment_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал рекрутинговых карточек команд (runtime через discord_cfg)")
_reg(key="discord.world_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="DEPRECATED: канал панели «Мой мир» (S21)")
_reg(key="discord.profile_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал карточек #профиль: Player Profile / "
                 "Economy / Social (Social 5.0, S21)")
_reg(key="discord.shop_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал карточек #магазин: Shop / Collection "
                 "(Social 5.0, S21)")
_reg(key="discord.games_channel_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Канал #команды-бота: blackjack/игры/переводы/"
                 "подарки/ограбления (routing, S21)")
_reg(key="discord.role_select_allowlist", type="json", default=[],
     module="discord", permission="discord.manage",
     description="Allowlist самовыдачи ролей #роли: JSON "
                 "[{role_id,label,description}] (S21)")

_reg(key="discord.notification_role_id", type="int", default=0,
     module="discord", min=0, permission="discord.manage",
     description="Роль для пинга в уведомлениях")

# Hall of Fame 5.0 (SESSION 21): временные prestige-роли победителей
# недельных категорий. 0 = не настроено → доставка 'unconfigured',
# расчёт результатов не затрагивается.
for _hof_cat in ("elo", "ult_elo", "coins", "rep", "xp"):
    _reg(key=f"hof.roles.{_hof_cat}", type="int", default=0, min=0,
         module="hof", permission="settings.manage",
         description=f"HoF prestige-роль недели «{_hof_cat}» "
                     "(0 = не настроена)")
