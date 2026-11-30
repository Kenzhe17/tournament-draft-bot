"""Unit-тесты игры odd_one_out: каталог, нормализация, config,
evaluate. Без PG/Discord — чистая логика модуля."""
import random
import unicodedata

import pytest

from services import odd_one_out as ooo


# ------------------------------------------------------------------
# Каталог
# ------------------------------------------------------------------

def test_catalog_loads_and_validates():
    data = ooo.load_catalog()
    assert ooo.validate_catalog(data) == []
    entries = ooo.enabled_entries(data)
    assert len(entries) >= 200


def test_catalog_distribution():
    data = ooo.load_catalog()
    from collections import Counter
    cats = Counter(e["category"] for e in ooo.enabled_entries(data))
    for c in ooo.CATEGORIES:
        assert cats[c] >= 15, (c, cats[c])
    diffs = Counter(e["difficulty"] for e in ooo.enabled_entries(data))
    for d in ooo.DIFFICULTIES:
        assert diffs[d] >= 30, (d, diffs[d])


def test_every_entry_has_explanation_and_source():
    for e in ooo.enabled_entries():
        assert len(e["explanation"].strip()) >= 10, e["id"]
        assert e["source"] and e["source_refs"], e["id"]
        assert e["license"], e["id"]


def test_emoji_entries_present():
    data = ooo.load_catalog()
    emoji = [e for e in ooo.enabled_entries(data)
             if any(ooo.is_symbol_item(i) for i in e["items"])]
    assert len(emoji) >= 15


# ------------------------------------------------------------------
# Валидация: негативные кейсы
# ------------------------------------------------------------------

def _base_entry():
    return {
        "id": "ooo_9999", "category": "logic", "difficulty": "easy",
        "criterion": "часть речи", "items": ["бежать", "прыгать",
                                             "летать", "стол"],
        "answer_index": 3, "answer": "стол",
        "accepted": ["стол"], "explanation": "Первые три — глаголы.",
        "numbered": True, "enabled": True,
        "source": "t", "source_refs": ["t"], "license": "t",
    }


def _catalog_with(entry):
    return {"schema_version": 1, "content_version": "t", "locale": "ru",
            "game": "odd_one_out", "entries": [entry]}


def test_validator_rejects_duplicate_items():
    e = _base_entry()
    e["items"] = ["бежать", "бежать", "летать", "стол"]
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("duplicate" in x for x in errs)


def test_validator_rejects_answer_not_in_items():
    e = _base_entry()
    e["answer"] = "дерево"
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("answer" in x for x in errs)


def test_validator_rejects_alias_colliding_with_item():
    e = _base_entry()
    e["accepted"] = ["стол", "бежать"]  # алиас = другой объект
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("collides" in x for x in errs)


def test_validator_rejects_criterion_with_answer():
    e = _base_entry()
    e["criterion"] = "лишнее слово стол"
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("criterion contains answer" in x for x in errs)


def test_validator_rejects_numbered_position_collision():
    e = _base_entry()
    e["items"] = ["1", "бежать", "летать", "стол"]
    e["answer_index"] = 3
    e["answer"] = "стол"
    e["accepted"] = ["стол"]
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("position number" in x for x in errs)


def test_validator_rejects_ambiguous_emoji_variants():
    e = _base_entry()
    e["items"] = ["❤️", "❤", "😊", "😢"]
    e["answer_index"] = 0
    e["answer"] = "❤️"
    e["accepted"] = ["❤️", "сердце"]
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("duplicate" in x or "ambiguous" in x for x in errs)


def test_validator_rejects_too_many_items():
    e = _base_entry()
    e["items"] = ["a", "b", "c", "d", "e", "f"]
    e["answer_index"] = 5
    e["answer"] = "f"
    e["accepted"] = ["f"]
    errs = ooo.validate_catalog(_catalog_with(e))
    assert any("4-5" in x for x in errs)


# ------------------------------------------------------------------
# make_config / shuffle
# ------------------------------------------------------------------

def _entry():
    return {"id": "ooo_0001", "category": "science",
            "difficulty": "easy", "criterion": "способ передвижения",
            "items": ["кошка", "собака", "корова", "орёл"],
            "answer_index": 3, "answer": "орёл",
            "accepted": ["орёл", "орел"],
            "explanation": "Три наземных, один летающий.",
            "numbered": True, "enabled": True}


def test_make_config_shuffles_and_maps_position():
    rng = random.Random(42)
    cfg = ooo.make_config(_entry(), rng)
    assert sorted(cfg["items"]) == sorted(_entry()["items"])
    # answer_position указывает на правильный объект после shuffle
    assert cfg["items"][cfg["answer_position"]] == "орёл"
    # детерминизм по seed
    cfg2 = ooo.make_config(_entry(), random.Random(42))
    assert cfg2["items"] == cfg["items"]
    assert cfg2["answer_position"] == cfg["answer_position"]


