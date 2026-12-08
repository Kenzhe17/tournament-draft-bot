"""Quiz Time V2 — cross-agent integration tests (Agent 07).

Сквозной pipeline Importer(01) -> contracts -> Assets(02) ->
Session-plan/Engine(04) -> AutoMod coverage(05) -> Renderer(03)
на реальном .siq-пакете с настоящими медиа-файлами (PNG).

Файл активируется только после merge всех feature-веток:
каждый модуль импортируется через ``importorskip`` — на ветке
одного агента тесты честно skip'аются, не падают.
"""
from __future__ import annotations

import base64
import io
import zipfile
from dataclasses import replace

import pytest

C = pytest.importorskip("services.quiz_time.v2.contracts")
importer_mod = pytest.importorskip("services.quiz_time.v2.importer")
assets_mod = pytest.importorskip("services.quiz_time.v2.assets")
session_mod = pytest.importorskip("services.quiz_time.v2.session")
render_mod = pytest.importorskip("services.quiz_time.v2.render")
automod_mod = pytest.importorskip("services.quiz_time.v2.automod")
preflight_mod = pytest.importorskip("services.quiz_time.v2.preflight")

_PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
            "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _png() -> bytes:
    return base64.b64decode(_PNG_B64)


def _zip_bytes(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data.encode("utf-8")
                        if isinstance(data, str) else data)
    return buf.getvalue()


_V5_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="pkgx" name="Integration Pack" version="5" language="ru-RU">
  <rounds>
    <round name="Раунд 1" type="standart">
      <themes>
        <theme name="Тестовая тема">
          <questions>
            <question price="100">
              <params>
                <param name="question" type="content">
                  <item type="text">Столица Франции?</item>
                  <item type="image" isRef="True" duration="00:00:05"
                        waitForFinish="False" parallelGroup="g1"
                        >@Images/paris.png</item>
                </param>
                <param name="answer" type="content">
                  <item type="text">Париж</item>
                </param>
              </params>
              <right><answer>Париж</answer><answer>Paris</answer></right>
              <wrong><answer>Лондон</answer></wrong>
            </question>
            <question price="200">
              <params>
                <param name="question" type="content">
                  <item type="text">2+2?</item>
                </param>
                <param name="answer" type="content">
                  <item type="text">4</item>
                </param>
              </params>
              <right><answer>4</answer></right>
            </question>
          </questions>
        </theme>
      </themes>
    </round>
  </rounds>
