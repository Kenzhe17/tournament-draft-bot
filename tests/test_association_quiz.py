import copy
import unittest
from services import association_quiz as a


class AssociationCatalogTests(unittest.TestCase):
    def setUp(self):
        self.data = a.load_catalog()
        self.entry = self.data['entries'][0]

    def test_catalog_valid_and_complete(self):
        self.assertEqual(a.validate_catalog(self.data), [])
        self.assertEqual(len(self.data['entries']), 300)
        self.assertTrue(all(e['enabled'] for e in self.data['entries']))
        self.assertEqual({e['category'] for e in self.data['entries']},
                         set(a.CATEGORIES))
        self.assertEqual({e['difficulty'] for e in self.data['entries']},
                         set(a.DIFFICULTIES))
        for cat in a.CATEGORIES:
            n = sum(1 for e in self.data['entries'] if e['category'] == cat)
            self.assertGreaterEqual(n, a.MIN_PER_CATEGORY)

    def test_distribution(self):
        for cat in a.CATEGORIES:
            for diff in a.DIFFICULTIES:
                n = sum(1 for e in self.data['entries']
                        if e['category'] == cat and e['difficulty'] == diff)
                self.assertEqual(n, 20, f'{cat}/{diff}')

    def test_every_entry_shape(self):
        for e in self.data['entries']:
            self.assertRegex(e['id'], r'^aq_[a-f0-9]{16}$')
            self.assertEqual(len(e['hints']), a.HINT_COUNT)
            self.assertEqual(len(set(e['hints'])), a.HINT_COUNT)
            self.assertEqual(e['accepted'][0], e['answer'])
            self.assertTrue(e['explanation'])
            self.assertTrue(e['source_refs'])
            self.assertEqual(e['origin'], 'editorial')
            self.assertEqual(e['review_status'], 'editorial_reviewed')

    def test_stable_ids_deterministic(self):
        for e in self.data['entries']:
            self.assertEqual(e['id'],
                             a.stable_id(e['answer'], e['hints']))

    def test_all_answers_and_aliases(self):
        for entry in self.data['entries']:
            cfg = a.make_config(entry)
            for acc in entry['accepted']:
                self.assertTrue(a.correct(cfg, acc), entry['id'])
                self.assertTrue(a.correct(cfg, ' ' + acc.upper() + ' '),
                                entry['id'])
            self.assertFalse(a.correct(cfg, 'неправильный ответ'),
                             entry['id'])
            self.assertFalse(a.correct(cfg, ''), entry['id'])

    def test_no_fuzzy_or_partial_match(self):
        cfg = a.make_config(self.entry)
        ans = self.entry['answer']
        if len(ans) > 3:
            self.assertFalse(a.correct(cfg, ans[:-1]))
            self.assertFalse(a.correct(cfg, 'ответ: ' + ans))
        self.assertFalse(a.correct(cfg, ans + '!'))

    def test_normalization(self):
        self.assertEqual(a.normalize('  ЗОНТ  '), 'зонт')
        self.assertEqual(a.normalize('ЗОНТ'), 'зонт')
        self.assertEqual(a.normalize('хет–трик'), 'хет-трик')
        self.assertEqual(a.normalize('хет—трик'), 'хет-трик')
        self.assertEqual(a.normalize('  а   б  '), 'а б')
        self.assertEqual(a.normalize(''), '')
        self.assertEqual(a.normalize(None), '')
        self.assertFalse(a.answer_matches('казак', ['қазақ']))

    def test_aliases_curated(self):
        # только явно перечисленные варианты принимаются
        found = [e for e in self.data['entries'] if e['answer'] == 'клён']
        self.assertEqual(len(found), 1)
        cfg = a.make_config(found[0])
        self.assertTrue(a.correct(cfg, 'клён'))
        self.assertTrue(a.correct(cfg, 'клен'))
        self.assertFalse(a.correct(cfg, 'кленовый'))

    def test_snapshot_isolation(self):
        entry = copy.deepcopy(self.entry)
        cfg = a.make_config(entry)
        old = cfg['accepted'][:]
        entry['accepted'].append('changed')
        entry['hints'].append('changed')
        self.assertEqual(cfg['accepted'], old)
        self.assertEqual(len(cfg['hints']), a.HINT_COUNT)

    def test_public_payload_privacy(self):
        cfg = a.make_config(self.entry)
        task = a.public_task(cfg)
        self.assertNotIn(self.entry['answer'], task)
        self.assertNotIn('accepted', task)
        self.assertNotIn('source_refs', task)
        for acc in self.entry['accepted']:
            self.assertNotIn(acc, task)
        card = a.active_text(cfg, '350 монет', 1234)
        self.assertNotIn('answer', card)
        self.assertNotIn('accepted', card)
        self.assertNotIn('source_refs', card)
        self.assertNotIn('Баяу режим', card['meta'])
        self.assertIn('Баяу режим: 5 сек.',
                      a.active_text(cfg, '350 монет', 1234,
                                    slowmode_applied=True)['meta'])
        # публичная задача — ровно три подсказки через разделитель
        first = task.split('\n')[0]
        self.assertEqual(first.count('·'), 2)

    def test_active_and_final_text(self):
        cfg = a.make_config(self.entry)
        card = a.active_text(cfg, '350 монет', 1700000000)
        self.assertEqual(card['title'], '🔗 Ассоциации')
        self.assertIn('<t:1700000000:R>', card['deadline'])
        self.assertIn('30 сек', card['meta'])
        fin = a.final_text(cfg, 42, '350 монет', 12.34)
        self.assertIn('<@42>', fin['winner'])
        self.assertEqual(fin['answer'], self.entry['answer'])
        self.assertIn('12,3', fin['elapsed'])
        nowin = a.final_text(cfg, None)
        self.assertIsNone(nowin['winner'])
        self.assertEqual(nowin['reward'], '')

    def test_select_entries_filters(self):
        all_e = a.select_entries()
        self.assertEqual(len(all_e), 300)
        easy = a.select_entries(difficulty='easy')
        self.assertEqual(len(easy), 100)
        nat = a.select_entries(category='nature')
        self.assertEqual(len(nat), 60)
        excluded = a.select_entries(exclude_ids={all_e[0]['id']})
        self.assertEqual(len(excluded), 299)
        self.assertNotIn(all_e[0]['id'],
                         {e['id'] for e in excluded})
        combo = a.select_entries(category='sport', difficulty='hard')
        self.assertEqual(len(combo), 20)
        self.assertTrue(all(e['category'] == 'sport' and
                            e['difficulty'] == 'hard' for e in combo))

    def test_validation_rejects_bad_catalogs(self):
        bad = copy.deepcopy(self.data)
        bad['entries'][0]['hints'] = ['один', 'два']
        self.assertTrue(a.validate_catalog(bad))
        bad = copy.deepcopy(self.data)
        bad['entries'][0]['answer'] = 'другое'
        self.assertTrue(any('accepted[0]' in e
                            for e in a.validate_catalog(bad)))
        bad = copy.deepcopy(self.data)
        bad['entries'][1]['answer'] = bad['entries'][0]['answer']
        self.assertTrue(any('duplicate answer' in e
                            for e in a.validate_catalog(bad)))
        bad = copy.deepcopy(self.data)
        bad['entries'][0]['hints'][0] = self.entry['answer']
        self.assertTrue(any('leaks answer' in e
                            for e in a.validate_catalog(bad)))
        bad = copy.deepcopy(self.data)
        bad['entries'] = bad['entries'][:10]
        errs = a.validate_catalog(bad)
        self.assertTrue(any('category' in e for e in errs))


if __name__ == '__main__':
    unittest.main()
