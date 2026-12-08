"""Catalog management; archive-only retirement, atomic updates, existing owner auth."""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from control_center import rbac
from control_center.auth import PanelUser, current_user, require_perm, verify_csrf
from control_center.serial import ser_ids
from storage import shop_catalog
from storage.db import get_pool

router = APIRouter(prefix="/api/shop", tags=["shop"])
CATEGORIES = {"icons", "tags", "color_roles", "services", "roles"}
RARITIES = {"basic", "premium", "elite", "special"}
ITEM_TYPES = {"cosmetic", "role", "service"}
COSMETIC_TYPES = {"color", "icon", "tag"}
RETIRED = {"frames", "bundles", "pets", "wardrobe", "eggs"}

class ItemBody(BaseModel):
    id: str | None = Field(default=None, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    price: int = Field(ge=0, le=2**31-1)
    category: str = Field(min_length=1, max_length=50)
    rarity: str = "basic"
    is_sellable: bool = True
    is_active: bool = True
    cosmetic_type: str = "icon"
    value: str = Field(default="", max_length=500)
    item_type: str = "cosmetic"
    role_id: int | None = None
    required_level: int = Field(default=0, ge=0, le=10000)
    available_from: str | None = Field(default=None, max_length=40)
    available_until: str | None = Field(default=None, max_length=40)
    bundle: list[str] | None = None
    rep_price: int | None = Field(default=None, ge=0, le=999)

    @field_validator("role_id", mode="before")
    @classmethod
    def validate_role_id(cls, value):
        if value is None:
            return None
        # JSON numeric snowflakes may already have been rounded by JS.
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("role_id must be a decimal string")
        if isinstance(value, int) and value > 2**53 - 1:
            raise ValueError("large role_id must be sent as a string")
        if not re.fullmatch(r"[0-9]{1,19}", str(value)) or not 0 < int(value) <= 2**63 - 1:
            raise ValueError("invalid role_id")
        return int(value)


def retired(row: dict[str, Any]) -> bool:
    return (row.get("category") in RETIRED or row.get("cosmetic_type") == "frame"
            or row.get("item_type") in {"pet", "egg", "bundle", "wardrobe", "pet_safe"}
            or bool(row.get("bundle")))


def validate(data: dict[str, Any], previous: dict[str, Any] | None = None) -> None:
    if retired(data) or data["category"] not in CATEGORIES:
        raise HTTPException(422, "retired or unsupported category")
    if data["rarity"] not in RARITIES or data["item_type"] not in ITEM_TYPES or data["cosmetic_type"] not in COSMETIC_TYPES:
        raise HTTPException(422, "unsupported item type or rarity")
    if not data["name"].strip():
        raise HTTPException(422, "name is required")
    if data["item_type"] == "role" and not data["role_id"]:
        raise HTTPException(422, "role items require role_id")
    if data["price"] > 0 and data["rep_price"] == 0:
        raise HTTPException(422, "paid items cannot have rep_price=0")
    if data.get("bundle") != (previous or {}).get("bundle"):
        raise HTTPException(422, "bundle metadata is not editable")
    for field in ("available_from", "available_until"):
        if data.get(field) != (previous or {}).get(field):
            raise HTTPException(422, "seasonal availability is not editable")


def _ser(row: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "name", "description", "price", "category", "rarity",
            "is_sellable", "is_active", "cosmetic_type", "value", "item_type",
            "role_id", "required_level", "available_from", "available_until", "bundle", "rep_price")
    data = {key: row.get(key) for key in keys}
    data["role_id"] = str(data["role_id"]) if data["role_id"] is not None else None
    data["retired"] = retired(row)
    return ser_ids(data)


def can_manage(user: PanelUser) -> bool:
    try:
        from config import BOT_OWNER_ID, GUILD_ID
        from control_center.config import PANEL_GUILD_ID
        owner = int(BOT_OWNER_ID or 0)
        expected = PANEL_GUILD_ID or int(GUILD_ID or 0)
        return bool(owner and owner == user.id and (not expected or user.guild_id == expected))
    except Exception:
        return False


async def require_shop_owner(user: PanelUser = Depends(current_user)) -> PanelUser:
    if not can_manage(user):
        raise HTTPException(403, "bot owner only")
    return user


@router.get("/items")
async def list_items(include_inactive: bool = False,
                     user: PanelUser = Depends(require_perm(rbac.PERM_SETTINGS_VIEW))):
    rows = await shop_catalog.load_all()
    items = [_ser(r) for r in rows if include_inactive or (r["is_active"] and not retired(r))]
    return {"items": items, "total": len(items), "can_manage": can_manage(user)}


# Static column allowlist. No user-supplied SQL identifiers.
FIELDS = ("name", "description", "price", "category", "rarity", "is_sellable",
          "is_active", "cosmetic_type", "value", "item_type", "role_id",
          "required_level", "available_from", "available_until", "bundle", "rep_price")
SELECT = "SELECT item_id AS id, " + ", ".join(FIELDS) + " FROM shop_items WHERE item_id = $1 FOR UPDATE"


def normalize(row) -> dict[str, Any]:
    data = dict(row)
    if isinstance(data.get("bundle"), str):
        data["bundle"] = json.loads(data["bundle"])
    return data


@router.post("/items")
async def create_item(body: ItemBody, user: PanelUser = Depends(require_shop_owner),
                      _csrf: None = Depends(verify_csrf)):
    item_id = (body.id or "").strip().lower().replace(" ", "_")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", item_id):
        raise HTTPException(422, "id must use Latin letters, digits, _ or -")
    data = body.model_dump()
    validate(data)
    await shop_catalog.ensure_schema()
    pool = await get_pool()
    async with pool.acquire() as conn:
        args = [data[k] for k in FIELDS]
        sql = ("INSERT INTO shop_items (item_id, " + ", ".join(FIELDS)
               + ", source, updated_by, updated_at) VALUES ("
               + ", ".join(f"${i}" for i in range(1, len(FIELDS)+4))
               + ", now()) ON CONFLICT (item_id) DO NOTHING RETURNING item_id")
        # bundle is always None for a new item (retired bundles forbidden).
        inserted = await conn.fetchval(sql, item_id, *args, "panel", user.id)
        if inserted is None:
            raise HTTPException(409, "item already exists")
    await shop_catalog.notify_catalog_changed()
    return {"id": item_id, "status": "created"}


@router.put("/items/{item_id}")
async def update_item(item_id: str, body: ItemBody,
                      user: PanelUser = Depends(require_shop_owner),
                      _csrf: None = Depends(verify_csrf)):
    await shop_catalog.ensure_schema()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(SELECT, item_id)
            if row is None:
                raise HTTPException(404, "item not found")
            old = normalize(row)
            if retired(old):
                raise HTTPException(409, "retired item is archive-only")
            changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if k in FIELDS}
            merged = old | changes
            validate(merged, old)
            # Existing metadata not present in request is untouched. No overwrite of unrelated fields.
            changes = {k: v for k, v in changes.items() if old[k] != v}
            if changes:
                args = [json.dumps(v) if k == "bundle" and v is not None else v for k, v in changes.items()]
                sets = [f"{k} = ${i}" for i,k in enumerate(changes, 1)]
                args.extend([user.id, item_id])
                await conn.execute("UPDATE shop_items SET " + ", ".join(sets)
                                   + f", source='panel', updated_by=${len(args)-1}, updated_at=now() WHERE item_id=${len(args)}", *args)
    await shop_catalog.notify_catalog_changed()
    return {"id": item_id, "status": "updated"}


