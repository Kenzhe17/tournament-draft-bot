"""Изоляция тестов от реальных файлов данных (data/).

DATA_DIR читается config.py и storage-модулями при импорте —
conftest загружается pytest'ом до тестовых модулей, поэтому
переменная окружения выставляется достаточно рано. Реальные
JSON-хранилища (br_tournaments.json, br_room_pending.json и т.п.)
в тестах не используются.
"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault(
    "DATA_DIR", tempfile.mkdtemp(prefix="tournament-draft-bot-tests-"))
