"""View для настройки турнира с кнопками выбора круга."""

from __future__ import annotations

from config import replace_emojis, GUILD_ID

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from utils.design import colors as design_colors, compose, text_card, smart_view
from utils.design.formatters import money, plural

from services.response_renderer import (
    UiError,
    error_result,
    render_result,
    respond,
)

from discord import app_commands
from discord.ext import commands

from models.tournament import FormationMode, RegistrationState, Tournament, TournamentPhase, TournamentSize
from storage.json_store import store
from config import get_emoji

if TYPE_CHECKING:
    from bot import TournamentBot


async def safe_send_message(interaction: discord.Interaction, content: str, ephemeral: bool = True) -> None:
    """Safely send a message, handling rate limits and expired interactions."""
    try:
        await interaction.response.send_message(content, ephemeral=ephemeral)
    except discord.NotFound:
        # Interaction expired (rate limit), try followup
        try:
            await interaction.followup.send(content, ephemeral=ephemeral)
        except:
            pass
    except Exception:
        pass

logger = logging.getLogger(__name__)

# Per-user locks на join/move: двойной клик не создаёт дубль записи —
# второй callback ждёт завершения первого и видит обновлённое состояние.
_join_locks: dict[tuple[int, int, int], asyncio.Lock] = {}


def _join_lock(guild_id: int, channel_id: int, user_id: int) -> asyncio.Lock:
    key = (int(guild_id), int(channel_id), int(user_id))
    lock = _join_locks.get(key)
    if lock is None:
        lock = _join_locks[key] = asyncio.Lock()
    return lock


async def _send_result(interaction: discord.Interaction, result) -> None:
    """respond() с тем же fail-soft поведением, что safe_send_message."""
    try:
        await respond(interaction, result)
    except Exception:
        logger.debug("result reply failed", exc_info=True)


def _deny(
    interaction: discord.Interaction,
    text: str,
    *,
    code: str = "denied",
    severity: str = "warning",
    ephemeral: bool = True,
):
    return error_result(
        UiError(code=code, text=text, severity=severity),
        ephemeral=ephemeral,
    )


def has_guild_tag(user: discord.Member) -> bool:
    """Check if user has the guild tag for our server (primary_guild check)."""
    return user.primary_guild and user.primary_guild.id == GUILD_ID


async def _delete_ephemeral_later(interaction: discord.Interaction, delay: float = 4.0) -> None:
    """Удалить ephemeral-ответ через указанное время."""
    await asyncio.sleep(delay)
    try:
        await interaction.delete_original_response()
    except discord.HTTPException:
        pass


async def _audit(
    interaction: discord.Interaction,
    tournament: Tournament,
    action: str,
    *,
    target_user_id: int | None = None,
    before=None,
    after=None,
    source: str = "tournament",
    dedup_key: str | None = None,
) -> None:
    """Записать событие аудита (не ломает сценарий при сбое)."""
    try:
        from services import tournament_audit_service as audit_svc
        await audit_svc.record_interaction(
            interaction,
            tournament_id=str(tournament.id),
            target_user_id=target_user_id,
            action=action,
            source=source,
            before=before,
            after=after,
            dedup_key=dedup_key,
        )
    except Exception as exc:
        logger.warning("audit record failed (%s): %s", action, exc)


class PlayerSelectView(discord.ui.View):
    """View с пагинацией для выбора игрока."""

    def __init__(self, players: list[tuple[str, str]], guild_id: int, channel_id: int, action: str, first_player: str = None):
        super().__init__(timeout=180)  # 3 minutes timeout instead of None
        # players: [(label, value)] — value это user_id (строкой)
        # или 'n:<имя>' для записей без Discord ID.
        self.players = sorted(players, key=lambda e: e[0].lower())
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.action = action  # "delete", "swap_first", or "swap_second"
        self.first_player = first_player  # For swap_second, the first selected player
        self.page = 1
        self.per_page = 16
        self.total_pages = (len(self.players) + self.per_page - 1) // self.per_page
        self.selected_callback = None  # Will be set by parent
        self.refresh_view()

    def set_callback(self, callback):
        """Set the callback for when a player is selected."""
        self.selected_callback = callback

    def get_current_players(self) -> list[str]:
        """Получить игроков для текущей страницы."""
        start = (self.page - 1) * self.per_page
        end = start + self.per_page
        return self.players[start:end]

    def refresh_view(self) -> None:
        """Обновить view с новыми кнопками и select menu."""
        self.clear_items()

        # Add select menu with current page players
        current_players = self.get_current_players()
        select = discord.ui.Select(
            placeholder=f"Выберите игрока ({self.page}/{self.total_pages})",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label=label[:100], value=value)
                for label, value in current_players
            ]
        )
        select.custom_id = f"player_select:{self.action}:{self.guild_id}:{self.channel_id}:{self.page}"

        # Set the callback to call the selected_callback with the chosen player
        async def select_callback(interaction: discord.Interaction):
            if self.selected_callback:
                await self.selected_callback(interaction, select.values[0])

        select.callback = select_callback
        self.add_item(select)

        # Add pagination buttons if needed
        if self.total_pages > 1:
            # Previous button
            prev_btn = discord.ui.Button(
                label="Назад",
                style=discord.ButtonStyle.primary,
                disabled=self.page == 1,
                custom_id=f"player_prev:{self.action}:{self.guild_id}:{self.channel_id}:{self.page}"
            )
            prev_btn.callback = self.prev_callback
            self.add_item(prev_btn)

            # Next button
            next_btn = discord.ui.Button(
                label="Вперёд",
                style=discord.ButtonStyle.primary,
                disabled=self.page == self.total_pages,
                custom_id=f"player_next:{self.action}:{self.guild_id}:{self.channel_id}:{self.page}"
            )
            next_btn.callback = self.next_callback
            self.add_item(next_btn)

    async def prev_callback(self, interaction: discord.Interaction) -> None:
        """Обработка кнопки предыдущей страницы."""
        if self.page > 1:
            self.page -= 1
            self.refresh_view()
            await interaction.response.edit_message(view=smart_view(interaction.message, self))

    async def next_callback(self, interaction: discord.Interaction) -> None:
        """Обработка кнопки следующей страницы."""
        if self.page < self.total_pages:
            self.page += 1
            self.refresh_view()
            await interaction.response.edit_message(view=smart_view(interaction.message, self))


class CircleSelectButton(discord.ui.Button):
    """Кнопка для выбора круга при добавлении игрока."""

    def __init__(self, guild_id: int, channel_id: int, circle: int, circle_name: str, count: int = 0, limit: int = 0):
        label = circle_name  # Убрали счётчики из label
        super().__init__(
            style=discord.ButtonStyle.primary,
            label=label,
            custom_id=f"circle_select:{guild_id}:{channel_id}:{circle}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.circle = circle
        self.circle_name = circle_name

    async def callback(self, interaction: discord.Interaction) -> None:
        """Выбор круга при добавлении игрока. Защита от double-click."""
        lock = _join_lock(self.guild_id, self.channel_id, interaction.user.id)
        if lock.locked():
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Запрос уже обрабатывается — подожди секунду.",
                    code="join_busy",
                    severity="info",
                ),
            )
            return
        async with lock:
            await self._callback_impl(interaction)

    async def _callback_impl(self, interaction: discord.Interaction) -> None:
        try:
            tournament = store.get(self.guild_id, self.channel_id)
            if not tournament or tournament.phase != TournamentPhase.SETUP:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Турнир не в фазе настройки.",
                        code="wrong_phase",
                    ),
                )
                return

            from services import vac_service
            try:
                vac = await vac_service.check_vac(self.guild_id, interaction.user.id)
            except vac_service.VacCheckUnavailable:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Проверка VAC временно недоступна — повтори через минуту.",
                        code="vac_unavailable",
                    ),
                )
                return
            if vac is not None:
                ts = int(vac["expires_at"].timestamp())
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        vac_service.vac_blocked_text(
                            ts, reason=vac.get("reason"), level=vac.get("level")
                        ),
                        code="vac_blocked",
                    ),
                )
                return

            # Check if registration is open
            if tournament.registration == RegistrationState.ISOLATED:
                # Isolated mode - nobody can join
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Турнир изолирован — подожди, пока организатор снядет ограничение.",
                        code="registration_isolated",
                    ),
                )
                return
            elif tournament.registration == RegistrationState.CLOSED:
                # Allow users with guild tag to join if circle has space
                if not has_guild_tag(interaction.user):
                    await _send_result(
                        interaction,
                        _deny(
                            interaction,
                            "Регистрация закрыта. Участники с тегом r!z3 могут входить в круги со свободными местами.",
                            code="registration_closed",
                        ),
                    )
                    return

                # Tag holders can only join circles with space
                if self.circle != 4:
                    circle_list = getattr(tournament, f"circle{self.circle}")
                    limit = tournament.circle_limit(self.circle)
                    if len(circle_list) >= limit:
                        await _send_result(
                            interaction,
                            _deny(
                                interaction,
                                "Этот круг заполнен. Участники с тегом r!z3 могут входить только в круги со свободными местами.",
                                code="circle_full",
                            ),
                        )
                        return

            # Check if circle is full (except circle4)
            circle_limit = tournament.circle_limit(self.circle)
            if self.circle != 4:
                circle_list = getattr(tournament, f"circle{self.circle}")
                if len(circle_list) >= circle_limit:
                    await _send_result(
                        interaction,
                        _deny(
                            interaction,
                            f"Круг {self.circle} уже заполнен (максимум {circle_limit} "
                            f"{plural(circle_limit, 'игрок', 'игрока', 'игроков')}).",
                            code="circle_full",
                        ),
                    )
                    return

            # Идентификация по Discord user_id — display_name может
            # повторяться у разных пользователей и меняться со временем.
            user_id = interaction.user.id
            user_name = interaction.user.display_name or interaction.user.name

            # Legacy-записи без user_id: если display_name совпадает
            # с уже сохранённым именем без привязанного ID — считаем
            # это тем же игроком и привязываем user_id.
            existing_name, location = _find_entry_by_uid(tournament, user_id)
            if existing_name is None:
                display_name = user_name.strip()
                if display_name in (
                    tournament.all_players | set(tournament.players_pool)
                ) and tournament.player_user_ids.get(display_name, 0) <= 0:
                    existing_name = display_name
                    tournament.player_user_ids[display_name] = user_id

            # Check if user already in tournament - if so, move them to new circle
            was_moved = False
            if existing_name is not None:
                if location == self.circle:
                    await _send_result(
                        interaction,
                        error_result(
                            UiError(
                                code="already_in_circle",
                                text="Ты уже в этом круге.",
                                severity="info",
                            ),
                            ephemeral=True,
                        ),
                    )
                    return
                # Remove from old location by user_id
                tournament.remove_player_uid(user_id)
                was_moved = True

            # Уникальное отображаемое имя: при совпадении display_name
            # у разных пользователей добавляется числовой суффикс.
            player_name = _unique_player_name(tournament, user_name, user_id)

            # Add player with user_id
            success = tournament.add_player_to_circle(self.circle, player_name, user_id, store)
            if not success:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Ты уже участвуешь в другом активном турнире.",
                        code="other_tournament",
                    ),
                )
                return

            store.set(tournament)

            from services import tournament_audit_service as _audit_svc
            await _audit(
                interaction, tournament,
                _audit_svc.A.PLAYER_MOVE if was_moved
                else _audit_svc.A.PLAYER_JOIN,
                target_user_id=user_id,
                after={"circle": self.circle},
            )

            bot: TournamentBot = interaction.client  # type: ignore[assignment]
            updated = await bot.update_tournament_message(interaction.guild, tournament)
            if updated is False:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Ты добавлен, но не удалось обновить карточку турнира. Сообщи организатору.",
                        code="card_update_failed",
                    ),
                )
                return

            circle_list = getattr(tournament, f"circle{self.circle}")
            circle_limit = tournament.circle_limit(self.circle)
            fill_line = (
                f"В круге: **{len(circle_list)}**/{circle_limit}"
                if circle_limit != float("inf")
                else f"В круге: **{len(circle_list)}**"
            )
            title = (
                f"Ты в {circle_names[self.circle]}!"
                if not was_moved
                else f"Ты перемещён в {circle_names[self.circle]}!"
            )
            await _send_result(
                interaction,
                render_result(
                    title=title,
                    body=[fill_line],
                    kind="success",
                    ephemeral=True,
                ),
            )
        except Exception as e:
            logger.error(f"Error in CircleSelectButton callback: {e}", exc_info=True)
            await _send_result(
                interaction,
                error_result(
                    UiError(
                        code="join_failed",
                        text="Не удалось подтвердить участие. Проверь карточку турнира и повтори, если не записался.",
                        retryable=True,
                    ),
                    ephemeral=True,
                ),
            )


