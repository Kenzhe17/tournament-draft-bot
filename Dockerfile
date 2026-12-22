# syntax=docker/dockerfile:1
#
# r!z3 MINIMUM — минимальный образ Discord-бота.
# Полная Community Cards + Presence версия — в архивной ветке
# archive/community-cards-presence-2026-12-17.

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/app/data
RUN mkdir -p /app/data

COPY requirements.txt ./
COPY presence/requirements.txt ./presence/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r presence/requirements.txt

COPY bot.py bot_minimal.py bot_core.py config.py deploy.sha ./
COPY cogs/ cogs/
COPY ai_chat/ ai_chat/
COPY services/ services/
COPY models/ models/
COPY storage/ storage/
COPY utils/ utils/
COPY views/ views/
COPY content/ content/
COPY presence/ presence/
COPY assets/ assets/
COPY assets_ds_server/ assets_ds_server/

RUN python -c "import bot_minimal"

EXPOSE 8080

CMD ["python", "bot.py"]
