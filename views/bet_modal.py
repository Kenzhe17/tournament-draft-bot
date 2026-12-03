from config import replace_emojis, get_emoji
import logging

import discord
from discord.ui import Modal, TextInput, View, Button
from utils.design import compose
from storage.bet_store import bet_store
from storage.user_balance_store import user_balance_store

logger = logging.getLogger(__name__)


def _fresh_tournament(guild_id: int, channel_id: int | None):
    """Авторитетное состояние турнира для re-check рынка.

    Возвращает (tournament, error): error != None — состояние
    рынка недоступно/невалидно → операция отклоняется (fail-closed,
    старый tournament object НЕ является разрешением на списание).
    """
    if channel_id is None:
        return None, "Не удалось проверить состояние рынка."
    try:
        from storage.json_store import store
        fresh = store.get(int(guild_id), int(channel_id))
    except Exception:
        logger.exception("bet market re-check: store.get failed")
        return None, "Не удалось проверить состояние рынка."
    if fresh is None:
        return None, "Турнир не найден — ставки недоступны."
    return fresh, None


def _match_teams(tournament, match_type: str, match_index: int):
    """(team_a_name, team_b_name) актуального матча из tournament."""
    if match_type == "qualifiers":
        match = tournament.qualifier_matches[match_index]
    elif match_type == "semifinal":
        match = tournament.semifinal_matches[match_index]
    else:
        match = (tournament.final_teams[0], tournament.final_teams[1])
    team_a_index, team_b_index = match
    team_a = tournament.teams[team_a_index] \
        if team_a_index < len(tournament.teams) else {}
    team_b = tournament.teams[team_b_index] \
        if team_b_index < len(tournament.teams) else {}
    name_a = tournament.team_names.get(
        team_a_index, team_a.get("captain", f"Team {team_a_index}"))
    name_b = tournament.team_names.get(
        team_b_index, team_b.get("captain", f"Team {team_b_index}"))
    return name_a, name_b


