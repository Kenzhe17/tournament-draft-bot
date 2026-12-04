"""Economy Control Center 1.0 — real-PG report/monitor/case/API tests.

pgserver spins an isolated PostgreSQL; storage.db.get_pool is patched
to it. Covers gate-closure regressions: snowflake serialization,
baseline supply reconstruction (supplemental openings excluded),
pre-cutover exclusion, per-player concentration, adjust split,
obligation unknown-marking, player per-account reconciliation,
monitor advisory-lock single-flight, evidence validation, rule
validation, API owner/guild enforcement.
"""

import asyncpg
import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")

G = 1196165488565289012
G2 = 555555555555555555
SYNTH = 999999999
BIG_USER = 803511102300455405  # 18-digit snowflake (>2^53)

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS user_balance (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    balance BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS user_bank (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    bank_balance BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_cc")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pg_pool(pg_uri):
    import storage.db as dbmod

    pool = await asyncpg.create_pool(pg_uri, min_size=2, max_size=8)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_DDL)
    prev_url = dbmod.DATABASE_URL
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    try:
        yield pool
    finally:
        dbmod._pool = None
        dbmod.DATABASE_URL = prev_url
        await pool.close()


@pytest_asyncio.fixture(autouse=True)
async def clean_tables(pg_pool):
    async with pg_pool.acquire() as conn:
        for t in ("user_balance", "user_bank"):
            await conn.execute(f"DELETE FROM {t}")
        for t in ("economy_ledger", "economy_ops",
                  "economy_cutover_epochs"):
            await conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        for t in ("economy_cases", "economy_case_events",
                  "economy_alerts", "economy_monitor_runs",
                  "economy_monitor_config"):
            await conn.execute(f"DROP TABLE IF EXISTS {t} CASCADE")
        from storage import economy_cases as ec
        from storage import economy_ledger as el
        await el.ensure_schema(conn)
        await ec.ensure_schema(conn)
    yield


async def _seed(pool, guild=G):
    """Baseline openings + journaled movements (game + internal +
    pre-cutover movement that must be excluded from post-cutover
    metrics)."""
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,100,1500),($1,200,600)", guild)
        await conn.execute(
            "INSERT INTO user_bank (guild_id,user_id,bank_balance)"
            " VALUES ($1,100,300)", guild)
        from storage import economy_ledger as el
        # PRE-CUTOVER movement (journaled before the snapshot)
        await el.record(
            conn, operation_id="pre:1", guild_id=guild, user_id=100,
            account="wallet", amount=400, balance_before=600,
            balance_after=1000, op_type="mint", source="admin")
        # Baseline openings (non-supplemental, tagged with the epoch)
        for uid, acct, bal, bb, ba in (
                (100, "wallet", 1000, 1000, 1000),
                (200, "wallet", 600, 600, 600),
                (100, "bank", 300, 300, 300)):
            await el.record(
                conn, operation_id=f"open:{acct}:{uid}",
                guild_id=guild, user_id=uid, account=acct, amount=0,
                balance_before=bal, balance_after=ba,
                op_type="opening", source="economy_ledger.snapshot",
                metadata={"epoch": "epoch:test", "supplemental": False})
        # The immutable cutover epoch — inserted AFTER the pre-cutover
        # entries so created_at ordering separates pre/post-cutover.
        await conn.execute(
            "INSERT INTO economy_cutover_epochs"
            " (epoch_id, guild_id, is_baseline)"
            " VALUES ('epoch:test', $1, true)", guild)
        # Post-cutover movements
        await el.record(
            conn, operation_id="mint:1", guild_id=guild, user_id=100,
            account="wallet", amount=500, balance_before=1000,
            balance_after=1500, op_type="mint", source="admin")
        await el.record(
            conn, operation_id="wager:1", guild_id=guild, user_id=100,
            account="wallet", amount=-200, balance_before=1500,
            balance_after=1300, op_type="wager",
            source="services.game_sessions")
        await el.record(
            conn, operation_id="payout:1", guild_id=guild, user_id=100,
            account="wallet", amount=350, balance_before=1300,
            balance_after=1650, op_type="payout",
            source="storage.bet_store.settle")
        await el.record(
            conn, operation_id="xfer:1a", guild_id=guild, user_id=100,
            account="wallet", amount=-100, balance_before=1650,
            balance_after=1550, op_type="transfer",
            source="user_balance_store.transfer_balance", tx_id="tx1")
        await el.record(
            conn, operation_id="xfer:1b", guild_id=guild, user_id=200,
            account="wallet", amount=100, balance_before=600,
            balance_after=700, op_type="transfer",
            source="user_balance_store.transfer_balance", tx_id="tx1")
        # Supplemental opening (must NOT add to baseline supply)
        await el.record(
            conn, operation_id="open:sup:100w", guild_id=guild,
            user_id=100, account="wallet", amount=0,
            balance_before=1550, balance_after=1550,
            op_type="opening", source="economy_ledger.snapshot",
            metadata={"epoch": "epoch:test", "supplemental": True})
        # synthetic guild — excluded everywhere
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,1,999999)", SYNTH)
        await el.record(
            conn, operation_id="synth:1", guild_id=SYNTH, user_id=1,
            account="wallet", amount=999999, balance_before=0,
            balance_after=999999, op_type="mint", source="smoke")


