# Asset Requirements — r!z3 (Session 18)

Финальный набор графических материалов для информационной системы.
До готовности ассетов все компоненты работают на fallback'ах
(gradient-фон баннера, аватар вместо welcome-thumbnail, существующие
баннеры `assets/info/*.png`).

**Правила:**
- Не использовать случайные внешние изображения как постоянные
  production assets.
- Все ассеты — через общий визуальный контракт (Soft Dark Social
  palette, `utils/design/colors.py`).
- Формат: PNG (баннеры) / WebP допустим для thumbnail'ов.
- Не добавлять графику в обход `docs/design/DESIGN_SYSTEM.md`.

## Обязательные ассеты

| # | Asset | Назначение | Размер | Safe area | Fallback |
|---|-------|-----------|--------|-----------|----------|
| 1 | **Server banner** (community) | `guild.edit(banner=...)`, daily auto | 960×540 min, лучше 1024×512; Discord баннер 16:9 | Текст «r!z3 / more than a game» слева от центра; правые 30% — фон/декор | `_fallback_background()` — тёмный gradient + glow-пятна |
| 2 | **Аватар r!z3** | Server icon, профильные карточки, welcome author | 512×512 (source), отдача 128/256 | Логотип целиком в центральном 80% | — |
| 3 | **Welcome thumbnail** | Маленький anime thumbnail справа в welcome-карточке (`assets/social/welcome_thumb.png`) | ~128–256 px, WEBP/PNG | Вся композиция — thumbnail маленький, без текста | Аватар нового участника; без thumbnail карточка работает |
| 4 | **Marriage thumbnail** | Карточки `/marry`, proposal | ~256 px | — | Текстовая карточка без медиа |
| 5 | **Birthday thumbnail** | Поздравления дней рождения | ~256 px | — | Текстовая карточка |

## Существующие ассеты (уже в репо)

- `assets/info/*.png` — 8 баннеров разделов инфо-центра
  (info, pravila, reputatsiya, turniry, osnovnoe, mekhaniki,
  nagrady, faq).
- `assets/social/*.png` — marriage, birthdays, reputation и др.
- `assets_ds_server/server_banner/community_bg.png` —
  заменяемый фон community-баннера (сгенерирован synthetic,
  будет заменён финальным art'ом).
- `assets_ds_server/server_banner/template_clean.png` —
  template классического баннера «участник дня».

## Технические заметки

- Community-баннер: canvas 1672×941 (`services/banner/community.py`),
  фон подменяется через `background=` / env `BANNER_COMMUNITY_BG` /
  `DEFAULT_BG_PATH`. Кэш фона ключуется по пути+mtime.
- Content-hash no-op: `community_content_hash()` учитывает
  member_count/online_count/фон — замена asset'а инвалидирует кэш
  автоматически.
- Emoji: все иконки — через `rz_em()`/`emoji_component()` (104 ключа),
  unicode-fallback'и допустимы, custom emoji не обязательны.
