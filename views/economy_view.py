"""Economy Hub 3.0 — views личной экономики (Session 14).

Единый вход: ``/economy balance`` → ephemeral Economy Hub с
балансами (наличные / сейф / spendable REP / статус daily) и
навигацией: Банк, Переводы, История, Ограбления, Ставки,
Награда дня.

Все финансовые действия — ephemeral. Интерактивные элементы —
persistent ``discord.ui.DynamicItem`` (custom_id шаблоны ``econ*``),
зарегистрированные через ``bot.add_dynamic_items`` в
``BankCog.cog_load``: кнопки работают и после рестарта, при этом
каждый callback повторно проверяет guild + владельца и
перепроверяет состояние перед settlement.

Денежные операции выполняются только через ``services.economy_ops``
(атомарные PG-транзакции с durable op_id) — view не трогает
балансы напрямую.
"""

from __future__ import annotations

import logging
import re
import discord

from services import economy_hub, economy_ops
from services.economy_ops import EconomyError, EconomyOpDuplicate, EconomyOpStateError
from services.robbery import robbery_engine
from storage.daily_bonus import claim_daily_bonus
from utils.design import colors
from utils.design.containers import chunk_text
from utils.design.emojis import emoji_component, rz_em
from utils.design.formatters import dt, muted, num, plural
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# custom_id шаблоны persistent DynamicItem
# ---------------------------------------------------------------------------

T_HUB = r"econhub:(?P<gid>\d+):(?P<uid>\d+):(?P<act>[a-z]+)"
T_OP = (r"econop:(?P<gid>\d+):(?P<uid>\d+):"
        r"(?P<opid>[A-Za-z0-9_]+):(?P<act>yes|no)")
T_HIST = r"econhist:(?P<gid>\d+):(?P<uid>\d+):(?P<page>\d+)"
T_BANK = r"econbank:(?P<gid>\d+):(?P<uid>\d+):(?P<dir>dep|wd)"
T_ROBP = r"econrob:(?P<gid>\d+):(?P<uid>\d+)"
T_BETS = r"econbets:(?P<gid>\d+):(?P<uid>\d+)"
T_PAYOPEN = r"econpayopen:(?P<gid>\d+):(?P<uid>\d+)"

HISTORY_PAGE_SIZE = 8
_NO_MENTIONS = discord.AllowedMentions.none()


def _esc(text: object) -> str:
    return discord.utils.escape_markdown(str(text))


def _money(value: int) -> str:
    return f"{num(value)} {rz_em('rz_coin')}"


def _bank_limit(level: int) -> tuple[int, int, int]:
    """(limit, next_limit, next_level_tier) — формулы из cogs.bank."""
    limit = 3000 + ((level - 1) // 10) * 2000
    next_level = ((level - 1) // 10 + 1) * 10 + 1
    next_limit = 3000 + ((next_level - 1) // 10) * 2000
    return limit, next_limit, next_level


async def _level(guild_id: int, user_id: int) -> int:
    from storage.player_stats_store import player_stats_store
    stats = await player_stats_store.get(guild_id, user_id)
    return int(getattr(stats, "level", 1) or 1) if stats else 1


# ---------------------------------------------------------------------------
# Каркас карточек
# ---------------------------------------------------------------------------

def _view(title: str, lines: list[str], *,
          accent: int = colors.ECONOMY,
          timeout: float | None = 300.0) -> DesignView:
    view = DesignView(title=title, accent=accent, timeout=timeout)
    for chunk in chunk_text("\n".join(lines)):
        view.text(chunk)
    return view


def _row(*buttons: discord.ui.Button) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for b in buttons:
        row.add_item(b)
    return row


def _check_owner(interaction: discord.Interaction,
                 gid: int, uid: int) -> bool:
    return (interaction.guild_id == gid
            and getattr(interaction.user, "id", None) == uid)


async def _send(interaction: discord.Interaction, view: discord.ui.View,
                *, edit: bool = False) -> None:
    if edit and interaction.message is not None:
        try:
            await interaction.response.edit_message(view=view)
            return
        except Exception:
            pass
    await interaction.response.send_message(view=view, ephemeral=True)


# ---------------------------------------------------------------------------
# Economy Hub — главный экран
# ---------------------------------------------------------------------------

def _hub_custom(gid: int, uid: int, act: str) -> str:
    return f"econhub:{gid}:{uid}:{act}"


async def hub_view(guild_id: int, user_id: int) -> DesignView:
    """Собрать карточку Economy Hub."""
    data = await economy_hub.get_hub_data(guild_id, user_id)

    daily_line = (
        f"{rz_em('rz_daily')} Награда дня: **{_money(data.daily_reward)}**"
        if data.daily_can_claim
        else (
            f"{rz_em('rz_daily')} Награда дня получена — "
            f"следующая {dt(data.daily_next_ts)} "
            f"(серия {data.daily_streak})"
        )
    )

    lines = [
        f"{rz_em('rz_wallet')} Наличные: **{_money(data.cash)}**",
        f"{rz_em('rz_bank')} В сейфе: **{_money(data.bank)}**",
        f"{rz_em('rz_star')} Доступно REP: **{num(data.rep_spendable)}**",
        daily_line,
        "",
        muted("Наличные можно потерять в ограблении — сейф защищён."),
    ]
    view = _view("Экономика", lines)
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Награда дня",
            custom_id=_hub_custom(guild_id, user_id, "daily"),
            emoji=emoji_component("rz_daily"),
            disabled=not data.daily_can_claim),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Банк",
            custom_id=_hub_custom(guild_id, user_id, "bank"),
            emoji=emoji_component("rz_bank")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Переводы",
            custom_id=_hub_custom(guild_id, user_id, "pay"),
            emoji=emoji_component("rz_gift")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="История",
            custom_id=_hub_custom(guild_id, user_id, "hist"),
            emoji=emoji_component("rz_time")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Ограбления",
            custom_id=_hub_custom(guild_id, user_id, "rob"),
            emoji=emoji_component("rz_skull")),
    ))
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Ставки",
            custom_id=_hub_custom(guild_id, user_id, "bets"),
            emoji=emoji_component("rz_bet")),
    ))
    return view