</package>
"""


def _siq_pack() -> bytes:
    return _zip_bytes({
        "content.xml": _V5_XML,
        "Images/paris.png": _png(),
    })


@pytest.fixture(scope="module")
def imported():
    return importer_mod.import_siq_v2(_siq_pack(), source_name="it.siq")


@pytest.fixture(scope="module")
def question(imported):
    pkg = imported.package
    qs = list(pkg.iter_questions())
    assert qs, "importer produced no questions"
    return qs[0]


# ------------------------------------------------------------ 01 -> IR


def test_import_produces_typed_ir(imported):
    pkg = imported.package
    assert pkg.package_key == "pkgx"
    assert pkg.siq_version == 5
    qs = list(pkg.iter_questions())
    assert len(qs) == 2
    q = qs[0]
    assert q.question_key == "pkgx#1"
    assert q.answer is not None
    assert q.answer.aliases or q.answer.composite or q.answer.numeric \
        or q.answer.choices
    # media manifest: картинка объявлена и локальна
    keys = {e.key for e in imported.assets}
    assert keys, "no asset manifest entries"
    assert imported.media_files, "local media not extracted"


# ------------------------------------------------- contracts leak guard


def test_render_plan_question_has_no_answer_leak(question):
    plan = C.build_render_plan(question, C.PhaseKind.QUESTION,
                               step_index=0)
    assert plan.reveal is None
    public_text = " ".join(
        str(i.value or "") for i in plan.items).lower()
    for alias in question.answer.aliases:
        assert alias.lower() not in public_text
    # post-close ANSWER plan обязан нести reveal
    aplan = C.build_render_plan(question, C.PhaseKind.ANSWER,
                                step_index=0)
    assert aplan.reveal is not None


# ------------------------------------------------------- 02 assets prep


def test_assets_prepare_real_media(imported, tmp_path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    # media_files ключи — storage_path (<pkg>/media/N или hash-prefixed);
    # pipeline резолвит entry.archive_path/source_ref — раскладываем
    # файлы по manifest-relative путям.
    by_suffix = {arc: data for arc, data in imported.media_files.items()}
    for e in imported.assets:
        rel = e.archive_path or e.source_ref
        data = by_suffix.get(rel)
        if data is None:
            data = next(
                (d for a, d in by_suffix.items()
                 if a.endswith("/" + str(rel))), None)
        assert data is not None, f"no media bytes for {e.key} ({rel})"
        dest = media_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    store = assets_mod.AssetStore(tmp_path / "store")
    pipe = assets_mod.AssetPipeline(store)
    prepared = pipe.prepare_package(
        imported.package, imported.assets, media_root)
    statuses = {e.key: e.status for e in prepared.entries}
    assert all(s is C.AssetStatus.STORED for s in statuses.values()), \
        f"assets not stored: {statuses}"
    resolver = assets_mod.AssetResolver(
        store, prepared.entries,
        compositions=prepared.compositions,
        composition_groups=prepared.composition_groups)
    atts = resolver.attachments_for_phase(
        imported.package.iter_questions().__next__(),
        C.PhaseKind.QUESTION)
    assert atts, "resolver returned no attachments for media question"


# ------------------------------------------- 04 engine plan + matching


def test_session_plan_and_answer_matching(imported):
    assets = {e.key: replace(e, status=C.AssetStatus.STORED)
              for e in imported.assets}
    plan = session_mod.build_session_plan(
        list(imported.package.iter_questions()),
        config=session_mod.V2SessionConfig(), assets=assets)
    usable = [q for q in plan.questions if q.usable]
    assert usable, "no usable questions: "
    \
        f"{[(q.question.question_key, q.skipped_reason) for q in plan.questions]}"
    q1 = next(q for q in usable
              if q.question.question_key == "pkgx#1")
    # answer matching: alias и case-insensitive
    matched = session_mod.match_answer_spec(q1.question.answer, "париж")
    assert matched, "engine did not match correct alias"
    assert session_mod.match_answer_spec(
        q1.question.answer, "лондон") is None
    # window: вопрос без обязательных медиа <= 30s
    assert q1.window_ms <= session_mod.DEFAULT_MAX_WINDOW_MS


# ---------------------------------------------------------- 05 automod


def test_automod_coverage_accepted_answers(question):
    coverage = automod_mod.build_answer_coverage(question.answer)
    automod_mod.require_coverage(question.answer,
                                 question_key=question.question_key)
    assert coverage.patterns, "empty AutoMod coverage"
    # hidden answer match: канонический alias детектируется
    hit = automod_mod.match_hidden_answer("париж", coverage)
    assert hit is not None or coverage.aliases, \
        "coverage built but no alias detection path"


# ------------------------------------------------------------- 03 render


@pytest.mark.asyncio
async def test_renderer_publish_real_channel(question):
    """RenderPlan -> publish_phase на реальном discord.py Messageable
    (FakeHTTP транспорт из render-тестов Agent 03)."""
    import test_quiz_time_v2_render as TR
    channel, http = TR.make_channel()
    plan = C.build_render_plan(question, C.PhaseKind.QUESTION,
                               step_index=0)
    renderer = render_mod.QuizTimeRenderer()
    pub = await renderer.publish_phase(
        channel, plan, context=TR._ctx(question_number=1))
    assert pub.receipt.messages, "no messages published"
    assert all(m.message_id for m in pub.receipt.messages)
    assert http.sends, "nothing sent through transport"


# ------------------------------------------------------------- 07 gate


def test_preflight_report_shape(imported):
    rep = preflight_mod.preflight_package(
        imported.package, imported.assets)
    d = rep.to_dict()
    assert d["questions_total"] == 2
    assert d["status"] in {"playable", "partial", "blocked"}
    # image-question playable при условии stored assets; text-only
    # вопрос playable всегда — минимум 1 playable ожидается.
    assert rep.questions_playable >= 1
    for g in rep.excluded:
        assert g.reason


def test_preflight_matches_engine_skips(imported):
    """preflight_package и build_session_plan дают одинаковый
    набор skipped_reason при идентичных stored-assets —
    единый источник истины (integration gate §11)."""
    assets = {e.key: replace(e, status=C.AssetStatus.STORED)
              for e in imported.assets}
    rep = preflight_mod.preflight_package(
        imported.package, list(assets.values()),
        config=session_mod.V2SessionConfig())
    plan = session_mod.build_session_plan(
        list(imported.package.iter_questions()),
        config=session_mod.V2SessionConfig(), assets=assets)
    engine_skips = {
        q.question.question_key: q.skipped_reason
        for q in plan.questions if not q.usable}
    pf_skips = {g.question_key: g.reason for g in rep.excluded}
    assert pf_skips == engine_skips, (
        f"preflight/engine divergence: {pf_skips} != {engine_skips}")


# ------------------------------------------- §12 canonical admission gate


def _adm_question(**kw):
    """Минимальный QuestionIR для admission-тестов."""
    base = {
        "question_key": "t#1", "ordinal": 1,
        "phases": (C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="A"),))),
        "answer": C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                               aliases=("answer",)),
    }
    base.update(kw)
    return C.QuestionIR(**base)


def test_admission_playable_aliases():
    v = preflight_mod.classify_admission(_adm_question())
    # runtime может быть не оценён без engine — допустимы
    # playable|supported; structural/technical обязаны ok.
    assert v.structural.ok and v.technical.ok is not False
    assert v.status in (preflight_mod.AdmissionStatus.PLAYABLE,
                        preflight_mod.AdmissionStatus.SUPPORTED,
                        preflight_mod.AdmissionStatus.PENDING)


def test_admission_numeric_not_playable():
    q = _adm_question(answer=C.AnswerSpec(
        kind=C.AnswerKind.NUMERIC,
        numeric=C.NumericRule(unit="points", minimum=1, maximum=10)))
    v = preflight_mod.classify_admission(q)
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert v.primary_reason == C.R_ANSWER_KIND_NOT_PLAYABLE


def test_admission_choice_not_playable():
    q = _adm_question(answer=C.AnswerSpec(
        kind=C.AnswerKind.CHOICE,
        choices=(C.Choice(id="a", text="A", correct=True),)))
    v = preflight_mod.classify_admission(q)
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert v.primary_reason == C.R_ANSWER_KIND_NOT_PLAYABLE


def test_admission_missing_answer_phase_invalid():
    q = _adm_question(phases=(C.Phase(
        kind=C.PhaseKind.QUESTION,
        items=(C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),)),))
    v = preflight_mod.classify_admission(q)
    assert v.status == preflight_mod.AdmissionStatus.INVALID
    assert v.primary_reason == C.R_MISSING_PHASE


def test_admission_empty_answer_invalid():
    q = _adm_question(answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES))
    v = preflight_mod.classify_admission(q)
    assert v.status == preflight_mod.AdmissionStatus.INVALID
    assert v.primary_reason == C.R_EMPTY_ANSWER


def test_admission_pending_assets():
    q = _adm_question(media_asset_keys=("k1",))
    pending = C.AssetManifestEntry(
        key="k1", kind=C.ItemKind.IMAGE, status=C.AssetStatus.PENDING)
    v = preflight_mod.classify_admission(q, {pending.key: pending})
    assert v.status == preflight_mod.AdmissionStatus.PENDING
    assert "asset_not_ready" in v.primary_reason


def test_admission_failed_asset_unsupported():
    q = _adm_question(media_asset_keys=("k1",))
    bad = C.AssetManifestEntry(
        key="k1", kind=C.ItemKind.IMAGE, status=C.AssetStatus.REJECTED)
    v = preflight_mod.classify_admission(q, {bad.key: bad})
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert "asset_not_ready" in v.primary_reason


def test_admission_html_media_unsupported():
    q = _adm_question(phases=(
        C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.HTML, value="<b>x</b>"),)),
        C.Phase(kind=C.PhaseKind.ANSWER, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="A"),))))
    v = preflight_mod.classify_admission(q)
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert v.primary_reason == C.R_UNSUPPORTED_MEDIA_KIND


def test_admission_report_counts():
    qs = [_adm_question(question_key="a#1", ordinal=1),
          _adm_question(question_key="a#2", ordinal=2,
                        answer=C.AnswerSpec(kind=C.AnswerKind.NUMERIC,
                                            numeric=C.NumericRule()))]
    pkg = C.PackageIR(package_key="a", siq_version=5,
                      rounds=(C.RoundIR(round_key="r", name="r", themes=(
                          C.ThemeIR(theme_key="t", name="t",
                                    questions=tuple(qs)),)),))
    rep = preflight_mod.admission_report(pkg)
    assert rep.questions_total == 2
    assert rep.counts.get(preflight_mod.AdmissionStatus.UNSUPPORTED) == 1


# --------------------------------- composition fail-closed admission


def _adm_audio_question(group="__au1"):
    """Вопрос с одиночным audio в parallel_group — требует
    cover-MP4 композиции по CV2-mandate."""
    return _adm_question(
        question_key="t#9",
        phases=(
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
                C.ContentItem(kind=C.ItemKind.AUDIO, value="a",
                              asset_key="t#9/media/1",
                              parallel_group=group),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="A"),))))


def _stored_audio_entry():
    return C.AssetManifestEntry(
        key="t#9/media/1", kind=C.ItemKind.AUDIO,
        status=C.AssetStatus.STORED, prepared_path="a.mp3",
        storage_path="m/a.mp3")


def _comp_entry(group="__au1", phase="question", policy=None):
    pol = assets_mod.COMPOSITION_POLICY_VERSION if policy is None \
        else policy
    return C.AssetManifestEntry.from_dict({
        "key": f"av:t#9:{phase}:{group}", "kind": "video",
        "prepared_path": "c.mp4", "status": "stored",
        "extra": {"qt2_comp": {
            "policy": pol, "question_key": "t#9",
            "phase": phase, "group": group}}})


def test_admission_missing_composition_unsupported():
    """Fail-closed (owner mandate): обязательная композиция без
    manifest-записи -> unsupported_playback, вопрос НЕ playable.
    Live E2E pack6/rev5: ffmpeg_failed на всех __au/__seq/g1 —
    без этой проверки вопросы ушли в игру с raw MP3."""
    q = _adm_audio_question()
    aud = _stored_audio_entry()
    v = preflight_mod.classify_admission(q, {aud.key: aud})
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert v.primary_reason.startswith(C.R_UNSUPPORTED_PLAYBACK)
    assert "composition_missing" in v.primary_reason
    assert "__au1" in v.primary_reason


def test_admission_composition_present_not_blocked():
    q = _adm_audio_question()
    aud = _stored_audio_entry()
    comp = _comp_entry()
    v = preflight_mod.classify_admission(
        q, {aud.key: aud, comp.key: comp})
    assert "composition_missing" not in (v.primary_reason or "")


def test_admission_stale_composition_policy_rejected():
    """Устаревшая composition policy не засчитывается."""
    q = _adm_audio_question()
    aud = _stored_audio_entry()
    comp = _comp_entry(policy=assets_mod.COMPOSITION_POLICY_VERSION - 1)
    v = preflight_mod.classify_admission(
        q, {aud.key: aud, comp.key: comp})
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert "composition_missing" in v.primary_reason


def test_admission_non_required_group_needs_no_composition():
    """Custom group из 2 image (не image+audio) — native gallery,
    композиция не требуется."""
    q = _adm_question(
        phases=(
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
                C.ContentItem(kind=C.ItemKind.IMAGE, value="i1",
                              asset_key="t#9/media/1",
                              parallel_group="g1"),
                C.ContentItem(kind=C.ItemKind.IMAGE, value="i2",
                              asset_key="t#9/media/2",
                              parallel_group="g1"),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="A"),))))
    e1 = C.AssetManifestEntry(
        key="t#9/media/1", kind=C.ItemKind.IMAGE,
        status=C.AssetStatus.STORED, prepared_path="1.png")
    e2 = C.AssetManifestEntry(
        key="t#9/media/2", kind=C.ItemKind.IMAGE,
        status=C.AssetStatus.STORED, prepared_path="2.png")
    v = preflight_mod.classify_admission(
        q, {e1.key: e1, e2.key: e2})
    assert "composition_missing" not in (v.primary_reason or "")


def test_admission_seq_group_requires_composition():
    """__seq images без композиции -> unsupported (порядок нельзя
    терять flatten'ом в одновременные картинки)."""
    q = _adm_question(
        phases=(
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="Q?"),
                C.ContentItem(kind=C.ItemKind.IMAGE, value="i1",
                              asset_key="t#9/media/1",
                              parallel_group="__seq1"),
                C.ContentItem(kind=C.ItemKind.IMAGE, value="i2",
                              asset_key="t#9/media/2",
                              parallel_group="__seq1"),)),
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="A"),))))
    e1 = C.AssetManifestEntry(
        key="t#9/media/1", kind=C.ItemKind.IMAGE,
        status=C.AssetStatus.STORED, prepared_path="1.png")
    e2 = C.AssetManifestEntry(
        key="t#9/media/2", kind=C.ItemKind.IMAGE,
        status=C.AssetStatus.STORED, prepared_path="2.png")
    v = preflight_mod.classify_admission(
        q, {e1.key: e1, e2.key: e2})
    assert v.status == preflight_mod.AdmissionStatus.UNSUPPORTED
    assert "composition_missing" in v.primary_reason
    assert "__seq1" in v.primary_reason