class JoinPoolButton(discord.ui.Button):
    """Кнопка для входа в players_pool в режиме RANDOM."""

    def __init__(self, guild_id: int, channel_id: int, current: int, limit: int):
        label = f"Войти ({current}/{limit})"
        super().__init__(
            style=discord.ButtonStyle.primary,
            label=label,
            custom_id=f"join_pool:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.current = current
        self.limit = limit

    async def callback(self, interaction: discord.Interaction) -> None:
        """Вход в players_pool (RANDOM). Защита от double-click."""
        lock = _join_lock(self.guild_id, self.channel_id, interaction.user.id)
        if lock.locked():
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Запрос уже обрабатывается — подожди секунду.",
                    code="join_busy",
                    severity="info",
                ),
            )
            return
        async with lock:
            await self._callback_impl(interaction)

    async def _callback_impl(self, interaction: discord.Interaction) -> None:
        try:
            tournament = store.get(self.guild_id, self.channel_id)
            if not tournament or tournament.phase != TournamentPhase.SETUP:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Турнир не в фазе настройки.",
                        code="wrong_phase",
                    ),
                )
                return

            from services import vac_service
            try:
                vac = await vac_service.check_vac(self.guild_id, interaction.user.id)
            except vac_service.VacCheckUnavailable:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Проверка VAC временно недоступна — повтори через минуту.",
                        code="vac_unavailable",
                    ),
                )
                return
            if vac is not None:
                ts = int(vac["expires_at"].timestamp())
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        vac_service.vac_blocked_text(
                            ts, reason=vac.get("reason"), level=vac.get("level")
                        ),
                        code="vac_blocked",
                    ),
                )
                return

            # Check if registration is open
            if tournament.registration == RegistrationState.ISOLATED:
                # Isolated mode - nobody can join
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Турнир изолирован — подожди, пока организатор снядет ограничение.",
                        code="registration_isolated",
                    ),
                )
                return
            elif tournament.registration == RegistrationState.CLOSED:
                # Allow users with guild tag to join if pool has space
                if not has_guild_tag(interaction.user):
                    await _send_result(
                        interaction,
                        _deny(
                            interaction,
                            "Регистрация закрыта. Участники с тегом r!z3 могут входить, если есть свободные места.",
                            code="registration_closed",
                        ),
                    )
                    return

            # Check if pool is full
            pool_size = int(tournament.size.value)
            if len(tournament.players_pool) >= pool_size:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        f"Турнир заполнен (максимум {pool_size} "
                        f"{plural(pool_size, 'игрок', 'игрока', 'игроков')}).",
                        code="tournament_full",
                    ),
                )
                return

            # Идентификация по Discord user_id (см. CircleSelectButton).
            user_id = interaction.user.id
            user_name = interaction.user.display_name or interaction.user.name

            existing_name, _loc = _find_entry_by_uid(tournament, user_id)
            if existing_name is None:
                display_name = user_name.strip()
                if display_name in (
                    tournament.all_players | set(tournament.players_pool)
                ) and tournament.player_user_ids.get(display_name, 0) <= 0:
                    existing_name = display_name
                    tournament.player_user_ids[display_name] = user_id

            if existing_name is not None:
                await _send_result(
                    interaction,
                    error_result(
                        UiError(
                            code="already_registered",
                            text="Ты уже участвуешь в этом турнире.",
                            severity="info",
                        ),
                        ephemeral=True,
                    ),
                )
                return

            # Check if user is active in another regular tournament
            all_tournaments = store.get_by_guild(self.guild_id)
            for other_tournament in all_tournaments:
                if other_tournament.id != tournament.id:
                    if other_tournament.is_player_active(user_id):
                        await _send_result(
                            interaction,
                            _deny(
                                interaction,
                                "Ты уже участвуешь в другом активном турнире.",
                                code="other_tournament",
                            ),
                        )
                        return

            # Уникальное отображаемое имя при совпадении display_name.
            player_name = _unique_player_name(tournament, user_name, user_id)

            # Add player to pool
            tournament.players_pool.append(player_name)
            tournament.player_user_ids[player_name] = user_id

            # Start auto-timer if this is first player
            was_first = len(tournament.players_pool) == 1

            store.set(tournament)

            from services import tournament_audit_service as _audit_svc
            await _audit(
                interaction, tournament, _audit_svc.A.PLAYER_JOIN,
                target_user_id=user_id,
                after={"pool": len(tournament.players_pool)},
            )

            # Update message using bot from interaction
            bot = interaction.client
            updated = await bot.update_tournament_message(interaction.guild, tournament)
            if updated is False:
                await _send_result(
                    interaction,
                    _deny(
                        interaction,
                        "Ты добавлен, но не удалось обновить карточку турнира. Сообщи организатору.",
                        code="card_update_failed",
                    ),
                )
                return

            # Send response
            await _send_result(
                interaction,
                render_result(
                    title="Ты в турнире!",
                    body=[
                        "Ты добавлен в список участников.",
                        f"Участников: **{len(tournament.players_pool)}**/{pool_size}",
                    ],
                    kind="success",
                    ephemeral=True,
                ),
            )
        except Exception as e:
            logger.error(f"Error in JoinPoolButton callback: {e}", exc_info=True)
            await _send_result(
                interaction,
                error_result(
                    UiError(
                        code="join_failed",
                        text="Не удалось подтвердить участие. Проверь карточку турнира и повтори, если не записался.",
                        retryable=True,
                    ),
                    ephemeral=True,
                ),
            )


circle_names = {
    1: "Круг 1",
    2: "Круг 2",
    3: "Круг 3",
    4: "Круг 4",
}


# ---------------------------------------------------------------------------
# Идентификация игроков по Discord user_id
#
# Модель турнира хранит отображаемые имена в кругах, а user_id — в
# player_user_ids. Все org-операции (добавить/удалить/обменять/
# переместить) оперируют токеном=user_id, чтобы одинаковые
# display_name разных пользователей не смешивались.
# ---------------------------------------------------------------------------


def _name_for_uid(tournament: Tournament, user_id: int) -> str | None:
    """Отображаемое имя игрока по Discord user_id."""
    for name, uid in tournament.player_user_ids.items():
        if uid == user_id:
            return name
    return None


def _find_entry_by_uid(
    tournament: Tournament, user_id: int
) -> tuple[str | None, int | str | None]:
    """Запись игрока по user_id → (stored_name, location).

    location: 1-4 — номер круга, 'pool' — players_pool,
    None — имя есть в player_user_ids, но не найдено в кругах.
    Возвращает (None, None) если игрока нет в турнире.
    """
    name = _name_for_uid(tournament, user_id)
    if name is None:
        return None, None
    for circle in range(1, 5):
        if name in tournament.circle_list(circle):
            return name, circle
    if name in tournament.players_pool:
        return name, "pool"
    return name, None


def _unique_player_name(
    tournament: Tournament, base: str, user_id: int
) -> str:
    """Свободное отображаемое имя для user_id.

    Если display_name уже занят ДРУГИМ пользователем, добавляем
    короткий числовой суффикс — идентичность остаётся по user_id.
    """
    from utils.cosmetics import clean_tournament_nickname
    base = clean_tournament_nickname(base) or f"Игрок-{user_id % 10000:04d}"
    taken = tournament.all_players | set(tournament.players_pool)
    if base not in taken:
        return base
    if tournament.player_user_ids.get(base, 0) == user_id:
        return base
    tag = f"·{user_id % 10000:04d}"
    candidate = f"{base[:25].rstrip()} {tag}"
    n = 2
    while candidate in taken:
        candidate = f"{base[:max(1, 32-len(tag)-len(str(n))-2)].rstrip()} {tag}-{n}"
        n += 1
    return candidate