# ---------------- Overview / baseline ----------------

@pytest.mark.asyncio
async def test_overview_baseline_and_scope(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.overview(conn, guild_id=G)
    assert d["metrics_scope"] == "post_cutover"
    # baseline supply = 1000+600+300 = 1900 (supplemental excluded,
    # pre-cutover mint 400 excluded)
    assert d["baseline"]["supply"] == 1900
    assert d["baseline"]["opening_entries"] == 3
    w7 = d["net_change"]["7d"]
    net = lambda b: w7.get(b, {}).get("net", 0)
    # post-cutover only: mint 500 (pre-cutover 400 excluded)
    assert net("emission") == 500
    assert net("wager") == -200
    assert net("payout") == 350
    assert net("internal") == 0  # transfer legs cancel
    # obligations: tables absent -> unknown, NOT zero
    assert d["obligations"]["unknown"] is True
    assert d["obligations"]["pending_credit"] is None


@pytest.mark.asyncio
async def test_supply_ignores_supplemental_and_precutover(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.analytics(conn, guild_id=G, days=30)
    assert d["supply_available"] is True
    series = d["supply_series"]
    assert series, "expected supply series"
    # cumulative starts at baseline 1900 + post-cutover deltas only
    last = series[-1]["cumulative_supply"]
    # post-cutover net = +500-200+350-100+100 = +650 -> 2550
    assert last == 2550
    # per-PLAYER concentration: u100 = 1500+300=1800, u200=700
    # circulating = 2400+300? balances table: 1500+600+300=2400
    # top1 share = 1800/2400 = 0.75
    assert d["concentration"]["top1"] == pytest.approx(0.75, abs=0.01)
    assert d["top_players"][0]["user_id"] == 100
    # game flows only count game sources
    gf = {r["op_type"]: r["net"] for r in d["game_flows"]}
    assert gf.get("payout") == 350 and gf.get("wager") == -200


# ---------------- Explorer / snowflakes ----------------

@pytest.mark.asyncio
async def test_explorer_snowflake_and_csv(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        by_user = await rep.explorer(
            conn, guild_id=G, filters={"user_id": BIG_USER})
        assert by_user["items"] == []
        # insert a 19-digit user entry then fetch by exact id
        from storage import economy_ledger as el
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,42)", G, BIG_USER)
        await el.record(
            conn, operation_id="big:1", guild_id=G, user_id=BIG_USER,
            account="wallet", amount=42, balance_before=0,
            balance_after=42, op_type="mint", source="admin")
        r = await rep.explorer(
            conn, guild_id=G, filters={"user_id": BIG_USER})
        assert len(r["items"]) == 1
        assert r["items"][0]["user_id"] == BIG_USER  # exact, untruncated
        csv_text = await rep.explorer_csv(
            conn, guild_id=G, filters={"user_id": BIG_USER})
        assert str(BIG_USER) in csv_text
        assert "999999" not in csv_text


@pytest.mark.asyncio
async def test_csv_formula_injection(pg_pool):
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,1,10)", G)
        await el.record(
            conn, operation_id="inj:1", guild_id=G, user_id=1,
            account="wallet", amount=10, balance_before=0,
            balance_after=10, op_type="mint",
            source="=cmd|' /c calc'!A0")
        csv_text = await rep.explorer_csv(conn, guild_id=G)
    assert "'=cmd" in csv_text or '"\'=cmd' in csv_text \
        or "'=cmd" in csv_text.replace('"', '')


# ---------------- Player finance ----------------

@pytest.mark.asyncio
async def test_player_finance_recon_and_categories(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.player_finance(conn, guild_id=G, user_id=100)
    assert d["player_found"] is True
    # wallet: opening 1000 +500-200+350-100 = 1550 = balance? balance
    # table says 1500 — supplemental opening restates 1550? Our seeded
    # balance is 1500 but chain expects 1550 -> discrepancy. Adjust:
    # chain = open1000 +500-200+350-100 = 1550; balance row = 1500.
    assert d["reconciliation"]["wallet"]["status"] == "discrepancy"
    cats = d["categories"]
    assert cats["rewards_mint"]["income"] == 500
    assert cats["game_payout"]["income"] == 350
    assert cats["game_wager"]["expense"] == 200
    assert cats["transfer_out"]["expense"] == 100
    assert d["pre_cutover_history"] == "unavailable"


@pytest.mark.asyncio
async def test_player_finance_ok_and_missing(pg_pool):
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        # consistent account -> ok (opening alone is NOT enough:
        # chain must reconstruct balance)
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,300,100)", G)
        await el.record(
            conn, operation_id="o:300", guild_id=G, user_id=300,
            account="wallet", amount=0, balance_before=100,
            balance_after=100, op_type="opening",
            source="economy_ledger.snapshot",
            metadata={"supplemental": False})
        d_ok = await rep.player_finance(conn, guild_id=G, user_id=300)
        assert d_ok["reconciliation"]["wallet"]["status"] == "ok"
        # missing player
        d_none = await rep.player_finance(
            conn, guild_id=G, user_id=99999999999)
        assert d_none["player_found"] is False
        assert d_none["reconciliation"]["wallet"]["status"] \
            == "no_activity"


@pytest.mark.asyncio
async def test_player_finance_opening_alone_not_ok(pg_pool):
    """Opening exists but journaled chain doesn't reconstruct the
    balance -> NOT ok."""
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,301,999)", G)
        await el.record(
            conn, operation_id="o:301", guild_id=G, user_id=301,
            account="wallet", amount=0, balance_before=100,
            balance_after=100, op_type="opening",
            source="economy_ledger.snapshot",
            metadata={"supplemental": False})
        d = await rep.player_finance(conn, guild_id=G, user_id=301)
    assert d["reconciliation"]["wallet"]["status"] == "discrepancy"


