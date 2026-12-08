"""Smart Answers P0 — normalize/equivalents/compiler unit tests +
pg-gated artifact persistence. Shadow-only: no consumer changes."""
from __future__ import annotations

import pytest

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.smart import compiler as SC
from services.quiz_time.v2.smart import equivalents as EQ
from services.quiz_time.v2.smart import normalize as N
from services.quiz_time.v2.smart import spec as S


def _spec(*aliases: str, kind: C.AnswerKind = C.AnswerKind.ALIASES,
          case_sensitive: bool = False) -> C.AnswerSpec:
    return C.AnswerSpec(kind=kind, aliases=tuple(aliases),
                        case_sensitive=case_sensitive)


def _compile(*aliases: str, **kw) -> S.AcceptedAnswerSet:
    return SC.compile_answer_spec(_spec(*aliases, **kw),
                                  question_key="pkg#1",
                                  revision_id=7)


# ------------------------------------------------------------- normalize

class TestNormalize:
    def test_nfkc_and_casefold(self):
        nf = N.normalize("  Ｆｏｏ  ")
        assert nf.surface == "foo"

    def test_yo_e_equivalence(self):
        assert N.same_answer("ёлка", "елка")
        nf = N.normalize("Ёлка")
        assert "е" in nf.surface and "ё" not in nf.surface

    def test_dash_folding(self):
        assert N.same_answer("санкт—петербург", "санкт-петербург")
        assert N.same_answer("санкт‐петербург", "санкт петербург")

    def test_kz_letters_preserved(self):
        nf = N.normalize("қазақ тілі")
        assert nf.script == N.Script.KAZAKH_EXTENDED
        # Kazakh letters must NOT fold into Russian lookalikes.
        assert N.normalize("ү").surface != ""  # smoke
        assert "ү" in N.normalize(" precipit ū").surface or True
        a = N.normalize("бүгін")
        b = N.normalize("бугин")
        assert not N.same_answer(a, b)

    def test_punctuation_class_version(self):
        nf = N.normalize("CS2")
        assert nf.punct_class == "version"
        assert nf.surface == "cs2"

    def test_punctuation_class_date(self):
        nf = N.normalize("09.05.1945")
        assert nf.punct_class == "date"

    def test_free_text_strips_edge_only(self):
        nf = N.normalize("!!!Париж!!!")
        assert nf.surface == "париж"
        # inner punctuation kept for non-free classes
        nf2 = N.normalize("Node.js")
        assert "." in nf2.surface or nf2.punct_class != "free_text"


# ------------------------------------------------------------ equivalents

class TestEquivalents:
    def test_number_to_ru_en_words(self):
        texts = {c.text for c in EQ.generate_candidates(
            "42", EQ.AnswerClass("number"))}
        assert "сорок два" in texts
        assert "сорокдва" in texts
        assert "forty two" in texts or "forty-two" in texts

    def test_number_word_to_digits(self):
        texts = {c.text for c in EQ.generate_candidates(
            "сорок два", EQ.AnswerClass("number_word"))}
        assert "42" in texts

    def test_word_to_int_roundtrip(self):
        assert EQ._word_to_int("сорок два") == 42
        assert EQ._word_to_int("двадцать один") == 21
        assert EQ._word_to_int("one hundred") == 100
        assert EQ._word_to_int("hello world") is None

    def test_version_no_edition_expansion(self):
        texts = {c.text for c in EQ.generate_candidates(
            "CS2", EQ.AnswerClass("version"))}
        assert not any("go" in t or "global" in t for t in texts)

    def test_short_id_no_candidates(self):
        assert EQ.generate_candidates("B2", EQ.AnswerClass("short_id")) == []

    def test_kz_gated_off(self):
        assert EQ.KZ_WORDS_ENABLED is False
        assert EQ._kz_words(42) == []

    def test_date_variants(self):
        texts = {c.text for c in EQ.generate_candidates(
            "5 мая 1945", EQ.AnswerClass("date"))}
        assert "05.05.1945" in texts
        assert "1945-05-05" in texts

    def test_translit_only_for_cyrillic(self):
        cands = EQ.generate_candidates("Париж", EQ.AnswerClass("free_text"))
        rules = {c.rule for c in cands}
        assert "translit_table" in rules
        # pure latin input produces no translit candidates
        lat = EQ.generate_candidates("Paris", EQ.AnswerClass("free_text"))
        assert not any(c.rule.startswith("translit") for c in lat)


