"""Unit tests for services/memory_quiz.py — Session 16 autonomous
module. No Discord/PG needed: all logic is pure."""
import json
import random
import unittest
import unicodedata

from services import memory_quiz as mq

NOW = 1_700_000_000.0


def _cfg(style='alnum', tokens=None, now=NOW, difficulty=None):
    rng = random.Random(1234)
    if tokens is None:
        _, tokens = mq.generate_sequence(rng, style=style,
                                         length=len(tokens or ()))
    if style == 'alnum':
        tokens = tokens or ['K', '7', 'Q', '2']
    else:
        tokens = tokens or ['😀', '🎯', '🔥', '🍕']
    cfg = mq.make_config_seeded(42, now=now, difficulty=difficulty)
    # overwrite with deterministic tokens for focused tests
    cfg['style'] = style
    cfg['sequence'] = list(tokens)
    cfg['answer'] = mq.canonical_answer(style, list(tokens))
    cfg['length'] = len(tokens)
    return cfg


class AlphabetTests(unittest.TestCase):
    def test_alnum_no_ambiguous(self):
        forbidden = set('O0I1LlBGSVZUV')
        self.assertFalse(set(mq.ALNUM_ALPHABET) & forbidden)
        self.assertTrue(set(mq.ALNUM_ALPHABET) <=
                        set('ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789'))

    def test_emoji_pool_valid(self):
        self.assertGreaterEqual(len(mq.EMOJI_POOL), 24)
        self.assertEqual(len(set(mq.EMOJI_POOL)), len(mq.EMOJI_POOL))
        for e in mq.EMOJI_POOL:
            self.assertNotIn('️', e)   # no VS16
            self.assertNotIn('‍', e)   # no ZWJ
            self.assertEqual(len(e), 1)  # single codepoint


class GeneratorTests(unittest.TestCase):
    def test_10000_generations(self):
        rng = random.Random(20261130)
        seen = set()
        counts = {'alnum': 0, 'emoji': 0}
        lengths = set()
        for _ in range(10_000):
            style, tokens = mq.generate_sequence(rng)
            self.assertIn(style, mq.STYLES)
            self.assertGreaterEqual(len(tokens), mq.MIN_LENGTH)
            self.assertLessEqual(len(tokens), mq.MAX_LENGTH)
            lengths.add(len(tokens))
            counts[style] += 1
            if style == 'alnum':
                pool = set(mq.ALNUM_ALPHABET)
                for t in tokens:
                    self.assertIn(t, pool)
                    self.assertNotIn(t, 'O0I1LlBGSVZUV')
            else:
                for t in tokens:
                    self.assertIn(t, mq.EMOJI_POOL)
            seen.add((style, tuple(tokens)))
        self.assertEqual(lengths, {4, 5, 6, 7, 8})
        self.assertGreater(counts['alnum'], 0)
        self.assertGreater(counts['emoji'], 0)
        # diversity: 10k draws must not collapse to a handful
        self.assertGreater(len(seen), 5_000)

    def test_seed_determinism(self):
        a = mq.make_config_seeded(777, now=NOW)
        b = mq.make_config_seeded(777, now=NOW)
        c = mq.make_config_seeded(778, now=NOW)
        self.assertEqual(a['sequence'], b['sequence'])
        self.assertEqual(a['answer'], b['answer'])
        self.assertNotEqual(a['sequence'], c['sequence'])

    def test_difficulty_lengths(self):
        for diff, (lo, hi) in mq.DIFFICULTY_LENGTHS.items():
            for seed in range(200):
                cfg = mq.make_config_seeded(seed, now=NOW,
                                            difficulty=diff)
                self.assertGreaterEqual(cfg['length'], lo)
                self.assertLessEqual(cfg['length'], hi)

    def test_style_weights_respected(self):
        settings = {'memory_style_weights': {'alnum': 1.0, 'emoji': 0.0}}
        for seed in range(50):
            cfg = mq.make_config_seeded(seed, now=NOW, settings=settings)
            self.assertEqual(cfg['style'], 'alnum')
        settings = {'memory_style_weights': {'alnum': 0.0, 'emoji': 1.0}}
        for seed in range(50):
            cfg = mq.make_config_seeded(seed, now=NOW, settings=settings)
            self.assertEqual(cfg['style'], 'emoji')

    def test_make_config_fields_and_json(self):
        cfg = mq.make_config_seeded(1, now=NOW)
        self.assertEqual(cfg['show_until'], NOW + mq.SHOW_SECONDS)
        self.assertEqual(cfg['deadline'], NOW + mq.DURATION)
        self.assertEqual(cfg['conceal_status'], 'pending')
        self.assertEqual(cfg['answer_mode'], 'chat')
        json.dumps(cfg)  # must be JSONB-serializable
        self.assertEqual(len(cfg['sequence']), cfg['length'])
        self.assertEqual(mq.canonical_answer(cfg['style'],
                                             cfg['sequence']),
                         cfg['answer'])