# ---------------- Integrity / deferred ----------------

@pytest.mark.asyncio
async def test_integrity_deferred_readonly(pg_pool):
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,400,5000)", G)
        await el.record(
            conn, operation_id="late:1", guild_id=G, user_id=400,
            account="wallet", amount=100, balance_before=4900,
            balance_after=5000, op_type="adjust", source="admin")
        d = await rep.integrity(conn, guild_id=G)
    ids = {x["user_id"] for x in d["deferred_accounts"]}
    assert 400 in ids
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_cutover_epochs"
            " WHERE guild_id=$1 AND is_baseline", G)
    assert n == 0  # no snapshot side-effects


# ---------------- Monitor: lock, dedup, rules ----------------

@pytest.mark.asyncio
async def test_monitor_single_flight_and_dedup(pg_pool):
    from services import economy_reports as rep
    from storage import economy_cases as ec
    await _seed(pg_pool)
    # hold the advisory lock on a SECOND session -> pass on the first
    # conn must skip (advisory locks are per-session, cross-process)
    async with pg_pool.acquire() as conn2, conn2.transaction():
        got = await conn2.fetchval(
            "SELECT pg_try_advisory_xact_lock($1,$2)",
            726451, G % 2147483647)
        assert got
        async with pg_pool.acquire() as conn:
            r = await rep.run_monitor_checks(conn, guild_id=G)
            assert r["status"] == "skipped_locked"
    # an unjournaled post-cutover balance row -> coverage_gap alert
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,777,50)", G)
    # free lock -> real pass; second pass dedups
    async with pg_pool.acquire() as conn:
        r1 = await rep.run_monitor_checks(conn, guild_id=G)
        r2 = await rep.run_monitor_checks(conn, guild_id=G)
        alerts = await ec.list_alerts(conn, guild_id=G)
    assert r1["status"] in ("ok", "issues")
    assert {a["fingerprint"] for a in r1["alerts"]} == \
        {a["fingerprint"] for a in r2["alerts"]}
    assert len(alerts) == len(r1["alerts"])
    assert all(a["occurrences"] >= 2 for a in alerts)
    # seeded bank account has no journal -> coverage_gap alert exists
    assert any(a["rule_id"] == "coverage_gap_post_cutover"
               for a in alerts)


