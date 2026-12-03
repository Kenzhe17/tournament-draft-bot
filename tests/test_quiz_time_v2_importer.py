"""Quiz Time V2 importer: SIQ v4/v5 -> PackageIR/AssetManifestEntry/
CompatReport. Покрытие: иерархия, фазы, answers-семантика, медиа,
неизвестные поля, безопасность."""
from __future__ import annotations

import base64
import io
import zipfile
from urllib.parse import quote

import pytest

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.importer import (
    SiqV2ImportError,
    import_siq_v2,
    import_siq_v2_file,
)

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
<package id="pkg1" name="V5 Pack" version="5" language="ru-RU"
         difficulty="3" publisher="Pub" restriction="12+"
         date="01.01.2024" logo="@Images/logo.png" generator="testgen">
  <tags><tag>quiz</tag><tag>кино</tag></tags>
  <global>
    <Authors><Author id="a1"><Name>Иван</Name><Surname>Петров</Surname>
      <Country>Казахстан</Country><City>Алматы</City></Author></Authors>
    <Sources><Source id="s1"><Title>Энциклопедия</Title><Year>2020</Year>
      </Source></Sources>
  </global>
  <info><author>@a1#с.12</author><comments>package comment</comments></info>
  <rounds>
    <round name="Раунд 1" type="standart">
      <info><author>Round Author</author></info>
      <themes>
        <theme name="Тема А">
          <info><comments>theme comment</comments></info>
          <questions>
            <question price="100">
              <info><showmanComments>пояснение ведущего</showmanComments></info>
              <params>
                <param name="question" type="content">
                  <item type="text">Столица Франции?</item>
                  <item type="image" isRef="True" duration="00:00:05"
                        waitForFinish="False" parallelGroup="g1"
                        customAttr="x">@Images/paris.png</item>
                  <item type="image" isRef="True">@Images/paris2.png</item>
                </param>
                <param name="answer" type="content">
                  <item type="image" isRef="True">@Images/ans.png</item>
                </param>
                <param name="answerDuration">20</param>
              </params>
              <right><answer>Париж</answer><answer>Paris</answer></right>
              <wrong><answer>Лондон</answer></wrong>
            </question>
            <question price="200" type="stake">
              <params><param name="question" type="content">
                <item type="text">Ставочный вопрос?</item>
              </param></params>
              <right><answer>да</answer></right>
            </question>
            <question price="300">
              <params><param name="question" type="content">
                <item type="image" isRef="True">@Images/only.png</item>
              </param></params>
              <right><answer>картинка</answer></right>
            </question>
          </questions>
        </theme>
      </themes>
    </round>
  </rounds>