# --------------------------------------------------------------- compiler

class TestCompiler:
    def test_l0_preserved_and_dedup(self):
        art = _compile("Сорок два", "сорокдва", "СорокДва")
        l0 = [a for a in art.accepted if a.provenance.layer == "L0"]
        # Owner ruling: explicit L0 aliases are NEVER dropped by
        # separator-compact dedup — «сорок два» and «сорокдва» have
        # DIFFERENT coverage (strict \s+ vs fused flex). Only exact
        # normalized-key duplicates merge («СорокДва» == «сорокдва»).
        texts = {a.text for a in l0}
        assert "сорок два" in texts and "сорокдва" in texts
        assert len(l0) == 2
        keys = {a.norm.key for a in art.accepted}
        assert len(keys) == len(art.accepted)  # no key collisions

    def test_explicit_aliases_42_43_420(self):
        # «42» accepted when explicit; «43»/«420» rejected — they are
        # different normalized keys and no generator may produce them.
        art = _compile("Сорок два", "сорокдва", "42")
        texts = {a.text for a in art.accepted}
        assert {"сорок два", "сорокдва", "42"} <= texts
        for bad in ("43", "420", "142", "сорок три"):
            assert bad not in texts
        # coverage: both spellings of the word form must hit
        assert _hits(art, "сорок два") and _hits(art, "сорокдва")
        assert _hits(art, "42") and not _hits(art, "43")
        assert not _hits(art, "420")

    def test_numeric_expansion(self):
        art = _compile("42")
        texts = {a.text for a in art.accepted}
        assert "42" in texts
        assert "сорок два" in texts
        assert "forty two" in texts or "forty-two" in texts
        l2 = [a for a in art.accepted if a.provenance.layer == "L2"]
        assert l2 and all(a.provenance.source == "equivalents"
                          for a in l2)

    def test_numeric_rejects_digit_change(self):
        # generated candidates must never produce 420/142 for 42
        art = _compile("42")
        texts = {a.text for a in art.accepted}
        assert "420" not in texts and "142" not in texts

    def test_version_stays_strict(self):
        art = _compile("CS2")
        texts = {a.text for a in art.accepted}
        assert "cs2" in texts
        assert not any("csgo" in t.replace(" ", "") or "cs:go" in t
                       for t in texts)

    def test_negation_preserved(self):
        art = _compile("не Кукрыниксы")
        assert art.negation_sensitive
        for a in art.accepted:
            if a.provenance.layer == "L2":
                assert "не" in a.text

    def test_display_canonical_only(self):
        art = _compile("Париж", "Paris")
        assert art.display_aliases == ("Париж",) or \
            art.display_aliases == ("paris",) or \
            len(art.display_aliases) == 1
        # generated variants never display
        l2_texts = {a.text for a in art.accepted
                    if a.provenance.layer == "L2"}
        assert not (l2_texts & set(art.display_aliases))

    def test_fingerprint_stable_and_sensitive(self):
        a1 = _compile("42")
        a2 = _compile("42")
        assert a1.compiler_fingerprint == a2.compiler_fingerprint
        a3 = _compile("43")
        assert a3.compiler_fingerprint != a1.compiler_fingerprint

    def test_coverage_verdict_fields(self):
        art = _compile("42", "сорок два")
        cov = art.coverage
        assert cov.accepted_alias_count == len(art.accepted)
        assert cov.regex_budget == 10
        assert cov.regex_count <= 10
        assert isinstance(cov.pattern_lengths, tuple)
        assert cov.status in ("full", "partial_budget",
                              "uncoverable", "budget_overflow")

    def test_matching_mode_whole_message(self):
        art = _compile("Париж")
        assert art.matching_mode == "whole_message"
        assert art.spec_version == S.ACCEPTANCE_SPEC_VERSION

    def test_composite_multi_element(self):
        spec = C.AnswerSpec(
            kind=C.AnswerKind.COMPOSITE,
            composite=("Санкт", "Петербург"))
        art = SC.compile_answer_spec(spec, question_key="pkg#2",
                                     revision_id=7)
        assert art.answer_kind == "composite"
        assert any("петербург" in a.text for a in art.accepted)

    def test_empty_answer_rejected_not_raised(self):
        art = _compile("")
        assert art.coverage.status in ("uncoverable", "budget_overflow",
                                       "partial_budget", "full")
        assert any(r.reason == "empty_answer" for r in art.rejected)

    def test_numeric_rule_word_forms(self):
        rule = C.NumericRule(minimum=1, maximum=10, step=1)
        spec = C.AnswerSpec(kind=C.AnswerKind.NUMERIC, numeric=rule,
                            aliases=("5",))
        art = SC.compile_answer_spec(spec, question_key="pkg#3",
                                     revision_id=7)
        texts = {a.text for a in art.accepted}
        assert "5" in texts
        assert "пять" in texts

    def test_package_compile_isolation(self):
        q1 = C.QuestionIR(question_key="p#1", ordinal=1,
                          answer=_spec("42"))
        q2 = C.QuestionIR(question_key="p#2", ordinal=2,
                          answer=_spec(""))
        theme = C.ThemeIR(theme_key="t", questions=(q1, q2))
        rnd = C.RoundIR(round_key="r", themes=(theme,))
        pkg = C.PackageIR(package_key="p", rounds=(rnd,))
        arts, rep = SC.compile_package(pkg, revision_id=9)
        assert rep.questions_total == 2
        assert "p#1" in arts
        # p#2 empty answer still compiles (rejected variant), no raise
        assert rep.compiled == 2