async def _execute_bet(interaction: discord.Interaction, *, guild_id,
                       tournament, match_type, match_index, team_name,
                       team_a_name, team_b_name, amount,
                       channel_id: int | None = None,
                       expected_odds: float | None = None) -> dict:
    """Разместить ставку через атомарный сервис.

    Возвращает {"status": "ok"|"error"|"odds_changed", ...}.
    Финансовая часть — services.bet_ops.place_bet_atomic (одна
    PG-транзакция); все проверки здесь — только для раннего UX,
    авторитетные повторяются внутри tx на свежем состоянии.
    """
    from services import bet_ops

    # 1. Авторитетное состояние рынка — fail-closed.
    fresh, err = _fresh_tournament(guild_id, channel_id)
    if err:
        return {"status": "error", "error": replace_emojis(err)}
    if str(fresh.id) != str(getattr(tournament, "id", "")):
        return {"status": "error", "error": replace_emojis(
            "Турнир изменился — начните ставку заново.")}
    if not fresh.is_betting_open() or fresh.betting_phase != match_type:
        return {"status": "error", "error": replace_emojis(
            "Ставки закрыты.")}

    # 2. Match identity: команды матча из свежего турнира должны
    #    совпадать с показанными на карточке.
    try:
        fresh_a, fresh_b = _match_teams(fresh, match_type, match_index)
    except (IndexError, KeyError, TypeError):
        return {"status": "error", "error": replace_emojis(
            "Матч не найден — ставки недоступны.")}
    # Идентичность ОБЕИХ команд: состав с confirm-карточки должен
    # совпадать со свежим матчем — смена соперника/команд между
    # preview и confirm отклоняет операцию.
    if {str(team_a_name), str(team_b_name)} != \
            {str(fresh_a), str(fresh_b)}:
        return {"status": "error", "error": replace_emojis(
            "Состав матча изменился — начните ставку заново.")}
    if team_name not in (fresh_a, fresh_b):
        return {"status": "error", "error": replace_emojis(
            "Состав матча изменился — начните ставку заново.")}

    # 3. «Не против своей команды» — по свежему составу.
    user_team_index = _get_user_team_index(
        fresh, match_type, match_index, interaction.user.id)
    if user_team_index is not None:
        team_a_index, team_b_index = _match_indices(
            fresh, match_type, match_index)
        if (team_name == fresh_b and user_team_index == team_a_index) or (
                team_name == fresh_a and user_team_index == team_b_index):
            return {"status": "error", "error": replace_emojis(
                "Нельзя ставить против своей команды!")}

    # 4. Баланс для UX-проверки (авторитетная — внутри tx).
    #    Сбой чтения → понятная ошибка, не исключение в callback.
    try:
        balance = await user_balance_store.get_balance(
            guild_id, interaction.user.id)
    except Exception:
        logger.exception("bet pre-check balance read failed")
        return {"status": "error", "error": replace_emojis(
            "Не удалось проверить баланс. Попробуй позже.")}
    if amount > balance:
        return {"status": "error", "error": replace_emojis(
            f"Недостаточно средств. Ваш баланс: {balance} "
            f"{get_emoji('money')}")}

    match_id = f"{fresh.id}_{match_type}_{match_index}"
    team_index = 0 if team_name == fresh_a else 1
    market_open_until = (
        fresh.betting_phase_start_time + fresh.betting_duration)

    try:
        result = await bet_ops.place_bet_atomic(
            guild_id=guild_id, user_id=interaction.user.id,
            user_name=interaction.user.display_name,
            tournament_id=str(fresh.id), match_id=match_id,
            match_type=match_type, team_name=str(team_name),
            team_a_name=str(fresh_a), team_b_name=str(fresh_b),
            team_index=team_index, amount=amount,
            market_open_until=market_open_until,
            expected_odds=expected_odds)
    except bet_ops.BetDuplicate as dup:
        # Повторный confirm/retry — показать фактически сохранённый
        # результат первой операции (баланс второй раз не тронут).
        stored = dict(dup.result or {})
        stored["status"] = "ok"
        stored["duplicate"] = True
        stored["tournament"] = fresh
        return stored
    except bet_ops.BetOddsChanged as ch:
        return {"status": "odds_changed", "odds": ch.actual_odds,
                "tournament": fresh}
    except bet_ops.BetPlaceError as e:
        return {"status": "error", "error": replace_emojis(str(e))}
    except Exception:
        logger.exception("place_bet_atomic failed")
        return {"status": "error", "error": replace_emojis(
            "Не удалось разместить ставку. Попробуй ещё раз.")}

    # In-memory кэш коэффициентов — после commit, не влияет на
    # финансовый результат.
    try:
        no = result.get("new_odds") or {}
        bet_store.note_odds_updated(
            match_id,
            float(no.get("team_a_odds", 1.9)),
            float(no.get("team_b_odds", 1.9)),
            int(no.get("team_a_buffer", 0)),
            int(no.get("team_b_buffer", 0)),
            team_a_name=str(fresh_a), team_b_name=str(fresh_b))
    except Exception:
        logger.exception("note_odds_updated failed")

    # Обновление карточки турнира — ПОСЛЕ commit; его сбой не
    # отменяет принятую ставку.
    try:
        from bot import TournamentBot
        await interaction.client.update_tournament_message(
            interaction.guild, fresh)
    except Exception:
        logger.exception("update_tournament_message after bet failed")

    result["status"] = "ok"
    result["tournament"] = fresh
    # Чтение баланса ПОСЛЕ commit — только для отображения; его
    # сбой не должен превращать подтверждённую ставку в ошибку.
    try:
        result["balance"] = await user_balance_store.get_balance(
            guild_id, interaction.user.id)
    except Exception:
        logger.exception("post-bet balance read failed")
        result["balance"] = None
    return result


def _match_indices(tournament, match_type: str, match_index: int):
    if match_type == "qualifiers":
        return tournament.qualifier_matches[match_index]
    if match_type == "semifinal":
        return tournament.semifinal_matches[match_index]
    return (tournament.final_teams[0], tournament.final_teams[1])


def _get_user_team_index(tournament, match_type, match_index, user_id):
    team_a_index, team_b_index = _match_indices(
        tournament, match_type, match_index)

    team_a = tournament.teams[team_a_index] \
        if team_a_index < len(tournament.teams) else {}
    team_b = tournament.teams[team_b_index] \
        if team_b_index < len(tournament.teams) else {}

    for circle in range(1, 5):
        player = team_a.get(f"circle{circle}")
        if player == str(user_id):
            return team_a_index

    for circle in range(1, 5):
        player = team_b.get(f"circle{circle}")
        if player == str(user_id):
            return team_b_index

    return None


