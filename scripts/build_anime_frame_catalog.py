#!/usr/bin/env python3
"""Генератор каталога и fixture-ассетов для ивента ``anime_frame``.

Запуск из корня репозитория:

    python scripts/build_anime_frame_catalog.py

Пишет:
- ``content/events/anime_frame.json`` — каталог заданий
  (150 записей, >=60 произведений, <=3 кадра на произведение);
- ``assets/events/anime_frame/*.svg`` — исходные векторные
  иллюстрации-фикстуры (НЕ кадры аниме; лицензия —
  project-original, самодельная графика);
- ``content/events/anime_frame_assets.json`` — манифест
  ассетов с sha256-checksum.

Источники названий/алиасов: открытые справочники
(en/ja Wikipedia, ANN, MyAnimeList). Романизации даны в
общепринятой Hepburn-системе; RU-варианты — широко
используемые. Никакие кадры аниме в репозиторий не
включаются: реальные кадры требуют подтверждённой лицензии
(media_status=pending_license) и остаются заблокированными
до лицензионного пайплайна.
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services import anime_frame as af  # noqa: E402
from services import event_media  # noqa: E402

CONTENT_DIR = ROOT / 'content' / 'events'
ASSETS_DIR = ROOT / 'assets' / 'events' / 'anime_frame'
MEDIA_DIR = ROOT / 'content' / 'events' / 'media' / 'anime_frame'

# ------------------------------------------------------------------
# База произведений.
# Кортеж: (slug, answer, [aliases], category, format, year,
#         difficulty, frames_count, [shot descriptions],
#         [source_refs], explanation)
# answer — каноническое принимаемое название (RU, если оно
# общеупотребимо; иначе EN). accepted[0] генерируется = answer.
# shot — приватное описание кадра (для будущего подбора
# реального кадра); scene — публичная подпись карточки.
# ------------------------------------------------------------------

W = 'Аниме-сериалы'
M = 'Аниме-фильмы'
O = 'OVA и ONA'

sys.path.insert(0, str(ROOT / 'scripts'))
from anime_frame_works import WORKS as _RAW_WORKS  # noqa: E402

# Данные: (slug, answer, category, format, year, difficulty,
# nframes, [shots], [aliases], [refs], explanation).
# JP-название берётся из wikipedia:ja ref и добавляется в aliases.
# Алиасы дедуплицируются по af.normalize(); answer идёт первым.
WORKS = []
for (_slug, _ans, _cat, _fmt, _yr, _df, _nf,
      _shots, _al, _refs, _ex) in _RAW_WORKS:
    _jp = next((r.split('ja:', 1)[1] for r in _refs
                if r.startswith('wikipedia:ja:')), '')
    # Слишком короткие JP-названия (銀魂 и т.п.) не принимаем —
    # валидатор требует >=3 нормализованных символов.
    if _jp and len(af.normalize(_jp).replace(' ', '')) < 3:
        _jp = ''
    _seen, _acc = set(), []
    for _a in [_ans] + ([_jp] if _jp else []) + list(_al):
        _n = af.normalize(_a)
        if _n and _n not in _seen:
            _seen.add(_n)
            _acc.append(_a)
    WORKS.append((_slug, _ans, _acc[1:], _cat, _fmt, _yr, _df,
                  _nf, _shots, _refs, _ex))

# ------------------------------------------------------------------
# Fixture-ассеты: оригинальные векторные иллюстрации.
# kind=fixture_svg — это НЕ кадр аниме, а самодельная графика
# для проверки механики до получения лицензированных кадров.
# ------------------------------------------------------------------

def _svg(body: str, w: int = 400, h: int = 225) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
        f'<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">'
        f'{body["grad"]}</linearGradient></defs>'
        f'<rect width="{w}" height="{h}" fill="url(#sky)"/>'
        f'{body["scene"]}</svg>')


FIXTURES = {
    'dragon-ball-z': [
        ('dbz_beam', 'best-known beam struggle scene',
         dict(grad='<stop offset="0" stop-color="#1a0533"/>'
                  '<stop offset="1" stop-color="#ff7a00"/>',
              scene='<circle cx="330" cy="60" r="46" fill="#ffd24a"/>'
                    '<circle cx="330" cy="60" r="60" fill="none" '
                    'stroke="#ff9d00" stroke-width="4" opacity=".5"/>'
                    '<path d="M0 190 Q100 150 200 175 T400 165 V225 H0 Z" '
                    'fill="#3a0d00"/>'
                    '<path d="M70 190 l40-70 30 55 35-60 30 75z" '
                    'fill="#111"/>'
                    '<circle cx="205" cy="95" r="26" fill="#111"/>'
                    '<path d="M150 70 q55-40 110 0 l-8 30 q-47-28 '
                    '-94 0z" fill="#111"/>')),
        ('dbz_charge', 'gathering energy pose',
         dict(grad='<stop offset="0" stop-color="#0b1026"/>'
                  '<stop offset="1" stop-color="#274690"/>',
              scene='<circle cx="200" cy="180" r="120" fill="#0a1a4a" '
                    'opacity=".7"/>'
                    '<path d="M200 60 q60 20 60 90 q0 60-60 75 q-60-15 '
                    '-60-75 q0-70 60-90z" fill="#111"/>'
                    '<circle cx="200" cy="105" r="34" fill="#f2c14e" '
                    'opacity=".9"/>'
                    '<path d="M200 45 v-20 M200 185 v20 M120 105 h-20 '
                    'M280 105 h20" stroke="#7fd4ff" stroke-width="6" '
                    'opacity=".8"/>')),
        ('dbz_battle', 'two fighters standoff',
         dict(grad='<stop offset="0" stop-color="#20060f"/>'
                  '<stop offset="1" stop-color="#7a1f2b"/>',
              scene='<path d="M0 200 Q200 120 400 200 V225 H0 Z" '
                    'fill="#12060a"/>'
                    '<path d="M120 200 q10-80 40-110 q10 50 30 110z" '
                    'fill="#0d0d0d"/>'
                    '<path d="M280 200 q-10-80 -40-110 q-10 50 -30 110z" '
                    'fill="#171717"/>'
                    '<circle cx="140" cy="70" r="20" fill="#e8b23a"/>'
                    '<circle cx="260" cy="70" r="20" fill="#7fd4ff"/>'
                    '<path d="M160 110 l80 0 M170 130 l60 0" '
                    'stroke="#ffdd66" stroke-width="4" opacity=".8"/>')),
    ],
    'one-piece': [
        ('op_crew', 'straw-hat pirate crew on deck',
         dict(grad='<stop offset="0" stop-color="#0d2b4d"/>'
                  '<stop offset="1" stop-color="#1d6fa8"/>',
              scene='<circle cx="330" cy="45" r="24" fill="#ffe9a8"/>'
                    '<path d="M0 170 Q200 130 400 170 V225 H0 Z" '
                    'fill="#274156"/>'
                    '<path d="M120 170 l-30 55 M280 170 l30 55" '
                    'stroke="#123" stroke-width="8"/>'
                    '<ellipse cx="200" cy="150" rx="26" ry="20" '
                    'fill="#d8a04a"/>'
                    '<path d="M174 140 q26-14 52 0 l-6 18 h-40z" '
                    'fill="#e8c06a"/>'
                    '<circle cx="200" cy="128" r="16" fill="#f2d7b0"/>'
                    '<path d="M186 124 q14-12 28 0" stroke="#5a3b1e" '
                    'stroke-width="4" fill="none"/>')),
        ('op_gomu', 'rubber-arm stretch gag',
         dict(grad='<stop offset="0" stop-color="#123a5c"/>'
                  '<stop offset="1" stop-color="#2e86b8"/>',
              scene='<circle cx="200" cy="120" r="18" fill="#f2d7b0"/>'
                    '<ellipse cx="200" cy="140" rx="30" ry="34" '
                    'fill="#e05a3a"/>'
                    '<path d="M228 130 q120-10 160-60" stroke="#e05a3a" '
                    'stroke-width="16" fill="none" stroke-linecap="round"/>'
                    '<path d="M228 150 q130 30 170-10" stroke="#e05a3a" '
                    'stroke-width="14" fill="none" stroke-linecap="round"/>'
                    '<circle cx="392" cy="64" r="12" fill="#f2d7b0"/>'
                    '<path d="M0 200 Q200 160 400 200 V225 H0 Z" '
                    'fill="#17324a"/>')),
        ('op_flag', 'pirate flag with skull',
         dict(grad='<stop offset="0" stop-color="#241016"/>'
                  '<stop offset="1" stop-color="#6e2430"/>',
              scene='<path d="M60 40 V200" stroke="#caa46a" '
                    'stroke-width="6"/>'
                    '<path d="M60 46 H260 L240 66 L260 86 H60 Z" '
                    'fill="#f4f1e6"/>'
                    '<circle cx="120" cy="66" r="14" fill="#111"/>'
                    '<path d="M96 62 q24-14 48 0 M104 74 h32 M120 66 v10" '
                    'stroke="#f4f1e6" stroke-width="3" fill="none"/>'
                    '<path d="M120 80 l-8 18 M120 80 l8 18 M120 80 v22" '
                    'stroke="#111" stroke-width="4"/>'
                    '<path d="M0 200 Q200 170 400 200 V225 H0 Z" '
                    'fill="#1a0d12"/>')),
    ],
    'naruto': [
        ('naruto_run', 'blonde ninja mid-jump',
         dict(grad='<stop offset="0" stop-color="#0e2a52"/>'
                  '<stop offset="1" stop-color="#3a6ea8"/>',
              scene='<circle cx="80" cy="50" r="22" fill="#f4e9c9" '
                    'opacity=".8"/>'
                    '<path d="M0 180 Q200 140 400 180 V225 H0 Z" '
                    'fill="#1c3a5e"/>'
                    '<path d="M200 40 q40 30 30 90 q-10 60 -30 95 " '
                    'stroke="#e8b23a" stroke-width="18" fill="none" '
                    'stroke-linecap="round"/>'
                    '<circle cx="196" cy="72" r="18" fill="#f2d7b0"/>'
                    '<path d="M178 66 q18-16 36 0 l-4 12 h-28z" '
                    'fill="#e8b23a"/>'
                    '<path d="M186 70 l4 6 M198 70 l4 6" stroke="#333" '
                    'stroke-width="2"/>'
                    '<path d="M150 120 l-40 40 M250 120 l40 40" '
                    'stroke="#223" stroke-width="6" opacity=".7"/>')),
        ('naruto_kunai', 'kunai throw pose',
         dict(grad='<stop offset="0" stop-color="#1c1030"/>'
                  '<stop offset="1" stop-color="#54307a"/>',
              scene='<circle cx="200" cy="115" r="20" fill="#f2d7b0"/>'
                    '<path d="M182 105 q18-18 36 0 l-4 14 h-28z" '
                    'fill="#e8b23a"/>'
                    '<path d="M200 135 q-24 20 -30 70 l60 0 q-6 -50 '
                    '-30 -70z" fill="#2a6fdb"/>'
                    '<path d="M236 150 l60-30" stroke="#99a" '
                    'stroke-width="5"/>'
                    '<path d="M296 118 l18-8 -8 18z" fill="#ddd"/>'
                    '<path d="M0 205 Q200 175 400 205 V225 H0 Z" '
                    'fill="#160b26"/>')),
        ('naruto_rasengan', 'energy sphere between hands',
         dict(grad='<stop offset="0" stop-color="#0a1a3a"/>'
                  '<stop offset="1" stop-color="#1f4d8f"/>',
              scene='<circle cx="200" cy="115" r="30" fill="#9fd8ff" '
                    'opacity=".9"/>'
                    '<circle cx="200" cy="115" r="44" fill="none" '
                    'stroke="#7fd4ff" stroke-width="4" opacity=".6"/>'
                    '<path d="M160 150 q-20 20 -20 55 M240 150 q20 20 '
                    '20 55" stroke="#e8b23a" stroke-width="14" '
                    'fill="none" stroke-linecap="round"/>'
                    '<circle cx="160" cy="70" r="16" fill="#f2d7b0"/>'
                    '<circle cx="240" cy="70" r="16" fill="#f2d7b0"/>'
                    '<path d="M0 205 Q200 180 400 205 V225 H0 Z" '
                    'fill="#0d1630"/>')),
    ],
    'sailor-moon': [
        ('sailor_odango', 'odango twin-tails with wand',
         dict(grad='<stop offset="0" stop-color="#1a0b33"/>'
                  '<stop offset="1" stop-color="#4a2a78"/>',
              scene='<circle cx="330" cy="42" r="26" fill="#f4e9c9"/>'
                    '<circle cx="200" cy="110" r="20" fill="#f2d7b0"/>'
                    '<path d="M180 96 q20-22 40 0 l-4 12 h-32z" '
                    'fill="#e05a3a"/>'
                    '<circle cx="200" cy="130" r="34" fill="#e05a3a"/>'
                    '<path d="M200 96 v-18 M188 100 l-10 -12 M212 100 '
                    'l10 -12" stroke="#3a2030" stroke-width="5" '
                    'stroke-linecap="round"/>'
                    '<path d="M200 164 v46" stroke="#c9a24a" '
                    'stroke-width="5"/>'
                    '<path d="M200 168 l14 8 -14 8 -14 -8z" '
                    'fill="#ffd24a"/>'
                    '<path d="M0 200 Q200 175 400 200 V225 H0 Z" '
                    'fill="#160a28"/>')),
        ('sailor_moon_disc', 'moon disk transformation',
         dict(grad='<stop offset="0" stop-color="#0b1030"/>'
                  '<stop offset="1" stop-color="#27356e"/>',
              scene='<circle cx="200" cy="105" r="52" fill="#f4e9c9" '
                    'opacity=".95"/>'
                    '<circle cx="200" cy="105" r="52" fill="none" '
                    'stroke="#ffd24a" stroke-width="5"/>'
                    '<path d="M200 30 v-14 M200 190 v14 M125 105 h-14 '
                    'M289 105 h-14" stroke="#ffd24a" stroke-width="4" '
                    'opacity=".7"/>'
                    '<circle cx="200" cy="105" r="30" fill="#e05a3a" '
                    'opacity=".85"/>'
                    '<path d="M0 205 Q200 185 400 205 V225 H0 Z" '
                    'fill="#0a0d24"/>')),
        ('sailor_group', 'sailor senshi lineup silhouette',
         dict(grad='<stop offset="0" stop-color="#221040"/>'
                  '<stop offset="1" stop-color="#5a2f86"/>',
              scene='<path d="M0 200 V160 Q200 120 400 160 V200 Z" '
                    'fill="#1c0d30"/>'
                    '<circle cx="110" cy="150" r="14" fill="#f2d7b0"/>'
                    '<circle cx="170" cy="138" r="14" fill="#f2d7b0"/>'
                    '<circle cx="230" cy="138" r="14" fill="#f2d7b0"/>'
                    '<circle cx="290" cy="150" r="14" fill="#f2d7b0"/>'
                    '<path d="M96 170 h28 M156 158 h28 M216 158 h28 '
                    'M276 170 h28" stroke="#e05a3a" stroke-width="10" '
                    'stroke-linecap="round"/>'
                    '<circle cx="200" cy="55" r="18" fill="#f4e9c9" '
                    'opacity=".9"/>')),
    ],
    'spirited-away': [
        ('chihiro_river', 'girl at spirit river',
         dict(grad='<stop offset="0" stop-color="#0d2438"/>'
                  '<stop offset="1" stop-color="#1f6f8f"/>',
              scene='<path d="M0 120 Q200 90 400 120 V225 H0 Z" '
                    'fill="#0f4d63"/>'
                    '<path d="M0 150 Q200 125 400 150 V225 H0 Z" '
                    'fill="#0a3547" opacity=".8"/>'
                    '<circle cx="200" cy="90" r="16" fill="#f2d7b0"/>'
                    '<path d="M184 82 q16-14 32 0 l-4 10 h-24z" '
                    'fill="#4a2a1a"/>'
                    '<path d="M200 106 q-18 26 -8 60 l16 0 q10-34 '
                    '-8 -60z" fill="#b03a2e"/>'
                    '<circle cx="300" cy="100" r="10" fill="#9fe8d8" '
                    'opacity=".8"/>'
                    '<circle cx="110" cy="105" r="8" fill="#9fe8d8" '
                    'opacity=".7"/>')),
        ('spirits_bath', 'bathhouse of spirits',
         dict(grad='<stop offset="0" stop-color="#3a1a08"/>'
                  '<stop offset="1" stop-color="#8a4a1a"/>',
              scene='<path d="M0 160 H400 V225 H0 Z" fill="#5a2c10"/>'
                    '<rect x="150" y="90" width="100" height="70" '
                    'rx="8" fill="#2a1408"/>'
                    '<rect x="162" y="102" width="76" height="46" '
                    'rx="4" fill="#ffb45a" opacity=".9"/>'
                    '<circle cx="200" cy="125" r="14" fill="#7a3a10"/>'
                    '<circle cx="80" cy="120" r="12" fill="#9fe8d8" '
                    'opacity=".85"/>'
                    '<circle cx="320" cy="115" r="12" fill="#9fe8d8" '
                    'opacity=".85"/>'
                    '<circle cx="120" cy="80" r="8" fill="#cfe8ff" '
                    'opacity=".7"/>'
                    '<circle cx="290" cy="75" r="8" fill="#cfe8ff" '
                    'opacity=".7"/>')),
        ('haku_dragon', 'dragon over sea at night',
         dict(grad='<stop offset="0" stop-color="#050a1a"/>'
                  '<stop offset="1" stop-color="#123a5e"/>',
              scene='<circle cx="320" cy="45" r="18" fill="#f4e9c9"/>'
                    '<path d="M0 150 Q200 130 400 150 V225 H0 Z" '
                    'fill="#0a2038"/>'
                    '<path d="M60 140 q60-50 140-30 q80 20 140-20 " '
                    'stroke="#7fd4ff" stroke-width="14" fill="none" '
                    'stroke-linecap="round" opacity=".9"/>'
                    '<circle cx="200" cy="80" r="12" fill="#bfe8ff"/>'
                    '<path d="M212 80 q40-30 90-10" stroke="#7fd4ff" '
                    'stroke-width="8" fill="none" opacity=".8"/>')),
    ],
    'your-name': [
        ('yn_comet', 'comet over town and village',
         dict(grad='<stop offset="0" stop-color="#0d1030"/>'
                  '<stop offset="1" stop-color="#3a2a6e"/>',
              scene='<circle cx="200" cy="80" r="30" fill="#ffd9a0" '
                    'opacity=".95"/>'
                    '<path d="M200 45 q-60 40 -160 60" stroke="#ff9d6a" '
                    'stroke-width="8" fill="none" opacity=".8"/>'
                    '<path d="M0 200 V160 H120 V200 Z M280 200 V150 '
                    'H400 V200 Z" fill="#141428"/>'
                    '<circle cx="60" cy="120" r="10" fill="#f2d7b0"/>'
                    '<circle cx="340" cy="115" r="10" fill="#f2d7b0"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#0a0a1a"/>')),
        ('yn_two', 'boy and girl under same sky',
         dict(grad='<stop offset="0" stop-color="#1a2a55"/>'
                  '<stop offset="1" stop-color="#7a5a9e"/>',
              scene='<circle cx="330" cy="55" r="18" fill="#f4e9c9"/>'
                    '<circle cx="80" cy="150" r="12" fill="#f2d7b0"/>'
                    '<path d="M80 162 q-16 40 -6 63 l12 0 q10 -23 '
                    '-6 -63z" fill="#2a4d8f"/>'
                    '<circle cx="320" cy="150" r="12" fill="#f2d7b0"/>'
                    '<path d="M320 162 q16 40 6 63 l-12 0 q-10 -23 '
                    '6 -63z" fill="#b03a5a"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#141428"/>')),
        ('yn_shrine', 'shrine with red thread of fate',
         dict(grad='<stop offset="0" stop-color="#2a1030"/>'
                  '<stop offset="1" stop-color="#6e3a5a"/>',
              scene='<path d="M120 190 V90 M280 190 V90 M100 100 H300" '
                    'stroke="#c0392b" stroke-width="10"/>'
                    '<path d="M200 55 l40 20 -40 20 -40 -20z" '
                    'fill="#3a2030"/>'
                    '<circle cx="200" cy="110" r="10" fill="#ffd9a0" '
                    'opacity=".9"/>'
                    '<path d="M160 130 q40 30 80 0" stroke="#ff9d6a" '
                    'stroke-width="4" fill="none" opacity=".7"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#180a1c"/>')),
    ],
    'attack-on-titan': [
        ('aot_wall', 'survey corps on the wall',
         dict(grad='<stop offset="0" stop-color="#6e7a8a"/>'
                  '<stop offset="1" stop-color="#a8b4c0"/>',
              scene='<rect x="0" y="0" width="400" height="120" '
                    'fill="#5a6672"/>'
                    '<path d="M0 120 H400 V225 H0 Z" fill="#3a4450"/>'
                    '<path d="M40 120 l20-90 20 90z M160 120 l20-90 '
                    '20 90z M280 120 l20-90 20 90z" fill="#2a323c"/>'
                    '<circle cx="80" cy="150" r="10" fill="#e8b23a"/>'
                    '<path d="M80 160 l-10 60 M80 160 l10 60 M80 160 '
                    'v60" stroke="#e8b23a" stroke-width="5"/>'
                    '<circle cx="200" cy="170" r="10" fill="#e8b23a"/>'
                    '<path d="M200 180 l-10 40 M200 180 l10 40" '
                    'stroke="#e8b23a" stroke-width="5"/>')),
        ('aot_giant', 'colossal titan silhouette',
         dict(grad='<stop offset="0" stop-color="#3a2030"/>'
                  '<stop offset="1" stop-color="#8a5060"/>',
              scene='<circle cx="200" cy="60" r="34" fill="#c0a090" '
                    'opacity=".9"/>'
                    '<path d="M166 94 q-30 40 -20 110 l20 20 20-20 '
                    'q10-70 -20-110z" fill="#6e4038"/>'
                    '<path d="M140 130 l-40-20 M260 130 l40-20" '
                    'stroke="#6e4038" stroke-width="18"/>'
                    '<path d="M0 205 H400 V225 H0 Z" fill="#241018"/>')),
        ('aot_gear', 'odm gear soldier silhouette',
         dict(grad='<stop offset="0" stop-color="#1a2438"/>'
                  '<stop offset="1" stop-color="#3a5a8a"/>',
              scene='<circle cx="200" cy="80" r="14" fill="#c0a090"/>'
                    '<path d="M200 94 q-30 20 -34 80 l68 0 q-4 -60 '
                    '-34 -80z" fill="#2a3648"/>'
                    '<path d="M170 110 l-50 -30 M230 110 l50 -30" '
                    'stroke="#4a5a6a" stroke-width="6"/>'
                    '<path d="M120 80 l-20 -20 M280 80 l20 -20" '
                    'stroke="#7fd4ff" stroke-width="3" opacity=".8"/>'
                    '<path d="M0 205 H400 V225 H0 Z" fill="#101828"/>')),
    ],
    'death-note': [
        ('dn_note', 'death note with apple',
         dict(grad='<stop offset="0" stop-color="#141018"/>'
                  '<stop offset="1" stop-color="#3a2a44"/>',
              scene='<rect x="140" y="60" width="120" height="140" '
                    'rx="6" fill="#0a0a0e"/>'
                    '<rect x="152" y="72" width="96" height="116" '
                    'rx="3" fill="#1a1a22"/>'
                    '<circle cx="250" cy="70" r="14" fill="#c0392b"/>'
                    '<path d="M250 56 q10 -8 18 -2" stroke="#2a7a3a" '
                    'stroke-width="4" fill="none"/>'
                    '<path d="M160 100 h80 M160 118 h80 M160 136 h60" '
                    'stroke="#4a4a5a" stroke-width="3"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#0c0a10"/>')),
        ('dn_deduction', 'two rivals at chessboard',
         dict(grad='<stop offset="0" stop-color="#1a1410"/>'
                  '<stop offset="1" stop-color="#4a3420"/>',
              scene='<rect x="100" y="140" width="200" height="16" '
                    'rx="4" fill="#5a3a1a"/>'
                    '<rect x="100" y="132" width="200" height="8" '
                    'rx="4" fill="#7a5230"/>'
                    '<circle cx="150" cy="120" r="18" fill="#c8b090"/>'
                    '<path d="M132 114 q18-14 36 0 l-4 10 h-28z" '
                    'fill="#2a2a30"/>'
                    '<circle cx="250" cy="120" r="18" fill="#c8b090"/>'
                    '<path d="M232 116 q18-10 36 2 l-4 8 h-28z" '
                    'fill="#4a4038"/>'
                    '<circle cx="200" cy="126" r="8" fill="#222"/>'
                    '<path d="M0 190 H400 V225 H0 Z" fill="#120d08"/>')),
    ],
    'demon-slayer': [
        ('ds_checkered', 'checkered haori and sword',
         dict(grad='<stop offset="0" stop-color="#0d1a2a"/>'
                  '<stop offset="1" stop-color="#2a4a6e"/>',
              scene='<rect x="0" y="150" width="400" height="75" '
                    'fill="#14202e"/>'
                    '<path d="M170 150 q-10-70 30-90 q40 20 30 90z" '
                    'fill="#1a1a1a"/>'
                    '<path d="M185 70 l15 20 15-20" stroke="#e8e8e8" '
                    'stroke-width="4" fill="none"/>'
                    '<rect x="195" y="60" width="10" height="60" '
                    'fill="#c9a24a" transform="rotate(20 200 90)"/>'
                    '<path d="M150 110 l-50 30 M250 110 l50 30" '
                    'stroke="#e8e8e8" stroke-width="6" '
                    'opacity=".7"/>')),
        ('ds_nezuko', 'girl with bamboo muzzle',
         dict(grad='<stop offset="0" stop-color="#2a0d16"/>'
                  '<stop offset="1" stop-color="#6e2438"/>',
              scene='<circle cx="200" cy="105" r="22" fill="#f2d7b0"/>'
                    '<path d="M178 88 q22-26 44 0 l-6 14 h-32z" '
                    'fill="#2a1a10"/>'
                    '<rect x="176" y="102" width="48" height="16" '
                    'rx="6" fill="#c9a24a"/>'
                    '<rect x="188" y="90" width="8" height="40" '
                    'fill="#a8814a"/>'
                    '<rect x="204" y="90" width="8" height="40" '
                    'fill="#a8814a"/>'
                    '<path d="M200 130 q-30 30 -26 80 l52 0 q4-50 '
                    '-26 -80z" fill="#3a2030"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#1c0810"/>')),
        ('ds_water', 'water breathing stance',
         dict(grad='<stop offset="0" stop-color="#0a2a3a"/>'
                  '<stop offset="1" stop-color="#1f6f8f"/>',
              scene='<path d="M0 160 Q200 120 400 160 V225 H0 Z" '
                    'fill="#0f4d63" opacity=".8"/>'
                    '<path d="M180 60 q20 40 10 100" stroke="#bfe8ff" '
                    'stroke-width="6" fill="none" opacity=".8"/>'
                    '<path d="M220 60 q-20 40 -10 100" stroke="#bfe8ff" '
                    'stroke-width="6" fill="none" opacity=".8"/>'
                    '<circle cx="200" cy="80" r="14" fill="#f2d7b0"/>'
                    '<path d="M200 94 q-20 30 -14 90 l28 0 q6-60 '
                    '-14 -90z" fill="#1a2838"/>'
                    '<path d="M0 200 H400 V225 H0 Z" fill="#081e28"/>')),
    ],
}

# Остальные fixture-ready работы (для которых нужны свои SVG):
# каждая запись FIXTURES ключ = work_id, список (asset_suffix,
# desc, body). Тела выше — для 8 «флагманских» работ.
# Дополнительные работы получают fixtures через GENERIC ниже.

GENERIC_MOTIFS = {
    'moon': ('<circle cx="300" cy="55" r="26" fill="#f4e9c9"/>'
             '<circle cx="290" cy="48" r="5" fill="#d8c9a0"/>'
             '<circle cx="312" cy="62" r="4" fill="#d8c9a0"/>'),
    'star': ('<path d="M320 40 l6 14 14 2 -10 10 2 14 -12 -7 '
             '-12 7 2 -14 -10 -10 14 -2z" fill="#ffd24a"/>'),
    'sword': ('<path d="M60 200 L180 60" stroke="#cfd8e0" '
              'stroke-width="8" stroke-linecap="round"/>'
              '<path d="M170 70 l30 -10 -10 30z" fill="#8a97a5"/>'
              '<rect x="150" y="80" width="30" height="8" '
              'fill="#c9a24a" transform="rotate(-45 165 84)"/>'),
    'mask': ('<ellipse cx="320" cy="80" rx="26" ry="34" '
             'fill="#e8e0d0"/>'
             '<circle cx="310" cy="72" r="5" fill="#111"/>'
             '<circle cx="330" cy="72" r="5" fill="#111"/>'
             '<path d="M308 92 q12 8 24 0" stroke="#111" '
             'stroke-width="3" fill="none"/>'),
    'book': ('<rect x="290" y="70" width="60" height="80" '
             'rx="4" fill="#7a2a2a"/>'
             '<rect x="298" y="78" width="44" height="64" '
             'fill="#f4e9c9"/>'
             '<path d="M306 90 h28 M306 102 h28 M306 114 h20" '
             'stroke="#7a2a2a" stroke-width="3"/>'),
    'ball': ('<circle cx="320" cy="80" r="30" fill="#f2d7b0"/>'
             '<path d="M292 62 q28-20 56 0" stroke="#8a5a2a" '
             'stroke-width="4" fill="none"/>'
             '<path d="M292 98 q28 20 56 0" stroke="#8a5a2a" '
             'stroke-width="4" fill="none"/>'),
}

FIXTURE_GRADS = [
    ('#0d1a2a', '#2a4a6e'), ('#1a1030', '#4a2a78'),
    ('#0d2438', '#1f6f8f'), ('#241016', '#6e2430'),
    ('#0e2a52', '#3a6ea8'), ('#2a0d16', '#6e2438'),
]


def fixture_svg(index: int, motifs: list[str],
                figures: list[str]) -> str:
    """Собрать простую оригинальную сцену-фикстуру.

    index — порядковый номер (выбор градиента/мотивов),
    motifs — ключи из GENERIC_MOTIFS, figures — готовые
    SVG-фрагменты силуэтов."""
    g = FIXTURE_GRADS[index % len(FIXTURE_GRADS)]
    scene_parts = [
        f'<rect x="0" y="180" width="400" height="45" '
        f'fill="#0a0a12" opacity=".85"/>']
    scene_parts += [GENERIC_MOTIFS[m] for m in motifs]
    scene_parts += figures
    return _svg(dict(
        grad=f'<stop offset="0" stop-color="{g[0]}"/>'
             f'<stop offset="1" stop-color="{g[1]}"/>',
        scene=''.join(scene_parts)))


def fixture_png(index: int) -> bytes:
    """Оригинальная PNG-иллюстрация-фикстура (НЕ кадр аниме).

    Простейшая детерминированная сцена: градиентное небо,
    полоса земли, светило, силуэт фигурки и один из
    мотивов. Цвета/мотив выбираются по index — каждая
    фикстура уникальна, но это заглушка для проверки
    media-пайплайна, а не аниме-графика.
    """
    from PIL import Image, ImageDraw
    w, h = 400, 225
    g = FIXTURE_GRADS[index % len(FIXTURE_GRADS)]
    c0 = tuple(int(g[0][i:i + 2], 16) for i in (1, 3, 5))
    c1 = tuple(int(g[1][i:i + 2], 16) for i in (1, 3, 5))
    img = Image.new('RGB', (w, h))
    px = img.load()
    for y in range(h):
        t = y / (h - 1)
        row = tuple(int(c0[k] + (c1[k] - c0[k]) * t)
                    for k in range(3))
        for x in range(w):
            px[x, y] = row
    d = ImageDraw.Draw(img)
    d.rectangle([0, 178, w, h], fill=(10, 10, 18))
    # Позиции слегка варьируются по индексу — каждая
    # фикстура визуально различима.
    dx = (index % 5) * 12 - 24
    dy = (index // 5 % 3) * 8 - 8
    d.ellipse([292 + dx, 28 + dy, 356 + dx, 92 + dy],
              fill=(238, 208, 138))
    d.ellipse([184 - dx // 2, 118 + dy, 216 - dx // 2,
               152 + dy], fill=(14, 14, 24))
    d.polygon([(172 - dx // 2, 150 + dy), (228 - dx // 2,
               150 + dy), (240 - dx // 2, 216),
               (160 - dx // 2, 216)], fill=(14, 14, 24))
    # Мотив рисуется на overlay и сдвигается — дополнительная
    # вариация между фикстурами.
    overlay = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    motif = index % 4
    if motif == 0:      # звезда
        od.polygon([(56, 58), (63, 78), (84, 80), (68, 93),
                    (75, 112), (56, 101), (37, 112), (44, 93),
                    (28, 80), (49, 78)], fill=(228, 218, 188,
                                                 255))
    elif motif == 1:    # меч
        od.line([(78, 142), (138, 62)], fill=(198, 200, 212,
                                              255), width=6)
        od.line([(138, 62), (150, 40)], fill=(232, 232, 242,
                                              255), width=3)
        od.rectangle([128, 138, 158, 150],
                     fill=(120, 84, 40, 255))
    elif motif == 2:    # луна с «кратером»
        od.ellipse([56, 38, 112, 94], fill=(216, 210, 196, 255))
        od.ellipse([78, 56, 96, 74], fill=(196, 190, 176, 255))
    else:               # книга/свиток
        od.rectangle([58, 88, 132, 152], fill=(88, 38, 40, 255))
        od.rectangle([64, 94, 126, 146],
                     fill=(238, 228, 198, 255))
    ox = (index % 4) * 10 - 15
    oy = (index // 4 % 3) * 7 - 7
    img.paste(overlay, (ox, oy), overlay)
    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def main() -> int:
    CONTENT_DIR.mkdir(parents=True, exist_ok=True)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)

    entries = []
    manifest_assets = []
    media_files: dict[str, bytes] = {}
    fixture_idx = 0
    # KZ content reset: fixtures из пула убраны — реальные
    # licensed-кадры отсутствуют, поэтому все записи
    # pending_license и enabled=false (fail-closed).
    fixture_works = set()
    motif_cycle = [
        ['moon', 'star'], ['sword', 'mask'], ['ball', 'book'],
        ['moon', 'sword'], ['star', 'book'], ['mask', 'ball'],
    ]
    figure_cycle = [
        '<circle cx="200" cy="140" r="18" fill="#111"/>'
        '<path d="M200 158 q-26 20 -22 62 l44 0 q4-42 -22-62z" '
        'fill="#14141c"/>',
        '<circle cx="170" cy="140" r="14" fill="#111"/>'
        '<circle cx="230" cy="140" r="14" fill="#111"/>'
        '<path d="M170 154 q-20 30 -16 66 l32 0 q4-36 -16-66z" '
        'fill="#14141c"/>'
        '<path d="M170 154 q60 10 60 66 l-60 0 q0-40 '
        '-30 -56z M230 154 q-60 10 -60 66 l60 0 q0-40 '
        '30 -56z" fill="#101018"/>',
    ]

    total = 0
    works_count = 0
    media_ready = 0
    media_pending = 0
    for (slug, answer, aliases, cat, fmt, year, diff, nframes,
         shots, refs, expl) in WORKS:
        works_count += 1
        accepted = list(dict.fromkeys([answer] + aliases))
        for fi in range(nframes):
            total += 1
            eid = af.stable_id(slug, fi)
            shot = shots[fi] if fi < len(shots) else shots[-1]
            is_fixture = slug in fixture_works
            media_status = af.MEDIA_FIXTURE if is_fixture \
                else af.MEDIA_PENDING
            asset = None
            media_ref = {'frame': f'af_pending_{slug}_{fi}'}
            if is_fixture:
                # SVG-фикстура: уникальная сцена из шаблона +
                # индексные вариации.
                aid = f'af_art_{slug}_{fi}'
                custom = FIXTURES.get(slug)
                if custom and fi < len(custom):
                    _, _, body = custom[fi]
                    svg = _svg(body)
                else:
                    svg = fixture_svg(
                        fixture_idx,
                        motif_cycle[fixture_idx % len(motif_cycle)],
                        [figure_cycle[
                            (fixture_idx + fi) % len(figure_cycle)]])
                fixture_idx += 1
                (ASSETS_DIR / f'{aid}.svg').write_text(
                    svg, encoding='utf-8')
                digest = hashlib.sha256(
                    svg.encode('utf-8')).hexdigest()
                manifest_assets.append({
                    'asset_id': aid,
                    'file': f'{aid}.svg',
                    'kind': 'fixture_svg',
                    'status': 'ready',
                    'mime': 'image/svg+xml',
                    'license': 'project-original',
                    'attribution': 'r!z3 events — self-made '
                                    'vector illustration '
                                    '(NOT an anime frame)',
                    'checksum_sha256': digest,
                    'work_id': slug,
                    'frame_index': fi,
                })
                asset = {'asset_id': aid, 'kind': 'fixture_svg'}
                media_files[aid] = fixture_png(fixture_idx)
                media_ref = {'frame': aid}
                media_ready += 1
            else:
                media_pending += 1
            entries.append({
                'id': eid,
                'work_id': slug,
                'answer': answer,
                'accepted': accepted,
                'scene': ('Кадр из аниме · '
                          + {'tv': 'сериал', 'movie': 'фильм',
                             'ova_ona': 'OVA/ONA'}[fmt]
                          + f' · {year}'),
                'shot': shot,
                'year': year,
                'format': fmt,
                'difficulty': diff,
                'category': cat,
                'source_refs': refs,
                'explanation': expl,
                # В production-пул попадают ТОЛЬКО записи с
                # licensed_frame: fixture_ready — тестовые
                # иллюстрации, не кадры аниме → enabled=false;
                # pending_license → enabled=false + битый
                # media-ref (двойной fail-closed).
                'enabled': media_status == af.MEDIA_LICENSED,
                'media_status': media_status,
                'asset': asset,
                # Контракт media pipeline: fixture → реальный
                # asset_id; pending → несуществующий id
                # (fail-closed: запись исключается при prepare).
                'media': media_ref,
            })

    catalog = {
        'schema_version': 1,
        'content_version': 'anime_frame-kz-2026-12-01.1',
        'locale': 'ru',
        'game': 'anime_frame',
        'media_policy': 'fail_closed_pending',
        'entries': entries,
    }
    # Манифест пишем ДО валидации: validate_catalog сверяет
    # asset_id записей с уже существующим манифестом.
    manifest = {
        'schema_version': 1,
        'manifest_version': 'anime_frame-assets-kz-2026-12-01.1',
        'note': ('Fixture SVGs are original self-made vector '
                 'illustrations for pipeline testing — they are '
                 'NOT anime frames and carry no anime copyright. '
                 'Licensed real frames are tracked as '
                 'media_status=pending_license until a rights '
                 'manifest is approved.'),
        'assets': manifest_assets,
    }
    (CONTENT_DIR / 'anime_frame_assets.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8')

    errors = af.validate_catalog(catalog)
    if errors:
        print('CATALOG INVALID:')
        for e in errors[:30]:
            print(' -', e)
        return 1
    if total != 30:
        print(f'WARNING: entries={total} (target 30 KZ), '
              f'works={works_count}')
    playable = af.playable_entries(entries)
    print(f'works={works_count} entries={total} '
          f'ready={len(playable)} pending={media_pending}')

    out = CONTENT_DIR / 'anime_frame.json'
    out.write_text(json.dumps(catalog, ensure_ascii=False,
                              indent=2) + '\n', encoding='utf-8')

    # Контрактный media-манифест (EVENT_EXTENSION_CONTRACT §6):
    # PNG-фикстуры с opaque-именами <sha256[:16]>.png и
    # rights{source,license}. Pending-записи ссылаются на
    # несуществующие asset_id → fail-closed при prepare.
    # Content reset: старые fixture-артефакты (PNG/SVG)
    # не переносим в новый пул — удаляем сгенерированные
    # файлы, не входящие в новый manifest.
    for _f in MEDIA_DIR.glob('*.png'):
        _f.unlink()
    for _f in ASSETS_DIR.glob('*.svg'):
        _f.unlink()

    if media_files:
        built = event_media.build_manifest(
            'anime_frame', media_files,
            {aid: {'mime': 'image/png',
                   'source': 'licensed frame pipeline '
                             '(scripts/build_anime_frame_catalog.py)',
                   'license': 'see rights manifest',
                   'owner': 'r!z3 events'}
             for aid in media_files})
        for fname, blob in built['files'].items():
            (MEDIA_DIR / fname).write_bytes(blob)
        (MEDIA_DIR / 'manifest.json').write_text(
            json.dumps(built['manifest'], ensure_ascii=False,
                       indent=2) + '\n', encoding='utf-8')
    else:
        # Нет licensed-ассетов → манифест не ships: контракт
        # требует non-empty assets, а отсутствие манифеста —
        # честный fail-closed (resolve всегда None).
        _mf = MEDIA_DIR / 'manifest.json'
        if _mf.exists():
            _mf.unlink()
        print('no licensed assets — media manifest omitted')

    print(f'wrote {out}')
    print(f'wrote {CONTENT_DIR / "anime_frame_assets.json"} '
          f'({len(manifest_assets)} assets)')
    if media_files:
        print(f'wrote {MEDIA_DIR / "manifest.json"} '
              f'({len(media_files)} png fixtures)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
