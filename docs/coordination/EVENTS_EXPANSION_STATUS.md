# Spontaneous Events Expansion — central status

Coordinator: Devin Session 24. This file is the single progress registry;
GitHub branches/pull refs are the source of truth for published work.

## Foundation

- branch: `feat/events-expansion-foundation`
- HEAD: `1573723027cbb69def2479a82aff30b00a133adb`
- approved SHA: `1573723027cbb69def2479a82aff30b00a133adb`
- contract files ready on branch: `True`
- approved: `True`

Foundation contract files expected: `docs/EVENT_EXTENSION_CONTRACT.md`, `services/event_types/spec.py`, `services/event_types/registry.py`.

## Status counts

| status | count |
|---|---:|
| NOT_STARTED | 0 |
| IN_PROGRESS | 5 |
| WAITING_FOUNDATION | 0 |
| REVIEW | 0 |
| NEEDS_FIX | 14 |
| READY | 0 |
| INTEGRATED | 4 |
| VERIFIED | 0 |

## Event registry

| Agent | game_id | Event | Branch | PR / HEAD | Mechanics | Content | Foundation | Tests | Audit | Defects | Status |
|---:|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `anime_frame` | Угадай аниме по кадру | `feat/event-anime-frame` | published / `913539b8` | ready | ready (150) | partial | present | content=pending,runtime=pending | committed files outside contract: content/events/anime_frame_assets.json, docs/ANIME_FRAME.md, services/anime_frame.py, tests/test_anime_frame.py, tests/test_event_types_foundation.py, assets/events/anime_frame/af_art_attack-on-titan_0.svg, assets/events/anime_frame/af_art_attack-on-titan_1.svg, assets/events/anime_frame/af_art_attack-on-titan_2.svg | **INTEGRATED** |
| 2 | `movie_frame` | Угадай фильм по кадру | `feat/event-movie-frame` | published / `400aeea4` | ready | ready (160) | partial | present | content=pending,runtime=pending | committed files outside contract: tests/test_event_content_api.py, tests/test_event_types_foundation.py, tools/audit_movie_frame_assets.py, tools/build_movie_frame_catalog.py, tools/build_movie_frame_gallery.py, tools/convert_movie_frame_contract.py, tools/make_audit_sheets.py, tools/movie_frame_gallery.html | **INTEGRATED** |
| 3 | `cartoon_frame` | Угадай мультфильм по кадру | `feat/event-cartoon-frame` | - / `56cb664e` | missing | ready (120) | partial | missing | content=pending,runtime=pending | committed files outside contract: docs/EVENT_CARTOON_FRAME.md, services/cartoon_frame.py, tests/test_cartoon_frame.py, tools/build_cartoon_frame_catalog.py; missing services/event_types/cartoon_frame.py; missing media manifest under content/events/media/cartoon_frame; missing tests/test_event_cartoon_frame*.py | **NEEDS_FIX** |
| 4 | `plot_guess` | Угадай по сюжету | `feat/event-plot-guess` | - / `abe1509c` | missing | missing | partial | missing | content=pending,runtime=pending | missing services/event_types/plot_guess.py; missing content/events/plot_guess.json; missing tests/test_event_plot_guess*.py | **IN_PROGRESS** |
| 5 | `character_guess` | Угадай персонажа | `feat/event-character-guess` | - / `e918fd8f` | missing | ready (250) | partial | missing | content=pending,runtime=pending | committed files outside contract: docs/CHARACTER_GUESS_SOURCES.md, services/character_guess.py, tests/test_character_guess.py, tools/build_character_guess_catalog.py; missing services/event_types/character_guess.py; missing media manifest under content/events/media/character_guess; missing tests/test_event_character_guess*.py | **NEEDS_FIX** |
| 6 | `emoji_quiz` | Emoji Quiz | `feat/event-emoji-quiz` | - / `2986cb4a` | missing | ready (250) | partial | missing | content=pending,runtime=pending | committed files outside contract: services/emoji_quiz.py, tests/test_emoji_quiz.py, tools/build_emoji_quiz_catalog.py; missing services/event_types/emoji_quiz.py; missing tests/test_event_emoji_quiz*.py | **NEEDS_FIX** |
| 7 | `flag_quiz` | Угадай страну по флагу | `feat/event-flag-quiz` | - / `75bc7ff6` | ready | ready (195) | partial | present | content=pending,runtime=pending | committed files outside contract: tests/test_event_content_api.py | **INTEGRATED** |
| 8 | `geo_guess` | GeoGuess — угадай город или страну | `feat/event-geo-guess` | - / `abe1509c` | missing | ready (150) | partial | missing | content=pending,runtime=pending | uncommitted files outside contract: content/events/geo_guess.media_manifest.json, services/geo_guess.py, tests/test_geo_guess.py; missing services/event_types/geo_guess.py; missing media manifest under content/events/media/geo_guess; missing tests/test_event_geo_guess*.py | **IN_PROGRESS** |
| 9 | `outline_quiz` | Угадай страну по контуру | `feat/event-outline-quiz` | - / `abe1509c` | missing | ready (187) | partial | missing | content=pending,runtime=pending | uncommitted files outside contract: content/events/outline_quiz_assets/oq_0001.png, content/events/outline_quiz_assets/oq_0002.png, content/events/outline_quiz_assets/oq_0003.png, content/events/outline_quiz_assets/oq_0004.png, content/events/outline_quiz_assets/oq_0005.png, content/events/outline_quiz_assets/oq_0006.png, content/events/outline_quiz_assets/oq_0007.png, content/events/outline_quiz_assets/oq_0008.png; missing services/event_types/outline_quiz.py; missing media manifest under content/events/media/outline_quiz; missing tests/test_event_outline_quiz*.py | **IN_PROGRESS** |
| 10 | `freefire_quiz` | Free Fire Quiz | `feat/event-freefire-quiz` | - / `105232ad` | partial | ready (416) | partial | present | content=pending,runtime=pending | committed files outside contract: services/freefire_quiz.py; uncommitted files outside contract: services/plot_guess.py, %TEMP%files.txt, .devin_sessions/00_foundation.txt, .devin_sessions/01_anime_frame.txt, .devin_sessions/02_movie_frame.txt, .devin_sessions/03_cartoon_frame.txt, .devin_sessions/04_plot_guess.txt, .devin_sessions/05_character_guess.txt; missing services/event_types/freefire_quiz.py | **NEEDS_FIX** |
| 11 | `game_guess` | Угадай видеоигру | `feat/event-game-guess` | - / `abe1509c` | missing | missing | partial | missing | content=pending,runtime=pending | missing services/event_types/game_guess.py; missing content/events/game_guess.json; missing media manifest under content/events/media/game_guess; missing tests/test_event_game_guess*.py | **IN_PROGRESS** |
| 12 | `logo_quiz` | Угадай логотип | `feat/event-logo-quiz` | - / `26d37d4b` | missing | ready (175) | partial | missing | content=pending,runtime=pending | committed files outside contract: services/logo_quiz.py, tests/test_logo_quiz.py, tools/logo_quiz_build/build.py, tools/logo_quiz_build/cm_meta.json, tools/logo_quiz_build/entries.py, tools/logo_quiz_build/si_data.json, assets/events/logo_quiz/lg_01488f110bef.png, assets/events/logo_quiz/lg_01728eadec3c.png; missing services/event_types/logo_quiz.py; missing media manifest under content/events/media/logo_quiz; missing tests/test_event_logo_quiz*.py | **NEEDS_FIX** |
| 13 | `pattern_quiz` | Закономерность | `feat/event-pattern-quiz` | published / `4e622232` | missing | missing | partial | missing | content=pending,runtime=pending | committed files outside contract: services/pattern_quiz.py, tests/test_pattern_quiz.py; missing services/event_types/pattern_quiz.py; missing tests/test_event_pattern_quiz*.py | **NEEDS_FIX** |
| 14 | `odd_one_out` | Лишний элемент | `feat/event-odd-one-out` | published / `48711a49` | missing | ready (238) | partial | missing | content=pending,runtime=pending | committed files outside contract: docs/ODD_ONE_OUT_EVENT.md, services/odd_one_out.py, tests/test_odd_one_out.py, tools/build_odd_one_out_catalog.py; missing services/event_types/odd_one_out.py; missing tests/test_event_odd_one_out*.py | **NEEDS_FIX** |
| 15 | `true_false` | Правда или ложь | `feat/event-true-false` | published / `af60742c` | missing | ready (250) | partial | missing | content=pending,runtime=pending | committed files outside contract: services/true_false.py, tests/test_true_false.py; missing services/event_types/true_false.py; missing tests/test_event_true_false*.py | **NEEDS_FIX** |
| 16 | `memory_quiz` | Память | `feat/event-memory-quiz` | published / `c7d7a077` | missing | missing | partial | missing | content=pending,runtime=pending | payout must be blocked unless conceal_status == done; hidden-symbol count must be dynamic, not fixed; attempt_shaped is too broad for the activity gate; slowmode label must be Russian-localized, not Kazakh 'Баяу режим' (+7) | **NEEDS_FIX** |
| 17 | `association_quiz` | Ассоциации | `feat/event-association-quiz` | published / `abbf4413` | missing | ready (300) | partial | missing | content=pending,runtime=pending | committed files outside contract: services/association_quiz.py, tests/test_association_quiz.py, scripts/build_association_quiz.py; missing services/event_types/association_quiz.py; missing tests/test_event_association_quiz*.py | **NEEDS_FIX** |
| 18 | `missing_letters` | Пропущенные буквы | `feat/event-missing-letters` | - / `6ab451db` | ready | ready (920) | partial | present | content=pending,runtime=pending | requires foundation contract files (services/event_types/spec.py, registry.py); local tests fail with ImportError until foundation is merged | **INTEGRATED** |
| 19 | `speed_typing` | Скоростная печать | `feat/event-speed-typing` | published / `b0b06be8` | missing | ready (336) | partial | missing | content=pending,runtime=pending | committed files outside contract: docs/EVENT_SPEED_TYPING.md, services/speed_typing.py, tests/test_speed_typing.py; missing services/event_types/speed_typing.py; missing tests/test_event_speed_typing*.py | **NEEDS_FIX** |
| 20 | `word_chain` | Цепочка слов | `feat/event-word-chain` | - / `83edbc33` | missing | missing | partial | missing | content=pending,runtime=pending | committed files outside contract: content/events/word_chain_ru.SOURCES.md, content/events/word_chain_ru.json, services/word_chain.py, services/word_chain_ui.py, tests/test_word_chain.py, tools/build_word_chain_catalog.py; missing services/event_types/word_chain.py; missing content/events/word_chain.json; missing tests/test_event_word_chain*.py | **NEEDS_FIX** |
| 21 | `translation_quiz` | Переводчик | `feat/event-translation-quiz` | - / `abe1509c` | missing | missing | partial | missing | content=pending,runtime=pending | uncommitted files outside contract: services/translation_quiz.py; missing services/event_types/translation_quiz.py; missing content/events/translation_quiz.json; missing tests/test_event_translation_quiz*.py | **IN_PROGRESS** |
| 22 | `riddle_quiz` | Загадки | `feat/event-riddle-quiz` | - / `a7c472bd` | partial | ready (250) | partial | present | content=pending,runtime=pending | committed files outside contract: services/riddle_quiz.py; missing services/event_types/riddle_quiz.py | **NEEDS_FIX** |
| 23 | `closest_guess` | Ближе всех | `feat/event-closest-guess` | published / `e7d97cc3` | partial | ready (348) | partial | present | content=pending,runtime=pending | committed files outside contract: services/closest_guess.py; missing services/event_types/closest_guess.py | **NEEDS_FIX** |