</package>
"""


def _v5_pack(files: dict[str, bytes | str] | None = None) -> bytes:
    base = {
        "content.xml": _V5_XML,
        "Images/logo.png": _png(),
        "Images/paris.png": _png(),
        "Images/paris2.png": _png(),
        "Images/ans.png": _png(),
        "Images/only.png": _png(),
    }
    if files:
        base.update(files)
    return _zip_bytes(base)


# ------------------------------------------------------------------ v5 core

def test_v5_hierarchy_phases_and_answers():
    res = import_siq_v2(_v5_pack())
    pkg = res.package
    assert pkg.package_key == "pkg1"
    assert pkg.name == "V5 Pack"
    assert pkg.siq_version == 5
    assert pkg.language == "ru-RU"
    assert pkg.difficulty == 3
    assert pkg.restriction == "12+"
    assert pkg.tags == ("quiz", "кино")
    assert pkg.logo_asset_key == "pkg1/logo"
    assert pkg.extra.get("generator") == "testgen"
    # linked author @a1#с.12 resolved через global
    a = pkg.authors[0]
    assert a.ref_id == "a1" and a.spec == "с.12"
    assert a.resolved.get("surname") == "Петров"
    assert not a.unresolved

    assert len(pkg.rounds) == 1
    rnd = pkg.rounds[0]
    assert rnd.name == "Раунд 1"
    assert rnd.extra.get("round_type") == "standart"
    theme = rnd.themes[0]
    assert theme.name == "Тема А"
    qs = theme.questions
    assert [q.ordinal for q in qs] == [1, 2, 3]
    assert [q.question_key for q in qs] == [
        "pkg1#1", "pkg1#2", "pkg1#3"]

    q1 = qs[0]
    assert q1.status == "active"
    assert q1.question_type == ""
    assert q1.cost == 100
    kinds = [p.kind for p in q1.phases]
    assert kinds == [C.PhaseKind.QUESTION, C.PhaseKind.ANSWER,
                     C.PhaseKind.EXPLANATION]
    qitems = q1.phase(C.PhaseKind.QUESTION).items
    assert len(qitems) == 3
    assert qitems[0].kind == C.ItemKind.TEXT
    assert qitems[0].value == "Столица Франции?"
    img = qitems[1]
    assert img.kind == C.ItemKind.IMAGE
    assert img.asset_key == "pkg1#1/media/1"
    assert img.duration_ms == 5000
    assert img.wait_for_finish is False
    assert img.placement == C.Placement.SCREEN
    assert img.parallel_group == "g1"
    assert img.extra.get("customAttr") == "x"
    # второй image — media/2, waitForFinish default True
    assert qitems[2].asset_key == "pkg1#1/media/2"
    assert qitems[2].wait_for_finish is True
    # ANSWER-фаза — серверная, из param answer
    aitems = q1.phase(C.PhaseKind.ANSWER).items
    assert len(aitems) == 1
    assert aitems[0].asset_key == "pkg1#1/media/3"
    # EXPLANATION — showmanComments как replic
    eitems = q1.phase(C.PhaseKind.EXPLANATION).items
    assert eitems[0].value == "пояснение ведущего"
    assert eitems[0].placement == C.Placement.REPLIC
    # aliases — альтернативы, НЕ composite
    assert q1.answer.kind == C.AnswerKind.ALIASES
    assert q1.answer.aliases == ("Париж", "Paris")
    assert q1.answer.composite == ()
    assert q1.extra["wrong_answers"] == ["Лондон"]
    # params сохранены полностью
    params = q1.extra["params"]
    assert any(p["name"] == "answerDuration" for p in params)
    qp = next(p for p in params if p["name"] == "question")
    assert qp["type"] == "content" and len(qp["items"]) == 3
    # media-only вопрос не исключается
    q3 = qs[2]
    assert q3.status == "active"
    assert "media_only_question" in q3.diagnostics
    # unsupported тип
    q2 = qs[1]
    assert q2.status == "unsupported"
    assert "unsupported_question_type:stake" in (
        q2.exclude_reason or "")
    # package report — partial
    assert res.report.status == C.CompatStatus.PARTIAL
    # активы: logo + 3 media вопроса 1 + 1 media вопроса 3 = 5
    stored = [a for a in res.assets if a.status == C.AssetStatus.STORED]
    assert len(stored) == 5
    assert all(a.sha256 and a.size for a in stored)


def test_v5_media_files_returned():
    res = import_siq_v2(_v5_pack())
    assert "Images/paris.png" in res.media_files
    assert res.media_files["Images/paris.png"] == _png()


# ------------------------------------------------------------------ v4 core

_V4_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="v4pack" name="V4 Pack" version="4" language="ru">
  <info><author>V4 Author</author></info>
  <round name="R1">
    <theme name="T1">
      <question type="text" price="100">
        <scenario>
          <atom type="text">Вопрос?</atom>
          <atom type="say">Анонс ведущего</atom>
          <atom type="voice" time="3">@Audio/jingle.mp3</atom>
          <atom type="image" time="-1">@Images/pic.png</atom>
          <atom type="marker"/>
          <atom type="text">Ответ текстом</atom>
          <atom type="image">@Images/ans.png</atom>
        </scenario>
        <right><answer>Ответ</answer></right>
        <wrong><answer>Неверно</answer></wrong>
      </question>
      <question type="cat">
        <type name="cat"><param name="theme">Кино</param>
          <param name="cost">[100;500]/100</param></type>
        <scenario><atom type="text">Кот?</atom></scenario>
        <right><answer>кот</answer></right>
      </question>
    </theme>
  </round>
</package>
"""


