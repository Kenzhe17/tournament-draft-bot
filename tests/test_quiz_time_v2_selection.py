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
         fpv: str = "qt2-fp/1", unsupported: str | None = None,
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
        assert FP.FINGERPRINT_VERSION == "qt2-fp/1"

    def test_text_normalization(self):
        a = FP.fingerprint_question(q("p#1", text="  Paris\n\t"))
        b = FP.fingerprint_question(q("p#1", text="paris"))
        assert a == b  # NFKC+casefold+ws collapse
        c = FP.fingerprint_question(q("p#1", text="pariss"))
        assert a != c  # no fuzzy merge

    def test_answer_semantics_in_hash(self):
        a = FP.fingerprint_question(q("p#1", aliases=("4",)))
        b = FP.fingerprint_question(q("p#1", aliases=("five",)))
        assert a != b

    def test_same_answer_different_question(self):
        # Same correct answer, different question text -> different fp.
        a = FP.fingerprint_question(q("p#1", text="2+2?", aliases=("4",)))
        b = FP.fingerprint_question(q("p#2", text="3+1?", aliases=("4",)))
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
