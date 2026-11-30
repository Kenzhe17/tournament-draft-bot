"""Offline «Память» (memory_quiz) event module. No Discord/PG deps.

Autonomous module prepared by Session 16 ahead of the foundation
contract. Integration into the shared engine (GAME_DEFS /
_coin_drop chat-answer path / event_card_ui / compute_outcome) is
intentionally NOT done here — it requires the agreed foundation API
(EVENT_EXTENSION_CONTRACT.md). Until then the game type stays
unregistered and therefore disabled.

Mechanics (per assignment):
    * total duration 30 s: SHOW_SECONDS=5 s public show of a
      procedurally generated sequence, then ANSWER window of 25 s;
    * sequence: 4–8 unambiguous symbols — either mixed
      letters/digits from a curated confusion-free alphabet, or
      single-codepoint emoji (no text-presentation/ZWJ glyphs);
    * show phase: sequence is public, answers are NOT accepted;
    * answer phase: ONE edit of the existing card conceals the
      sequence and opens answer intake for the remaining 25 s
      (no per-second edits, no new messages);
    * first correct chat answer after the reveal→answer transition
      wins; unlimited attempts until the deadline; separators
      (spaces/punctuation) are allowed but order is strict;
    * show_until and deadline are absolute unix timestamps stored
      in config BEFORE publish; on restart the phase is derived
      purely from time — after show_until the sequence is never
      shown again;
    * conceal is a durable state machine
      (pending → done | failed). While pending after show_until the
      engine must perform the single conceal edit; if conceal
      permanently fails the game aborts safely WITHOUT prize
      (answers_open() stays False) and slowmode is restored by the
      existing engine rules;
    * screenshots/client cache cannot be prevented — documented
      limitation, gameplay does not rely on secrecy of the pixels.

All functions are pure: no I/O, no network, no timers. The engine
owns persistence (event config/actions JSONB), the single edit,
slowmode ownership and reward settlement.
"""
from __future__ import annotations

import random
import unicodedata
from typing import Any

GAME = 'memory_quiz'
TITLE = 'Память'
DURATION = 30.0
SHOW_SECONDS = 5.0
ANSWER_SECONDS = DURATION - SHOW_SECONDS  # 25.0
SLOWMODE = 5
MIN_LENGTH = 4
MAX_LENGTH = 8
MAX_ANSWER_CHARS = 200

DIFFICULTIES = ('easy', 'medium', 'hard')
# Difficulty selects the sequence length band; style is mixed by
# STYLE_WEIGHTS unless overridden via settings['memory_style_weights'].
DIFFICULTY_LENGTHS = {'easy': (4, 5), 'medium': (5, 6), 'hard': (7, 8)}
DEFAULT_LENGTH = (MIN_LENGTH, MAX_LENGTH)
STYLE_WEIGHTS = {'alnum': 0.6, 'emoji': 0.4}

# Letters/digits that stay unambiguous in Discord's default font:
# no O/0, I/l/1, B/8, G/6, S/5, Z/2, L/7, U/V pairs. Canonical form
# is UPPERCASE; answers are casefolded before comparison.
ALNUM_ALPHABET = 'ACDEFHJKMNPQRTWXY' + '23456789'
FORBIDDEN_ALNUM = frozenset('O0I1LlBGSVZUV')

# Single-codepoint emoji, visually distinct, no VS16/ZWJ/skin-tone
# ambiguity. Verified by tests (no U+FE0F, all distinct codepoints).
EMOJI_POOL = (
    '😀', '😎', '🤩', '😴', '🤔', '😡', '🥳', '😱',
    '🤯', '🙄', '😇', '🤠', '🥺', '😈', '👻', '🤖',
    '👽', '🐱', '🐶', '🐸', '🦊', '🐻', '🐼', '🦁',
    '🐯', '🦅', '🦋', '🐢', '🐙', '🦖', '🌵', '🍄',
    '🌈', '⭐', '🔥', '💧', '🍎', '🍕', '🎂', '⚽',
    '🏀', '🎯', '🎲', '🎸', '🎨', '🚀',
)

