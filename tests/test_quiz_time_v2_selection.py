"""Unit tests — Quiz Time V2 selection core & fingerprint (Agent 09).

Pure, no DB: modes, filters, counts, snapshot/digest, seeded
reproducibility bounds, fingerprint spec qt2-fp/1.
"""
from __future__ import annotations

import pytest

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.selection import core as SC
from services.quiz_time.v2.selection import fingerprint as FP


# ---------------------------------------------------------------- helpers


def q(key: str, *, text: str = "2+2?", aliases=("4",),
      ordinal: int = 1, theme: str = "Math", rnd: str = "R1",
      media: tuple = (), answer_kind=C.AnswerKind.ALIASES,
      phases_extra: tuple = ()) -> C.QuestionIR:
    items = [C.ContentItem(kind=C.ItemKind.TEXT, value=text)]
    items.extend(media)
    phases = [C.Phase(kind=C.PhaseKind.QUESTION, items=tuple(items))]
    phases.extend(phases_extra)
    return C.QuestionIR(
        question_key=key, ordinal=ordinal,
        phases=tuple(phases),
        answer=C.AnswerSpec(kind=answer_kind, aliases=tuple(aliases)),
        theme_name=theme, round_name=rnd, status="active")


def img(asset_key: str, value: str = "") -> C.ContentItem:
    return C.ContentItem(kind=C.ItemKind.IMAGE, value=value,
                         asset_key=asset_key)


def asset(key: str, sha: str = "") -> C.AssetManifestEntry:
    return C.AssetManifestEntry(
        key=key, kind=C.ItemKind.IMAGE, sha256=sha,
        status=C.AssetStatus.STORED)


def cand(key: str, *, pack: int = 1, rev: int = 10, ordinal: int = 1,
         theme: str = "Math", rnd: str = "R1", fp: str = "",
         fpv: str = FP.FINGERPRINT_VERSION,
         unsupported: str | None = None,
         question: C.QuestionIR | None = None,
         assets: dict | None = None) -> SC.Candidate:
    question = question or q(key, ordinal=ordinal, theme=theme, rnd=rnd)
    return SC.Candidate(
        question_key=key, pack_id=pack, revision_id=rev,
        ordinal=ordinal, theme_name=theme, round_name=rnd,
        fingerprint=fp or FP.fingerprint_question(question, assets),
        fingerprint_version=fpv,
        unsupported_reason=unsupported)


def pol(**kw) -> SC.SelectionPolicy:
    return SC.SelectionPolicy(**kw)


# ------------------------------------------------------------ fingerprint