## Defect log

### 1 · `anime_frame` — Угадай аниме по кадру

- committed files outside contract: content/events/anime_frame_assets.json, docs/ANIME_FRAME.md, services/anime_frame.py, tests/test_anime_frame.py, tests/test_event_types_foundation.py, assets/events/anime_frame/af_art_attack-on-titan_0.svg, assets/events/anime_frame/af_art_attack-on-titan_1.svg, assets/events/anime_frame/af_art_attack-on-titan_2.svg

### 2 · `movie_frame` — Угадай фильм по кадру

- committed files outside contract: tests/test_event_content_api.py, tests/test_event_types_foundation.py, tools/audit_movie_frame_assets.py, tools/build_movie_frame_catalog.py, tools/build_movie_frame_gallery.py, tools/convert_movie_frame_contract.py, tools/make_audit_sheets.py, tools/movie_frame_gallery.html

### 3 · `cartoon_frame` — Угадай мультфильм по кадру

- committed files outside contract: docs/EVENT_CARTOON_FRAME.md, services/cartoon_frame.py, tests/test_cartoon_frame.py, tools/build_cartoon_frame_catalog.py
- missing services/event_types/cartoon_frame.py
- missing media manifest under content/events/media/cartoon_frame
- missing tests/test_event_cartoon_frame*.py

