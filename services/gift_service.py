"""Передача предмета другому игроку («Подарить») — единая логика.

Извлечено из /economy gift (cogs/tournament.py) без изменения
цен, комиссий и выплат: те же проверки, та же комиссия 10%
(с бонусом питомца «Торговый нюх»), тот же transfer_cosmetic
с возвратом комиссии при неудаче. Используется командой и
D8-панелью магазина.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

BASE_FEE_PERCENT = 0.1  # 10% комиссия — как в /economy gift


async def gift_item(
    *,
    guild_id: int,
    sender,
    recipient,
    item_id: str,
    client=None,
) -> dict[str, Any]:
    """Проверки + комиссия + transfer_cosmetic.

    sender/recipient — discord.User/Member. Возвращает dict:
      ok=False, reason=..., message=... — отказ без побочных эффектов
      ok=True,  result=transfer_cosmetic result, fee, fee_percent,
                pet_bonus_text, item — успех (комиссия списана)
      ok=True,  compensated=True — transfer не удался, комиссия возвращена
    """
    from storage.player_stats_store import player_stats_store
    from storage.shop_store import inventory_store, shop_store
    from storage.user_balance_store import user_balance_store

    if recipient.id == sender.id:
        return {"ok": False, "reason": "self",
                "message": "Нельзя подарить самому себе"}

    sender_stats = await player_stats_store.get(guild_id, sender.id)
    if not sender_stats or sender_stats.games < 1:
        return {"ok": False, "reason": "sender_games",
                "message": (
                    "Вы должны сыграть хотя бы 1 игру в турнире "
                    "для использования подарка"
                )}

    recipient_stats = await player_stats_store.get(guild_id, recipient.id)
    if not recipient_stats or recipient_stats.games < 1:
        return {"ok": False, "reason": "recipient_games",
                "message": (
                    f"{recipient.mention} должен сыграть хотя бы "
                    "1 игру в турнире для получения подарка"
                )}

    item = shop_store.get_item(item_id)
    if not item:
        return {"ok": False, "reason": "no_item",
                "message": "Предмет не найден"}
    if item.item_type == "role":
        return {"ok": False, "reason": "role_item",
                "message": "Роли нельзя передавать как предметы"}

    sender_inventory = inventory_store.get_player_inventory(
        guild_id, sender.id)
    if not any(c.item_id == item_id for c in sender_inventory):
        return {"ok": False, "reason": "not_owned",
                "message": "У вас нет этого предмета"}

    fee_percent = BASE_FEE_PERCENT
    pet_bonus_text = ""
    try:
        from storage.pet_store import pet_catalog, pet_store
        pet = await pet_store.get_user_pet(guild_id, sender.id)
        if pet and pet.fullness > 0:
            energy_consumed = await pet_store.consume_energy_for_ability(
                guild_id, sender.id, "gift", client)
            if energy_consumed:
                pet_def = pet_catalog.get_pet(pet.pet_type.value)
                if pet_def:
                    ability = pet_def["abilities"][2]
                    if ability["name"] == "Торговый нюх":
                        bonus_value = ability.get("max_val", 0)
                        fee_reduction = bonus_value / 100
                        fee_percent = BASE_FEE_PERCENT * (1 - fee_reduction)
                        logger.info(
                            "Applied gift fee reduction: %s%% from %s",
                            bonus_value, pet.pet_name)
                        pet_bonus_text = (
                            f"\n\n🐾 **Мимик-собиратель "
                            f"({pet.pet_name}):** Торговый сбор "
                            f"уменьшен на **-{bonus_value:.1f}%**!"
                        )
    except Exception as e:  # noqa: BLE001
        logger.error(f"Error getting pet bonus for gift: {e}")

    fee = int(item.price * fee_percent)
    sender_balance = await user_balance_store.get_balance(
        guild_id, sender.id)
    if sender_balance < fee:
        return {"ok": False, "reason": "no_fee_balance",
                "fee": fee, "balance": sender_balance,
                "message": (
                    f"Недостаточно монет для комиссии. "
                    f"Нужно: {fee}, есть: {sender_balance}"
                )}

    await user_balance_store.subtract_balance(guild_id, sender.id, fee)
    result = inventory_store.transfer_cosmetic(
        guild_id, sender.id, guild_id, recipient.id, item_id)

    if result["success"]:
        return {
            "ok": True, "result": result, "item": item, "fee": fee,
            "fee_percent": fee_percent, "pet_bonus_text": pet_bonus_text,
        }
    # Transfer не удался — комиссия возвращается (как в команде).
    await user_balance_store.add_balance(guild_id, sender.id, fee)
    return {
        "ok": True, "compensated": True, "result": result,
        "item": item, "fee": fee,
        "transfer_compensated": bool(result.get("compensated")),
        "message": (
            "У получателя уже есть этот предмет. "
            "Комиссия возвращена."
            if result.get("compensated")
            else f"Не удалось передать предмет: {result.get('item_name')}"
        ),
    }
