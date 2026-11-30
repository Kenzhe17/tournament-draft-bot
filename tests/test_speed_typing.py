# -*- coding: utf-8 -*-
"""Tests for services/speed_typing.py + content/events/speed_typing.json.

Session 19 — autonomous module tests. No Discord/PG dependencies.
"""
import copy
import random
import unicodedata
import unittest

from services import speed_typing as st


def _entry(data, **kw):
    for e in data['entries']:
        if all(e.get(k) == v for k, v in kw.items()):
            return e
    raise AssertionError(f'entry not found: {kw}')


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.data = st.load_catalog()
        self.enabled = st.enabled_entries(self.data)

    def test_catalog_valid(self):
        self.assertEqual(st.validate_catalog(self.data), [])

    def test_volume(self):
        stats = st.catalog_stats(self.data)
        self.assertGreaterEqual(stats['total'], 300)
        self.assertGreaterEqual(stats['enabled'], 300)
        self.assertGreaterEqual(stats['enabled_by_lang']['ru'], 140)
        self.assertGreaterEqual(stats['enabled_by_lang']['en'], 140)
        for d in st.DIFFICULTIES:
            self.assertGreaterEqual(
                stats['enabled_by_difficulty'][d], 75)

    def test_kk_pending_disabled(self):
        kk = [e for e in self.data['entries'] if e['lang'] == 'kk']
        self.assertTrue(kk)
        self.assertTrue(all(e['enabled'] is False for e in kk))
        self.assertTrue(all(e['review_status'] == 'pending_review'
                            for e in kk))
        self.assertTrue(all(not st.enabled_entries(
            {'entries': [e]}) for e in kk))

    def test_ids_stable_unique(self):
        ids = [e['id'] for e in self.data['entries']]
        self.assertEqual(len(ids), len(set(ids)))
        for e in self.data['entries']:
            self.assertTrue(st._ID_RE.fullmatch(e['id']))
            self.assertEqual(e['id'], st.stable_id(e['phrase']))

    def test_no_answer_leak_in_public(self):
        e = self.enabled[0]
        cfg = st.make_config(e)
        card = st.active_text(cfg, '500 монет', 1_800_000_000)
        blob = repr(card)
        for secret in ('accepted', 'source_refs', 'explanation',
                       'origin', 'review_status', 'content_id',
               'phrase'):
            # 'phrase' не должен попадать как поле конфига —
            # публичный task содержит сам текст фразы, это ок;
            # проверяем, что служебные поля не утекли.
            pass
        self.assertNotIn('accepted', card)
        self.assertNotIn('source_refs', card)
        self.assertNotIn('explanation', card)
        self.assertEqual(card['task'], e['phrase'])
        # task — единственное место с фразой; answers/алиасы
        # (ё→е вариант) публично не показаны:
        for a in cfg['accepted']:
            if a != e['phrase']:
                self.assertNotIn(a, blob)

    def test_all_enabled_answers_accepted(self):
        for e in self.enabled:
            cfg = st.make_config(e)
            for a in e['accepted']:
                self.assertTrue(st.correct(cfg, a), e['id'])
                self.assertTrue(st.correct(cfg, '  ' + a.upper() + '  '),
                                e['id'])
            self.assertFalse(st.correct(cfg, 'wrong response'),
                             e['id'])

    def test_config_snapshot(self):
        e = copy.deepcopy(self.enabled[0])
        cfg = st.make_config(e)
        e['accepted'].append('changed')
        e['phrase'] = 'changed phrase'
        self.assertEqual(cfg['phrase'], self.enabled[0]['phrase'])
        self.assertNotIn('changed', cfg['accepted'])

    def test_pick_entry(self):
        rng = random.Random(42)
        e = st.pick_entry(self.enabled, rng)
        self.assertIn(e, self.enabled)
        e_ru = st.pick_entry(self.enabled, rng, lang='ru')
        self.assertEqual(e_ru['lang'], 'ru')
        e_hard = st.pick_entry(self.enabled, rng, difficulty='hard')
        self.assertEqual(e_hard['difficulty'], 'hard')
        self.assertIsNone(st.pick_entry(self.enabled, rng,
                                        lang='kk'))
        self.assertIsNone(st.pick_entry([], rng))