async def send_hub(interaction: discord.Interaction) -> None:
    """Отправить Economy Hub как ephemeral-ответ."""
    try:
        view = await hub_view(interaction.guild_id, interaction.user.id)
    except Exception:
        logger.exception("economy hub build failed")
        await interaction.response.send_message(
            "Не удалось загрузить экономику. Попробуй ещё раз.",
            ephemeral=True)
        return
    await interaction.response.send_message(view=view, ephemeral=True)


# ---------------------------------------------------------------------------
# DynamicItem: навигация хаба
# ---------------------------------------------------------------------------

class EconomyHubBtn(discord.ui.DynamicItem[discord.ui.Button],
                    template=T_HUB):
    """Кнопки навигации Economy Hub (persistent)."""

    def __init__(self, custom_id: str) -> None:
        act = custom_id.rsplit(":", 1)[-1]
        labels = {
            "daily": "Награда дня", "bank": "Банк", "pay": "Переводы",
            "hist": "История", "rob": "Ограбления", "bets": "Ставки",
            "home": "В хаб",
        }
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label=labels.get(act, "Меню"),
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid, act = int(m["gid"]), int(m["uid"]), m["act"]
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        await _hub_action(interaction, gid, uid, act)


async def _hub_action(interaction: discord.Interaction,
                      gid: int, uid: int, act: str) -> None:
    try:
        await _hub_action_inner(interaction, gid, uid, act)
    except Exception:
        logger.exception("economy hub action failed act=%s", act)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(
                    "Не удалось загрузить раздел. Попробуй ещё раз.",
                    ephemeral=True)
            else:
                await interaction.response.send_message(
                    "Не удалось загрузить раздел. Попробуй ещё раз.",
                    ephemeral=True)
        except Exception:
            pass


async def _hub_action_inner(interaction: discord.Interaction,
                            gid: int, uid: int, act: str) -> None:
    if act == "home":
        await _send(interaction, await hub_view(gid, uid))
    elif act == "bank":
        await _send(interaction, await _bank_card(gid, uid))
    elif act == "pay":
        await _send(interaction, _pay_intro_view(gid, uid))
    elif act == "hist":
        await _send(interaction, await _history_card(gid, uid, 0))
    elif act == "rob":
        if interaction.guild is None:
            await interaction.response.send_message(
                "Ограбления доступны только на сервере.",
                ephemeral=True)
            return
        await _send(interaction,
                    await rob_picker_view(gid, uid, interaction.guild))
    elif act == "bets":
        await _send(interaction, await _bets_card(gid, uid))
    elif act == "daily":
        await _claim_daily(interaction, gid, uid)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)


# ---------------------------------------------------------------------------
# Daily — claim из хаба (тот же authoritative claim_daily_bonus)
# ---------------------------------------------------------------------------

async def _claim_daily(interaction: discord.Interaction,
                       gid: int, uid: int) -> None:
    try:
        claim = await claim_daily_bonus(gid, uid)
    except Exception:
        logger.exception("hub daily claim failed guild=%s user=%s",
                         gid, uid)
        await interaction.response.send_message(
            "Не удалось подтвердить награду. Проверь `/economy balance`.",
            ephemeral=True)
        return

    if not claim.granted:
        await interaction.response.send_message(
            view=_view(
                "Ежедневная награда",
                [
                    "Награда уже получена.",
                    f"Следующая — {dt(claim.next_available_ts)}",
                ],
                accent=colors.WARNING,
            ),
            ephemeral=True)
        return

    lines = [
        f"Получено: **{_money(claim.credited)}**",
        f"Серия: **{claim.streak}** "
        f"{plural(claim.streak, 'день', 'дня', 'дней')}",
        f"Баланс: {_money(claim.balance)}",
        muted(f"Следующая награда — {dt(claim.next_available_ts)}"),
    ]
    if claim.credited < claim.reward:
        lines.insert(1, muted(
            f"(номинально {_money(claim.reward)} — "
            "достигнут лимит баланса)"))
    await interaction.response.send_message(
        view=_view("Ежедневная награда", lines, accent=colors.SUCCESS),
        ephemeral=True)


# ---------------------------------------------------------------------------
# Банк 3.0
# ---------------------------------------------------------------------------