def test_v4_scenario_marker_split_and_atoms():
    data = _zip_bytes({
        "content.xml": _V4_XML,
        "Images/pic.png": _png(),
        "Images/ans.png": _png(),
        "Audio/jingle.mp3": b"ID3" + b"\x00" * 32,
    })
    res = import_siq_v2(data)
    pkg = res.package
    assert pkg.siq_version == 4
    qs = list(pkg.iter_questions())
    assert len(qs) == 2
    q1 = qs[0]
    assert q1.source_format == "siq4"
    assert q1.question_key == "v4pack#1"
    # marker сохранён в scenario_atoms
    atom_types = [a["type"] for a in q1.scenario_atoms]
    assert "marker" in atom_types
    phases = {p.kind: p for p in q1.phases}
    qitems = phases[C.PhaseKind.QUESTION].items
    # text + say(replic) + voice(audio/bg) + image
    assert len(qitems) == 4
    assert qitems[0].kind == C.ItemKind.TEXT
    assert qitems[0].value == "Вопрос?"
    assert qitems[1].placement == C.Placement.REPLIC
    assert qitems[1].value == "Анонс ведущего"
    assert qitems[2].kind == C.ItemKind.AUDIO
    assert qitems[2].placement == C.Placement.BACKGROUND
    assert qitems[2].duration_ms == 3000
    assert qitems[2].wait_for_finish is True
    assert qitems[3].kind == C.ItemKind.IMAGE
    assert qitems[3].wait_for_finish is False  # time=-1
    aitems = phases[C.PhaseKind.ANSWER].items
    assert len(aitems) == 2
    assert aitems[0].value == "Ответ текстом"
    assert aitems[1].kind == C.ItemKind.IMAGE
    # cat — legacy type, unsupported механика
    q2 = qs[1]
    assert q2.status == "unsupported"
    assert "unsupported_question_type:cat" in (q2.exclude_reason or "")
    assert q2.extra["type"]["params"].get("cost") == "[100;500]/100"
    assert res.report.status == C.CompatStatus.PARTIAL


# ------------------------------------------------------------------ answers

def _v5_answer_xml(inner_params: str, right: str = "<answer>42</answer>",
                   extra_q: str = "") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package id="ans" name="Ans" version="5"><rounds><round name="R">
<themes><theme name="T"><questions>
<question price="100">{extra_q}
<params>{inner_params}</params>
<right>{right}</right>
</question></questions></theme></themes></round></rounds></package>"""


def _q_param() -> str:
    return ('<param name="question" type="content">'
            '<item type="text">Q?</item></param>')


def test_numeric_answer_type():
    xml = _v5_answer_xml(
        _q_param() +
        '<param name="answerType">number</param>'
        '<param name="answerDeviation">5</param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.answer.kind == C.AnswerKind.NUMERIC
    assert q.answer.numeric is not None
    assert q.answer.numeric.tolerance == 5.0
    assert q.answer.aliases == ("42",)
    assert q.status == "active"


def test_select_answer_type_choice():
    xml = _v5_answer_xml(
        _q_param() +
        '<param name="answerType">select</param>'
        '<param name="answerOptions" type="group">'
        '<param name="A" type="content"><item type="text">Раз</item></param>'
        '<param name="B" type="content"><item type="text">Два</item></param>'
        '</param>',
        right="<answer>A</answer>")
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.answer.kind == C.AnswerKind.CHOICE
    assert q.answer.choices == ("A", "B")
    assert q.answer.aliases == ("A",)
    assert q.status == "active"


def test_point_and_client_answer_types_unsupported():
    for at in ("point", "client", "weirdCustom"):
        xml = _v5_answer_xml(
            _q_param() + f'<param name="answerType">{at}</param>')
        res = import_siq_v2(_zip_bytes({"content.xml": xml}))
        q = list(res.package.iter_questions())[0]
        assert q.status == "unsupported", at
        assert q.exclude_reason == f"unsupported_answer_type:{at}"


def test_script_question_unsupported():
    xml = _v5_answer_xml(
        _q_param(),
        extra_q="<script><step type=\"showContent\"/></script>")
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert "unsupported_scenario:script" in (q.exclude_reason or "")
    assert "script_xml" in q.extra


# ------------------------------------------------------------------ media

def test_cyrillic_percent_encoded_names():
    fname = "Images/" + quote("Мииила.JPG")
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="text"><scenario>
<atom type="image">@%s</atom>
<atom type="text">Что это?</atom>
</scenario><right><answer>кот</answer></right></question>
</theme></round></package>""" % quote("Мииила.JPG")
    data = _zip_bytes({"content.xml": xml.encode("utf-8"),
                       fname: _png()})
    res = import_siq_v2(data)
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    img = q.phase(C.PhaseKind.QUESTION).items[0]
    assert img.asset_key is not None
    asset = next(a for a in res.assets
                 if a.key == img.asset_key)
    # archive_path — реальное имя в zip (percent-encoded),
    # storage_path — декодированное каноническое имя.
    assert asset.archive_path == fname.replace("\\", "/")
    assert asset.storage_path == "Images/Мииила.JPG"
    assert asset.status == C.AssetStatus.STORED


