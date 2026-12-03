"""Whoami 2.0 — flow команды/кнопки «Кто я?».

Портировано из production (PR #86/#89, feat/whoami-v2) и расширено
для Entertainment Hub: ``run_whoami(interaction)`` вызывается и из
``/whoami``, и из кнопки хаба — единая механика, каталог и
публикация.

Поток: публичный defer → выбор из каталога (редкость по весам,
anti-repeat 50) → атомарный claim кулдауна+истории в PG →
публикация CV2-карточки правкой @original. Подтверждённый отказ
Discord → refund кулдауна; неоднозначный исход → кулдаун остаётся,
@original не трогается.
"""

from __future__ import annotations

import logging

import discord

logger = logging.getLogger(__name__)


def _whoami_rarity_emoji(rarity: str) -> str:
    """Эмодзи редкости из Emoji Registry (whoami_common…mythic).

    Отсутствующий custom emoji → Unicode-fallback реестра;
    интерфейс не ломается (резолвер сам решает)."""
    try:
        from utils.design.emojis import rz_em
        return rz_em(f"whoami_{rarity}") or ""
    except Exception:
        logger.debug("whoami rarity emoji resolve failed", exc_info=True)
        return ""


def _whoami_card(entry, spec, catalog=None) -> "discord.ui.LayoutView":
    """Компактная Components V2 карточка Whoami 2.0.

    «КТО Я?» → название + описание → Separator → редкость
    (emoji реестра + шанс) и категория коллекции. Цветовой акцент
    Container'а = цвет редкости. Без кнопок и лишних блоков.
    """
    from utils.design.layouts import DesignView

    rarity_emoji = _whoami_rarity_emoji(entry.rarity)
    rarity_line = (
        f"{rarity_emoji} {spec.label} · шанс {spec.probability_percent:g}%"
        if rarity_emoji else
        f"{spec.label} · шанс {spec.probability_percent:g}%")

    extra_lines = []
    cat_label = ""
    if catalog is not None:
        cat_label = ((getattr(catalog, "categories", None) or {})
                     .get(entry.category) or {}).get("label", "")
    if cat_label:
        extra_lines.append(f"-# коллекция: {cat_label}")

    container = discord.ui.Container(accent_color=spec.color)
    container.add_item(discord.ui.TextDisplay(content="### КТО Я?"))
    container.add_item(discord.ui.TextDisplay(
        content=f"**{entry.title}**\n{entry.description}"))
    container.add_item(discord.ui.Separator(
        spacing=discord.SeparatorSpacing.small))
    container.add_item(discord.ui.TextDisplay(content=rarity_line))
    for line in extra_lines:
        container.add_item(discord.ui.TextDisplay(content=line))
    return DesignView(container=container, timeout=None)


async def _whoami_refund_or_log(guild_id: int, user_id: int,
                                claimed_at, reason: str) -> bool:
    """Refund кулдауна после подтверждённого отказа публикации.

    Возвращает True только если строка кулдауна реально удалена —
    иначе пользователь не должен видеть ложное «кулдаун возвращён».
    Ошибка refund логируется и считается неудачей.
    """
    from storage import whoami_store
    try:
        return await whoami_store.refund_claim(
            guild_id, user_id, claimed_at)
    except Exception:
        logger.exception(
            "whoami refund failed guild=%s user=%s reason=%s",
            guild_id, user_id, reason)
        return False


async def _whoami_private_notice(interaction: "discord.Interaction",
                                 text: str) -> None:
    """Приватное уведомление поверх публичного ACK.

    Публичный defer показал «thinking»-заглушку — сначала удаляем
    её, и только при подтверждённом удалении отправляем ephemeral
    followup. Если delete не подтверждён, followup НЕ отправляем:
    после незавершённого публичного defer приватное сообщение рядом
    с висячей заглушкой вводит в заблуждение — случай логируем.
    """
    from config import replace_emojis
    try:
        await interaction.delete_original_response()
    except Exception:
        logger.warning(
            "whoami: thinking-заглушка не удалена — приватное "
            "уведомление пропущено", exc_info=True)
        return
    try:
        await interaction.followup.send(
            content=replace_emojis(text), ephemeral=True)
    except Exception:
        logger.exception("whoami: приватное уведомление не отправлено")