async def _bank_card(guild_id: int, user_id: int) -> DesignView:
    from storage.player_stats_store import player_stats_store
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    stats = await player_stats_store.get(guild_id, user_id)
    level = int(getattr(stats, "level", 1) or 1) if stats else 1
    cash = await user_balance_store.get_balance(guild_id, user_id)
    bank = await user_bank_store.get_bank_balance(guild_id, user_id)
    limit, next_limit, next_tier = _bank_limit(level)
    pct = int(bank / limit * 100) if limit > 0 else 0

    lines = [
        f"{rz_em('rz_wallet')} Кошелёк: **{_money(cash)}**",
        f"{rz_em('rz_bank')} Сейф: **{_money(bank)}** / {_money(limit)} ({pct}%)",
        muted(f"Защита сейфа: 100% — ограблению недоступен"),
        muted(f"Следующий лимит {_money(next_limit)} на {next_tier} ур."),
        muted("Депозит — комиссия банка 5%."),
    ]
    view = _view("Банковский сейф", lines)
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="Внести",
            custom_id=f"econbank:{guild_id}:{user_id}:dep",
            emoji=emoji_component("rz_coin")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Снять",
            custom_id=f"econbank:{guild_id}:{user_id}:wd",
            emoji=emoji_component("rz_wallet")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="В хаб",
            custom_id=f"econhub:{guild_id}:{user_id}:home",
            emoji=emoji_component("◀")),
    ))
    return view


class BankAmountModal(discord.ui.Modal, title="Сумма операции"):
    """Modal ввода суммы для deposit/withdraw (поддержка 'all')."""

    def __init__(self, guild_id: int, user_id: int, direction: str,
                 op_id: str) -> None:
        super().__init__()
        self.guild_id = guild_id
        self.user_id = user_id
        self.direction = direction
        self.op_id = op_id
        self.amount_input = discord.ui.TextInput(
            label="Сумма (или 'all')",
            placeholder="например 500 или all",
            required=True,
            max_length=20,
        )
        self.add_item(self.amount_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _check_owner(interaction, self.guild_id, self.user_id):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        raw = self.amount_input.value.strip().lower()
        amount: int | None
        if raw == "all":
            amount = None
        else:
            try:
                amount = int(raw)
            except ValueError:
                await interaction.response.send_message(
                    "Некорректная сумма. Введите число или 'all'.",
                    ephemeral=True)
                return
            if amount <= 0:
                await interaction.response.send_message(
                    "Сумма должна быть больше нуля.", ephemeral=True)
                return
            if amount > 2_147_483_647:
                await interaction.response.send_message(
                    "Сумма слишком большая.", ephemeral=True)
                return

        level = await _level(self.guild_id, self.user_id)
        limit, _, _ = _bank_limit(level)
        try:
            result = await economy_ops.bank_move(
                self.guild_id, self.user_id, self.direction, amount,
                bank_limit=limit, op_id=self.op_id)
        except EconomyOpDuplicate as dup:
            result = _result_from_payload(dup.result)
            if result is not None:
                await _send_bank_result(interaction, result, duplicate=True)
                return
            await interaction.response.send_message(
                "Операция уже была выполнена.", ephemeral=True)
            return
        except EconomyError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return
        except Exception:
            logger.exception("bank_move failed guild=%s user=%s dir=%s",
                             self.guild_id, self.user_id, self.direction)
            await interaction.response.send_message(
                "Операция не выполнена. Попробуй ещё раз.",
                ephemeral=True)
            return
        await _send_bank_result(interaction, result)


def _result_from_payload(payload: dict) -> economy_ops.BankMoveResult | None:
    try:
        return economy_ops.BankMoveResult(
            op_id=payload["op_id"], direction=payload["direction"],
            requested=int(payload["requested"]),
            moved=int(payload["moved"]), fee=int(payload["fee"]),
            cash=int(payload["cash"]), bank=int(payload["bank"]),
            bank_limit=int(payload["bank_limit"]))
    except Exception:
        return None


async def _send_bank_result(interaction: discord.Interaction,
                            result: economy_ops.BankMoveResult,
                            *, duplicate: bool = False) -> None:
    if result.direction == "deposit":
        lines = [
            f"Внесено: **{_money(result.moved)}**",
        ]
        if result.fee:
            lines.append(f"Комиссия банка (5%): {_money(result.fee)}")
        lines += [
            f"Кошелёк: {_money(result.cash)}",
            f"Сейф: {_money(result.bank)} / {_money(result.bank_limit)}",
        ]
        title = "Сейф пополнен"
    else:
        lines = [
            f"Снято: **{_money(result.moved)}**",
            f"Кошелёк: {_money(result.cash)}",
            f"Сейф: {_money(result.bank)} / {_money(result.bank_limit)}",
        ]
        title = "Средства сняты"
    if duplicate:
        lines.append(muted("(повторный запрос — операция уже была выполнена)"))
    await interaction.response.send_message(
        view=_view(title, lines, accent=colors.SUCCESS),
        ephemeral=True)


class BankOpenBtn(discord.ui.DynamicItem[discord.ui.Button],
                  template=T_BANK):
    """«Внести»/«Снять» → modal суммы."""

    def __init__(self, custom_id: str) -> None:
        direction = "deposit" if custom_id.endswith(":dep") else "withdraw"
        super().__init__(discord.ui.Button(
            style=(discord.ButtonStyle.success
                   if direction == "deposit"
                   else discord.ButtonStyle.secondary),
            label="Внести" if direction == "deposit" else "Снять",
            custom_id=custom_id,
            emoji=emoji_component(
                "rz_coin" if direction == "deposit" else "rz_wallet"),
        ))
        self.direction = direction

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid = int(m["gid"]), int(m["uid"])
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        direction = "deposit" if m["dir"] == "dep" else "withdraw"
        op_id = economy_ops.new_op_id(f"bank_{direction[:1]}")
        await interaction.response.send_modal(
            BankAmountModal(gid, uid, direction, op_id))


# ---------------------------------------------------------------------------
# Переводы — подтверждение через durable op
# ---------------------------------------------------------------------------

def _pay_intro_view(guild_id: int, user_id: int) -> DesignView:
    lines = [
        "Отправьте монеты другому игроку.",
        "",
        f"• Минимум: **{num(economy_ops.MIN_TRANSFER_AMOUNT)}** "
        f"{rz_em('rz_coin')}",
        f"• Комиссия: **{int(economy_ops.TRANSFER_FEE_PERCENT * 100)}%**",
        "• Перевод требует подтверждения.",
    ]
    view = _view("Перевод монет", lines, accent=colors.SOCIAL)
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Новый перевод",
            custom_id=f"econpayopen:{guild_id}:{user_id}",
            emoji=emoji_component("rz_gift")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="В хаб",
            custom_id=f"econhub:{guild_id}:{user_id}:home",
            emoji=emoji_component("◀")),
    ))
    return view


