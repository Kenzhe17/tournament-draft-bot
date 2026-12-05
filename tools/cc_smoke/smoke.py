# ruff: noqa: B023, S110, BLE001
"""Control Center 2.0 — isolated local browser smoke (S12).

Spin up: pgserver (scratch PostgreSQL) + full init_db schema +
deterministic fixtures + real FastAPI/uvicorn serving the production
panel/dist build + Playwright chromium.

Auth: sessions are minted with control_center.security.issue_session —
the SAME HMAC signing used in production. No auth bypass is added to
production code; Discord OAuth is simply not exercised here.

Run:  python tools/cc_smoke/smoke.py
Requires: pgserver, playwright (chromium), panel/dist built.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PORT = 8799
BASE = f"http://localhost:{PORT}"
GUILD = 888888777666555444
USERS = {
    "owner": 100000000000000001,
    "admin": 100000000000000002,
    "viewer": 100000000000000003,
    "grant": 100000000000000004,
}
P1, P2, P3 = 200000000000000001, 200000000000000002, 200000000000000003


def wait_http(path: str, timeout: float = 30) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(BASE + path, timeout=2) as r:
                if r.status < 500:
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


async def setup_db(uri: str) -> None:
    import asyncpg

    os.environ["DATABASE_URL"] = uri
    import storage.db as dbmod
    dbmod.DATABASE_URL = uri
    dbmod._pool = None
    await dbmod.init_db()
    # Panel-side lazy schemas (bot creates these at bot startup).
    from storage import admin_config_store as acs
    await acs.init_schema()
    from storage.event_content_store import event_content_store
    await event_content_store.ensure_schema()
    from storage.moderation_store import moderation_store
    await moderation_store.ensure()
    from storage.vac_store import vac_store
    await vac_store.ensure_schema()
    from storage import shop_catalog
    await shop_catalog.ensure_schema()
    await dbmod.close_pool()

    pool = await asyncpg.create_pool(uri, min_size=1, max_size=4)
    async with pool.acquire() as c:
        from storage import economy_cases as ec
        await ec.ensure_schema(c)
        # ---- players ----
        for uid, name in ((P1, "SmokePlayerOne"), (P2, "SmokePlayerTwo"),
                          (P3, "SmokePlayerThree")):
            await c.execute(
                "INSERT INTO player_stats (guild_id,user_id,name,elo,wins,"
                "finals,games,level,xp,total_earnings,reputation,"
                "tournament_participations) VALUES ($1,$2,$3,1500,12,3,"
                "40,7,3200,8500,55,4) ON CONFLICT DO NOTHING",
                GUILD, uid, name)
        # ---- balances ----
        await c.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance) VALUES "
            "($1,$2,5000),($1,$3,2500),($1,$4,0)",
            GUILD, P1, P2, USERS["owner"])
        await c.execute(
            "INSERT INTO user_bank (guild_id,user_id,bank_balance) VALUES "
            "($1,$2,12000),($1,$3,800)", GUILD, P1, P2)
        # ---- baseline epoch + openings ----
        await c.execute(
            "INSERT INTO economy_cutover_epochs (epoch_id,guild_id,"
            "wallet_count,bank_count,is_baseline,created_at) VALUES "
            "('smoke-epoch',$1,3,2,true,now() - interval '10 days')",
            GUILD)
        op = 0

        async def leg(user, account, amount, bb, ba, opt, source,
                      tx=None, meta=None, age=timedelta(days=2)):
            nonlocal op
            op += 1
            await c.execute(
                "INSERT INTO economy_ledger (operation_id,tx_id,guild_id,"
                "user_id,account,amount,balance_before,balance_after,"
                "op_type,source,entity_id,actor_id,reason,metadata,"
                "created_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,"
                "NULL,$11,'smoke',$12,now() - $13::interval)",
                f"smoke-op-{op}", tx, GUILD, user, account, amount,
                bb, ba, opt, source, 0,
                json.dumps(meta) if meta is not None else None,
                age)

        # opening entries tagged with baseline epoch
        for uid, acct, bal in ((P1, "wallet", 5000), (P2, "wallet", 2500),
                               (P3, "wallet", 0), (P1, "bank", 12000),
                               (P2, "bank", 800)):
            await leg(uid, acct, 0, 0, bal, "opening", "system",
                      meta={"epoch": "smoke-epoch"}, age=timedelta(days=10))
        # post-cutover flows
        await leg(P1, "wallet", -500, 5000, 4500, "wager",
                  "services.game_sessions.bet", tx="tx-smoke-1",
                  age=timedelta(days=1))
        await leg(USERS["owner"], "wallet", 500, 0, 500, "payout",
                  "services.game_sessions.settle", tx="tx-smoke-1",
                  age=timedelta(days=1))
        await leg(P2, "wallet", 1000, 2500, 3500, "mint",
                  "admin.grant", age=timedelta(hours=12))
        await leg(P1, "wallet", -300, 4500, 4200, "transfer",
                  "services.transfer", tx="tx-smoke-2", age=timedelta(hours=6))
        await leg(P2, "wallet", 300, 3500, 3800, "transfer",
                  "services.transfer", tx="tx-smoke-2", age=timedelta(hours=6))
        await leg(P1, "wallet", -50, 4200, 4150, "fee",
                  "services.game_sessions.settle", tx="tx-smoke-1",
                  age=timedelta(days=1))
        await leg(P3, "wallet", 200, 0, 200, "adjust",
                  "control_center", age=timedelta(hours=3))
        # ---- case fixture ----
        await c.execute(
            "INSERT INTO economy_cases (guild_id,title,severity,status,"
            "created_by,created_at,updated_at) VALUES ($1,'Smoke case',"
            "'warning','new',$2,now(),now())", GUILD, USERS["owner"])
        # ---- bot state snapshot (tournaments + mm queues) ----
        await c.execute(
            "INSERT INTO admin_service_status (service,version_info,extra,"
            "last_seen) VALUES ('bot_state','{}'::jsonb,$1::jsonb,now())",
            json.dumps({
                str(GUILD): {
                    "tournaments": [{
                        "id": "t-smoke-1", "channel_id": 555000111,
                        "size": 4, "phase": "REGISTRATION",
                        "registration": True, "formation_mode": "auto",
                        "players": {}, "is_test": True}],
                    "matchmaking": [{
                        "channel_id": 555000222, "format": "cs4x4",
                        "state": "open", "players": 2, "required": 4,
                        "player_names": ["SmokePlayerOne",
                                         "SmokePlayerTwo"],
                        "match_num": 1,
                        "tournament_channel_id": None}],
                }}))
        # ---- custom grant for 'grant' user: shop.manage on top of viewer
        await c.execute(
            "INSERT INTO admin_role_permissions (guild_id,user_id,"
            "permission) VALUES ($1,$2,'shop.manage')",
            GUILD, USERS["grant"])
    await pool.close()


def mint_sessions() -> dict[str, str]:
    os.environ.setdefault("CONTROL_CENTER_SESSION_SECRET",
                          "smoke-secret-0123456789abcdef0123456789")
    from control_center import security
    out = {}
    for label, uid in USERS.items():
        # Grant-only users get the minimal "viewer" base role in
        # production (_resolve_access); mirror that here.
        role = "viewer" if label == "grant" else label
        out[label] = security.issue_session({
            "sub": str(uid), "username": f"smoke_{label}",
            "avatar": "", "guild_id": GUILD, "role": role})
    return out


def main() -> int:
    import pgserver

    tmp = Path(tempfile.mkdtemp(prefix="cc_smoke_pg_"))
    srv = pgserver.get_server(str(tmp / "data"))
    uri = srv.get_uri()
    print(f"[smoke] pgserver: {uri.split('@')[-1]}")

    os.environ.update({
        "DATABASE_URL": uri,
        "CONTROL_CENTER_DISCORD_CLIENT_ID": "smoke-client",
        "CONTROL_CENTER_DISCORD_CLIENT_SECRET": "smoke-secret",
        "CONTROL_CENTER_SESSION_SECRET":
            "smoke-secret-0123456789abcdef0123456789",
        "CONTROL_CENTER_GUILD_ID": str(GUILD),
        "CONTROL_CENTER_OWNER_IDS": str(USERS["owner"]),
        "CONTROL_CENTER_PUBLIC_URL": BASE,
        "BOT_OWNER_ID": str(USERS["owner"]),
        "CONTROL_CENTER_COOKIE_SECURE": "false",
        "PG_POOL_MIN": "1", "PG_POOL_MAX": "4",
        "MONITOR_INTERVAL": "3600",
    })

    asyncio.run(setup_db(uri))
    print("[smoke] schema + fixtures ready")

    sessions = mint_sessions()

    env = dict(os.environ)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "control_center.main:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        if not wait_http("/api/health/ready", timeout=40):
            print("[smoke] FAIL: backend did not become ready")
            return 2
        print("[smoke] backend ready")
        run_playwright(sessions)
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def run_playwright(sessions: dict[str, str]) -> None:
    from playwright.sync_api import sync_playwright

    shots = Path(ROOT) / "tools" / "cc_smoke" / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    routes = [
        ("dashboard", "Дашборд"),
        ("players", "Игроки"),
        ("players/200000000000000001", "Профиль игрока"),
        ("tournaments", "Турниры"),
        ("matchmaking", "Матчмейкинг"),
        ("economy-center", "Экономика: обзор"),
        ("economy-center/explorer", "Экономика: проводник"),
        ("economy-center/player/200000000000000001", "Экономика: игрок"),
        ("economy-center/analytics", "Экономика: аналитика"),
        ("economy-center/integrity", "Экономика: целостность"),
        ("economy-center/alerts", "Экономика: алерты"),
        ("economy-center/cases", "Экономика: дела"),
        ("games", "Игры"),
        ("shop", "Магазин"),
        ("event-content", "Контент событий"),
        ("settings", "Настройки"),
        ("moderation", "Модерация"),
        ("audit", "Аудит"),
        ("status", "Статус"),
    ]
    failures: list[str] = []
    console_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for role in ("owner", "admin", "viewer", "grant"):
            ctx = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent="cc-smoke")
            ctx.add_cookies([{
                "name": "cc_session", "value": sessions[role],
                "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
            page = ctx.new_page()
            page_errors: list[str] = []
            page.on("console", lambda m: page_errors.append(m.text)
                    if m.type == "error" else None)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("response", lambda r: page_errors.append(
                f"HTTP {r.status} {r.url}") if r.status >= 400 else None)
            # ---- API-level permission probes (owner context reused) ----
            if role == "owner":
                for path in ("/api/me", "/api/dashboard", "/api/health",
                             "/api/economy-center/overview",
                             "/api/economy-center/explorer?limit=5",
                             "/api/economy-center/analytics?days=30",
                             "/api/economy-center/integrity",
                             "/api/economy-center/alerts",
                             "/api/economy-center/cases",
                             "/api/economy-center/player/200000000000000001",
                             "/api/players/search?q=Smoke",
                             "/api/admin/snapshot",
                             "/api/settings", "/api/audit?limit=5"):
                    resp = page.request.get(BASE + path)
                    if resp.status >= 400:
                        failures.append(f"API {path} -> {resp.status}")
                        print(f"  [FAIL] API {path} -> {resp.status}")
                    else:
                        print(f"  [ok] API {path} -> {resp.status}")
            # ---- page sweep (owner does all routes; others spot-check) ----
            sweep = routes if role == "owner" else routes[:6]
            for slug, label in sweep:
                page_errors.clear()
                page.goto(f"{BASE}/#/{slug}", wait_until="networkidle")
                page.wait_for_timeout(600)
                bad = [e for e in page_errors
                       if "favicon" not in e and "404" not in e]
                if bad:
                    console_errors.append(f"{role}/{slug}: {bad[:3]}")
                page.screenshot(path=str(shots / f"{role}-{slug}.png"),
                                full_page=False)
            # mobile spot-check
            mctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                user_agent="cc-smoke-mobile")
            mctx.add_cookies([{
                "name": "cc_session", "value": sessions[role],
                "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
            mp = mctx.new_page()
            mp.goto(f"{BASE}/#/dashboard", wait_until="networkidle")
            mp.wait_for_timeout(500)
            mp.screenshot(path=str(shots / f"{role}-mobile-dashboard.png"))
            mp.goto(f"{BASE}/#/economy-center", wait_until="networkidle")
            mp.wait_for_timeout(500)
            mp.screenshot(path=str(shots / f"{role}-mobile-economy.png"))
            mctx.close()
            ctx.close()
            print(f"[smoke] role={role} pages done")

        # ---- interaction probes as owner ----
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{
            "name": "cc_session", "value": sessions["owner"],
            "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
        page = ctx.new_page()
        page.goto(f"{BASE}/#/economy-center/cases",
                  wait_until="networkidle")
        page.wait_for_timeout(800)
        # create a case via UI
        page.fill("input[placeholder='Название дела']", "UI smoke case")
        page.click("button:has-text('Создать')")
        page.wait_for_timeout(800)
        page.screenshot(path=str(shots / "owner-case-created.png"))
        # open first case row
        row = page.locator(".cc-table tbody tr").first
        if row.count():
            row.click()
            page.wait_for_timeout(600)
            page.screenshot(path=str(shots / "owner-case-detail.png"))
        # players search
        page.goto(f"{BASE}/#/players", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.fill("input[placeholder*='Поиск'], input.cc-search", "Smoke")
        page.wait_for_timeout(800)
        page.screenshot(path=str(shots / "owner-players-search.png"))
        ctx.close()
        browser.close()

    print(f"[smoke] screenshots -> {shots}")
    if failures:
        print("[smoke] API FAILURES:")
        for f in failures:
            print("  ", f)
    if console_errors:
        print("[smoke] CONSOLE/NETWORK issues:")
        for e in console_errors[:30]:
            print("  ", e)
    if not failures and not console_errors:
        print("[smoke] ALL CLEAN")


if __name__ == "__main__":
    raise SystemExit(main())