async def _whoami_ambiguous_notice(interaction: "discord.Interaction",
                                   guild_id: int, user_id: int,
                                   text: str) -> None:
    """Неоднозначный исход edit_original_response (5xx/timeout).

    @original мог уже стать карточкой — сначала запрашиваем его
    фактическое состояние:
    - fetch не удался → ничего не трогаем и не сообщаем (риск
      недопустим: stub может быть живой карточкой);
    - flags.components_v2 / непустой content → карточка
      опубликована, выходим молча;
    - подтверждённо пустая «thinking»-заглушка → удаляем её и
      отправляем приватное уведомление.
    """
    try:
        orig = await interaction.original_response()
    except Exception:
        logger.warning(
            "whoami: ambiguous publish, @original state unknown "
            "guild=%s user=%s — nothing sent", guild_id, user_id,
            exc_info=True)
        return
    flags = getattr(orig, "flags", None)
    if getattr(flags, "components_v2", False) \
            or getattr(orig, "content", None):
        logger.info(
            "whoami: ambiguous publish resolved — card is live "
            "guild=%s user=%s", guild_id, user_id)
        return
    await _whoami_private_notice(interaction, text)


async def _whoami_squad_line(guild_id: int, user_id: int) -> str:
    """Строка Squad Hub для карточки (команда / поиск команды).

    Пустая строка при любой ошибке — карточка не зависит от
    squad-store."""
    try:
        from storage.team_store import team_store
        from storage import squad_store
        team = await team_store.get_membership(guild_id, user_id)
        if team is not None:
            role = ("Капитан" if team.is_captain(user_id)
                    else "Участник")
            return f"-# команда: **{team.team_name}** · {role}"
        lfg = await squad_store.get_lfg(guild_id, user_id)
        if lfg is not None and lfg.is_active:
            return "-# статус: **Ищу команду**"
    except Exception:
        logger.debug("whoami squad line failed", exc_info=True)
    return ""


async def _whoami_notice(interaction: discord.Interaction,
                         component: bool, text: str) -> None:
    """Приватное уведомление для обоих типов interaction.

    Component (кнопка хаба): defer был ephemeral — публичной
    «thinking»-заглушки нет, отвечаем ephemeral followup напрямую.
    Slash: удаляем публичную заглушку перед ephemeral-ответом.
    """
    from config import replace_emojis
    if component:
        try:
            await interaction.followup.send(
                content=replace_emojis(text), ephemeral=True)
        except Exception:
            logger.exception("whoami: приватное уведомление не отправлено")
        return
    await _whoami_private_notice(interaction, text)