def _player_select_entries(tournament: Tournament) -> list[tuple[str, str]]:
    """(label, value) для PlayerSelectView.

    value = str(user_id) для записей с Discord ID, иначе 'n:<имя>'.
    """
    if tournament.formation_mode in (
        FormationMode.RANDOM, FormationMode.BALANCED_SR
    ):
        names = list(tournament.players_pool)
    else:
        names = list(tournament.all_players)
    entries = []
    for name in names:
        uid = tournament.player_user_ids.get(name, 0)
        value = str(uid) if uid and uid > 0 else f"n:{name}"
        entries.append((name, value))
    return entries


def _resolve_player_token(
    tournament: Tournament, token: str
) -> str | None:
    """value из PlayerSelectView → имя игрока в турнире."""
    if not token:
        return None
    if token.startswith("n:"):
        return token[2:]
    try:
        uid = int(token)
    except (TypeError, ValueError):
        return token
    return _name_for_uid(tournament, uid)


async def _resolve_discord_user(
    interaction: discord.Interaction, user_id: int
) -> tuple[str, str | None]:
    """Актуальный Discord-ник выбранного пользователя (без изменений)."""
    guild = interaction.guild
    member = guild.get_member(user_id) if guild is not None else None
    if member is None and guild is not None:
        try:
            member = await guild.fetch_member(user_id)
        except Exception:
            member = None
    if member is not None:
        try:
            avatar = str(member.display_avatar.url)
        except Exception:
            avatar = None
        return member.display_name, avatar

    resolved = (interaction.data.get("resolved") or {}).get("users") or {}
    payload = resolved.get(str(user_id)) or {}
    name = (
        payload.get("global_name")
        or payload.get("username")
        or str(user_id)
    )
    avatar_hash = payload.get("avatar")
    avatar = None
    if avatar_hash:
        ext = "gif" if avatar_hash.startswith("a_") else "png"
        avatar = (
            f"https://cdn.discordapp.com/avatars/"
            f"{user_id}/{avatar_hash}.{ext}"
        )
    return name, avatar


class AdminAddUserView(discord.ui.View):
    """Выбор пользователя Discord для добавления в круг (org only).

    После выбора показывается карточка с участником и кнопкой
    «Добавить»; если пользователь уже в другом круге этого турнира —
    предложение перемещения с подтверждением.
    """

    def __init__(self, guild_id: int, channel_id: int, circle: int):
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.circle = circle
        select = discord.ui.UserSelect(
            placeholder="Найдите пользователя",
            min_values=1,
            max_values=1,
            custom_id=(
                f"admin_add_user:{guild_id}:{channel_id}:{circle}"
            ),
        )

        async def _cb(interaction: discord.Interaction, _s=select):
            await self._on_pick(interaction, _s)

        select.callback = _cb
        self.add_item(select)

    def _tournament(self):
        return store.get(self.guild_id, self.channel_id)

    async def _on_pick(
        self, interaction: discord.Interaction, select: discord.ui.UserSelect
    ) -> None:
        from utils.permissions import can_manage_channel_tournament

        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis(
                    "Только организаторы (роль 'org') могут "
                    "добавлять игроков."
                ),
                ephemeral=True,
            )
            return

        tournament = self._tournament()
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            await interaction.response.send_message(
                replace_emojis("Турнир не в фазе настройки."),
                ephemeral=True,
            )
            return

        # UserSelect.values — объекты discord.User/Member,
        # а не строковые ID.
        values = list(getattr(select, "values", None) or [])
        if not values:
            await interaction.response.send_message(
                replace_emojis("Пользователь не выбран."),
                ephemeral=True,
            )
            return
        selected = values[0]
        user_id = getattr(selected, "id", None)
        if user_id is None:
            try:
                user_id = int(selected)
            except (TypeError, ValueError):
                user_id = None
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            user_id = 0
        if user_id <= 0:
            await interaction.response.send_message(
                replace_emojis("Некорректный выбор пользователя."),
                ephemeral=True,
            )
            return

        display_name, _avatar_url = await _resolve_discord_user(
            interaction, user_id
        )
        display_name = (display_name or "").strip() or str(user_id)

        existing_name, location = _find_entry_by_uid(tournament, user_id)
        if existing_name is not None:
            if location == self.circle:
                text = (
                    f"**{existing_name}** уже находится в "
                    f"{circle_names[self.circle]}."
                )
                view = None
            elif isinstance(location, int):
                text = (
                    f"**{existing_name}** уже состоит в "
                    f"{circle_names[location]}.\n"
                    f"Переместить в {circle_names[self.circle]}?"
                )
                view = _AdminMoveConfirmView(
                    self.guild_id, self.channel_id, self.circle,
                    user_id, display_name, location,
                )
            else:
                text = f"**{existing_name}** уже участвует в турнире."
                view = None
            await interaction.response.edit_message(
                view=compose(text=text, view=view)
            )
            return

        confirm = _AdminAddConfirmView(
            self.guild_id, self.channel_id, self.circle,
            user_id, display_name,
        )
        await interaction.response.edit_message(
            view=compose(
                text=(
                    f"**{display_name}**\n"
                    f"Добавить в {circle_names[self.circle]}?"
                ),
                view=confirm,
            )
        )


class _AdminAddConfirmView(discord.ui.View):
    """Подтверждение добавления выбранного пользователя в круг."""

    def __init__(
        self, guild_id: int, channel_id: int, circle: int,
        user_id: int, display_name: str,
    ):
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.circle = circle
        self.user_id = user_id
        self.display_name = display_name

        add_btn = discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="Добавить",
            custom_id=(
                f"admin_add_ok:{guild_id}:{channel_id}:{circle}:{user_id}"
            ),
        )
        add_btn.callback = self._on_add
        self.add_item(add_btn)

        cancel_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Отмена",
            custom_id=f"admin_add_cancel:{guild_id}:{channel_id}",
        )
        cancel_btn.callback = self._on_cancel
        self.add_item(cancel_btn)

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=compose(text="Добавление отменено.")
        )

    async def _on_add(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament

        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis(
                    "Только организаторы (роль 'org') могут "
                    "добавлять игроков."
                ),
                ephemeral=True,
            )
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            await interaction.response.edit_message(
                view=compose(
                    text=replace_emojis("Турнир не в фазе настройки.")
                )
            )
            return

        # Повторная регистрация — перепроверяем на свежих данных
        existing_name, location = _find_entry_by_uid(
            tournament, self.user_id
        )
        if existing_name is not None:
            where = (
                circle_names.get(location, "турнире")
                if isinstance(location, int)
                else "турнире"
            )
            await interaction.response.edit_message(
                view=compose(
                    text=f"**{existing_name}** уже участвует ({where})."
                )
            )
            return

        # VAC
        from services import vac_service
        try:
            vac = await vac_service.check_vac(self.guild_id, self.user_id)
        except vac_service.VacCheckUnavailable:
            await interaction.response.edit_message(
                view=compose(
                    text="Проверка VAC временно недоступна — повторите через минуту."
                )
            )
            return
        if vac is not None:
            await interaction.response.edit_message(
                view=compose(
                    text=vac_service.vac_blocked_text(
                        int(vac["expires_at"].timestamp()),
                        reason=vac.get("reason"),
                        level=vac.get("level"),
                    )
                )
            )
            return

        # Другой активный турнир
        for other in store.get_by_guild(self.guild_id):
            if other.id == tournament.id:
                continue
            if other.is_player_active(self.user_id):
                await interaction.response.edit_message(
                    view=compose(
                        text=replace_emojis(
                            "Этот пользователь уже участвует "
                            "в другом активном турнире."
                        )
                    )
                )
                return

        # Лимит круга (circle_limit сам возвращает inf для
        # неограниченных кругов)
        circle_list = tournament.circle_list(self.circle)
        limit = tournament.circle_limit(self.circle)
        if limit != float("inf") and len(circle_list) >= limit:
            await interaction.response.edit_message(
                view=compose(
                    text=(
                        f"{circle_names[self.circle]} уже "
                        f"заполнен (максимум {limit})."
                    )
                )
            )
            return

        player_name = _unique_player_name(
            tournament, self.display_name, self.user_id
        )
        success = tournament.add_player_to_circle(
            self.circle, player_name, self.user_id, store
        )
        if not success:
            await interaction.response.edit_message(
                view=compose(
                    text=replace_emojis(
                        "Не удалось добавить игрока. Возможно, "
                        "он уже участвует в другом активном турнире."
                    )
                )
            )
            return

        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.PLAYER_ADD,
            target_user_id=self.user_id,
            after={"player": player_name, "circle": self.circle},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        await interaction.response.edit_message(
            view=compose(
                text=(
                    f"**{player_name}** добавлен в "
                    f"{circle_names[self.circle]}."
                )
            )
        )