class _BetConfirmView(View):
    """Review card: сумма, команда, коэффициент → подтверждение."""

    def __init__(self, guild_id, tournament, match_type, match_index,
                 team_name, team_a_name, team_b_name, amount, odds,
                 channel_id: int | None = None, user_id: int | None = None):
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_name = team_name
        self.team_a_name = team_a_name
        self.team_b_name = team_b_name
        self.amount = amount
        self.odds = odds
        self.channel_id = channel_id
        # Владелец карточки: подтвердить/отменить может только
        # пользователь, открывший ставку, в том же guild.
        self.user_id = user_id

        confirm_btn = Button(
            label="Подтвердить ставку",
            style=discord.ButtonStyle.success,
        )
        confirm_btn.callback = self._confirm
        self.add_item(confirm_btn)

        cancel_btn = Button(
            label="Отмена",
            style=discord.ButtonStyle.secondary,
        )
        cancel_btn.callback = self._cancel
        self.add_item(cancel_btn)

    def _card_text(self, note: str = "") -> str:
        return (
            f"### Проверьте ставку\n"
            f"- Сторона: **{self.team_name}**\n"
            f"- Сумма: **{self.amount:,}** {get_emoji('money')}\n"
            f"- Коэффициент: `{self.odds:.2f}x`\n"
            f"{note}"
            f"-# Средства спишутся только после подтверждения."
        )

    def _owner_ok(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != self.guild_id:
            return False
        return self.user_id is None \
            or interaction.user.id == self.user_id

    async def _confirm(self, interaction: discord.Interaction):
        if not self._owner_ok(interaction):
            await interaction.response.send_message(
                "Эта карточка принадлежит другому пользователю.",
                ephemeral=True)
            return
        # Re-validate everything at confirm time (balance/market may
        # have changed). expected_odds = коэффициент на карточке:
        # если он изменился — попросят подтвердить заново.
        res = await _execute_bet(
            interaction, guild_id=self.guild_id, tournament=self.tournament,
            match_type=self.match_type, match_index=self.match_index,
            team_name=self.team_name, team_a_name=self.team_a_name,
            team_b_name=self.team_b_name, amount=self.amount,
            channel_id=self.channel_id, expected_odds=self.odds)
        status = res.get("status")
        if status == "error":
            await interaction.response.send_message(
                res["error"], ephemeral=True)
            return
        if status == "odds_changed":
            # Актуальные условия → повторное подтверждение.
            fresh = res.get("tournament") or self.tournament
            try:
                fa, fb = _match_teams(
                    fresh, self.match_type, self.match_index)
            except Exception:
                fa, fb = self.team_a_name, self.team_b_name
            team = self.team_name if self.team_name in (fa, fb) \
                else fa
            balance = await user_balance_store.get_balance(
                self.guild_id, interaction.user.id)
            new_view = _BetConfirmView(
                self.guild_id, fresh, self.match_type,
                self.match_index, team, fa, fb, self.amount,
                res["odds"], channel_id=self.channel_id,
                user_id=self.user_id)
            await interaction.response.edit_message(
                view=compose(
                    text=(
                        "### Коэффициент изменился\n"
                        "Условия обновлены — подтвердите ставку "
                        "ещё раз.\n\n"
                        f"- Сторона: **{team}**\n"
                        f"- Сумма: **{self.amount:,}** "
                        f"{get_emoji('money')}\n"
                        f"- Новый коэффициент: `{res['odds']:.2f}x`\n"
                        f"- Доступный баланс: **{balance:,}** "
                        f"{get_emoji('money')}\n"
                        f"- Баланс после: "
                        f"**{max(0, balance - self.amount):,}** "
                        f"{get_emoji('money')}\n"
                        "-# Средства спишутся только после "
                        "подтверждения."
                    ),
                    view=new_view,
                ),
            )
            return
        # ok — показать ФАКТИЧЕСКИ сохранённые odds из результата.
        actual_odds = float(res.get("odds", self.odds))
        dup = " (повтор — ставка уже была принята)" \
            if res.get("duplicate") else ""
        await interaction.response.edit_message(
            view=compose(
                text=(
                    f"### Ставка принята{dup}\n"
                    f"**{self.amount:,}** {get_emoji('money')} — "
                    f"**{self.team_name}** `{actual_odds:.2f}x`\n"
                    f"-# Потенциал выплаты: "
                    f"**{int(self.amount * actual_odds):,}** "
                    f"{get_emoji('money')}"
                ),
                view=None,
            ),
        )

    async def _cancel(self, interaction: discord.Interaction):
        if not self._owner_ok(interaction):
            await interaction.response.send_message(
                "Эта карточка принадлежит другому пользователю.",
                ephemeral=True)
            return
        await interaction.response.edit_message(
            view=compose(text="-# Ставка отменена.", view=None),
        )


class BetAmountModal(Modal, title="Сумма ставки"):
    def __init__(self, guild_id, tournament, match_type, match_index, team_name, team_a_name, team_b_name, channel_id: int | None = None, user_id: int | None = None):
        super().__init__()
        self.guild_id = guild_id
        self.tournament = tournament
        self.match_type = match_type
        self.match_index = match_index
        self.team_name = team_name
        self.team_a_name = team_a_name
        self.team_b_name = team_b_name
        self.channel_id = channel_id
        # Владелец модалки: submit принимает только открывший
        # пользователь в том же guild.
        self.user_id = user_id
        self.amount = TextInput(label="Сумма ставки", placeholder="Введите сумму", required=True, max_length=10)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild_id != self.guild_id or (
                self.user_id is not None
                and interaction.user.id != self.user_id):
            await interaction.response.send_message(
                "Эта форма принадлежит другому пользователю.",
                ephemeral=True)
            return
        try:
            amount = int(self.amount.value)
        except ValueError:
            await interaction.response.send_message(replace_emojis("Некорректная сумма. Введите число."), ephemeral=True)
            return

        if amount <= 0:
            await interaction.response.send_message(replace_emojis("Сумма должна быть больше 0."), ephemeral=True)
            return

        # Актуальное состояние рынка — до показа confirm-карточки.
        fresh, err = _fresh_tournament(self.guild_id, self.channel_id)
        if err:
            await interaction.response.send_message(
                replace_emojis(err), ephemeral=True)
            return
        if str(fresh.id) != str(getattr(self.tournament, "id", "")):
            await interaction.response.send_message(
                replace_emojis(
                    "Турнир изменился — начните ставку заново."),
                ephemeral=True)
            return
        if not fresh.is_betting_open() \
                or fresh.betting_phase != self.match_type:
            await interaction.response.send_message(
                replace_emojis("Ставки закрыты."), ephemeral=True)
            return
        try:
            fa, fb = _match_teams(
                fresh, self.match_type, self.match_index)
        except (IndexError, KeyError, TypeError):
            await interaction.response.send_message(
                replace_emojis("Матч не найден — ставки недоступны."),
                ephemeral=True)
            return
        # Идентичность обеих команд карточки vs свежий матч.
        if {str(self.team_a_name), str(self.team_b_name)} != \
                {str(fa), str(fb)}:
            await interaction.response.send_message(
                replace_emojis(
                    "Состав матча изменился — начните ставку заново."),
                ephemeral=True)
            return
        if self.team_name not in (fa, fb):
            await interaction.response.send_message(
                replace_emojis(
                    "Состав матча изменился — начните ставку заново."),
                ephemeral=True)
            return

        try:
            balance = await user_balance_store.get_balance(
                self.guild_id, interaction.user.id)
        except Exception:
            logger.exception("bet modal balance read failed")
            await interaction.response.send_message(
                replace_emojis(
                    "Не удалось проверить баланс. Попробуй позже."),
                ephemeral=True)
            return
        if amount > balance:
            await interaction.response.send_message(replace_emojis(f"Недостаточно средств. Ваш баланс: {balance} {get_emoji('money')}"), ephemeral=True)
            return

        user_team_index = _get_user_team_index(fresh, self.match_type,
                                               self.match_index, interaction.user.id)
        if user_team_index is not None:
            team_a_index, team_b_index = _match_indices(
                fresh, self.match_type, self.match_index)
            if (self.team_name == fb and user_team_index == team_a_index) or (self.team_name == fa and user_team_index == team_b_index):
                await interaction.response.send_message(replace_emojis("Нельзя ставить против своей команды!"), ephemeral=True)
                return

        existing_bet = await bet_store.get_user_bet_in_phase(self.guild_id, interaction.user.id, fresh.id, self.match_type)
        if existing_bet:
            await interaction.response.send_message(replace_emojis("Можно ставить только 1 раз за этап!"), ephemeral=True)
            return

        match_id = f"{fresh.id}_{self.match_type}_{self.match_index}"
        odds_data = await bet_store.get_current_odds_db(match_id)
        if odds_data:
            actual_odds = odds_data.team_a_odds if self.team_name == fa else odds_data.team_b_odds
        else:
            actual_odds = 1.9

        confirm = _BetConfirmView(
            self.guild_id, fresh, self.match_type,
            self.match_index, self.team_name, fa, fb,
            amount, actual_odds,
            channel_id=self.channel_id, user_id=self.user_id)
        await interaction.response.send_message(
            view=compose(
                text=(
                    f"### Проверьте ставку\n"
                    f"- Сторона: **{self.team_name}**\n"
                    f"- Сумма: **{amount:,}** {get_emoji('money')}\n"
                    f"- Коэффициент: `{actual_odds:.2f}x`\n"
                    f"- Доступный баланс: **{balance:,}** {get_emoji('money')}\n"
                    f"- Баланс после: **{balance - amount:,}** {get_emoji('money')}\n"
                    "-# Средства спишутся только после подтверждения."
                ),
                view=confirm,
            ),
            ephemeral=True,
        )
