import copy
import unittest
from services import anime_frame as af


class AnimeFrameTests(unittest.TestCase):
    def setUp(self):
        self.data = af.load_catalog()
        self.entries = self.data['entries']
        self.entry = self.entries[0]

    def test_catalog(self):
        self.assertEqual(af.validate_catalog(self.data), [])
        self.assertEqual(len(self.entries), 30)  # KZ edition
        self.assertEqual(
            len({e['work_id'] for e in self.entries}), 30)
        # В production-пул попадают только licensed_frame:
        # fixture_ready — тестовые иллюстрации, не кадры.
        self.assertTrue(all(
            e['enabled'] == (e['media_status'] == af.MEDIA_LICENSED)
            for e in self.entries))
        # KZ-спека: 18 easy / 9 medium / 3 hard.
        from collections import Counter
        self.assertEqual(
            Counter(e['difficulty'] for e in self.entries),
            Counter({'easy': 18, 'medium': 9, 'hard': 3}))
        self.assertTrue(set(af.CATEGORIES) >=
                        {e['category'] for e in self.entries})
        self.assertEqual(
            {e['difficulty'] for e in self.entries},
            set(af.DIFFICULTIES))
        # Лимит кадров на произведение.
        from collections import Counter
        counts = Counter(e['work_id'] for e in self.entries)
        self.assertTrue(all(c <= af.MAX_FRAMES_PER_WORK
                            for c in counts.values()))

    def test_all_answers(self):
        for entry in self.entries:
            cfg = af.make_config(entry)
            for a in entry['accepted']:
                self.assertTrue(af.correct(cfg, a), entry['id'])
                self.assertTrue(
                    af.correct(cfg, ' ' + a.upper() + ' '),
                    entry['id'])
            self.assertFalse(af.correct(cfg, 'wrong response'),
                             entry['id'])
            self.assertFalse(af.correct(cfg, ''), entry['id'])

    def test_normalize_rules(self):
        # ё→е, пунктуация → разделитель, регистр.
        self.assertTrue(af.answer_matches('  УНЕСЁННЫЕ   ПРИЗРАКАМИ ',
                                          ['Унесённые призраками']))
        self.assertTrue(af.answer_matches("JoJo's Bizarre Adventure",
                                          ["Jojo's Bizarre Adventure"]))
        # × → x
        self.assertTrue(af.answer_matches('Hunter × Hunter',
                                          ['Hunter x Hunter']))
        self.assertTrue(af.answer_matches('HUNTER×HUNTER',
                                          ['Hunter x Hunter']))
        # ½ через NFKC
        self.assertTrue(af.answer_matches('Ранма 1/2', ['Ранма ½']))
        # Никакого fuzzy/substring.
        self.assertFalse(af.answer_matches('Твоё имя аниме',
                                           ['Твоё имя']))
        self.assertFalse(af.answer_matches('Унесённые',
                                           ['Унесённые призраками']))
        self.assertFalse(af.answer_matches(None, ['x']))
        # Японская канва сохраняется ( JP-алиасы работают).
        self.assertTrue(af.answer_matches('君の名は。',
                                          ['Твоё имя', '君の名は。']))
        self.assertTrue(af.answer_matches('スパイファミリー',
                                          ['Шпион х семья',
                                           'スパイファミリー']))
        # Кириллица и латиница не смешиваются.
        self.assertFalse(af.answer_matches('х', ['x']))

    def test_alias_coverage(self):
        # RU/EN/romaji/JP-варианты присутствуют в accepted.
        by_work = {}
        for e in self.entries:
            by_work.setdefault(e['work_id'], e)
        kn = by_work['your-name']
        for a in ('Твоё имя', 'Your Name', 'Kimi no Na wa',
                  '君の名は。'):
            self.assertIn(a, kn['accepted'])
        ds = by_work['demon-slayer']
        for a in ('Истребитель демонов', 'Demon Slayer',
                  'Kimetsu no Yaiba', '鬼滅の刃', 'Демон Слейер'):
            self.assertIn(a, ds['accepted'])
        # Kazakh alias присутствует (One Piece → 'Бір Пис').
        op = by_work['one-piece']
        self.assertIn('Бір Пис', op['accepted'])

    def test_snapshot(self):
        entry = copy.deepcopy(self.entry)
        cfg = af.make_config(entry)
        old = cfg['accepted'][:]
        entry['accepted'].append('changed')
        self.assertEqual(cfg['accepted'], old)

    def test_active_does_not_expose_keys(self):
        cfg = af.make_config(self.entry)
        card = af.active_text(cfg, '350 монет', 1234)
        self.assertNotIn('answer', card)
        self.assertNotIn('accepted', card)
        self.assertNotIn('source_refs', card)
        self.assertNotIn('shot', card)
        self.assertNotIn('work_id', card)
        self.assertEqual(card['task'], af.public_scene(cfg))
        self.assertNotIn(cfg['answer'], str(card))
        # slowmode-метка опциональна.
        self.assertNotIn('Баяу режим',
                         af.active_text(cfg, 'x', 1)['meta'])
        self.assertIn('Баяу режим: 5 сек.',
                      af.active_text(cfg, 'x', 1,
                                     slowmode_applied=True)['meta'])

    def test_final_answer(self):
        cfg = af.make_config(self.entry)
        self.assertEqual(af.final_text(cfg, None)['answer'],
                         cfg['answer'])
        self.assertEqual(
            af.final_text(cfg, 123, '350 монет', 4.8)['winner'],
            '<@123>')

    def test_pending_not_playable(self):
        pending = [e for e in self.entries
                   if e['media_status'] == af.MEDIA_PENDING]
        self.assertTrue(pending)
        playable_ids = {e['id'] for e in af.playable_entries()}
        self.assertFalse(any(e['id'] in playable_ids
                             for e in pending))
        # fixture_ready — тестовые иллюстрации, НЕ кадры аниме:
        # в production-пул не входят (enabled=false). В KZ
        # каталоге fixtures нет вообще — все записи pending.
        fixtures = [e for e in self.entries
                    if e['media_status'] == af.MEDIA_FIXTURE]
        self.assertFalse(any(e['id'] in playable_ids
                             for e in fixtures))
        self.assertFalse(any(e['enabled'] for e in fixtures))
        # Без licensed_frame записей игровой пул пуст —
        # запуск невозможен (fail-closed).
        self.assertEqual(playable_ids, set())

    def test_fixture_assets_exist(self):
        for e in self.entries:
            if e['media_status'] != af.MEDIA_FIXTURE:
                continue
            p = af.asset_file_path(e['asset']['asset_id'])
            self.assertIsNotNone(p, e['id'])
            self.assertTrue(p.is_file())

    def test_invalid_import(self):
        for key, value in [('accepted', [None]),
                           ('category', []),
                           ('answer', 3),
                           ('enabled', 'yes'),
                           ('difficulty', []),
                           ('source_refs', []),
                           ('media_status', 'bogus')]:
            d = copy.deepcopy(self.data)
            d['entries'][0][key] = value
            self.assertTrue(af.validate_catalog(d), key)

    def test_duplicate(self):
        d = copy.deepcopy(self.data)
        d['entries'].append(copy.deepcopy(d['entries'][0]))
        self.assertTrue(af.validate_catalog(d))

    def test_cross_work_alias_collision(self):
        d = copy.deepcopy(self.data)
        other = next(e for e in d['entries']
                     if e['work_id'] != d['entries'][0]['work_id'])
        other['accepted'] = list(d['entries'][0]['accepted'])
        self.assertTrue(af.validate_catalog(d))

    def test_scene_leak(self):
        d = copy.deepcopy(self.data)
        d['entries'][0]['scene'] = \
            'Кадр: ' + d['entries'][0]['answer']
        self.assertTrue(af.validate_catalog(d))

    def test_too_many_frames(self):
        d = copy.deepcopy(self.data)
        base = d['entries'][0]
        for i in range(af.MAX_FRAMES_PER_WORK + 1):
            e = copy.deepcopy(base)
            e['id'] = af.stable_id(base['work_id'], 100 + i)
            d['entries'].append(e)
        self.assertTrue(af.validate_catalog(d))

    def test_wrong_type(self):
        self.assertTrue(af.validate_catalog(None))
        self.assertTrue(af.validate_catalog({'entries': [42]}))

    def test_stable_id(self):
        self.assertEqual(af.stable_id('spirited-away', 0),
                         af.stable_id('spirited-away', 0))
        self.assertNotEqual(af.stable_id('a', 0),
                            af.stable_id('a', 1))
        self.assertRegex(af.stable_id('a', 0), r'^af_[a-f0-9]{16}$')


if __name__ == '__main__':
    unittest.main()
