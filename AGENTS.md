# AGENTS.md — правила работы агентов в tournament-draft-bot

## Обязательные правила резервных копий (production volume)

Core-volume Railway (`/app/data`, quota 500 MB) — все агенты,
создающие бэкапы (deploy, hotfix, ручные снапшоты), ОБЯЗАНЫ:

1. **Лимит комплектов:** на volume хранится не более **2 последних
   полных комплектов** резервных копий (PG-снапшот + DATA_DIR
   вместе считаются одним комплектом на точку во времени).
2. **Без вложенности:** существующие бэкапы и архивы
   (`backups/` и любой `BACKUP_DIR` внутри DATA_DIR,
   `*.tar.gz`, `*.tgz`, `*.tar`, `*.zip`, `*.json.gz`,
   `*.sql`, `*.dump`) НИКОГДА не включаются в новый архив.
   Архив внутри архива — главный источник переполнения
   volume (инцидент 30.11.2026: 82%). Рабочие `*.json`
   НЕ являются бэкапами и исключаться не должны.
3. **Pre-flight (fail-closed):** перед созданием бэкапа
   проверить свободное место (`df -Pm /app/data`); оценка =
   размер DATA_DIR × 1.5 + 150 MB. Если `df` не вернул
   корректное значение — бэкап ОТМЕНЯЕТСЯ. Не хватает места —
   сначала ротация, потом бэкап.
4. **Ротация — только вручную и в правильном порядке:**
   - новый бэкап создан и проверен (MANIFEST/sha256, `tar -tzf`);
   - удаляемый набор ВЫГРУЖЕН за пределы Railway
     (`railway ssh -- tar -czf - ... > local.tar.gz` или
     `railway volume files download`) и проверен локально;
   - только потом `rm` на volume. Автоудаление из скриптов
     запрещено.
5. **Не удалять рабочие файлы:** `tournaments.json`,
   `br_tournaments.json`, `tournament_archive.json`,
   `room_data.json`, `player_inventory.json`, статистика,
   cooldowns, OCR-модели — не трогать никогда.
6. **Проверка целостности обязательна:** каждый удаляемый
   архив должен быть проверен (`tar -tzf`, sha256 по
   MANIFEST.json) и подтверждённо присутствовать в локальной
   выгрузке до удаления с volume.

`scripts/backup_data.sh` реализует пп. 2–4 (pre-flight места
с fail-closed валидацией df, exclude всех форматов бэкапов и
альтернативных `BACKUP_DIR` внутри DATA_DIR, отчёт о кандидатах
на ротацию по всем форматам без автоудаления).
Ad-hoc бэкапы других агентов подчиняются тем же правилам.

## Полезное

- Чтение prod-логов: `railway logs --service core`
- Prod PG (read-only): `railway ssh --service core -- python -` + asyncpg
- Снапшот PG: `scripts/pg_snapshot.py` (JSONL + MANIFEST sha256)
- Тесты: `python -m pytest tests/` (pgserver-тесты требуют
  `pip install pgserver`)
