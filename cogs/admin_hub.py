"""Административный хаб Discord — SESSION 19 / SESSION 20.

``/admin hub`` — ephemeral меню разделов (tier-зависимое).
``/admin hub publish <channel>`` — публичная карточка-вход
(без sensitive-данных) с persistent select ``ahub:pick``.

Публикация использует shared publication protocol
(services/panel_publish.py, kind="admin_hub") поверх
ui_bindings_store: durable intent до send, nonce-fencing,
CAS-переходы, reconcile «unknown» доставки без blind retry.
Callbacks проверяют authoritative binding на каждое нажатие.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from cogs.groups import admin_group, bind_commands
from services import admin_hub
from utils.permissions import is_admin
from views.admin_hub_view import (
    AdminHubPersistentView,
    build_ephemeral_menu,
    build_hub_card,
)

logger = logging.getLogger(__name__)


class AdminHubCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, ["hub"])
        try:
            self.bot.add_view(AdminHubPersistentView())
        except Exception as exc:  # noqa: BLE001
            logger.warning("admin_hub persistent view register: %s", exc)

    @admin_group.command(
        name="hub",
        description="Панель администрирования (диагностика, read-only)",
    )
    @app_commands.describe(
        channel="Канал для публикации публичной карточки-входа "
                "(без параметра — ephemeral меню)",
    )
    @is_admin()
    async def hub(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if channel is None:
            await interaction.response.send_message(
                view=build_ephemeral_menu(), ephemeral=True)
            return

        # Публикация — admin-уровень (organizer не публикует).
        tier = admin_hub.resolve_tier(interaction.user, interaction.guild)
        if not admin_hub.tier_at_least(tier, admin_hub.TIER_ADMIN):
            await interaction.response.send_message(
                "Публикация панели доступна администраторам.",
                ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        result = await self._publish(interaction, interaction.guild,
                                     channel)
        await interaction.followup.send(result, ephemeral=True)

    # ------------------------------------------------------------------
    # Публикация — shared protocol (panel_publish + ui_bindings)
    # ------------------------------------------------------------------

    @staticmethod
    def _publisher():
        from services.panel_publish import PanelPublisher
        return PanelPublisher(admin_hub.PANEL_KIND)

    async def _audit_pub(self, interaction: discord.Interaction,
                         action: str, result: str,
                         object_id: str = "") -> None:
        """Best-effort аудит публикации. Никогда не бросает."""
        try:
            from storage import admin_config_store as store
            await store.insert_audit(
                guild_id=int(interaction.guild_id or 0),
                actor_id=int(interaction.user.id),
                action=action,
                object_type="admin_hub",
                object_id=object_id,
                new_value={"result": result},
            )
        except Exception:  # noqa: BLE001 — аудит не блокирует UX
            logger.debug("admin_hub publish audit failed",
                         exc_info=True)

    async def _remove_binding(self, guild_id: int, channel_id: int,
                              message_id: int) -> bool:
        """Снять published-запись (kind, channel, message) с CAS.

        Используется для stale-binding (NotFound) и для старой
        карточки после подтверждённой relocation."""
        from storage.ui_bindings_store import (
            BindingsConflictError, ui_bindings_store)
        pub = self._publisher()
        for _ in range(3):
            snap = await pub.snapshot(guild_id)
            if snap is None:
                return False
            _items, version = snap
            try:
                await ui_bindings_store.remove(
                    guild_id, admin_hub.PANEL_KIND,
                    channel_id, message_id,
                    expected_version=version)
                return True
            except BindingsConflictError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub binding remove: %s", exc)
                return False
        return False

    async def _retire_published(self, guild_id: int,
                                published: dict
                                ) -> tuple[bool, int | None]:
        """CAS-перевести published-запись в state="relocated".

        Без этого confirm_publish новой карточки увидел бы СТАРУЮ
        published-запись и вернул 'duplicate' (наше сообщение
        удалилось бы как «дубль»). 'relocated' ≠ 'published' —
        split_items её игнорирует, callbacks уже отклоняются
        binding-проверкой. Возвращает (ok, new_kind_version)."""
        import time as _time
        from storage.ui_bindings_store import (
            BindingsConflictError, ui_bindings_store)
        pub = self._publisher()
        p_ch = int(published["channel_id"])
        p_msg = int(published["message_id"])
        for _ in range(3):
            snap = await pub.snapshot(guild_id)
            if snap is None:
                return False, None
            items, version = snap
            cur = next(
                (it for it in items
                 if int(it.get("message_id") or 0) == p_msg
                 and int(it.get("channel_id") or 0) == p_ch), None)
            if cur is None:
                return False, None
            cur_payload = dict(cur.get("payload") or {})
            cur_state = cur_payload.get("state", "published")
            if cur_state == "relocated":
                # Crash между retire и publish предыдущей
                # попытки: запись уже не authoritative —
                # relocation можно продолжить идемпотентно.
                return True, version
            if cur_state != "published":
                return False, version  # уже изменена другим
            payload = {**cur_payload, "state": "relocated",
                       "relocated_at": _time.time()}
            try:
                new_version = await ui_bindings_store.upsert(
                    guild_id, admin_hub.PANEL_KIND, p_ch, p_msg,
                    payload=payload, expected_version=version)
                return True, new_version
            except BindingsConflictError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub retire failed: %s", exc)
                return False, None
        return False, None

    async def _restore_published(self, guild_id: int,
                                 published: dict) -> bool:
        """Откат relocate: вернуть записи state="published".

        Best-effort CAS — если запись уже изменена/удалена
        другим писателем, откат пропускаем (ей владеет кто-то
        ещё)."""
        from storage.ui_bindings_store import (
            BindingsConflictError, ui_bindings_store)
        pub = self._publisher()
        p_ch = int(published["channel_id"])
        p_msg = int(published["message_id"])
        orig_payload = dict(published.get("payload") or {})
        orig_payload.pop("state", None)
        orig_payload.pop("relocated_at", None)
        for _ in range(3):
            snap = await pub.snapshot(guild_id)
            if snap is None:
                return False
            items, version = snap
            cur = next(
                (it for it in items
                 if int(it.get("message_id") or 0) == p_msg
                 and int(it.get("channel_id") or 0) == p_ch), None)
            if cur is None:
                return False
            # Восстанавливаем ТОЛЬКО если запись всё ещё в
            # 'relocated' — никогда не перезаписываем состояние,
            # изменённое другим издателем.
            if (cur.get("payload") or {}).get("state") \
                    != "relocated":
                return False
            try:
                await ui_bindings_store.upsert(
                    guild_id, admin_hub.PANEL_KIND, p_ch, p_msg,
                    payload=orig_payload, expected_version=version)
                return True
            except BindingsConflictError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub restore failed: %s", exc)
                return False
        return False

    async def _cleanup_relocated(self, guild: discord.Guild,
                                 old_binding: dict) -> str:
        """После подтверждённой relocation: удалить старое
        сообщение и снять его binding. Возвращает суффикс
        для честного отчёта."""
        old_ch_id = int(old_binding["channel_id"])
        old_msg_id = int(old_binding["message_id"])
        deleted = False
        ch_state, ch = await self._publisher().resolve_channel(
            guild, old_ch_id)
        if ch_state == "ok" and ch is not None:
            try:
                old_msg = await ch.fetch_message(old_msg_id)
                await old_msg.delete()
                deleted = True
            except discord.NotFound:
                deleted = True  # уже удалено — желаемое состояние
            except Exception as exc:  # noqa: BLE001
                logger.info("admin_hub old card delete: %s", exc)
        removed = await self._remove_binding(
            int(guild.id), old_ch_id, old_msg_id)
        if deleted and removed:
            return "старая карточка удалена"
        if removed:
            return ("старая привязка снята; старое сообщение "
                    "не удалось удалить — оно больше не "
                    "авторитетно")
        return ("ВНИМАНИЕ: старая привязка не снята — проверьте "
                "карточки вручную")

    async def _publish_fresh(self, guild: discord.Guild,
                             channel: discord.TextChannel,
                             expected_version: int) -> tuple[Any, str]:
        """Одна intent-first попытка публикации в channel."""
        pub = self._publisher()
        return await pub.publish(
            guild, channel, self.bot,
            render=lambda nonce: build_hub_card(nonce=nonce),
            expected_version=expected_version,
            allowed_mentions=discord.AllowedMentions.none())

    async def _publish(
        self, interaction: discord.Interaction,
        guild: discord.Guild, channel: discord.TextChannel
    ) -> str:
        """Опубликовать/обновить/переместить публичную карточку.

        Контракт panel_publish: intent-first CAS → одна попытка
        send → confirm с nonce-fencing → reconcile при unknown.
        Обычный refresh правит существующее сообщение на месте;
        запрос в другой канал — явная authorized relocation
        (новая карточка публикуется первой, старая удаляется
        только после подтверждения) — молчаливого перемещения
        нет, отчёт правдивый."""
        from services.panel_publish import split_items

        gid = int(guild.id)
        target_ch = int(channel.id)
        pub = self._publisher()

        for _attempt in range(3):
            snap = await pub.snapshot(gid)
            if snap is None:
                await self._audit_pub(
                    interaction, "admin_hub.publish_failed",
                    "store_unavailable")
                return ("bindings store недоступен — "
                        "панель не изменена")
            items, version = snap
            published, intent = split_items(items)

            # Незавершённый intent — сначала authoritative
            # reconcile, новых send не инициируем.
            if intent is not None:
                status, payload = await pub.reconcile_intent(
                    guild, intent, self.bot,
                    expected_version=version, published=published)
                if status == "published":
                    continue  # re-read: binding подтверждён
                if status == "absent":
                    continue  # re-read: публикация разрешена
                if status == "conflict":
                    continue
                await self._audit_pub(
                    interaction, "admin_hub.publish_blocked",
                    str(status))
                if isinstance(payload, (int, float)) and payload > 0:
                    return ("предыдущая публикация ещё "
                            f"завершается (~{int(payload)}с) — "
                            "повторите позже")
                return ("состояние предыдущей публикации "
                        "неизвестно — повторите позже")

            if published is None:
                # Нет authoritative-карточки → свежая публикация.
                msg, outcome = await self._publish_fresh(
                    guild, channel, version)
                if outcome == "bound":
                    await self._audit_pub(
                        interaction, "admin_hub.publish",
                        "ok", object_id=str(msg.id))
                    return f"панель опубликована (#{msg.id})"
                if outcome == "duplicate":
                    await self._audit_pub(
                        interaction, "admin_hub.publish",
                        "duplicate", object_id=str(msg.id))
                    return ("обнаружена другая авторитетная "
                            "карточка — обновите её")
                await self._audit_pub(
                    interaction, "admin_hub.publish_failed",
                    outcome)
                return ("не удалось подтвердить публикацию — "
                        "повторите позже")

            p_ch = int(published["channel_id"])
            p_msg = int(published["message_id"])
            nonce = str(
                (published.get("payload") or {}).get("nonce") or "")

            if p_ch == target_ch:
                # Обычный refresh: правим существующее сообщение.
                msg, fstate = await pub.fetch_bound_message(
                    guild, published)
                if fstate == "unknown":
                    await self._audit_pub(
                        interaction, "admin_hub.refresh_failed",
                        "fetch_unknown")
                    return ("ошибка Discord API — "
                            "повторите позже")
                if msg is not None:
                    try:
                        await msg.edit(
                            view=build_hub_card(nonce=nonce),
                            allowed_mentions=discord
                            .AllowedMentions.none())
                    except discord.NotFound:
                        pass  # сообщение удалено → ниже publish
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "admin_hub edit failed: %s", exc)
                        await self._audit_pub(
                            interaction, "admin_hub.refresh_failed",
                            "edit_error")
                        return ("ошибка Discord API — "
                                "повторите позже")
                    else:
                        await self._audit_pub(
                            interaction, "admin_hub.refresh",
                            "ok", object_id=str(msg.id))
                        return f"панель обновлена (#{msg.id})"
                # fstate == not_found ИЛИ edit→NotFound:
                # доказанное отсутствие сообщения — снимаем
                # stale binding и публикуем заново.
                if await self._remove_binding(gid, p_ch, p_msg):
                    await self._audit_pub(
                        interaction, "admin_hub.refresh",
                        "stale_binding_removed",
                        object_id=str(p_msg))
                continue

            # Authorized relocation: целевой канал отличается
            # от привязанного. Сначала переводим старую запись
            # в 'relocated' (не authoritative), затем публикуем
            # НОВУЮ карточку (intent-first); только после 'bound'
            # убираем старую. При сбое — откат в 'published'.
            ok, new_version = await self._retire_published(
                gid, published)
            if not ok:
                await self._audit_pub(
                    interaction, "admin_hub.relocate_failed",
                    "retire_conflict")
                return ("не удалось подготовить перенос — "
                        "повторите позже")
            msg, outcome = await self._publish_fresh(
                guild, channel, new_version)
            if outcome == "bound":
                suffix = await self._cleanup_relocated(
                    guild, published)
                await self._audit_pub(
                    interaction, "admin_hub.relocate",
                    "ok",
                    object_id=f"{p_msg}->{msg.id}")
                return (f"панель перемещена в этот канал "
                        f"(#{msg.id}); {suffix}")
            # Перенос не подтверждён — возвращаем старой записи
            # authoritative-состояние (best-effort).
            restored = await self._restore_published(gid, published)
            await self._audit_pub(
                interaction, "admin_hub.relocate_failed",
                f"{outcome}:restored={restored}")
            if outcome == "duplicate":
                return ("обнаружена другая авторитетная "
                        "карточка — повторите позже")
            if restored:
                return ("не удалось опубликовать в целевом "
                        "канале — старая карточка сохранена, "
                        "повторите позже")
            return ("не удалось опубликовать в целевом канале "
                    "и старую привязку восстановить не удалось "
                    "— проверьте карточки вручную")

        await self._audit_pub(
            interaction, "admin_hub.publish_failed", "attempts")
        return "конфликт публикации — повторите позже"


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminHubCog(bot))