@pytest.mark.asyncio
async def test_rule_validation(pg_pool):
    from services import economy_reports as rep
    rep.validate_rule_thresholds(
        "large_positive_change",
        {"single_entry_amount": 50000, "severity": "critical"})
    with pytest.raises(ValueError):
        rep.validate_rule_thresholds("nope", {})
    with pytest.raises(ValueError):
        rep.validate_rule_thresholds(
            "large_positive_change", {"bogus_param": 1})
    with pytest.raises(ValueError):
        rep.validate_rule_thresholds(
            "repeated_refunds", {"window": "5y"})
    with pytest.raises(ValueError):
        rep.validate_rule_thresholds(
            "payout_wager_ratio", {"max_ratio": "high"})
    with pytest.raises(ValueError):
        rep.validate_rule_thresholds(
            "journal_anomaly", {"severity": "fatal"})


@pytest.mark.asyncio
async def test_baseline_epoch_anchoring(pg_pool):
    """Post-cutover openings (e.g. a new bank account's 0->0 baseline)
    must NEVER move the cutoff or inflate supply — both are anchored
    to the immutable epoch row, not to opening rows."""
    from services import economy_reports as rep
    from storage import economy_ledger as el
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d1 = await rep.overview(conn, guild_id=G)
        cutoff1 = d1["baseline"]["cutoff_entry_id"]
        supply1 = d1["baseline"]["supply"]
        # post-cutover movement, THEN an untagged bank opening
        await el.record(
            conn, operation_id="late:wager", guild_id=G, user_id=100,
            account="wallet", amount=-50, balance_before=1550,
            balance_after=1500, op_type="wager",
            source="services.game_sessions")
        await el.record(
            conn, operation_id="bankopen:9", guild_id=G, user_id=999,
            account="bank", amount=0, balance_before=0,
            balance_after=0, op_type="opening",
            source="user_bank_store")
        d2 = await rep.overview(conn, guild_id=G)
    assert d2["baseline"]["cutoff_entry_id"] == cutoff1
    assert d2["baseline"]["supply"] == supply1
    # the -50 wager sits BEFORE the new opening in entry_id order —
    # a cutoff derived from opening rows would have excluded it.
    assert d2["net_change"]["24h"]["wager"]["net"] == -250


@pytest.mark.asyncio
async def test_analytics_cumulative_supply(pg_pool):
    """cumulative_supply must equal baseline supply + ALL post-cutover
    signed deltas — not just the deltas inside the report window."""
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        a = await rep.analytics(conn, guild_id=G, days=90)
        cutoff = a["baseline"]["cutoff_entry_id"]
        net = await conn.fetchval(
            "SELECT COALESCE(SUM(amount),0) FROM economy_ledger"
            " WHERE guild_id=$1 AND op_type<>'opening'"
            " AND entry_id > $2", G, cutoff)
    expected = a["baseline"]["supply"] + int(net)
    assert a["supply_series"], "expected supply series"
    assert a["supply_series"][-1]["cumulative_supply"] == expected
    # every emitted point is non-decreasing-consistent with the
    # running total (exact integer math, no floats)
    assert all(isinstance(p["cumulative_supply"], int)
               for p in a["supply_series"])