_USER_MENTION_RE = re.compile(r"<@!?(\d{5,25})>")


def _parse_user(raw: str) -> int | None:
    raw = raw.strip()
    m = _USER_MENTION_RE.fullmatch(raw)
    if m:
        return int(m.group(1))
    if raw.isdigit() and 5 <= len(raw) <= 25:
        return int(raw)
    return None


class PayModal(discord.ui.Modal, title="Перевод монет"):
    """Получатель + сумма → pending op → карточка подтверждения."""

    def __init__(self, guild_id: int, user_id: int) -> None:
        super().__init__()
        self.guild_id = guild_id
        self.user_id = user_id
        self.recipient_input = discord.ui.TextInput(
            label="Получатель (@упоминание или ID)",
            required=True, max_length=50)
        self.amount_input = discord.ui.TextInput(
            label="Сумма", required=True, max_length=12)
        self.add_item(self.recipient_input)
        self.add_item(self.amount_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _check_owner(interaction, self.guild_id, self.user_id):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        to_user = _parse_user(self.recipient_input.value)
        if to_user is None:
            await interaction.response.send_message(
                "Не удалось распознать получателя — "
                "введите @упоминание или числовой ID.",
                ephemeral=True)
            return
        if to_user == self.user_id:
            await interaction.response.send_message(
                "Нельзя передать монеты самому себе.", ephemeral=True)
            return
        try:
            amount = int(self.amount_input.value.strip())
        except ValueError:
            await interaction.response.send_message(
                "Некорректная сумма.", ephemeral=True)
            return
        if amount < economy_ops.MIN_TRANSFER_AMOUNT:
            await interaction.response.send_message(
                f"Минимальная сумма: "
                f"{economy_ops.MIN_TRANSFER_AMOUNT}.",
                ephemeral=True)
            return
        if amount > 2_000_000_000:
            await interaction.response.send_message(
                "Сумма слишком большая.", ephemeral=True)
            return

        await send_pay_confirm(
            interaction, to_user=to_user, amount=amount,
            guild_id=self.guild_id, user_id=self.user_id)


async def send_pay_confirm(
    interaction: discord.Interaction,
    *,
    to_user: int,
    amount: int,
    guild_id: int,
    user_id: int,
) -> None:
    """Eligibility + создание durable transfer op + карточка
    подтверждения. Общий путь для modal и slash /economy pay."""
    if to_user == user_id:
        await interaction.response.send_message(
            "Нельзя передать монеты самому себе.", ephemeral=True)
        return
    if amount < economy_ops.MIN_TRANSFER_AMOUNT:
        await interaction.response.send_message(
            f"Минимальная сумма: {economy_ops.MIN_TRANSFER_AMOUNT}.",
            ephemeral=True)
        return
    if amount > 2_000_000_000:
        await interaction.response.send_message(
            "Сумма слишком большая.", ephemeral=True)
        return

    # Eligibility проверяется и здесь, и повторно перед
    # settlement (на confirm callback).
    from storage.player_stats_store import player_stats_store
    sender_stats = await player_stats_store.get(guild_id, user_id)
    if not sender_stats or sender_stats.games < 1:
        await interaction.response.send_message(
            "Вы должны сыграть хотя бы 1 игру для перевода.",
            ephemeral=True)
        return
    recipient_stats = await player_stats_store.get(guild_id, to_user)
    if not recipient_stats or recipient_stats.games < 1:
        await interaction.response.send_message(
            "Получатель должен сыграть хотя бы 1 игру "
            "для получения перевода.",
            ephemeral=True)
        return

    op_id = await economy_ops.create_transfer_op(
        guild_id=guild_id, from_user=user_id,
        to_user=to_user, amount=amount)
    await interaction.response.send_message(
        view=_transfer_confirm_view(
            guild_id, user_id, to_user, amount, op_id),
        ephemeral=True)


def _transfer_confirm_view(guild_id: int, from_user: int,
                           to_user: int, amount: int,
                           op_id: str) -> DesignView:
    fee = int(amount * economy_ops.TRANSFER_FEE_PERCENT)
    total = amount + fee
    lines = [
        f"Отправитель: <@{from_user}>",
        f"Получатель: <@{to_user}>",
        f"Сумма: **{_money(amount)}**",
        f"Комиссия ({int(economy_ops.TRANSFER_FEE_PERCENT * 100)}%): "
        f"**{_money(fee)}**",
        f"Списание: **{_money(total)}**",
        "",
        muted("Подтвердите перевод — списание произойдёт один раз."),
    ]
    view = _view("Подтверждение перевода", lines, accent=colors.SOCIAL)
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="Подтвердить",
            custom_id=f"econop:{guild_id}:{from_user}:{op_id}:yes",
            emoji=emoji_component("rz_check")),
        discord.ui.Button(
            style=discord.ButtonStyle.danger,
            label="Отмена",
            custom_id=f"econop:{guild_id}:{from_user}:{op_id}:no",
            emoji=emoji_component("rz_cross")),
    ))
    return view


