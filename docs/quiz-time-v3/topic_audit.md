# Quiz Time V3 — per-topic classification audit

Classifier: `qt3-taxonomy/2` · Questions: 11549 · unclassified: 3697

## Definitions

- **raw** — классифицированные вопросы с топиком в `topics[]`;
- **playable** — `admission.playable == true`;
- **unique_playable** — playable после global fingerprint dedup;
- **imported** — `question.status == 'active'`;
- **available** — playable ∧ unique ∧ imported (30-day history и reservations применяются runtime поверх этого множества).

## Per-topic counts (sorted by available)

| Topic | Raw | Playable | Unique | Imported | Available |
|---|---:|---:|---:|---:|---:|
| Игровые знания (`game_trivia`) | 1089 | 742 | 668 | 907 | 668 |
| Угадай фильм (`movie_guess`) | 855 | 567 | 512 | 724 | 512 |
| Угадай песню (`song_guess`) | 639 | 292 | 279 | 581 | 279 |
| Угадай персонажа (`anime_character`) | 546 | 273 | 268 | 445 | 268 |
| Угадай песню (`kpop_song`) | 620 | 273 | 262 | 564 | 262 |
| Угадай мультфильм (`cartoon_guess`) | 400 | 254 | 224 | 353 | 224 |
| Угадай персонажа (`movie_character`) | 429 | 234 | 224 | 341 | 224 |
| Угадай аниме по кадру (`anime_frame`) | 367 | 213 | 204 | 301 | 204 |
| Угадай дораму по сюжету (`dorama_plot`) | 320 | 235 | 202 | 273 | 202 |
| Угадай игру по кадру (`game_frame`) | 333 | 205 | 196 | 277 | 196 |
| Угадай дораму по кадру (`dorama_frame`) | 331 | 204 | 195 | 275 | 195 |
| Саундтреки дорам (`dorama_soundtrack`) | 450 | 188 | 178 | 391 | 178 |
| Бренды (`brands`) | 264 | 187 | 168 | 221 | 168 |
| Игровые персонажи (`game_characters`) | 338 | 168 | 163 | 258 | 163 |
| Угадай мем (`meme_guess`) | 325 | 166 | 162 | 266 | 162 |
| Флаги (`flags`) | 249 | 182 | 146 | 198 | 146 |
| Знаменитости (`kz_celebrities`) | 217 | 148 | 139 | 195 | 139 |
| Города (`kz_cities`) | 229 | 132 | 132 | 196 | 132 |
| Игровые предметы (`game_items`) | 160 | 112 | 109 | 149 | 109 |
| Загадки (`riddles`) | 140 | 99 | 98 | 116 | 98 |
| Угадай исполнителя (`artist_guess`) | 163 | 97 | 94 | 145 | 94 |
| Саундтреки (`movie_soundtrack`) | 185 | 100 | 92 | 163 | 92 |
| Угадай актёра (`dorama_actor`) | 138 | 95 | 90 | 120 | 90 |
| Фильмы по цитатам (`movie_quotes`) | 128 | 90 | 85 | 113 | 85 |
| Угадай мем по звуку (`meme_sound`) | 157 | 86 | 81 | 142 | 81 |
| Продолжи текст песни (`lyrics_continue`) | 161 | 79 | 76 | 141 | 76 |
| Блогеры и стримеры (`bloggers`) | 110 | 82 | 75 | 94 | 75 |
| Логика (`logic`) | 101 | 75 | 75 | 85 | 75 |
| Интересные факты (`facts`) | 158 | 75 | 75 | 114 | 75 |
| Угадай опенинг (`anime_op`) | 253 | 72 | 71 | 210 | 71 |
| Персонажи дорам (`dorama_characters`) | 129 | 63 | 63 | 106 | 63 |
| Игровые звуки (`game_sounds`) | 140 | 67 | 60 | 123 | 60 |
| Угадай клип (`kpop_mv`) | 164 | 62 | 58 | 127 | 58 |
| Продолжи мем (`meme_continue`) | 129 | 47 | 44 | 105 | 44 |
| Музыка (`kz_music`) | 78 | 42 | 42 | 69 | 42 |
| Популярные хиты (`hits`) | 60 | 40 | 33 | 57 | 33 |
| Культура (`kz_culture`) | 45 | 34 | 33 | 41 | 33 |
| Угадай игру по иконке (`mobile_icon`) | 34 | 23 | 23 | 31 | 23 |
| Другие мобильные игры (`mobile_other`) | 28 | 24 | 23 | 24 | 23 |
| Способности персонажей (`anime_abilities`) | 33 | 22 | 22 | 25 | 22 |
| Фонк и рэп (`phonk_rap`) | 52 | 19 | 19 | 49 | 19 |
| Угадай айдола (`kpop_idol`) | 17 | 9 | 9 | 13 | 9 |
| Казахстанские мемы (`kz_memes`) | 11 | 9 | 9 | 10 | 9 |
| TikTok (`tiktok`) | 11 | 6 | 6 | 10 | 6 |
| Free Fire (`freefire`) | 6 | 3 | 3 | 5 | 3 |
| Угадай манхву (`manhwa`) | 1 | 0 | 0 | 0 | 0 |
| PUBG Mobile (`pubgmobile`) | 1 | 0 | 0 | 0 | 0 |
| Угадай группу (`kpop_group`) | 2 | 0 | 0 | 0 | 0 |
| Фандомы (`kpop_fandom`) | 1 | 0 | 0 | 1 | 0 |

