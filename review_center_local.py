"""Local Quiz Review Center launcher — zero-config, localhost only.

Starts an embedded PostgreSQL (pgserver), the Control Center API +
panel on http://127.0.0.1:8790, mints a LOCAL-ONLY owner session
(HMAC with a locally generated secret — never used in prod), syncs
all review bundles, opens the browser.

Local-only auth: the session token is generated here with a secret
stored in .review_cc_secret (gitignored). No Discord OAuth involved.
This bypass exists ONLY in this launcher — production auth is
untouched.

Run:  python review_center_local.py
Stop: Ctrl+C
"""
from __future__ import annotations

import asyncio
import os
import secrets
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PGDATA = ROOT / ".review_pgdata"
SECRET_FILE = ROOT / ".review_cc_secret"
PORT = 8790
GUILD_ID = 1196165488565289012  # prod guild — review scoping
BASE = f"http://127.0.0.1:{PORT}"


def _env() -> None:
    if not SECRET_FILE.is_file():
        SECRET_FILE.write_text(secrets.token_urlsafe(48),
                               encoding="utf-8")
    os.environ.setdefault("DATABASE_URL", "")  # replaced below
    os.environ["CONTROL_CENTER_SESSION_SECRET"] = \
        SECRET_FILE.read_text().strip()
    os.environ["PUBLIC_BASE_URL"] = BASE
    os.environ["COOKIE_SECURE"] = "false"
    os.environ["CONTROL_CENTER_GUILD_ID"] = str(GUILD_ID)
    os.environ["BOT_OWNER_ID"] = "1"
    os.environ["OWNER_IDS"] = "1"
    os.environ["ECONOMY_MONITOR_INTERVAL_SECONDS"] = "0"


async def _main() -> int:
    _env()
    # Reuse an already-running postgres on this pgdata if present
    # (pg_ctl start can time out on Windows AV locks while the
    # server actually comes up — postmaster.pid has the port).
    uri = None
    pid_file = PGDATA / "postmaster.pid"
    if pid_file.is_file():
        try:
            lines = pid_file.read_text().splitlines()
            port = int(lines[3].strip())
            import asyncpg as _apg
            try:
                c = await _apg.connect(
                    f"postgresql://postgres@127.0.0.1:{port}/postgres",
                    timeout=3)
                await c.close()
            except Exception:  # noqa: BLE001
                port = 0
            if port:
                uri = f"postgresql://postgres@127.0.0.1:{port}/postgres"
                print(f"reusing postgres on port {port}")
        except Exception:  # noqa: BLE001, S110
            pass
    if uri is None:
        import pgserver
        srv = pgserver.get_server(str(PGDATA))
        uri = srv.get_uri()
    os.environ["DATABASE_URL"] = uri
    # config.py reads env at import — rebind after env is set
    import config
    config.DATABASE_URL = uri
    import storage.db as dbmod
    dbmod.DATABASE_URL = uri

    import uvicorn

    from control_center.main import create_app
    app = create_app()

    # Local-only login bridge: exists ONLY in this launcher process.
    # GET /__local_login?t=<minted-token> sets the session cookie and
    # redirects into the panel. Production create_app has no such
    # route — the env flag is never set there.
    session_token_holder: dict[str, str] = {}

    class _LocalLogin:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and \
                    scope.get("path") == "/__local_login":
                from urllib.parse import parse_qs
                qs = parse_qs(
                    scope.get("query_string", b"").decode())
                t = (qs.get("t") or [""])[0]
                from control_center import security as _sec
                ok = bool(t) and (
                    t == session_token_holder.get("token", "")
                    or _sec.verify_session(t) is not None)
                if ok:
                    want = t
                    await send({
                        "type": "http.response.start", "status": 302,
                        "headers": [
                            (b"location", b"/#/quiz-review"),
                            (b"set-cookie",
                             f"cc_session={want}; Path=/; "
                             "HttpOnly; SameSite=Lax".encode()),
                        ]})
                    await send({"type": "http.response.body",
                                "body": b""})
                    return
                await send({
                    "type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body",
                            "body": b"forbidden"})
                return
            await self.inner(scope, receive, send)

    app = _LocalLogin(app)

    config_obj = uvicorn.Config(
        app, host="127.0.0.1", port=PORT, log_level="warning",
        lifespan="on")
    server = uvicorn.Server(config_obj)
    task = asyncio.create_task(server.serve())

    # wait for readiness
    import httpx
    for _ in range(120):
        try:
            async with httpx.AsyncClient(
                    base_url=BASE, timeout=2) as c:
                if (await c.get("/api/quiz-library/packs")).status_code \
                        in (401, 200):
                    break
        except Exception:  # noqa: BLE001, S110
            pass
        await asyncio.sleep(0.5)

    # local-only owner session
    from control_center import security
    token = security.issue_session({
        "sub": "1", "username": "local-owner", "avatar": "",
        "guild_id": GUILD_ID, "role": "owner",
    }, ttl=12 * 3600)
    session_token_holder["token"] = token
    cookie = {"cc_session": token}

    async with httpx.AsyncClient(base_url=BASE, timeout=None,
                                 cookies=cookie) as c:
        try:
            v = await c.get("/api/quiz-review/views")
            already = int((v.json().get("views") or {})
                          .get("all", {}).get("questions") or 0) > 1000
        except Exception:  # noqa: BLE001
            already = False
        if already:
            print("sync-bundles: skipped (catalog already indexed)")
        else:
            try:
                r = await c.post("/api/quiz-review/sync-bundles")
                j = r.json() if r.headers.get(
                    "content-type", "").startswith(
                        "application/json") else {}
                print("sync-bundles:", r.status_code,
                      f"{len(j.get('indexed', []))} bundles, "
                      f"{len(j.get('errors', []))} errors")
            except Exception as e:  # noqa: BLE001
                print("sync-bundles failed:", type(e).__name__, e)
        try:
            r = await c.post("/api/quiz-review/sync-prod")
            print("sync-prod:", r.status_code, r.text[:200])
        except Exception as e:  # noqa: BLE001
            print("sync-prod failed:", type(e).__name__, e)

    url = f"{BASE}/__local_login?t={token}"
    print(f"\nQuiz Review Center: {url}\n"
          f"(local owner session, 12h — no Discord login needed)\n"
          "Press Ctrl+C to stop.\n")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        await task
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(_main()))
    except KeyboardInterrupt:
        pass
