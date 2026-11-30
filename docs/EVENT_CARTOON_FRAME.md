# cartoon_frame — «Угадай мультфильм по кадру» (Session 03)

Статус: **автономный модуль готов, интеграция отложена до
Foundation SHA** (handoff агента 00 на момент работы отсутствовал;
shared engine не изменялся).

## Состав

- `services/cartoon_frame.py` — offline-логика: валидатор
  каталога, нормализация ответов, `make_config`/`correct`/
  `public_task`/`active_text`/`final_text`, чистый
  `evaluate_answer` и `outcome_for_winner` (формат совместим с
  `compute_outcome`: winners/reason/payout/detail).
- `content/events/cartoon_frame.json` — bundled-каталог:
  **120 заданий, 60 произведений** (2 кадра на произведение),
  86 фильмов / 34 сериала, техники 2d/3d/stop_motion/other,
  страны US/GB/FR/DK/RU. Сгенерирован
  `tools/build_cartoon_frame_catalog.py` (детерминированные id).
- `tests/test_cartoon_frame.py` — 18 unit-тестов.

## Механика

30 с, чат-ответы без лимита попыток, первый правильный
побеждает, slowmode 5 c (штатный механизм адаптера).
`kind` (фильм/сериал) виден в публичном задании; ответ —
произведение, не герой.

## Блокер: медиа-ассеты

Ни один кадр не имеет подтверждённых прав → все 120 записей
`enabled=false`, `asset.status='pending'`. Валидатор запрещает
`enabled=true` без `asset.status='cleared'` + license/
source_url/attribution/checksum_sha256. Пока cleared-ассетов
нет, тип должен оставаться выключенным (`disabled_types`) —
пустой enabled-пул → исключение из выбора без кулдауна/приза.

План активации: куратор подбирает кадры с подходящей лицензией
(своя графика / CC / public domain / разрешение правообладателя),
регистрирует asset (opaque `asset_id`, MIME/размер/checksum,
без EXIF/водяных знаков с ответом), проставляет provenance и
`enabled=true` для записей, прошедших ревью.

## Известные ограничения / заметки для интегратора

- Проверка «не-аниме» выполнена редакционно
  (`anime_excluded=true` — обязательное поле валидатора).
- Гранулярность: ответ — конкретное произведение; для серий
  это цикл/сериал, для фильмов — фильм (продолжения и ремейки —
  разные произведения, напр. «Шрек» и «Шрек 2»).
- Потенциальная близость к `movie_frame` (агент 02): Pixar/
  DreamWorks/Disney отнесены сюда как не-аниме анимация;
  согласовать границу с интегратором, чтобы не дублировать типы.
- `evaluate_answer` — чистая функция для будущего Event Rush:
  вход {config, text} → {correct, normalized}; для Rush
  first-correct применим напрямую (30 с, один победитель).
- Интеграция требует решения foundation: регистрация типа в
  GAME_DEFS/каталоге, чат-диспетчер (аналог history_kz),
  настройки `content_cartoon_frame_*`, media-attachment
  карточки через согласованный asset-store.
- PG-тесты/CI не прогонялись — нет БД и нет интеграции;
  unit-сьют зелёный (`pytest tests/test_cartoon_frame.py`).
