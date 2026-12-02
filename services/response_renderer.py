"""Response renderer — единая точка сборки ответов бота (Experience 4.0).

Контракт C-1..C-3 из docs/experience4/UI_CONTRACT.md:

- ``RenderResult`` — результат любой UI-сборки: готовая V2-карточка
  + ephemeral/mentions/flags. Бизнес-код возвращает RenderResult,
  а не (content, embed, view)-кортежи.
- ``UiAction`` / ``UiError`` — метаданные действий и типизированные
  ошибки; presentation не меняет state.
- ``render_result()`` / ``error_result()`` / ``deactivated_result()``
  собирают ``discord.ui.LayoutView`` через существующие
  ``utils/design`` примитивы (DesignView, layouts.*_view, btn).
- Capability/feature integration: ``UiAction.requires`` проверяется
  против ``capabilities: frozenset[str]``; недоступное действие
  становится disabled с текстовой причиной (не скрывается молча).
- Flag/rollback (F-1..F-6): ``panel_enabled()`` — fail-closed проверка
  ``feature.*_enabled`` через settings_service; ``ensure_panel_enabled``
  — авторитетная проверка в callback; ``deactivated_result`` —
  карточка «панель отключена» без удаления сообщения.

Никакой бизнес-логики и мутаций здесь нет — только presentation.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field

import discord

from utils.design import colors
from utils.design.card_families import family_view, normalize_family
from utils.design.components import action_row, btn
from utils.design.emojis import emoji_component
from utils.design.formatters import muted, truncate
from utils.design.layouts import (
    error_view,
    info_view,
    success_view,
    warning_view,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Канонические feature-флаги новых панелей (SettingDef — patch request S3,
# добавляются Session 08; до этого panel_enabled() fail-closed → False).
# ---------------------------------------------------------------------------

FLAG_TOURNAMENT_HUB = "feature.tournament_hub_enabled"
FLAG_PLAYER_HUB = "feature.player_hub_enabled"
FLAG_INFO_PANEL = "feature.info_panel_enabled"

PANEL_FLAGS: tuple[str, ...] = (
    FLAG_TOURNAMENT_HUB,
    FLAG_PLAYER_HUB,
    FLAG_INFO_PANEL,
)

# ---------------------------------------------------------------------------
# DTO (C-1, C-2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UiAction:
    """Действие-кнопка карточки.

    ``custom_id`` — только через ``custom_ids.build_custom_id`` для
    новых элементов (prefix hub:/phub:/info:/cfg:); link-кнопки
    (``url``) custom_id не имеют. ``requires`` — capability-ключи:
    при отсутствии хотя бы одного в ``capabilities`` кнопка disabled
    и причина выводится текстом. ``confirm`` — маркер «деструктивное
    действие»: обработчик обязан показать confirm/modal сам, renderer
    только прокидывает флаг.
    """

    label: str
    custom_id: str | None = None
    url: str | None = None
    style: str = "secondary"  # primary|secondary|success|danger|link
    disabled: bool = False
    requires: frozenset[str] = frozenset()
    confirm: bool = False
    reason: str | None = None  # текст причины disabled (для игрока)
    emoji: object | None = None  # rz_*/unicode/PartialEmoji через emoji_component


@dataclass(frozen=True)
class UiError:
    """Типизированная ошибка для отображения.

    ``code`` — стабильный машинный код (логирование/тесты);
    ``text`` — player-facing по-русски; stacktrace/SQL сюда не
    попадают — неожиданные ошибки логируются с correlation ID
    вызывающим кодом.
    """

    code: str
    text: str
    severity: str = "error"  # info | warning | error
    retryable: bool = False
    admin_hint: str | None = None  # только админ-видимые ошибки


@dataclass(frozen=True)
class RenderResult:
    """Результат UI-сборки (C-1).

    ``view`` — готовая V2 LayoutView; ``ephemeral`` и
    ``allowed_mentions`` применяет отправляющий код.
    ``flags`` — метки результата (например "deactivated").
    ``hints`` — дополнительные muted-строки (причины disabled
    действий и т.п.), уже добавленные в карточку при рендере —
    поле информационное, для тестов/диагностики.
    """

    view: discord.ui.LayoutView
    ephemeral: bool = False
    allowed_mentions: discord.AllowedMentions = field(
        default_factory=discord.AllowedMentions.none
    )
    flags: frozenset[str] = frozenset()
    hints: tuple[str, ...] = ()
    family: str = "system"


# ---------------------------------------------------------------------------
# Утилиты текста (R-4, mobile, безопасность)
# ---------------------------------------------------------------------------


def md_escape(text: object) -> str:
    """Экранировать markdown-символы Discord в пользовательском тексте.

    Использовать для любых никнеймов/произвольных строк, приходящих
    от пользователя, перед вставкой в TextDisplay.
    """
    return discord.utils.escape_markdown(str(text))


def safe_label(text: object, limit: int = 80) -> str:
    """Метка кнопки: без markdown, без переносов, ограниченной длины."""
    return truncate(str(text).replace("\n", " ").strip(), limit)


# ---------------------------------------------------------------------------
# Capability integration (C-3) и feature flags (F-1..F-4)
# ---------------------------------------------------------------------------


async def capabilities_for(guild_id: int | None) -> frozenset[str]:
    """Разрешить capabilities guild'а через Session 01 read-path.

    Если ``services.capabilities`` ещё не смержен — возвращает
    пустой набор (fail-closed: действия с ``requires`` disabled).
    """
    try:
        from services import capabilities as cap_mod

        return await cap_mod.resolve_capabilities(guild_id)
    except Exception as exc:  # noqa: BLE001 — fail closed, не падать
        logger.debug("capabilities resolution failed: %s", exc)
        return frozenset()


async def panel_enabled(
    guild_id: int | None,
    flag_key: str,
    *,
    allowed_guild_ids: Iterable[int] | None = None,
) -> bool:
    """F-1/F-2: проверка feature-флага панели (fail-closed).

    Возвращает False, если:
    - ``guild_id`` is None — DM-контекст: панели 4.0 guild-scoped,
      в DM всегда выключены;
    - ``allowed_guild_ids`` задан и guild не входит в allowlist
      (allowlist — обязательная часть контракта для новых панелей:
      caller обязан передавать guild allowlist staging/production,
      ``None`` = без дополнительного ограничения, но DM всё равно
      отклоняется);
    - ключ не зарегистрирован в settings_registry (SettingDef ещё не
      применён patch request'ом — панель считается выключенной);
    - settings_service недоступен или значение False.
    """
    if guild_id is None:
        return False
    if allowed_guild_ids is not None and int(guild_id) not in {
        int(g) for g in allowed_guild_ids
    }:
        return False
    try:
        from services import settings_registry as registry
        from services.settings_service import settings_service

        if registry.get(flag_key) is None:
            return False
        return bool(await settings_service.get(guild_id, flag_key))
    except Exception as exc:  # noqa: BLE001 — fail closed
        logger.debug("panel_enabled(%s, %s) failed: %s", guild_id, flag_key, exc)
        return False


# ---------------------------------------------------------------------------
# Сборка действий → ActionRow
# ---------------------------------------------------------------------------

_STYLE_NAMES = {
    "primary": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
    "link": discord.ButtonStyle.link,
}
_STYLE_NAMES.update(
    {s.name.lower(): s for s in discord.ButtonStyle}
)

_MAX_BUTTONS_PER_ROW = 5


def _resolve_style(style: object) -> discord.ButtonStyle:
    if isinstance(style, discord.ButtonStyle):
        return style
    return _STYLE_NAMES.get(str(style).lower(), discord.ButtonStyle.secondary)


def _action_to_button(
    action: UiAction, capabilities: frozenset[str] | None
) -> tuple[discord.ui.Button, str | None]:
    """Собрать Button; вернуть (button, disabled_reason|None)."""
    disabled = action.disabled
    reason = action.reason
    if (
        not disabled
        and capabilities is not None
        and action.requires
        and not action.requires <= capabilities
    ):
        disabled = True
        reason = reason or "функция недоступна на этом сервере"
    style = _resolve_style(action.style)
    is_link = bool(action.url) or style is discord.ButtonStyle.link
    emoji = action.emoji
    if isinstance(emoji, str):
        emoji = emoji_component(emoji)
    button = btn(
        safe_label(action.label),
        style=style.name.lower() if isinstance(style, discord.ButtonStyle) else "secondary",
        custom_id=None if is_link else action.custom_id,
        url=action.url if is_link else None,
        disabled=disabled,
        emoji=emoji,
    )
    return button, reason


def actions_to_rows(
    actions: Iterable[UiAction],
    *,
    capabilities: frozenset[str] | None = None,
) -> tuple[list[discord.ui.ActionRow], tuple[str, ...]]:
    """UiAction[] → ActionRow[] (≤5 кнопок в ряду) + причины disabled.

    Link-кнопки и кнопки с custom_id не смешиваются в одном ряду с
    select — здесь только кнопки.
    """
    buttons: list[discord.ui.Button] = []
    reasons: list[str] = []
    for action in actions:
        button, reason = _action_to_button(action, capabilities)
        buttons.append(button)
        if reason:
            reasons.append(f"{safe_label(action.label)} — {reason}")
    rows: list[discord.ui.ActionRow] = []
    for i in range(0, len(buttons), _MAX_BUTTONS_PER_ROW):
        rows.append(action_row(*buttons[i : i + _MAX_BUTTONS_PER_ROW]))
    return rows, tuple(reasons)


# ---------------------------------------------------------------------------
# RenderResult builders
# ---------------------------------------------------------------------------

_KIND_ACCENT = {
    "success": colors.SUCCESS,
    "error": colors.ERROR,
    "warning": colors.WARNING,
    "info": colors.INFO,
    "neutral": colors.NEUTRAL,
}

_KIND_VIEW = {
    "success": success_view,
    "error": error_view,
    "warning": warning_view,
    "info": info_view,
    "neutral": info_view,
}

_ERROR_TITLES = {
    "error": "Не удалось выполнить действие",
    "warning": "Внимание",
    "info": "Информация",
}


def render_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    kind: str = "info",
    fields: Iterable[tuple[str, object]] | None = None,
    actions: Iterable[UiAction] = (),
    footer: str | None = None,
    ephemeral: bool = False,
    capabilities: frozenset[str] | None = None,
    timeout: float | None = 180.0,
    accent: int | None = None,
    family: str | None = None,
    thumbnail: str | None = None,
) -> RenderResult:
    """Собрать RenderResult с CV2-карточкой.

    ``kind``: success | error | warning | info | neutral — выбирает
    семантический акцент и шаблон layouts.*_view. ``accent`` —
    тематический override (colors.TOURNAMENT и т.п.).
    ``family``: social | utility | competitive | system — семейство
    карточки Social Experience 5.0; ``thumbnail`` используется только
    для compact social cards (Section+Thumbnail, не banner).
    ``fields`` — пары (label, value) → строки ``**label:** value``.
    """
    lines: list[str] = []
    if isinstance(body, str):
        lines.append(body)
    elif body is not None:
        lines.extend(str(x) for x in body)
    if fields:
        lines.extend(f"**{label}:** {value}" for label, value in fields)

    action_items = tuple(actions or ())
    rows, reasons = actions_to_rows(action_items, capabilities=capabilities)
    hints = list(reasons)
    if hints:
        lines.append("")
        lines.extend(muted(h) for h in hints)
    if footer:
        lines.append("")
        lines.append(muted(footer))

    resolved_family = normalize_family(family, kind=kind)
    message = "\n".join(lines) if lines else "—"
    if resolved_family == "system":
        view_fn = _KIND_VIEW.get(kind, info_view)
        view = view_fn(
            title=truncate(title, 80),
            message=message,
            rows=rows or None,
            timeout=timeout,
        )
    else:
        view = family_view(
            family=resolved_family,
            kind=kind,
            title=truncate(title, 80),
            message=message,
            thumbnail=thumbnail,
            rows=rows or None,
            accent=accent,
            timeout=timeout,
        )
    if accent is not None:
        # Тематический акцент: view_fn уже поставил semantic —
        # accent_color контейнера в нашей системе не используется,
        # поэтому override применяем только к Documented API: оставляем
        # semantic (см. colors.py docstring — без accent_color полосы).
        pass
    flags: set[str] = set()
    if any(a.confirm for a in action_items):
        flags.add("has_confirm")
    return RenderResult(
        view=view,
        ephemeral=ephemeral,
        flags=frozenset(flags),
        hints=tuple(hints),
        family=resolved_family,
    )


def social_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    fields: Iterable[tuple[str, object]] | None = None,
    thumbnail: str | None = None,
    actions: Iterable[UiAction] = (),
    footer: str | None = None,
    ephemeral: bool = False,
    capabilities: frozenset[str] | None = None,
    timeout: float | None = 180.0,
    kind: str = "info",
    accent: int | None = colors.SOCIAL,
) -> RenderResult:
    """Social card family: компактная карточка с небольшim thumbnail.

    Без ``thumbnail`` ведёт себя как utility card; с ``thumbnail``
    использует Section+Thumbnail (не MediaGallery banner).
    """
    return render_result(
        title=title,
        body=body,
        kind=kind,
        fields=fields,
        actions=actions,
        footer=footer,
        ephemeral=ephemeral,
        capabilities=capabilities,
        timeout=timeout,
        accent=accent,
        family="social",
        thumbnail=thumbnail,
    )


def utility_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    fields: Iterable[tuple[str, object]] | None = None,
    actions: Iterable[UiAction] = (),
    footer: str | None = None,
    ephemeral: bool = False,
    capabilities: frozenset[str] | None = None,
    timeout: float | None = 180.0,
    kind: str = "info",
    accent: int | None = colors.UTILITY,
) -> RenderResult:
    """Utility card family: функциональные ответы без декора."""
    return render_result(
        title=title,
        body=body,
        kind=kind,
        fields=fields,
        actions=actions,
        footer=footer,
        ephemeral=ephemeral,
        capabilities=capabilities,
        timeout=timeout,
        accent=accent,
        family="utility",
    )


def competitive_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    fields: Iterable[tuple[str, object]] | None = None,
    actions: Iterable[UiAction] = (),
    footer: str | None = None,
    ephemeral: bool = False,
    capabilities: frozenset[str] | None = None,
    timeout: float | None = 180.0,
    kind: str = "info",
    accent: int | None = colors.COMPETITIVE,
) -> RenderResult:
    """Competitive card family: турниры, BR, Ultimatum, результаты."""
    return render_result(
        title=title,
        body=body,
        kind=kind,
        fields=fields,
        actions=actions,
        footer=footer,
        ephemeral=ephemeral,
        capabilities=capabilities,
        timeout=timeout,
        accent=accent,
        family="competitive",
    )


def system_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    fields: Iterable[tuple[str, object]] | None = None,
    actions: Iterable[UiAction] = (),
    footer: str | None = None,
    ephemeral: bool = True,
    capabilities: frozenset[str] | None = None,
    timeout: float | None = 180.0,
    tone: str = "info",
) -> RenderResult:
    """System card family: ошибки, подтверждения, предупреждения, admin.

    ``tone``: success | error | warning | info | neutral — единый
    status template; по умолчанию ephemeral, т.к. system-сообщения
    чаще приватные/служебные.
    """
    kind = tone if tone in {"success", "error", "warning", "info", "neutral"} else "info"
    return render_result(
        title=title,
        body=body,
        kind=kind,
        fields=fields,
        actions=actions,
        footer=footer,
        ephemeral=ephemeral,
        capabilities=capabilities,
        timeout=timeout,
        family="system",
    )


def status_result(
    *,
    title: str,
    body: str | Iterable[str] | None = None,
    tone: str = "info",
    **kwargs,
) -> RenderResult:
    """Алиас ``system_result`` для единых status/confirmation templates."""
    return system_result(title=title, body=body, tone=tone, **kwargs)


def error_result(
    error: UiError,
    *,
    actions: Iterable[UiAction] = (),
    capabilities: frozenset[str] | None = None,
    ephemeral: bool = True,
    include_admin_hint: bool = False,
    timeout: float | None = 180.0,
) -> RenderResult:
    """UiError → RenderResult (error/warning/info view по severity).

    ``admin_hint`` добавляется только при ``include_admin_hint=True``
    (вызывающий код решает по правам — UI не авторизация).
    Неожиданные ошибки сюда не передаются — они логируются с
    correlation ID и маппятся на generic UiError кодом вызывающего.
    """
    severity = error.severity if error.severity in _KIND_VIEW else "error"
    body_lines = [error.text]
    if error.retryable:
        body_lines.append("Можно повторить попытку — действие не выполнено.")
    if error.admin_hint and include_admin_hint:
        body_lines.append(muted(f"Для организатора: {error.admin_hint}"))
    return render_result(
        title=_ERROR_TITLES.get(severity, "Ошибка"),
        body="\n".join(body_lines),
        kind=severity,
        actions=actions,
        ephemeral=ephemeral,
        capabilities=capabilities,
        timeout=timeout,
    )


def deactivated_result(
    *,
    feature_key: str | None = None,
    title: str = "Панель отключена",
    ephemeral: bool = True,
    timeout: float | None = 180.0,
) -> RenderResult:
    """F-4: карточка «панель отключена» — сообщение не удаляется,
    кнопки не мёртвые: вместо действия — понятный статус."""
    body = (
        "Эта панель временно отключена. "
        "Если ты ожидал увидеть её здесь — обратись к организатору."
    )
    footer = muted("Панель отключена администратором") if feature_key else None
    result = render_result(
        title=title,
        body=body,
        kind="warning",
        footer=footer,
        ephemeral=ephemeral,
        timeout=timeout,
    )
    return RenderResult(
        view=result.view,
        ephemeral=ephemeral,
        allowed_mentions=result.allowed_mentions,
        flags=frozenset({"deactivated"}),
        hints=result.hints,
    )


# ---------------------------------------------------------------------------
# Отправка / редактирование результата
# ---------------------------------------------------------------------------


async def respond(
    interaction: discord.Interaction, result: RenderResult
) -> None:
    """Отправить RenderResult как ответ на interaction.

    Учитывает уже сделанный defer: response.send_message →
    followup.send. Никогда не редактирует публичное сообщение
    вместо ephemeral-ответа.
    """
    if interaction.response.is_done():
        await interaction.followup.send(
            view=result.view,
            ephemeral=result.ephemeral,
            allowed_mentions=result.allowed_mentions,
        )
    else:
        await interaction.response.send_message(
            view=result.view,
            ephemeral=result.ephemeral,
            allowed_mentions=result.allowed_mentions,
        )


async def ensure_panel_enabled(
    interaction: discord.Interaction,
    feature_key: str,
    *,
    allowed_guild_ids: Iterable[int] | None = None,
    mode: str = "ephemeral",
    permission_check: Callable[[discord.Interaction], Awaitable[bool]] | None = None,
    binding_kind: str | None = None,
) -> bool:
    """F-2: авторитетная проверка флага в КАЖДОМ callback.

    Возвращает True, если панель включена. Иначе отправляет
    deactivated-ответ и возвращает False:
    - ``mode="ephemeral"`` — ephemeral-карточка «панель отключена»;
    - ``mode="edit"`` — редактирует сообщение панели в disabled-state
      (для публичных карточек, F-4) и возвращает False.

    Дополнительные guard'ы (Phase B contract):
    - DM (``interaction.guild_id is None``) → всегда False;
    - ``permission_check`` — async callable, перепроверяющий
      актуальные права вызывающего ПЕРЕД edit-mode (права могли быть
      отозваны после публикации панели); False → ephemeral-отказ,
      сообщение не редактируется;
    - ``binding_kind`` — при ``mode="edit"`` проверяет, что сообщение
      interaction действительно привязано к панели этого kind через
      ``ui_bindings_store``; чужое/непривязанное сообщение не
      редактируется (stale/orphan binding → ephemeral-отказ).
    """
    guild_id = getattr(interaction, "guild_id", None)
    if guild_id is None:
        try:
            await interaction.response.send_message(
                "Эта панель доступна только на сервере.",
                ephemeral=True,
            )
        except Exception:
            logger.debug("DM deny message failed", exc_info=True)
        return False
    if permission_check is not None:
        try:
            permitted = await permission_check(interaction)
        except Exception:  # noqa: BLE001 — fail closed
            permitted = False
        if not permitted:
            try:
                await interaction.response.send_message(
                    "Недостаточно прав для этого действия.",
                    ephemeral=True,
                )
            except Exception:
                logger.debug("permission deny message failed", exc_info=True)
            return False
    enabled = await panel_enabled(
        guild_id, feature_key, allowed_guild_ids=allowed_guild_ids
    )
    if enabled and mode == "edit" and binding_kind is not None:
        # Binding recheck: редактировать можно только сообщение,
        # которое реально принадлежит этой панели.
        try:
            from storage.ui_bindings_store import ui_bindings_store
            binding = await ui_bindings_store.get_by_message(
                int(guild_id),
                int(getattr(interaction, "channel_id", 0) or 0),
                int(getattr(interaction.message, "id", 0) or 0),
            )
            bound = (
                binding is not None and binding.get("kind") == binding_kind
            )
        except Exception:  # noqa: BLE001 — fail closed
            bound = False
        if not bound:
            enabled = False
            try:
                await interaction.response.send_message(
                    "Эта панель больше не привязана к сообщению.",
                    ephemeral=True,
                )
            except Exception:
                logger.debug("binding deny message failed", exc_info=True)
            return False
    deactivated = deactivated_result(feature_key=feature_key)
    can_edit = (
        mode == "edit"
        and interaction.message is not None
        and not interaction.response.is_done()
    )
    if can_edit:
        try:
            await interaction.response.edit_message(view=deactivated.view)
        except (discord.NotFound, discord.HTTPException):
            await respond(interaction, deactivated)
    else:
        await respond(interaction, deactivated)
    return False


# ---------------------------------------------------------------------------
# Сериализация для fixtures/тестов (C-5)
# ---------------------------------------------------------------------------


def iter_components(view: discord.ui.LayoutView):
    """Все компоненты LayoutView рекурсивно, в порядке документа.

    TextDisplay/Section идут до вложенных в них accessory; порядок
    children сохраняется (важно для golden-фикстур).
    """
    def _walk(comp):
        yield comp
        for child in getattr(comp, "children", None) or []:
            yield from _walk(child)
        accessory = getattr(comp, "accessory", None)
        if accessory is not None:
            yield from _walk(accessory)

    for child in getattr(view, "children", None) or []:
        yield from _walk(child)


def _emoji_to_json(emoji) -> dict | None:
    if emoji is None:
        return None
    if isinstance(emoji, str):
        return {"type": "unicode", "value": emoji}
    name = getattr(emoji, "name", None)
    emoji_id = getattr(emoji, "id", None)
    animated = bool(getattr(emoji, "animated", False))
    if emoji_id is None and name:
        # discord.py может хранить unicode emoji как PartialEmoji(name=...).
        return {"type": "unicode", "value": name}
    if name or emoji_id:
        return {
            "type": "custom",
            "name": name,
            "id": emoji_id,
            "animated": animated,
        }
    return {"type": "unicode", "value": str(emoji)}


def serialize_layout_view(view: discord.ui.LayoutView) -> dict:
    """Сериализовать LayoutView в JSON-совместимый dict для fixtures.

    Содержит texts (строки TextDisplay/Section), buttons (label,
    custom_id, style, disabled, url, emoji), selects, thumbnails,
    separators count.
    """
    texts: list[str] = []
    buttons: list[dict] = []
    selects: list[dict] = []
    thumbnails: list[str] = []
    separators = 0
    for comp in iter_components(view):
        if isinstance(comp, discord.ui.Button):
            buttons.append(
                {
                    "label": comp.label,
                    "custom_id": comp.custom_id,
                    "style": comp.style.name.lower() if comp.style else None,
                    "disabled": bool(comp.disabled),
                    "url": comp.url,
                    "emoji": _emoji_to_json(getattr(comp, "emoji", None)),
                }
            )
        elif isinstance(comp, discord.ui.Select):
            selects.append(
                {
                    "custom_id": comp.custom_id,
                    "placeholder": comp.placeholder,
                    "disabled": bool(comp.disabled),
                    "options": [
                        {
                            "label": o.label,
                            "value": o.value,
                            "emoji": _emoji_to_json(getattr(o, "emoji", None)),
                        }
                        for o in (comp.options or [])
                    ],
                }
            )
        elif isinstance(comp, discord.ui.Separator):
            separators += 1
        elif isinstance(comp, discord.ui.Thumbnail):
            media = getattr(comp, "media", None)
            url = getattr(media, "url", media)
            if url:
                thumbnails.append(str(url))
        content = getattr(comp, "content", None)
        if isinstance(content, str):
            texts.append(content)
    return {
        "texts": texts,
        "buttons": buttons,
        "selects": selects,
        "thumbnails": thumbnails,
        "separators": separators,
    }


def serialize_result(result: RenderResult) -> dict:
    """Полная сериализация RenderResult для golden-fixtures."""
    return {
        "ephemeral": result.ephemeral,
        "flags": sorted(result.flags),
        "hints": list(result.hints),
        "family": result.family,
        "view": serialize_layout_view(result.view),
    }
