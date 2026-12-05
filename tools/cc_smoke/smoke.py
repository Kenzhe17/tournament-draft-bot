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

import socket


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT = _free_port()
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
        await leg(P1, "wallet", -300, 4500, 4200, "transfer",
                  "services.transfer", tx="tx-smoke-2", age=timedelta(hours=6))
        await leg(P2, "wallet", 300, 3500, 3800, "transfer",
                  "services.transfer", tx="tx-smoke-2", age=timedelta(hours=6))
        await leg(P1, "wallet", -50, 4200, 4150, "fee",
                  "services.game_sessions.settle", tx="tx-smoke-1",
                  age=timedelta(days=1))
        await leg(P3, "wallet", 200, 0, 200, "adjust",
                  "control_center", age=timedelta(hours=3))
        # pagination fixtures: >50 explorer rows so "Загрузить ещё" appears
        for i in range(60):
            await leg(P3, "wallet", 1, i * 10, i * 10 + 1, "fee",
                      "services.game_sessions.settle",
                      age=timedelta(minutes=30 + i))
        # grant leg inserted LAST -> highest entry_id -> explorer page 1,
        # so the source filter can select "admin.grant" deterministically
        await leg(P2, "wallet", 1000, 2500, 3500, "mint",
                  "admin.grant", age=timedelta(minutes=20))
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
    log_path = Path(ROOT) / "tools" / "cc_smoke" / "uvicorn.log"
    log_file = open(log_path, "w")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "control_center.main:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT), env=env,
        stdout=log_file, stderr=subprocess.STDOUT)
    try:
        if not wait_http("/api/health/ready", timeout=60):
            print("[smoke] FAIL: backend did not become ready")
            print(f"[smoke] uvicorn log: {log_path}")
            return 2
        print("[smoke] backend ready")
        problems = run_playwright(sessions)
        return 1 if problems else 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        # Windows: kill the whole tree — uvicorn can leave a child
        # holding the port after the parent exits.
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True)