class TestFingerprint:
    def test_stable_and_versioned(self):
        a = FP.fingerprint_question(q("p#1"))
        b = FP.fingerprint_question(q("p#1"))
        assert a == b and len(a) == 64
        assert FP.FINGERPRINT_VERSION == "qt2-fp/2"

    def test_text_normalization_case_sensitive(self):
        # qt2-fp/2 preserves case: "Paris"/"paris" are DISTINCT
        # content (conservative — never merge on case alone).
        a = FP.fingerprint_question(q("p#1", text="  Paris\n\t"))
        b = FP.fingerprint_question(q("p#1", text="Paris"))
        assert a == b  # NFKC + whitespace collapse only
        c = FP.fingerprint_question(q("p#1", text="paris"))
        assert a != c
        d = FP.fingerprint_question(q("p#1", text="pariss"))
        assert a != d  # no fuzzy merge

    def test_alias_edit_does_not_reset_identity(self):
        # P1: harmless alias addition/removal/reorder must NOT
        # change the anti-repeat fingerprint.
        base = FP.fingerprint_question(q("p#1", aliases=("4", "four")))
        added = FP.fingerprint_question(
            q("p#1", aliases=("4", "four", "IV")))
        removed = FP.fingerprint_question(q("p#1", aliases=("4",)))
        reordered = FP.fingerprint_question(
            q("p#1", aliases=("four", "4")))
        assert base == added == removed == reordered

    def test_answer_kind_change_same_identity(self):
        # AnswerSpec is fully excluded from qt2-fp/2 — even the
        # answer kind does not affect anti-repeat identity.
        a = FP.fingerprint_question(q("p#1"))
        b = FP.fingerprint_question(
            q("p#1", answer_kind=C.AnswerKind.COMPOSITE))
        assert a == b

    def test_same_answer_different_question(self):
        # Same correct answer, different question text -> different fp.
        a = FP.fingerprint_question(q("p#1", text="2+2?", aliases=("4",)))
        b = FP.fingerprint_question(q("p#2", text="3+1?", aliases=("4",)))
        assert a != b

    def test_materially_different_content_distinguishable(self):
        a = FP.fingerprint_question(q("p#1", text="2+2?"))
        b = FP.fingerprint_question(q("p#1", text="2+3?"))
        assert a != b

    def test_media_content_digest(self):
        assets = {"k1": asset("k1", "deadbeef")}
        a = FP.fingerprint_question(q("p#1", media=(img("k1"),)),
                                    assets)
        b = FP.fingerprint_question(q("p#1", media=(img("k2"),)),
                                    {"k2": asset("k2", "deadbeef")})
        # Same bytes, different asset_key -> SAME fingerprint
        # (content-addressed, filenames/keys are not identity).
        assert a == b
        c = FP.fingerprint_question(
            q("p#1", media=(img("k1"),)),
            {"k1": asset("k1", "cafebabe")})
        assert a != c

    def test_media_only_questions(self):
        a = FP.fingerprint_question(
            q("p#1", text="", media=(img("k1"),)),
            {"k1": asset("k1", "aa")})
        b = FP.fingerprint_question(
            q("p#2", text="", media=(img("k1"),)),
            {"k1": asset("k1", "bb")})
        assert a != b  # media-only distinguished by content

    def test_media_order_matters(self):
        assets = {"k1": asset("k1", "aa"), "k2": asset("k2", "bb")}
        a = FP.fingerprint_question(
            q("p#1", text="", media=(img("k1"), img("k2"))), assets)
        b = FP.fingerprint_question(
            q("p#1", text="", media=(img("k2"), img("k1"))), assets)
        assert a != b

    def test_missing_digest_falls_back_source_bound(self):
        a = FP.fingerprint_question(q("p#1", media=(img("k1"),)), {})
        b = FP.fingerprint_question(q("p#1", media=(img("k2"),)), {})
        assert a != b  # conservative false-split, never false-merge

    def test_phase_order_and_explanation(self):
        extra = (C.Phase(kind=C.PhaseKind.EXPLANATION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="because"),)),)
        a = FP.fingerprint_question(q("p#1", phases_extra=extra))
        b = FP.fingerprint_question(q("p#1"))
        assert a != b

    def test_parallel_group_canonicalized_by_structure(self):
        # Same grouping structure, different arbitrary labels ->
        # same fingerprint (labels are not identity).
        def mk(label: str) -> C.QuestionIR:
            return C.QuestionIR(
                question_key="p#1", ordinal=1,
                phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
                    C.ContentItem(kind=C.ItemKind.TEXT, value="a",
                                  parallel_group=label),
                    C.ContentItem(kind=C.ItemKind.TEXT, value="b",
                                  parallel_group=label),
                    C.ContentItem(kind=C.ItemKind.TEXT, value="c"),
                )),),
                answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                                    aliases=("x",)),
                status="active")
        assert FP.fingerprint_question(mk("grp-A")) == \
            FP.fingerprint_question(mk("zzz-renamed"))
        # Different structure -> different fingerprint.
        other = C.QuestionIR(
            question_key="p#1", ordinal=1,
            phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="a",
                              parallel_group="g1"),
                C.ContentItem(kind=C.ItemKind.TEXT, value="b",
                              parallel_group="g2"),
                C.ContentItem(kind=C.ItemKind.TEXT, value="c"),
            )),),
            answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                                aliases=("x",)),
            status="active")
        assert FP.fingerprint_question(mk("g")) != \
            FP.fingerprint_question(other)

    def test_media_fallback_bound_to_question_key(self):
        # Missing sha256 -> source-bound fallback includes
        # question_key: same asset_key under DIFFERENT questions
        # cannot collide across unrelated packs.
        a = FP.fingerprint_question(q("packA#1", media=(img("m/1"),)),
                                    {})
        b = FP.fingerprint_question(q("packB#1", media=(img("m/1"),)),
                                    {})
        assert a != b
        # Same question, same fallback -> stable.
        c = FP.fingerprint_question(q("packA#1", media=(img("m/1"),)),
                                    {})
        assert a == c

    def test_source_identity_not_in_fp(self):
        # question_key/ordinal/theme don't change content identity.
        a = FP.fingerprint_question(q("packA#1", ordinal=1))
        b = FP.fingerprint_question(q("packB#9", ordinal=99,
                                       theme="Other"))
        assert a == b