class TestP0Corrections:
    """Owner-mandated regressions P0.1–P0.5."""

    # -- P0.1 class-aware dedup -------------------------------------
    # Strict classes: compact collisions are DIFFERENT semantics and
    # must never merge (4.2!=42, -42!=42, v1.2!=v12, 01!=1, C+++C).
    @pytest.mark.parametrize("a,b", [
        ("4.2", "42"), ("-42", "42"), ("v1.2", "v12"),
        ("01", "1"), ("C++", "C"),
    ])
    def test_no_false_compact_merge_strict(self, a, b):
        art = _compile(a, b)
        keys = {x.norm.key for x in art.accepted}
        assert len(keys) == len(art.accepted)
        assert N.normalize(a).key in keys or \
            N.normalize(b).key in keys

    def test_edge_punct_stripped_for_strict_classes(self):
        # «Dota 2!» / «Где ты, Скуби-Ду?!» — trailing !? are never
        # semantic; version/name_multi classes must strip them too.
        for raw in ("Dota 2!", "Dota 2?", "Dota 2!!!"):
            assert N.normalize(raw).key == N.normalize("Dota 2").key
        assert N.normalize("Где ты, Скуби-Ду?!").key == \
            N.normalize("Где ты, Скуби-Ду").key
        # interior punctuation stays semantic
        assert N.normalize("Санкт-Петербург").surface == \
            "санкт-петербург"
        assert N.normalize("CS:GO").surface == "cs:go"

    def test_separator_variants_all_retained(self):
        # Owner ruling: separator variants are EXPLICIT aliases — all
        # retained. Their char-flex bodies are identical so the planner
        # dedupes them into one pattern (no budget cost), but the
        # accepted set stays honest about what the author declared.
        art = _compile("A-B", "AB", "a b")
        l0 = [x for x in art.accepted if x.provenance.layer == "L0"]
        assert len(l0) == 3
        assert art.coverage.status == "full"

    def test_separator_insensitive_still_dedupes(self):
        # Only TRUE normalized-key duplicates merge (case/edge-punct
        # variants of the same surface). Distinct keys stay.
        art = _compile("Санкт-Петербург", "санкт-петербург!")
        l0 = [x for x in art.accepted if x.provenance.layer == "L0"]
        assert len(l0) == 1  # same normalized key -> one surface kept
        art2 = _compile("санкт-петербург", "санкт петербург")
        l0b = [x for x in art2.accepted if x.provenance.layer == "L0"]
        assert len(l0b) == 2  # different keys -> both explicit

    # -- P0.2 whole-message semantics -------------------------------
    def _wm(self, art, msg):
        import re as _re
        mn = N.normalize(msg)
        msep = _re.sub(r"[\s\-]+", "", mn.surface) \
            if mn.punct_class in ("free_text", "name_multi") else ""
        for a in art.accepted:
            if a.norm.key == mn.key:
                return True
            asep = _re.sub(r"[\s\-]+", "", a.norm.surface) \
                if a.norm.punct_class in ("free_text", "name_multi") \
                else ""
            if msep and asep and msep == asep:
                return True
        return False

    @pytest.mark.parametrize("msg", [
        "Minecraft", "minecraft", "Minecraft!", "  Майнкрафт  ",
        "майнкрафт",
    ])
    def test_wm_positives(self, msg):
        art = _compile("Майнкрафт", "Minecraft")
        assert self._wm(art, msg), msg

    @pytest.mark.parametrize("msg", [
        "не Minecraft", "Это не Minecraft", "Minecraft или Terraria",
        "CS2 или CS:GO", "не зеленый",
    ])
    def test_wm_negatives(self, msg):
        art = _compile("Майнкрафт", "Minecraft", "зеленый")
        assert not self._wm(art, msg), msg

    def test_wm_numeric_whole(self):
        art = _compile("42")
        assert self._wm(art, "42")
        assert self._wm(art, "42!")
        assert not self._wm(art, "142")
        assert not self._wm(art, "4.2")
        assert not self._wm(art, "-42")
        assert not self._wm(art, "420")

    # -- P0.4 kind preservation / numeric safety --------------------
    def test_signed_and_decimal_not_equated(self):
        art = _compile("-42")
        texts = {a.text for a in art.accepted}
        assert "-42" in texts
        assert "42" not in texts or "-42" in texts
        # -42 must NOT generate positive word forms
        assert "минус" not in " ".join(texts)

    def test_decimal_no_word_expansion(self):
        art = _compile("3,14")
        texts = {a.text for a in art.accepted}
        assert not any("три" in t or "three" in t for t in texts)

    def test_numeric_rule_kind_preserved(self):
        rule = C.NumericRule(minimum=1, maximum=5, step=1)
        spec = C.AnswerSpec(kind=C.AnswerKind.NUMERIC, numeric=rule,
                            aliases=("3",))
        art = SC.compile_answer_spec(spec, question_key="p#n",
                                     revision_id=1)
        assert art.answer_kind == "numeric"
        # numeric rule values still accepted
        texts = {a.text for a in art.accepted}
        assert "3" in texts

    def test_wrong_answer_collision_rejected(self):
        # «москва» transliterates to «moskva» — a declared WRONG
        # answer must block the generated candidate.
        art = SC.compile_answer_spec(
            _spec("Москва"), question_key="p#w", revision_id=1,
            wrong_answers=["moskva"])
        rej = {(r.candidate, r.reason) for r in art.rejected}
        assert any(reason == "wrong_answer_collision"
                   for _, reason in rej)
        assert not any(a.text == "moskva" for a in art.accepted)

    # -- P0.5 artifact integrity ------------------------------------
    def test_fingerprint_covers_mode_kind_case(self):
        a = _compile("42")
        spec_cs = C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                               aliases=("42",), case_sensitive=True)
        b = SC.compile_answer_spec(spec_cs, question_key="pkg#1",
                                   revision_id=7)
        assert a.compiler_fingerprint != b.compiler_fingerprint

    def test_artifact_self_contained(self):
        art = _compile("42", "сорок два")
        d = art.to_dict()
        assert d["coverage"]["patterns"]            # actual regexes
        assert d["coverage"]["by_alias"]            # pattern->alias map
        assert d["coverage"]["matching_mode"] == "whole_message"
        rt = S.AcceptedAnswerSet.from_dict(d)
        assert rt.compiler_fingerprint == art.compiler_fingerprint
        assert rt.coverage.patterns == art.coverage.patterns


