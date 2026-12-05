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
import secrets
import time as _time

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

# Quiescence-окно для чужого in-flight relocation: свежий
# relocation_id чужой операции не перехватывается; протухший —
# считается брошенным и может быть усыновлён.
_RELOCATION_STALE_S = 600.0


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
                                published: dict,
                                relocation_id: str
                                ) -> tuple[bool, int | None]:
        """CAS-перевести published-запись в state="relocated".

        Без этого confirm_publish новой карточки увидел бы СТАРУЮ
        published-запись и вернул 'duplicate' (наше сообщение
        удалилось бы как «дубль»). 'relocated' ≠ 'published' —
        split_items её игнорирует, callbacks уже отклоняются
        binding-проверкой.

        ``relocation_id`` — durable идентичность операции
        переноса: пишется в payload записи и фехтует все
        последующие restore/cleanup — чужая relocation-запись
        никогда не откатывается и не удаляется этой операцией.
        Возвращает (ok, new_kind_version)."""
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
                cur_rid = str(cur_payload.get("relocation_id") or "")
                if cur_rid == relocation_id:
                    # Crash между retire и publish ТОЙ ЖЕ
                    # операции: запись уже не authoritative —
                    # relocation продолжается идемпотентно.
                    return True, version
                age = _time.time() - float(
                    cur_payload.get("relocated_at") or 0)
                if cur_rid and age < _RELOCATION_STALE_S:
                    # Чужая in-flight relocation — не
                    # перехватываем.
                    return False, version
                # Брошенная/legacy relocated-запись (без rid или
                # старше quiescence): усыновляем под своим
                # relocation_id — запись не authoritative,
                # владение безопасно передать.
                payload = {**cur_payload,
                           "relocation_id": relocation_id,
                           "relocated_at": _time.time()}
                try:
                    new_version = await ui_bindings_store.upsert(
                        guild_id, admin_hub.PANEL_KIND, p_ch,
                        p_msg, payload=payload,
                        expected_version=version)
                    return True, new_version
                except BindingsConflictError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "admin_hub retire adopt failed: %s", exc)
                    return False, None
            if cur_state != "published":
                return False, version  # уже изменена другим
            payload = {**cur_payload, "state": "relocated",
                       "relocated_at": _time.time(),
                       "relocation_id": relocation_id}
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
                                 published: dict,
                                 relocation_id: str) -> str:
        """Откат relocate: вернуть записи state="published".

        Ownership fencing: запись восстанавливается ТОЛЬКО если
        она всё ещё state="relocated" И принадлежит ЭТОМУ
        relocation_id, И в bindings нет другой authoritative
        published-записи — иначе откат воскресил бы вторую
        authoritative карточку поверх уже committed binding'а
        (ambiguous publish / чужой издатель).

        Возвращает: "restored" | "published_exists" | "foreign" |
        "failed" | "unknown"."""
        from storage.ui_bindings_store import (
            BindingsConflictError, ui_bindings_store)
        pub = self._publisher()
        p_ch = int(published["channel_id"])
        p_msg = int(published["message_id"])
        orig_payload = dict(published.get("payload") or {})
        for k in ("state", "relocated_at", "relocation_id"):
            orig_payload.pop(k, None)
        for _ in range(3):
            snap = await pub.snapshot(guild_id)
            if snap is None:
                return "unknown"
            items, version = snap
            cur = next(
                (it for it in items
                 if int(it.get("message_id") or 0) == p_msg
                 and int(it.get("channel_id") or 0) == p_ch), None)
            if cur is None:
                return "foreign"  # запись уже снята другим
            cur_payload = dict(cur.get("payload") or {})
            # Восстанавливаем ТОЛЬКО если запись всё ещё в
            # 'relocated' И принадлежит этой операции — никогда
            # не перезаписываем состояние другого издателя.
            if cur_payload.get("state") != "relocated":
                return "foreign"
            if str(cur_payload.get("relocation_id") or "") \
                    != relocation_id:
                return "foreign"
            # Ни одной другой authoritative published-записи
            # быть не должно: новая карточка могла committed'нуться
            # ambiguous-путём — тогда старую НЕ воскрешаем.
            other_published = any(
                int(it.get("message_id") or 0) > 0
                and it is not cur
                and str((it.get("payload") or {})
                        .get("state", "published"))
                == "published"
                for it in items)
            if other_published:
                return "published_exists"
            try:
                await ui_bindings_store.upsert(
                    guild_id, admin_hub.PANEL_KIND, p_ch, p_msg,
                    payload=orig_payload, expected_version=version)
                return "restored"
            except BindingsConflictError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("admin_hub restore failed: %s", exc)
                return "failed"
        return "failed"

    async def _remove_binding_owned(self, guild_id: int,
                                    channel_id: int,
                                    message_id: int,
                                    relocation_id: str) -> bool:
        """Снять relocated-запись ТОЛЬКО если она принадлежит
        данному relocation_id — никогда не удаляем записи
        другой операции."""
        from storage.ui_bindings_store import (
            BindingsConflictError, ui_bindings_store)
        pub = self._publisher()
        for _ in range(3):
            snap = await pub.snapshot(guild_id)
            if snap is None:
                return False
            items, version = snap
            cur = next(
                (it for it in items
                 if int(it.get("message_id") or 0) == message_id
                 and int(it.get("channel_id") or 0) == channel_id),
                None)
            if cur is None:
                return True  # уже снята — желаемое состояние
            cur_payload = dict(cur.get("payload") or {})
            if cur_payload.get("state") != "relocated" \
                    or str(cur_payload.get("relocation_id") or "") \
                    != relocation_id:
                return False  # чужая/изменённая запись — не трогаем
            try:
                await ui_bindings_store.remove(
                    guild_id, admin_hub.PANEL_KIND, channel_id,
                    message_id, expected_version=version)
                return True
            except BindingsConflictError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "admin_hub owned binding remove: %s", exc)
                return False
        return False

    async def _cleanup_relocated(self, guild: discord.Guild,
                                 old_binding: dict,
                                 relocation_id: str) -> str:
        """После подтверждённой relocation: удалить старое
        сообщение и снять его binding — только если запись всё
        ещё принадлежит ЭТОМУ relocation_id. Возвращает суффикс
        для честного отчёта."""
        old_ch_id = int(old_binding["channel_id"])
        old_msg_id = int(old_binding["message_id"])
        removed = await self._remove_binding_owned(
            int(guild.id), old_ch_id, old_msg_id, relocation_id)
        if not removed:
            return ("ВНИМАНИЕ: запись старой карточки изменена "
                    "другим издателем — автоматическая очистка "
                    "отменена, проверьте вручную")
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
        if deleted:
            return "старая карточка удалена"
        return ("старая привязка снята; старое сообщение "
                "не удалось удалить — оно больше не "
                "авторитетно")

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
        # Durable идентичность relocation-операции: retire /
        # restore / cleanup фехтуются ей — чужая relocation
        # никогда не откатывается и не удаляется.
        relocation_id = secrets.token_hex(8)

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
                gid, published, relocation_id)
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
                    guild, published, relocation_id)
                await self._audit_pub(
                    interaction, "admin_hub.relocate",
                    "ok",
                    object_id=f"{p_msg}->{msg.id}")
                return (f"панель перемещена в этот канал "
                        f"(#{msg.id}); {suffix}")
            # Перенос не подтверждён. Сначала проверяем, не
            # committed'нулась ли новая карточка ambiguous-путём:
            # если authoritative published-binding уже есть,
            # старую НЕ воскрешаем — relocation фактически
            # завершён, чистим старое.
            rstatus = await self._restore_published(
                gid, published, relocation_id)
            if rstatus == "published_exists":
                suffix = await self._cleanup_relocated(
                    guild, published, relocation_id)
                await self._audit_pub(
                    interaction, "admin_hub.relocate",
                    "ambiguous_committed",
                    object_id=f"{p_msg}?->?")
                return ("карточка фактически опубликована в "
                        f"целевом канале ({outcome}); {suffix}")
            restored = rstatus == "restored"
            await self._audit_pub(
                interaction, "admin_hub.relocate_failed",
                f"{outcome}:restore={rstatus}")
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
