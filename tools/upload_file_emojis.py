"""Загрузка иконок Files Card как кастомных эмодзи сервера.

Использование (нужен DISCORD_TOKEN бота и ID гильдии):

    python tools/upload_file_emojis.py                 # читает .env
    DISCORD_TOKEN=... GUILD_ID=... python tools/upload_file_emojis.py

Бот должен иметь право «Управление эмодзи» на сервере.
Имена обязаны совпадать с кодом: file_ff, file_bsc, file_msi, file_win.
Идемпотентно: существующие эмодзи с тем же именем пропускаются.
"""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path

import aiohttp
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

EMOJI = [
    ("file_ff", "assets/panels/file_icons/ff.png"),
    ("file_bsc", "assets/panels/file_icons/bs_cleaner.png"),
    ("file_msi", "assets/panels/file_icons/msi.png"),
    ("file_win", "assets/panels/file_icons/windows.png"),
]

API = "https://discord.com/api/v10"


def _guild_id() -> str:
    gid = os.getenv("GUILD_ID", "").strip()
    if gid:
        return gid
    allowed = os.getenv("ALLOWED_GUILD_IDS", "").split(",")
    if allowed and allowed[0].strip():
        return allowed[0].strip()
    sys.exit("Укажите GUILD_ID или ALLOWED_GUILD_IDS в .env")


async def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        sys.exit("DISCORD_TOKEN не задан (.env или env)")
    guild_id = _guild_id()
    headers = {"Authorization": f"Bot {token}"}

    async with aiohttp.ClientSession(headers=headers) as s:
        async with s.get(f"{API}/guilds/{guild_id}/emojis") as r:
            if r.status != 200:
                body = await r.text()
                sys.exit(f"GET emojis -> {r.status}: {body[:300]}")
            existing = {e["name"]: e for e in await r.json()}

        for name, rel in EMOJI:
            path = ROOT / rel
            if not path.exists():
                print(f"SKIP {name}: нет файла {rel}")
                continue
            if name in existing:
                print(f"OK   {name}: уже есть (id {existing[name]['id']})")
                continue
            image = "data:image/png;base64," + base64.b64encode(
                path.read_bytes()).decode()
            async with s.post(
                f"{API}/guilds/{guild_id}/emojis",
                json={"name": name, "image": image},
            ) as r:
                if r.status in (200, 201):
                    e = await r.json()
                    print(f"DONE {name}: загружен, id {e['id']}")
                else:
                    body = await r.text()
                    print(f"FAIL {name}: {r.status} {body[:300]}")


if __name__ == "__main__":
    asyncio.run(main())
