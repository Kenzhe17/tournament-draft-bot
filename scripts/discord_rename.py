"""Mass rename Discord channels/categories via REST API.

ТЗ: dry-run по умолчанию, --apply для применения, backup_channels.json
для отката, идемпотентность (пропуск current == target).

Использование:
    set DISCORD_TOKEN=...            # или .env
    python scripts/discord_rename.py --map rename_map.json          # dry-run
    python scripts/discord_rename.py --map rename_map.json --apply  # применить
    python scripts/discord_rename.py --rollback backup_channels.json --apply

rename_map.json: {"<channel_id>": "<new name>", ...}
backup_channels.json: {"<channel_id>": "<old name>", ...}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://discord.com/api/v10"
BACKUP = Path("backup_channels.json")


def _token() -> str:
    tok = os.getenv("DISCORD_TOKEN", "").strip()
    if not tok:
        raise SystemExit("DISCORD_TOKEN не задан (env или .env)")
    return tok


def _req(method: str, path: str, payload: dict | None = None,
         token: str | None = None):
    token = token or _token()
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        API + path, method=method, data=data,
        headers={
            "Authorization": f"Bot {token}",
            "User-Agent": "DiscordBot (https://discord.com, 10)",
            "Content-Type": "application/json",
        })
    for attempt in range(5):
        try:
            resp = urllib.request.urlopen(req)
            body = resp.read()
            return resp.status, json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                retry = float(json.loads(e.read() or b"{}").get(
                    "retry_after", 1.0))
                time.sleep(retry + 0.25)
                continue
            return e.code, {"error": e.read()[:300].decode("utf-8", "replace")}
        except urllib.error.URLError as e:
            if attempt == 4:
                return 0, {"error": str(e)}
            time.sleep(1 + attempt)
    return 0, {"error": "retries exhausted"}


def fetch_channels(guild_id: str) -> dict[str, dict]:
    st, chs = _req("GET", f"/guilds/{guild_id}/channels")
    if st != 200:
        raise SystemExit(f"не удалось получить каналы гильдии: {st} {chs}")
    return {c["id"]: c for c in chs}


def rename(guild_id: str, mapping: dict[str, str], apply: bool) -> dict:
    channels = fetch_channels(guild_id)
    backup = {}
    results = {"renamed": [], "skipped": [], "missing": [], "errors": []}
    for cid, target in mapping.items():
        ch = channels.get(cid)
        if ch is None:
            results["missing"].append(cid)
            print(f"  MISS  {cid} (канал не найден)")
            continue
        old = ch["name"]
        backup[cid] = old
        kind = {4: "CAT", 0: "text", 2: "voice", 5: "news"}.get(
            ch["type"], str(ch["type"]))
        if old == target:
            results["skipped"].append(cid)
            print(f"  SKIP  {kind:<5} {cid}  {old!r}")
            continue
        print(f"  {'RENAME' if apply else 'DRY  '} {kind:<5} {cid}")
        print(f"          {old!r}\n        → {target!r}")
        if not apply:
            continue
        st, res = _req("PATCH", f"/channels/{cid}", {"name": target})
        if st == 200:
            stored = res.get("name", target)
            mark = "" if stored == target else "  ⚠ Discord вернул иное имя"
            results["renamed"].append(cid)
            print(f"          stored: {stored!r}{mark}")
        else:
            results["errors"].append((cid, st, res))
            print(f"          ERROR {st}: {res}")
        time.sleep(0.4)  # rate-limit safety
    return {"backup": backup, "results": results}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--guild", default="1196165488565289012")
    ap.add_argument("--map", help="JSON {id: new_name}")
    ap.add_argument("--apply", action="store_true",
                    help="применить изменения (иначе dry-run)")
    ap.add_argument("--rollback", help="backup_channels.json для отката")
    ap.add_argument("--backup", default=str(BACKUP))
    args = ap.parse_args()

    if args.rollback:
        mapping = json.loads(Path(args.rollback).read_text("utf-8"))
        label = "ROLLBACK"
    else:
        if not args.map:
            ap.error("нужен --map rename_map.json")
        mapping = json.loads(Path(args.map).read_text("utf-8"))
        label = "APPLY" if args.apply else "DRY-RUN"

    print(f"=== {label} guild={args.guild} ===")
    out = rename(args.guild, mapping, apply=args.apply or bool(args.rollback))

    # Бэкап только при реальном применении прямого маппинга
    if args.apply and not args.rollback:
        Path(args.backup).write_text(
            json.dumps(out["backup"], ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"backup → {args.backup}")

    r = out["results"]
    print(f"\nИтог: переименовано={len(r['renamed'])} "
          f"пропущено={len(r['skipped'])} "
          f"ошибок={len(r['errors'])} missing={len(r['missing'])}")
    sys.exit(1 if r["errors"] or r["missing"] else 0)


if __name__ == "__main__":
    main()