### 4 · `plot_guess` — Угадай по сюжету

- missing services/event_types/plot_guess.py
- missing content/events/plot_guess.json
- missing tests/test_event_plot_guess*.py

### 5 · `character_guess` — Угадай персонажа

- committed files outside contract: docs/CHARACTER_GUESS_SOURCES.md, services/character_guess.py, tests/test_character_guess.py, tools/build_character_guess_catalog.py
- missing services/event_types/character_guess.py
- missing media manifest under content/events/media/character_guess
- missing tests/test_event_character_guess*.py

### 6 · `emoji_quiz` — Emoji Quiz

- committed files outside contract: services/emoji_quiz.py, tests/test_emoji_quiz.py, tools/build_emoji_quiz_catalog.py
- missing services/event_types/emoji_quiz.py
- missing tests/test_event_emoji_quiz*.py

### 7 · `flag_quiz` — Угадай страну по флагу

- committed files outside contract: tests/test_event_content_api.py

### 8 · `geo_guess` — GeoGuess — угадай город или страну

- uncommitted files outside contract: content/events/geo_guess.media_manifest.json, services/geo_guess.py, tests/test_geo_guess.py
- missing services/event_types/geo_guess.py
- missing media manifest under content/events/media/geo_guess
- missing tests/test_event_geo_guess*.py