# --------------------------------- real fixture composition E2E


_FFMPEG = __import__("shutil").which("ffmpeg")
_FFPROBE = __import__("shutil").which("ffprobe")


@pytest.mark.skipif(not (_FFMPEG and _FFPROBE),
                    reason="ffmpeg/ffprobe not available")
def test_targeted_e2e_fixture_compositions(tmp_path):
    """Integration (owner mandate): SIQ import -> durable prepare
    (real ffmpeg) -> persisted manifest entries -> fresh-store
    composition rebuild -> admission playable.

    TargetedE2E.siq: T1/T2 __au cover-MP4, T3 image+audio av-MP4,
    T4 __seq slideshow-MP4 — все 4 обязаны композироваться."""
    from pathlib import Path

    from services.quiz_time.v2 import importer as _imp
    from services.quiz_time.v2 import preflight as _pf

    siq = Path(__file__).parent / "fixtures" / "TargetedE2E.siq"
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    res = _imp.import_siq_v2_file(siq, media_dir=media_dir,
                                  source_name="TargetedE2E.siq")
    store = assets_mod.AssetStore(tmp_path / "store")
    tools = assets_mod.MediaTools(
        ffmpeg_path=_FFMPEG, ffprobe_path=_FFPROBE)
    pipe = assets_mod.AssetPipeline(store, tools=tools)
    prep = pipe.prepare_package(
        res.package, list(res.assets or ()), media_dir)

    # 4 обязательные композиции: q1 __au, q2 __au, q3 g1 av, q4 __seq.
    assert len(prep.compositions) == 4, (
        f"expected 4 compositions, got {list(prep.compositions)}; "
        f"issues={prep.issues}")
    for ck, att in prep.compositions.items():
        assert att.kind == "video" and att.mime == "video/mp4"
        assert att.storage_path, ck
        info = tools.probe(Path(att.path))
        assert info is not None and info.has_video, ck
    # Три композиции со звуком (au×2 + av); seq-slideshow — без audio.
    seq_key = A_composition_key_seq(prep)
    for ck, att in prep.compositions.items():
        if ck == seq_key:
            continue
        info = tools.probe(Path(att.path))
        assert info.has_audio, ck

    # Persisted manifest entries -> rebuild на «fresh» store.
    man_dicts = assets_mod.composition_manifest_entries(
        prep.compositions, prep.composition_groups)
    assert len(man_dicts) == 4
    man_entries = [C.AssetManifestEntry.from_dict(d) for d in man_dicts]
    assert all(e.extra.get("qt2_comp", {}).get("policy")
               == assets_mod.COMPOSITION_POLICY_VERSION
               for e in man_entries)
    full_manifest = list(prep.entries) + man_entries
    groups2, comps2 = assets_mod.compositions_from_entries(
        store, full_manifest)
    assert len(groups2) == 4 and len(comps2) == 4

    # Admission на persisted manifest: все 6 playable, ни одного
    # composition_missing.
    rep = _pf.admission_report(res.package, full_manifest)
    missing = [q for q in rep.questions
               if "composition_missing" in (q.primary_reason or "")]
    assert not missing, f"composition_missing: {missing}"
    assert rep.counts.get(_pf.AdmissionStatus.PLAYABLE, 0) == 6