class PayOpenBtn(discord.ui.DynamicItem[discord.ui.Button],
                 template=T_PAYOPEN):
    """«Новый перевод» → modal получатель+сумма."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Новый перевод",
            custom_id=custom_id,
            emoji=emoji_component("rz_gift"),
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid = int(m["gid"]), int(m["uid"])
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        await interaction.response.send_modal(PayModal(gid, uid))


class TransferOpBtn(discord.ui.DynamicItem[discord.ui.Button],
                    template=T_OP):
    """Подтверждение/отмена durable transfer op (persistent)."""

    def __init__(self, custom_id: str) -> None:
        act = "yes" if custom_id.endswith(":yes") else "no"
        super().__init__(discord.ui.Button(
            style=(discord.ButtonStyle.success if act == "yes"
                   else discord.ButtonStyle.danger),
            label="Подтвердить" if act == "yes" else "Отмена",
            custom_id=custom_id,
            emoji=emoji_component(
                "rz_check" if act == "yes" else "rz_cross"),
        ))
        self.act = act

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid, op_id = int(m["gid"]), int(m["uid"]), m["opid"]
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        if self.act == "no":
            ok = await economy_ops.cancel_transfer_op(
                op_id, actor_id=uid, guild_id=gid)
            if ok:
                await interaction.response.edit_message(
                    view=_view(
                        "Перевод отменён",
                        ["Операция отменена, средства не списаны."],
                        accent=colors.NEUTRAL))
            else:
                await interaction.response.edit_message(
                    view=_view(
                        "Перевод",
                        ["Операция уже обработана или недоступна."],
                        accent=colors.WARNING))
            return
        await self._confirm(interaction, gid, uid, op_id)

    async def _confirm(self, interaction: discord.Interaction,
                       gid: int, uid: int, op_id: str) -> None:
        # Re-check eligibility непосредственно перед settlement.
        try:
            from storage.db import get_pool
            from storage.economy_ledger import ensure_schema, get_op
            pool = await get_pool()
            async with pool.acquire() as conn:
                await ensure_schema(conn)
                op = await get_op(conn, op_id)
            if op is None or op["kind"] != "transfer":
                raise EconomyOpStateError("Операция не найдена.")
            to_user = int((op.get("payload") or {}).get("to_user") or 0)
            amount = int((op.get("payload") or {}).get("amount") or 0)
            from storage.player_stats_store import player_stats_store
            sender_stats = await player_stats_store.get(gid, uid)
            recipient_stats = await player_stats_store.get(gid, to_user)
            if not sender_stats or sender_stats.games < 1:
                raise EconomyError(
                    "У вас нет завершённых игр — перевод недоступен.")
            if not recipient_stats or recipient_stats.games < 1:
                raise EconomyError(
                    "Получатель больше не может принимать переводы.")
        except EconomyError as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return
        except Exception:
            logger.exception("transfer pre-check failed op=%s", op_id)
            await interaction.response.send_message(
                "Не удалось проверить операцию. Попробуй ещё раз.",
                ephemeral=True)
            return

        try:
            result = await economy_ops.execute_transfer_op(
                op_id, guild_id=gid, actor_id=uid)
        except EconomyOpDuplicate as dup:
            result = economy_ops.TransferResult(
                op_id=op_id,
                amount=int(dup.result.get("amount", 0)),
                fee=int(dup.result.get("fee", 0)),
                total_deducted=int(dup.result.get("total_deducted", 0)),
                from_balance=int(dup.result.get("from_balance", 0)),
                to_balance=int(dup.result.get("to_balance", 0)),
                receiver_credit=int(
                    dup.result.get("receiver_credit", 0)))
            await _send_transfer_result(
                interaction, result, to_user=to_user,
                duplicate=True, edit=True)
            return
        except (EconomyError, EconomyOpStateError) as e:
            await interaction.response.send_message(str(e), ephemeral=True)
            return
        except Exception:
            logger.exception("execute_transfer_op failed op=%s", op_id)
            await interaction.response.send_message(
                "Перевод не выполнен. Попробуй ещё раз.",
                ephemeral=True)
            return
        await _send_transfer_result(
            interaction, result, to_user=to_user, edit=True)


async def _send_transfer_result(
    interaction: discord.Interaction,
    result: economy_ops.TransferResult,
    *, to_user: int, duplicate: bool = False,
    edit: bool = False,
) -> None:
    lines = [
        f"Отправлено: **{_money(result.amount)}** → <@{to_user}>",
        f"Комиссия: {_money(result.fee)}",
        f"Ваш баланс: {_money(result.from_balance)}",
    ]
    # Фактическое зачисление может отличаться от запрошенного
    # при cap-clip — показываем реальную сумму.
    credited = getattr(result, "receiver_credit", 0)
    if credited and credited != result.amount:
        lines.append(
            f"Получателю зачислено: **{_money(credited)}** "
            "(лимит баланса)")
    if duplicate:
        lines.append(muted("(повторный запрос — перевод уже выполнен)"))
    view = _view("Перевод выполнен", lines, accent=colors.SUCCESS)
    if edit and interaction.message is not None:
        await interaction.response.edit_message(view=view)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)


# ---------------------------------------------------------------------------
# История операций
# ---------------------------------------------------------------------------

_KIND_LABELS = {
    "bank_deposit": "Пополнение сейфа",
    "bank_withdraw": "Снятие из сейфа",
    "transfer": "Перевод",
    "daily": "Награда дня",
    "robbery": "Ограбление",
    "bet_place": "Ставка",
    "bet_settle": "Расчёт ставки",
}


async def _history_entries(guild_id: int, user_id: int,
                           page: int):
    from storage import economy_ledger
    from storage.bet_store import bet_store

    offset = page * HISTORY_PAGE_SIZE
    rows = await economy_ledger.user_history(
        guild_id, user_id, limit=HISTORY_PAGE_SIZE + 1, offset=offset)
    has_more = len(rows) > HISTORY_PAGE_SIZE
    rows = rows[:HISTORY_PAGE_SIZE]
    total = await economy_ledger.user_history_count(guild_id, user_id)

    # Активные ставки — отдельный источник (bets-строки удаляются
    # при расчёте, поэтому в журнале их нет до settle).
    pending = await bet_store.get_user_pending_bets(guild_id, user_id)

    return rows, has_more, total, pending


async def _history_card(guild_id: int, user_id: int,
                        page: int) -> DesignView:
    rows, has_more, total, pending = await _history_entries(
        guild_id, user_id, max(0, page))

    lines = []
    if pending:
        lines.append(muted("Активные ставки (не входят в журнал):"))
        for b in pending[:3]:
            lines.append(
                f"• {_money(b.amount)} — {b.team_name} "
                f"`{b.odds:.2f}x` · {b.match_id}")
        if len(pending) > 3:
            lines.append(muted(f"…и ещё {len(pending) - 3}"))
        lines.append("")

    if not rows and not pending:
        lines.append("Операций пока нет.")
        lines.append(muted(
            "Журнал учитывает операции Economy 3.0: банк, переводы, "
            "награда дня, ограбления и расчёты ставок."))
    else:
        for r in rows:
            amount = int(r["amount"])
            sign = "+" if amount > 0 else ""
            label = _KIND_LABELS.get(r["kind"], r["kind"])
            cp = r.get("counterparty_id")
            cp_text = f" ↔ <@{cp}>" if cp else ""
            ts = r["created_at"]
            ts_text = (
                f"<t:{int(ts.timestamp())}:d>"
                if hasattr(ts, "timestamp") else str(ts))
            lines.append(
                f"{label}{cp_text}: **{sign}{_money(amount)}** · {ts_text}")
        lines.append("")
        lines.append(muted(
            f"Показано {len(rows)} из {total} записей журнала. "
            "История ведётся с введения Economy 3.0 — более ранние "
            "операции здесь не восстанавливаются."))

    view = _view("История операций", lines, accent=colors.INFO)
    buttons = []
    if page > 0:
        buttons.append(discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="← Назад",
            custom_id=f"econhist:{guild_id}:{user_id}:{page - 1}"))
    if has_more:
        buttons.append(discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="Вперёд →",
            custom_id=f"econhist:{guild_id}:{user_id}:{page + 1}"))
    buttons.append(discord.ui.Button(
        style=discord.ButtonStyle.secondary, label="В хаб",
        custom_id=f"econhub:{guild_id}:{user_id}:home",
        emoji=emoji_component("◀")))
    view.container.add_item(_row(*buttons))
    return view


class HistoryBtn(discord.ui.DynamicItem[discord.ui.Button],
                 template=T_HIST):
    """Пагинация истории (persistent)."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Стр.",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid, page = int(m["gid"]), int(m["uid"]), int(m["page"])
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        view = await _history_card(gid, uid, page)
        await interaction.response.edit_message(view=view)


