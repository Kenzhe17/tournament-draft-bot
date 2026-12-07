# syntax=docker/dockerfile:1
#
# Образ для двух ролей (выбор через SERVICE_ROLE):
#   bot   (default) — python bot.py
#   panel           — uvicorn control_center.main:app :8080
#                     (API + собранная React-панель panel/dist)

# --- Stage 1: React-сборка панели ---
FROM node:22-alpine AS panel-build
WORKDIR /panel
COPY panel/package.json panel/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY panel/ ./
RUN npm run build

# --- Stage 2: Python runtime ---
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data
RUN mkdir -p /app/data

# FFmpeg/FFprobe + codecs — обязательный multimedia-контур
# Quiz Time 2.0 (аудио/видео вопросы, image+audio->MP4 compose).
# Debian ffmpeg включает ffprobe, libx264, AAC, libmp3lame, libvorbis.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
COPY control_center/requirements.txt ./control_center/requirements.txt
COPY presence/requirements.txt ./presence/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r control_center/requirements.txt -r presence/requirements.txt

COPY bot.py config.py combined.py ./
COPY cogs/ cogs/
COPY games/ games/
COPY services/ services/
COPY models/ models/
COPY storage/ storage/
COPY utils/ utils/
COPY views/ views/
COPY ultimatum/ ultimatum/
COPY control_center/ control_center/
COPY presence/ presence/
COPY assets/ assets/
COPY docs/owner_server_layout_manifest.json docs/owner_server_layout_manifest.json
COPY assets_ds_server/ assets_ds_server/
COPY content/ content/
COPY scripts/ffmpeg_smoke.py scripts/ffmpeg_smoke.py
COPY scripts/quiz_time_v2_prepare_migrate.py scripts/quiz_time_v2_prepare_migrate.py
COPY --from=panel-build /panel/dist panel/dist

RUN python -c "from games.blackjack import start_blackjack"
RUN python -c "from services.owner_soft_install import manifest, validate_png; from services.owner_emoji_assets import desired_emojis, desired_role_menu_emojis; from pathlib import Path; a = desired_emojis() + desired_role_menu_emojis(); assert len(a) == 40 and len({e['name'] for e in a}) == 40; assert manifest()['guild_id']; [validate_png(Path(e['file']), max_bytes=256*1024) for e in a]"

RUN python -m services.owner_soft_rate_limit_smoke

EXPOSE 8080

# SERVICE_ROLE=panel    → Control Center (uvicorn :8080)
# SERVICE_ROLE=combined → supervisor: Discord-бот + Control Center
#                         как независимые дочерние процессы
# иначе (bot)           → Discord-бот.
CMD ["sh", "-c", "if [ \"$SERVICE_ROLE\" = \"panel\" ]; then exec uvicorn control_center.main:app --host 0.0.0.0 --port ${PORT:-8080}; elif [ \"$SERVICE_ROLE\" = \"combined\" ]; then exec python combined.py; else exec python bot.py; fi"]