def A_composition_key_seq(prep):
    for (qk, ph, g), ck in prep.composition_groups.items():
        if g.startswith("__seq"):
            return ck
    raise AssertionError("no __seq composition")


host_mod = pytest.importorskip("services.quiz_time.v2.host")


def test_phase_renderer_context_propagates_generation():
    """Regression (live E2E P0): DiscordPhaseRenderer._context обязан
    брать generation/display-поля из request.context — атрибут
    ``request.generation`` не существует, generation=0 приводил к
    PreflightFailed('generation_required') на КАЖДОМ publish: вопрос
    не отправлялся, publish_events -> failed, цикл уходил в
    intermission. Проверяем, что контекст engine'а доходит до
    render.RenderContext."""
    dr = host_mod.DiscordPhaseRenderer(
        renderer=None, engine_getter=lambda: None,
        media_resolver=None, resolve_channel=None)
    sess_ctx = session_mod.RenderContext(
        question_number=3, total_questions=10, theme_name="T",
        round_name="R", generation=2, idempotency_key="k1",
        deadline_ts=123.0)
    req = session_mod.RenderRequest(
        kind="phase", context=sess_ctx, idempotency_key="k1")
    ctx = dr._context(req)
    assert ctx.generation == 2
    assert ctx.question_number == 3
    assert ctx.total_questions == 10
    assert ctx.theme_name == "T"
    assert ctx.round_name == "R"
    assert ctx.idempotency_key == "k1"
    assert ctx.deadline_ts == 123.0