# ---------------------------------------------------------------------------
# Ограбления — выбор цели → solo-сессия engine
# ---------------------------------------------------------------------------

def _rob_picker_view(guild_id: int, user_id: int) -> DesignView:
    lines = [
        "Одиночное ограбление: выберите цель из списка.",
        "",
        "• Шанс успеха: **50%**",
        "• Можно украсть 10–50% наличных цели",
        "• При провале — штраф до 70% вашего баланса",
        "• Кулдаун после провала",
        "",
        muted("Групповое ограбление: `/crime robgroup @user`"),
    ]
    view = _view("Ограбления", lines, accent=colors.MODERATION)
    return view


async def rob_picker_view(guild_id: int, user_id: int,
                          guild: discord.Guild) -> DesignView:
    view = _rob_picker_view(guild_id, user_id)
    options = []
    try:
        if not guild.members:
            await guild.chunk()
        members = [m for m in guild.members
                   if not m.bot and m.id != user_id]
    except Exception:
        members = []
    for m in members[:25]:
        name = (m.display_name or m.name or str(m.id))[:80]
        options.append(discord.SelectOption(
            label=name, value=str(m.id),
            description=(m.name or "")[:100]))
    if options:
        sel = discord.ui.Select(
            placeholder="Выберите цель ограбления",
            custom_id=f"econrob:{guild_id}:{user_id}",
            options=options,
            min_values=1, max_values=1)
        view.container.add_item(_row(sel))
    else:
        view.text(muted("Нет доступных целей."))
    return view


