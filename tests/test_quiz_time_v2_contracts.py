"""Quiz Time V2 contracts: IR round-trip, RenderPlan redaction,
phase ordering, answer semantics, unknown-field preservation."""
from __future__ import annotations

import json

import pytest

from services.quiz_time.v2 import contracts as C


def _question() -> C.QuestionIR:
    return C.QuestionIR(
        question_key="pack1#7",
        ordinal=7,
        fingerprint="fp7",
        source_format="siq5",
        question_type="text",
        round_name="Round 1",
        theme_name="Cinema",
        phases=(
            C.Phase(kind=C.PhaseKind.ANSWER, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="42"),)),
            C.Phase(kind=C.PhaseKind.QUESTION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT, value="What is the answer?"),
                C.ContentItem(kind=C.ItemKind.IMAGE, value="Images/a.png",
                              asset_key="pack1#7/media/1",
                              duration_ms=5000,
                              placement=C.Placement.SCREEN,
                              wait_for_finish=False,
                              parallel_group="g1"),
            )),
            C.Phase(kind=C.PhaseKind.EXPLANATION, items=(
                C.ContentItem(kind=C.ItemKind.TEXT,
                              value="Because reasons."),)),
        ),
        answer=C.AnswerSpec(
            kind=C.AnswerKind.ALIASES,
            aliases=("42", "сорок два"),
        ),
        cost=500,
        authors=(C.SourceRef(kind="author", raw="@a1", ref_id="a1",
                             resolved={"name": "Ivan"}),),
        sources=(C.SourceRef(kind="source", raw="@s1#p.3", ref_id="s1",
                             spec="p.3"),),
        comments="c",
        showman_comments="sc",
        media_asset_keys=("pack1#7/media/1",),
        scenario_atoms=({"type": "marker", "value": ""},),
        extra={"params": [{"name": "question", "type": "content"}],
               "custom_unknown": {"x": 1}},
    )


def _package() -> C.PackageIR:
    return C.PackageIR(
        package_key="pkg-1",
        name="Demo Pack",
        siq_version=5,
        language="ru",
        difficulty=3,
        publisher="pub",
        restriction="",
        date="2024-01-01",
        authors=(C.SourceRef(kind="author", raw="Pub Author"),),
        sources=(),
        comments="pack comment",
        tags=("cinema", "easy"),
        logo_asset_key="logo",
        rounds=(C.RoundIR(
            round_key="pkg-1/r1",
            name="Round 1",
            themes=(C.ThemeIR(
                theme_key="pkg-1/r1/t1",
                name="Cinema",
                questions=(_question(),),
            ),),
        ),),
        warnings=("w1",),
        source_digest="ab" * 32,
        extra={"future_field": {"nested": True}},
    )


def test_question_ir_json_roundtrip():
    q = _question()
    blob = json.dumps(C.question_ir_to_dict(q), ensure_ascii=False)
    back = C.question_ir_from_dict(json.loads(blob))
    assert back.question_key == "pack1#7"
    assert back.ordinal == 7
    # Фазы отсортированы по PHASE_ORDER: question, answer, explanation.
    assert [p.kind for p in back.phases] == [
        C.PhaseKind.QUESTION, C.PhaseKind.ANSWER,
        C.PhaseKind.EXPLANATION]
    assert back.answer.aliases == ("42", "сорок два")
    # Неизвестные поля сохранены.
    assert back.extra["custom_unknown"] == {"x": 1}
    assert back.extra["params"][0]["name"] == "question"
    assert back.scenario_atoms[0]["type"] == "marker"
    assert back.media_asset_keys == ("pack1#7/media/1",)


def test_package_ir_json_roundtrip():
    p = _package()
    blob = json.dumps(C.ir_package_to_dict(p), ensure_ascii=False)
    back = C.ir_package_from_dict(json.loads(blob))
    assert back.package_key == "pkg-1"
    assert back.siq_version == 5
    assert back.tags == ("cinema", "easy")
    assert back.extra["future_field"] == {"nested": True}
    qs = list(back.iter_questions())
    assert len(qs) == 1 and qs[0].question_key == "pack1#7"