async def _set_active(item_id: str, active: bool, user: PanelUser, *, archived=False):
    await shop_catalog.ensure_schema()
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(SELECT, item_id)
            if row is None:
                raise HTTPException(404, "item not found")
            old = normalize(row)
            if active and retired(old):
                raise HTTPException(409, "retired item cannot be activated")
            if active and old["category"] not in CATEGORIES:
                raise HTTPException(422, "unsupported category")
            await conn.execute("UPDATE shop_items SET is_active=$1, source='panel', updated_by=$2, updated_at=now() WHERE item_id=$3",
                               active, user.id, item_id)
    await shop_catalog.notify_catalog_changed()
    return {"id": item_id, "status": "archived" if archived else "shown" if active else "hidden"}


@router.post("/items/{item_id}/hide")
async def hide_item(item_id: str, user: PanelUser = Depends(require_shop_owner), _csrf: None = Depends(verify_csrf)):
    return await _set_active(item_id, False, user)


@router.post("/items/{item_id}/show")
async def show_item(item_id: str, user: PanelUser = Depends(require_shop_owner), _csrf: None = Depends(verify_csrf)):
    return await _set_active(item_id, True, user)


@router.delete("/items/{item_id}")
async def delete_item(item_id: str, user: PanelUser = Depends(require_shop_owner), _csrf: None = Depends(verify_csrf)):
    return await _set_active(item_id, False, user, archived=True)