class NormalizeTests(unittest.TestCase):
    def test_alnum_separators_and_case(self):
        cfg = _cfg('alnum', ['K', '7', 'Q', '2'])
        self.assertTrue(mq.correct(cfg, 'K7Q2'))
        self.assertTrue(mq.correct(cfg, 'k 7-q 2'))
        self.assertTrue(mq.correct(cfg, ' K.7, Q;2! '))
        self.assertTrue(mq.correct(cfg, 'Ｋ７Ｑ２'))  # NFKC fullwidth

    def test_alnum_rejects(self):
        cfg = _cfg('alnum', ['K', '7', 'Q', '2'])
        for bad in ('K7Q', 'K7Q22', 'K7Q3', '2Q7K', 'QK72',
                    'K7Q2 extra', 'KK7Q2', '', '   '):
            self.assertFalse(mq.correct(cfg, bad), bad)

    def test_cyrillic_homoglyph_rejected(self):
        cfg = _cfg('alnum', ['K', '7', 'Q', '2'])
        # Cyrillic К/З etc. are different codepoints — must NOT match
        self.assertFalse(mq.correct(cfg, 'К7Q2'))
        self.assertFalse(mq.correct(cfg, 'K7Щ2'))

    def test_emoji_answer(self):
        cfg = _cfg('emoji', ['😀', '🎯', '🔥', '🍕'])
        self.assertTrue(mq.correct(cfg, '😀🎯🔥🍕'))
        self.assertTrue(mq.correct(cfg, '😀 🎯 🔥 🍕'))
        # VS16 appended by some clients must not break the match
        self.assertTrue(mq.correct(cfg, '😀️🎯️🔥️🍕️'))
        self.assertFalse(mq.correct(cfg, '🎯😀🔥🍕'))
        self.assertFalse(mq.correct(cfg, '😀🎯🔥'))
        self.assertFalse(mq.correct(cfg, '😀🎯🔥🍕🍎'))

    def test_evaluate_contract(self):
        cfg = _cfg('alnum', ['K', '7', 'Q', '2'])
        good = mq.evaluate(cfg, {'type': 'chat_message',
                                 'text': 'k7q2', 'message_id': 1,
                                 'author_id': 5, 'ts': NOW + 10})
        self.assertTrue(good['valid'])
        self.assertTrue(good['correct'])
        self.assertEqual(good['normalized'], 'K7Q2')
        bad = mq.evaluate(cfg, {'type': 'chat_message',
                                'text': 'nope', 'message_id': 2,
                                'author_id': 6, 'ts': NOW + 10})
        self.assertTrue(bad['valid'])
        self.assertFalse(bad['correct'])
        self.assertEqual(bad['reason'], 'mismatch')
        for action, reason in [
                (None, 'bad_action'), (42, 'bad_action'),
                ({'type': 'button', 'text': 'x'}, 'bad_action_type'),
                ({'type': 'chat_message', 'text': ''}, 'empty'),
                ({'type': 'chat_message', 'text': 'x' * 500},
                 'too_long'),
                ({'type': 'chat_message', 'text': 123}, 'bad_text')]:
            r = mq.evaluate(cfg, action)
            self.assertFalse(r['valid'], (action, r))
            self.assertEqual(r['reason'], reason)