def run_playwright(sessions: dict[str, str]) -> list[str]:
    """Returns a list of failure strings; empty means ALL CLEAN."""
    from playwright.sync_api import sync_playwright

    shots = Path(ROOT) / "tools" / "cc_smoke" / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []

    def check(cond: bool, label: str) -> None:
        if cond:
            print(f"  [ok] {label}")
        else:
            failures.append(label)
            print(f"  [FAIL] {label}")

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
    console_errors: list[str] = []

    def attach(page, tag: str, sink: list[str]) -> None:
        """Collect console errors, pageerrors, failed requests and
        HTTP>=400 responses. Only favicon is exempt — no blanket 404
        ignore."""
        def on_console(m):
            if m.type == "error":
                sink.append(f"{tag} console: {m.text}")
        def on_pageerror(e):
            sink.append(f"{tag} pageerror: {e}")
        def on_response(r):
            if r.status >= 400 and "favicon" not in r.url:
                sink.append(f"{tag} HTTP {r.status} {r.url}")
        def on_requestfailed(req):
            if "favicon" not in req.url:
                sink.append(f"{tag} reqfail {req.url} "
                            f"{req.failure}")
        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        page.on("response", on_response)
        page.on("requestfailed", on_requestfailed)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        owner_errs: list[str] = []
        for role in ("owner", "admin", "viewer", "grant"):
            ctx = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent="cc-smoke")
            ctx.add_cookies([{
                "name": "cc_session", "value": sessions[role],
                "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
            page = ctx.new_page()
            role_errs: list[str] = []
            attach(page, f"{role}-desktop", role_errs)
            if role == "owner":
                owner_errs = role_errs
            # ---- API-level permission probes ----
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
            else:
                # Non-owner roles must be denied owner-only economy API.
                for path in ("/api/economy-center/overview",
                             "/api/economy-center/explorer?limit=5",
                             "/api/economy-center/cases"):
                    resp = page.request.get(BASE + path)
                    check(resp.status in (401, 403),
                          f"{role} denied GET {path} "
                          f"(got {resp.status})")
                # Mutation denial: POST case create must not succeed.
                resp = page.request.post(
                    BASE + "/api/economy-center/cases",
                    data=json.dumps({"title": "denied", "severity": "info"}),
                    headers={"x-cc-request": "1",
                             "content-type": "application/json"})
                check(resp.status in (401, 403),
                      f"{role} denied POST /cases (got {resp.status})")
            # ---- page sweep (owner does all routes; others spot-check) ----
            sweep = routes if role == "owner" else routes[:6]
            for slug, label in sweep:
                before = len(role_errs)
                page.goto(f"{BASE}/#/{slug}", wait_until="networkidle")
                try:
                    page.wait_for_load_state("networkidle", timeout=5000)
                except Exception:
                    pass
                page.wait_for_timeout(600)
                new_errs = role_errs[before:]
                if new_errs:
                    console_errors.append(
                        f"{role}/{slug}: {new_errs[:3]}")
                page.screenshot(path=str(shots / f"{role}-{slug}.png"),
                                full_page=False)
            # mobile spot-check with the SAME error collection
            merrs: list[str] = []
            mctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                user_agent="cc-smoke-mobile")
            mctx.add_cookies([{
                "name": "cc_session", "value": sessions[role],
                "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
            mp = mctx.new_page()
            attach(mp, f"{role}-mobile", merrs)
            mp.goto(f"{BASE}/#/dashboard", wait_until="networkidle")
            mp.wait_for_timeout(500)
            mp.screenshot(path=str(shots / f"{role}-mobile-dashboard.png"))
            mp.goto(f"{BASE}/#/economy-center", wait_until="networkidle")
            mp.wait_for_timeout(500)
            mp.screenshot(path=str(shots / f"{role}-mobile-economy.png"))
            # mobile horizontal-overflow assertion
            overflow = mp.evaluate(
                "document.documentElement.scrollWidth > "
                "document.documentElement.clientWidth + 2")
            check(not overflow, f"{role} mobile no horizontal overflow")
            if merrs:
                console_errors.append(f"{role}-mobile: {merrs[:3]}")
            mctx.close()
            ctx.close()
            print(f"[smoke] role={role} pages done")

        # ============ owner interaction assertions ============
        print("[smoke] owner interaction assertions")
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{
            "name": "cc_session", "value": sessions["owner"],
            "url": BASE, "httpOnly": True, "sameSite": "Lax"}])
        page = ctx.new_page()
        ierrs: list[str] = []
        attach(page, "owner-interact", ierrs)

        # ---- 1. Case lifecycle ----
        page.goto(f"{BASE}/#/economy-center/cases",
                  wait_until="networkidle")
        page.wait_for_timeout(800)
        case_title = "UI smoke case"
        page.fill("input[placeholder='Название дела']", case_title)
        page.click("button:has-text('Создать')")
        page.wait_for_timeout(1000)
        # find created case id via API
        resp = page.request.get(BASE + "/api/economy-center/cases")
        case_id = None
        if resp.status == 200:
            for c in resp.json().get("items", []):
                if c.get("title") == case_title:
                    case_id = c["id"]
        check(case_id is not None, "case created via UI")

        if case_id is not None:
            # open the created case row in the UI
            row = page.locator(".cc-table tbody tr",
                               has_text=case_title).first
            check(row.count() > 0, "created case visible in list")
            if row.count():
                row.click()
                page.wait_for_timeout(800)
            check(page.locator("text=Хронология").count() > 0,
                  "case detail opened")

            def set_status(to_label: str, resolution: str | None = None):
                page.click(f"button:has-text('→ {to_label}')")
                page.wait_for_timeout(400)
                modal = page.locator(".cc-modal")
                check(modal.count() > 0, f"status modal for {to_label}")
                if resolution is not None:
                    ta = modal.locator("textarea").first
                    check(ta.count() > 0,
                          f"resolution input shown for {to_label}")
                    if ta.count():
                        ta.fill(resolution)
                modal.locator("button:has-text('Подтвердить')").click()
                page.wait_for_timeout(1000)

            # new -> reviewing
            set_status("На проверке")
            check(page.locator("text=На проверке").count() > 0,
                  "case status -> reviewing")

            # invalid ledger evidence rejection (client-side)
            page.click("button:has-text('Заметка/доказательство')")
            page.wait_for_timeout(400)
            modal = page.locator(".cc-modal")
            modal.locator("select").first.select_option("ledger")
            modal.locator("textarea").first.fill("bad ledger note")
            modal.locator("button:has-text('Добавить')").click()
            page.wait_for_timeout(400)
            check(page.locator(".cc-modal .error-box").count() > 0,
                  "ledger evidence without refs rejected in UI")
            # backend-level rejection too
            resp = page.request.post(
                BASE + f"/api/economy-center/cases/{case_id}/notes",
                data=json.dumps({
                    "note": "bad", "evidence_class": "ledger",
                    "entry_ids": [], "tx_ids": [], "operation_ids": [],
                    "external_ref": ""}),
                headers={"x-cc-request": "1",
                         "content-type": "application/json"})
            check(resp.status in (400, 422),
                  f"ledger evidence without refs rejected by API "
                  f"(got {resp.status})")

            # valid ledger evidence note (tx_ids reference real fixture tx)
            modal.locator("input").nth(2).fill("tx-smoke-1")  # tx_ids field
            modal.locator("button:has-text('Добавить')").click()
            page.wait_for_timeout(1000)
            check(page.locator("text=Заметка добавлена").count() > 0
                  or page.locator(".cc-toast").count() > 0,
                  "ledger evidence note accepted")
            # external evidence note with ref
            page.click("button:has-text('Заметка/доказательство')")
            page.wait_for_timeout(400)
            modal = page.locator(".cc-modal")
            modal.locator("select").first.select_option("external")
            modal.locator("textarea").first.fill("external evidence note")
            # external_ref is the 3rd input in the form grid order:
            # fields: note(textarea), class(select), ext_ref(input),
            # then ledger-only inputs hidden for external.
            modal.locator(".cc-form-grid input").first.fill(
                "discord-msg://abc123")
            modal.locator("button:has-text('Добавить')").click()
            page.wait_for_timeout(1000)
            check(page.locator("text=внешнее").count() > 0,
                  "external evidence note in timeline")
            page.screenshot(path=str(shots / "owner-case-lifecycle.png"))

            # reviewing -> resolved with resolution comment
            set_status("Решено", resolution="smoke resolution ok")
            check(page.locator("text=Решено").count() > 0,
                  "case status -> resolved")
            check(page.locator("text=smoke resolution ok").count() > 0,
                  "resolution comment stored in timeline")

            # export via API + UI popup
            resp = page.request.get(
                BASE + f"/api/economy-center/cases/{case_id}/export")
            check(resp.status == 200, "case export API 200")
            if resp.status == 200:
                body = resp.json()
                check(str(case_id) in json.dumps(body)
                      or body.get("case", {}).get("id") == case_id,
                      "case export contains case data")
            try:
                with page.expect_popup(timeout=4000) as pop:
                    page.click("button:has-text('Экспорт')")
                popup = pop.value
                popup.wait_for_load_state("domcontentloaded")
                popup.close()
                check(True, "case export opens report")
            except Exception:
                check(False, "case export opens report")

            # deep link opens the same case detail directly
            page.goto(f"{BASE}/#/economy-center/cases/{case_id}",
                      wait_until="networkidle")
            page.wait_for_timeout(800)
            check(page.locator(f"text=Дело #{case_id}").count() > 0,
                  "deep link to case detail")

        # ---- 2. Player Finance: direct Discord ID + nickname ----
        page.goto(f"{BASE}/#/economy-center/player",
                  wait_until="networkidle")
        page.wait_for_timeout(600)
        pid = "200000000000000001"
        page.fill("input[placeholder*='Ник или Discord ID']", pid)
        page.click("button:has-text('Найти')")
        page.wait_for_timeout(1200)
        check(page.locator("text=Балансы и сверка").count() > 0,
              "direct Discord ID lookup renders finance")
        check(page.locator("text=SmokePlayerOne").count() > 0,
              "player name shown for direct ID")
        # nickname search -> picker -> exact id resolution
        page.fill("input[placeholder*='Ник или Discord ID']",
                  "SmokePlayerTwo")
        page.wait_for_timeout(900)
        cand = page.locator(".cc-picker-item", has_text="SmokePlayerTwo")
        check(cand.count() > 0, "nickname search shows candidate")
        if cand.count():
            cand.first.click()
            page.wait_for_timeout(1200)
            check(page.locator("text=SmokePlayerTwo").count() > 0,
                  "candidate selection resolves player")
        page.screenshot(path=str(shots / "owner-player-finance.png"))

        # ---- 3. Explorer: filters + pagination + group completeness ----
        page.goto(f"{BASE}/#/economy-center/explorer",
                  wait_until="networkidle")
        page.wait_for_timeout(1000)
        # pagination: >50 fixture rows -> "Загрузить ещё"
        more = page.locator("button:has-text('Загрузить ещё')")
        check(more.count() > 0, "explorer pagination control present")
        if more.count():
            before_txt = page.locator("text=Записей журнала").inner_text()
            more.first.click()
            page.wait_for_timeout(1200)
            after_txt = page.locator("text=Записей журнала").inner_text()
            check(before_txt != after_txt,
                  "explorer pagination loads more rows")
        # tx_id-only filter -> complete group
        inputs = page.locator(".cc-explorer-filters input")
        inputs.nth(1).fill("tx-smoke-2")  # tx_id field
        page.click(".cc-explorer-filters button:has-text('Найти')")
        page.wait_for_timeout(1000)
        check(page.locator("text=полная группа").count() > 0,
              "tx_id-only filter marks group complete")
        # add user filter -> group becomes partial
        inputs.nth(0).fill("200000000000000001")  # user_id field
        page.click(".cc-explorer-filters button:has-text('Найти')")
        page.wait_for_timeout(1000)
        check(page.locator("text=частичная выборка").count() > 0,
              "extra filter marks group partial")
        # reset + source filter from observed values
        page.click(".cc-explorer-filters button:has-text('Сброс')")
        page.wait_for_timeout(800)
        page.locator(".cc-explorer-filters select").nth(1).select_option(
            "admin.grant")
        page.click(".cc-explorer-filters button:has-text('Найти')")
        page.wait_for_timeout(1000)
        check(page.locator("text=Записей журнала: 1").count() > 0,
              "source filter narrows to grant entry")
        page.screenshot(path=str(shots / "owner-explorer.png"))

        # ---- 4. Analytics period switching ----
        page.goto(f"{BASE}/#/economy-center/analytics",
                  wait_until="networkidle")
        page.wait_for_timeout(1200)
        check(page.locator(".cc-chart").count() > 0,
              "analytics charts render")
        check(page.locator("text=Оборотная масса").count() > 0,
              "analytics stat cards render")
        # period Select is the first select on the analytics page header
        period = page.locator("select").first
        with page.expect_response(
                lambda r: "/analytics?days=7" in r.url,
                timeout=8000) as resp_info:
            period.select_option("7")
        check(resp_info.value.status == 200,
              "analytics period switch -> days=7 API 200")
        page.wait_for_timeout(800)
        check(page.locator(".cc-chart-axis").count() > 0,
              "chart axis labels render")
        period.select_option("1")
        page.wait_for_timeout(1000)
        check(page.locator(".error-box").count() == 0,
              "analytics 24h no error state")
        page.screenshot(path=str(shots / "owner-analytics.png"))

        # ---- 5. Players search sanity ----
        page.goto(f"{BASE}/#/players", wait_until="networkidle")
        page.wait_for_timeout(600)
        page.fill("input[placeholder*='Поиск'], input.cc-search", "Smoke")
        page.wait_for_timeout(1000)
        check(page.locator("text=SmokePlayerOne").count() > 0,
              "players search finds fixture")
        page.screenshot(path=str(shots / "owner-players-search.png"))

        if ierrs:
            console_errors.append(f"owner-interact: {ierrs[:5]}")
        ctx.close()
        browser.close()

    print(f"[smoke] screenshots -> {shots}")
    if console_errors:
        print("[smoke] CONSOLE/NETWORK issues:")
        for e in console_errors[:40]:
            print("  ", e)
    if failures:
        print("[smoke] FAILURES:")
        for f in failures:
            print("  ", f)
    if not failures and not console_errors:
        print("[smoke] ALL CLEAN")
    return failures + [f"console/network: {e}" for e in console_errors]


if __name__ == "__main__":
    raise SystemExit(main())