# ------------------------------------------------------------------ core


def _pool(n: int, *, pack: int = 1, rev: int = 10, prefix: str = "q",
          theme: str = "Math", start: int = 1) -> list[SC.Candidate]:
    return [cand(f"p#{start+i}", pack=pack, rev=rev, ordinal=start+i,
                 theme=theme, question=q(f"p#{start+i}",
                                         text=f"Q{start+i}?",
                                         ordinal=start+i))
            for i in range(n)]


class TestPolicyValidation:
    def test_unknown_mode_rejected(self):
        with pytest.raises(SC.SelectionError):
            SC.select([], policy=pol(mode="bogus", count=1),
                      guild_id=1, plan_id="x")

    def test_seeded_requires_seed(self):
        with pytest.raises(SC.SelectionError):
            SC.select([], policy=pol(mode="seeded", count=1),
                      guild_id=1, plan_id="x")

    def test_seed_requires_seeded(self):
        with pytest.raises(SC.SelectionError):
            SC.select([], policy=pol(mode="random", count=1, seed=7),
                      guild_id=1, plan_id="x")

    def test_manual_requires_keys(self):
        with pytest.raises(SC.SelectionError):
            SC.select([], policy=pol(mode="manual", count=1),
                      guild_id=1, plan_id="x")

    def test_invalid_count(self):
        with pytest.raises(SC.SelectionError):
            SC.select([], policy=pol(count=0), guild_id=1, plan_id="x")


class TestModes:
    def test_sequential_preserves_source_order(self):
        pool = _pool(10)
        res = SC.select(pool, policy=pol(mode="sequential", count=5),
                        guild_id=1, plan_id="p1")
        keys = [it.question_key for it in res.plan.items]
        assert keys == ["p#1", "p#2", "p#3", "p#4", "p#5"]
        assert [it.seq for it in res.plan.items] == [1, 2, 3, 4, 5]

    def test_sequential_across_packs_stable_order(self):
        pool = _pool(3, pack=2, rev=20, prefix="b", start=1) + \
            _pool(3, pack=1, rev=10, prefix="a", start=1)
        # question_key encodes prefix via q() — rebuild keys properly
        pool = [cand(f"b#{i}", pack=2, rev=20, ordinal=i,
                     question=q(f"b#{i}", text=f"B{i}?", ordinal=i))
                for i in (1, 2, 3)] + \
            [cand(f"a#{i}", pack=1, rev=10, ordinal=i,
                  question=q(f"a#{i}", text=f"A{i}?", ordinal=i))
             for i in (1, 2, 3)]
        res = SC.select(pool, policy=pol(mode="sequential", count=6),
                        guild_id=1, plan_id="p2")
        keys = [it.question_key for it in res.plan.items]
        assert keys == ["a#1", "a#2", "a#3", "b#1", "b#2", "b#3"]

    def test_random_selects_subset_of_eligible(self):
        pool = _pool(50)
        res = SC.select(pool, policy=pol(mode="random", count=10),
                        guild_id=1, plan_id="p3")
        assert res.counts.selected == 10
        assert len({it.fingerprint for it in res.plan.items}) == 10
        assert {it.question_key for it in res.plan.items} <= \
            {c.question_key for c in pool}

    def test_seeded_reproducible_on_identical_snapshot(self):
        pool = _pool(50)
        p = pol(mode="seeded", count=10, seed="e2e-fixture-1")
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="s")
        r2 = SC.select(pool, policy=p, guild_id=1, plan_id="s")
        assert [it.question_key for it in r1.plan.items] == \
            [it.question_key for it in r2.plan.items]
        assert r1.plan.snapshot_digest == r2.plan.snapshot_digest

    def test_seeded_changes_with_seed(self):
        pool = _pool(50)
        r1 = SC.select(pool, policy=pol(mode="seeded", count=10,
                                        seed="a"),
                       guild_id=1, plan_id="s")
        r2 = SC.select(pool, policy=pol(mode="seeded", count=10,
                                        seed="b"),
                       guild_id=1, plan_id="s")
        # Not guaranteed different, but overwhelmingly likely with 50.
        assert r1.plan.snapshot_digest != r2.plan.snapshot_digest or \
            [i.question_key for i in r1.plan.items] != \
            [i.question_key for i in r2.plan.items]

    def test_seeded_does_not_promise_across_pool_change(self):
        pool = _pool(50)
        p = pol(mode="seeded", count=10, seed="same")
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="s")
        # Superset pool (new candidates) — same seed, same algo.
        pool2 = pool + [
            cand(f"p#{100+i}", pack=1, rev=10, ordinal=100 + i,
                 question=q(f"p#{100+i}", text=f"N{i}?",
                            ordinal=100 + i))
            for i in range(5)]
        r2 = SC.select(pool2, policy=p, guild_id=1, plan_id="s")
        # Snapshot digest MUST differ (eligibility context changed).
        assert r1.plan.snapshot_digest != r2.plan.snapshot_digest

    def test_manual_order_and_validation(self):
        pool = _pool(5)
        p = pol(mode="manual", count=3,
                manual_keys=("p#3", "p#1", "p#5"))
        res = SC.select(pool, policy=p, guild_id=1, plan_id="m")
        assert [it.question_key for it in res.plan.items] == \
            ["p#3", "p#1", "p#5"]

    def test_manual_ineligible_key_counted(self):
        pool = _pool(3)
        p = pol(mode="manual", count=5,
                manual_keys=("p#1", "p#X", "p#2"))
        res = SC.select(pool, policy=p, guild_id=1, plan_id="m2")
        assert [it.question_key for it in res.plan.items] == \
            ["p#1", "p#2"]
        assert res.counts.shortage == 3
        assert any(r.reason == "filtered_out" for r in res.rejections)


