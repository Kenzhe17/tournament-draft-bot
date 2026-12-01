import copy
import re
import unittest

from services import character_guess as cg


class CharacterGuessCatalogTests(unittest.TestCase):
    def setUp(self):
        self.data = cg.load_catalog()
        self.entries = self.data["entries"]
        self.entry = self.entries[0]

    def test_catalog_shape_and_volume(self):
        self.assertEqual(cg.validate_catalog(self.data), [])
        self.assertEqual(len(self.entries), 250)
        self.assertEqual(len({e["character_key"] for e in self.entries}), 125)
        self.assertTrue(all(e["enabled"] for e in self.entries))
        self.assertEqual(
            {e["media_type"] for e in self.entries}, set(cg.MEDIA_TYPES))
        self.assertEqual(
            {e["category"] for e in self.entries}, set(cg.MEDIA_TYPES))
        self.assertEqual(
            {e["difficulty"] for e in self.entries}, set(cg.DIFFICULTIES))
        self.assertEqual({e["hint_type"] for e in self.entries}, {"text"})
        self.assertTrue(all(not e.get("media") for e in self.entries))

    def test_stats(self):
        stats = cg.catalog_stats()
        self.assertEqual(stats["entries"], 250)
        self.assertEqual(stats["characters"], 125)
        self.assertEqual(sum(stats["by_media_type"].values()), 250)

    def test_all_accepted_answers(self):
        for entry in self.entries:
            cfg = cg.make_config(entry)
            for alias in entry["accepted"]:
                self.assertTrue(cg.correct(cfg, alias), entry["id"])
                self.assertTrue(
                    cg.correct(cfg, "  " + alias.upper() + "  "), entry["id"])
            self.assertFalse(cg.correct(cfg, "wrong answer"), entry["id"])
            self.assertFalse(cg.correct(cfg, ""), entry["id"])

    def test_normalization_is_exact_only(self):
        self.assertEqual(cg.normalize("  Монки Д. Луффи!  "),
                         "монки д луффи")
        self.assertTrue(cg.answer_matches("Monkey D. Luffy",
                                          ["Monkey D. Luffy"]))
        self.assertTrue(cg.answer_matches("монки д луффи",
                                          ["Монки Д. Луффи"]))
        self.assertFalse(cg.answer_matches("монки д луффи",
                                           ["Monkey D. Luffy"]))
        self.assertFalse(cg.answer_matches("монки д", ["Monkey D. Luffy"]))
        self.assertTrue(cg.answer_matches("луффи!", ["Луффи", "Nami"]))
        self.assertFalse(cg.answer_matches("луффи и наями", ["Луффи", "Nami"]))
        self.assertFalse(cg.answer_matches("Гарри Поттер 2", ["Гарри Поттер"]))

    def test_evaluate_action(self):
        cfg = cg.make_config(self.entry)
        good = cg.evaluate(cfg, {"type": "chat_message",
                                 "text": cfg["accepted"][0]})
        self.assertTrue(good["valid"])
        self.assertTrue(good["correct"])
        bad = cg.evaluate(cfg, {"type": "chat_message", "text": "нет"})
        self.assertTrue(bad["valid"])
        self.assertFalse(bad["correct"])
        for action in ({"type": "button"}, {"type": "chat_message"},
                       {"type": "chat_message", "text": 123}):
            res = cg.evaluate(cfg, action)
            self.assertFalse(res["valid"], action)

    def test_public_payload_never_leaks_secret(self):
        for entry in self.entries:
            cfg = cg.make_config(entry)
            payload = cg.public_payload(cfg)
            text = payload["task"] + payload["instruction"]
            norm_q = cg.normalize(text)
            for secret in [cfg["answer"], *cfg["accepted"],
                           *entry["source_refs"]]:
                ns = cg.normalize(secret)
                if len(ns) < 3:
                    continue
                self.assertIsNone(
                    re.search(rf"(?<!\w){re.escape(ns)}(?!\w)", norm_q),
                    (entry["id"], secret))
            self.assertEqual(payload["input_mode"], "chat_message")
            self.assertEqual(payload["duration_seconds"], 30)

    def test_active_and_final_cards_hide_answers_until_reveal(self):
        cfg = cg.make_config(self.entry)
        active = cg.active_text(cfg, "350 монет", 1234)
        self.assertNotIn("answer", active)
        self.assertNotIn("accepted", active)
        self.assertNotIn("source_refs", active)
        final = cg.final_text(cfg, 42, "350 монет", 4.8)
        self.assertEqual(final["answer"], cfg["answer"])
        self.assertEqual(final["winner"], "<@42>")
        no_winner = cg.final_text(cfg, None)
        self.assertIsNone(no_winner["winner"])
        self.assertEqual(no_winner["answer"], cfg["answer"])

    def test_config_snapshot_and_prepare_alias(self):
        entry = copy.deepcopy(self.entry)
        cfg = cg.make_config(entry)
        before = cfg["accepted"][:]
        entry["accepted"].append("changed")
        self.assertEqual(cfg["accepted"], before)
        self.assertEqual(cg.prepare(self.entry), cg.make_config(self.entry))

    def test_reveal_is_post_game_only_shape(self):
        cfg = cg.make_config(self.entry)
        rev = cg.reveal(cfg)
        self.assertEqual(rev["answer"], cfg["answer"])
        self.assertEqual(rev["franchise"], cfg["franchise"])
        self.assertNotIn("accepted", rev)
        self.assertNotIn("source_refs", rev)

    def test_game_spec_contract_shape(self):
        spec = cg.game_spec()
        self.assertEqual(spec["game_id"], "character_guess")
        self.assertEqual(spec["input_mode"], "chat_message")
        self.assertEqual(spec["duration_seconds"], 30)
        self.assertTrue(spec["capabilities"]["chat_answers"])
        self.assertFalse(spec["capabilities"]["media_assets"])
        self.assertEqual(spec["content"]["bundled_entries"], 250)

    def test_invalid_catalog_mutations(self):
        cases = []
        d = copy.deepcopy(self.data); d["entries"][0]["accepted"] = [None]
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["category"] = []
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["question"] = False
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["answer"] = 3
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["enabled"] = "yes"
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["difficulty"] = []
        cases.append(d)
        d = copy.deepcopy(self.data); d["entries"][0]["source_refs"] = []
        cases.append(d)
        d = copy.deepcopy(self.data)
        d["entries"].append(copy.deepcopy(d["entries"][0]))
        cases.append(d)
        d = copy.deepcopy(self.data)
        d["entries"][0]["question"] = "@everyone угадай этого персонажа"
        cases.append(d)
        d = copy.deepcopy(self.data)
        d["entries"][0]["hint_type"] = "image"
        cases.append(d)
        for i, bad in enumerate(cases):
            self.assertTrue(cg.validate_catalog(bad), i)

    def test_media_hint_requires_license_block(self):
        d = copy.deepcopy(self.data)
        entry = d["entries"][0]
        entry["hint_type"] = "image"
        entry["media"] = {"asset_id": "x", "mime": "image/png"}
        self.assertTrue(cg.validate_catalog(d))
        entry["media"].update({
            "sha256": "a" * 64,
            "license": "CC-BY-4.0",
            "attribution": "test",
            "source": "test",
            "width": 100,
            "height": 100,
        })
        self.assertEqual(cg.validate_catalog(d), [])

    def test_wrong_types(self):
        self.assertTrue(cg.validate_catalog(None))
        self.assertTrue(cg.validate_catalog({"entries": [42]}))
        self.assertTrue(cg.validate_catalog({"entries": "no"}))


if __name__ == "__main__":
    unittest.main()