STYLES = ('alnum', 'emoji')

# Unicode categories treated as "separators": answers may contain
# them anywhere, they are stripped before comparison. Letters,
# digits, symbols and marks are NEVER stripped — an extra real
# character always breaks the match.
_SEPARATOR_CATEGORIES = ('P', 'Z', 'C')


def _is_separator(ch: str) -> bool:
    if ch.isspace():
        return True
    cat = unicodedata.category(ch)
    return cat[0] in _SEPARATOR_CATEGORIES


def normalize_answer(text: str, style: str = 'alnum') -> str:
    """Canonical comparison key for a typed answer.

    NFKC + casefold, separators (whitespace/punctuation/format)
    removed, emoji variation selectors (U+FE0F) and ZWJ dropped for
    the emoji style. Order and the exact symbol multiset matter —
    no fuzzy or substring matching, no cross-script folding.
    """
    if not isinstance(text, str):
        return ''
    s = unicodedata.normalize('NFKC', text).casefold()
    out = []
    for ch in s:
        if ch in ('️', '‍'):  # U+FE0F variation selector, U+200D ZWJ
            continue
        if _is_separator(ch):
            continue
        out.append(ch)
    norm = ''.join(out)
    if style == 'alnum':
        return norm.upper()
    return norm


def sequence_answer(config: dict) -> str:
    """Canonical private answer string stored in config['answer']."""
    return str(config.get('answer') or '')


def display_sequence(config: dict) -> str:
    """Human-readable rendering of the sequence for cards.

    alnum → space-separated uppercase chars ("K 7 Q 2");
    emoji → space-separated emoji. Used ONLY on the show card and
    the post-game reveal — never on the answer-phase card.
    """
    seq = config.get('sequence') or []
    return ' '.join(str(t) for t in seq)


# ------------------------------------------------------------------
# Seeded procedural generator
# ------------------------------------------------------------------

def _length_bounds(difficulty: str | None,
                   settings: dict[str, Any] | None) -> tuple[int, int]:
    lo, hi = DIFFICULTY_LENGTHS.get(difficulty or '', DEFAULT_LENGTH)
    st = settings or {}
    try:
        slo = int(st.get('memory_length_min', lo))
        shi = int(st.get('memory_length_max', hi))
    except (TypeError, ValueError):
        slo, shi = lo, hi
    slo = max(MIN_LENGTH, min(MAX_LENGTH, slo))
    shi = max(MIN_LENGTH, min(MAX_LENGTH, shi))
    if slo > shi:
        slo, shi = shi, slo
    return slo, shi


def _style_weights(settings: dict[str, Any] | None) -> dict[str, float]:
    st = settings or {}
    raw = st.get('memory_style_weights')
    if not isinstance(raw, dict) or not raw:
        return dict(STYLE_WEIGHTS)
    out = {}
    for s in STYLES:
        try:
            out[s] = max(0.0, float(raw.get(s, STYLE_WEIGHTS[s])
                                   or 0.0))
        except (TypeError, ValueError):
            out[s] = 0.0
    if sum(out.values()) <= 0:
        return dict(STYLE_WEIGHTS)
    return out


def pick_style(rng: random.Random,
               settings: dict[str, Any] | None = None) -> str:
    """Choose sequence style ('alnum'/'emoji') by configured weights."""
    w = _style_weights(settings)
    return rng.choices(list(w), weights=list(w.values()), k=1)[0]


def generate_sequence(rng: random.Random, *, style: str | None = None,
                      length: int | None = None,
                      difficulty: str | None = None,
                      settings: dict[str, Any] | None = None
                      ) -> tuple[str, list[str]]:
    """Generate one sequence. Returns (style, tokens).

    Deterministic for a given ``random.Random`` state — callers
    needing reproducibility must pass a seeded RNG (see
    ``make_config_seeded``). Tokens are single chars (alnum) or
    single-codepoint emoji strings.
    """
    if style is None:
        style = pick_style(rng, settings)
    if style not in STYLES:
        raise ValueError(f'unknown memory_quiz style: {style!r}')
    if length is None:
        lo, hi = _length_bounds(difficulty, settings)
        length = rng.randint(lo, hi)
    length = max(MIN_LENGTH, min(MAX_LENGTH, int(length)))
    pool = ALNUM_ALPHABET if style == 'alnum' else EMOJI_POOL
    tokens = [pool[rng.randrange(len(pool))] for _ in range(length)]
    return style, tokens


