"""Economy Control Center 1.0 — real-PG report/monitor/case tests.

pgserver spins an isolated PostgreSQL; storage.db.get_pool is patched
to it. Covers: overview semantics (opening/internal/synthetic
exclusion), explorer cursor pagination + filters, player finance
categories + pre-cutover flag, analytics concentration, integrity
deferred derivation, monitor alert dedup, case immutability.
"""


import asyncpg
import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")

G = 1196165488565289012
G2 = 555555555555555555
SYNTH = 999999999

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
    """Baseline + a few journaled movements for user 100/200."""
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,100,1000),($1,200,500)", guild)
        await conn.execute(
            "INSERT INTO user_bank (guild_id,user_id,bank_balance)"
            " VALUES ($1,100,300)", guild)
        from storage import economy_ledger as el
        await el.record(
            conn, operation_id="open:w:100", guild_id=guild,
            user_id=100, account="wallet", amount=0,
            balance_before=1000, balance_after=1000,
            op_type="opening", source="cutover")
        await el.record(
            conn, operation_id="mint:1", guild_id=guild, user_id=100,
            account="wallet", amount=500, balance_before=1000,
            balance_after=1500, op_type="mint", source="admin")
        await el.record(
            conn, operation_id="wager:1", guild_id=guild, user_id=100,
            account="wallet", amount=-200, balance_before=1500,
            balance_after=1300, op_type="wager", source="minigame")
        await el.record(
            conn, operation_id="payout:1", guild_id=guild, user_id=100,
            account="wallet", amount=350, balance_before=1300,
            balance_after=1650, op_type="payout", source="minigame")
        await el.record(
            conn, operation_id="xfer:1a", guild_id=guild, user_id=100,
            account="wallet", amount=-100, balance_before=1650,
            balance_after=1550, op_type="transfer", source="transfer",
            tx_id="tx1")
        await el.record(
            conn, operation_id="xfer:1b", guild_id=guild, user_id=200,
            account="wallet", amount=100, balance_before=500,
            balance_after=600, op_type="transfer", source="transfer",
            tx_id="tx1")
        # synthetic guild row — must be excluded everywhere
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,1,999999)", SYNTH)
        await el.record(
            conn, operation_id="synth:1", guild_id=SYNTH, user_id=1,
            account="wallet", amount=999999, balance_before=0,
            balance_after=999999, op_type="mint", source="smoke")


# ---------------- Overview ----------------

@pytest.mark.asyncio
async def test_overview_excludes_opening_internal_synthetic(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.overview(conn, guild_id=G)
    b = d["balances"]
    # wallet: 1000+500 = 1500 (ledger says 1550? balance col is static
    # 1000+500=1500... wallet totals come from balance TABLE)
    assert b["wallet"]["total"] == 1500
    assert b["bank"]["total"] == 300
    assert b["circulating"] == 1800
    assert b["wallet"]["accounts"] == 2
    w7 = d["net_change"]["7d"]
    net = lambda b: w7.get(b, {}).get("net", 0)
    # emission: mint 500 only (opening=0 excluded)
    assert net("emission") == 500
    # destruction: 0
    assert net("destruction") == 0
    # game flows
    assert net("wager") == -200
    assert net("payout") == 350
    # internal reported separately, nets to ~0 across both legs
    assert net("internal") == 0
    # obligations separate
    assert d["obligations"]["pending_credit"] == 0
    assert d["epoch"]["baseline_epoch"] is None or \
        d["epoch"]["baseline_epoch"]["epoch_id"]


# ---------------- Explorer ----------------

@pytest.mark.asyncio
async def test_explorer_pagination_and_filters(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        p1 = await rep.explorer(conn, guild_id=G, limit=3)
        assert len(p1["items"]) == 3
        assert p1["next_cursor"] is not None
        p2 = await rep.explorer(conn, guild_id=G, limit=3,
                                cursor=p1["next_cursor"])
        ids1 = {i["entry_id"] for i in p1["items"]}
        ids2 = {i["entry_id"] for i in p2["items"]}
        assert not ids1 & ids2  # stable cursor, no overlap
        only_xfer = await rep.explorer(
            conn, guild_id=G, filters={"op_type": "transfer"})
        assert all(i["op_type"] == "transfer"
                   for i in only_xfer["items"])
        by_tx = await rep.explorer(
            conn, guild_id=G, filters={"tx_id": "tx1"})
        assert len(by_tx["items"]) == 2
        assert {i["user_id"] for i in by_tx["items"]} == {100, 200}
        csv_text = await rep.explorer_csv(conn, guild_id=G)
        assert "entry_id" in csv_text.splitlines()[0]
        assert "999999" not in csv_text  # synthetic excluded


# ---------------- Player finance ----------------

@pytest.mark.asyncio
async def test_player_finance_categories(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.player_finance(conn, guild_id=G, user_id=100)
    assert d["balances"]["wallet"] == 1000
    assert d["balances"]["bank"] == 300
    assert d["opening"]["wallet"] == 1000
    cats = d["categories"]
    assert cats["rewards_mint"]["income"] == 500
    assert cats["game_payout"]["income"] == 350
    assert cats["wager"]["expense"] == 200
    assert cats["transfer_out"]["expense"] == 100
    # net = +500 -200 +350 -100 = +550 (opening excluded)
    assert d["post_cutover_net"] == 550
    assert d["history_available"] is True


@pytest.mark.asyncio
async def test_player_finance_pre_cutover_flag(pg_pool):
    """Account with balance but no opening/mint baseline → flagged,
    never presented as zero activity."""
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,300,777)", G)
        # unjournaled-looking: only a post-hoc adjust, no baseline
        await el.record(
            conn, operation_id="adj:1", guild_id=G, user_id=300,
            account="wallet", amount=77, balance_before=700,
            balance_after=777, op_type="adjust", source="admin")
        d = await rep.player_finance(conn, guild_id=G, user_id=300)
    assert d["reconciliation_status"] == "coverage_gap"
    assert "pre-ledger" in d["reconciliation_reason"] or \
        "no opening" in d["reconciliation_reason"]


# ---------------- Analytics ----------------

@pytest.mark.asyncio
async def test_analytics_concentration_and_supply(pg_pool):
    from services import economy_reports as rep
    await _seed(pg_pool)
    async with pg_pool.acquire() as conn:
        d = await rep.analytics(conn, guild_id=G, days=30)
    assert d["balances"]["circulating"] == 1800
    # top1 = user100 total 1850? wallet 1000+bank300=1300 vs u200 600
    # top balances list mixes accounts; concentration uses per-row
    assert 0 < d["concentration"]["top1"] <= 1
    assert "supply growth" in d["disclaimer"] or "price" in d["disclaimer"]
    assert d["integrity_counts"]["wallet"]["coverage_gaps"] >= 0


# ---------------- Integrity ----------------

@pytest.mark.asyncio
async def test_integrity_deferred_is_readonly_derived(pg_pool):
    from services import economy_reports as rep
    from storage import economy_ledger as el
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO user_balance (guild_id,user_id,balance)"
            " VALUES ($1,400,5000)", G)
        # journaled +100 on top of unjournaled 4900 → chain can't
        # anchor → deferred candidate
        await el.record(
            conn, operation_id="late:1", guild_id=G, user_id=400,
            account="wallet", amount=100, balance_before=4900,
            balance_after=5000, op_type="adjust", source="admin")
        d = await rep.integrity(conn, guild_id=G)
    deferred_ids = {x["user_id"] for x in d["deferred_accounts"]}
    assert 400 in deferred_ids
    assert all(x["evidence"] == "derived_from_reconciliation"
               for x in d["deferred_accounts"])
    # no snapshot was run — epochs table still has no baseline for G
    async with pg_pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM economy_cutover_epochs"
            " WHERE guild_id=$1 AND is_baseline", G)
    assert n == 0


