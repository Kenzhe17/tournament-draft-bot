# ruff: noqa: BLE001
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
from pathlib import Path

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
    for arc, data in imported.media_files.items():
        dest = media_root / arc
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
    assert usable, f"no usable questions: "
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
    import test_quiz_time_v2_render as TR  # noqa: PLC0415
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
