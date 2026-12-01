import copy
import json
import unittest

from services import geo_guess as g


def _entry(mode, answer):
    for e in g.catalog_entries():
        if e.get("mode") == mode and e.get("answer") == answer:
            return e
    raise AssertionError(f"missing {mode}:{answer}")


def _media(asset_id="geo_asset_test01"):
    return {
        "asset_id": asset_id,
        "path": f"content/events/assets/geo_guess/{asset_id}.jpg",
        "mime": "image/jpeg",
        "bytes": 123456,
        "sha256": "a" * 64,
        "width": 1200,
        "height": 800,
        "license": "cc0",
        "source_url": "https://example.com/verified-photo.jpg",
        "attribution": "Test Author",
        "geolocation_source": "Manual verification",
        "subject": "landmark",
        "geolocation_verified": True,
        "rights_confirmed": True,
        "exif_stripped": True,
        "requires_hint": False,
        "ambiguous": False,
    }


def _small_catalog(entry):
    return {
        "schema_version": g.SCHEMA_VERSION,
        "content_version": "test",
        "locale": g.LOCALE,
        "game": g.GAME,
        "source_note": "test",
        "entries": [entry],
    }


def _enabled_entry(**over):
    e = {
        "id": "geo_0000000000000001",
        "mode": "city",
        "answer": "Париж",
        "accepted": ["Париж", "Paris"],
        "country_code": "FR",
        "region": "europe",
        "difficulty": "easy",
        "enabled": True,
        "media_status": "ready",
        "media": _media(),
        "question": g.prompt_for_mode("city"),
        "hint": "",
        "explanation": None,
        "source_refs": ["test"],
        "origin": "editorial",
        "review_status": "editorial_reviewed",
    }
    e.update(over)
    return e


class GeoGuessCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = g.load_catalog()
        cls.entries = g.catalog_entries()

    def test_catalog_valid_and_target(self):
        self.assertEqual(g.validate_catalog(self.data), [])
        self.assertEqual(len(self.entries), 150)
        target = g.target_status(self.entries)
        self.assertTrue(target["ok"], target)
        cov = target["coverage"]
        self.assertEqual(cov["by_mode"], {"country": 69, "city": 81})
        self.assertGreaterEqual(cov["cis_entries"], 30)
        self.assertGreaterEqual(cov["kazakhstan_entries"], 2)
        self.assertGreaterEqual(cov["distinct_countries"], 50)
        self.assertTrue(all(cov["by_difficulty"][d] > 0
                            for d in g.DIFFICULTIES))

    def test_all_entries_rights_gated_off(self):
        self.assertTrue(all(e.get("enabled") is False
                            for e in self.entries))
        self.assertTrue(all(e.get("media_status") == "missing"
                            for e in self.entries))
        self.assertTrue(all(e.get("media") is None
                            for e in self.entries))
        self.assertEqual(g.playable_entries(), [])
        self.assertEqual(g.bundled_entries(), self.entries)

    def test_media_manifest_pending(self):
        path = g.CATALOG_PATH.parent / "geo_guess.media_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["game"], g.GAME)
        self.assertEqual(manifest["status"], "pending_no_verified_assets")
        self.assertEqual(manifest["assets"], [])
        self.assertIn("exif_stripped",
                      manifest["policy"]["required_flags"])
        self.assertIn("google_street_view",
                      manifest["policy"]["forbidden_sources"])

    def test_unique_place_keys_and_alias_collision(self):
        keys = set()
        for e in self.entries:
            key = f"{e['mode']}|{g.normalize(e['answer'])}"
            self.assertNotIn(key, keys)
            keys.add(key)
        d = copy.deepcopy(self.data)
        dup = copy.deepcopy(d["entries"][0])
        dup["id"] = "geo_ffffffffffffffff"
        d["entries"].append(dup)
        self.assertTrue(g.validate_catalog(d))


class GeoGuessAnswerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kz = g.make_config(_entry("country", "Казахстан"))
        cls.astana = g.make_config(_entry("city", "Астана"))
        cls.au_country = g.make_config(_entry("country", "Австралия"))
        cls.sydney = g.make_config(_entry("city", "Сидней"))
        cls.singapore = g.make_config(_entry("country", "Сингапур"))

    def test_normalization(self):
        self.assertEqual(g.normalize("  НЬЮ-ЙОРК  "), "нью йорк")
        self.assertEqual(g.normalize("Нью Йорк"), "нью йорк")
        self.assertEqual(g.normalize("SÃO   PAULO"), "são paulo")
        self.assertNotEqual(g.normalize("Казахстан"),
                            g.normalize("Kazakhstan"))
        self.assertEqual(g.normalize("Côte d’Ivoire"), "côte divoire")

    def test_ru_en_kk_aliases(self):
        self.assertTrue(g.correct(self.kz, "  qazaqstan "))
        self.assertTrue(g.correct(self.kz, "Қазақстан"))
        self.assertTrue(g.correct(self.astana, "nur sultan"))
        self.assertTrue(g.correct(self.astana, "Нұр-Сұлтан"))
        self.assertTrue(g.correct(self.astana, "Astana"))

    def test_exact_match_only(self):
        self.assertFalse(g.correct(self.kz, "ответ: Казахстан"))
        self.assertTrue(g.answer_matches("астана?", ["Астана"]))
        self.assertFalse(g.answer_matches("астана или алматы",
                                          ["Астана"]))
        self.assertFalse(g.answer_matches("", ["Астана"]))

    def test_wrong_answer_level_rejected(self):
        self.assertFalse(g.correct(self.au_country, "Sydney"))
        self.assertFalse(g.correct(self.sydney, "Australia"))
        self.assertFalse(g.evaluate(self.au_country, "Sydney")["correct"])
        self.assertFalse(g.evaluate(self.sydney, "Australia")["correct"])

    def test_one_name_city_state_not_confused(self):
        self.assertTrue(g.correct(self.singapore, "Singapore"))
        city_answers = {g.normalize(e["answer"]) for e in g.catalog_entries()
                        if e["mode"] == "city"}
        self.assertNotIn(g.normalize("Сингапур"), city_answers)
        self.assertFalse(g.correct(self.sydney, "Singapore"))

    def test_evaluate_pure_and_invalid(self):
        good = g.evaluate(self.astana, {"text": "Astana"})
        self.assertEqual(good["correct"], True)
        self.assertEqual(good["valid"], True)
        self.assertEqual(good["answer_level"], "city")
        for bad in ("", "   ", "@everyone", "a\nb", 123, None):
            r = g.evaluate(self.astana, bad)
            self.assertFalse(r["correct"])
            self.assertFalse(r["valid"])

    def test_stable_id(self):
        self.assertEqual(g.stable_id("city", "Париж"),
                         g.stable_id("city", "  париж "))
        self.assertNotEqual(g.stable_id("city", "Париж"),
                            g.stable_id("country", "Париж"))


class GeoGuessMediaGateTests(unittest.TestCase):
    def test_enabled_valid_media_catalog_passes(self):
        data = _small_catalog(_enabled_entry())
        self.assertEqual(g.validate_catalog(data), [])

    def test_disabled_missing_media_passes(self):
        e = _enabled_entry(enabled=False, media_status="missing",
                           media=None)
        self.assertEqual(g.validate_catalog(_small_catalog(e)), [])

    def test_enabled_requires_media_and_flags(self):
        for mut in (
            lambda e: e.update(media=None),
            lambda e: e["media"].update(exif_stripped=False),
            lambda e: e["media"].update(geolocation_verified=False),
            lambda e: e["media"].update(rights_confirmed=False),
            lambda e: e["media"].update(license="random_search"),
            lambda e: e["media"].update(
                asset_id="geo_asset_paris01",
                path="content/events/assets/geo_guess/"
                     "geo_asset_paris01.jpg"),
        ):
            e = _enabled_entry()
            mut(e)
            errors = g.validate_catalog(_small_catalog(e))
            self.assertTrue(errors, mut)

    def test_media_path_must_be_opaque(self):
        e = _enabled_entry()
        e["media"]["path"] = "content/events/assets/geo_guess/paris.jpg"
        self.assertTrue(g.validate_catalog(_small_catalog(e)))


class GeoGuessPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = g.make_config(_entry("city", "Астана"))

    def test_public_payload_has_no_private_fields(self):
        payload = g.public_payload(self.cfg)
        self.assertEqual(set(payload), {
            "input_mode", "duration", "answer_level", "mode_label",
            "prompt", "hint", "media_asset_id", "media_mime",
            "media_subject"})
        blob = json.dumps(payload, ensure_ascii=False).lower()
        for forbidden in ("accepted", "explanation", "country_code",
                          "source_refs", "sha256", "license",
                          "coordinates", "exif"):
            self.assertNotIn(forbidden, blob)
        for secret in (self.cfg["answer"], "Astana", "Nur-Sultan",
                       "Нур-Султан", self.cfg["country_code"],
                       "editorial_geo_guess_v1"):
            self.assertNotIn(secret.lower(), blob)
        self.assertEqual(payload["answer_level"], "city")
        self.assertEqual(payload["mode_label"], "город")
        self.assertEqual(payload["input_mode"], "chat")

    def test_active_text_explicit_level_and_no_leak(self):
        card = g.active_text(self.cfg, "100 монет", 12345)
        self.assertIn("Угадайте город", card["task"])
        self.assertEqual(card["answer_level"], "город")
        self.assertNotIn("answer", card)
        self.assertNotIn("accepted", card)
        blob = json.dumps(card, ensure_ascii=False).lower()
        self.assertNotIn(self.cfg["answer"].lower(), blob)
        self.assertNotIn("астана", blob)

    def test_final_text_reveals_only_after_finish(self):
        lost = g.final_text(self.cfg, None)
        self.assertEqual(lost["answer"], self.cfg["answer"])
        self.assertIsNone(lost["winner"])
        win = g.final_text(self.cfg, 42, "100 монет", 12.3)
        self.assertEqual(win["winner"], "<@42>")
        self.assertEqual(win["answer"], self.cfg["answer"])


if __name__ == "__main__":
    unittest.main()
