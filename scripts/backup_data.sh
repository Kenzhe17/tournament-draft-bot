#!/bin/sh
# Резервная копия постоянных хранилищ бота (DATA_DIR + опционально Postgres).
# Запускать внутри контейнера/на хосте production ДО деплоя.
#
#   sh scripts/backup_data.sh
#
# Бэкап пишется НЕ в /tmp (эфемерно): по умолчанию в
#   ${DATA_DIR}/backups/botdata-<timestamp>/  — внутри persistent volume,
#   либо в $BACKUP_DIR, если переменная задана.
#
# ВАЖНО про откат: НЕ восстанавливайте БД целиком из старого бэкапа —
# это уничтожит новые регистрации/результаты/транзакции. Восстанавливайте
# точечно: br_tournaments.json и нужные файлы DATA_DIR из data.tar.gz.
#
# Проверка volume на Railway: `railway volume list` — mount /app/data
# должен существовать; `df -P /app/data` в конце вывода покажет устройство.
#
# ПРАВИЛА БЕЗОПАСНОСТИ VOLUME (см. AGENTS.md):
#   - на volume не более BACKUP_KEEP_SET (по умолчанию 2) последних
#     полных комплектов резервных копий;
#   - существующие бэкапы/архивы (backups/, любой BACKUP_DIR внутри
#     DATA_DIR, *.tar.gz, *.tgz, *.tar, *.zip, *.json.gz, *.sql,
#     *.dump) НИКОГДА не попадают в новый архив и не пакуются
#     рекурсивно;
#   - перед созданием бэкапа проверяется свободное место;
#   - ротация (удаление старых наборов) — ТОЛЬКО вручную и только
#     после выгрузки набора за пределы Railway и проверки
#     целостности; скрипт лишь печатает кандидатов на ротацию;
#   - рабочие файлы (JSON, данные турниров, статистика, OCR)
#     автоматически не удаляются никогда.
set -e

TS=$(date +%Y%m%d-%H%M%S)
BACKUP_ROOT="${BACKUP_DIR:-${DATA_DIR:-.}/backups}"
OUT="$BACKUP_ROOT/botdata-$TS"
BACKUP_KEEP_SET="${BACKUP_KEEP_SET:-2}"

# --- Pre-flight: свободное место ---
# Оценка: занято DATA_DIR ×1.5 + запас 150 МБ. На Railway volume
# 500 МБ — без проверки бэкап может переполнить диск и уронить бота.
if [ -n "$DATA_DIR" ] && [ -d "$DATA_DIR" ]; then
    NEED_MB=$(( $(du -sm "$DATA_DIR" 2>/dev/null | cut -f1) * 3 / 2 + 150 ))
    # fail-closed: df обязан вернуть корректное число MB.
    # Пустой/нечисловой вывод — НЕ пропускаем проверку.
    AVAIL_MB=$(df -Pm "$BACKUP_ROOT" 2>/dev/null | awk 'NR==2{print $4}')
    case "$AVAIL_MB" in
        ''|*[!0-9]*)
            echo "ОШИБКА: df не вернул корректное свободное место" \
                 "для $BACKUP_ROOT — бэкап отменён (fail-closed)." >&2
            exit 1 ;;
    esac
    if [ "$AVAIL_MB" -lt "$NEED_MB" ]; then
        echo "ОШИБКА: мало места для бэкапа: свободно ${AVAIL_MB}M," \
             "нужно ~${NEED_MB}M. Сначала выгрузите и удалите" \
             "старые бэкапы (см. AGENTS.md)." >&2
        exit 1
    fi
    echo "Pre-flight: свободно ${AVAIL_MB}M, оценка нужно ~${NEED_MB}M"
fi

mkdir -p "$OUT" || { echo "не удалось создать $OUT" >&2; exit 1; }

BACKED_UP=0