class TestEligibility:
    def test_filters_theme_round_pack(self):
        pool = _pool(4, theme="Math") + \
            _pool(4, pack=2, rev=20, theme="Geo", start=10)
        res = SC.select(
            pool,
            policy=pol(mode="sequential", count=10,
                       filters=SC.SelectionFilters(theme=("geo",))),
            guild_id=1, plan_id="f")
        assert res.counts.filtered_out == 4
        assert all(it.theme_name == "Geo" for it in res.plan.items)

    def test_collection_filter_matches_nothing(self):
        res = SC.select(
            _pool(3),
            policy=pol(mode="sequential", count=3,
                       filters=SC.SelectionFilters(collection=("c1",))),
            guild_id=1, plan_id="c")
        assert res.counts.selected == 0
        assert res.counts.filtered_out == 3
        assert res.counts.shortage == 3

    def test_unsupported_counted_never_selected(self):
        pool = _pool(3) + [
            cand("bad#1", question=q("bad#1", text="?"),
                 unsupported=C.R_ANSWER_KIND_NOT_PLAYABLE)]
        res = SC.select(pool, policy=pol(mode="sequential", count=4),
                        guild_id=1, plan_id="u")
        assert res.counts.unsupported == 1
        assert res.counts.selected == 3
        assert res.counts.shortage == 1
        assert all("bad" not in it.question_key
                   for it in res.plan.items)

    def test_history_blocks_within_window(self):
        pool = _pool(5)
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        history = {fk: SC.HistoryHit(fingerprint=hit.fingerprint,
                                     fingerprint_version=
                                     hit.fingerprint_version)}
        res = SC.select(pool, policy=pol(mode="sequential", count=5),
                        guild_id=1, plan_id="h", history=history)
        assert res.counts.blocked_history == 1
        assert res.counts.selected == 4
        keys = [it.question_key for it in res.plan.items]
        assert hit.question_key not in keys

    def test_history_override_is_explicit(self):
        pool = _pool(3)
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        history = {fk: SC.HistoryHit(fingerprint=hit.fingerprint,
                                     fingerprint_version=
                                     hit.fingerprint_version)}
        res = SC.select(
            pool,
            policy=pol(mode="sequential", count=3,
                       allow_history_override=True),
            guild_id=1, plan_id="ho", history=history)
        assert res.counts.blocked_history == 0
        assert res.counts.selected == 3

    def test_reservation_never_overridable(self):
        pool = _pool(3)
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        res = SC.select(
            pool,
            policy=pol(mode="sequential", count=3,
                       allow_history_override=True),
            guild_id=1, plan_id="r", reservations={fk})
        assert res.counts.blocked_reservation == 1
        assert res.counts.selected == 2

    def test_duplicate_fingerprint_within_pool(self):
        # Same content imported under two packs/revisions/keys.
        shared = q("shared#1", text="Same?", aliases=("y",))
        fp = FP.fingerprint_question(shared)
        pool = [
            cand("packA#1", pack=1, rev=10, ordinal=1, fp=fp),
            cand("packB#7", pack=2, rev=20, ordinal=7, fp=fp),
            cand("packA#2", pack=1, rev=10, ordinal=2,
                 question=q("packA#2", text="Other?")),
        ]
        res = SC.select(pool, policy=pol(mode="sequential", count=3),
                        guild_id=1, plan_id="d")
        assert res.counts.duplicate == 1
        assert res.counts.selected == 2
        fps = [it.fingerprint for it in res.plan.items]
        assert len(set(fps)) == len(fps)

    def test_insufficient_pool_strict_counts(self):
        pool = _pool(3)
        res = SC.select(pool, policy=pol(mode="sequential", count=10),
                        guild_id=1, plan_id="s")
        assert res.counts.selected == 3
        assert res.counts.shortage == 7
        # No silent repeat fill.
        assert len({it.question_key for it in res.plan.items}) == 3