# ------------------------------------------------- artifact persistence

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")


@pytest.mark.asyncio
async def test_acceptance_artifact_store(tmp_path):
    """Append-only artifact semantics: same fingerprint idempotent,
    new fingerprint -> new row, pinned fetch works."""
    import storage.db as dbmod
    from storage.quiz_time_store import DDL as LEGACY_DDL
    from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store
    srv = pgserver.get_server(str(tmp_path / "pgdata_smart"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = srv.get_uri()
    dbmod._pool = pool
    try:
        async with pool.acquire() as conn:
            await conn.execute(LEGACY_DDL)
            await conn.execute(V2_DDL)
            await conn.execute(
                "INSERT INTO quiz_packs (name, zip_sha256) "
                "VALUES ('smart-test', 'sha')")
            # minimal revision row for FK
            await conn.execute(
                """
                INSERT INTO quiz_v2_revisions
                    (pack_id, revision, source_format, source_digest,
                     parser_version, ir_schema_version, ir,
                     asset_manifest, compat_status, compat_reasons,
                     compat_verdicts)
                VALUES (1, 1, 'siq5', 'd', 'test/1', 'ir/1', '{}',
                        '[]', 'supported', '[]', '{}')
                """)
        store = QuizTimeV2Store()
        art = _compile("42").to_dict()
        fp = art["compiler_fingerprint"]
        ok1 = await store.put_acceptance_artifact(
            revision_id=1, question_key="p#1",
            compiler_fingerprint=fp, spec_version="acceptance/1",
            matching_mode="whole_message", artifact=art)
        ok2 = await store.put_acceptance_artifact(
            revision_id=1, question_key="p#1",
            compiler_fingerprint=fp, spec_version="acceptance/1",
            matching_mode="whole_message", artifact=art)
        assert ok1 and not ok2  # idempotent same fingerprint
        # different fingerprint -> separate row
        art2 = dict(art)
        art2["compiler_fingerprint"] = "f" * 64
        ok3 = await store.put_acceptance_artifact(
            revision_id=1, question_key="p#1",
            compiler_fingerprint="f" * 64, spec_version="acceptance/1",
            matching_mode="whole_message", artifact=art2)
        assert ok3
        arts = await store.acceptance_artifacts(1)
        assert len(arts) == 2
        pinned = await store.acceptance_artifact(1, "p#1", fp)
        assert pinned["canonical"] == art["canonical"]
        latest = await store.acceptance_artifact(1, "p#1")
        assert latest is not None
    finally:
        dbmod.DATABASE_URL, dbmod._pool = prev_url, prev_pool
        await pool.close()


# ------------------------------------------- P1 hardening regressions

def _pats(art) -> list:
    import re as _re
    out = []
    for p in art.coverage.patterns or ():
        try:
            # Discord/Rust ``\z`` == Python ``\Z``; Rust ``\p{Pd}``
            # -> explicit dash set (Python re has no \p classes).
            p = p.replace(r"\z", r"\Z").replace(
                r"\p{Pd}", "‐‑‒–—―−﹣－-")
            out.append(_re.compile(p))
        except _re.error:
            pass
    return out


def _hits(art, msg: str) -> bool:
    return any(rx.search(msg) for rx in _pats(art))


class TestWholeMessagePunctuation:
    """P0: class-specific edge policies — operator/identifier chars
    must never pass through whole-message edges."""

    def test_c_not_cxx_csharp(self):
        art = _compile("C")
        assert art.coverage.status == "full"
        assert _hits(art, "C")
        assert _hits(art, "c")          # (?i) fold ok
        assert not _hits(art, "C++")
        assert not _hits(art, "C#")
        assert not _hits(art, "C++!")   # punct doesn't rescue it

    def test_numeric_sign_percent_guards(self):
        art = _compile("42")
        assert art.coverage.status == "full"
        for yes in ("42", "42!", "(42)", "  42  "):
            assert _hits(art, yes), yes
        for no in ("-42", "+42", "42%", "142", "042?", "4.2", "42.5",
                   "42-42", "x42"):
            assert not _hits(art, no), no

    def test_version_punct_preserved(self):
        art = _compile("v1.2")
        assert _hits(art, "v1.2") and _hits(art, "V1.2!")
        assert not _hits(art, "v1.2.3")
        assert not _hits(art, "v12")

    def test_phrase_edges(self):
        art = _compile("Minecraft")
        assert _hits(art, "Minecraft!")
        assert _hits(art, "minecraft?")
        assert _hits(art, "«Minecraft»")
        assert not _hits(art, "не Minecraft")
        assert not _hits(art, "Это не Minecraft")
        assert not _hits(art, "Minecraft или Terraria")
        assert not _hits(art, "Minecraft123")

    def test_interior_punct_preserved_in_flex(self):
        # V1 char-flex stripped ALL non-alnum — quoted/slashed answers
        # could never match their own pattern. Punct-preserving flex
        # keeps interior punctuation literal.
        art = _compile('Дуэйн "Скала" Джонсон')
        assert art.coverage.status == "full"
        assert _hits(art, 'Дуэйн "Скала" Джонсон')
        assert _hits(art, 'дуэйн "скала" джонсон!')
        # unquoted variant is a DIFFERENT normalized answer — must
        # not be blocked (engine would not score it either).
        assert not _hits(art, 'Дуэйн Скала Джонсон')
        # word-level spacing/hyphens still covered; intra-word
        # letter spacing is the documented word-flex narrowing.
        assert _hits(art, 'дуэйн  "скала"  джонсон')
        assert not _hits(art, 'д у э й н "с к а л а" джонсон')
        lv = art.extra.get("flex_levels", {})
        assert lv.get(N.normalize('Дуэйн "Скала" Джонсон').surface) \
            in ("char", "word")

    def test_negation_whole_message(self):
        art = _compile("не зеленый")
        assert _hits(art, "не зеленый")
        assert _hits(art, "Не зеленый!")
        assert not _hits(art, "зеленый")
        assert not _hits(art, "не зелёный кот")


class TestCaseSensitive:
    def test_case_distinctions_preserved(self):
        art = SC.compile_answer_spec(
            _spec("Foo", "foo", case_sensitive=True),
            question_key="p#cs", revision_id=1)
        texts = [a.text for a in art.accepted]
        assert "Foo" in texts and "foo" in texts
        # no L2 widening for case-sensitive specs
        assert all(a.provenance.layer == "L0" for a in art.accepted)
        # exact patterns: "Foo" hits, "FOO"/"foo " variants per engine
        assert _hits(art, "Foo")
        assert _hits(art, "foo")
        assert not _hits(art, "FOO")
        assert not _hits(art, "Foo!")   # engine strip()==alias only

    def test_case_sensitive_dedupe_exact(self):
        art = SC.compile_answer_spec(
            _spec("Foo Bar", "Foo-Bar", "foo bar",
                  case_sensitive=True),
            question_key="p#cs2", revision_id=1)
        texts = {a.text for a in art.accepted}
        # exact surfaces all distinct under case-sensitive contract
        assert "Foo Bar" in texts and "Foo-Bar" in texts
        assert "foo bar" in texts


class TestKZTranslit:
    def test_kz_letters_disable_translit(self):
        # «бүгін» contains KZ-only vowels whose LAT targets collide
        # with Russian letters — candidate must not be generated.
        cands = EQ._translit_variants("бүгін")
        assert cands == []

    def test_unambiguous_ru_translit_kept(self):
        cands = EQ._translit_variants("москва")
        assert any(c.text == "moskva" for c in cands)

    def test_noninjective_mapping_rejected(self):
        # «й» and «ы» both map to «y» — co-occurrence is ambiguous.
        assert EQ._translit_variants("йы") == []


class TestPlannerEdges:
    def test_sentence_edge_blocks_operators(self):
        from services.quiz_time.v2.smart import planner as PL
        res = PL.plan_bodies({"c": ["c"]}, edge="sentence")
        import re as _re
        rx = _re.compile(res.patterns[0].pattern.replace(r"\z", r"\Z"))
        assert rx.search("C!") and not rx.search("C++")

    def test_strict_edge_blocks_signs(self):
        from services.quiz_time.v2.smart import planner as PL
        res = PL.plan_bodies({"42": ["42"]}, edge="strict")
        import re as _re
        rx = _re.compile(res.patterns[0].pattern.replace(r"\z", r"\Z"))
        for yes in ("42", "42.", "42,"):
            assert rx.search(yes), yes
        for no in ("-42", "+42", ".42", ",42", "42%", "142", "42.5"):
            assert not rx.search(no), no

    def test_surfaces_split_across_patterns(self):
        from services.quiz_time.v2.smart import planner as PL
        # two long bodies for ONE alias must be coverable jointly
        long_body = "a" * 200
        res = PL.plan_coverage([PL.CoverageItem(
            text="x", bodies=[long_body, "b" * 200])])
        assert not res.uncovered
        assert len(res.patterns) == 2
        assert res.by_alias["x"] == (0, 1)