class _AdminMoveConfirmView(discord.ui.View):
    """Подтверждение перемещения игрока между кругами одного турнира."""

    def __init__(
        self, guild_id: int, channel_id: int, target_circle: int,
        user_id: int, display_name: str, from_circle: int,
    ):
        super().__init__(timeout=180)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.target_circle = target_circle
        self.user_id = user_id
        self.display_name = display_name
        self.from_circle = from_circle

        move_btn = discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Переместить",
            custom_id=(
                f"admin_move_ok:{guild_id}:{channel_id}:"
                f"{target_circle}:{user_id}"
            ),
        )
        move_btn.callback = self._on_move
        self.add_item(move_btn)

        cancel_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Отмена",
            custom_id=f"admin_move_cancel:{guild_id}:{channel_id}",
        )
        cancel_btn.callback = self._on_cancel
        self.add_item(cancel_btn)

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=compose(text="Перемещение отменено.")
        )

    async def _on_move(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament

        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            await interaction.response.send_message(
                replace_emojis(
                    "Только организаторы (роль 'org') могут "
                    "перемещать игроков."
                ),
                ephemeral=True,
            )
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            await interaction.response.edit_message(
                view=compose(
                    text=replace_emojis("Турнир не в фазе настройки.")
                )
            )
            return

        player_name, location = _find_entry_by_uid(
            tournament, self.user_id
        )
        if player_name is None or not isinstance(location, int):
            await interaction.response.edit_message(
                view=compose(
                    text=replace_emojis(
                        "Игрок больше не найден в турнире."
                    )
                )
            )
            return
        if location == self.target_circle:
            await interaction.response.edit_message(
                view=compose(
                    text=(
                        f"**{player_name}** уже находится в "
                        f"{circle_names[self.target_circle]}."
                    )
                )
            )
            return

        # Лимит целевого круга
        target_list = tournament.circle_list(self.target_circle)
        limit = tournament.circle_limit(self.target_circle)
        if limit != float("inf") and len(target_list) >= limit:
            await interaction.response.edit_message(
                view=compose(
                    text=(
                        f"{circle_names[self.target_circle]} "
                        f"уже заполнен (максимум {limit})."
                    )
                )
            )
            return

        # Перемещение по свежим данным: убрать из текущего круга,
        # добавить в целевой. Идентичность — по user_id.
        source_list = tournament.circle_list(location)
        if player_name in source_list:
            source_list.remove(player_name)
            tournament.set_circle_list(location, source_list)
        if player_name in tournament.captains:
            tournament.captains.remove(player_name)

        target_list = tournament.circle_list(self.target_circle)
        target_list.append(player_name)
        tournament.set_circle_list(self.target_circle, target_list)

        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.PLAYER_MOVE,
            target_user_id=self.user_id,
            before={"player": player_name, "from": location},
            after={"to": self.target_circle},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        await interaction.response.edit_message(
            view=compose(
                text=(
                    f"**{player_name}** перемещён: "
                    f"{circle_names[location]} "
                    f"{circle_names[self.target_circle]}."
                )
            )
        )


class ExitButton(discord.ui.Button):
    """Кнопка для выхода из турнира."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.danger,
            label="Выйти",
            custom_id=f"exit:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        """Выход из турнира. Тот же per-user lock, что и у join —
        join+exit не должны гоняться между собой."""
        lock = _join_lock(self.guild_id, self.channel_id, interaction.user.id)
        if lock.locked():
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Запрос уже обрабатывается — подожди секунду.",
                    code="join_busy",
                    severity="info",
                ),
            )
            return
        async with lock:
            await self._callback_impl(interaction)

    async def _callback_impl(self, interaction: discord.Interaction) -> None:
        import logging
        logger = logging.getLogger(__name__)

        tournament = store.get(interaction.guild_id, interaction.channel_id)
        if not tournament:
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Турнир не найден.",
                    code="tournament_not_found",
                    severity="info",
                ),
            )
            return

        if tournament.phase != TournamentPhase.SETUP:
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Турнир не в фазе настройки.",
                    code="wrong_phase",
                ),
            )
            return

        user_id = interaction.user.id
        # Отображаемое имя нужно только для логов/аудита — идентичность
        # определяется по Discord user_id, display_name может меняться.
        user_name = tournament.player_name_for_uid(user_id) or interaction.user.display_name

        logger.info(f"ExitButton: user '{user_name}' (id={user_id}) attempting to exit tournament {tournament.id} in channel {interaction.channel_id}")

        # Legacy-запись без user_id с совпадающим display_name —
        # привязываем ID, чтобы выход работал и для старых турниров.
        if user_name == interaction.user.display_name and user_id not in tournament.player_user_ids.values():
            display_name = interaction.user.display_name.strip()
            if display_name in (
                tournament.all_players | set(tournament.players_pool)
            ) and tournament.player_user_ids.get(display_name, 0) <= 0:
                tournament.player_user_ids[display_name] = user_id
                user_name = display_name

        # Remove player by user_id (circles + players_pool).
        if not tournament.remove_player_uid(user_id):
            await _send_result(
                interaction,
                error_result(
                    UiError(
                        code="not_registered",
                        text="Ты не участвуешь в этом турнире.",
                        severity="info",
                    ),
                    ephemeral=True,
                ),
            )
            return

        logger.info(f"ExitButton: user '{user_name}' (id={user_id}) successfully removed from tournament {tournament.id}")

        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.PLAYER_EXIT,
            target_user_id=user_id,
            before={"player": user_name},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        updated = await bot.update_tournament_message(interaction.guild, tournament)
        if updated is False:
            await _send_result(
                interaction,
                _deny(
                    interaction,
                    "Ты вышел, но не удалось обновить карточку турнира. Сообщи организатору.",
                    code="card_update_failed",
                ),
            )
            return

        await _send_result(
            interaction,
            render_result(
                title="Выход подтверждён",
                body=["Ты вышел из турнира."],
                kind="success",
                ephemeral=True,
            ),
        )
        asyncio.create_task(_delete_ephemeral_later(interaction))


class DeletePlayerButton(discord.ui.Button):
    """Кнопка для удаления игрока из турнира (только для org)."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.danger,
            label="Удалить",
            custom_id=f"delete_player:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут удалять игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(interaction.guild_id, interaction.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Get list of all players
        if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
            players = list(tournament.players_pool)
        else:
            players = list(tournament.all_players)

        # Debug logging
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"DeletePlayerButton: formation_mode={tournament.formation_mode.value}, players_count={len(players)}, players={players}")

        if not players:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет зарегистрированных игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Create select menu with pagination (value = Discord user_id)
        view = PlayerSelectView(
            _player_select_entries(tournament),
            self.guild_id, self.channel_id, "delete",
        )

        # Define the callback for player selection
        async def delete_callback(interaction: discord.Interaction, token: str):
            await interaction.response.defer()

            # Reload tournament from store to get fresh data
            tournament = store.get(self.guild_id, self.channel_id)
            if not tournament:
                try:
                    await interaction.followup.send(
                        replace_emojis("Турнир не найден."),
                        ephemeral=True
                    )
                except discord.NotFound:
                    pass
                return

            player_name = _resolve_player_token(tournament, token)
            if player_name is None:
                try:
                    await interaction.followup.send(
                        replace_emojis("Игрок не найден."),
                        ephemeral=True
                    )
                except discord.NotFound:
                    pass
                return
            removed_uid = tournament.player_user_ids.get(player_name)

            if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
                if player_name not in tournament.players_pool:
                    try:
                        await interaction.followup.send(
                            f"Игрок `{player_name}` не найден.",
                            ephemeral=True
                        )
                    except discord.NotFound:
                        pass
                    return
                tournament.players_pool.remove(player_name)
                if player_name in tournament.player_user_ids:
                    del tournament.player_user_ids[player_name]
            else:
                if not tournament.remove_player(player_name):
                    try:
                        await interaction.followup.send(
                            f"Игрок `{player_name}` не найден.",
                            ephemeral=True
                        )
                    except discord.NotFound:
                        pass
                    return

            store.set(tournament)

            from services import tournament_audit_service as _audit_svc
            await _audit(
                interaction, tournament, _audit_svc.A.PLAYER_REMOVE,
                target_user_id=removed_uid,
                before={"player": player_name},
            )

            bot: TournamentBot = interaction.client  # type: ignore[assignment]
            await bot.update_tournament_message(interaction.guild, tournament)

        view.set_callback(delete_callback)

        try:
            await interaction.response.send_message(
                view=compose(text="Выберите игрока для удаления:", view=view),
                ephemeral=True
            )
        except discord.InteractionResponded:
            pass