class TestSnapshot:
    def test_digest_stable_for_identical_input(self):
        pool = _pool(10)
        p = pol(mode="seeded", count=5, seed="x")
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        r2 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        assert r1.plan.snapshot_digest == r2.plan.snapshot_digest

    def test_digest_changes_on_history_change(self):
        pool = _pool(10)
        p = pol(mode="sequential", count=5)
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        history = {fk: SC.HistoryHit(fingerprint=hit.fingerprint,
                                     fingerprint_version=
                                     hit.fingerprint_version)}
        r2 = SC.select(pool, policy=p, guild_id=1, plan_id="d",
                       history=history)
        assert r1.plan.snapshot_digest != r2.plan.snapshot_digest

    def test_digest_changes_on_reservation_change(self):
        pool = _pool(10)
        p = pol(mode="sequential", count=5)
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        r2 = SC.select(pool, policy=p, guild_id=1, plan_id="d",
                       reservations={fk})
        assert r1.plan.snapshot_digest != r2.plan.snapshot_digest

    def test_revalidate_raises_on_stale(self):
        pool = _pool(10)
        p = pol(mode="sequential", count=5)
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        hit = pool[0]
        fk = f"{hit.fingerprint_version}:{hit.fingerprint}"
        with pytest.raises(SC.StalePreview):
            SC.revalidate(
                r1, candidates=pool, policy=p, guild_id=1,
                history={fk: SC.HistoryHit(
                    fingerprint=hit.fingerprint,
                    fingerprint_version=hit.fingerprint_version)})

    def test_revalidate_passes_on_identical(self):
        pool = _pool(10)
        p = pol(mode="seeded", count=5, seed="ok")
        r1 = SC.select(pool, policy=p, guild_id=1, plan_id="d")
        r2 = SC.revalidate(r1, candidates=pool, policy=p, guild_id=1)
        assert r2.plan.snapshot_digest == r1.plan.snapshot_digest

    def test_public_dict_has_no_answers(self):
        res = SC.select(_pool(3),
                        policy=pol(mode="sequential", count=3),
                        guild_id=1, plan_id="pub")
        d = res.plan.to_public_dict()
        blob = str(d)
        assert "answer" not in blob.lower()
        assert "4" not in [it["question_key"] for it in d["items"]]


# ------------------------------------------------- repository (P0.1)

from services.quiz_time.v2.selection import repository as REPO


def _ir_dict(package_key: str = "pkgA", ordinal: int = 1) -> dict:
    return {
        "package_key": package_key, "siq_version": 5,
        "rounds": [{
            "round_key": f"{package_key}/r1", "name": "R",
            "themes": [{
                "theme_key": f"{package_key}/r1/t1", "name": "T",
                "questions": [{
                    "question_key": f"{package_key}#{ordinal}",
                    "ordinal": ordinal,
                    "phases": [{"kind": "question", "items": [
                        {"kind": "text", "value": "2+2?"}]}],
                    "answer": {"kind": "aliases", "aliases": ["4"]},
                }],
            }],
        }],
    }


def _rev(pack_id: int, rev_id: int, package_key: str = "pkgA",
         manifest: list | None = None) -> dict:
    return {"id": rev_id, "pack_id": pack_id, "revision": 1,
            "ir": _ir_dict(package_key), "asset_manifest": manifest or [],
            "compat_status": "supported"}


