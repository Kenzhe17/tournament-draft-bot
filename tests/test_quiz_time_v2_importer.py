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
    # P0.6: EXPLANATION-фазы из showmanComments НЕТ — это серверные
    # метаданные, не публичный контент.
    assert kinds == [C.PhaseKind.QUESTION, C.PhaseKind.ANSWER]
    assert q1.showman_comments == "пояснение ведущего"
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
    # showmanComments — только metadata, публичной EXPLANATION-фазы нет
    assert q1.phase(C.PhaseKind.EXPLANATION) is None
    assert q1.showman_comments == "пояснение ведущего"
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
    assert "unsupported_mechanic" in (
        q2.exclude_reason or "")
    # package report — partial
    assert res.report.status == C.CompatStatus.PARTIAL
    # активы: logo + 3 media вопроса 1 + 1 media вопроса 3 = 5
    stored = [a for a in res.assets if a.status == C.AssetStatus.STORED]
    assert len(stored) == 5
    assert all(a.sha256 and a.size for a in stored)


def test_v5_media_files_returned():
    res = import_siq_v2(_v5_pack())
    # storage_path = {digest[:16]}/{decoded rel} — digest-scope
    # защищает assets других ревизий от перезаписи.
    keys = [k for k in res.media_files if k.endswith("Images/paris.png")]
    assert len(keys) == 1
    assert res.media_files[keys[0]] == _png()


# ------------------------------------------------------------------ v4 core

_V4_XML = """<?xml version="1.0" encoding="UTF-8"?>
<package id="v4pack" name="V4 Pack" version="4" language="ru">
  <info><author>V4 Author</author></info>
  <round name="R1">
    <theme name="T1">
      <question type="simple" price="100">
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
    assert "unsupported_mechanic" in (q2.exclude_reason or "")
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
    # NumericRule сохранён в IR, но kind=NUMERIC вне playable scope.
    assert q.status == "unsupported"
    assert q.exclude_reason == "answer_kind_not_playable"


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
    # typed Choice: correct-флаг — источник истины reveal (§8.10).
    assert len(q.answer.choices) == 2
    assert q.answer.choices[0].id == "A"
    assert q.answer.choices[0].correct is True
    assert q.answer.choices[0].text == "Раз"
    assert q.answer.choices[1].id == "B"
    assert q.answer.choices[1].correct is False
    assert C.answer_display_text(q.answer) == "Раз"
    assert q.answer.aliases == ("A",)
    # полный typed список вариантов — в extra, с correct-маппингом.
    opts = q.answer.extra["choice_options"]
    assert [o["label"] for o in opts] == ["A", "B"]
    assert [o["index"] for o in opts] == [0, 1]
    assert opts[0]["text"] == "Раз" and opts[1]["text"] == "Два"
    assert opts[0]["correct"] is True and opts[1]["correct"] is False
    # варианты попадают в QUESTION RenderPlan без пометки правильного
    qitems = q.phase(C.PhaseKind.QUESTION).items
    opt_items = [i for i in qitems if i.extra.get("choice_option")]
    assert [i.extra["choice_option"] for i in opt_items] == ["A", "B"]
    assert all("correct" not in i.extra for i in opt_items)
    # choice kind сохранён в IR, но не playable (§12.1).
    assert q.status == "unsupported"
    assert q.exclude_reason == "answer_kind_not_playable"


def test_point_and_client_answer_types_unsupported():
    for at in ("point", "client", "weirdCustom"):
        xml = _v5_answer_xml(
            _q_param() + f'<param name="answerType">{at}</param>')
        res = import_siq_v2(_zip_bytes({"content.xml": xml}))
        q = list(res.package.iter_questions())[0]
        assert q.status == "unsupported", at
        assert q.exclude_reason == "unsupported_answer_kind"


def test_script_question_unsupported():
    xml = _v5_answer_xml(
        _q_param(),
        extra_q="<script><step type=\"showContent\"/></script>")
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert "unsupported_media_kind" in (q.exclude_reason or "")
    assert "script_xml" in q.extra


# ------------------------------------------------------------------ media

def test_cyrillic_percent_encoded_names():
    fname = "Images/" + quote("Мииила.JPG")
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>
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
    # storage_path — {digest[:16]}/ + декодированное каноническое имя.
    digest16 = res.package.source_digest[:16]
    assert asset.archive_path == fname.replace("\\", "/")
    assert asset.storage_path == f"{digest16}/Images/Мииила.JPG"
    assert asset.status == C.AssetStatus.STORED


def test_ambiguous_media_match_rejected():
    """ref 'x.png' совпадает и с Images/x.png, и с Audio/x.png —
    неоднозначность детектируется, вопрос исключается."""
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>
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
    assert "asset_not_ready" in (q.exclude_reason or "")
    assert any(i.code == "ambiguous_media" for i in res.report.issues)


def test_external_media_not_downloaded():
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>
<atom type="image">https://evil.example/x.png</atom>
<atom type="text">Q?</atom>
</scenario><right><answer>a</answer></right></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert q.exclude_reason == "asset_not_ready"
    assert res.media_files == {}
    ext = [a for a in res.assets
           if a.extra.get("external_url")]
    assert ext and ext[0].status == C.AssetStatus.REJECTED


def test_missing_media_and_no_right_answer():
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>
<atom type="image">@Images/nope.png</atom>
<atom type="text">Q?</atom>
</scenario><right><answer>a</answer></right></question>
<question type="simple"><scenario>
<atom type="text">Q2?</atom>
</scenario><right/></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    qs = list(res.package.iter_questions())
    assert qs[0].exclude_reason == "asset_not_ready"
    assert qs[1].exclude_reason == "empty_answer"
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
    # HTML — unsupported_media_kind, но item сохраняется в IR.
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_media_kind"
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
    assert "invalid_question" in (qs[0].exclude_reason or "")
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
    # storage_path = {digest[:16]}/Images/paris.png; staging очищен.
    digest16 = res.package.source_digest[:16]
    expected = media_dir / digest16 / "Images" / "paris.png"
    assert expected.exists()
    assert not (media_dir / ".qt2-staging" / digest16).exists() \
        or not any((media_dir / ".qt2-staging" / digest16)
                   .rglob("*.png"))
    img_asset = next(a for a in res.assets
                     if a.archive_path == "Images/paris.png")
    assert img_asset.storage_path == f"{digest16}/Images/paris.png"
    assert img_asset.status == C.AssetStatus.STORED
    assert img_asset.extra.get("prepared") is False


# ============================================================ review P0.x

def _simple_v4(qinner: str, right: str = "<answer>a</answer>") -> bytes:
    return _zip_bytes({"content.xml": f"""<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>{qinner}</scenario>