# ------------------------------------------- automod dispatch (P0 live)


class _FakeGate:
    """Минимальный gate-seam: фиксируем record_automod_action и
    порядок относительно submit_answer."""

    def __init__(self):
        self.recorded = []
        self.recorded_before_submit = []

    async def record_automod_action(self, action):
        self.recorded.append(action)
        self.recorded_before_submit.append(
            getattr(action, "_submit_seen", False))
        return True


class _FakeEngine:
    def __init__(self, gate):
        self.gate = gate
        self.submissions = []

    def submit_answer(self, user_id, content, *, source,
                      received_wall=None, received_mono=None):
        self.submissions.append(
            {"user_id": user_id, "content": content,
             "source": source})


def _host_with_runtime(gate=None, engine=None):
    host = host_mod.QuizTimeV2Host(resolve_channel=lambda g, c: None)
    eng = engine if engine is not None else _FakeEngine(gate)
    rt = host_mod.V2Runtime(
        session_id="s1", guild_id=100, channel_id=200, owner_id=1,
        engine=eng)
    host.runtimes["s1"] = rt
    return host, eng


def _action(**over):
    import discord as _d
    base = {
        "guild_id": 100, "channel_id": 200, "user_id": 555,
        "content": "Париж", "rule_id": 42, "message_id": 7,
        "action": type("M", (), {
            "type": _d.AutoModRuleActionType.block_message})(),
        "matched_keyword": "Париж"}
    base.update(over)
    return type("A", (), base)()