def test_render_plan_question_phase_is_public():
    q = _question()
    plan = C.build_render_plan(q, C.PhaseKind.QUESTION,
                             idempotency_key="sess:round:1")
    assert plan.question_key == "pack1#7"
    assert plan.phase is C.PhaseKind.QUESTION
    assert plan.idempotency_key == "sess:round:1"
    kinds = {i.kind for i in plan.items}
    assert C.ItemKind.TEXT in kinds and C.ItemKind.IMAGE in kinds
    assert C.plan_is_public(plan)
    # В публичном dict нет ключей ответа.
    blob = json.dumps(plan.to_public_dict(), ensure_ascii=False)
    for forbidden in ("aliases", "answer", "showman", "right_answers"):
        assert f'"{forbidden}"' not in blob


def test_render_plan_contains_no_answer_text():
    q = _question()
    for phase in (C.PhaseKind.QUESTION, C.PhaseKind.ANSWER,
                  C.PhaseKind.EXPLANATION):
        plan = C.build_render_plan(q, phase)
        assert C.plan_is_public(plan)


def test_render_plan_rejects_answer_leak():
    q = C.QuestionIR(
        question_key="k#1", ordinal=1,
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=("secretword",)),
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT,
                          value="hint secretword here"),)),),
    )
    with pytest.raises(C.V2Error, match="render_plan_leak"):
        C.build_render_plan(q, C.PhaseKind.QUESTION)


def test_render_plan_missing_phase_raises_typed():
    q = C.QuestionIR(question_key="k#1", ordinal=1,
                     phases=(C.Phase(kind=C.PhaseKind.QUESTION),))
    with pytest.raises(C.UnsupportedScenario) as ei:
        C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert ei.value.reason == "missing_phase"


def test_answer_kinds_and_numeric_rule():
    spec = C.AnswerSpec.from_dict({
        "kind": "numeric",
        "numeric": {"minimum": 1, "maximum": 100, "step": 1,
                    "tolerance": 0.5, "unit": "kg"},
        "extra_field": "kept",
    })
    assert spec.kind is C.AnswerKind.NUMERIC
    assert spec.numeric is not None
    assert spec.numeric.minimum == 1.0
    assert spec.numeric.maximum == 100.0
    assert spec.numeric.tolerance == 0.5
    assert spec.extra["extra_field"] == "kept"

    comp = C.AnswerSpec.from_dict({
        "kind": "composite",
        "composite": ["New", "York"],
    })
    assert comp.kind is C.AnswerKind.COMPOSITE
    assert comp.composite == ("New", "York")


def test_content_item_defaults_and_extras():
    item = C.ContentItem.from_dict({
        "kind": "audio", "value": "Audio/q.mp3",
        "placement": "replic", "waitForFinish": False,
        "duration_ms": 12345,
        "extra": {"unknown_attr": {"deep": 1}},
    })
    assert item.kind is C.ItemKind.AUDIO
    assert item.placement is C.Placement.REPLIC
    assert item.wait_for_finish is False
    assert item.duration_ms == 12345
    assert item.extra["unknown_attr"] == {"deep": 1}
    blob = json.dumps(C.asdict(item), ensure_ascii=False)
    back = C.ContentItem.from_dict(json.loads(blob))
    assert back.kind is C.ItemKind.AUDIO


def test_compat_report():
    rep = C.CompatReport.from_dict({
        "status": "partial",
        "issues": [{"code": "unsupported_type:table",
                    "severity": "warning",
                    "question_key": "p#3"}],
    })
    assert rep.status is C.CompatStatus.PARTIAL
    assert "unsupported_type:table" in rep.codes()


def test_typed_failures():
    err = C.UnsupportedScenario("html_not_executable", "q#2")
    assert err.reason == "html_not_executable"
    assert issubclass(C.AssetNotReady, C.V2Error)
    assert issubclass(C.PreflightFailed, C.V2Error)
    assert issubclass(C.PublishFailed, C.V2Error)
    assert issubclass(C.PlaybackCancelled, C.V2Error)
    assert issubclass(C.RevisionConflict, C.V2Error)
