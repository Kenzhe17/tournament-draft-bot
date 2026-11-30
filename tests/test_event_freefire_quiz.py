import copy
import random
import unittest

from services import freefire_quiz as fq


class FreeFireQuizTests(unittest.TestCase):
    def setUp(self):
        self.data = fq.load_catalog()
        self.entry = self.data["entries"][0]

    def test_catalog(self):
        self.assertEqual(fq.validate_catalog(self.data), [])
        self.assertGreaterEqual(len(self.data["entries"]), fq.MIN_ENTRIES)
        counts = {c: 0 for c in fq.CATEGORIES}
        for e in self.data["entries"]:
            counts[e["category"]] += 1
            self.assertTrue(e["enabled"])
        for c in fq.CATEGORIES:
            self.assertGreaterEqual(counts[c], fq.MIN_PER_CATEGORY, c)
        self.assertEqual({e["difficulty"] for e in self.data["entries"]},
                         set(fq.DIFFICULTIES))
        self.assertTrue(self.data["sources"])

    def test_all_answers(self):
        for entry in self.data["entries"]:
            cfg = fq.make_config(entry)
            for a in entry["accepted"]:
                self.assertTrue(fq.correct(cfg, a), entry["id"])
                self.assertTrue(fq.correct(cfg, "  " + a.upper() + "  "), entry["id"])
            self.assertFalse(fq.correct(cfg, "wrong response"), entry["id"])

    def test_normalization_strict(self):
        self.assertTrue(fq.answer_matches("  Sub-Machine   Gun ", ["Sub-Machine Gun"]))
        self.assertTrue(fq.answer_matches("sub–machine gun", ["Sub-Machine Gun"]))
        self.assertFalse(fq.answer_matches("Sub Machine Gun", ["Sub-Machine Gun"]))
        self.assertFalse(fq.answer_matches("M1887!", ["M1887"]))
        self.assertFalse(fq.answer_matches("ответ: M1887", ["M1887"]))
        self.assertFalse(fq.answer_matches("M188", ["M1887"]))

    def test_snapshot(self):
        entry = copy.deepcopy(self.entry)
        cfg = fq.make_config(entry)
        old = cfg["accepted"][:]
        entry["accepted"].append("changed")
        self.assertEqual(cfg["accepted"], old)

    def test_public_payload_privacy(self):
        cfg = fq.make_config(self.entry)
        payload = fq.public_payload(cfg, now=100.0, start_ts=90.0)
        self.assertNotIn("answer", payload)
        self.assertNotIn("accepted", payload)
        self.assertNotIn("source_refs", payload)
        self.assertNotIn("source_version", payload)
        self.assertNotIn(cfg["answer"], str(payload))
        self.assertIn("Категория:", payload["puzzle"])

    def test_active_and_final_privacy(self):
        cfg = fq.make_config(self.entry)
        active = fq.active_text(cfg, "100 монет", 1234)
        self.assertNotIn("answer", active)
        self.assertNotIn("accepted", active)
        self.assertNotIn(cfg["answer"], str(active))
        final = fq.final_text(cfg, None)
        self.assertEqual(final["answer"], cfg["answer"])
        self.assertIsNone(final["winner"])
        final_w = fq.final_text(cfg, 42, "100 монет", 3.5)
        self.assertEqual(final_w["winner"], "<@42>")
        self.assertEqual(final_w["reward"], "100 монет")

    def test_pick_entry_filters(self):
        rng = random.Random(1)
        entries = [e for e in self.data["entries"] if e["enabled"]]
        picked = fq.pick_entry(rng=rng, entries=entries)
        self.assertIsNotNone(picked)
        self.assertIn(picked["category"], fq.CATEGORIES)
        # exclude everything -> None, no infinite loop
        all_ids = {e["id"] for e in entries}
        self.assertIsNone(fq.pick_entry(rng=rng, entries=entries, exclude_ids=all_ids))
        # disabled category leaves others
        one_cat = picked["category"]
        others = [c for c in fq.CATEGORIES if c != one_cat]
        picked2 = fq.pick_entry(rng=rng, entries=entries,
                                disabled_categories=[one_cat])
        self.assertIsNotNone(picked2)
        self.assertIn(picked2["category"], others)
        # difficulty weights: zero out all but hard
        hard_only = fq.pick_entry(
            rng=rng, entries=entries,
            difficulty_weights={"easy": 0, "medium": 0, "hard": 1})
        self.assertEqual(hard_only["difficulty"], "hard")
        self.assertIsNone(fq.pick_entry(rng=rng, entries=entries,
                                        difficulty_weights={"*": 0}))

    def test_chat_verdict_first_correct(self):
        cfg = fq.make_config(self.entry)
        correct_text = self.entry["accepted"][0]
        wrong = fq.chat_verdict(cfg, {}, 1, "wrong response", now=10.0)
        self.assertFalse(wrong["ok"])
        self.assertIsNone(wrong["deny"])
        verdict = fq.chat_verdict(cfg, {}, 1, correct_text, now=11.0)
        self.assertTrue(verdict["ok"])
        self.assertEqual(verdict["patch"], {"winner": 1})
        self.assertEqual(verdict["must_absent"], ("winner",))
        self.assertEqual(verdict["finish"], "correct_answer")
        # once winner exists, even correct answers are denied
        actions = {"winner": 1}
        denied = fq.chat_verdict(cfg, actions, 2, correct_text, now=12.0)
        self.assertFalse(denied["ok"])
        self.assertIn("Победитель", denied["deny"])

    def test_compute_outcome(self):
        cfg = fq.make_config(self.entry)
        no_answer = fq.compute_outcome(cfg, {}, {"amount": 100}, now=1.0)
        self.assertEqual(no_answer["winners"], [])
        self.assertEqual(no_answer["reason"], "no_answer")
        win = fq.compute_outcome(cfg, {"winner": 7}, {"amount": 100}, now=1.0)
        self.assertEqual(win["winners"], [7])
        self.assertEqual(win["reason"], "correct_answer")
        self.assertEqual(win["payout"], 100)
        bad = fq.compute_outcome(cfg, {"winner": "x"}, {"amount": 100}, now=1.0)
        self.assertEqual(bad["reason"], "bad_winner")

    def test_evaluate(self):
        cfg = fq.make_config(self.entry)
        ok = fq.evaluate(cfg, self.entry["accepted"][0])
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["reason"], "correct")
        bad = fq.evaluate(cfg, "")
        self.assertFalse(bad["ok"])
        self.assertFalse(bad["valid"])

    def test_invalid_import(self):
        for key, value in [("accepted", [None]), ("category", []),
                           ("question", False), ("answer", 3),
                           ("enabled", "yes"), ("difficulty", []),
                           ("source_refs", [])]:
            d = copy.deepcopy(self.data)
            d["entries"][0][key] = value
            self.assertTrue(fq.validate_catalog(d), key)

    def test_duplicate_and_answer_leak(self):
        d = copy.deepcopy(self.data)
        d["entries"].append(copy.deepcopy(d["entries"][0]))
        self.assertTrue(fq.validate_catalog(d))
        d2 = copy.deepcopy(self.data)
        e = d2["entries"][0]
        e["question"] = f"Ответ: {e['answer']} ?"
        self.assertTrue(fq.validate_catalog(d2))

    def test_wrong_type(self):
        self.assertTrue(fq.validate_catalog(None))
        self.assertTrue(fq.validate_catalog({"entries": [42]}))


if __name__ == "__main__":
    unittest.main()