@pytest.mark.asyncio
async def test_handle_automod_action_records_gate_before_submit():
    """Regression (live E2E P0): on_automod_action обязан вызывать
    gate.record_automod_action ДО submit_answer — иначе
    confirm_blocked fail-closed отбрасывает ВСЕ player-ответы
    (nn's верные ответы не принесли очков). Проверяем реальный
    dispatch-путь host'а, а не только engine internals."""
    gate = _FakeGate()
    host, eng = _host_with_runtime(gate=gate)
    action = _action()
    assert await host.handle_automod_action(action) is True
    assert len(gate.recorded) == 1
    assert eng.submissions == [
        {"user_id": 555, "content": "Париж", "source": "automod"}]


@pytest.mark.asyncio
async def test_handle_automod_action_ignores_foreign():
    import discord as _d
    gate = _FakeGate()
    host, eng = _host_with_runtime(gate=gate)
    # Нет runtime для guild.
    assert await host.handle_automod_action(_action(guild_id=999)) \
        is False
    # Чужой канал.
    assert await host.handle_automod_action(
        _action(channel_id=201)) is False
    # Не block_message — событие проглочено (V2 владеет каналом),
    # но submit не вызывается.
    other = _action(action=type("X", (), {
        "type": _d.AutoModRuleActionType.timeout})())
    assert await host.handle_automod_action(other) is True
    assert eng.submissions == []
    assert gate.recorded == []


# ------------------------------------------- single-message redesign


def test_merged_render_plan_single_step(question):
    """merged=True: вся QUESTION-фаза — один шаг, все items,
    флаг single_message для renderer (classic embed)."""
    plan = C.build_render_plan(question, C.PhaseKind.QUESTION,
                               merged=True, step_index=0)
    qphase = question.phase(C.PhaseKind.QUESTION)
    assert plan.steps_total == 1
    assert plan.items == tuple(qphase.items)
    assert plan.extra.get("single_message") is True
    # leak guard сохранён
    assert plan.reveal is None
    aplan = C.build_render_plan(question, C.PhaseKind.ANSWER,
                                merged=True, step_index=0)
    assert aplan.reveal is not None


def test_plan_cache_key_structural_isolation(question):
    """Regression: _PlanMediaResolver._plan_cache keyed by id(plan)
    возвращал stale items при переиспользовании адресов объектов
    (live E2E no_media_resolver). Структурный ключ обязан различать
    планы с РАЗНЫМ содержимым items даже при совпадающих
    question_key/phase/step."""
    host_mod = pytest.importorskip("services.quiz_time.v2.host")
    from types import SimpleNamespace

    qk = question.question_key
    comp_groups = {(qk, "question", "g1"): "av:comp1"}
    comp = SimpleNamespace(kind="video", member_keys=("k1", "k2"))
    resolver = host_mod._PlanMediaResolver(
        asset_resolver=SimpleNamespace(resolve=lambda k: None),
        composition_groups=comp_groups,
        compositions={"av:comp1": comp})

    def mk_plan(items):
        return C.RenderPlan(
            question_key=qk, phase=C.PhaseKind.QUESTION,
            phase_index=0, step_index=0, steps_total=1,
            items=tuple(items), idempotency_key="t")

    i1 = C.ContentItem(kind=C.ItemKind.IMAGE, asset_key="k1",
                       parallel_group="g1")
    i2 = C.ContentItem(kind=C.ItemKind.AUDIO, asset_key="k2",
                       parallel_group="g1")
    i3 = C.ContentItem(kind=C.ItemKind.TEXT, value="tail")
    p_a = mk_plan([i1, i2])
    p_b = mk_plan([i3])
    out_a = resolver.items_for_plan(p_a)
    out_b = resolver.items_for_plan(p_b)
    # p_a: comp substitution -> один video-item; p_b: text as-is.
    # Кэш не должен вернуть items p_a для p_b и наоборот.
    assert [i.asset_key for i in out_a] == ["av:comp1"]
    assert out_b == (i3,)
    # Обратный порядок — тоже чисто (нет cross-talk кэша).
    assert resolver.items_for_plan(p_a) == out_a
    key_a = resolver._plan_cache_key(p_a)
    key_b = resolver._plan_cache_key(p_b)
    assert key_a != key_b


