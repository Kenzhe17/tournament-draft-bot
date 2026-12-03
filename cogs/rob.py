"""Модуль ограбления - /rob и /robgroup команды."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import discord
from utils.design import compose, text_card
from discord import app_commands
from discord.ext import commands

from storage.user_balance_store import user_balance_store
from storage.shop_store import inventory_store, shop_store
from storage.user_bank_store import user_bank_store
from models.shop_item import CosmeticRarity
from config import replace_emojis, get_emoji, BOT_OWNER_ID

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

# Cooldown storage for /rob: {guild_id: {user_id: datetime}}
_rob_cooldowns: dict[int, dict[int, datetime]] = {}

# Cooldown storage for /robgroup: {guild_id: {user_id: datetime}}
_robgroup_cooldowns: dict[int, dict[int, datetime]] = {}

# Group robbery lobbies: {message_id: {"leader_id": int, "victim_id": int, "members": set[int], "start_time": datetime}}
_robgroup_lobbies: dict[int, dict] = {}

# User locks for concurrent operations
_user_locks: dict[int, asyncio.Lock] = {}

def get_user_lock(user_id: int) -> asyncio.Lock:
    """Get or create a lock for a user."""
    if user_id not in _user_locks:
        _user_locks[user_id] = asyncio.Lock()
    return _user_locks[user_id]


class RobView(discord.ui.View):
    """View для интерфейса ограбления."""

    def __init__(self, guild_id: int, robber_id: int, victim_id: int, victim_name: str):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.robber_id = robber_id
        self.victim_id = victim_id
        self.victim_name = victim_name

    def build_embed(self, status: str = "Взлом замка...", success_chance: float = 0.5) -> discord.Embed:
        """Построить embed для ограбления."""
        chance_percent = int(success_chance * 100)
        embed = discord.Embed(
            title=f"**ОГРАБЛЕНИЕ** | `/rob`",
            description=(
                f" **Жертва:** <@{self.victim_id}>\n"
                f" **Грабитель:** <@{self.robber_id}>\n"
                f" **Шанс:** `{chance_percent}%` | **Лимит:** до `100%` баланса\n"
            ),
            color=0x2B2D31
        )
        return embed


class RobStartButton(discord.ui.Button):
    """Кнопка для начала ограбления."""

    def __init__(self, guild_id: int, robber_id: int, victim_id: int, victim_name: str, game_view: RobView):
        super().__init__(
            style=discord.ButtonStyle.primary,
            label="Совершить налёт",
            custom_id="rob_start"
        )
        self.guild_id = guild_id
        self.robber_id = robber_id
        self.victim_id = victim_id
        self.victim_name = victim_name
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        """Обработать нажатие кнопки начала ограбления."""
        # Проверка cooldown (пропускаем для владельца бота)
        now = datetime.now()
        if self.guild_id not in _rob_cooldowns:
            _rob_cooldowns[self.guild_id] = {}

        if self.robber_id != BOT_OWNER_ID:  # Нет cooldown для владельца
            if self.robber_id in _rob_cooldowns[self.guild_id]:
                last_rob = _rob_cooldowns[self.guild_id][self.robber_id]
                if now - last_rob < timedelta(hours=2):
                    remaining = timedelta(hours=2) - (now - last_rob)
                    hours, remainder = divmod(remaining.seconds, 3600)
                    minutes, _ = divmod(remainder, 60)
                    await interaction.response.send_message( view=text_card(f"Кулдаун! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                        ephemeral=True
                    )
                    await interaction.message.delete()
                    return

        # Получить балансы
        robber_balance = await user_balance_store.get_balance(self.guild_id, self.robber_id)
        victim_balance = await user_balance_store.get_balance(self.guild_id, self.victim_id)
        victim_bank = await user_bank_store.get_bank_balance(self.guild_id, self.victim_id)

        # Грабить можно только наличные (без денег в сейфе)
        victim_cash = victim_balance  # user_balance это наличные на руках

        if robber_balance <= 100:
            await interaction.response.send_message( view=text_card(f"У вас недостаточно {get_emoji('money')} для ограбления! Нужно минимум 100."),                ephemeral=True
            )
            await interaction.message.delete()
            return

        # Проверка инвентаря жертвы
        victim_inventory = inventory_store.get_player_inventory(self.guild_id, self.victim_id)
        
        # Определение доступной редкости по балансу грабителя
        available_rarities = []
        if robber_balance >= 200:
            available_rarities.append(CosmeticRarity.BASIC)
        if robber_balance >= 500:
            available_rarities.append(CosmeticRarity.PREMIUM)
        if robber_balance >= 1000:
            available_rarities.append(CosmeticRarity.ELITE)
        if robber_balance >= 2000:
            available_rarities.append(CosmeticRarity.SPECIAL)

        # Проверка наличия предметов нужной редкости
        stealable_items = []
        for cosmetic in victim_inventory:
            item = shop_store.get_item(cosmetic.item_id)
            if item and item.rarity in available_rarities:
                stealable_items.append(item)

        has_items = len(stealable_items) > 0
        
        # Базовый шанс кражи предмета 50%
        base_item_steal_chance = 0.5

        # Бонусы питомцев для отслеживания — инициализируем ДО
        # первого использования (иначе UnboundLocalError при
        # питомце «Охотник за вещами»).
        pet_bonuses = {
            "robber_success_bonus": 0,
            "robber_success_name": None,
            "robber_loot_bonus": 0,
            "robber_loot_name": None,
            "victim_defense_bonus": 0,
            "victim_defense_name": None,
            "victim_defense_saved": 0,
            "victim_item_protect_chance": 0,
            "victim_item_protect_name": None,
            "black_market_bonus": 0,
            "black_market_name": None,
            "item_steal_bonus": 0,
            "item_steal_name": None,
        }

        # Применить бонус Охотник за вещами (увеличивает шанс кражи предмета)
        try:
            from storage.pet_store import pet_store
            pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)
            
            if pet:
                energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")
                
                if energy_consumed:
                    from storage.pet_store import pet_catalog
                    pet_def = pet_catalog.get_pet(pet.pet_type.value)
                    
                    if pet_def:
                        ability = pet_def["abilities"][2]
                        if ability["name"] == "Охотник за вещами":
                            item_steal_bonus = ability.get("max_val", 0)
                            base_item_steal_chance += item_steal_bonus / 100
                            pet_bonuses["item_steal_bonus"] = item_steal_bonus
                            pet_bonuses["item_steal_name"] = pet.pet_name
        except Exception as e:
            logger.error(f"Error applying item steal bonus: {e}")
        
        use_item_steal = has_items and random.random() < base_item_steal_chance

        # Базовый шанс успеха 50%
        base_success_chance = 0.5

        # Применить бонус питомца грабителя к шансу успеха (Ловкие лапы)
        try:
            from storage.pet_store import pet_store
            pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

            if pet:
                # Списать энергию за использование способности
                energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                if energy_consumed:
                    from storage.pet_store import pet_catalog
                    pet_def = pet_catalog.get_pet(pet.pet_type.value)

                    if pet_def:  # Способности открыты с 1 возраста
                        ability = pet_def["abilities"][1]
                        if ability["name"] == "Ловкие лапы":
                            bonus_value = ability.get("max_val", 0)
                            base_success_chance += bonus_value / 100
                            pet_bonuses["robber_success_bonus"] = bonus_value
                            pet_bonuses["robber_success_name"] = pet.pet_name
        except Exception as e:
            logger.error(f"Error applying pet bonus to rob: {e}")

        # Применить защиту жертвы (Крепкий панцирь)
        try:
            from storage.pet_store import pet_store
            victim_pet = await pet_store.get_user_pet(self.guild_id, self.victim_id)

            if victim_pet:
                # Списать энергию за использование способности
                energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.victim_id, "rob_defense")

                if energy_consumed:
                    from storage.pet_store import pet_catalog
                    victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)

                    if victim_pet_def:  # Способности открыты с 1 возраста
                        ability = victim_pet_def["abilities"][1]
                        if ability["name"] == "Крепкий панцирь":
                            defense_value = ability.get("max_val", 0)
                            base_success_chance -= defense_value / 100
                            pet_bonuses["victim_defense_bonus"] = defense_value
                            pet_bonuses["victim_defense_name"] = victim_pet.pet_name
        except Exception as e:
            logger.error(f"Error applying victim pet defense: {e}")

        # Ограничить шанс 0-100%
        base_success_chance = max(0.0, min(1.0, base_success_chance))

        # Бросок на успех/провал
        success = random.random() < base_success_chance

        if success:
            if use_item_steal:
                # Проверить защиту предмета жертвы (Тайный сейф - абсолютная защита, Цепкие когти - шанс защиты)
                item_protected = False
                absolute_protected = False
                protect_pet_name = None

                try:
                    from storage.pet_store import pet_store
                    victim_pet = await pet_store.get_user_pet(self.guild_id, self.victim_id)

                    if victim_pet:
                        # Списать энергию за использование способности
                        energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.victim_id, "rob_defense")

                        if energy_consumed:
                            from storage.pet_store import pet_catalog
                            victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)

                            if victim_pet_def:  # Способности открыты с 1 возраста
                                # Проверить Тайный сейф (Guardian Turtle) - абсолютная защита
                                ability = victim_pet_def["abilities"].get(2)
                                if ability and ability["name"] == "Тайный сейф":
                                    # Проверить защищаемый предмет
                                    protected_item_id = victim_pet.protected_item_id
                                    if protected_item_id:
                                        # Проверить будет ли украден защищаемый предмет
                                        if stealable_items:
                                            for item in stealable_items:
                                                if item.id == protected_item_id:
                                                    absolute_protected = True
                                                    protect_pet_name = victim_pet.pet_name
                                                    break
                                # Проверить Цепкие когти (Treasury Owl) - шанс защиты
                                ability_1 = victim_pet_def["abilities"].get(1)
                                if ability_1 and ability_1["name"] == "Цепкие когти":
                                    protect_chance = ability_1.get("max_val", 0)
                                    pet_bonuses["victim_item_protect_chance"] = protect_chance
                                    pet_bonuses["victim_item_protect_name"] = victim_pet.pet_name

                                    if random.random() < (protect_chance / 100):
                                        item_protected = True
                except Exception as e:
                    logger.error(f"Error applying item protection: {e}")

                if absolute_protected:
                    # Абсолютная защита - предмет точно защищён
                    percent = random.uniform(0.1, 0.5)
                    potential = int(victim_balance * percent)

                    # Применить бонус к добыче (Чужой кошелёк)
                    try:
                        from storage.pet_store import pet_store
                        robber_pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

                        if robber_pet:
                            # Списать энергию за использование способности
                            energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                            if energy_consumed:
                                from storage.pet_store import pet_catalog
                                robber_pet_def = pet_catalog.get_pet(robber_pet.pet_type.value)

                                if robber_pet_def:  # Способности открыты с 1 возраста
                                    ability = robber_pet_def["abilities"][1]
                                    if ability["name"] == "Чужой кошелёк":
                                        loot_bonus = ability.get("max_val", 0)
                                        pet_bonuses["robber_loot_bonus"] = loot_bonus
                                        pet_bonuses["robber_loot_name"] = robber_pet.pet_name
                                        potential = int(potential * (1 + loot_bonus / 100))
                    except Exception as e:
                        logger.error(f"Error applying loot bonus: {e}")

                    stolen = min(potential, robber_balance)

                    # Атомарный перевод: фактически списанная сумма
                    # (жертва могла потратить средства после чтения
                    # баланса) зачисляется грабителю без инфляции.
                    mv = await user_balance_store.move_balance(
                        self.guild_id, self.victim_id,
                        self.guild_id, self.robber_id, stolen,
                        op_id=f"rob:{getattr(interaction, 'id', 0)}")
                    stolen = mv.get("paid", 0)
                    mv_credited = mv.get("credited", stolen)
                    mv_note = (
                        f" (зачислено `{mv_credited}` — cap)"
                        if mv_credited != stolen else "")

                    # Формировать текст бонусов
                    bonus_text = f"\n\n🐾 **Черепаха-хранитель ({protect_pet_name}):** Абсолютная защита предмета!"
                    if pet_bonuses["robber_loot_bonus"] > 0:
                        bonus_text += f"\n\n🐾 **Енот-грабитель ({pet_bonuses['robber_loot_name']}):** Увеличил куш на +{pet_bonuses['robber_loot_bonus']:.1f}%!"

                    embed = discord.Embed(
                        title=f"**УСПЕШНОЕ ОГРАБЛЕНИЕ** | `/rob`",
                        description=(
                            f" **Грабитель:** <@{self.robber_id}>\n"
                            f" **Жертва:** <@{self.victim_id}>\n"
                            f" **Предмет защищён (абсолютно)!**\n"
                            f" **Украдено:** `{stolen}` {get_emoji('money')}{mv_note}{bonus_text}"
                        ),
                        color=0x2ECC71
                    )
                    await interaction.response.edit_message( view=compose(embed, None))

                if item_protected:
                    # Цепкие когти - предмет остаётся у жертвы, грабитель ничего не получает (15% шанс)
                    stolen_item = random.choice(stealable_items)

                    embed = discord.Embed(
                        title=f"**УСПЕШНОЕ ОГРАБЛЕНИЕ | ТРОФЕЙ ЗАЩИЩЁН**",
                        description=(
                            f" **Грабитель:** <@{self.robber_id}>\n"
                            f" **Жертва:** <@{self.victim_id}>\n"
                            f" **Предмет:** {stolen_item.name}\n"
                            f" **Результат:** Предмет защищён!\n\n"
                            f"🐾 **Сова-казначей ({pet_bonuses['victim_item_protect_name']}):** Защитил предмет от кражи!"
                        ),
                        color=0x2ECC71  # Green for success
                    )
                    await interaction.response.edit_message( view=compose(embed, None))
                else:
                    # Кража предмета
                    stolen_item = random.choice(stealable_items)
                    inventory_store.remove_item(self.guild_id, self.victim_id, stolen_item.id)

                    # Продажа за 30% стоимости
                    sale_price = int(stolen_item.price * 0.3)
                    
                    # Применить способность Чёрный рынок (уменьшение комиссии = увеличение цены продажи)
                    try:
                        from storage.pet_store import pet_store
                        robber_pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

                        if robber_pet:
                            # Списать энергию за использование способности
                            energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                            if energy_consumed:
                                from storage.pet_store import pet_catalog
                                robber_pet_def = pet_catalog.get_pet(robber_pet.pet_type.value)

                                if robber_pet_def:  # Способности открыты с 1 возраста
                                    ability = robber_pet_def["abilities"][2]
                                    if ability["name"] == "Чёрный рынок":
                                        commission_reduction = ability.get("max_val", 0)
                                        # Уменьшение комиссии на 35% = увеличение цены продажи на 35%
                                        sale_price = int(sale_price * (1 + commission_reduction / 100))
                                        pet_bonuses["black_market_bonus"] = commission_reduction
                                        pet_bonuses["black_market_name"] = robber_pet.pet_name
                    except Exception as e:
                        logger.error(f"Error applying black market bonus: {e}")
                    
                    # ИЗВЕСТНЫЙ ПРОБЕЛ АТОМАРНОСТИ: кража предмета —
                    # inventory_store.remove_item (JSON-хранилище) и
                    # это начисление sale_price — разные системы/tx.
                    # Падение между ними теряет предмет без выплаты
                    # (или наоборот). Денежные ветки (монеты, штрафы,
                    # групповой делёж) атомарны через balance_ops;
                    # инвентарь — нет. См. docs/BANK_ROB_ATOMICITY.md.
                    await user_balance_store.add_balance(self.guild_id, self.robber_id, sale_price)

                    # Build success embed
                    bonus_text = ""
                    if pet_bonuses.get("item_steal_bonus", 0) > 0:
                        bonus_text += f"\n\n🐾 **Ворон-контрабандист ({pet_bonuses['item_steal_name']}):** Повысил шанс кражи предмета на +{pet_bonuses['item_steal_bonus']:.1f}%!"
                    if pet_bonuses.get("black_market_bonus", 0) > 0:
                        bonus_text += f"\n\n🐾 **Енот-грабитель ({pet_bonuses['black_market_name']}):** Уменьшил комиссию на -{pet_bonuses['black_market_bonus']:.1f}%!"
                    
                    embed = discord.Embed(
                        title=f"**УСПЕШНОЕ ОГРАБЛЕНИЕ | ТРОФЕЙ!**",
                        description=(
                            f" **Грабитель:** <@{self.robber_id}>\n"
                            f" **Жертва:** <@{self.victim_id}>\n"
                            f" **Предмет:** {stolen_item.name}\n"
                            f" **Продан за:** `{sale_price}` {get_emoji('money')}{bonus_text}\n"
                        ),
                        color=0x2ECC71  # Green for success
                    )

                    await interaction.response.edit_message( view=compose(embed, None))
            else:
                # Кража монет
                if victim_balance == 0:
                    # У жертвы нет монет - считаем ограбление неуспешным
                    embed = discord.Embed(
                        title=f"**ОГРАБЛЕНИЕ НЕУДАЧНО** | `/rob`",
                        description=(
                            f" **Грабитель:** <@{self.robber_id}>\n"
                            f" **Жертва:** <@{self.victim_id}>\n"
                            f" **Результат:** У жертвы 0 {get_emoji('money')}\n"
                        ),
                        color=0xE74C3C  # Red for failure
                    )

                    await interaction.response.edit_message( view=compose(embed, None))
                    # Не ставим кулдаун при неуспешном ограблении из-за отсутствия монет
                    return
                else:
                    # Кража монет
                    percent = random.uniform(0.1, 0.5)  # 10% - 50%
                    potential = int(victim_balance * percent)

                    # Применить бонус к добыче (Чужой кошелёк)
                    try:
                        from storage.pet_store import pet_store
                        robber_pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

                        if robber_pet:
                            # Списать энергию за использование способности
                            energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                            if energy_consumed:
                                from storage.pet_store import pet_catalog
                                robber_pet_def = pet_catalog.get_pet(robber_pet.pet_type.value)

                                if robber_pet_def:  # Способности открыты с 1 возраста
                                    ability = robber_pet_def["abilities"][1]
                                    if ability["name"] == "Чужой кошелёк":
                                        loot_bonus = ability.get("max_val", 0)
                                        potential = int(potential * (1 + loot_bonus / 100))
                                        pet_bonuses["robber_loot_bonus"] = loot_bonus
                                        pet_bonuses["robber_loot_name"] = robber_pet.pet_name
                    except Exception as e:
                        logger.error(f"Error applying loot bonus: {e}")

                    stolen = min(potential, robber_balance)  # Кап: максимум баланс грабителя
                    original_stolen = stolen  # Сохраняем исходную сумму для расчёта сохранённых монет

                    # Применить снижение потерь жертвы (Сохранность капитала)
                    try:
                        from storage.pet_store import pet_store
                        victim_pet = await pet_store.get_user_pet(self.guild_id, self.victim_id)

                        if victim_pet:
                            # Списать энергию за использование способности
                            energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.victim_id, "rob_defense")

                            if energy_consumed:
                                from storage.pet_store import pet_catalog
                                victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)

                                if victim_pet_def:  # Способности открыты с 1 возраста
                                    ability = victim_pet_def["abilities"][1]
                                    if ability["name"] == "Сохранность капитала":
                                        loss_reduction = ability.get("max_val", 0)
                                        saved_amount = int(original_stolen * loss_reduction / 100)
                                        stolen = int(stolen * (1 - loss_reduction / 100))
                                        pet_bonuses["victim_defense_bonus"] = loss_reduction
                                        pet_bonuses["victim_defense_name"] = victim_pet.pet_name
                                        pet_bonuses["victim_defense_saved"] = saved_amount
                    except Exception as e:
                        logger.error(f"Error applying loss reduction: {e}")

                    # Атомарный перевод: начисляется только
                    # фактически списанная у жертвы сумма.
                    mv = await user_balance_store.move_balance(
                        self.guild_id, self.victim_id,
                        self.guild_id, self.robber_id, stolen,
                        op_id=f"rob:{getattr(interaction, 'id', 0)}:coins")
                    stolen = mv.get("paid", 0)
                    mv_credited = mv.get("credited", stolen)
                    mv_note = (
                        f" (зачислено `{mv_credited}` — cap)"
                        if mv_credited != stolen else "")

                    # Формировать текст бонусов
                    bonus_text = ""
                    if pet_bonuses["robber_loot_bonus"] > 0:
                        bonus_text += f"\n\n🐾 **Енот-грабитель ({pet_bonuses['robber_loot_name']}):** Увеличил куш на +{pet_bonuses['robber_loot_bonus']:.1f}%!"
                    if pet_bonuses["victim_defense_bonus"] > 0:
                        saved_amount = pet_bonuses.get("victim_defense_saved", 0)
                        bonus_text += f"\n\n🐾 **Сова-казначей ({pet_bonuses['victim_defense_name']}):** Защитил {saved_amount} {get_emoji('money')} ({pet_bonuses['victim_defense_bonus']:.1f}%)!"

                    # Build success embed
                    embed = discord.Embed(
                        title=f"**УСПЕШНОЕ ОГРАБЛЕНИЕ** | `/rob`",
                        description=(
                            f" **Грабитель:** <@{self.robber_id}>\n"
                            f" **Жертва:** <@{self.victim_id}>\n"
                            f" **Украдено:** `{stolen}` {get_emoji('money')}{mv_note}{bonus_text}"
                        ),
                        color=0x2ECC71  # Green for success
                    )

                    await interaction.response.edit_message( view=compose(embed, None))
        else:
            # Провал - штраф
            percent = random.uniform(0.1, 0.5)  # 10% - 50%
            potential = int(victim_balance * percent)
            penalty = min(potential, int(robber_balance * 0.7))  # Максимум 70% от баланса грабителя

            # Применить снижение штрафа (План отхода)
            penalty_reduction_pct = 0
            try:
                from storage.pet_store import pet_store
                pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

                if pet:
                    # Списать энергию за использование способности
                    energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                    if energy_consumed:
                        from storage.pet_store import pet_catalog
                        pet_def = pet_catalog.get_pet(pet.pet_type.value)

                        if pet_def:  # Способности открыты с 1 возраста
                            ability = pet_def["abilities"][1]
                            if ability["name"] == "План отхода":
                                penalty_reduction_pct = ability.get("max_val", 0)
                                penalty = int(penalty * (1 - penalty_reduction_pct / 100))
            except Exception as e:
                logger.error(f"Error applying penalty reduction: {e}")

            # Атомарный штраф: грабитель -> жертва, фактическая сумма.
            mv = await user_balance_store.move_balance(
                self.guild_id, self.robber_id,
                self.guild_id, self.victim_id, penalty,
                op_id=f"rob:{getattr(interaction, 'id', 0)}:penalty")
            penalty = mv.get("paid", 0)
            pen_credited = mv.get("credited", penalty)
            pen_note = (
                f" (жертве зачислено `{pen_credited}` — cap)"
                if pen_credited != penalty else "")

            # Применить снижение времени тюрьмы (Побег из тюрьмы)
            jail_hours = 2
            jail_reduction_pct = 0
            try:
                from storage.pet_store import pet_store
                pet = await pet_store.get_user_pet(self.guild_id, self.robber_id)

                if pet:
                    # Списать энергию за использование способности
                    energy_consumed = await pet_store.consume_energy_for_ability(self.guild_id, self.robber_id, "rob")

                    if energy_consumed:
                        from storage.pet_store import pet_catalog
                        pet_def = pet_catalog.get_pet(pet.pet_type.value)

                        if pet_def:  # Способности открыты с 1 возраста
                            ability = pet_def["abilities"][2]
                            if ability["name"] == "Побег из тюрьмы":
                                jail_reduction_pct = ability.get("max_val", 0)
                                jail_hours = jail_hours * (1 - jail_reduction_pct / 100)
            except Exception as e:
                logger.error(f"Error applying jail reduction: {e}")

            # Форматирование времени тюрьмы
            if jail_hours >= 1:
                jail_text = f"{int(jail_hours)}ч {int((jail_hours % 1) * 60)}мин"
            else:
                jail_text = f"{int(jail_hours * 60)}мин"

            # Build failure embed
            bonus_text = ""
            if penalty_reduction_pct > 0:
                bonus_text += f"\n\n🐾 **Ворон-контрабандист ({pet.pet_name}):** Снизил штраф на -{penalty_reduction_pct:.1f}%!"
            if jail_reduction_pct > 0:
                bonus_text += f"\n\n🐾 **Лис-разведчик ({pet.pet_name}):** Сократил срок тюрьмы на -{jail_reduction_pct:.1f}%!"

            embed = discord.Embed(
                title=f"**ОГРАБЛЕНИЕ ПРОВАЛЕНО** | `/rob`",
                description=(
                    f" **Грабитель:** <@{self.robber_id}>\n"
                    f" **Жертва:** <@{self.victim_id}>\n"
                    f" **Штраф:** `{penalty}` {get_emoji('money')}{pen_note}\n"
                    f" **Тюрьма:** {jail_text}{bonus_text}"
                ),
                color=0xE74C3C  # Red for failure
            )

            await interaction.response.edit_message( view=compose(embed, None))

        # Установить cooldown только если поймали (провал)
        if not success and self.robber_id != BOT_OWNER_ID:
            _rob_cooldowns[self.guild_id][self.robber_id] = now + timedelta(hours=2)


from cogs.groups import crime_group, bind_commands


class RobCog(commands.Cog):
    """Ког с командой ограбления."""

    def __init__(self, bot: TournamentBot):
        self.bot = bot

    async def cog_load(self) -> None:
        bind_commands(crime_group, self, ["rob", "robgroup"])

    @crime_group.command(name="rob", description="Ограбить другого пользователя")
    @app_commands.describe(user="Пользователь, которого хотите ограбить")
    @app_commands.default_permissions()
    async def rob(self, interaction: discord.Interaction, user: discord.User) -> None:
        """Команда ограбления."""
        # Проверка cooldown
        now = datetime.now()
        if interaction.guild_id not in _rob_cooldowns:
            _rob_cooldowns[interaction.guild_id] = {}

        if interaction.user.id != BOT_OWNER_ID:
            if interaction.user.id in _rob_cooldowns[interaction.guild_id]:
                last_rob = _rob_cooldowns[interaction.guild_id][interaction.user.id]
                if now - last_rob < timedelta(hours=2):
                    remaining = timedelta(hours=2) - (now - last_rob)
                    hours, remainder = divmod(remaining.seconds, 3600)
                    minutes, _ = divmod(remainder, 60)
                    await interaction.response.send_message( view=text_card(f"Кулдаун! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                        ephemeral=True
                    )
                    return

        if user.id == interaction.user.id:
            await interaction.response.send_message(
                f"Нельзя ограбить самого себя!",
                ephemeral=True
            )
            return

        if user.bot:
            await interaction.response.send_message(
                f"Нельзя ограбить бота!",
                ephemeral=True
            )
            return

        # Рассчитать базовый шанс успеха с учётом питомца
        base_success_chance = 0.5
        try:
            from storage.pet_store import pet_store
            pet = await pet_store.get_user_pet(interaction.guild_id, interaction.user.id)
            if pet and pet.energy >= 7:  # Проверяем энергию для способности
                from storage.pet_store import pet_catalog
                pet_def = pet_catalog.get_pet(pet.pet_type.value)
                if pet_def:
                    ability = pet_def["abilities"][1]
                    if ability["name"] == "Ловкие лапы":
                        bonus_value = ability.get("max_val", 0)
                        base_success_chance += bonus_value / 100
        except Exception as e:
            logger.error(f"Error calculating success chance: {e}")

        # Создать view
        view = RobView(interaction.guild_id, interaction.user.id, user.id, user.display_name)
        
        # Добавить кнопку
        view.add_item(RobStartButton(interaction.guild_id, interaction.user.id, user.id, user.display_name, view))
        
        # Кнопка возврата в главное меню
        back_button = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Главное меню",
            custom_id="games_menu_back"
        )
        view.add_item(back_button)

        embed = view.build_embed(success_chance=base_success_chance)

        try:
            await interaction.response.send_message( view=compose(embed, view))
        except (discord.NotFound, discord.DiscordServerError):
            pass

    @crime_group.command(name="robgroup", description="Ограбить другого пользователя группой")
    @app_commands.describe(user="Пользователь, которого хотите ограбить")
    @app_commands.default_permissions()
    async def robgroup(self, interaction: discord.Interaction, user: discord.User) -> None:
        """Команда группового ограбления."""
        # Проверка cooldown
        now = datetime.now()
        if interaction.guild_id not in _robgroup_cooldowns:
            _robgroup_cooldowns[interaction.guild_id] = {}

        if interaction.user.id != BOT_OWNER_ID:
            if interaction.user.id in _robgroup_cooldowns[interaction.guild_id]:
                last_rob = _robgroup_cooldowns[interaction.guild_id][interaction.user.id]
                if now - last_rob < timedelta(hours=2):
                    remaining = timedelta(hours=2) - (now - last_rob)
                    hours, remainder = divmod(remaining.seconds, 3600)
                    minutes, _ = divmod(remainder, 60)
                    await interaction.response.send_message( view=text_card(f"Кулдаун! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                        ephemeral=True
                    )
                    return

        if user.id == interaction.user.id:
            await interaction.response.send_message(
                f"Нельзя ограбить самого себя!",
                ephemeral=True
            )
            return

        if user.bot:
            await interaction.response.send_message(
                f"Нельзя ограбить бота!",
                ephemeral=True
            )
            return

        # Создать view
        view = RobGroupView(interaction.guild_id, interaction.user.id, user.id, user.display_name)
        
        # Добавить кнопки
        view.add_item(RobGroupJoinButton(interaction.guild_id, view))
        view.add_item(RobGroupStartButton(interaction.guild_id, view))
        view.add_item(RobGroupCancelButton(interaction.guild_id, view))

        embed = await view.build_embed_async()
        await interaction.response.send_message( view=compose(embed, view))

        # Сохранить message_id и original_message для лобби
        original_response = await interaction.original_response()
        view.message_id = original_response.id
        view.original_message = original_response
        _robgroup_lobbies[view.message_id] = {
            "leader_id": interaction.user.id,
            "victim_id": user.id,
            "members": view.members,
            "start_time": view.start_time
        }


class RobGroupView(discord.ui.View):
    """View для группового ограбления."""

    def __init__(self, guild_id: int, leader_id: int, victim_id: int, victim_name: str):
        super().__init__(timeout=120)  # 2 минуты таймаут
        self.guild_id = guild_id
        self.leader_id = leader_id
        self.victim_id = victim_id
        self.victim_name = victim_name
        self.members: set[int] = {leader_id}  # Лидер + участники
        self.start_time = datetime.now()
        self.message_id = 0
        self.original_message = None
        # Сериализует проверки+вступление: параллельные join'ы не должны
        # превысить лимит в 6 участников.
        self.join_lock = asyncio.Lock()
        # Лобби завершено (штурм/отмена/таймаут) — блокирует повторный
        # запуск и поздние join'ы, чтобы баланс не списался дважды.
        self.finished = False

    async def on_timeout(self) -> None:
        """Обработать таймаут лобби."""
        self.finished = True
        if self.message_id in _robgroup_lobbies:
            del _robgroup_lobbies[self.message_id]
        
        if self.original_message:
            try:
                await self.original_message.edit( view=text_card(f"Время на сбор истекло! Лобби отменено.")
                )
            except:
                pass

    async def build_embed_async(self) -> discord.Embed:
        """Построить embed для группового ограбления с учётом питомца жертвы."""
        # Рассчитать шанс успеха: 50% для 1 участника, +6% за каждого следующего
        member_count = len(self.members)
        base_chance = 50  # 50% для 1 участника
        bonus = (member_count - 1) * 6  # +6% за каждого дополнительного участника
        success_chance = min(base_chance + bonus, 90)  # Максимум 90%

        # Проверить питомца жертвы (Крепкий панцирь)
        from storage.pet_store import pet_store
        victim_pet = await pet_store.get_user_pet(self.guild_id, self.victim_id)
        defense_bonus = 0
        if victim_pet:
            from storage.pet_store import pet_catalog
            victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)
            if victim_pet_def:
                ability = victim_pet_def["abilities"].get(1)
                if ability and ability["name"] == "Крепкий панцирь":
                    defense_bonus = ability.get("max_val", 0)
                    success_chance = max(0, success_chance - defense_bonus)

        # Оставшееся время
        remaining = timedelta(seconds=120) - (datetime.now() - self.start_time)
        seconds = int(remaining.total_seconds())
        minutes, secs = divmod(seconds, 60)
        time_str = f"{minutes:02d}:{secs:02d}"

        # Состав банды
        members_list = ", ".join([f"<@{uid}>" for uid in list(self.members)[:6]])
        if len(self.members) > 6:
            members_list += f" (+{len(self.members) - 6})"

        embed = discord.Embed(
            title=f"**ГРУППОВОЕ ОГРАБЛЕНИЕ** | `/robgroup`",
            description=(
                f" **Цель:** <@{self.victim_id}>\n"
                f" **Лидер:** <@{self.leader_id}>\n"
                f" **Шанс:** `{success_chance}%` | **Сбор:** `{time_str}`\n"
                f" **Банда ({len(self.members)}/6):** {members_list}\n\n"
            ),
            color=0x2B2D31
        )
        return embed


class RobGroupJoinButton(discord.ui.Button):
    """Кнопка для вступления в банду."""

    def __init__(self, guild_id: int, game_view: RobGroupView):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Вступить в банду",
            custom_id="robgroup_join"
        )
        self.guild_id = guild_id
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        """Обработать вступление в банду."""
        user_id = interaction.user.id

        async with get_user_lock(user_id):
            # Проверка cooldown для robgroup
            now = datetime.now()
            if self.guild_id not in _robgroup_cooldowns:
                _robgroup_cooldowns[self.guild_id] = {}

            if user_id != BOT_OWNER_ID:  # Нет cooldown для владельца
                if user_id in _robgroup_cooldowns[self.guild_id]:
                    last_rob = _robgroup_cooldowns[self.guild_id][user_id]
                    if now - last_rob < timedelta(hours=2):
                        remaining = timedelta(hours=2) - (now - last_rob)
                        hours, remainder = divmod(remaining.seconds, 3600)
                        minutes, _ = divmod(remainder, 60)
                        await interaction.response.send_message( view=text_card(f"Кулдаун! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                            ephemeral=True
                        )
                        return

            # Проверки и вступление — под локом лобби: параллельные
            # join'ы разных игроков не должны превысить лимит 6.
            async with self.game_view.join_lock:
                # Лобби уже завершено/идёт штурм — join запрещён
                if self.game_view.finished:
                    await interaction.response.send_message(
                        f"Лобби уже завершено!",
                        ephemeral=True
                    )
                    return

                # Проверка: уже в банде
                if user_id in self.game_view.members:
                    await interaction.response.send_message(
                        f"Вы уже в банде!",
                        ephemeral=True
                    )
                    return

                # Проверка: нельзя участвовать в ограблении себя
                if user_id == self.game_view.victim_id:
                    await interaction.response.send_message(
                        f"Нельзя участвовать в ограблении самого себя!",
                        ephemeral=True
                    )
                    return

                # Проверка: лимит участников
                if len(self.game_view.members) >= 6:
                    await interaction.response.send_message(
                        f"Банда полна (максимум 6 участников)!",
                        ephemeral=True
                    )
                    return

                # Проверка: входной барьер (30% от баланса лидера)
                leader_balance = await user_balance_store.get_balance(self.guild_id, self.game_view.leader_id)
                user_balance = await user_balance_store.get_balance(self.guild_id, user_id)
                required_balance = int(leader_balance * 0.3)

                if user_balance < required_balance:
                    await interaction.response.send_message(
                        f"Недостаточно {get_emoji('money')}! Требуется минимум {required_balance} (30% от баланса лидера).",
                        ephemeral=True
                    )
                    return

                # Добавить в банду
                self.game_view.members.add(user_id)

            # Обновить embed; view обязателен — иначе кнопки лобби
            # пропадут (compose без view не переносит интерактив).
            embed = await self.game_view.build_embed_async()
            await interaction.response.edit_message( view=compose(embed, self.game_view))


class RobGroupStartButton(discord.ui.Button):
    """Кнопка для начала штурма."""

    def __init__(self, guild_id: int, game_view: RobGroupView):
        super().__init__(
            style=discord.ButtonStyle.primary,
            label="Начать штурм",
            custom_id="robgroup_start"
        )
        self.guild_id = guild_id
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        """Обработать начало штурма."""
        # Проверка: только лидер
        if interaction.user.id != self.game_view.leader_id:
            await interaction.response.send_message(
                f"Только лидер может начать штурм!",
                ephemeral=True
            )
            return

        # Проверка cooldown лидера
        now = datetime.now()
        if self.guild_id not in _robgroup_cooldowns:
            _robgroup_cooldowns[self.guild_id] = {}

        if self.game_view.leader_id != BOT_OWNER_ID:
            if self.game_view.leader_id in _robgroup_cooldowns[self.guild_id]:
                last_rob = _robgroup_cooldowns[self.guild_id][self.game_view.leader_id]
                if now - last_rob < timedelta(hours=2):
                    remaining = timedelta(hours=2) - (now - last_rob)
                    hours, remainder = divmod(remaining.seconds, 3600)
                    minutes, _ = divmod(remainder, 60)
                    await interaction.response.send_message( view=text_card(f"Кулдаун! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                        ephemeral=True
                    )
                    return

        # Проверка: минимум 2 участника
        if len(self.game_view.members) < 2:
            await interaction.response.send_message(
                f"Нужно минимум 2 участника для штурма!",
                ephemeral=True
            )
            return

        # Выполнить ограбление
        await self.execute_robbery(interaction)

    async def execute_robbery(self, interaction: discord.Interaction) -> None:
        """Выполнить групповое ограбление."""
        # Идемпотентность: штурм запускается один раз — повторный клик
        # (или гонка двух кликов) не должен списать баланс дважды.
        if self.game_view.finished:
            await interaction.response.defer()
            return
        self.game_view.finished = True

        guild_id = self.game_view.guild_id
        victim_id = self.game_view.victim_id
        members = list(self.game_view.members)
        leader_id = self.game_view.leader_id

        # Проверка cooldown для всех участников (пропускаем владельца бота)
        now = datetime.now()
        if guild_id not in _robgroup_cooldowns:
            _robgroup_cooldowns[guild_id] = {}

        for member_id in members:
            if member_id != BOT_OWNER_ID:  # Нет cooldown для владельца
                if member_id in _robgroup_cooldowns[guild_id]:
                    last_rob = _robgroup_cooldowns[guild_id][member_id]
                    if now - last_rob < timedelta(hours=2):
                        remaining = timedelta(hours=2) - (now - last_rob)
                        hours, remainder = divmod(remaining.seconds, 3600)
                        minutes, _ = divmod(remainder, 60)
                        await interaction.response.send_message( view=text_card(f"Кулдаун для участника <@{member_id}>! Попробуйте <t:{int((last_rob + timedelta(hours=2)).timestamp())}:R>."),                            ephemeral=True
                        )
                        await interaction.message.delete()
                        return

        # Получить балансы
        victim_balance = await user_balance_store.get_balance(guild_id, victim_id)
        victim_bank = await user_bank_store.get_bank_balance(guild_id, victim_id)

        # Проверить что у всех участников баланс > 100
        for member_id in members:
            member_balance = await user_balance_store.get_balance(guild_id, member_id)
            if member_balance <= 100:
                await interaction.response.send_message( view=text_card(f"У участника <@{member_id}> недостаточно {get_emoji('money')} для ограбления! Нужно минимум 100."),                    ephemeral=True
                )
                await interaction.message.delete()
                return

        # Рассчитать групповой кап
        total_balance = 0
        for member_id in members:
            balance = await user_balance_store.get_balance(guild_id, member_id)
            total_balance += balance

        group_cap = total_balance // len(members)  # Средний баланс

        # Рассчитать шанс успеха: 50% для 1 участника, +6% за каждого следующего
        member_count = len(members)
        base_chance = 50
        bonus = (member_count - 1) * 6
        success_chance = min(base_chance + bonus, 90) / 100

        # Бонусы питомцев для группового ограбления ОТКЛЮЧЕНЫ
        # В групповых ограблениях питомцы не дают бонусов к шансу ограбления
        group_pet_bonuses = {
            "success_bonus": 0,
            "success_names": [],
            "loot_bonus": 0,
            "loot_names": [],
            "victim_defense_bonus": 0,
            "victim_defense_name": None,
        }

        # Применить защиту жертвы
        try:
            from storage.pet_store import pet_store
            victim_pet = await pet_store.get_user_pet(guild_id, victim_id)

            if victim_pet:
                # Списать энергию за использование способности
                energy_consumed = await pet_store.consume_energy_for_ability(guild_id, victim_id, "rob_defense")

                if energy_consumed:
                    from storage.pet_store import pet_catalog
                    victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)

                    if victim_pet_def:  # Способности открыты с 1 возраста
                        ability = victim_pet_def["abilities"][1]
                        if ability["name"] == "Крепкий панцирь":
                            defense_value = ability.get("max_val", 0)
                            success_chance -= defense_value / 100
                            group_pet_bonuses["victim_defense_bonus"] = defense_value
                            group_pet_bonuses["victim_defense_name"] = victim_pet.pet_name
        except Exception as e:
            logger.error(f"Error applying victim pet defense in group rob: {e}")

        success_chance = max(0.0, success_chance)  # Минимум 0%

        # Проверка инвентаря жертвы (по балансу лидера)
        leader_balance = await user_balance_store.get_balance(guild_id, leader_id)
        victim_inventory = inventory_store.get_player_inventory(guild_id, victim_id)

        available_rarities = []
        if leader_balance >= 200:
            available_rarities.append(CosmeticRarity.BASIC)
        if leader_balance >= 500:
            available_rarities.append(CosmeticRarity.PREMIUM)
        if leader_balance >= 1000:
            available_rarities.append(CosmeticRarity.ELITE)
        if leader_balance >= 2000:
            available_rarities.append(CosmeticRarity.SPECIAL)

        stealable_items = []
        for cosmetic in victim_inventory:
            item = shop_store.get_item(cosmetic.item_id)
            if item and item.rarity in available_rarities:
                stealable_items.append(item)

        has_items = len(stealable_items) > 0
        use_item_steal = has_items and random.random() < 0.5

        # Бросок на успех/провал
        success = random.random() < success_chance

        if success:
            # Проверить Тайный сейф жертвы (Guardian Turtle)
            absolute_protected = False
            protect_pet_name = None
            try:
                from storage.pet_store import pet_store
                victim_pet = await pet_store.get_user_pet(guild_id, victim_id)
                if victim_pet:
                    from storage.pet_store import pet_catalog
                    victim_pet_def = pet_catalog.get_pet(victim_pet.pet_type.value)
                    if victim_pet_def:
                        ability = victim_pet_def["abilities"].get(2)
                        if ability and ability["name"] == "Тайный сейф":
                            protected_item_id = victim_pet.protected_item_id
                            if protected_item_id and stealable_items:
                                for item in stealable_items:
                                    if item.id == protected_item_id:
                                        absolute_protected = True
                                        protect_pet_name = victim_pet.pet_name
                                        break
            except Exception as e:
                logger.error(f"Error checking safe in group rob: {e}")

            if use_item_steal:
                # Проверить защищаем ли предмет
                if absolute_protected:
                    # Абсолютная защита - предмет не крадётся
                    percent = random.uniform(0.1, 0.5)
                    potential = int(leader_balance * percent)
                    share = potential // len(members)

                    # Атомарный mint fanout: одна tx, cap-aware ноги,
                    # balance_ops идемпотентность. Удаление предмета
                    # (inventory_store) — отдельная система, поэтому
                    # ПОЛНОЙ атомарности robbery+inventory нет
                    # (задокументировано в Phase-2 матрице).
                    fanout = await user_balance_store.credit_fanout(
                        [(guild_id, mid, share) for mid in members],
                        op_id=f"robgroup:{self.game_view.message_id}:protpay")
                    prot_credited = sum(
                        l.get("credited", 0)
                        for l in fanout.get("legs", []))
                    credited_total = prot_credited
                    paid_total = share * len(members)
                    prot_note = (
                        f"\n **Фактически зачислено:** `{prot_credited}`"
                        f" {get_emoji('money')} (достигнут cap)"
                        if prot_credited != paid_total else "")

                    party_list = "\n".join([f" <@{mid}>" for mid in members])
                    embed = discord.Embed(
                        title=f"**ГРУППОВОЕ ОГРАБЛЕНИЕ УСПЕХ** | `/robgroup`",
                        description=(
                            f" **Цель:** <@{victim_id}>\n"
                            f" **Результат:** Предмет защищён сейфом!\n"
                            f" **Получено:** `{share}` {get_emoji('money')} (каждому)"
                            f"{prot_note}\n"
                            f" **Банда ({len(members)}):**\n{party_list}\n\n"
                            f"🐾 **Черепаха-хранитель ({protect_pet_name}):** Абсолютная защита предмета!"
                        ),
                        color=0x2ECC71
                    )
                    await interaction.response.edit_message( view=compose(embed, None))
                    return
                
                # Кража предмета
                stolen_item = random.choice(stealable_items)
                inventory_store.remove_item(guild_id, victim_id, stolen_item.id)

                # Продажа за 30% стоимости
                sale_price = int(stolen_item.price * 0.3)
                share = sale_price // len(members)
                total_stolen = sale_price

                # Атомарный mint fanout долей — одна tx, cap-aware,
                # balance_ops идемпотентность. Удаление предмета из
                # инвентаря — отдельная система (не в этой tx).
                fanout = await user_balance_store.credit_fanout(
                    [(guild_id, mid, share) for mid in members],
                    op_id=f"robgroup:{self.game_view.message_id}:itempay")
                credited_total = sum(
                    l.get("credited", 0) for l in fanout.get("legs", []))
                paid_total = share * len(members)
            else:
                # Кража монет
                if victim_balance == 0:
                    # У жертвы нет монет - считаем ограбление неуспешным
                    party_list = "\n".join([f" <@{mid}>" for mid in members])
                    embed = discord.Embed(
                        title=f"**ГРУППОВОЕ ОГРАБЛЕНИЕ НЕУДАЧНО** | `/robgroup`",
                        description=(
                            f" **Цель:** <@{victim_id}>\n"
                            f" **Результат:** У жертвы 0 {get_emoji('money')}\n"
                            f" **Банда ({len(members)}):**\n{party_list}\n"
                        ),
                        color=0xE74C3C  # Red for failure
                    )
                    
                    await interaction.response.edit_message( view=compose(embed, None))
                    # Не ставим кулдаун при неуспешном ограблении из-за отсутствия монет
                    return
                else:
                    # Кража монет
                    percent = random.uniform(0.1, 0.5)
                    potential = int(victim_balance * percent)

                    # Питомцы в групповых ограблениях не работают - бонусы отключены
                    # Бонус к добыче и защита жертвы не применяются

                    loot = min(potential, group_cap)

                    # Атомарное распределение: жертва -> все участники.
                    # Списывается фактический баланс жертвы, доли
                    # пропорциональны (остаток от деления сгорает —
                    # как в прежней механике loot // n).
                    share = loot // len(members)
                    legs = [(guild_id, mid, share) for mid in members]
                    dist = await user_balance_store.distribute_balance(
                        guild_id, victim_id, legs,
                        op_id=f"robgroup:{self.game_view.message_id}")
                    paid_total = dist.get("paid", 0)
                    credited_total = sum(
                        l.get("credited", 0) for l in dist.get("legs", []))
                    total_stolen = credited_total or paid_total
        else:
            # Провал - штраф
            percent = random.uniform(0.1, 0.5)
            potential = int(victim_balance * percent)
            total_penalty = min(potential, int(group_cap * 0.7))

            # Круговая порука — атомарный сбор N -> 1 в ОДНОЙ
            # транзакции и с ОДНИМ business op_id: проход 1 —
            # base_share с каждого, проход 2 — дефицит с
            # платёжеспособных (детерминированный порядок).
            base_share = total_penalty // len(members)
            coll = await user_balance_store.collect_penalty(
                [(guild_id, mid) for mid in members],
                guild_id, victim_id, base_share, total_penalty,
                op_id=f"robgroup:{self.game_view.message_id}:penalty")
            collected = coll.get("collected", 0)
            penalty_credited = coll.get("credited", 0)

        # Удалить лобби
        if self.game_view.message_id in _robgroup_lobbies:
            del _robgroup_lobbies[self.game_view.message_id]

        # Build success embed
        if success:
            party_list = "\n".join([f" <@{mid}>" for mid in members])
            if use_item_steal:
                stolen_amount = sale_price
            else:
                stolen_amount = loot

            # Питомцы в групповых ограблениях больше не работают - бонусы отключены
            bonus_text = ""
            # Различие paid/credited (cap) — явно в UI.
            cap_note = ""
            if credited_total != paid_total:
                cap_note = (
                    f"\n **Списано с источника:** `{paid_total}`"
                    f" {get_emoji('money')}\n"
                    f" **Фактически зачислено:** `{credited_total}`"
                    f" {get_emoji('money')} (достигнут cap)")

            embed = discord.Embed(
                title=f"**ГРУППОВОЕ ОГРАБЛЕНИЕ УСПЕХ** | `/robgroup`",
                description=(
                    f" **Цель:** <@{victim_id}>\n"
                    f" **Украдено:** `{stolen_amount}` {get_emoji('money')}\n"
                    f" **Доля каждого:** `{share}` {get_emoji('money')}{cap_note}\n"
                    f" **Банда ({len(members)}):**\n{party_list}{bonus_text}"
                ),
                color=0x2ECC71  # Green for success
            )

            await interaction.response.edit_message( view=compose(embed, None))
        else:
            # Failure embed
            party_list = "\n".join([f" <@{mid}>" for mid in members])

            # Apply jail time reduction from pets (Scout Fox - Побег из тюрьмы)
            jail_hours = 2
            jail_reduction_pct = 0
            jail_pet_name = None

            for member_id in members:
                try:
                    from storage.pet_store import pet_store
                    pet = await pet_store.get_user_pet(guild_id, member_id)

                    if pet:
                        # Списать энергию за использование способности
                        energy_consumed = await pet_store.consume_energy_for_ability(guild_id, member_id, "rob")

                        if energy_consumed:
                            from storage.pet_store import pet_catalog
                            pet_def = pet_catalog.get_pet(pet.pet_type.value)

                            if pet_def:  # Способности открыты с 1 возраста
                                ability = pet_def["abilities"][2]
                                if ability["name"] == "Побег из тюрьмы":
                                    reduction = ability.get("max_val", 0)
                                    if reduction > jail_reduction_pct:
                                        jail_reduction_pct = reduction
                                        jail_pet_name = pet.pet_name
                except Exception as e:
                    logger.error(f"Error applying jail reduction in group rob: {e}")

            jail_hours = jail_hours * (1 - jail_reduction_pct / 100)

            # Форматирование времени тюрьмы
            if jail_hours >= 1:
                jail_text = f"{int(jail_hours)}ч {int((jail_hours % 1) * 60)}мин"
            else:
                jail_text = f"{int(jail_hours * 60)}мин"
            if jail_reduction_pct > 0:
                jail_text += f" (-{jail_reduction_pct:.1f}% от {jail_pet_name})"
            pen_note = (
                f" (жертве зачислено `{penalty_credited}` — cap)"
                if penalty_credited != collected else "")

            embed = discord.Embed(
                title=f"**ГРУППОВОЕ ОГРАБЛЕНИЕ ПРОВАЛ** | `/robgroup`",
                description=(
                    f" **Цель:** <@{victim_id}>\n"
                    f" **Штраф:** `{collected}` {get_emoji('money')}{pen_note}\n"
                    f" **Тюрьма:** {jail_text}\n"
                    f" **Банда ({len(members)}):**\n{party_list}\n"
                ),
                color=0xE74C3C  # Red for failure
            )

            await interaction.response.edit_message( view=compose(embed, None))
            
            # Установить cooldown для всех участников только если поймали (провал)
            for member_id in members:
                if member_id != BOT_OWNER_ID:
                    _robgroup_cooldowns[guild_id][member_id] = now + timedelta(hours=2)


class RobGroupCancelButton(discord.ui.Button):
    """Кнопка для отмены лобби."""

    def __init__(self, guild_id: int, game_view: RobGroupView):
        super().__init__(
            style=discord.ButtonStyle.danger,
            label="Отмена",
            custom_id="robgroup_cancel"
        )
        self.guild_id = guild_id
        self.game_view = game_view

    async def callback(self, interaction: discord.Interaction) -> None:
        """Обработать отмену лобби."""
        # Проверка: только лидер
        if interaction.user.id != self.game_view.leader_id:
            await interaction.response.send_message(
                f"Только лидер может отменить лобби!",
                ephemeral=True
            )
            return

        # Удалить лобби
        self.game_view.finished = True
        if self.game_view.message_id in _robgroup_lobbies:
            del _robgroup_lobbies[self.game_view.message_id]

        await interaction.response.edit_message( view=text_card(f"Лобби отменено.")
        )


async def setup(bot: TournamentBot) -> None:
    """Загрузить ког."""
    await bot.add_cog(RobCog(bot))
    logger.info("Rob cog loaded")