class SwapPlayersButton(discord.ui.Button):
    """Кнопка для обмена местами игроков в турнире (только для org)."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Поменять",
            custom_id=f"swap_players:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут менять местами игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(interaction.guild_id, interaction.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Get list of all players
        if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
            players = list(tournament.players_pool)
        else:
            players = list(tournament.all_players)

        # Debug logging
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"DeletePlayerButton: formation_mode={tournament.formation_mode.value}, players_count={len(players)}, players={players}")

        if not players:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет зарегистрированных игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Create select menu for first player (value = Discord user_id)
        entries = _player_select_entries(tournament)
        view = PlayerSelectView(entries, self.guild_id, self.channel_id, "swap_first")

        # Define the callback for first player selection
        async def swap_first_callback(interaction: discord.Interaction, token1: str):
            # Create second select menu (excluding first player)
            remaining_players = [e for e in entries if e[1] != token1]
            view2 = PlayerSelectView(remaining_players, self.guild_id, self.channel_id, "swap_second", token1)

            # Define the callback for second player selection
            async def swap_second_callback(interaction: discord.Interaction, token2: str):
                await interaction.response.defer()

                # Reload tournament from store to get fresh data
                tournament = store.get(self.guild_id, self.channel_id)
                if not tournament:
                    await interaction.followup.send(
                        replace_emojis("Турнир не найден."),
                        ephemeral=True
                    )
                    return

                # Resolve tokens → stored names по Discord user_id
                first_player = _resolve_player_token(tournament, token1)
                second_player = _resolve_player_token(tournament, token2)
                if not first_player or not second_player:
                    await interaction.followup.send(
                        replace_emojis("Не удалось найти позиции обоих игроков."),
                        ephemeral=True
                    )
                    return

                # Swap the players — каждый занимает ровно один круг,
                # меняем имена местами по позициям (работает и при
                # нахождении в одном круге).
                pos1 = pos2 = None
                for circle in range(1, 5):
                    circle_list = getattr(tournament, f"circle{circle}")
                    if first_player in circle_list:
                        pos1 = (circle, circle_list.index(first_player))
                    if second_player in circle_list:
                        pos2 = (circle, circle_list.index(second_player))

                if not pos1 or not pos2:
                    await interaction.followup.send(
                        replace_emojis("Не удалось найти позиции обоих игроков."),
                        ephemeral=True
                    )
                    return

                (c1, i1), (c2, i2) = pos1, pos2
                list1 = getattr(tournament, f"circle{c1}")
                list2 = getattr(tournament, f"circle{c2}")
                list1[i1], list2[i2] = second_player, first_player

                # Save
                store.set(tournament)

                from services import tournament_audit_service as _audit_svc
                uid1 = tournament.player_user_ids.get(first_player)
                uid2 = tournament.player_user_ids.get(second_player)
                await _audit(
                    interaction, tournament, _audit_svc.A.PLAYER_SWAP,
                    target_user_id=uid1 or uid2,
                    after={
                        "players": [first_player, second_player],
                        "positions": [f"{c1}:{i1}", f"{c2}:{i2}"],
                    },
                )

                # Update message
                bot: TournamentBot = interaction.client  # type: ignore[assignment]
                await bot.update_tournament_message(interaction.guild, tournament)

            view2.set_callback(swap_second_callback)

            first_name = (
                _resolve_player_token(tournament, token1) or token1
            )
            try:
                await interaction.response.send_message(
                    view=compose(text=f"Выберите игрока для обмена с `{first_name}`:", view=view2),
                    ephemeral=True
                )
            except discord.InteractionResponded:
                pass

        view.set_callback(swap_first_callback)

        try:
            await interaction.response.send_message(
                view=compose(text="Выберите первого игрока для обмена:", view=view),
                ephemeral=True
            )
        except discord.InteractionResponded:
            pass


class MovePlayerButton(discord.ui.Button):
    """Кнопка для перемещения игрока в другой круг (только для org)."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Переместить",
            custom_id=f"move_player:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут перемещать игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(interaction.guild_id, interaction.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Get list of all players
        if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
            players = list(tournament.players_pool)
        else:
            players = list(tournament.all_players)

        # Debug logging
        import logging
        logger = logging.getLogger(__name__)
        logger.info(f"DeletePlayerButton: formation_mode={tournament.formation_mode.value}, players_count={len(players)}, players={players}")

        if not players:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет зарегистрированных игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Create select menu for player (value = Discord user_id)
        entries = _player_select_entries(tournament)
        view = PlayerSelectView(entries, self.guild_id, self.channel_id, "move")

        # Define the callback for player selection
        async def move_callback(interaction: discord.Interaction, token: str):
            selected_player = _resolve_player_token(tournament, token)
            if selected_player is None:
                try:
                    await interaction.response.send_message(
                        replace_emojis("Игрок не найден."),
                        ephemeral=True
                    )
                except discord.NotFound:
                    pass
                return

            # Create circle select menu
            circle_options = [
                discord.SelectOption(label="Круг 1", value="circle1"),
                discord.SelectOption(label="Круг 2", value="circle2"),
                discord.SelectOption(label="Круг 3", value="circle3"),
                discord.SelectOption(label="Круг 4", value="circle4"),
            ]
            
            circle_select = discord.ui.Select(
                placeholder="Выберите круг для перемещения",
                options=circle_options,
                custom_id="circle_select"
            )
            
            view2 = discord.ui.View()
            view2.add_item(circle_select)
            
            async def circle_callback(interaction: discord.Interaction):
                # Повторная авторизация внутри ephemeral-выбора:
                # права могли быть отозваны после показа панели (F-08).
                from utils.permissions import (
                    can_manage_channel_tournament)
                if not can_manage_channel_tournament(
                        interaction.user, interaction.guild,
                        self.channel_id):
                    try:
                        await interaction.response.send_message(
                            replace_emojis(
                                "Это действие доступно только "
                                "организаторам."),
                            ephemeral=True)
                    except discord.NotFound:
                        pass
                    return
                target_circle = circle_select.values[0]
                
                await interaction.response.defer()
                
                # Reload tournament from store to get fresh data
                tournament = store.get(self.guild_id, self.channel_id)
                if not tournament:
                    await interaction.followup.send(
                        replace_emojis("Турнир не найден."),
                        ephemeral=True
                    )
                    return
                
                # Remove player from current location (including captains/circle1)
                from_circle = None
                for circle in range(1, 5):
                    circle_list = getattr(tournament, f"circle{circle}")
                    if selected_player in circle_list:
                        circle_list.remove(selected_player)
                        from_circle = f"Круг {circle}"
                        break
                
                if selected_player in tournament.captains:
                    tournament.captains.remove(selected_player)
                    from_circle = "Капитаны"
                
                # Add to target circle
                circle_list = getattr(tournament, target_circle)
                circle_list.append(selected_player)

                # Save
                store.set(tournament)

                from services import tournament_audit_service as _audit_svc
                await _audit(
                    interaction, tournament, _audit_svc.A.PLAYER_MOVE,
                    target_user_id=tournament.player_user_ids.get(
                        selected_player),
                    before={"player": selected_player, "from": from_circle},
                    after={"to": target_circle},
                )

                # Update message
                bot: TournamentBot = interaction.client  # type: ignore[assignment]
                await bot.update_tournament_message(interaction.guild, tournament)

            circle_select.callback = circle_callback

            try:
                await interaction.response.send_message(
                    view=compose(text=f"Выберите круг для перемещения игрока `{selected_player}`:", view=view2),
                    ephemeral=True
                )
            except discord.InteractionResponded:
                pass

        view.set_callback(move_callback)

        try:
            await interaction.response.send_message(
                view=compose(text="Выберите игрока для перемещения:", view=view),
                ephemeral=True
            )
        except discord.InteractionResponded:
            pass