class RobTargetSelect(discord.ui.DynamicItem[discord.ui.Select],
                      template=T_ROBP):
    """Выбор цели ограбления → создание solo-сессии."""

    def __init__(self, custom_id: str,
                 options: list[discord.SelectOption] | None = None):
        super().__init__(discord.ui.Select(
            placeholder="Выберите цель ограбления",
            custom_id=custom_id,
            options=options or [discord.SelectOption(
                label="—", value="0")],
            min_values=1, max_values=1))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        custom_id = str(interaction.data.get("custom_id")
                        or item.custom_id)
        options = []
        guild = interaction.guild
        uid = int(match["uid"]) if match else 0
        if guild is not None:
            try:
                if not guild.members:
                    await guild.chunk()
                for m in guild.members:
                    if not m.bot and m.id != uid:
                        options.append(discord.SelectOption(
                            label=(m.display_name or m.name
                                   or str(m.id))[:80],
                            value=str(m.id),
                            description=(m.name or "")[:100]))
            except Exception:
                options = []
        options = options[:25] or [discord.SelectOption(
            label="—", value="0")]
        return cls(custom_id, options)

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid = int(m["gid"]), int(m["uid"])
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        values = interaction.data.get("values") or []
        try:
            victim_id = int(values[0])
        except (ValueError, IndexError):
            await interaction.response.send_message(
                "Некорректный выбор.", ephemeral=True)
            return
        if victim_id == uid:
            await interaction.response.send_message(
                "Нельзя ограбить самого себя!", ephemeral=True)
            return
        member = interaction.guild.get_member(victim_id) \
            if interaction.guild else None
        if member is not None and member.bot:
            await interaction.response.send_message(
                "Нельзя ограбить бота!", ephemeral=True)
            return

        from config import BOT_OWNER_ID
        from storage.user_balance_store import user_balance_store

        # Cooldown грабителя (кроме владельца бота).
        if uid != BOT_OWNER_ID:
            on_cd, _ = await robbery_engine.cooldowns.check(gid, uid)
            if on_cd:
                until = await robbery_engine.cooldowns.remaining_until(
                    gid, uid)
                await interaction.response.send_message(
                    f"Кулдаун! Попробуйте <t:{until}:R>.",
                    ephemeral=True)
                return

        robber_balance = await user_balance_store.get_balance(gid, uid)
        if robber_balance <= 100:
            await interaction.response.send_message(
                "Недостаточно средств для ограбления! "
                f"Нужно больше 100 {rz_em('rz_coin')}.",
                ephemeral=True)
            return

        victim_name = (
            member.display_name if member else str(victim_id))
        session = robbery_engine.create_solo(
            gid, uid, victim_id, victim_name)
        view = RobberyCardView(session)
        embed = _robbery_embed(session, "Взлом замка...")
        await interaction.response.send_message(
            embed=embed, view=view, ephemeral=True)


# ---------------------------------------------------------------------------
# Карточка ограбления (in-memory view — живёт пока сессия)
# ---------------------------------------------------------------------------

class RobberyCardView(discord.ui.View):
    """Карточка сессии ограбления: кнопка «Совершить налёт»."""

    def __init__(self, session) -> None:
        super().__init__(timeout=None)
        self.session = session
        btn = discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Совершить налёт",
            custom_id=f"robstorm:{session.session_id}",
            emoji=emoji_component("rz_sword"))
        btn.callback = self._storm
        self.add_item(btn)

    async def _storm(self, interaction: discord.Interaction) -> None:
        from config import BOT_OWNER_ID
        from services.robbery import _CooldownHit

        session = self.session
        if session.status == "done":
            await interaction.response.defer()
            return
        if int(interaction.user.id) != session.leader_id:
            await interaction.response.send_message(
                "Только инициатор может начать налёт!", ephemeral=True)
            return
        try:
            result = await robbery_engine.execute(
                session,
                actor_id=interaction.user.id,
                is_owner=(interaction.user.id == BOT_OWNER_ID))
        except _CooldownHit as e:
            await interaction.response.send_message(
                f"Кулдаун для участника <@{e.user_id}>! "
                f"Попробуйте <t:{e.until_ts}:R>.",
                ephemeral=True)
            return
        except Exception:
            logger.exception("robbery execute failed sid=%s",
                             session.session_id)
            await interaction.response.send_message(
                "Ограбление не выполнено. Попробуй ещё раз.",
                ephemeral=True)
            return
        if not result.get("ok"):
            await interaction.response.send_message(
                result.get("error", "Ограбление недоступно."),
                ephemeral=True)
            return
        await interaction.response.edit_message(
            embed=_robbery_result_embed(session, result), view=None)


def _robbery_embed(session, status: str) -> discord.Embed:
    chance = robbery_engine.success_chance(
        session.kind, len(session.members))
    embed = discord.Embed(
        title="**ОГРАБЛЕНИЕ** | `/rob`",
        description=(
            f" **Жертва:** <@{session.victim_id}>\n"
            f" **Грабитель:** <@{session.leader_id}>\n"
            f" **Шанс:** `{int(chance * 100)}%` | "
            f"**Лимит:** до `100%` баланса\n"
        ),
        color=0x2B2D31)
    return embed


