"""Vendorierte Engine aus gary23w/f-ck_data_brokers (MIT).

Nur die reinen Funktionen und Konstanten werden genutzt — NICHT fdb's
eigener State-Store (state.json). BrokerShields SQLite bleibt die einzige
Datenquelle. Einzelheiten: VENDORED.txt.
"""

from .fuck_data_brokers import (  # noqa: F401
    ANSWERS,
    BROKER_ASK,
    DEADLINE_DAYS,
    ID_WALL,
    LAW_NAME,
    LAW_TEXT,
    MEANING,
    NOTICE_DAYS,
    REGULATOR,
    SILENCE_DAYS,
    answer_letter,
    classify,
    final_notice,
    first_letter,
    form_url,
    reminder_letter,
)

__all__ = [
    "ANSWERS",
    "BROKER_ASK",
    "DEADLINE_DAYS",
    "ID_WALL",
    "LAW_NAME",
    "LAW_TEXT",
    "MEANING",
    "NOTICE_DAYS",
    "REGULATOR",
    "SILENCE_DAYS",
    "answer_letter",
    "classify",
    "final_notice",
    "first_letter",
    "form_url",
    "reminder_letter",
]
