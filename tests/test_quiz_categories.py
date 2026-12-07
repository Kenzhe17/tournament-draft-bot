"""Unit tests — question-level categories & balanced selection.

Pure, no DB: slug resolution, keyword classification, group-balanced
random selection, insufficient-pool behavior (no substitution).
"""
from __future__ import annotations

from collections import Counter

from services.quiz_categories import (
    classify,
    question_categories,
    resolve_categories,
)
from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2.selection import core as SC
from services.quiz_time.v2.selection import fingerprint as FP


def _cand(key: str, group: str) -> SC.Candidate:
    return SC.Candidate(
        question_key=key, pack_id=1, revision_id=10, ordinal=1,
        fingerprint=FP.fingerprint_question(
            C.QuestionIR(question_key=key, ordinal=1,
                          phases=(C.Phase(
                              kind=C.PhaseKind.QUESTION,
                              items=(C.ContentItem(
                                  kind=C.ItemKind.TEXT,
                                  value=key),)),),
                          answer=C.AnswerSpec(
                              kind=C.AnswerKind.ALIASES,
                              aliases=("x",)),
                          status="active")),
        fingerprint_version=FP.FINGERPRINT_VERSION, group=group)


class TestResolve:
    def test_slugs_and_aliases(self):
        assert resolve_categories("anime, игры") == ["anime", "games"]
        assert resolve_categories("Аниме / манхва") == ["anime"]
        assert resolve_categories("мемы и интернет") == ["memes"]
        assert resolve_categories("казахстан и снг") == ["kz"]
        assert resolve_categories("все категории") == []
        assert resolve_categories("") == []
        assert resolve_categories("all") == []

    def test_unknown_dropped(self):
        assert resolve_categories("anime,foobar") == ["anime"]


class TestClassify:
    def test_pack_tag_priority(self):
        c = classify(text="Что это?", theme="Общее",
                     pack_tags=["Аниме вопросы"])
        assert "anime" in c["cats"] and c["primary"] == "anime"

    def test_theme_and_text(self):
        c = classify(text="Кто такой Гоку?", theme="Аниме",
                     pack_tags=[])
        assert c["primary"] == "anime"
        m = classify(text="Этот мем про краш", theme="",
                     pack_tags=[])
        assert "memes" in m["cats"]

    def test_multi_category(self):
        c = classify(text="Мем про доту из аниме", theme="",
                     pack_tags=["Мемы"])
        assert len(c["cats"]) >= 2

    def test_no_match(self):
        # Без совпадений cats пуст — unclassified не маскируется
        # под «общие знания».
        c = classify(text="2+2=?", theme="Математика", pack_tags=[])
        assert c["cats"] == set() and c["primary"] is None

    def test_general_requires_explicit_signal(self):
        c = classify(text="Назовите столицу Франции",
                     theme="Вопросы", pack_tags=[])
        assert "general" not in c["cats"]
        c = classify(text="Интересный факт: сколько будет 2+2?",
                     theme="Общие знания", pack_tags=[])
        assert "general" in c["cats"]

    def test_general_alias_resolution(self):
        assert resolve_categories("general") == ["general"]
        assert resolve_categories("общие знания,anime") == [
            "general", "anime"]

    def test_mixed_pack_tags_ignored_at_3plus_categories(self):
        # Пак с тегами 3+ категорий — фактическая солянка:
        # pack-сигнал игнорируется, вопрос классифицируется
        # по контенту (здесь — киберспорт/CS).
        tags = ["Аниме", "Музыка", "Мемы", "Игры", "Кино", "Спорт"]
        c = classify(text="Назовите турнир по сетке",
                     theme="Что было дальше", pack_tags=tags)
        assert "movies" not in c["cats"]
        assert "anime" not in c["cats"]

    def test_two_category_pack_tags_kept(self):
        # «Аниме, Мемы» — не солянка: pack-сигнал сохраняется.
        c = classify(text="Кто победил в битве?",
                     theme="Битва 1на1",
                     pack_tags=["Аниме", "Мемы"])
        assert "anime" in c["cats"] and "memes" in c["cats"]

    def test_kpop_generic_theme_needles_removed(self):
        # «участник команды»/«компания по описанию» — НЕ k-pop.
        c = classify(text="", theme="Назови участников команды",
                     pack_tags=[])
        assert "kpop" not in c["cats"]
        c = classify(text="", theme="Компания по описанию",
                     pack_tags=[])
        assert "kpop" not in c["cats"]

    def test_games_plural_needles(self):
        # «игры»/«игра» — полноценные формы (раньше 'игр' не
        # матчил из-за word-boundary на коротких needle'ах).
        c = classify(text="", theme="Flash-игры детства",
                     pack_tags=[])
        assert "games" in c["cats"]

    def test_question_categories_flat(self):
        flat = {"text": "Вопрос про бравл старс",
                "theme_name": "Мобильные", "round_name": "R",
                "question_key": "p#1"}
        c = question_categories(flat, [])
        assert "mobile" in c["cats"]


class TestBalancedSelect:
    def _pool(self, n_anime: int, n_memes: int) -> list[SC.Candidate]:
        return ([_cand(f"a{i}", "anime") for i in range(n_anime)]
                + [_cand(f"m{i}", "memes") for i in range(n_memes)])

    def test_balanced_round_robin(self):
        pool = self._pool(8, 2)
        res = SC.select(pool, policy=SC.SelectionPolicy(
            mode="random", count=6), guild_id=1, plan_id="b1",
            balance_groups=True)
        gmap = {c.question_key: c.group for c in pool}
        cnt = Counter(gmap[i.question_key] for i in res.plan.items)
        assert cnt["memes"] == 2 and cnt["anime"] == 4

    def test_unbalanced_can_starve_small(self):
        # sanity: без баланса распределение не гарантировано
        pool = self._pool(8, 2)
        res = SC.select(pool, policy=SC.SelectionPolicy(
            mode="random", count=6), guild_id=1, plan_id="b2",
            balance_groups=False)
        assert res.counts.selected == 6

    def test_insufficient_pool_no_substitution(self):
        # categories фильтр уже применён выше по стеку — здесь
        # проверяем, что shortage честно репортится, без добора
        # «лишних» групп: eligible=2, count=6 -> selected=2.
        pool = self._pool(0, 2)
        res = SC.select(pool, policy=SC.SelectionPolicy(
            mode="random", count=6), guild_id=1, plan_id="b3",
            balance_groups=True)
        assert res.counts.selected == 2
        assert res.counts.shortage == 4

    def test_unsupported_never_selected(self):
        pool = self._pool(2, 2)
        pool[0] = SC.Candidate(
            question_key="bad", pack_id=1, revision_id=10, ordinal=9,
            fingerprint="x" * 64,
            fingerprint_version=FP.FINGERPRINT_VERSION,
            unsupported_reason="R_MEDIA_MISSING", group="anime")
        res = SC.select(pool, policy=SC.SelectionPolicy(
            mode="random", count=4), guild_id=1, plan_id="b4",
            balance_groups=True)
        assert res.counts.unsupported == 1
        assert all(i.question_key != "bad" for i in res.plan.items)