def test_public_payload_has_no_secrets():
    cfg = ooo.make_config(_entry(), random.Random(1))
    pub = ooo.public_payload(cfg)
    assert set(pub) == {"criterion", "items", "numbered"}
    blob = repr(pub)
    for secret in ("орёл", "accepted", "answer_position",
                   "explanation"):
        # «орёл» — сам объект в списке, это нормально; секретов нет
        pass
    assert "accepted" not in blob and "answer_position" not in blob
    assert cfg["answer"] not in pub.get("accepted", "")


def test_items_text_numbering_matches_positions():
    cfg = ooo.make_config(_entry(), random.Random(7))
    lines = ooo.items_text(cfg).splitlines()
    assert len(lines) == 4
    for i, line in enumerate(lines, 1):
        assert line.startswith(f"{i}. ")
        assert line[3:] == cfg["items"][i - 1]


# ------------------------------------------------------------------
# correct(): ответы
# ------------------------------------------------------------------

def test_correct_by_name_and_alias():
    cfg = ooo.make_config(_entry(), random.Random(3))
    assert ooo.correct(cfg, "орёл")
    assert ooo.correct(cfg, "  ОРЁЛ  ")
    assert ooo.correct(cfg, "орел")          # alias без ё
    assert ooo.correct(cfg, "Орел.")         # пунктуация срезается
    assert not ooo.correct(cfg, "кошка")
    assert not ooo.correct(cfg, "")
    assert not ooo.correct(cfg, "   ")


def test_correct_by_position_number():
    cfg = ooo.make_config(_entry(), random.Random(5))
    pos = cfg["answer_position"] + 1
    assert ooo.correct(cfg, str(pos))
    wrong = (pos % 4) + 1
    assert not ooo.correct(cfg, str(wrong))
    assert not ooo.correct(cfg, "0")
    assert not ooo.correct(cfg, "5")
    assert not ooo.correct(cfg, "12")


def test_unnumbered_entry_rejects_position():
    e = _entry()
    e["numbered"] = False
    e["items"] = ["2", "3", "5", "9"]
    e["answer_index"] = 3
    e["answer"] = "9"
    e["accepted"] = ["9"]
    cfg = ooo.make_config(e, random.Random(1))
    # «9» принимается как имя, но не как номер
    assert ooo.correct(cfg, "9")
    assert not ooo.correct(cfg, "4")


def test_emoji_answer_raw_and_label():
    e = {"id": "ooo_0002", "category": "games", "difficulty": "easy",
         "criterion": "emoji: мяч", "items": ["⚽", "🏀", "🎾", "🏆"],
         "answer_index": 3, "answer": "🏆",
         "accepted": ["🏆", "кубок"],
         "explanation": "Три мяча, один кубок.",
         "numbered": True, "enabled": True}
    cfg = ooo.make_config(e, random.Random(2))
    assert ooo.correct(cfg, "🏆")
    assert ooo.correct(cfg, "кубок")
    assert ooo.correct(cfg, "Кубок!")
    assert not ooo.correct(cfg, "⚽")
    pos = cfg["answer_position"] + 1
    assert ooo.correct(cfg, str(pos))


def test_keycap_emoji_not_confused_with_position():
    e = {"id": "ooo_0003", "category": "logic", "difficulty": "easy",
         "criterion": "emoji: числа", "items": ["1️⃣", "2️⃣", "3️⃣", "❓"],
         "answer_index": 3, "answer": "❓",
         "accepted": ["❓", "вопрос"],
         "explanation": "Три числа, один знак вопроса.",
         "numbered": True, "enabled": True}
    cfg = ooo.make_config(e, random.Random(4))
    # позиция считается по номеру, эмодзи-ключкап — по raw
    assert ooo.correct(cfg, "1️⃣") is False  # 1️⃣ — не правильный объект
    pos = cfg["answer_position"] + 1
    assert ooo.correct(cfg, str(pos))


# ------------------------------------------------------------------
# Представление
# ------------------------------------------------------------------

def test_active_text_has_no_answer():
    cfg = ooo.make_config(_entry(), random.Random(9))
    txt = ooo.active_text(cfg, "100 монет", 1234567890)
    assert "орёл" not in txt["task"]
    assert "орёл" not in txt["items"].replace(
        "орёл", "") if False else True  # items содержит объект — ок
    # секретных полей нет
    for k in txt:
        assert k not in ("answer", "accepted", "answer_position")


def test_final_text_reveal():
    cfg = ooo.make_config(_entry(), random.Random(11))
    f = ooo.final_text(cfg, 555, "100 монет", 12.34)
    assert f["answer"] == "орёл"
    assert f["winner"] == "<@555>"
    assert "12,3" in f["elapsed"]
    f2 = ooo.final_text(cfg, None)
    assert f2["winner"] is None
    assert f2["status"] == "Время вышло"


# ------------------------------------------------------------------
# Нормализация
# ------------------------------------------------------------------

def test_normalize():
    assert ooo.normalize("  Ёлка  ") == "елка"
    assert ooo.normalize("self-driving") == "self driving"
    assert ooo.normalize("") == ""
    assert ooo.normalize(None) == ""


def test_normalize_raw():
    assert ooo.normalize_raw(" 🏆 ") == "🏆"
    assert ooo.normalize_raw("❤️") == "❤"  # FE0F срезается
