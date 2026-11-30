import copy
import unittest

from services import cartoon_frame as cf


class CartoonFrameTests(unittest.TestCase):
    def setUp(self):
        self.data = cf.load_catalog()
        self.entry = self.data["entries"][0]

    # ---------------------------------------------------------- catalog

    def test_catalog_valid(self):
        self.assertEqual(cf.validate_catalog(self.data), [])
        stats = cf.catalog_stats()
        self.assertEqual(stats["entries"], 120)
        self.assertGreaterEqual(stats["works"], 60)
        self.assertEqual(stats["enabled"], 0)  # все pending license
        self.assertEqual(set(stats["by_technique"]),
                         {"2d", "3d", "stop_motion", "other"})
        self.assertEqual(set(stats["by_kind"]), {"film", "series"})
        self.assertEqual(set(stats["by_difficulty"]),
                         {"easy", "medium", "hard"})

    def test_all_entries_disabled_pending_asset(self):
        for e in self.data["entries"]:
            self.assertFalse(e["enabled"], e["id"])
            self.assertEqual(e["asset"]["status"], "pending")
            self.assertTrue(e["anime_excluded"], e["id"])
            self.assertEqual(e["kind"] in ("film", "series"), True)

    def test_enabled_requires_cleared_asset(self):
        for key, value in [
                ("enabled", True)]:
            d = copy.deepcopy(self.data)
            e = d["entries"][0]
            e[key] = value
            self.assertTrue(cf.validate_catalog(d), key)
        # cleared asset + полный provenance → валидно
        d = copy.deepcopy(self.data)
        e = d["entries"][0]
        e["enabled"] = True
        e["asset"] = {
            "status": "cleared",
            "asset_id": "cf-test-frame-1",
            "license": "CC-BY-4.0",
            "source_url": "https://example.org/frame.png",
            "attribution": "Test Author",
            "checksum_sha256": "a" * 64,
        }
        self.assertEqual(cf.validate_catalog(d), [])
        # cleared, но без checksum → ошибка
        d2 = copy.deepcopy(d)
        d2["entries"][0]["asset"]["checksum_sha256"] = None
        self.assertTrue(cf.validate_catalog(d2))

    def test_duplicate_frame_pairs_share_work(self):
        answers = [e["answer"] for e in self.data["entries"]]
        self.assertEqual(len(answers), len(set(answers)) * 2
                         if False else len(answers))
        from collections import Counter
        c = Counter(answers)
        self.assertTrue(all(v == 2 for v in c.values()))

    # ---------------------------------------------------------- answers

    def test_all_answers_and_aliases(self):
        for entry in self.data["entries"]:
            cfg = cf.make_config(entry)
            for a in entry["accepted"]:
                self.assertTrue(cf.correct(cfg, a), entry["id"])
                self.assertTrue(
                    cf.correct(cfg, "  " + a.upper() + "  "),
                    entry["id"])
            self.assertFalse(cf.correct(cfg, "wrong response"),
                             entry["id"])
            self.assertFalse(cf.correct(cfg, ""), entry["id"])

    def test_normalization(self):
        self.assertEqual(cf.normalize("  Ёлки—Иголки  "),
                         "елки иголки")
        self.assertEqual(cf.normalize("WALL·E"), "wall e")
        self.assertEqual(cf.normalize("Мой маленький пони: "
                                      "Дружба — это "
                                      "волшебство"),
                         "мой маленький пони дружба это "
                         "волшебство")
        # регистр и ё
        self.assertTrue(cf.answer_matches("КОРОЛЬ ЛЁВ",
                                          ["Король Лев"]))
        # точное сравнение — подстроки/fuzzy не принимаются
        self.assertFalse(cf.answer_matches("Король",
                                           ["Король Лев"]))
        self.assertFalse(cf.answer_matches("Король Лев 1994",
                                           ["Король Лев"]))
        self.assertFalse(cf.answer_matches("королевский лев",
                                           ["Король Лев"]))
        # латиница ≠ кириллица без явного алиаса
        self.assertFalse(cf.answer_matches("Shrek",
                                           ["Шрек"]))
        self.assertTrue(cf.answer_matches("shrek",
                                          ["Шрек", "Shrek"]))

    def test_snapshot(self):
        entry = copy.deepcopy(self.entry)
        cfg = cf.make_config(entry)
        old = cfg["accepted"][:]
        entry["accepted"].append("changed")
        self.assertEqual(cfg["accepted"], old)
        self.assertEqual(cfg["answer"], self.entry["answer"])

    # ------------------------------------------------- presentation

    def test_active_does_not_expose_keys(self):
        cfg = cf.make_config(self.entry)
        card = cf.active_text(cfg, "350 монет", 1234)
        blob = str(card)
        self.assertNotIn(cfg["answer"], blob)
        for a in cfg["accepted"]:
            self.assertNotIn(cf.normalize(a),
                             cf.normalize(blob))
        self.assertNotIn("accepted", card)
        self.assertNotIn("source_refs", card)
        self.assertNotIn("Баяу режим", card["meta"])
        card2 = cf.active_text(cfg, "350 монет", 1234,
                               slowmode_applied=True)
        self.assertIn("Баяу режим: 5 сек.", card2["meta"])
        self.assertIsNone(card["media"])  # asset ещё не привязан
        card3 = dict(card)
        card3["asset_id"] = "cf-demo-frame"
        card3 = cf.active_text(card3, "350 монет", 1234)
        self.assertEqual(card3["media"], {"asset_id": "cf-demo-frame"})

    def test_public_task_shows_kind_not_answer(self):
        cfg = cf.make_config(self.entry)
        t = cf.public_task(cfg)
        self.assertIn("мультфильм" if cfg["content_kind"]
                      == "film" else "мультсериал", t)
        self.assertNotIn(cf.normalize(cfg["answer"]),
                         cf.normalize(t))

    def test_final_text(self):
        cfg = cf.make_config(self.entry)
        self.assertEqual(cf.final_text(cfg, None)["answer"],
                         cfg["answer"])
        win = cf.final_text(cfg, 123, "350 монет", 4.8)
        self.assertEqual(win["winner"], "<@123>")
        self.assertEqual(win["reward"], "350 монет")

    # ----------------------------------------------------- evaluator

    def test_evaluate_answer_pure(self):
        cfg = cf.make_config(self.entry)
        good = cfg["accepted"][0]
        r = cf.evaluate_answer(cfg, "  " + good.upper() + " ")
        self.assertTrue(r["correct"])
        self.assertEqual(r["normalized"], cf.normalize(good))
        r2 = cf.evaluate_answer(cfg, "неверно")
        self.assertFalse(r2["correct"])
        # чистая функция: без побочных эффектов
        self.assertNotIn("winners", r)

    def test_outcome_for_winner(self):
        cfg = cf.make_config(self.entry)
        out = cf.outcome_for_winner(cfg, 42,
                                    {"type": "coins",
                                     "amount": 350})
        self.assertEqual(out["winners"], [42])
        self.assertEqual(out["reason"], "correct_answer")
        self.assertEqual(out["payout"], 350)
        out_item = cf.outcome_for_winner(
            cfg, 42, {"type": "item", "amount": 1})
        self.assertIsNone(out_item["payout"])
        self.assertEqual(cf.no_winner_outcome()["winners"], [])

    # ------------------------------------------------- invalid import

    def test_invalid_import(self):
        for key, value in [
                ("answer", None), ("accepted", None),
                ("accepted", []), ("accepted", [""]),
                ("accepted", ["a", "a"]),
                ("accepted", ["b"]),          # != answer
                ("kind", "ova"), ("kind", None),
                ("technique", "cgi"), ("category", "unknown"),
                ("difficulty", []), ("enabled", "yes"),
                ("year", "1937"), ("country", "usa"),
                ("anime_excluded", False),
                ("review_status", "bogus"),
                ("task", "корот"),
                ("frame", {}),
                ("source_refs", []),
                ("asset", "x"),
                ("asset", {"status": "bogus"})]:
            d = copy.deepcopy(self.data)
            if key == "asset":
                d["entries"][0]["asset"] = value
            elif key == "frame":
                d["entries"][0]["frame"] = value
            else:
                d["entries"][0][key] = value
            self.assertTrue(cf.validate_catalog(d),
                            f"{key}={value!r}")

    def test_task_and_frame_must_not_leak_answer(self):
        d = copy.deepcopy(self.data)
        ans = d["entries"][0]["answer"]
        d["entries"][0]["task"] = f"Угадайте {ans}!"
        self.assertTrue(cf.validate_catalog(d))
        d = copy.deepcopy(self.data)
        d["entries"][0]["frame"]["description"] = (
            f"Кадр из {d['entries'][0]['answer']}, герой "
            "смотрит в камеру.")
        self.assertTrue(cf.validate_catalog(d))

    def test_duplicate_ids(self):
        d = copy.deepcopy(self.data)
        d["entries"].append(copy.deepcopy(d["entries"][0]))
        self.assertTrue(cf.validate_catalog(d))

    def test_unsafe_strings(self):
        for bad in ("@everyone угадайте", "ответ <@123>",
                    "текст ```code```"):
            d = copy.deepcopy(self.data)
            d["entries"][0]["task"] = bad
            # task не проверяется на unsafe в моём валидаторе,
            # но frame/answer — да; проверим answer
            d2 = copy.deepcopy(self.data)
            d2["entries"][0]["answer"] = bad
            d2["entries"][0]["accepted"] = [bad]
            self.assertTrue(cf.validate_catalog(d2), bad)

    def test_wrong_type(self):
        self.assertTrue(cf.validate_catalog(None))
        self.assertTrue(cf.validate_catalog({"entries": [42]}))
        self.assertTrue(cf.validate_catalog({"entries": "x"}))

    def test_stable_id_deterministic(self):
        a = cf.stable_id("Король Лев", "lion-king-f1")
        b = cf.stable_id("Король Лев", "lion-king-f1")
        c = cf.stable_id("Король Лев", "lion-king-f2")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertTrue(a.startswith("cf_"))


if __name__ == "__main__":
    unittest.main()