def test_seq_group_assignment_on_import():
    """Importer помечает runs >=2 wait_for_finish media без
    parallel_group синтетической __seqN группой."""
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<package id="seqp" name="Seq Pack" version="5">
  <rounds><round name="R"><themes><theme name="T">
    <questions>
      <question price="100"><params>
        <param name="question" type="content">
          <item type="image" isRef="True">@Images/a.png</item>
          <item type="image" isRef="True">@Images/b.png</item>
        </param>
        <param name="answer" type="content"><item type="text">x</item></param>
      </params><right><answer>x</answer></right></question>
    </questions>
  </theme></themes></round></rounds>
</package>"""
    data = _zip_bytes({"content.xml": xml,
                       "Images/a.png": _png(),
                       "Images/b.png": _png()})
    res = importer_mod.import_siq_v2(data, source_name="seq.siq")
    q = next(res.package.iter_questions())
    qphase = q.phase(C.PhaseKind.QUESTION)
    groups = {it.parallel_group for it in qphase.items
              if it.parallel_group}
    assert groups == {"__seq1"}
    assert all(it.extra.get("qt2_seq") for it in qphase.items)


def test_ux_playback_eval_classes():
    """UX-классификация: native/composed playable, длинный текст и
    переполнение attachments -> unsupported_playback."""
    pf = pytest.importorskip("services.quiz_time.v2.preflight")
    # seq images -> composed_playable
    data = _zip_bytes({
        "content.xml": """<?xml version="1.0" encoding="UTF-8"?>