<right>{right}</right></question>
</theme></round></package>"""})


def test_p01_answer_phase_without_answer_content():
    """Обычный текстовый вопрос без answer-scenario: ANSWER-фаза
    синтезируется, RenderPlan QUESTION+ANSWER строятся."""
    res = import_siq_v2(_simple_v4("<atom type='text'>Столица?</atom>"))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    kinds = [p.kind for p in q.phases]
    assert kinds == [C.PhaseKind.QUESTION, C.PhaseKind.ANSWER]
    aitems = q.phase(C.PhaseKind.ANSWER).items
    assert len(aitems) == 1
    assert aitems[0].extra.get("synthetic_answer_reveal") is True
    # RenderPlan coverage: оба плана публичны и без missing_phase.
    qp = C.build_render_plan(q, C.PhaseKind.QUESTION)
    ap = C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert C.plan_is_public(qp) and C.plan_is_public(ap)
    assert ap.reveal is not None and ap.reveal.display_text


def test_p01_media_only_question_answer_coverage():
    """Media-only вопрос: ANSWER RenderPlan тоже доступен."""
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question type="simple"><scenario>
<atom type="image">@Images/x.png</atom>
</scenario><right><answer>x</answer></right></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml, "Images/x.png": _png()}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    assert "media_only_question" in q.diagnostics
    ap = C.build_render_plan(q, C.PhaseKind.ANSWER)
    assert ap.phase == C.PhaseKind.ANSWER


def test_p02_choice_options_with_media():
    """Выбор: правильный вариант B с картинкой, неправильный A.
    Варианты в QUESTION-плане без correct-метки; медиа варианта
    резолвится в asset_key и попадает в choice_options."""
    xml = _v5_answer_xml(
        _q_param() +
        '<param name="answerType">select</param>'
        '<param name="answerOptions" type="group">'
        '<param name="A" type="content">'
        '<item type="text">Вариант А</item></param>'
        '<param name="B" type="content">'
        '<item type="text">Вариант Б</item>'
        '<item type="image" isRef="True">@Images/b.png</item></param>'
        '</param>',
        right="<answer>Вариант Б</answer>")
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml, "Images/b.png": _png()}))
    q = list(res.package.iter_questions())[0]
    # choice не playable, но typed Choice с correct-флагами в IR.
    assert q.status == "unsupported"
    assert q.exclude_reason == "answer_kind_not_playable"
    assert q.answer.kind == C.AnswerKind.CHOICE
    correct = [c for c in q.answer.choices if c.correct]
    assert [c.id for c in correct] == ["B"]
    assert correct[0].text == "Вариант Б"
    assert C.answer_display_text(q.answer) == "Вариант Б"
    assert correct[0].asset_key is not None
    opts = q.answer.extra["choice_options"]
    assert [o["label"] for o in opts] == ["A", "B"]
    assert opts[0]["correct"] is False
    assert opts[1]["correct"] is True
    assert len(opts[1]["asset_keys"]) == 1
    # image варианта B — ContentItem QUESTION-фазы с asset_key,
    # без пометки правильного.
    b_items = [i for i in q.phase(C.PhaseKind.QUESTION).items
               if i.extra.get("choice_option") == "B"]
    assert any(i.kind == C.ItemKind.IMAGE and i.asset_key
               for i in b_items)
    assert all("correct" not in i.extra for i in b_items)


def test_p03_fail_closed_unknown_semantics():
    """Неизвестные atom/item types, placement, media без ref,
    вопрос без QUESTION-фазы — точные reasons, не silent text."""
    # v4 unknown atom type
    res = import_siq_v2(_simple_v4(
        "<atom type='text'>Q?</atom><atom type='hologram'>x</atom>"))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_media_kind"
    assert any("hologram" in d for d in q.diagnostics)
    # v5 unknown item type
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="hologram">Q?</item></param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_media_kind"
    # invalid placement
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="text" placement="sideways">Q?</item></param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_mechanic"
    # media item без isRef
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="image">pic.png</item></param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert q.exclude_reason == "invalid_question"
    # invalid duration -> warning issue, вопрос остаётся active
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="text" duration="abc">Q?</item></param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    assert any(i.code == "invalid_duration"
               for i in res.report.issues)
    # вопрос только с answer-контентом, без question -> excluded
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R"><themes>
<theme name="T"><questions><question price="1"><params>
<param name="answer" type="content">
<item type="text">only answer</item></param>
</params><right><answer>a</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert "missing_phase" in (q.exclude_reason or "")


def test_p05_quota_and_no_revision_overwrite(tmp_path, monkeypatch):
    """Квота импорта + digest-scope: разные пакеты с одинаковыми
    именами медиа не перезаписывают друг друга."""
    monkeypatch.setenv("QUIZ_SIQ_IMPORT_QUOTA_BYTES", "10")
    siq = tmp_path / "q.siq"
    siq.write_bytes(_v5_pack())
    media_dir = tmp_path / "media"
    with pytest.raises(SiqV2ImportError, match="import_quota_exceeded"):
        import_siq_v2_file(siq, media_dir=media_dir)
    monkeypatch.delenv("QUIZ_SIQ_IMPORT_QUOTA_BYTES")
    # staging не должен остаться после ошибки.
    leftovers = list(media_dir.rglob("*.png")) if media_dir.exists() else []
    assert leftovers == []
    # два разных пакета, одно имя медиа -> разные digest-каталоги.
    p1 = _zip_bytes({"content.xml": _V5_XML.replace("pkg1", "pa"),
                     "Images/paris.png": _png()})
    p2 = _zip_bytes({"content.xml": _V5_XML.replace("pkg1", "pb"),
                     "Images/paris.png": _png()})
    r1 = import_siq_v2(p1)
    r2 = import_siq_v2(p2)
    s1 = {a.storage_path for a in r1.assets if a.archive_path}
    s2 = {a.storage_path for a in r2.assets if a.archive_path}
    assert s1.isdisjoint(s2)


def test_p06_showman_never_in_render_plans():
    """showman_comments — серверные метаданные: не попадают ни в
    одну публичную фазу/RenderPlan."""
    res = import_siq_v2(_v5_pack())
    q = list(res.package.iter_questions())[0]
    assert q.showman_comments == "пояснение ведущего"
    for kind in (C.PhaseKind.QUESTION, C.PhaseKind.ANSWER):
        plan = C.build_render_plan(q, kind)
        blob = str(plan.to_public_dict())
        assert "пояснение ведущего" not in blob
        assert C.plan_is_public(plan)


# ================================================== final scope (§12)

def _v4_q(qattrs: str, inner: str,
          right: str = "<answer>a</answer>") -> bytes:
    return _zip_bytes({"content.xml": f"""<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question {qattrs}><scenario>{inner}</scenario>