### 9 · `outline_quiz` — Угадай страну по контуру

- uncommitted files outside contract: content/events/outline_quiz_assets/oq_0001.png, content/events/outline_quiz_assets/oq_0002.png, content/events/outline_quiz_assets/oq_0003.png, content/events/outline_quiz_assets/oq_0004.png, content/events/outline_quiz_assets/oq_0005.png, content/events/outline_quiz_assets/oq_0006.png, content/events/outline_quiz_assets/oq_0007.png, content/events/outline_quiz_assets/oq_0008.png
- missing services/event_types/outline_quiz.py
- missing media manifest under content/events/media/outline_quiz
- missing tests/test_event_outline_quiz*.py

### 10 · `freefire_quiz` — Free Fire Quiz

- committed files outside contract: services/freefire_quiz.py
- uncommitted files outside contract: services/plot_guess.py, %TEMP%files.txt, .devin_sessions/00_foundation.txt, .devin_sessions/01_anime_frame.txt, .devin_sessions/02_movie_frame.txt, .devin_sessions/03_cartoon_frame.txt, .devin_sessions/04_plot_guess.txt, .devin_sessions/05_character_guess.txt
- missing services/event_types/freefire_quiz.py

### 11 · `game_guess` — Угадай видеоигру

- missing services/event_types/game_guess.py
- missing content/events/game_guess.json
- missing media manifest under content/events/media/game_guess
- missing tests/test_event_game_guess*.py

### 12 · `logo_quiz` — Угадай логотип

- committed files outside contract: services/logo_quiz.py, tests/test_logo_quiz.py, tools/logo_quiz_build/build.py, tools/logo_quiz_build/cm_meta.json, tools/logo_quiz_build/entries.py, tools/logo_quiz_build/si_data.json, assets/events/logo_quiz/lg_01488f110bef.png, assets/events/logo_quiz/lg_01728eadec3c.png
- missing services/event_types/logo_quiz.py
- missing media manifest under content/events/media/logo_quiz
- missing tests/test_event_logo_quiz*.py