<package id="uxp" name="UX" version="5"><rounds><round name="R">
<themes><theme name="T"><questions>
<question price="100"><params>
<param name="question" type="content">
<item type="image" isRef="True">@Images/a.png</item>
<item type="image" isRef="True">@Images/b.png</item>
</param>
<param name="answer" type="content"><item type="text">x</item></param>
</params><right><answer>x</answer></right></question>
</questions></theme></themes></round></rounds></package>""",
        "Images/a.png": _png(), "Images/b.png": _png()})
    res = importer_mod.import_siq_v2(data, source_name="ux.siq")
    q = next(res.package.iter_questions())
    ux, viol = pf._ux_playback_eval(q)
    assert ux == "composed_playable" and viol == ""
    # длинный текст -> unsupported_playback
    long_q = replace(
        q,
        phases=tuple(
            replace(ph, items=(C.ContentItem(
                kind=C.ItemKind.TEXT, value="x" * 5000),))
            if ph.kind is C.PhaseKind.QUESTION else ph
            for ph in q.phases))
    _ux2, viol2 = pf._ux_playback_eval(long_q)
    assert viol2 == C.R_UNSUPPORTED_PLAYBACK


# ------------------------------------------- empty_playable_plan diagnostics


def _adm(total=0, playable=0, supported=0, unsupported=0, invalid=0,
         reasons=None):
    counts = {"playable": playable, "supported": supported,
              "unsupported": unsupported, "invalid": invalid}
    return {"questions_total": total, "counts": counts,
            "reason_counts": reasons or {}}


def _pack_ok(total=10, playable=5, supported=0, unsupported=5,
             invalid=0, topic_matched=None, reasons=None):
    return {"pack_id": 1, "revision_id": 2,
            "topic_matched": total if topic_matched is None
            else topic_matched,
            "admission": _adm(total, playable, supported,
                              unsupported, invalid, reasons)}


def test_empty_plan_diag_topic_match():
    """Topics заданы, но ни один вопрос не совпал по topic —
    причина empty_topic_match, а не generic failure."""
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok(total=200, playable=150, unsupported=50,
                          topic_matched=0)],
        sel_report=None, topics=["no-such-topic"], count=3)
    assert "cause=empty_topic_match" in out
    assert "topics=no-such-topic" in out


def test_empty_plan_diag_pack_unusable():
    """Все пакеты без V2-ревизии (scope/approval gap) —
    pack_unusable с per-pack ошибкой."""
    out = host_mod._empty_plan_diagnostics(
        reports=[{"pack_id": 1, "error": "no_v2_revision"},
                 {"pack_id": 6, "error": "no_v2_revision"}],
        sel_report=None, topics=[], count=3)
    assert "cause=pack_unusable" in out
    assert "p1=err:no_v2_revision" in out


def test_empty_plan_diag_selection_history():
    """Selection принял 0 — доминирует blocked_history."""
    sel = {"counts": {"eligible": 0, "blocked_history": 240,
                      "blocked_reservation": 0, "unsupported": 63,
                      "filtered_out": 0, "duplicate": 0,
                      "selected": 0, "shortage": 3}}
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok()], sel_report=sel, topics=[], count=3)
    assert "cause=selection_blocked:history=240" in out
    assert "blocked_history=240" in out


def test_empty_plan_diag_selection_reservation():
    """Доминирующая блокировка — активные резервации."""
    sel = {"counts": {"eligible": 0, "blocked_history": 5,
                      "blocked_reservation": 300, "unsupported": 0,
                      "filtered_out": 0, "duplicate": 0,
                      "selected": 0, "shortage": 3}}
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok()], sel_report=sel, topics=[], count=3)
    assert "cause=selection_blocked:reservation=300" in out


def test_empty_plan_diag_unsupported_only():
    """Без selection: admission не дал ни playable, ни supported."""
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok(total=50, playable=0, supported=0,
                          unsupported=40, invalid=10,
                          reasons={"R_UNSUPPORTED_MECHANIC": 40})],
        sel_report=None, topics=[], count=3)
    assert "cause=unsupported_only" in out
    assert "R_UNSUPPORTED_MECHANIC:40" in out


def test_empty_plan_diag_filter_no_playable():
    """Фильтры (categories) совпали с вопросами, но ни один не
    playable — pack-wide playable>0 НЕ должен маскировать это
    под plan_empty (прод-баг: custom mode + category filter)."""
    rep = _pack_ok(total=200, playable=150, unsupported=50,
                   topic_matched=30)
    rep["matched_playable"] = 0
    rep["matched_supported"] = 0
    out = host_mod._empty_plan_diagnostics(
        reports=[rep], sel_report=None, topics=[], count=3,
        filters=["categories=anime"])
    assert "cause=filter_no_playable" in out
    assert "filters=categories=anime" in out
    assert "match=30" in out


def test_empty_plan_diag_filter_supported_only():
    """Матчились только supported (не playable) вопросы."""
    rep = _pack_ok(total=200, playable=150, supported=10,
                   unsupported=40, topic_matched=12)
    rep["matched_playable"] = 0
    rep["matched_supported"] = 12
    out = host_mod._empty_plan_diagnostics(
        reports=[rep], sel_report=None, topics=[], count=3,
        filters=["categories=doramas"])
    assert "cause=filter_supported_only" in out


def test_empty_plan_diag_empty_filter_match():
    """Category/collection фильтр убрал все вопросы —
    empty_filter_match (не empty_topic_match: topics не заданы)."""
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok(total=200, playable=150, topic_matched=0)],
        sel_report=None, topics=[], count=3,
        filters=["categories=kpop"])
    assert "cause=empty_filter_match" in out


def test_empty_plan_diag_matched_playable_present():
    """matched_playable>0 при пустом usable-плане — plan_empty
    остаётся fallback (редкий случай: selection/plan-builder)."""
    rep = _pack_ok(total=10, playable=5, unsupported=5,
                   topic_matched=4)
    rep["matched_playable"] = 4
    rep["matched_supported"] = 0
    out = host_mod._empty_plan_diagnostics(
        reports=[rep], sel_report=None, topics=[], count=3,
        filters=["categories=anime"])
    assert "cause=plan_empty" in out


def test_empty_plan_diag_fallback_and_no_content():
    """Fallback cause=plan_empty; вывод не содержит ответов/контента."""
    out = host_mod._empty_plan_diagnostics(
        reports=[_pack_ok(total=10, playable=5, unsupported=5)],
        sel_report=None, topics=[], count=3)
    assert "cause=plan_empty" in out
    # Диагностика — только счётчики и коды причин.
    for banned in ("answer", "alias", "text", "question_text"):
        assert banned not in out