# ---------------- Cases ----------------

@pytest.mark.asyncio
async def test_case_lifecycle_immutable(pg_pool):
    from storage import economy_cases as ec
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,1,10)", G)
        await el.record(
            conn, operation_id="ev:1", guild_id=G, user_id=1,
            account="wallet", amount=10, balance_before=0,
            balance_after=10, op_type="mint", source="admin")
        case = await ec.create_case(
            conn, guild_id=G, title="Investigate", created_by=1)
        await ec.set_status(conn, guild_id=G, case_id=case["id"],
                            status="reviewing", actor_id=1)
        await ec.add_note(
            conn, guild_id=G, case_id=case["id"], actor_id=1,
            note="ledger evidence", evidence_class="ledger",
            entry_ids=[1], tx_ids=[])
        await ec.add_note(
            conn, guild_id=G, case_id=case["id"], actor_id=1,
            note="external screenshot", evidence_class="external")
        events = await ec.list_events(conn, guild_id=G,
                                      case_id=case["id"])
        assert [e["event_type"] for e in events] == [
            "created", "status_change", "evidence", "note"]
        with pytest.raises(asyncpg.PostgresError):
            await conn.execute(
                "UPDATE economy_case_events SET actor_id=0"
                " WHERE case_id=$1", case["id"])
        with pytest.raises(asyncpg.PostgresError):
            await conn.execute(
                "DELETE FROM economy_case_events WHERE case_id=$1",
                case["id"])
        assert await ec.get_case(conn, guild_id=G2,
                                 case_id=case["id"]) is None


@pytest.mark.asyncio
async def test_case_evidence_validation(pg_pool):
    from storage import economy_cases as ec
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,1,10),($2,2,20)", G, G2)
        await el.record(
            conn, operation_id="g1:1", guild_id=G, user_id=1,
            account="wallet", amount=10, balance_before=0,
            balance_after=10, op_type="mint", source="admin")
        await el.record(
            conn, operation_id="g2:1", guild_id=G2, user_id=2,
            account="wallet", amount=20, balance_before=0,
            balance_after=20, op_type="mint", source="admin")
        case = await ec.create_case(conn, guild_id=G, title="t")
        # cross-guild entry_id (g2's entry) must be rejected for G
        g2_entry = await conn.fetchval(
            "SELECT entry_id FROM economy_ledger"
            " WHERE guild_id=$1", G2)
        with pytest.raises(ValueError):
            await ec.add_note(
                conn, guild_id=G, case_id=case["id"], actor_id=1,
                note="x", evidence_class="ledger",
                entry_ids=[int(g2_entry)])
        # fabricated id rejected
        with pytest.raises(ValueError):
            await ec.add_note(
                conn, guild_id=G, case_id=case["id"], actor_id=1,
                note="x", evidence_class="ledger", entry_ids=[999999])
        # external class with refs rejected
        with pytest.raises(ValueError):
            await ec.add_note(
                conn, guild_id=G, case_id=case["id"], actor_id=1,
                note="x", evidence_class="external", entry_ids=[1])
        # ledger class without refs rejected
        with pytest.raises(ValueError):
            await ec.add_note(
                conn, guild_id=G, case_id=case["id"], actor_id=1,
                note="x", evidence_class="ledger")


# ---------------- API security ----------------

async def _api_client(app):
    """ASGI client on the SAME event loop as pg_pool (TestClient would
    spawn a foreign loop and break asyncpg connections)."""
    import httpx
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t")



@pytest.fixture
def api_app(pg_pool, monkeypatch):
    """FastAPI app with econ schema flag on and owner session."""
    monkeypatch.setenv("CONTROL_CENTER_GUILD_ID", str(G))
    import control_center.config as cc_config
    monkeypatch.setattr(cc_config, "PANEL_GUILD_ID", G)
    from control_center.main import create_app
    app = create_app()
    app.state.econ_schema_ok = True
    return app