def test_ambiguous_media_match_rejected():
    """ref 'x.png' совпадает и с Images/x.png, и с Audio/x.png —
    неоднозначность детектируется, вопрос исключается."""
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="text"><scenario>
<atom type="image">@x.png</atom>
<atom type="text">Q?</atom>
</scenario><right><answer>a</answer></right></question>
</theme></round></package>"""
    data = _zip_bytes({
        "content.xml": xml,
        "Images/x.png": _png(),
        "Audio/x.png": _png(),
    })
    res = import_siq_v2(data)
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert "missing_media" in (q.exclude_reason or "")
    assert any(i.code == "ambiguous_media" for i in res.report.issues)


def test_external_media_not_downloaded():
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="text"><scenario>
<atom type="image">https://evil.example/x.png</atom>
<atom type="text">Q?</atom>
</scenario><right><answer>a</answer></right></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert q.exclude_reason == "external_media"
    assert res.media_files == {}
    ext = [a for a in res.assets
           if a.extra.get("external_url")]
    assert ext and ext[0].status == C.AssetStatus.REJECTED


def test_missing_media_and_no_right_answer():
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="text"><scenario>
<atom type="image">@Images/nope.png</atom>
<atom type="text">Q?</atom>
</scenario><right><answer>a</answer></right></question>
<question type="text"><scenario>
<atom type="text">Q2?</atom>
</scenario><right/></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    qs = list(res.package.iter_questions())
    assert qs[0].exclude_reason == "missing_media"
    assert qs[1].exclude_reason == "no_right_answer"
    assert res.report.status == C.CompatStatus.UNSUPPORTED


def test_html_item_non_executable():
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R"><themes>
<theme name="T"><questions><question price="1"><params>
<param name="question" type="content">
<item type="html" isRef="True">@Html/page.html</item>
<item type="text">Смотрите страницу</item>
</param></params><right><answer>a</answer></right>
</question></questions></theme></themes></round></rounds></package>"""
    data = _zip_bytes({
        "content.xml": xml,
        "Html/page.html": "<script>alert(1)</script>hi",
    })
    res = import_siq_v2(data)
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    html_item = q.phase(C.PhaseKind.QUESTION).items[0]
    assert html_item.kind == C.ItemKind.HTML
    asset = next(a for a in res.assets
                 if a.key == html_item.asset_key)
    assert asset.mime == "text/html"


def test_multiple_media_and_waitforfinish_groups():
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R"><themes>
<theme name="T"><questions><question price="1"><params>
<param name="question" type="content">
<item type="text">Слайд 1</item>
<item type="image" isRef="True" waitForFinish="False">@Images/1.png</item>
<item type="image" isRef="True" waitForFinish="False"
      parallelGroup="slide">@Images/2.png</item>
<item type="video" isRef="True" duration="00:01:30"
      placement="background">@Video/v.mp4</item>
<item type="audio" isRef="True">@Audio/a.mp3</item>
</param></params><right><answer>a</answer></right>
</question></questions></theme></themes></round></rounds></package>"""
    data = _zip_bytes({
        "content.xml": xml,
        "Images/1.png": _png(), "Images/2.png": _png(),
        "Video/v.mp4": b"\x00" * 100,
        "Audio/a.mp3": b"ID3" + b"\x00" * 50,
    })
    res = import_siq_v2(data)
    q = list(res.package.iter_questions())[0]
    items = q.phase(C.PhaseKind.QUESTION).items
    assert len(items) == 5
    assert items[1].wait_for_finish is False
    assert items[2].parallel_group == "slide"
    assert items[3].kind == C.ItemKind.VIDEO
    assert items[3].duration_ms == 90000
    assert items[3].placement == C.Placement.BACKGROUND
    assert items[4].kind == C.ItemKind.AUDIO
    # audio default placement = background (C# default)
    assert items[4].placement == C.Placement.BACKGROUND
    kinds = {a.kind for a in res.assets}
    assert C.ItemKind.VIDEO in kinds and C.ItemKind.AUDIO in kinds


def test_unknown_attrs_preserved_in_extra():
    xml = """<?xml version="1.0"?>