<right>{right}</right></question>
</theme></round></package>"""})


def test_forall_mechanic_playable_both_versions():
    """forAll — разрешённая механика (§12.1): v4 attr и v5 attr."""
    for ver, qopen in (
            ("4", '<question type="forAll">'),
            ("5", '<question type="forAll"><params>'
                  '<param name="question" type="content">'
                  '<item type="text">Q?</item></param></params>')):
        close = "</question>"
        inner = ("<scenario><atom type='text'>Q?</atom></scenario>"
                 if ver == "4" else "")
        xml = f"""<?xml version="1.0"?>
<package version="{ver}" name="P"><round name="R"><theme name="T">
{qopen}{inner}<right><answer>a</answer></right>{close}
</theme></round></package>"""
        res = import_siq_v2(_zip_bytes({"content.xml": xml}))
        q = list(res.package.iter_questions())[0]
        assert q.status == "active", (ver, q.exclude_reason)
        assert q.question_type == "forAll"


def test_simple_default_and_legacy_type_element():
    """default(simple) playable; legacy <type name=simple> -> simple;
    неизвестный тип НЕ превращается в simple."""
    # v4 deprecated <type name="simple"> -> default mechanic
    xml = """<?xml version="1.0"?>
<package version="4" name="P"><round name="R"><theme name="T">
<question><type name="simple"/><scenario>
<atom type="text">Q?</atom></scenario>
<right><answer>a</answer></right></question>
</theme></round></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    # неизвестный qtype -> unsupported_qtype, не simple
    res = import_siq_v2(_v4_q('type="mysteryMechanic"',
                              "<atom type='text'>Q?</atom>"))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_qtype"
    # legacy auction -> unsupported_mechanic (upgrade->stake)
    res = import_siq_v2(_v4_q('type="auction"',
                              "<atom type='text'>Q?</atom>"))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_mechanic"


