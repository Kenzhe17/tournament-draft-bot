import copy
import random
import re
import unittest

from services import character_guess as cg
from services.event_types import character_guess as ecg
from services.event_types.registry import (
    discover,
    get_spec,
    reset_for_tests,
)
from services.event_types.spec import ActionContext


def _ctx(cfg, actions=None, *, kind="chat", text=None, user_id=42,
         now=1000.0):
    return ActionContext(
        game_id=ecg.GAME_ID,
        event_id="e1",
        guild_id=1,
        channel_id=2,
        user_id=user_id,
        kind=kind,
        action=None,
        text=text,
        now=now,
        config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 350},
        rng=random.Random(0),
    )


class CharacterGuessSpecTests(unittest.TestCase):
    def setUp(self):
        self.spec = ecg.SPEC
        self.catalog = self.spec.catalog.bundled()
        self.assertIsNotNone(self.catalog)
        self.entry = copy.deepcopy(self.catalog["entries"][0])
        self.cfg = self.spec.make_config(
            {"type": "coins", "amount": 350}, {}, random.Random(0),
            content=self.entry)

    def test_registry_discovery(self):
        reset_for_tests()
        try:
            discover()
            self.assertIs(get_spec("character_guess"), self.spec)
        finally:
            reset_for_tests()

    def test_catalog_contract(self):
        self.assertEqual(self.spec.catalog.validate(self.catalog), [])
        self.assertEqual(self.spec.catalog.bundled_version(),
                         self.catalog["content_version"])
        self.assertEqual(len(self.catalog["entries"]), 30)
        stats = cg.catalog_stats()
        self.assertEqual(stats["characters"], 30)
        self.assertEqual(stats["by_difficulty"],
                         {"easy": 18, "medium": 9, "hard": 3})

    def test_make_config_and_public_payload_no_leak(self):
        cfg = self.cfg
        self.assertEqual(cfg["answer"], self.entry["answer"])
        self.assertIn(self.entry["answer"], cfg["accepted"])
        payload = self.spec.public_payload(cfg)
        text = cg.normalize(payload.get("puzzle", "") + " " +
                            payload.get("hint", ""))
        for secret in [cfg["answer"], *cfg["accepted"]]:
            ns = cg.normalize(secret)
            if len(ns) >= 3:
                self.assertIsNone(
                    re.search(rf"(?<!\w){re.escape(ns)}(?!\w)", text),
                    secret)
        self.assertIn(self.entry["question"], payload["puzzle"])
        self.assertEqual(payload["rows"], [])

    def test_make_config_requires_catalog_fields(self):
        for missing in ("answer", "accepted", "question", "franchise",
                        "work_id"):
            bad = copy.deepcopy(self.entry)
            bad.pop(missing)
            with self.assertRaises(ValueError):
                self.spec.make_config({}, {}, random.Random(0), content=bad)

    def test_validate_action_first_correct_and_race(self):
        good = self.spec.validate_action(
            _ctx(self.cfg, text=self.cfg["answer"]))
        self.assertTrue(good.ok)
        self.assertEqual(good.finish, "correct_answer")
        self.assertIn("winner", good.patch)
        self.assertIn("winner", good.must_absent)

        wrong = self.spec.validate_action(_ctx(self.cfg, text="нет"))
        self.assertFalse(wrong.ok)
        self.assertFalse(wrong.patch)

        raced = self.spec.validate_action(
            _ctx(self.cfg, actions={"winner": 7},
                 text=self.cfg["answer"]))
        self.assertFalse(raced.ok)

        button = self.spec.validate_action(
            _ctx(self.cfg, kind="button", text=self.cfg["answer"]))
        self.assertFalse(button.ok)

        empty = self.spec.validate_action(_ctx(self.cfg, text="   "))
        self.assertFalse(empty.ok)

    def test_compute_outcome_reveal_and_extra(self):
        outcome = self.spec.compute_outcome(
            self.cfg, {"winner": 42},
            {"type": "coins", "amount": 350}, 1001.0)
        self.assertEqual(outcome["winners"], [42])
        self.assertEqual(outcome["payout"], 350)
        self.assertEqual(outcome["reason"], "correct_answer")
        self.assertEqual(self.spec.reveal(self.cfg), self.cfg["answer"])

        none = self.spec.compute_outcome(self.cfg, {},
                                         {"type": "coins",
                                          "amount": 350}, 1001.0)
        self.assertEqual(none["winners"], [])
        self.assertEqual(none["reason"], "no_winner")
        extra = self.spec.result_extra(self.cfg, outcome)
        self.assertTrue(extra)
        self.assertLessEqual(len(extra), 8)

    def test_catalog_mutations_fail(self):
        for mutate in (
                lambda d: d["entries"][0].update(accepted=[None]),
                lambda d: d["entries"].append(copy.deepcopy(
                    d["entries"][0])),
                lambda d: d["entries"][0].update(
                    hint_type="image"),
                lambda d: d["entries"][0].update(question="@everyone x")):
            bad = copy.deepcopy(self.catalog)
            mutate(bad)
            self.assertTrue(self.spec.catalog.validate(bad))


if __name__ == "__main__":
    unittest.main()