class PhaseTests(unittest.TestCase):
    def setUp(self):
        self.cfg = mq.make_config_seeded(9, now=NOW)
        self.show_until = self.cfg['show_until']
        self.deadline = self.cfg['deadline']

    def test_phase_boundaries(self):
        self.assertEqual(mq.phase_at(self.cfg, NOW), 'show')
        self.assertEqual(mq.phase_at(self.cfg,
                                     self.show_until - 0.001), 'show')
        self.assertEqual(mq.phase_at(self.cfg, self.show_until),
                         'answer')
        self.assertEqual(mq.phase_at(self.cfg,
                                     self.deadline - 0.001), 'answer')
        self.assertEqual(mq.phase_at(self.cfg, self.deadline),
                         'finished')
        self.assertEqual(mq.phase_at(self.cfg, self.deadline + 999),
                         'finished')

    def test_answers_gating(self):
        # show phase: never open, even with a correct guess
        self.assertFalse(mq.answers_open(self.cfg, NOW))
        self.assertFalse(mq.answers_open(self.cfg,
                                         self.show_until - 0.01))
        # answer phase but conceal pending → closed
        mid = (self.show_until + self.deadline) / 2
        self.assertFalse(mq.answers_open(self.cfg, mid))
        self.assertTrue(mq.conceal_due(self.cfg, mid))
        # conceal done → open until deadline
        done = mq.with_conceal_status(self.cfg, 'done',
                                      now=self.show_until)
        self.assertTrue(mq.answers_open(done, mid))
        self.assertFalse(mq.answers_open(done, self.deadline))
        # conceal failed → never open
        failed = mq.with_conceal_status(self.cfg, 'failed',
                                        now=mid)
        self.assertFalse(mq.answers_open(failed, mid))
        self.assertTrue(mq.conceal_failed(failed))

    def test_conceal_transition_rules(self):
        # 'done' during show is rejected
        with self.assertRaises(ValueError):
            mq.with_conceal_status(self.cfg, 'done', now=NOW)
        # 'done' exactly at show_until is allowed
        ok = mq.with_conceal_status(self.cfg, 'done',
                                    now=self.show_until)
        self.assertEqual(ok['conceal_status'], 'done')
        # 'done' after deadline rejected (phase finished)
        with self.assertRaises(ValueError):
            mq.with_conceal_status(self.cfg, 'done',
                                   now=self.deadline + 1)
        # 'failed' allowed any time (safe abort)
        f = mq.with_conceal_status(self.cfg, 'failed', now=NOW)
        self.assertEqual(f['conceal_status'], 'failed')
        with self.assertRaises(ValueError):
            mq.with_conceal_status(self.cfg, 'bogus',
                                   now=self.show_until + 1)

    def test_restart_recovery_is_pure_time(self):
        """Simulate process restart at several offsets: phase must be
        reconstructed from stored timestamps alone, and after
        show_until the sequence is never re-shown."""
        for offset in (1.0, mq.SHOW_SECONDS - 0.5, mq.SHOW_SECONDS,
                       10.0, mq.DURATION - 0.5, mq.DURATION + 5):
            now = NOW + offset
            cfg = dict(self.cfg)  # fresh load from JSONB
            phase = mq.phase_at(cfg, now)
            if offset < mq.SHOW_SECONDS:
                self.assertEqual(phase, 'show')
            elif offset < mq.DURATION:
                self.assertEqual(phase, 'answer')
                # restart during answer window: conceal still due if
                # the edit never landed
                if cfg['conceal_status'] == 'pending':
                    self.assertTrue(mq.conceal_due(cfg, now))
            else:
                self.assertEqual(phase, 'finished')
        # once past show_until, phase_at NEVER returns 'show' again
        for t in (self.show_until, self.show_until + 1,
                  self.deadline, self.deadline + 100):
            self.assertNotEqual(mq.phase_at(self.cfg, t), 'show')

    def test_evaluate_phase_gate(self):
        cfg = mq.make_config_seeded(9, now=NOW)
        ans = cfg['answer'].lower()
        text = ans if cfg['style'] == 'alnum' else ''.join(
            cfg['sequence'])
        # correct text during show → answers_closed
        r = mq.evaluate(cfg, {'type': 'chat_message', 'text': text},
                        now=NOW + 1)
        self.assertFalse(r['valid'])
        self.assertEqual(r['reason'], 'answers_closed')
        # after show_until but conceal pending → still closed
        mid = (cfg['show_until'] + cfg['deadline']) / 2
        r = mq.evaluate(cfg, {'type': 'chat_message', 'text': text},
                        now=mid)
        self.assertEqual(r['reason'], 'answers_closed')
        # conceal done → open
        done = mq.with_conceal_status(cfg, 'done',
                                      now=cfg['show_until'])
        r = mq.evaluate(done, {'type': 'chat_message', 'text': text},
                        now=mid)
        self.assertTrue(r['correct'], (cfg['style'], text, r))
        # after deadline → closed
        r = mq.evaluate(done, {'type': 'chat_message', 'text': text},
                        now=cfg['deadline'] + 0.1)
        self.assertEqual(r['reason'], 'answers_closed')