def _panel_user(role="owner", guild=G, uid=1):
    from control_center.auth import PanelUser
    return PanelUser(
        {"sub": str(uid), "username": "t", "avatar": "",
         "guild_id": guild, "role": role}, {"*"} if role == "owner"
        else set())


@pytest.mark.asyncio
async def test_api_owner_only_and_guild_scope(api_app, pg_pool):
    from control_center.auth import current_user

    await _seed(pg_pool)
    async with await _api_client(api_app) as c:
        api_app.dependency_overrides[current_user] =             lambda: _panel_user(role="admin")
        r = await c.get("/api/economy-center/overview")
        assert r.status_code == 403
        api_app.dependency_overrides[current_user] =             lambda: _panel_user(role="owner", guild=G2)  # wrong guild
        r = await c.get("/api/economy-center/overview")
        assert r.status_code == 403
        api_app.dependency_overrides[current_user] =             lambda: _panel_user(role="owner", guild=G)
        r = await c.get("/api/economy-center/overview")
        assert r.status_code == 200
        body = r.json()
        # snowflakes serialized as strings
        assert isinstance(body["guild_id"], str)
        assert body["guild_id"] == str(G)
    api_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_snowflake_passthrough(api_app, pg_pool):
    from control_center.auth import current_user
    from storage import economy_ledger as el

    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,$2,42)", G, BIG_USER)
        await el.record(
            conn, operation_id="api:big", guild_id=G, user_id=BIG_USER,
            account="wallet", amount=42, balance_before=0,
            balance_after=42, op_type="mint", source="admin")
    api_app.dependency_overrides[current_user] = lambda: _panel_user()
    async with await _api_client(api_app) as c:
        r = await c.get(f"/api/economy-center/player/{BIG_USER}")
        assert r.status_code == 200
        body = r.json()
        assert body["user_id"] == str(BIG_USER)
        assert body["balances"]["wallet"] == 42
        r2 = await c.get("/api/economy-center/explorer",
                         params={"user_id": str(BIG_USER)})
        assert r2.status_code == 200
        assert r2.json()["items"][0]["user_id"] == str(BIG_USER)
        r3 = await c.get("/api/economy-center/player/notanumber")
        assert r3.status_code == 422
    api_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_fail_closed_without_schema(pg_pool):
    from control_center.auth import current_user
    from control_center.main import create_app

    app = create_app()
    app.state.econ_schema_ok = False  # simulate migration failure
    app.dependency_overrides[current_user] = lambda: _panel_user()
    async with await _api_client(app) as c:
        r = await c.get("/api/economy-center/overview")
        assert r.status_code == 503
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_readiness_healthcheck(api_app, pg_pool, monkeypatch):
    """GET /api/health/ready -> 200 only when config+DB+schema+guild
    are all available; 503 otherwise (orchestrator probe)."""
    import control_center.routers.system_api as sysapi

    async def _fake_status():
        return []

    monkeypatch.setattr(sysapi.store, "list_service_status",
                        _fake_status)
    monkeypatch.setattr(sysapi.config, "missing_required",
                        list)
    async with await _api_client(api_app) as c:
        api_app.state.econ_schema_ok = True
        r = await c.get("/api/health/ready")
        assert r.status_code == 200, r.text
        assert r.json()["ready"] is True
        # schema migration failed -> 503
        api_app.state.econ_schema_ok = False
        r = await c.get("/api/health/ready")
        assert r.status_code == 503
        api_app.state.econ_schema_ok = True
        # explicit guild config missing -> 503
        monkeypatch.setattr(sysapi.config, "PANEL_GUILD_ID", 0)
        r = await c.get("/api/health/ready")
        assert r.status_code == 503
        # DB down -> 503
        monkeypatch.setattr(sysapi.config, "PANEL_GUILD_ID", G)
        async def _boom():
            raise RuntimeError("db down")
        monkeypatch.setattr(sysapi.store, "list_service_status", _boom)
        r = await c.get("/api/health/ready")
        assert r.status_code == 503