class _FakeV2Store:
    def __init__(self, revisions: dict[int, dict]):
        self._revs = revisions  # revision_id -> row
        self._latest = {}       # pack_id -> revision_id

    async def get_revision(self, rid: int):
        return self._revs.get(int(rid))

    async def latest_revision(self, pack_id: int):
        rid = self._latest.get(int(pack_id))
        return self._revs.get(rid) if rid else None


class _FakeQuizStore:
    def __init__(self, packs: dict[int, dict]):
        self._packs = packs

    async def get_pack(self, pack_id: int):
        return self._packs.get(int(pack_id))


def _approved(guild_id: int | None) -> dict:
    return {"status": "approved", "guild_id": guild_id}


@pytest.mark.asyncio
async def test_p01_revision_substitution_rejected():
    """Explicit revision_ids pointing at ANOTHER pack's revision
    must not leak foreign questions/metadata (P0.1)."""
    v2 = _FakeV2Store({
        11: _rev(pack_id=1, rev_id=11, package_key="pkgA"),
        22: _rev(pack_id=2, rev_id=22, package_key="pkgB"),
    })
    v2._latest = {1: 11, 2: 22}
    qs = _FakeQuizStore({1: _approved(1), 2: _approved(1)})
    pool = await REPO.load_candidates(
        guild_id=1, pack_ids=[1], revision_ids={1: 22},
        v2store=v2, quiz_store=qs)
    assert pool.candidates == ()
    assert pool.reports[0].error == "revision_pack_mismatch"


@pytest.mark.asyncio
async def test_p01_guild_scope_enforced():
    v2 = _FakeV2Store({11: _rev(pack_id=1, rev_id=11)})
    v2._latest = {1: 11}
    qs = _FakeQuizStore({1: {"status": "approved", "guild_id": 999}})
    pool = await REPO.load_candidates(
        guild_id=1, pack_ids=[1], v2store=v2, quiz_store=qs)
    assert pool.candidates == ()
    assert pool.reports[0].error == "pack_other_guild"


@pytest.mark.asyncio
async def test_p01_unapproved_and_missing_pack():
    v2 = _FakeV2Store({})
    qs = _FakeQuizStore({
        1: {"status": "imported", "guild_id": 1},
        2: _approved(1)})
    pool = await REPO.load_candidates(
        guild_id=1, pack_ids=[1, 3], v2store=v2, quiz_store=qs)
    errs = {r.pack_id: r.error for r in pool.reports}
    assert errs[1] == "pack_not_approved"
    assert errs[3] == "pack_not_found"


@pytest.mark.asyncio
async def test_p01_shared_pack_guild_null_allowed():
    """guild_id NULL = globally shared pack — existing app
    contract, explicitly supported."""
    v2 = _FakeV2Store({11: _rev(pack_id=1, rev_id=11)})
    v2._latest = {1: 11}
    qs = _FakeQuizStore({1: _approved(None)})
    pool = await REPO.load_candidates(
        guild_id=42, pack_ids=[1], v2store=v2, quiz_store=qs)
    assert len(pool.candidates) == 1
    assert pool.reports[0].error == ""


@pytest.mark.asyncio
async def test_p01_assets_revision_scoped():
    """Same asset_key in two revisions with different sha256 must
    not collide — fingerprints stay revision-scoped (P0.1/P1)."""
    m1 = [{"key": "k1", "kind": "image", "sha256": "aa",
           "status": "stored"}]
    m2 = [{"key": "k1", "kind": "image", "sha256": "bb",
           "status": "stored"}]
    v2 = _FakeV2Store({
        11: _rev(pack_id=1, rev_id=11, package_key="pkgA",
                 manifest=m1),
        22: _rev(pack_id=2, rev_id=22, package_key="pkgB",
                 manifest=m2),
    })
    v2._latest = {1: 11, 2: 22}
    qs = _FakeQuizStore({1: _approved(1), 2: _approved(1)})
    pool = await REPO.load_candidates(
        guild_id=1, pack_ids=[1, 2], v2store=v2, quiz_store=qs)
    assert set(pool.assets.keys()) == {11, 22}
    assert pool.assets[11]["k1"].sha256 == "aa"
    assert pool.assets[22]["k1"].sha256 == "bb"
