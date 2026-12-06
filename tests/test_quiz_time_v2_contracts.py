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
                C.ContentItem(kind=C.ItemKind.TEXT, value="What is the answer?",
                              parallel_group="g1"),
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


def test_render_plan_is_single_step_only():
    """RenderPlan содержит только текущий разрешённый шаг фазы,
    а не все будущие подсказки QUESTION-фазы."""
    q = C.QuestionIR(
        question_key="k#1", ordinal=1,
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="step0",
                          parallel_group="a"),
            C.ContentItem(kind=C.ItemKind.TEXT, value="step0b",
                          parallel_group="a"),
            C.ContentItem(kind=C.ItemKind.TEXT, value="step1",
                          parallel_group="b"),
            C.ContentItem(kind=C.ItemKind.TEXT, value="step2"),
        )),),
    )
    steps = C.phase_steps(q.phase(C.PhaseKind.QUESTION))
    assert len(steps) == 3
    assert {i.value for i in steps[0]} == {"step0", "step0b"}

    p0 = C.build_render_plan(q, C.PhaseKind.QUESTION, step_index=0)
    assert p0.step_index == 0 and p0.steps_total == 3
    assert {i.value for i in p0.items} == {"step0", "step0b"}
    p1 = C.build_render_plan(q, C.PhaseKind.QUESTION, step_index=1)
    assert [i.value for i in p1.items] == ["step1"]
    p2 = C.build_render_plan(q, C.PhaseKind.QUESTION, step_index=2)
    assert [i.value for i in p2.items] == ["step2"]
    with pytest.raises(C.UnsupportedScenario) as ei:
        C.build_render_plan(q, C.PhaseKind.QUESTION, step_index=3)
    assert ei.value.reason == "step_out_of_range"


def test_answer_reveal_only_in_answer_phase():
    """Фазовый leak guard: ANSWER post-close обязан содержать ответ,
    QUESTION/EXPLANATION — никогда. Substring alias в тексте вопроса
    НЕ считается утечкой (структурная изоляция)."""
    q = _question()
    q_plan = C.build_render_plan(q, C.PhaseKind.QUESTION)
    assert q_plan.reveal is None
    e_plan = C.build_render_plan(q, C.PhaseKind.EXPLANATION)
    assert e_plan.reveal is None

    a_plan = C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert a_plan.reveal is not None
    assert a_plan.reveal.display_text == "42"
    # ANSWER-план публичен по ключам (reveal — разрешённая структура).
    assert C.plan_is_public(a_plan)

    # Совпадение текста вопроса с alias — не утечка, план строится.
    coincidental = C.QuestionIR(
        question_key="k#2", ordinal=2,
        question_type="text",
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES,
                            aliases=("42",)),
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT,
                          value="В каком году — 42?"),)),),
    )
    plan = C.build_render_plan(coincidental, C.PhaseKind.QUESTION)
    assert plan.reveal is None
    assert C.plan_is_public(plan)


def test_answer_phase_requires_reveal():
    q = C.QuestionIR(
        question_key="k#3", ordinal=3,
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=()),
        phases=(C.Phase(kind=C.PhaseKind.ANSWER, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="shown"),)),),
    )
    with pytest.raises(C.UnsupportedScenario) as ei:
        C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert ei.value.reason == "empty_answer_reveal"


def test_render_plan_missing_phase_raises_typed():
    q = C.QuestionIR(
        question_key="k#1", ordinal=1,
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("42",)),
        phases=(C.Phase(kind=C.PhaseKind.QUESTION),))
    with pytest.raises(C.UnsupportedScenario) as ei:
        C.build_render_plan(q, C.PhaseKind.EXPLANATION)
    assert ei.value.reason == "missing_phase"


def test_answer_phase_reveal_only_without_answer_scenario():
    """Обычный вопрос без answer-scenario: ANSWER-фаза обязательна
    post-close и строится как reveal-only шаг."""
    q = C.QuestionIR(
        question_key="k#4", ordinal=4,
        answer=C.AnswerSpec(kind=C.AnswerKind.ALIASES, aliases=("42",)),
        phases=(C.Phase(kind=C.PhaseKind.QUESTION, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="q"),)),),
    )
    plan = C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert plan.reveal is not None
    assert plan.reveal.display_text == "42"
    assert plan.items == ()
    assert plan.steps_total == 1
    assert plan.extra.get("reveal_only") is True
    assert C.plan_is_public(plan)


def test_choice_answer_reveals_correct_not_first():
    """Typed Choice: reveal возвращает фактически правильный вариант,
    а не choices[0]; без correct-метки — честный отказ."""
    spec = C.AnswerSpec.from_dict({
        "kind": "choice",
        "choices": [
            {"id": "a", "text": "Первый", "correct": False},
            {"id": "b", "text": "Второй", "correct": True},
            {"id": "c", "text": "Третий"},
        ],
    })
    assert spec.choices[1].correct is True
    assert C.answer_display_text(spec) == "Второй"

    # Легаси-форма: строки без метки правильности.
    legacy = C.AnswerSpec.from_dict({
        "kind": "choice", "choices": ["x", "y"]})
    assert all(isinstance(c, C.Choice) for c in legacy.choices)
    assert C.answer_display_text(legacy) == ""

    q = C.QuestionIR(
        question_key="k#5", ordinal=5, answer=legacy,
        phases=(C.Phase(kind=C.PhaseKind.ANSWER, items=(
            C.ContentItem(kind=C.ItemKind.TEXT, value="shown"),)),),
    )
    with pytest.raises(C.UnsupportedScenario) as ei:
        C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert ei.value.reason == "empty_answer_reveal"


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