def test_plain_numeric_alias_is_playable():
    """Точный числовой ответ как обычная строка — playable alias."""
    xml = _v5_answer_xml(_q_param(), right="<answer>42</answer>")
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    assert q.answer.kind == C.AnswerKind.ALIASES
    assert q.answer.aliases == ("42",)
    # number БЕЗ deviation — всё равно NumericRule -> not playable
    xml = _v5_answer_xml(
        _q_param() + '<param name="answerType">number</param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "answer_kind_not_playable"
    assert q.answer.kind == C.AnswerKind.NUMERIC


def test_forall_v5_type_element_and_unknown_param():
    """Неизвестный top-level v5 param -> unsupported_mechanic;
    известные params (theme/price/selectionMode/answerDuration/
    completionMode) не блокируют."""
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<package id="p" name="P" version="5"><rounds><round name="R">
<themes><theme name="T"><questions><question>
<params>""" + _q_param() + """
<param name="theme">Кино</param>
<param name="price">250</param>
<param name="selectionMode">sequential</param>
<param name="answerDuration">30</param>
<param name="completionMode">firstCorrect</param>
</params><right><answer>a</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    # price из param -> cost
    assert q.cost == 250
    # неизвестный param
    xml = _v5_answer_xml(_q_param() + '<param name="mystery">x</param>')
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "unsupported"
    assert q.exclude_reason == "unsupported_mechanic"
    assert any("mystery" in d for d in q.diagnostics)


def test_ordered_media_sequence_preserved():
    """Порядок медиа-вопроса = порядок документа; asset_keys
    последовательны, phases не перемешиваются."""
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="text">Шаг 1</item>'
        '<item type="image" isRef="True">@Images/1.png</item>'
        '<item type="text">Шаг 2</item>'
        '<item type="image" isRef="True">@Images/2.png</item>'
        '<item type="audio" isRef="True">@Audio/a.mp3</item>'
        '</param>')
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml,
        "Images/1.png": _png(), "Images/2.png": _png(),
        "Audio/a.mp3": b"ID3" + b"\x00" * 32}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    items = q.phase(C.PhaseKind.QUESTION).items
    assert [i.kind for i in items] == [
        C.ItemKind.TEXT, C.ItemKind.IMAGE, C.ItemKind.TEXT,
        C.ItemKind.IMAGE, C.ItemKind.AUDIO]
    assert [i.value for i in items if i.kind == C.ItemKind.TEXT] == [
        "Шаг 1", "Шаг 2"]
    arcs = [a.archive_path for a in res.assets
            if a.key != f"{res.package.package_key}/logo"]
    assert arcs == ["Images/1.png", "Images/2.png", "Audio/a.mp3"]