<package version="5" name="P" customPkg="yes"><rounds><round name="R">
<themes><theme name="T"><questions><question price="1" qAttr="z">
<params><param name="question" type="content" pAttr="w">
<item type="text" iAttr="v">Q?</item>
<param name="mystery" type="simple">val</param>
</param></params><right><answer>a</answer></right>
</question></questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    pkg = res.package
    assert pkg.extra.get("customPkg") == "yes"
    q = list(pkg.iter_questions())[0]
    assert q.extra["params"]  # params-структура сохранена
    item = q.phase(C.PhaseKind.QUESTION).items[0]
    assert item.extra.get("iAttr") == "v"
    qp = next(p for p in q.extra["params"]
              if p["name"] == "question")
    assert qp["attrs"].get("pAttr") == "w"


# ------------------------------------------------------------------ security

def test_zip_slip_and_xxe_rejected():
    with pytest.raises(SiqV2ImportError):
        import_siq_v2(_zip_bytes({"../evil.txt": b"x"}))
    with pytest.raises(SiqV2ImportError):
        import_siq_v2(_zip_bytes({
            "content.xml":
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "y">]>'
            b'<package version="4"/>'
        }))


def test_bad_version_and_missing_content():
    with pytest.raises(SiqV2ImportError, match="unsupported_version"):
        import_siq_v2(_zip_bytes({
            "content.xml": '<package version="6"/>'}))
    with pytest.raises(SiqV2ImportError, match="missing_content_xml"):
        import_siq_v2(_zip_bytes({"other.xml": "<x/>"}))


def test_empty_question_price_minus_one():
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R"><themes>
<theme name="T"><questions>
<question price="-1"><params/><right/></question>
<question price="100"><params><param name="question"
 type="content"><item type="text">Q?</item></param></params>
<right><answer>a</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    qs = list(res.package.iter_questions())
    assert qs[0].status == "excluded"
    assert "invalid_price" in (qs[0].exclude_reason or "")
    assert qs[1].status == "active"


def test_package_key_fallback_sha256():
    xml = """<?xml version="1.0"?>
<package version="5" name="NoId"><rounds><round name="R"><themes>
<theme name="T"><questions><question price="1"><params>
<param name="question" type="content"><item type="text">Q</item>
</param></params><right><answer>a</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    data = _zip_bytes({"content.xml": xml})
    res = import_siq_v2(data)
    import hashlib
    assert res.package.package_key == \
        f"sha256:{hashlib.sha256(data).hexdigest()}"
    q = list(res.package.iter_questions())[0]
    assert q.question_key.startswith("sha256:")


def test_ir_serialization_roundtrip():
    res = import_siq_v2(_v5_pack())
    d = C.ir_package_to_dict(res.package)
    pkg2 = C.ir_package_from_dict(d)
    assert pkg2.package_key == res.package.package_key
    q1 = list(pkg2.iter_questions())[0]
    assert q1.question_key == "pkg1#1"
    assert q1.answer.aliases == ("Париж", "Paris")
    # RenderPlan QUESTION не содержит ответов
    plan = C.build_render_plan(q1, C.PhaseKind.QUESTION)
    assert C.plan_is_public(plan)
    assert plan.question_key == "pkg1#1"


def test_file_import_with_media_dir(tmp_path):
    siq = tmp_path / "pack.siq"
    siq.write_bytes(_v5_pack())
    media_dir = tmp_path / "media"
    res = import_siq_v2_file(siq, media_dir=media_dir)
    assert res.media_files == {}
    assert (media_dir / "Images" / "paris.png").exists()
    img_asset = next(a for a in res.assets
                     if a.archive_path == "Images/paris.png")
    assert img_asset.storage_path == "Images/paris.png"
    assert img_asset.status == C.AssetStatus.STORED