### 13 · `pattern_quiz` — Закономерность

- committed files outside contract: services/pattern_quiz.py, tests/test_pattern_quiz.py
- missing services/event_types/pattern_quiz.py
- missing tests/test_event_pattern_quiz*.py

### 14 · `odd_one_out` — Лишний элемент

- committed files outside contract: docs/ODD_ONE_OUT_EVENT.md, services/odd_one_out.py, tests/test_odd_one_out.py, tools/build_odd_one_out_catalog.py
- missing services/event_types/odd_one_out.py
- missing tests/test_event_odd_one_out*.py

### 15 · `true_false` — Правда или ложь

- committed files outside contract: services/true_false.py, tests/test_true_false.py
- missing services/event_types/true_false.py
- missing tests/test_event_true_false*.py

### 16 · `memory_quiz` — Память

- payout must be blocked unless conceal_status == done
- hidden-symbol count must be dynamic, not fixed
- attempt_shaped is too broad for the activity gate
- slowmode label must be Russian-localized, not Kazakh 'Баяу режим'
- must verify actual answer-reveal time, not only configured timestamps
- phase recovery must be proven on real PostgreSQL, not only pure functions
- conceal-edit races/failures need engine-level handling
- default style weights must be 80% alnum / 20% emoji (currently 60/40)
- committed files outside contract: docs/MEMORY_QUIZ_INTEGRATION.md, services/memory_quiz.py, tests/test_memory_quiz.py
- missing services/event_types/memory_quiz.py
- missing tests/test_event_memory_quiz*.py

### 17 · `association_quiz` — Ассоциации

- committed files outside contract: services/association_quiz.py, tests/test_association_quiz.py, scripts/build_association_quiz.py
- missing services/event_types/association_quiz.py
- missing tests/test_event_association_quiz*.py

### 18 · `missing_letters` — Пропущенные буквы

- requires foundation contract files (services/event_types/spec.py, registry.py); local tests fail with ImportError until foundation is merged

### 19 · `speed_typing` — Скоростная печать

- committed files outside contract: docs/EVENT_SPEED_TYPING.md, services/speed_typing.py, tests/test_speed_typing.py
- missing services/event_types/speed_typing.py
- missing tests/test_event_speed_typing*.py

### 20 · `word_chain` — Цепочка слов

- committed files outside contract: content/events/word_chain_ru.SOURCES.md, content/events/word_chain_ru.json, services/word_chain.py, services/word_chain_ui.py, tests/test_word_chain.py, tools/build_word_chain_catalog.py
- missing services/event_types/word_chain.py
- missing content/events/word_chain.json
- missing tests/test_event_word_chain*.py

### 21 · `translation_quiz` — Переводчик

- uncommitted files outside contract: services/translation_quiz.py
- missing services/event_types/translation_quiz.py
- missing content/events/translation_quiz.json
- missing tests/test_event_translation_quiz*.py

### 22 · `riddle_quiz` — Загадки

- committed files outside contract: services/riddle_quiz.py
- missing services/event_types/riddle_quiz.py

### 23 · `closest_guess` — Ближе всех

- committed files outside contract: services/closest_guess.py
- missing services/event_types/closest_guess.py

## Remote snapshot