async def run_whoami(interaction: discord.Interaction) -> None:
    """Полный flow Whoami 2.0 для slash-команды и кнопки хаба.

    Slash (/whoami): публичный defer → карточка правкой @original —
    нативная атрибуция команды сохраняется.
    Component (кнопка Entertainment Hub): ephemeral defer → карточка
    публичным followup.send — @original кнопки это ephemeral-меню
    хаба, редактировать его нельзя.
    """
    import random as _random
    from datetime import timezone as _tz

    from config import replace_emojis
    from storage import whoami_store
    from storage.whoami_catalog import get_catalog

    guild_id = interaction.guild_id
    user_id = interaction.user.id
    channel = interaction.channel
    component = (
        getattr(interaction, "type", None)
        == discord.InteractionType.component)

    # Контекст проверяем ДО ACK: приватный ответ без публичного
    # «thinking»-фликера.
    if guild_id is None or channel is None:
        await interaction.response.send_message(
            replace_emojis(
                "⚠️ /whoami работает только на сервере "
                "в текстовом канале."),
            ephemeral=True)
        return

    if component:
        await interaction.response.defer(ephemeral=True)
    else:
        # Публичный ACK: «user used /whoami» + thinking. Карточка
        # результата публикуется правкой этого же @original —
        # нативная атрибуция Discord сохраняется.
        await interaction.response.defer(thinking=True)

    async def _notice(text: str) -> None:
        await _whoami_notice(interaction, component, text)

    try:
        catalog = get_catalog()
        recent = await whoami_store.recent_history(guild_id, user_id)
        entry = catalog.pick(_random.Random(), recent)
        claim = await whoami_store.claim_and_record(
            guild_id, user_id, entry.id)
    except Exception:
        logger.exception("whoami failed guild=%s user=%s",
                         guild_id, user_id)
        await _notice("⚠️ Не получилось узнать кто ты. Попробуй позже.")
        return

    if "cooldown_until" in claim:
        until = claim["cooldown_until"]
        if until.tzinfo is None:
            until = until.replace(tzinfo=_tz.utc)
        await _notice(
            "• Вы уже узнали кто ты!\n"
            f"Следующий вопрос: <t:{int(until.timestamp())}:R>")
        return

    # Публикация: slash → правка @original (публичный ответ на
    # команду); component → публичный followup.send (новое
    # сообщение в канале). Подтверждённый отказ (4xx/429 — Discord
    # точно не применил) → refund кулдауна + приватное уведомление.
    # Неоднозначный исход (5xx/timeout/network) → кулдаун остаётся,
    # авто-retry нет.
    spec = catalog.rarities[entry.rarity]
    view = _whoami_card(entry, spec, catalog)
    squad_line = await _whoami_squad_line(guild_id, user_id)
    if squad_line:
        view.container.add_item(
            discord.ui.TextDisplay(content=squad_line))
    try:
        if component:
            await interaction.followup.send(
                view=view,
                allowed_mentions=discord.AllowedMentions.none())
        else:
            await interaction.edit_original_response(
                view=view,
                allowed_mentions=discord.AllowedMentions.none())
    except discord.RateLimited:
        # 429: discord.py отказался слать запрос — публикации
        # точно не было → кулдаун возвращаем.
        refunded = await _whoami_refund_or_log(
            guild_id, user_id, claim["claimed_at"], "rate_limited")
        logger.warning(
            "whoami publish rate_limited guild=%s user=%s "
            "refunded=%s", guild_id, user_id, refunded)
        await _notice(
            "⚠️ Discord временно ограничил отправку. "
            + ("Кулдаун возвращён — попробуй ещё раз."
               if refunded else
               "Кулдаун уже пошёл — повторно через 3 часа."))
        return
    except discord.HTTPException as exc:
        status = getattr(exc, "status", 0) or 0
        confirmed = 0 < status < 500
        refunded = False
        if confirmed:
            refunded = await _whoami_refund_or_log(
                guild_id, user_id, claim["claimed_at"],
                f"http_{status}")
        logger.warning(
            "whoami publish failed guild=%s user=%s status=%s "
            "confirmed=%s refunded=%s",
            guild_id, user_id, status, confirmed, refunded)
        if confirmed:
            # Публикация точно не состоялась — кулдаун возвращаем
            # и отвечаем приватно.
            await _notice(
                "⚠️ Не удалось опубликовать ответ. "
                + ("Кулдаун возвращён — попробуй ещё раз."
                   if refunded else
                   "Кулдаун уже пошёл — повторно через 3 часа."))
        elif component:
            # 5xx — исход неоднозначен: сообщение могло дойти.
            # Для component нет «thinking»-карточки — честно
            # сообщаем о неопределённости.
            await _notice(
                "⚠️ Публикация ответа не подтверждена "
                "(сетевая ошибка). Кулдаун уже пошёл — "
                "повторно через 3 часа.")
        else:
            # Slash: @original может быть уже карточкой —
            # сверяемся с фактическим состоянием.
            await _whoami_ambiguous_notice(
                interaction, guild_id, user_id,
                "⚠️ Публикация ответа не подтверждена "
                "(сетевая ошибка). Кулдаун уже пошёл — "
                "повторно через 3 часа.")
        return
    except Exception:
        logger.exception(
            "whoami publish uncertain guild=%s user=%s",
            guild_id, user_id)
        if component:
            await _notice(
                "⚠️ Публикация ответа не подтверждена "
                "(сетевая ошибка). Кулдаун уже пошёл — "
                "повторно через 3 часа.")
        else:
            await _whoami_ambiguous_notice(
                interaction, guild_id, user_id,
                "⚠️ Публикация ответа не подтверждена "
                "(сетевая ошибка). Кулдаун уже пошёл — "
                "повторно через 3 часа.")
        return
    # Успех: публичная CV2-карточка опубликована.