class OutcomeTests(unittest.TestCase):
    def test_first_correct_winner(self):
        cfg = mq.make_config_seeded(3, now=NOW)
        prize = {'type': 'coins', 'amount': 350}
        out = mq.compute_outcome(cfg, {'winner': 42}, prize)
        self.assertEqual(out['winners'], [42])
        self.assertEqual(out['reason'], 'correct_answer')
        self.assertEqual(out['payout'], 350)

    def test_no_winner(self):
        cfg = mq.make_config_seeded(3, now=NOW)
        out = mq.compute_outcome(cfg, {}, {'type': 'coins',
                                           'amount': 350})
        self.assertEqual(out['winners'], [])
        self.assertEqual(out['reason'], 'no_winner')
        self.assertIsNone(out['payout'])

    def test_conceal_failed_no_prize(self):
        cfg = mq.with_conceal_status(mq.make_config_seeded(3, now=NOW),
                                     'failed', now=NOW)
        out = mq.compute_outcome(cfg, {'winner': 42},
                                 {'type': 'coins', 'amount': 350})
        self.assertEqual(out['winners'], [])
        self.assertEqual(out['reason'], 'conceal_failed')
        self.assertIsNone(out['payout'])

    def test_item_prize_payout_none(self):
        cfg = mq.make_config_seeded(3, now=NOW)
        out = mq.compute_outcome(cfg, {'winner': 7},
                                 {'type': 'item', 'item_id': 'x'})
        self.assertEqual(out['winners'], [7])
        self.assertIsNone(out['payout'])


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = mq.make_config_seeded(11, now=NOW)

    def test_answer_card_never_leaks(self):
        card = mq.answer_text(self.cfg, '350 🪙', self.cfg['deadline'])
        blob = json.dumps(card, ensure_ascii=False)
        self.assertNotIn(mq.display_sequence(self.cfg), blob)
        self.assertNotIn(self.cfg['answer'], blob)
        self.assertNotIn('sequence', blob)
        for k in ('answer', 'accepted', 'sequence', 'source_refs'):
            self.assertNotIn(k, card)

    def test_show_card_shows_sequence_by_design(self):
        card = mq.show_text(self.cfg, '350 🪙', self.cfg['deadline'])
        self.assertIn(mq.display_sequence(self.cfg), card['task'])
        self.assertNotIn('answer', card)

    def test_final_card_reveals_after_finish(self):
        win = mq.final_text(self.cfg, 55, '350 🪙', 12.3)
        self.assertEqual(win['winner'], '<@55>')
        self.assertIn(mq.display_sequence(self.cfg), win['answer'])
        no = mq.final_text(self.cfg, None)
        self.assertIsNone(no['winner'])
        self.assertIn(mq.display_sequence(self.cfg), no['answer'])

    def test_aborted_card(self):
        card = mq.final_text(self.cfg, None, aborted=True)
        self.assertIn('отменена', card['status'])
        self.assertIsNone(card['winner'])

    def test_public_snapshot_strips_privates(self):
        snap = mq.public_snapshot(self.cfg)
        for k in ('sequence', 'answer', 'conceal_status'):
            self.assertNotIn(k, snap)
        self.assertIn('show_until', snap)
        self.assertIn('deadline', snap)

    def test_attempt_shaped(self):
        self.assertTrue(mq.attempt_shaped('K7Q2'))
        self.assertTrue(mq.attempt_shaped('k 7 - q 2'))
        self.assertTrue(mq.attempt_shaped('😀🎯🔥🍕', style='emoji'))
        self.assertFalse(mq.attempt_shaped('', style='alnum'))
        self.assertFalse(mq.attempt_shaped('x' * 500, style='alnum'))
        self.assertFalse(mq.attempt_shaped('just words here??',
                                            style='emoji'))


if __name__ == '__main__':
    unittest.main()