def test_answer_only_media_missing_phase():
    """Вопрос только с answer-медиа без QUESTION-контента:
    missing_phase + asset_not_ready не теряются."""
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R"><themes>
<theme name="T"><questions><question price="1"><params>
<param name="answer" type="content">
<item type="image" isRef="True">@Images/ans.png</item></param>
</params><right><answer>a</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml, "Images/ans.png": _png()}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert q.exclude_reason == "missing_phase"
    # answer-медиа сохранено в IR/манифесте — семантика не потеряна.
    aitems = q.phase(C.PhaseKind.ANSWER).items
    assert aitems and aitems[0].asset_key


def test_mixed_scenario_multiple_reasons():
    """Один вопрос с несколькими независимыми отказами ->
    несколько canonical reasons/issues."""
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="image">no-ref.png</item>'   # invalid_question
        '<item type="html" isRef="True">@Html/p.html</item>'
        '</param>' +
        '<param name="answerType">select</param>',
        right="<answer>a</answer>")
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml, "Html/p.html": "<p>x</p>"}))
    q = list(res.package.iter_questions())[0]
    codes = {i.code for i in res.report.issues
             if i.question_key == q.question_key}
    assert "invalid_question" in codes
    assert "unsupported_media_kind" in codes
    assert "answer_kind_not_playable" in codes
    assert q.status == "unsupported"
    assert len(q.diagnostics) >= 3


def test_missing_answer_canonical_code():
    """Нет right-ответов -> empty_answer (canonical)."""
    res = import_siq_v2(_simple_v4("<atom type='text'>Q?</atom>",
                                   right=""))
    q = list(res.package.iter_questions())[0]
    assert q.status == "excluded"
    assert q.exclude_reason == "empty_answer"


def test_missing_name_element_no_crash():
    """Regression: <round>/<theme> без name-атрибута и без <name>-
    ребёнка не должны падать с AttributeError (corpus fp_* packs)."""
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round type="standart">
<themes><theme><questions>
<question price="100"><params>
<param name="question" type="content"><item type="text">Q?</item></param>
<param name="answer" type="content"><item type="text">A</item></param>
</params><right><answer>A</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    assert len(list(res.package.iter_questions())) == 1


def test_v5_empty_right_answer_param_becomes_alias():
    """SIQ5-вариант: пустой <right>, но param answer content несёт
    канонический текст — он становится alias (corpus sib_* packs)."""
    xml = _v5_answer_xml(
        '<param name="question" type="content">'
        '<item type="text">Что это?</item></param>'
        '<param name="answer" type="content">'
        '<item type="text">Standoff 2</item></param>',
        right="<answer />")
    res = import_siq_v2(_zip_bytes({"content.xml": xml}))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    assert "Standoff 2" in q.answer.aliases


def test_extensionless_and_jpe_media_accepted():
    """Regression: media без расширения и .jpe/.jfif принимаются —
    тип верифицируется по содержимому (corpus fp_10508/fp_12846)."""
    xml = """<?xml version="1.0"?>
<package version="5" name="P"><rounds><round name="R" type="standart">
<themes><theme name="T"><questions>
<question price="100"><params>
<param name="question" type="content">
<item type="image" isRef="True">@Images/noext</item>
<item type="image" isRef="True">@Images/pic.jpe</item>
</param>
<param name="answer" type="content"><item type="text">x</item></param>
</params><right><answer>x</answer></right></question>
</questions></theme></themes></round></rounds></package>"""
    res = import_siq_v2(_zip_bytes({
        "content.xml": xml,
        "Images/noext": _png(),
        "Images/pic.jpe": _png(),
    }))
    q = list(res.package.iter_questions())[0]
    assert q.status == "active"
    keys = [i.asset_key for i in q.phase(C.PhaseKind.QUESTION).items]
    assert all(keys)