def _robbery_result_embed(session, result: dict) -> discord.Embed:
    if result.get("empty"):
        return discord.Embed(
            title="**ОГРАБЛЕНИЕ НЕУДАЧНО** | `/rob`",
            description=(
                f" **Грабитель:** <@{session.leader_id}>\n"
                f" **Жертва:** <@{session.victim_id}>\n"
                f" **Результат:** У жертвы 0 {rz_em('rz_coin')}\n"),
            color=0xE74C3C)
    if result.get("success"):
        if result.get("item_id"):
            # R6: показываем ФАКТИЧЕСКИ зачисленное (cap-clamp,
            # per-recipient credits), а не теоретический sale.
            # item_pending (выплата не подтверждена) — не
            # отображаем как завершённую выплату.
            reward = result.get("item_reward") or {}
            credits = reward.get("credits") or {}
            if reward.get("settled") and credits:
                actual = sum(int(v) for v in credits.values())
                sale = int(reward.get("sale") or result.get(
                    "stolen") or 0)
                payout_line = (
                    f" **Начислено:** `{actual}` "
                    f"{rz_em('rz_coin')}\n")
                if actual != sale:
                    payout_line += (
                        " *начислено с учётом лимита баланса "
                        f"(теоретически {sale})*\n")
            elif reward.get("settled"):
                # Legacy settled без credits — теоретическая сумма.
                payout_line = (
                    f" **Продан за:** `{result.get('stolen')}` "
                    f"{rz_em('rz_coin')}\n")
            else:
                payout_line = (
                    " **Выплата:** ожидает подтверждения "
                    "изъятия предмета\n")
            desc = (
                f" **Грабитель:** <@{session.leader_id}>\n"
                f" **Жертва:** <@{session.victim_id}>\n"
                f" **Предмет:** {result.get('item_name')}\n"
                + payout_line)
        else:
            desc = (
                f" **Грабитель:** <@{session.leader_id}>\n"
                f" **Жертва:** <@{session.victim_id}>\n"
                f" **Украдено:** `{result.get('stolen')}` "
                f"{rz_em('rz_coin')}\n")
        return discord.Embed(
            title="**УСПЕШНОЕ ОГРАБЛЕНИЕ** | `/rob`",
            description=desc, color=0x2ECC71)
    desc = (
        f" **Грабитель:** <@{session.leader_id}>\n"
        f" **Жертва:** <@{session.victim_id}>\n"
        f" **Штраф:** `{result.get('penalty')}` {rz_em('rz_coin')}\n"
        f" **Тюрьма:** 2ч 0мин\n")
    return discord.Embed(
        title="**ОГРАБЛЕНИЕ ПРОВАЛЕНО** | `/rob`",
        description=desc, color=0xE74C3C)


# ---------------------------------------------------------------------------
# Ставки — сводка
# ---------------------------------------------------------------------------

async def _bets_card(guild_id: int, user_id: int) -> DesignView:
    from storage.bet_store import bet_store
    from storage.betting_stats_store import betting_stats_store

    pending = await bet_store.get_user_pending_bets(guild_id, user_id)
    stats = await betting_stats_store.get_user_stats(guild_id, user_id)

    lines = [
        "Ставки размещаются на карточке турнира — "
        "кнопка «Сделать ставку».",
        "",
    ]
    if pending:
        lines.append(f"Активные ставки: **{len(pending)}**")
        for b in pending[:5]:
            lines.append(
                f"• {_money(b.amount)} — {b.team_name} "
                f"`{b.odds:.2f}x`")
        if len(pending) > 5:
            lines.append(muted(f"…и ещё {len(pending) - 5}"))
    else:
        lines.append("Активных ставок нет.")
    lines.append("")
    if int(stats.get("total_bets") or 0) > 0:
        lines.append(
            f"Статистика: {_money(int(stats.get('total_won') or 0))} "
            f"выиграно · {_money(int(stats.get('total_lost') or 0))} "
            f"проиграно · {int(stats.get('total_bets') or 0)} ставок")
    lines.append(muted(
        "Детальная статистика — `/economy bet`."))
    view = _view("Ставки", lines, accent=colors.COMPETITIVE)
    view.container.add_item(_row(
        discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="Обновить",
            custom_id=f"econbets:{guild_id}:{user_id}",
            emoji=emoji_component("🔄")),
        discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="В хаб",
            custom_id=f"econhub:{guild_id}:{user_id}:home",
            emoji=emoji_component("◀")),
    ))
    return view


class BetsRefreshBtn(discord.ui.DynamicItem[discord.ui.Button],
                     template=T_BETS):
    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Обновить",
            custom_id=custom_id,
            emoji=emoji_component("🔄"),
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(
            str(interaction.data.get("custom_id") or ""))
        if m is None:
            return
        gid, uid = int(m["gid"]), int(m["uid"])
        if not _check_owner(interaction, gid, uid):
            await interaction.response.send_message(
                "Это меню принадлежит другому пользователю.",
                ephemeral=True)
            return
        await interaction.response.edit_message(
            view=await _bets_card(gid, uid))


# ---------------------------------------------------------------------------
# Регистрация persistent DynamicItems
# ---------------------------------------------------------------------------

def all_dynamic_items() -> list:
    """DynamicItem-классы для bot.add_dynamic_items."""
    return [
        EconomyHubBtn, BankOpenBtn, PayOpenBtn, TransferOpBtn,
        HistoryBtn, RobTargetSelect, BetsRefreshBtn,
    ]
