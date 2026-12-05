"""Quiz Time V2 — Smart Answers (P0: contract + shadow compile).

Implements the L0–L2 layers of docs/quiz-time-v2/smart-answers/:
immutable AcceptedAnswerSet artifacts compiled at prepare time and
persisted per (revision, question, compiler fingerprint). P0 is
SHADOW-ONLY: AutoMod and the Answer Engine keep consuming
``AnswerSpec``; nothing here changes live scoring, admission or
revision status.
"""