## Priority topics — findings

- **Mobile / Free Fire / Brawl Stars / PUBG Mobile**: каталог review-bundles почти не содержит мобильного контента — один pack `sib20431` «Мобильные приложения» (23 icon-вопроса). Free Fire: 3 playable после расширения needles (гарена/алок/хроно/ширу). Brawl Stars: 0 — прежние 52 были false positives от needle `бо`/`колли`; реального контента нет. PUBG Mobile: 0 playable. **Вывод: mobile vote topics технически работают, но пул ограничен ~46 вопросми; требуется импорт мобильных паков через review pipeline.**

- **Dorama**: здоровый пул — plot 202, frame 195, soundtrack 178, actor 90, characters 63 available. Расширение = больше kdrama-паков в каталоге.

- **K-pop**: song 262, mv 58, fandom/idol/group ~0-9. Прежние 21 fandom — false positives от needle `фан` (фантастика/фанера), убран. Group/idol topics почти пусты — контент-пробел, не needle-пробел.

- **Memes**: guess 162, sound 81, continue 44 — средний пул, достаточно для голосования.

## Pack-tag audit

2 094 классификации имеют `source=pack_tag` — все на уровне КАТЕГОРИИ (`primary_topic=None`): pack needles не назначают листовой топик без corroboration theme/text сигналом, поэтому vote-Topics не загрязняются pack-tag-шумом. Category-level присвоение (movies 218, anime 329, memes 459, music 402, games 175, general 511) — приемлемо: вопрос остаётся видимым в Review Center, но не eligible для тематического голосования.

## Needle fixes в qt3-taxonomy/2

- удалены FP-иглы: `brawlstars:'бо'` (бо→бог/босс), `колли`, `' dynamically'`; `kpop_fandom:'фан'` (фантастика); битые `standоff`/`ка Casual`;
- `mobile_icon` theme/text: +«мобильные/мобильное приложени», «mobile app» — icon-вопросы мобильных паков маршрутизируются в format-топик (12→23 playable);
- `freefire`: +гарена/garena/хроно/chrono/shirou/капелla/ff max (0→3 playable — контент почти отсутствует);
- `mobile_other`: +block strike, lords mobile, honor of kings, 8 ball pool.

## Content expansion (локально)

Реальное расширение dorama/K-pop/mobile требует НОВЫХ .siq паков через существующий review→import pipeline — классификатор не может создать вопросы. Приоритет для owner'а: kdrama packs, k-pop packs, mobile-games packs (Free Fire, Brawl Stars, PUBG Mobile). До импорта vote-mode корректно обходит тонкие топики: `_eligible_options` предлагает только топики с ≥block_size eligible вопросами.