def canonical_answer(style: str, tokens: list[str]) -> str:
    """Canonical answer key: uppercase join for alnum, raw join for
    emoji. Private — stored in config, never shown before finish."""
    if style == 'alnum':
        return ''.join(tokens).upper()
    return ''.join(tokens)


# ------------------------------------------------------------------
# Round configuration (created BEFORE the card is published)
# ------------------------------------------------------------------

def make_config(rng: random.Random, *, now: float,
                difficulty: str | None = None,
                settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build the durable round config. ``now`` is the authoritative
    start timestamp (unix seconds); show_until/deadline are absolute
    so restart recovery is pure time arithmetic."""
    style, tokens = generate_sequence(
        rng, difficulty=difficulty, settings=settings)
    length = len(tokens)
    return {
        'answer_mode': 'chat',
        'game': GAME,
        'style': style,
        'length': length,
        'sequence': list(tokens),
        'answer': canonical_answer(style, tokens),
        'show_seconds': SHOW_SECONDS,
        'answer_seconds': ANSWER_SECONDS,
        'show_until': float(now) + SHOW_SECONDS,
        'deadline': float(now) + DURATION,
        'conceal_status': 'pending',   # pending → done | failed
        'content_difficulty': difficulty or '',
    }


def make_config_seeded(seed: int, *, now: float,
                        difficulty: str | None = None,
                        settings: dict[str, Any] | None = None
                        ) -> dict[str, Any]:
    """Deterministic variant for tests/tooling: same seed ⇒ same
    sequence (rng consumption order is fixed)."""
    return make_config(random.Random(int(seed)), now=now,
                       difficulty=difficulty, settings=settings)


# ------------------------------------------------------------------
# Phase machine — pure functions of stored timestamps
# ------------------------------------------------------------------

def phase_at(config: dict, now: float) -> str:
    """'show' | 'answer' | 'finished' derived ONLY from time.

    Restart-safe: no volatile state needed — after show_until the
    show phase can never be re-entered, even if conceal is still
    pending (the engine must then conceal without re-showing)."""
    try:
        now_f = float(now)
    except (TypeError, ValueError):
        return 'finished'
    if now_f < float(config.get('show_until', 0.0)):
        return 'show'
    if now_f < float(config.get('deadline', 0.0)):
        return 'answer'
    return 'finished'


def conceal_status(config: dict) -> str:
    return str(config.get('conceal_status') or 'pending')


def conceal_due(config: dict, now: float) -> bool:
    """Engine should perform the single conceal edit NOW: the show
    window has ended, conceal is still pending and the deadline has
    not passed."""
    return (phase_at(config, now) == 'answer'
            and conceal_status(config) == 'pending')


def can_conceal(config: dict, now: float) -> bool:
    """Conceal edit is legal only at/after show_until and before the
    deadline, while pending. Concealing during 'show' would cut the
    public viewing short; after deadline the game is over anyway."""
    return conceal_due(config, now)


def answers_open(config: dict, now: float) -> bool:
    """Whether a chat message may be evaluated as an answer RIGHT
    NOW: answer phase AND conceal confirmed done. Pending conceal
    means the hint may still be visible → reject; failed conceal
    means the game aborts without prize → reject forever."""
    return (phase_at(config, now) == 'answer'
            and conceal_status(config) == 'done')


def with_conceal_status(config: dict, status: str,
                        *, now: float | None = None) -> dict:
    """Return a NEW config dict with updated conceal_status.

    'done' is only accepted at/after show_until (the reveal→answer
    transition); 'failed' is accepted any time (safe abort). Any
    other status or an early 'done' raises ValueError so the engine
    cannot accidentally mark conceal before the show window ends.
    """
    if status not in ('done', 'failed'):
        raise ValueError(f'invalid conceal_status: {status!r}')
    new = dict(config)
    if status == 'done':
        if now is None or not can_conceal(config, float(now)):
            raise ValueError('conceal may only complete at/after '
                             'show_until and before deadline')
    new['conceal_status'] = status
    return new


def conceal_failed(config: dict) -> bool:
    """Abort condition: the single conceal edit permanently failed
    while the sequence may still be visible. Engine must finish the
    event with no winner and restore slowmode per existing rules."""
    return conceal_status(config) == 'failed'


# ------------------------------------------------------------------
# Answer evaluation — pure, I/O-free (Rush-compatible contract)
# ------------------------------------------------------------------

def normalize_for_match(text: str, style: str) -> str:
    return normalize_answer(text, style)


def evaluate(config: dict, action: dict[str, Any],
             *, now: float | None = None) -> dict[str, Any]:
    """Pure evaluator for a chat answer action.

    ``action``: {'type': 'chat_message', 'text': str,
                 'message_id': int, 'author_id': int, 'ts': float}.
    Returns {'valid': bool, 'correct': bool, 'normalized': str,
             'reason': str}. Never mutates state, never grants
    rewards, never does I/O — safe for future Event Rush scoring.

    When ``now`` is provided, phase gating is enforced here too:
    answers before/without conceal and after the deadline are
    'invalid' (they simply do not count, same as engine dropping
    them).
    """
    if not isinstance(action, dict):
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'bad_action'}
    if action.get('type') not in (None, 'chat_message'):
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'bad_action_type'}
    if now is not None and not answers_open(config, float(now)):
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'answers_closed'}
    text = action.get('text')
    if not isinstance(text, str):
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'bad_text'}
    if not text.strip():
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'empty'}
    if len(text) > MAX_ANSWER_CHARS:
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'too_long'}
    style = str(config.get('style') or 'alnum')
    norm = normalize_for_match(text, style)
    if not norm:
        return {'valid': False, 'correct': False, 'normalized': '',
                'reason': 'empty_after_normalize'}
    canonical = canonical_answer(style, config.get('sequence') or [])
    # alnum: both sides uppercase via normalize_answer/canonical_answer.
    # emoji: raw codepoint join on both sides (FE0F/ZWJ already
    # stripped by normalize_answer; pool contains neither).
    correct = bool(canonical) and norm == canonical
    return {'valid': True, 'correct': bool(correct),
            'normalized': norm,
            'reason': 'correct' if correct else 'mismatch'}


def correct(config: dict, text: str) -> bool:
    """Boolean convenience wrapper around evaluate() (no phase
    check — the engine gates phases separately)."""
    return bool(evaluate(config, {'type': 'chat_message',
                                  'text': text}).get('correct'))


# ------------------------------------------------------------------
# Outcome (mirrors shared compute_outcome shape for the integrator)
# ------------------------------------------------------------------

def compute_outcome(config: dict, actions: dict[str, Any],
                    prize: dict[str, Any]) -> dict[str, Any]:
    """Local outcome for future wiring: first-correct winner stored
    by the engine under actions['winner']; otherwise no winner.
    Returns the same dict shape as event_games.compute_outcome."""
    none = {'winners': [], 'reason': 'no_winner', 'payout': None,
            'detail': ''}
    if conceal_failed(config):
        return {**none, 'reason': 'conceal_failed',
                'detail': 'последовательность не скрыта — приз не '
                          'присуждается'}
    w = (actions or {}).get('winner')
    if w is None:
        return none
    payout = None
    if prize.get('type') != 'item':
        try:
            payout = int(prize.get('amount') or 0)
        except (TypeError, ValueError):
            payout = None
    return {'winners': [int(w)], 'reason': 'correct_answer',
            'payout': payout, 'detail': ''}


# ------------------------------------------------------------------
# Public presentation — never leaks the answer before finish
# ------------------------------------------------------------------

def _prize_label(prize_label: str) -> str:
    return prize_label or ''


def show_text(config: dict, reward_label: str, deadline_ts: float, *,
              slowmode_applied: bool = False) -> dict[str, Any]:
    """Show-phase card: sequence IS public by design. Still carries
    no canonical 'answer'/'accepted' fields."""
    return {
        'title': f'🧠 {TITLE}',
        'accent': 0x8E44AD,
        'task': display_sequence(config),
        'instruction': 'Запомни последовательность — '
                       'после скрытия повтори её в чат!',
        'reward': _prize_label(reward_label),
        'deadline': f'<t:{int(deadline_ts)}:R>',
        'meta': f'Запомни за {int(SHOW_SECONDS)} сек. · '
                'Ответы принимаются после скрытия'
                + (' · Баяу режим: 5 сек.' if slowmode_applied else ''),
    }


def answer_text(config: dict, reward_label: str, deadline_ts: float, *,
                slowmode_applied: bool = False) -> dict[str, Any]:
    """Answer-phase card AFTER the single conceal edit: the
    sequence must NOT appear anywhere in this payload."""
    return {
        'title': f'🧠 {TITLE}',
        'accent': 0x8E44AD,
        'task': '❓❓❓❓❓❓❓❓',
        'instruction': 'Напиши последовательность в чат — '
                       'первый правильный побеждает! '
                       'Разделители можно, порядок важен.',
        'reward': _prize_label(reward_label),
        'deadline': f'<t:{int(deadline_ts)}:R>',
        'meta': 'Ответов сколько угодно · 25 сек.'
                + (' · Баяу режим: 5 сек.' if slowmode_applied else ''),
    }


def final_text(config: dict, winner_id: int | None,
               actual_reward: str = '', elapsed: float | None = None,
               *, aborted: bool = False) -> dict[str, Any]:
    """Post-game card: reveals the sequence (answer) only now.
    ``actual_reward`` must come from the settled grant pipeline."""
    seq = display_sequence(config)
    if aborted or conceal_failed(config):
        return {'title': TITLE, 'status': 'Игра отменена — '
                'последовательность не удалось скрыть',
                'answer': seq, 'winner': None, 'reward': '',
                'accent': 0x747F8D}
    if winner_id is None:
        return {'title': TITLE, 'status': 'Время вышло — '
                'никто не повторил последовательность',
                'answer': seq, 'winner': None, 'reward': '',
                'accent': 0x747F8D}
    return {'title': '🏆 Победитель найден', 'game': TITLE,
            'winner': f'<@{int(winner_id)}>', 'answer': seq,
            'reward': actual_reward,
            'elapsed': f'{max(0, elapsed):.1f}'.replace('.', ',')
            + ' сек.' if elapsed is not None else '',
            'accent': 0xF1C40F}


def public_snapshot(config: dict) -> dict[str, Any]:
    """Serialization-safe view of config for logs/debug payloads.

    Strips every private field (sequence tokens, canonical answer,
    conceal bookkeeping). The show card intentionally renders the
    sequence via display_sequence(); this snapshot is for places
    where even that must not leak (e.g. answer phase telemetry).
    """
    return {k: v for k, v in config.items()
            if k not in ('sequence', 'answer', 'conceal_status')}


def attempt_shaped(text: str, style: str = 'alnum') -> bool:
    """Heuristic for the activity gate: could this message be an
    answer attempt? Conservative — alnum style accepts anything that
    survives separator-stripping; emoji style accepts texts
    containing emoji. Used by the integrator, not by the evaluator.
    """
    t = (text or '').strip()
    if not t or len(t) > MAX_ANSWER_CHARS:
        return False
    if style == 'emoji':
        return any(0x1F000 <= ord(c) <= 0x1FAFF or
                   0x2600 <= ord(c) <= 0x27BF for c in t)
    return bool(normalize_answer(t, 'alnum'))
