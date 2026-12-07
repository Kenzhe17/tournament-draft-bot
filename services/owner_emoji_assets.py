"""Approved emoji assets shared by runtime migration and offline audit."""
from pathlib import Path
from typing import Any
from services import role_catalog

ROOT = Path(__file__).resolve().parents[1]
EMOJI_DIR = ROOT / "assets" / "emoji"
ROLE_ICON_DIR = ROOT / "assets" / "roles"

def desired_emojis() -> list[dict[str, Any]]:
    """35 эмодзи: 15 core (assets/emoji/*.png) + 20 коллекционных
    значков I9.7 (assets/roles/<key>.png как badge_<key>)."""
    from config import ASSET_EMOJIS, COLLECTION_BADGE_KEYS
    out = []
    for key in ASSET_EMOJIS:
        path = EMOJI_DIR / f"{key}.png"
        out.append({
            "key": key,
            "name": key,
            "file": str(path),
            "exists": path.exists(),
        })
    for key in COLLECTION_BADGE_KEYS:
        path = ROLE_ICON_DIR / f"{key}.png"
        out.append({
            "key": f"badge_{key}",
            "name": f"badge_{key}",
            "file": str(path),
            "exists": path.exists(),
        })
    return out


def desired_role_menu_emojis() -> list[dict[str, Any]]:
    """Five additional self-assign icons; not collectible/shop badges."""
    keys = {"events", "news", "free_fire", "boy", "girl"}
    out = []
    for asset in role_catalog.load_catalog():
        if asset.id in keys and asset.self_assign:
            path = ROLE_ICON_DIR / Path(asset.file).name
            name = f"role_menu_{asset.id}"
            out.append({"key": name, "name": name, "file": str(path),
                        "exists": path.exists()})
    return out


