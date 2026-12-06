# syntax=docker/dockerfile:1
#
# Образ для трёх ролей (выбор через SERVICE_ROLE):
#   bot      (default) — python bot.py
#   panel             — uvicorn control_center.main:app :8080
#                       (API + собранная React-панель panel/dist)
#   presence           — uvicorn presence/app/main:app :8080
#                       (облачный сервис Discord Rich Presence)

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

COPY requirements.txt ./
COPY control_center/requirements.txt ./control_center/requirements.txt
COPY presence/requirements.txt ./presence/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r control_center/requirements.txt -r presence/requirements.txt

COPY bot.py config.py ./
COPY cogs/ cogs/
COPY games/ games/
COPY services/ services/
COPY models/ models/
COPY storage/ storage/
COPY utils/ utils/
COPY views/ views/
COPY ultimatum/ ultimatum/
COPY control_center/ control_center/
COPY assets/ assets/
COPY assets_ds_server/ assets_ds_server/
COPY content/ content/
COPY presence/ presence/
COPY --from=panel-build /panel/dist panel/dist

RUN python -c "from games.blackjack import start_blackjack"

EXPOSE 8080

# SERVICE_ROLE=panel → Control Center; presence → Presence API; иначе — Discord-бот.
CMD ["sh", "-c", "if [ \"$SERVICE_ROLE\" = \"panel\" ]; then exec uvicorn control_center.main:app --host 0.0.0.0 --port ${PORT:-8080}; elif [ \"$SERVICE_ROLE\" = \"presence\" ]; then cd /app/presence && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}; else exec python bot.py; fi"]