```json
{
  "heads": {
    "feat/event-anime-frame": {
      "id": "anime_frame",
      "sha": "913539b83d13f178a402d12a12eb7aa31d6e403a",
      "pr": null
    },
    "feat/event-movie-frame": {
      "id": "movie_frame",
      "sha": "400aeea47ed700a08bbc69c5cc5af88698fe803a",
      "pr": null
    },
    "feat/event-pattern-quiz": {
      "id": "pattern_quiz",
      "sha": "4e622232ede8519940341f312feaad3c3abb3685",
      "pr": null
    },
    "feat/event-odd-one-out": {
      "id": "odd_one_out",
      "sha": "48711a49f500040c80bedcc3250a4838fbf24b06",
      "pr": null
    },
    "feat/event-true-false": {
      "id": "true_false",
      "sha": "af60742c3187ff1f1414ae5157fdd2fd8e93fce6",
      "pr": null
    },
    "feat/event-memory-quiz": {
      "id": "memory_quiz",
      "sha": "c7d7a07760a008c969bd8dc7bb03f8b1f5331f18",
      "pr": null
    },
    "feat/event-association-quiz": {
      "id": "association_quiz",
      "sha": "abbf4413906688f440d7dc9c1027b6bd7c21736e",
      "pr": null
    },
    "feat/event-speed-typing": {
      "id": "speed_typing",
      "sha": "b0b06be810378342fd33dda5e99cf47563bc7d5a",
      "pr": null
    },
    "feat/event-closest-guess": {
      "id": "closest_guess",
      "sha": "e7d97cc38208728084ef03cea9f23cfa60261aa4",
      "pr": null
    },
    "integration/events-expansion": {
      "id": "integration",
      "sha": "cda95e37ae66e5f4c0c928c032adbdad4931ad39",
      "pr": null
    },
    "coordination/events-expansion": {
      "id": "coordination",
      "sha": "abfb6bde072d9bed9aaf929a4417d61981da1eca",
      "pr": null
    },
    "feat/events-expansion-foundation": {
      "id": "foundation",
      "sha": "1573723027cbb69def2479a82aff30b00a133adb",
      "pr": null
    }
  },
  "pull_refs": {
    "1": "f6539ebd76328c0f958b7b0a304cbb7f04229422",
    "2": "29529d28c054166e9d2ff5068ad344e50a03c16b",
    "3": "42d4dee1f51b27c3a6d67e2a5b48d47b1653b3a9",
    "4": "b26cdd83d3c2c83cdfbe06ce18bc211f9edab8f5",
    "5": "5f199880404cf8c677aaba29c548fa5679a8d401",
    "6": "c3d5df3047bb54ec5e4c2245614b6db413d72045",
    "7": "dd76d84f0908d99b6ed400d3e0d9b2fdebdedec9",
    "8": "72ff49120e534cf59d92bf94acc20f11437222ba",
    "9": "2540fb6677c4d86344d3f6ee1c79eff77e9170b0",
    "10": "2841a0b2bb4912cde88eb2335a6f0fbf3917c66b",
    "11": "1ff2f1014618f85482f5e43f4abbd2ef779b0f90",
    "12": "abe1509c92fbcec0a3097a42637c22647266b616",
    "13": "f036eab8f084264cc418c52aaf8ff479d836728d",
    "14": "480b458e551ece292a43bf954fd810ab5e97d219",
    "15": "438565b7c84ff9a8518483e59b551d90300280fc",
    "16": "8ad94b287d71d0ec5d929bf675f1afcbd2d9758f",
    "17": "32f6cf3b4a09e6b1508e0a4bbb0972cfde069293",
    "18": "4168131206ebd7c9bd2262ee4a6bc23400899e1b",
    "19": "7c48a41285cfbdb88c2a9d9063eaaca1412b6cc3",
    "20": "c3d4d5a7b21d254b81570059df5616daa6cc04fd",
    "21": "00cab8b99e72cdb6c27425f0085b676e9896e751",
    "22": "ee9a9587e672ea460f1de126d2d75a7df6077824",
    "23": "f78e4e78b1969753cb17d71ef7cbd51c4d322b9b",
    "24": "a78fc518db97b8191da88f81857fce17fe3a3d81",
    "25": "390a4ee2266902400b2903e090b33f3c7502859b",
    "26": "66bdc33f6b041f788be114c2db514fdc2234c2df",
    "27": "f249438fbfc2143df987daf0814d5146d8edd870",
    "28": "e6483ae83af546afa3b35a5f77942eb3464f68dc",
    "29": "8e68b75dc6b8cdb395f182734712e2471eaa830b",
    "30": "c71a07de62370129b5a9c5d08e5e63e39f59e713",
    "31": "20975f65a6a53fcc35703dac5f2f8c01e4c459a1",
    "32": "898080aba0b80b792545be56dbb998e4eb67edd2",
    "33": "49dea5efc89fed70b15c8f9a0a4b9a6f0c04a691",
    "34": "57c825c65ffd707d04a8044e217e21810f322ca6",
    "35": "fd538176f3ef0f02890ce48238aaa3ffa4883db4",
    "36": "5a9f6000bce5baa29b3fd4ae455dfe98f9dffb9f",
    "37": "77c288299b3ff3e241c5731529c58a559c8dd23e",
    "38": "a32fb6a4dfe2f0b3a4a6673bee6cfb7e6d02e26a",
    "39": "3db34c5f8fe1d956d2983bca13b7da1ab7aa83ca",
    "40": "e6a4f342f67ef08199324a1b8ef3ef305595f27b",
    "41": "5307cec25ef3c992c2f899027b0f1701ba168a10",
    "42": "a82d319b868a3042dc1a0da1e576e064990c87d4",
    "43": "f31fbc5853dc7982a245d2dc6739d1d4bb13979e",
    "44": "e3395f4f6b0fab1fa903712c451a7b9831afea0c",
    "45": "e3395f4f6b0fab1fa903712c451a7b9831afea0c",
    "46": "240c7127e8dc16ac18899a589b118b493fdbc598",
    "47": "9e99a5e391c34e3a1a68fa996fee32d34c904ed9",
    "48": "526d6be4dcb637c8b00dffd2241401be608aad2f",
    "49": "a4c7c2b4c38365b0eacd7fdb51d772c3dd0c7a04",
    "50": "ca6e66076c70e68d6d94515e694030f84bdad977",
    "51": "ac58775aeccecb5b014a8dc38afb73f0a24e09c3",
    "52": "93a56ee22ff18868ee172094b87126b0f2b98f98",
    "53": "79ce43dfe8eaf5c831cd29a20907b0e21ab79fd4",
    "54": "731116950bcab9e179240a2219826dc829ff52ea",
    "55": "4b8389246a536972008dd8633cc713f0e3eb6a55",
    "56": "eb5a522d0ca9355743a94a5916efb27141c186af",
    "57": "e4e0a53208d556a37ea5d891831e40f9b00a7708",
    "58": "7a1fdebee8b15098968b13f94faeb066e319e466",
    "59": "6aa21d030f25c89035dc14b2368ad12947fa6126",
    "60": "bc79e6976deb1d9b91a0d52c89e381839cc84d51",
    "61": "13ee7da525635aada9cd01d5e2288f9ddd656eb2",
    "62": "3b50191a0ce5667480ba1c32cd39fcb8a238fc6b",
    "63": "9a3724b004af87cdca9286c9d22a6e7abebe8540",
    "64": "333222f87f293302aa2234ba332b57dddbdddd31",
    "65": "3f28357cf7ddddf3a758c0f33f887eb41181eed9",
    "66": "e5de4d8d5cd4476027744c55cad2348983274c2e",
    "67": "8151599b73d1d53f43b97b2f9dca6846d7a093a2",
    "68": "e33334c2790acec7d056bf90eafde08e3912b381",
    "69": "931042876de6f5dcbf68e48f31b2b7bacbd6891a",
    "70": "05c3f01c49dbe3a5fc0adcde5ad0e58a8fe8605c",
    "71": "d153b4f57d53fc30afe5644456fe02fc649752c6",
    "72": "559d1f9bf2d55c0485ddf9dd0541c15219d33c13",
    "73": "42849c8b8fbc57905874048c0707fea9580b5f16",
    "74": "e25aec47eee2f1c31af76c25fb62f5c38c6743e3"
  },
  "note": "PR numbers inferred from refs/pull/*/head when head SHA matches a published branch."
}
```

## Merge gate (unchanged)

- approved immutable Foundation SHA from agent 00
- 12 legacy IDs + 5 legacy disabled types unchanged
- 23 new IDs unique, disabled by default until rollout
- no shared-file changes inside game PRs
- content audit PASS and runtime audit PASS on exact PR HEAD
- real PostgreSQL tests and green CI on integration HEAD
- isolated staging Discord smoke; no production deploy/payments