class AdminAddButton(discord.ui.Button):
    """Кнопка для админа добавления игрока в конкретный круг."""

    def __init__(self, guild_id: int, channel_id: int, circle: int, circle_name: str):
        label = f"+ {circle_name}"
        super().__init__(
            style=discord.ButtonStyle.success,
            label=label,
            custom_id=f"admin_add:{guild_id}:{channel_id}:{circle}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.circle = circle

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут добавлять игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Ephemeral CV2-карточка с UserSelect — без ручного ввода ника
        view = AdminAddUserView(self.guild_id, self.channel_id, self.circle)
        try:
            await interaction.response.send_message(
                view=compose(
                    text=(
                        "### Добавить участника\n"
                        "-# Выберите пользователя Discord."
                    ),
                    view=view,
                ),
                ephemeral=True,
            )
        except discord.NotFound:
            pass


class AutoDistributeButton(discord.ui.Button):
    """Кнопка для автоматического распределения по ELO."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Распределить по ELO",
            custom_id=f"auto_distribute:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут распределять игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        if tournament.formation_mode != FormationMode.ELO:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир создан не в режиме ELO. Используйте /tournament create с параметром formation=elo."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Check if we have enough players
        total_players = len(tournament.all_players)
        required_players = int(tournament.size.value)
        if total_players < required_players:
            try:
                await interaction.response.send_message(
                    f"Недостаточно игроков для распределения. Нужно {required_players}, есть {total_players}.",
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Distribute by ELO
        await tournament.distribute_by_elo(self.guild_id)
        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.AUTO_DISTRIBUTE,
            after={"mode": "elo"},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        try:
            await interaction.response.send_message(
                replace_emojis("Игроки распределены по кругам на основе ELO!"),
                ephemeral=True
            )
        except discord.NotFound:
            pass


class AutoDistributeAvgButton(discord.ui.Button):
    """Кнопка для автоматического распределения по Skill Rating."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Распределить по Skill Rating",
            custom_id=f"auto_distribute_avg:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут распределять игроков."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир не в фазе настройки."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        if tournament.formation_mode != FormationMode.SKILL:
            try:
                await interaction.response.send_message(
                    replace_emojis("Турнир создан не в режиме Skill. Используйте /tournament create с параметром formation=skill."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Check if we have enough players
        total_players = len(tournament.all_players)
        required_players = int(tournament.size.value)
        
        if total_players < required_players:
            try:
                await interaction.response.send_message(
                    f"Недостаточно игроков для распределения. Нужно {required_players}, есть {total_players}.",
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Distribute by Skill Rating
        await tournament.distribute_by_skill_rating(self.guild_id)
        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.AUTO_DISTRIBUTE,
            after={"mode": "skill"},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        try:
            await interaction.response.send_message(
                replace_emojis("Игроки распределены по кругам на основе Skill Rating!"),
                ephemeral=True
            )
        except discord.NotFound:
            pass


class StartTournamentButton(discord.ui.Button):
    """Кнопка для запуска турнира."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.primary,
            label="Начать турнир",
            custom_id=f"start_tournament:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут запускать турнир."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Сначала создайте турнир командой `/tournament`."),
                    ephemeral=True,
                )
            except discord.NotFound:
                pass
            return

        if tournament.phase != TournamentPhase.SETUP:
            try:
                await interaction.response.send_message(
                    f"Турнир не в фазе настройки. Текущая фаза: {tournament.phase.value}",
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # VAC: исключить заблокированных до проверки готовности
        from services import vac_service
        try:
            vac_ids = await vac_service.vac_active_ids(
                self.guild_id, tournament.player_user_ids.values()
            )
        except vac_service.VacCheckUnavailable:
            try:
                await interaction.response.send_message(
                    "Проверка VAC временно недоступна — старт отложен, "
                    "повторите через минуту.",
                    ephemeral=True,
                )
            except discord.NotFound:
                pass
            return
        if vac_ids:
            removed_names = []
            for name, uid in list(tournament.player_user_ids.items()):
                if uid in vac_ids:
                    tournament.remove_player(name)
                    if name in tournament.players_pool:
                        tournament.players_pool.remove(name)
                        tournament.player_user_ids.pop(name, None)
                    removed_names.append(name)
            if removed_names:
                store.set(tournament)
                await interaction.response.send_message(
                    f"Перед стартом исключены игроки с активным VAC: "
                    + ", ".join(removed_names)
                    + ". Нажмите «Старт» ещё раз.",
                    ephemeral=True,
                )
                bot = interaction.client
                await bot.update_tournament_message(interaction.guild, tournament)
                return

        # Check if tournament is ready to start based on formation mode
        if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
            # RANDOM mode: check if players_pool has enough players
            required_players = int(tournament.size.value)
            current_players = len(tournament.players_pool)
            if current_players < required_players:
                try:
                    await interaction.response.send_message(
                        f"Недостаточно игроков. Нужно {required_players}, есть {current_players}.",
                        ephemeral=True
                    )
                except discord.NotFound:
                    pass
                return
        else:
            # ELO/SKILL modes: check circles
            if not tournament.is_setup_complete:
                captain_count = tournament.captain_count
                try:
                    await interaction.response.send_message(
                        f"Турнир заполнен не полностью. Нужно {captain_count} игрока в Капитан, минимум {captain_count} игрока в круге 2, минимум {captain_count} игрока в круге 3 и минимум {captain_count} игрока в круге 4.",
                        ephemeral=True
                    )
                except discord.NotFound:
                    pass
                return

        # r!z3 CLASSIC: без голосований за правила — только
        # Kazakhstan. Сразу формируем команды и запускаем турнир.
        await launch_tournament_formation(
            interaction.guild, interaction.channel, tournament,
            interaction.client, interaction=interaction,
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.TOURNAMENT_START,
            after={
                "formation": tournament.formation_mode.value,
                "phase": tournament.phase.value,
            },
        )
        if tournament.formation_mode == FormationMode.DRAFT:
            await _audit(
                interaction, tournament, _audit_svc.A.DRAFT_START,
                after={"phase": tournament.phase.value},
            )

        launch_text = (
            "Турнир запущен! Команды сбалансированы по Skill Rating."
            if tournament.formation_mode == FormationMode.BALANCED_SR
            else (
                "Турнир запущен! Игроки распределены случайно."
                if tournament.formation_mode == FormationMode.RANDOM
                else "Турнир запущен!"
            )
        )
        try:
            await interaction.response.send_message(
                replace_emojis(launch_text),
                ephemeral=True,
            )
        except discord.NotFound:
            pass


async def launch_tournament_formation(
    guild: discord.Guild,
    channel: discord.TextChannel,
    tournament: "Tournament",
    bot: "TournamentBot",
    interaction: discord.Interaction | None = None,
) -> None:
    """Сформировать команды и запустить турнир после голосования.

    Вызывается кнопкой «Старт» в фазе SETUP.
    (или восстановлением после рестарта). Повторный запуск
    защищён проверкой фазы RULES_VOTING на стороне сервиса.
    """
    # Handle automatic formation modes (random / balanced-sr): команды
    # строятся сразу, драфт пропускается
    if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
        if tournament.formation_mode == FormationMode.BALANCED_SR:
            error = await tournament.distribute_balanced_sr(tournament.guild_id)
            if error:
                try:
                    await channel.send(error)
                except Exception:
                    pass
                return
        else:
            # Random mode: distribute randomly and skip draft
            tournament.distribute_randomly()
        store.set(tournament)

        # Initialize betting odds for matches
        from storage.bet_store import bet_store
        from utils.embeds import get_team_avg_skill

        if tournament.size == TournamentSize.EIGHT:
            # Final match
            match_id = f"{tournament.id}_final_0"
            team_a_data = tournament.teams[0] if 0 < len(tournament.teams) else {}
            team_b_data = tournament.teams[1] if 1 < len(tournament.teams) else {}
            avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
            avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
            captain_a = team_a_data.get("captain", f"П1")
            captain_b = team_b_data.get("captain", f"П2")
            name_a = tournament.team_names.get(0, captain_a)
            name_b = tournament.team_names.get(1, captain_b)
            await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)
        elif tournament.size == TournamentSize.SIXTEEN:
            # Semifinals + final
            for i, (team_a, team_b) in enumerate(tournament.semifinal_matches):
                match_id = f"{tournament.id}_semifinal_{i}"
                team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
                team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
                avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
                avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
                captain_a = team_a_data.get("captain", f"П{team_a + 1}")
                captain_b = team_b_data.get("captain", f"П{team_b + 1}")
                name_a = tournament.team_names.get(team_a, captain_a)
                name_b = tournament.team_names.get(team_b, captain_b)
                await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)
        elif tournament.size == TournamentSize.THIRTY_TWO:
            # Qualifiers
            for i, (team_a, team_b) in enumerate(tournament.qualifier_matches):
                match_id = f"{tournament.id}_qualifier_{i}"
                team_a_data = tournament.teams[team_a] if team_a < len(tournament.teams) else {}
                team_b_data = tournament.teams[team_b] if team_b < len(tournament.teams) else {}
                avg_skill_a = await get_team_avg_skill(team_a_data, tournament)
                avg_skill_b = await get_team_avg_skill(team_b_data, tournament)
                captain_a = team_a_data.get("captain", f"П{team_a + 1}")
                captain_b = team_b_data.get("captain", f"П{team_b + 1}")
                name_a = tournament.team_names.get(team_a, captain_a)
                name_b = tournament.team_names.get(team_b, captain_b)
                await bet_store.initialize_match_odds_db(match_id, name_a, name_b, avg_skill_a, avg_skill_b)

        if bot is not None:
            await bot.update_tournament_message(guild, tournament)

        # Публичных сообщений в канал нет — статус виден
        # в обновлённой карточке турнира.
    else:
        # ELO/SKILL modes: shuffle circles and start draft
        tournament.shuffle_circles()
        tournament.start_draft()
        store.set(tournament)

        if bot is not None:
            await bot.update_tournament_message(guild, tournament)

        # Send first draft message with captain ping
        first_picker_pos = tournament.current_picker_position()
        if first_picker_pos is not None:
            first_captain_name = tournament.captains[tournament.captain_order[first_picker_pos]]
            first_captain_id = tournament.player_user_ids.get(first_captain_name, 0)
            if first_captain_id > 0:
                draft_message = await channel.send(f" <@{first_captain_id}> - ваша очередь выбирать!")
            else:
                draft_message = await channel.send(f" {first_captain_name} - ваша очередь выбирать!")
            tournament.draft_message_id = draft_message.id
            store.set(tournament)


class ToggleRegistrationButton(discord.ui.Button):
    """Кнопка для переключения регистрации (открыть/закрыть)."""

    def __init__(self, guild_id: int, channel_id: int, is_open: bool):
        self.is_open = is_open
        label = "Закрыть набор" if is_open else "Открыть набор"
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label=label,
            custom_id=f"toggle_registration:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут менять регистрацию."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Переключить состояние
        old_state = tournament.registration
        new_state = RegistrationState.CLOSED if tournament.registration == RegistrationState.OPEN else RegistrationState.OPEN
        tournament.registration = new_state
        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.REGISTRATION_TOGGLE,
            before={"registration": old_state.value},
            after={"registration": new_state.value},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        # Update the org menu with new button state
        new_view = OrgMenuView(tournament)
        action = "закрыта" if new_state == RegistrationState.CLOSED else "открыта"
        try:
            await interaction.response.edit_message( view=compose(text=_org_menu_text(tournament), view=new_view)
            )
        except discord.NotFound:
            pass


class ToggleIsolationButton(discord.ui.Button):
    """Кнопка для переключения изоляции (Включить S/Отключить S)."""

    def __init__(self, guild_id: int, channel_id: int, is_isolated: bool):
        self.is_isolated = is_isolated
        label = "Отключить S" if is_isolated else "Включить S"
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label=label,
            custom_id=f"toggle_isolation:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут менять изоляцию."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        if self.is_isolated:
            # Отключить изоляцию - вернуть предыдущее состояние
            new_state = RegistrationState.OPEN
        else:
            # Включить изоляцию - закрыть для всех
            new_state = RegistrationState.ISOLATED

        old_state = tournament.registration
        tournament.registration = new_state
        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.REGISTRATION_TOGGLE,
            before={"registration": old_state.value},
            after={"registration": new_state.value, "isolation": True},
        )

        bot: TournamentBot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)

        # Update the org menu with new button state
        new_view = OrgMenuView(tournament)
        action = "отключена" if new_state == RegistrationState.OPEN else "включена"
        try:
            await interaction.response.edit_message( view=compose(text=_org_menu_text(tournament), view=new_view)
            )
        except discord.NotFound:
            pass


class SetupView(discord.ui.View):
    """View с кнопками выбора круга для добавления игроков."""

    def __init__(self, tournament: Tournament):
        super().__init__(timeout=None)
        self.tournament = tournament
        self.registration_state = tournament.registration

        # Show different buttons based on formation mode
        if tournament.formation_mode in (FormationMode.RANDOM, FormationMode.BALANCED_SR):
            # RANDOM mode: single join button with counter
            current = len(tournament.players_pool)
            limit = int(tournament.size.value)
            join_button = JoinPoolButton(tournament.guild_id, tournament.channel_id, current, limit)
            self.add_item(join_button)
        else:
            # ELO/SKILL modes: circle buttons
            circle_counts = tournament.get_circle_counts()

            # Always show all 4 circles with the same buttons
            # The button logic will handle open vs closed registration
            for circle in range(1, 5):
                count = circle_counts[circle]
                limit = tournament.circle_limit(circle) if circle != 4 else 0
                button = CircleSelectButton(tournament.guild_id, tournament.channel_id, circle, circle_names[circle], count, limit)
                self.add_item(button)

        # Add org menu button
        org_menu_button = OrgMenuButton(tournament.guild_id, tournament.channel_id)
        self.add_item(org_menu_button)

        # Add exit button
        exit_button = ExitButton(tournament.guild_id, tournament.channel_id)
        self.add_item(exit_button)


class OrgMenuButton(discord.ui.Button):
    """Кнопка для открытия организаторского меню."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Орг Меню",
            custom_id=f"org_menu:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament

        # Проверка прав на турнир этого канала (включает владельца бота)
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    "Только владелец бота или организатор могут открывать орг меню.",
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(interaction.guild_id, interaction.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Create org menu view
        view = OrgMenuView(tournament)

        try:
            await interaction.response.send_message(
                view=compose(text=_org_menu_text(tournament), view=view),
                ephemeral=True
            )
        except discord.InteractionResponded:
            pass


def _org_menu_text(tournament: Tournament) -> str:
    """Сводка карточки 'УПРАВЛЕНИЕ ТУРНИРОМ'."""
    size = int(tournament.size.value)
    if tournament.formation_mode in (
        FormationMode.ELO, FormationMode.SKILL, FormationMode.DRAFT
    ):
        total = sum(
            len(getattr(tournament, f"circle{i}", []))
            for i in range(1, 5)
        )
    else:
        total = len(tournament.players_pool)
    reg = {
        RegistrationState.OPEN: "набор открыт",
        RegistrationState.CLOSED: "набор закрыт",
        RegistrationState.ISOLATED: "изолирован",
    }.get(tournament.registration, str(tournament.registration))
    mode = getattr(tournament.formation_mode, "value",
                   str(tournament.formation_mode))
    return (
        "### УПРАВЛЕНИЕ ТУРНИРОМ\n"
        f"- Размер: **{size}** участников\n"
        f"- Участники: **{total}/{size}**\n"
        f"- Режим: **{mode}**\n"
        f"- Набор: {reg}"
    )


class OrgBackButton(discord.ui.Button):
    """Кнопка 'Назад' — вернуть основную карточку орг-меню."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Назад",
            custom_id=f"org_back:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return
        try:
            await interaction.response.edit_message(
                view=compose(text=_org_menu_text(tournament),
                             view=OrgMenuView(tournament)))
        except discord.NotFound:
            pass


class _OrgSubPanel(discord.ui.View):
    """Организаторская подпанель: контекстные действия + 'Назад'."""

    def __init__(self, tournament: Tournament, *buttons):
        super().__init__(timeout=None)
        self.tournament = tournament
        for b in buttons:
            self.add_item(b)
        self.add_item(OrgBackButton(
            tournament.guild_id, tournament.channel_id))


class OrgPlayersPanel(_OrgSubPanel):
    """Управление участниками: удалить / обменять / переместить / добавить."""

    def __init__(self, tournament: Tournament):
        gid, cid = tournament.guild_id, tournament.channel_id
        buttons = [
            DeletePlayerButton(gid, cid),
            SwapPlayersButton(gid, cid),
            MovePlayerButton(gid, cid),
        ]
        if tournament.formation_mode in (
            FormationMode.ELO, FormationMode.SKILL, FormationMode.DRAFT
        ):
            for circle in range(1, 5):
                buttons.append(AdminAddButton(
                    gid, cid, circle, circle_names[circle]))
        super().__init__(tournament, *buttons)


class OrgSettingsPanel(_OrgSubPanel):
    """Настройки регистрации: набор, изоляция, лимиты кругов."""

    def __init__(self, tournament: Tournament):
        gid, cid = tournament.guild_id, tournament.channel_id
        buttons = []
        if tournament.registration != RegistrationState.ISOLATED:
            buttons.append(ToggleRegistrationButton(
                gid, cid, tournament.registration == RegistrationState.OPEN))
        buttons.append(ToggleIsolationButton(
            gid, cid, tournament.registration == RegistrationState.ISOLATED))
        buttons.append(LimitButton(gid, cid))
        super().__init__(tournament, *buttons)


class OrgAutoPanel(_OrgSubPanel):
    """Автораспределение по ELO/SKILL."""

    def __init__(self, tournament: Tournament):
        gid, cid = tournament.guild_id, tournament.channel_id
        if tournament.formation_mode == FormationMode.ELO:
            button = AutoDistributeButton(gid, cid)
        else:
            button = AutoDistributeAvgButton(gid, cid)
        super().__init__(tournament, button)


class OrgNotifyPanel(_OrgSubPanel):
    """Уведомление о турнире."""

    def __init__(self, tournament: Tournament):
        super().__init__(
            tournament, NotifyButton(
                tournament.guild_id, tournament.channel_id,
                tournament.id))


class OrgActionSelect(discord.ui.Select):
    """Select 'Выберите действие' — вход в контекстные подпанели."""

    def __init__(self, guild_id: int, channel_id: int,
                 formation_mode):
        options = [
            discord.SelectOption(
                label="Управление игроками",
                value="players",
                description="Удалить, обменять, переместить, добавить"),
        ]
        if formation_mode in (FormationMode.ELO, FormationMode.SKILL):
            options.append(discord.SelectOption(
                label="Автораспределение",
                value="auto",
                description="Распределить участников автоматически"))
        options += [
            discord.SelectOption(
                label="Настройки регистрации",
                value="settings",
                description="Набор, изоляция, лимиты кругов"),
            discord.SelectOption(
                label="Уведомление",
                value="notify",
                description="Отправить анонс турнира"),
            discord.SelectOption(
                label="Журнал",
                value="audit",
                description="Журнал действий турнира"),
        ]
        super().__init__(
            placeholder="Выберите действие",
            options=options,
            custom_id=f"org_action:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_tournament

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return

        # Права проверяются на сервере при каждом выборе —
        # отозванный доступ прекращается без перезапуска бота.
        if not can_manage_tournament(
            interaction.user, interaction.guild, tournament
        ):
            try:
                await interaction.response.send_message(
                    replace_emojis("У вас нет прав управлять этим турниром."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return

        value = self.values[0] if self.values else ""
        if value == "audit":
            from views.tournament_audit_view import open_audit_panel
            await open_audit_panel(
                interaction,
                tournament_id=str(tournament.id),
                tournament_label=f"Турнир `{tournament.id}`",
            )
            return
        panel_cls = {
            "players": OrgPlayersPanel,
            "settings": OrgSettingsPanel,
            "notify": OrgNotifyPanel,
        }.get(value)
        if value == "auto" and tournament.formation_mode in (
            FormationMode.ELO, FormationMode.SKILL
        ):
            panel_cls = OrgAutoPanel
        if panel_cls is None:
            try:
                await interaction.response.send_message(
                    replace_emojis("Действие недоступно в текущем режиме."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return

        titles = {
            "players": "Управление игроками",
            "auto": "Автораспределение",
            "settings": "Настройки регистрации",
            "notify": "Уведомление",
        }
        panel = panel_cls(tournament)
        try:
            await interaction.response.edit_message(
                view=compose(text=f"### {titles[value]}", view=panel))
        except discord.NotFound:
            pass


class OrgMenuView(discord.ui.View):
    """Орг-меню: сводка турнира + Select действий + главные кнопки."""

    def __init__(self, tournament: Tournament):
        super().__init__(timeout=None)
        self.tournament = tournament
        gid, cid = tournament.guild_id, tournament.channel_id

        self.add_item(OrgActionSelect(gid, cid, tournament.formation_mode))

        # Главные действия остаются на основной карточке
        self.add_item(StartTournamentButton(gid, cid))
        if tournament.registration != RegistrationState.ISOLATED:
            self.add_item(ToggleRegistrationButton(
                gid, cid,
                tournament.registration == RegistrationState.OPEN))


def _notify_retry_after(exc: discord.HTTPException) -> float | None:
    """Извлечь Retry-After (сек) из HTTPException 429.

    Возвращает только конечное положительное значение —
    NaN/inf/мусор в заголовках не должен ломать cooldown."""
    import math

    def _ok(v) -> float | None:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) and f > 0 else None

    try:
        ra = _ok(getattr(exc, "retry_after", None))
        if ra is not None:
            return ra
    except Exception:  # noqa: BLE001
        pass
    try:
        headers = getattr(getattr(exc, "response", None), "headers", None)
        if headers:
            for name in ("Retry-After", "retry-after", "x-ratelimit-reset-after"):
                v = headers.get(name) if hasattr(headers, "get") else None
                ra = _ok(v)
                if ra is not None:
                    return ra
    except Exception:  # noqa: BLE001
        pass
    return None


async def _notify_ephemeral(interaction: discord.Interaction,
                            text: str) -> None:
    """Приватный ответ на клик «Уведомить» (до или после defer)."""
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(content=text)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.NotFound:
        pass
    except discord.HTTPException:
        try:
            await interaction.followup.send(text, ephemeral=True)
        except Exception:  # noqa: BLE001
            pass


class NotifyButton(discord.ui.Button):
    """Кнопка для отправки уведомления о турнире.

    custom_id привязан к tournament_id: панель, открытая для
    предыдущего турнира канала, не может отправить уведомление
    о новом. Кулдаун — единый на турнир (guild_id + tournament_id),
    60 секунд, хранится в notify_cooldown_store (DATA_DIR) и
    переживает перезапуск бота.
    """

    def __init__(self, guild_id: int, channel_id: int,
                 tournament_id: str):
        super().__init__(
            style=discord.ButtonStyle.success,
            label="Уведомить",
            custom_id=(
                f"notify:{guild_id}:{channel_id}:{tournament_id}"),
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.tournament_id = str(tournament_id)

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        from services.discord_cfg import channel_id as _dcfg_id
        from storage.notify_cooldown_store import notify_cooldown_store
        from config import NOTIFICATION_CHANNEL_ID, NOTIFICATION_ROLE_ID
        from datetime import datetime, timedelta

        # Guild binding: кнопка создана для конкретного сервера.
        guild = interaction.guild
        if guild is None or guild.id != self.guild_id:
            await _notify_ephemeral(
                interaction, "Кнопка недоступна на этом сервере.")
            return

        # Ранний ACK ДО любых потенциально блокирующих операций
        # (диск JSON-store, сеть) — иначе Discord показывает
        # «Приложение не отвечает» при API/диске >3с.
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
        except Exception:  # noqa: BLE001
            return

        # Проверка прав на турнир этого канала (включает владельца бота)
        if not can_manage_channel_tournament(interaction.user, guild, self.channel_id):
            await _notify_ephemeral(
                interaction,
                "Только владелец бота или организатор могут отправлять уведомления.")
            return

        # Актуальный tournament_id: store отдаёт ТЕКУЩИЙ турнир
        # канала — старая панель не должна уведомлять о новом.
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament or str(getattr(tournament, "id", "")) != self.tournament_id:
            await _notify_ephemeral(
                interaction,
                "Панель устарела — откройте орг-меню заново.")
            return

        if tournament.phase == TournamentPhase.COMPLETE:
            await _notify_ephemeral(
                interaction, "Турнир уже завершён.")
            return

        # Первое уведомление — не раньше 60 секунд после создания.
        now = datetime.now()
        created_at = datetime.fromisoformat(tournament.created_at) if tournament.created_at else now
        if now - created_at < timedelta(minutes=1):
            next_allowed = int((created_at + timedelta(minutes=1)).timestamp())
            await _notify_ephemeral(
                interaction,
                f"Подождите <t:{next_allowed}:R> после создания турнира перед отправкой уведомления.")
            return

        # Единый кулдаун на турнир + атомарное резервирование
        # права отправки (общий для всех организаторов/админов,
        # независим от экземпляра View, переживает рестарт).
        # Синхронная запись JSON — в поток, event loop не блокируем.
        # shield: при cancellation вызывающей задачи поток доводит
        # try_reserve до конца — иначе in-flight завис бы навсегда.
        reserve_task = asyncio.ensure_future(asyncio.to_thread(
            notify_cooldown_store.try_reserve,
            self.guild_id, self.tournament_id))
        try:
            status, next_ts = await asyncio.shield(reserve_task)
        except asyncio.CancelledError:
            # Дожидаемся завершения резерва в потоке и освобождаем
            # его: send ещё не начинался — подтверждённый релиз.
            try:
                r_status, _ = await reserve_task
            except Exception:  # noqa: BLE001
                r_status = "error"
            if r_status == "ok":
                try:
                    await asyncio.to_thread(
                        notify_cooldown_store.finish,
                        self.guild_id, self.tournament_id,
                        outcome="confirmed")
                except Exception:  # noqa: BLE001
                    pass
            raise
        if status == "sending":
            await _notify_ephemeral(
                interaction, "Уведомление уже отправляется.")
            return
        if status == "cooldown":
            await _notify_ephemeral(
                interaction,
                f"Следующее уведомление доступно <t:{int(next_ts)}:R>.")
            return
        if status == "error":
            # Fail-closed: резерв не сохранён — публичную отправку
            # не выполняем, cooldown integrity важнее доставки.
            logger.error(
                "NotifyButton: не удалось сохранить резерв "
                "gid=%s tid=%s — отправка отменена",
                self.guild_id, self.tournament_id)
            await _notify_ephemeral(
                interaction,
                "Не удалось подготовить отправку уведомления. "
                "Попробуйте позже.")
            return

        # Классификация исхода для finish():
        #   sent       — успех: cooldown = now + 60с;
        #   confirmed  — подтверждённый отказ API (4xx): релиз;
        #   rate_limited — Discord 429: cooldown = now + Retry-After;
        #   uncertain  — 5xx/timeout/network/прочее: cooldown 60с,
        #                автоповтора нет (возможный дубль).
        outcome = "uncertain"
        retry_after = 0.0
        reply_override = ""
        channel = role = None
        try:
            # Актуальная конфигурация Control Center (discord.*).
            notify_channel_id = _dcfg_id(
                self.guild_id, "discord.notification_channel_id",
                NOTIFICATION_CHANNEL_ID)
            notify_role_id = _dcfg_id(
                self.guild_id, "discord.notification_role_id",
                NOTIFICATION_ROLE_ID or 0)
            channel = guild.get_channel(notify_channel_id)

            role = guild.get_role(notify_role_id) if notify_role_id else None
            role_mention = role.mention if role else ""
            # Пинг — только настроенная роль уведомлений;
            # @everyone, @here и произвольные роли запрещены.
            allowed_mentions = discord.AllowedMentions(
                everyone=False, users=False, replied_user=False,
                roles=[role] if role is not None else [])

            if channel is None:
                # Канал уведомлений не настроен/не найден —
                # подтверждённая локальная ошибка, релиз резерва.
                outcome = "confirmed"
                reply_override = "Канал для уведомлений не найден."
            else:
                # Calculate missing players
                total_players = len(tournament.players_pool)
                total_needed = int(tournament.size.value)

                # For ELO/SKILL modes, count players in circles
                # instead of pool
                if tournament.formation_mode in [FormationMode.ELO, FormationMode.SKILL, FormationMode.DRAFT]:
                    total_players = 0
                    for circle_num in range(1, 5):
                        circle_data = getattr(tournament, f"circle{circle_num}", [])
                        total_players += len(circle_data)

                missing = total_needed - total_players

                description = f"**Тип:** {tournament.size.value} игроков / {tournament.formation_mode.value.upper()}\n"
                description += f"**Регистрация** <#{tournament.channel_id}>\n"
                description += f"**Зарегистрировано:** {total_players}/{total_needed}\n"

                if missing > 0:
                    description += f"**Не хватает:** {missing} игроков\n"

                # Add circle-specific info for ELO/SKILL modes
                if tournament.formation_mode in [FormationMode.ELO, FormationMode.SKILL, FormationMode.DRAFT]:
                    size_value = int(tournament.size.value)
                    circle_limits_map = {
                        8: {1: 2, 2: 2, 3: 2, 4: 2},
                        16: {1: 4, 2: 4, 3: 4, 4: 4},
                        32: {1: 8, 2: 8, 3: 8, 4: 8},
                    }
                    circle_limits = circle_limits_map.get(size_value, {1: 2, 2: 2, 3: 2, 4: 2})

                    circles_info = []
                    for circle_num in range(1, 5):
                        circle_data = getattr(tournament, f"circle{circle_num}", [])
                        circle_count = len(circle_data)
                        circle_limit = circle_limits.get(circle_num, 0)
                        circle_missing = circle_limit - circle_count
                        if circle_missing > 0:
                            circles_info.append(f"Круг {circle_num}: {circle_count}/{circle_limit} (нужно {circle_missing})")

                    if circles_info:
                        description += "\n**Игроки:**\n" + "\n".join(circles_info)

                embed = discord.Embed(
                    title="Турнир",
                    description=description,
                    color=discord.Color(design_colors.SIGNATURE)
                )

                try:
                    await channel.send(
                        view=compose(embed, text=role_mention),
                        allowed_mentions=allowed_mentions)
                    outcome = "sent"
                except discord.RateLimited as exc:
                    # RateLimited не наследует HTTPException —
                    # retry_after дан напрямую.
                    outcome = "rate_limited"
                    retry_after = float(
                        getattr(exc, "retry_after", 0.0) or 0.0)
                except discord.HTTPException as exc:
                    status = int(getattr(exc, "status", 0) or 0)
                    if status == 429:
                        outcome = "rate_limited"
                        retry_after = _notify_retry_after(exc) or 60.0
                    elif 500 <= status < 600:
                        # 5xx — результат неоднозначен: сообщение
                        # могло быть создано, кулдаун сохраняем.
                        outcome = "uncertain"
                        logger.warning(
                            "NotifyButton: Discord 5xx tid=%s: %s",
                            self.tournament_id, exc)
                    else:
                        # Подтверждённый отказ API (4xx и пр.) —
                        # сообщение НЕ создано, резерв освобождаем.
                        outcome = "confirmed"
                        logger.info(
                            "NotifyButton: send rejected tid=%s: %s",
                            self.tournament_id, exc)
                except (asyncio.TimeoutError, TimeoutError,
                        ConnectionError, OSError) as exc:
                    outcome = "uncertain"
                    logger.warning(
                        "NotifyButton: network error tid=%s: %s",
                        self.tournament_id, exc)
                except Exception as exc:  # noqa: BLE001
                    outcome = "uncertain"
                    logger.exception(
                        "NotifyButton: unexpected send error tid=%s",
                        self.tournament_id)
        finally:
            # In-flight снимается при ЛЮБОМ исходе после
            # резервирования (успех, ошибка, cancellation).
            until = await asyncio.to_thread(
                notify_cooldown_store.finish,
                self.guild_id, self.tournament_id,
                outcome=outcome, retry_after=retry_after)

        if reply_override:
            await _notify_ephemeral(interaction, reply_override)
        elif outcome == "rate_limited":
            await _notify_ephemeral(
                interaction,
                "Discord ограничил частоту — следующее уведомление "
                f"доступно <t:{int(until)}:R>.")
        elif outcome == "sent":
            await _notify_ephemeral(interaction, "Уведомление отправлено.")
        elif outcome == "confirmed":
            await _notify_ephemeral(
                interaction,
                "Не удалось отправить уведомление. Попробуйте позже.")
        else:
            await _notify_ephemeral(
                interaction,
                "Не удалось подтвердить отправку уведомления — "
                "повторная отправка заблокирована на 60 секунд.")


class LimitButton(discord.ui.Button):
    """Кнопка для настройки лимитов кругов."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Лимит",
            custom_id=f"limit:{guild_id}:{channel_id}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Только организаторы (роль 'org') могут менять лимиты."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return

        # Create limit settings view
        view = LimitSettingsView(tournament)
        await interaction.response.send_message(
            view=compose(text="Настройка лимитов кругов:", view=view),
            ephemeral=True
        )


class LimitSettingsView(discord.ui.View):
    """View для настройки лимитов кругов."""

    def __init__(self, tournament: Tournament):
        super().__init__(timeout=None)
        self.tournament = tournament

        # Add limit toggle buttons for circles 2, 3, 4
        for circle in [2, 3, 4]:
            is_enabled = tournament.circle_limits_enabled.get(circle, True)
            button = LimitToggleButton(tournament.guild_id, tournament.channel_id, circle, is_enabled)
            self.add_item(button)


class LimitToggleButton(discord.ui.Button):
    """Кнопка для переключения лимита конкретного круга."""

    def __init__(self, guild_id: int, channel_id: int, circle: int, is_enabled: bool):
        self.circle = circle
        self.is_enabled = is_enabled
        label = f"Круг {circle}: {'Вкл' if is_enabled else 'Выкл'}"
        style = discord.ButtonStyle.primary if is_enabled else discord.ButtonStyle.secondary
        super().__init__(
            style=style,
            label=label,
            custom_id=f"limit_toggle:{guild_id}:{channel_id}:{circle}",
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        # Guild binding: persistent custom_id не должен работать
        # в другой гильдии (F-08).
        if (getattr(interaction, "guild_id", None) is None
                or int(interaction.guild_id) != self.guild_id):
            try:
                await interaction.response.send_message(
                    replace_emojis("Эта панель принадлежит другому серверу."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            try:
                await interaction.response.send_message(
                    replace_emojis("Нет активного турнира."),
                    ephemeral=True
                )
            except discord.NotFound:
                pass
            return
        # Повторная авторизация: права могли быть отозваны после
        # публикации панели (F-08).
        from utils.permissions import can_manage_channel_tournament
        if not can_manage_channel_tournament(
                interaction.user, interaction.guild, self.channel_id):
            try:
                await interaction.response.send_message(
                    replace_emojis(
                        "Изменять лимиты могут только организаторы."),
                    ephemeral=True)
            except discord.NotFound:
                pass
            return

        # Toggle limit
        old_status = tournament.circle_limits_enabled.get(self.circle, True)
        new_status = not old_status
        tournament.circle_limits_enabled[self.circle] = new_status
        store.set(tournament)

        from services import tournament_audit_service as _audit_svc
        await _audit(
            interaction, tournament, _audit_svc.A.LIMIT_CHANGE,
            before={"circle": self.circle, "enabled": old_status},
            after={"circle": self.circle, "enabled": new_status},
        )

        # Update view with new button state
        new_view = LimitSettingsView(tournament)
        try:
            await interaction.response.edit_message( view=compose(text="Настройка лимитов кругов:", view=new_view)
            )
        except discord.NotFound:
            pass

        # Update tournament message
        from bot import TournamentBot
        bot = interaction.client  # type: ignore[assignment]
        await bot.update_tournament_message(interaction.guild, tournament)


def build_setup_view(tournament: Tournament) -> SetupView:
    """Создать View для фазы настройки."""
    if tournament.phase != TournamentPhase.SETUP:
        return None
    return SetupView(tournament)