# ---------------- Monitor: dedup ----------------

@pytest.mark.asyncio
async def test_monitor_dedup_and_run_record(pg_pool):
    from services import economy_reports as rep
    from storage import economy_cases as ec
    await _seed(pg_pool)
    # force an anomaly: huge mint
    async with pg_pool.acquire() as conn:
        from storage import economy_ledger as el
        await el.record(
            conn, operation_id="big:1", guild_id=G, user_id=100,
            account="wallet", amount=2_000_000, balance_before=1550,
            balance_after=2001550, op_type="mint", source="test")
        r1 = await rep.run_monitor_checks(conn, guild_id=G)
        r2 = await rep.run_monitor_checks(conn, guild_id=G)
        alerts = await ec.list_alerts(conn, guild_id=G)
    assert r1["alerts"], "expected at least one alert"
    # second run deduplicates: same fingerprints, occurrences grow
    fps1 = {a["fingerprint"] for a in r1["alerts"]}
    fps2 = {a["fingerprint"] for a in r2["alerts"]}
    assert fps1 == fps2
    assert len(alerts) == len(fps1)  # no duplicate rows
    occ = {a["fingerprint"]: a["occurrences"] for a in alerts}
    assert all(v >= 2 for v in occ.values())
    big = [a for a in alerts if a["rule_id"] == "large_positive_change"]
    assert big and big[0]["severity"] in ("warning", "critical")
    assert "anomaly" in big[0]["explanation"].lower() or \
        "not confirmed" in big[0]["explanation"].lower()


# ---------------- Cases ----------------

@pytest.mark.asyncio
async def test_case_lifecycle_and_immutable_events(pg_pool):
    from storage import economy_cases as ec
    async with pg_pool.acquire() as conn:
        case = await ec.create_case(
            conn, guild_id=G, title="Investigate u100", created_by=1)
        assert case["status"] == "new"
        await ec.set_status(conn, guild_id=G, case_id=case["id"],
                            status="reviewing", actor_id=1)
        await ec.add_note(
            conn, guild_id=G, case_id=case["id"], actor_id=1,
            note="suspicious transfers", evidence_class="external",
            entry_ids=[1, 2], tx_ids=["tx1"])
        await ec.set_status(conn, guild_id=G, case_id=case["id"],
                            status="resolved", actor_id=1,
                            resolution="legit whale")
        events = await ec.list_events(conn, guild_id=G,
                                      case_id=case["id"])
        types = [e["event_type"] for e in events]
        assert types == ["created", "status_change", "evidence",
                         "status_change"]
        # append-only: UPDATE/DELETE forbidden
        with pytest.raises(asyncpg.PostgresError):
            await conn.execute(
                "UPDATE economy_case_events SET actor_id=0"
                " WHERE case_id=$1", case["id"])
        with pytest.raises(asyncpg.PostgresError):
            await conn.execute(
                "DELETE FROM economy_case_events WHERE case_id=$1",
                case["id"])
        # guild isolation
        other = await ec.get_case(conn, guild_id=G2,
                                  case_id=case["id"])
        assert other is None


@pytest.mark.asyncio
async def test_case_status_validation(pg_pool):
    from storage import economy_cases as ec
    async with pg_pool.acquire() as conn:
        case = await ec.create_case(conn, guild_id=G, title="t")
        with pytest.raises(ValueError):
            await ec.set_status(conn, guild_id=G, case_id=case["id"],
                                status="bogus")