if [ -n "$DATA_DIR" ] && [ -d "$DATA_DIR" ]; then
    # BACKUP_ROOT внутри DATA_DIR под нестандартным именем
    # (BACKUP_DIR=...) тоже исключаем — бэкап не должен
    # паковать сам себя рекурсивно ни под каким именем.
    BK_EXCLUDES=""
    case "$BACKUP_ROOT" in
        "$DATA_DIR"/*) BK_EXCLUDES="--exclude=./${BACKUP_ROOT#"$DATA_DIR"/}" ;;
    esac
    # --exclude: каталог backups, все форматы архивов и
    # дампов БД (*.json.gz, *.sql, *.dump) внутри DATA_DIR не
    # должны попадать в архив (иначе tar рекурсивно пакует
    # сам себя и старые бэкапы — так volume вырос до 82%).
    # Исключаются ТОЛЬКО резервные форматы — рабочие JSON
    # (*.json) и данные турниров не затрагиваются.
    tar -czf "$OUT/data.tar.gz" -C "$DATA_DIR" \
        --exclude='./backups' --exclude='backups' \
        $BK_EXCLUDES \
        --exclude='./*.tar.gz' --exclude='./*.tgz' \
        --exclude='./*.tar' --exclude='./*.zip' \
        --exclude='./*.json.gz' --exclude='./*.sql' \
        --exclude='./*.dump' \
        --exclude='*.tar.gz' --exclude='*.tgz' \
        --exclude='*.tar' --exclude='*.zip' \
        --exclude='*.json.gz' --exclude='*.sql' \
        --exclude='*.dump' . \
        || { echo "ОШИБКА: tar не смог архивировать $DATA_DIR" >&2; exit 1; }
    # целостность архива
    tar -tzf "$OUT/data.tar.gz" >/dev/null 2>&1 \
        || { echo "ОШИБКА: архив data.tar.gz не читается" >&2; exit 1; }
    BACKED_UP=1
    echo "DATA_DIR ($DATA_DIR) -> $OUT/data.tar.gz"
fi

if [ -n "$DATABASE_URL" ]; then
    if command -v pg_dump >/dev/null 2>&1; then
        pg_dump "$DATABASE_URL" > "$OUT/db.sql" \
            || { echo "ОШИБКА: pg_dump завершился с ошибкой" >&2; exit 1; }
        [ -s "$OUT/db.sql" ] \
            || { echo "ОШИБКА: db.sql пуст" >&2; exit 1; }
        BACKED_UP=1
        echo "Postgres -> $OUT/db.sql"
    else
        echo "ОШИБКА: DATABASE_URL задан, но pg_dump недоступен — " \
             "БД не забэкаплена. Установите клиент или сделайте дамп извне." >&2
        exit 1
    fi
fi

if [ "$BACKED_UP" -eq 0 ]; then
    echo "ОШИБКА: нечего бэкапить (нет DATA_DIR и DATABASE_URL)" >&2
    exit 1
fi

# Манифест: размер + SHA-256 каждого файла (sha256sum, fallback shasum)
(
    cd "$OUT" || exit 1
    : > MANIFEST.txt
    for f in *; do
        [ -f "$f" ] || continue
        # MANIFEST.txt не входит в собственные контрольные суммы
        [ "$f" = "MANIFEST.txt" ] && continue
        size=$(wc -c < "$f" | tr -d ' ')
        if command -v sha256sum >/dev/null 2>&1; then
            sha=$(sha256sum "$f" | cut -d' ' -f1)
        else
            sha=$(shasum -a 256 "$f" | cut -d' ' -f1)
        fi
        printf '%s  %s bytes  sha256:%s\n' "$f" "$size" "$sha" >> MANIFEST.txt
    done
)
echo "--- MANIFEST ---"
cat "$OUT/MANIFEST.txt"
echo "---------------"

# показать устройство каталога бэкапа — сверить с mount persistent volume
df -P "$OUT" | tail -1
echo "Backup dir: $OUT"

# --- Ротация: ТОЛЬКО отчёт, без автоудаления ---
# Правило (AGENTS.md): на volume не более $BACKUP_KEEP_SET последних
# полных комплектов. Удалять старые наборы можно ТОЛЬКО после:
#   1) проверки целостности НОВОГО бэкапа (MANIFEST.txt выше);
#   2) выгрузки удаляемого набора за пределы Railway
#      (railway ssh cat/tar → локальный файл, tar -tzf, sha256);
#   3) подтверждения, что рабочие файлы не затронуты.
# Все форматы бэкап-артефактов, которые считаются «комплектом»
# или его частью при ротации:
#   каталоги: botdata-*, predeploy-*, pg_* / pg-* (включая
#             pg_predeploy*) — любой каталог бэкапа внутри
#             BACKUP_ROOT;
#   файлы:    *.tar.gz *.tgz *.tar *.zip *.json.gz *.sql *.dump
#             непосредственно в BACKUP_ROOT (не рекурсивно —
#             внутри каталогов бэкапов уже учтены).
# Рабочие файлы DATA_DIR (без архивного расширения) сюда не
# попадают и удаляться не должны.
BK_ITEMS=$( {
    find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 \
        \( -name 'botdata-*' -o -name 'predeploy-*' -o -name 'pg_*' \
           -o -name 'pg-*' -o -name '*backup*' \) -type d -print \
        2>/dev/null
    find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type f \
        \( -name '*.tar.gz' -o -name '*.tgz' -o -name '*.tar' \
           -o -name '*.zip' -o -name '*.json.gz' -o -name '*.sql' \
           -o -name '*.dump' \) -print 2>/dev/null
} | sort -u )
BK_COUNT=$(printf '%s\n' "$BK_ITEMS" | grep -c . || true)
if [ "$BK_COUNT" -gt "$((BACKUP_KEEP_SET * 2))" ]; then
    echo "ВНИМАНИЕ: бэкап-артефактов $BK_COUNT > " \
         "$((BACKUP_KEEP_SET * 2)) (лимит комплектов × файлы)."
    echo "Полный список (от старых к новым; ротация — ТОЛЬКО вручную"
    echo "после выгрузки за пределы Railway и проверки MANIFEST):"
    printf '%s\n' "$BK_ITEMS" | sed 's/^/  /'
fi