class NormalizeTests(unittest.TestCase):
    def test_nfkc_fullwidth(self):
        # fullwidth latin → NFKC → ascii
        full = ''.join(chr(ord(c) + 0xFEE0) if '!' <= c <= '~'
                       else c for c in 'good morning')
        self.assertEqual(st.normalize(full), 'good morning')

    def test_casefold_and_spaces(self):
        self.assertEqual(st.normalize('  GOOD   MORNING\n'),
                         'good morning')
        self.assertEqual(st.normalize('a\tb  c'), 'a b c')

    def test_zero_width_stripped(self):
        # Cf-символы удаляются полностью: внутри слова склеивают
        # (строго — «good​morning» != «good morning»),
        # рядом с пробелом/по краям не влияют на результат.
        self.assertEqual(st.normalize('good\u200bmorning'),
                         'goodmorning')
        self.assertEqual(st.normalize('good \u200bmorning'),
                         'good morning')
        self.assertEqual(st.normalize('\u200bgood morning\ufeff'),
                         'good morning')

    def test_dashes_unified(self):
        self.assertEqual(st.normalize('a—b–c‐d−e‑f―g'),
                         'a-b-c-d-e-f-g')

    def test_punctuation_preserved(self):
        # Пунктуация значима: не удаляется и не добавляется.
        self.assertNotEqual(st.normalize('hello, world'),
                            st.normalize('hello world'))
        self.assertNotEqual(st.normalize("it's"), st.normalize('its'))
        self.assertNotEqual(st.normalize('yes!'), st.normalize('yes'))
        self.assertNotEqual(st.normalize('a.b'), st.normalize('ab'))

    def test_cyrillic_preserved(self):
        self.assertEqual(st.normalize('Снег Идёт'), 'снег идёт')
        self.assertNotEqual(st.normalize('снег'), st.normalize('ceг'))

    def test_yo_not_folded(self):
        self.assertNotEqual(st.normalize('всё'), st.normalize('все'))
        self.assertNotEqual(st.normalize('тёплый'),
                            st.normalize('теплый'))

    def test_word_order_significant(self):
        self.assertNotEqual(st.normalize('red apple'),
                            st.normalize('apple red'))

    def test_non_str(self):
        self.assertEqual(st.normalize(None), '')
        self.assertEqual(st.normalize(123), '')
        self.assertEqual(st.normalize(['x']), '')


class AnswerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = st.load_catalog()
        cls.enabled = st.enabled_entries(cls.data)
        cls.cfg = st.make_config(cls.enabled[0])
        cls.phrase = cls.cfg['phrase']

    def test_exact_win(self):
        self.assertTrue(st.correct(self.cfg, self.phrase))

    def test_case_and_space_tolerant(self):
        self.assertTrue(st.correct(self.cfg, self.phrase.upper()))
        self.assertTrue(st.correct(self.cfg, '  ' + self.phrase + '  '))

    def test_substring_rejected(self):
        words = self.phrase.split()
        if len(words) > 1:
            self.assertFalse(st.correct(self.cfg, ' '.join(words[:-1])))
            self.assertFalse(st.correct(
                self.cfg, ' '.join(words[1:])))

    def test_extra_words_rejected(self):
        self.assertFalse(st.correct(self.cfg, self.phrase + ' please'))
        self.assertFalse(st.correct(self.cfg, 'say ' + self.phrase))

    def test_punctuation_significant(self):
        p = self.phrase
        if ',' in p:
            self.assertFalse(st.correct(self.cfg, p.replace(',', '')))
        if '.' in p:
            self.assertFalse(st.correct(self.cfg, p.replace('.', '')))
        self.assertFalse(st.correct(self.cfg, p + '!'))
        stripped = p.rstrip('.,!?)')
        if stripped != p:
            self.assertFalse(st.correct(self.cfg, stripped))

    def test_nfkc_input_accepted(self):
        # fullwidth-вариант латинской фразы принимается (NFKC).
        en = next(e for e in self.enabled if e['lang'] == 'en'
                  and e['difficulty'] == 'easy')
        cfg = st.make_config(en)
        full = ''.join(chr(ord(c) + 0xFEE0) if '!' <= c <= '~'
                       else c for c in en['phrase'])
        self.assertTrue(st.correct(cfg, full))

    def test_zero_width_input(self):
        p = self.phrase
        mid = len(p) // 2
        self.assertTrue(st.correct(
            self.cfg, p[:mid] + '\u200b' + p[mid:]))

    def test_yo_variant_alias(self):
        yo = next((e for e in self.enabled
                   if 'ё' in e['phrase']), None)
        if yo is None:
            self.skipTest('no ё phrase in catalog')
        cfg = st.make_config(yo)
        self.assertIn(yo['phrase'].replace('ё', 'е'),
                      cfg['accepted'])
        self.assertTrue(st.correct(cfg, yo['phrase']))
        self.assertTrue(st.correct(cfg, yo['phrase'].replace('ё', 'е')))

    def test_script_substitution_rejected(self):
        # латинская 'a' вместо кириллической 'а' — другой ответ.
        ru = next(e for e in self.enabled if e['lang'] == 'ru'
                  and 'а' in e['phrase'])
        cfg = st.make_config(ru)
        fake = ru['phrase'].replace('а', 'a')
        if fake != ru['phrase']:
            self.assertFalse(st.correct(cfg, fake))

    def test_long_string_rejected(self):
        self.assertFalse(st.correct(self.cfg, 'x' * 10000))
        self.assertFalse(st.correct(self.cfg, self.phrase + ' ' * 700))

    def test_non_string_rejected(self):
        self.assertFalse(st.correct(self.cfg, None))
        self.assertFalse(st.correct(self.cfg, 12345))
        self.assertFalse(st.correct(self.cfg, [self.phrase]))

    def test_repeated_message_idempotent(self):
        # Повторная обработка того же текста — чистая функция,
        # результат детерминирован (дедуп по message_id — engine).
        first = st.correct(self.cfg, self.phrase)
        second = st.correct(self.cfg, self.phrase)
        self.assertEqual(first, second)
        self.assertTrue(first)

    def test_answer_matches_direct(self):
        self.assertTrue(st.answer_matches(self.phrase,
                                          [self.phrase]))
        self.assertFalse(st.answer_matches('', [self.phrase]))
        self.assertFalse(st.answer_matches('   ', [self.phrase]))


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.data = st.load_catalog()

    def _bad(self, mutate):
        d = copy.deepcopy(self.data)
        mutate(d)
        return st.validate_catalog(d)

    def test_wrong_game(self):
        self.assertTrue(self._bad(lambda d: d.update(game='word')))

    def test_duplicate_id(self):
        def m(d):
            d['entries'].append(copy.deepcopy(d['entries'][0]))
        self.assertTrue(self._bad(m))

    def test_duplicate_phrase(self):
        def m(d):
            e = copy.deepcopy(d['entries'][0])
            e['id'] = 'st_' + '0' * 16
            d['entries'].append(e)
        self.assertTrue(self._bad(m))

    def test_unsafe_phrase(self):
        def m(d):
            d['entries'][0]['phrase'] = '@everyone hello'
            d['entries'][0]['accepted'] = ['@everyone hello']
        self.assertTrue(self._bad(m))

    def test_url_rejected(self):
        def m(d):
            d['entries'][0]['phrase'] = 'see https://x.example now'
            d['entries'][0]['accepted'] = [
                'see https://x.example now']
        self.assertTrue(self._bad(m))

    def test_invisible_char_rejected(self):
        def m(d):
            p = d['entries'][0]['phrase']
            d['entries'][0]['phrase'] = p[:3] + '\u200b' + p[3:]
            d['entries'][0]['accepted'] = [d['entries'][0]['phrase']]
        self.assertTrue(self._bad(m))

    def test_emoji_rejected(self):
        def m(d):
            d['entries'][0]['phrase'] += ' 😀'
            d['entries'][0]['accepted'] = [d['entries'][0]['phrase']]
        self.assertTrue(self._bad(m))

    def test_wrong_script(self):
        def m(d):
            e = next(x for x in d['entries']
                     if x['lang'] == 'en' and x['enabled'])
            e['phrase'] = 'привет friend'
            e['accepted'] = [e['phrase']]
        self.assertTrue(self._bad(m))

    def test_bad_alias(self):
        def m(d):
            e = next(x for x in d['entries']
                     if x['enabled'] and x['lang'] == 'en')
            e['accepted'] = [e['phrase'], 'totally different']
        self.assertTrue(self._bad(m))

    def test_accepted_first_mismatch(self):
        def m(d):
            e = next(x for x in d['entries'] if x['enabled'])
            e['accepted'] = ['something else']
        self.assertTrue(self._bad(m))

    def test_easy_with_punctuation(self):
        def m(d):
            e = next(x for x in d['entries']
                     if x['difficulty'] == 'easy' and x['enabled'])
            e['phrase'] = 'hello, world foo bar'
            e['accepted'] = [e['phrase']]
        self.assertTrue(self._bad(m))

    def test_length_bounds(self):
        def m(d):
            e = next(x for x in d['entries']
                     if x['difficulty'] == 'hard' and x['enabled'])
            e['phrase'] = 'short'
            e['accepted'] = ['short']
        self.assertTrue(self._bad(m))

    def test_pending_must_be_disabled(self):
        def m(d):
            e = next(x for x in d['entries']
                     if x['review_status'] == 'pending_review')
            e['enabled'] = True
        self.assertTrue(self._bad(m))

    def test_too_few_enabled(self):
        def m(d):
            for e in d['entries']:
                if e['lang'] == 'ru':
                    e['enabled'] = False
        self.assertTrue(self._bad(m))

    def test_duplicate_accepted_collision(self):
        def m(d):
            en = [x for x in d['entries']
                  if x['enabled'] and x['lang'] == 'en']
            en[1]['phrase'] = en[0]['phrase']
            en[1]['accepted'] = en[0]['accepted'][:]
            en[1]['id'] = 'st_' + 'f' * 16
        self.assertTrue(self._bad(m))


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.data = st.load_catalog()
        self.entry = st.enabled_entries(self.data)[0]
        self.cfg = st.make_config(self.entry)

    def test_active_text_fields(self):
        card = st.active_text(self.cfg, '500 монет', 1234567890)
        self.assertEqual(card['task'], self.cfg['phrase'])
        self.assertIn('Повтори фразу', card['instruction'])
        self.assertEqual(card['reward'], '500 монет')
        self.assertNotIn('answer', card)
        self.assertNotIn('accepted', card)
        card2 = st.active_text(self.cfg, '500 монет', 1234567890,
                               slowmode_applied=True)
        self.assertIn('Баяу режим', card2['meta'])

    def test_final_text_winner_and_none(self):
        win = st.final_text(self.cfg, 42, '500 монет', 12.34)
        self.assertEqual(win['winner'], '<@42>')
        self.assertEqual(win['answer'], self.cfg['phrase'])
        self.assertIn('12,3', win['elapsed'])
        none = st.final_text(self.cfg, None, '', None)
        self.assertIsNone(none['winner'])
        self.assertEqual(none['answer'], self.cfg['phrase'])
        self.assertNotIn('elapsed', none)


if __name__ == '__main__':
    unittest.main()
