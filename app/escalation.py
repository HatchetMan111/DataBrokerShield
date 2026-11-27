"""Eskalationsleiter (Phase 4 des Merge-Plans).

fdb's chase-Logik, zeitgesteuert gegen SQLite und die Wiedervorlage-Mechanik:

  Stufe 0 → 1  Frist verstrichen (30/45 Tage je nach Recht)  → Mahnung (Entwurf)
  Stufe 1 → 2  14 Tage nach Mahnung nichts geschehen         → Final Notice
  Stufe 2 → 3  7 Tage nach Final Notice nichts geschehen     → Aufsichtsbehörde

Regel: Nie eskalieren, solange ein unversandter Entwurf im Ausgang liegt
(out_body leer ist Voraussetzung) — sonst wird doppelt geschrieben.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from . import engine as fdb
from .database import SessionLocal
from .fdb_common import law_key, to_fdb_broker, to_fdb_profile, to_fdb_request
from .models import Broker, Profile, RequestStatus, TakedownRequest, utcnow


def _naive_utc(dt) -> "datetime | None":
    """SQLite liefert Datetimes ohne Zeitzone zurück — für Vergleiche auf
    naive UTC normalisieren (gespeichert wird überall aware UTC)."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def regulator_route(tr: TakedownRequest) -> str:
    regulator, how = fdb.REGULATOR[law_key(tr)]
    if not regulator:
        return "Kein Gesetz stützt diese Anfrage — es gibt niemanden, der Beschwerden nimmt."
    return f"Beschwerde bei {regulator}: {how}"


def run_escalations(db) -> list[dict]:
    """Fährt eine Stufe der Eskalationsleiter für alle fälligen Anfragen.
    Liefert die ausgeführten Aktionen für Dashboard/Terminal zurück."""
    now = utcnow().replace(tzinfo=None)
    actions: list[dict] = []
    rows = (
        db.execute(
            select(TakedownRequest)
            .where(TakedownRequest.status.in_([RequestStatus.sent, RequestStatus.chased, RequestStatus.final_notice]))
            .order_by(TakedownRequest.updated_at)
        )
        .scalars()
        .all()
    )
    for tr in rows:
        if tr.out_body:
            continue  # unversandter Entwurf liegt an — nichts automatisieren
        broker = db.get(Broker, tr.broker_id)
        profile = db.get(Profile, tr.profile_id)
        if broker is None or profile is None:
            continue

        if tr.escalation_stage == 0:
            # Frist verstrichen? Nur bei abgeschickter Anfrage.
            sent = _naive_utc(tr.sent_at)
            if sent is None:
                continue
            deadline = sent + timedelta(days=fdb.DEADLINE_DAYS.get(law_key(tr), 30))
            if now < deadline:
                continue
            tr.out_subject, tr.out_body = fdb.reminder_letter(
                to_fdb_profile(profile), to_fdb_broker(broker), law_key(tr), to_fdb_request(tr)
            )
            tr.escalation_stage = 1
            tr.status = RequestStatus.chased
            tr.next_check_at = utcnow() + timedelta(days=fdb.SILENCE_DAYS)
            from .engine_adapter import append_history

            append_history(tr, "Frist verstrichen — Mahnung vorbereitet.")
            actions.append(
                {"id": tr.id, "broker": broker.name, "action": "Mahnung vorbereitet", "subject": tr.out_subject}
            )

        elif tr.escalation_stage == 1:
            check = _naive_utc(tr.next_check_at)
            if check is None or now < check:
                continue
            tr.out_subject, tr.out_body = fdb.final_notice(
                to_fdb_profile(profile), to_fdb_broker(broker), law_key(tr), to_fdb_request(tr)
            )
            tr.escalation_stage = 2
            tr.status = RequestStatus.final_notice
            tr.next_check_at = utcnow() + timedelta(days=fdb.NOTICE_DAYS)
            from .engine_adapter import append_history

            append_history(tr, f"Final Notice vorbereitet — {fdb.NOTICE_DAYS} Tage Frist.")
            actions.append(
                {"id": tr.id, "broker": broker.name, "action": "Final Notice vorbereitet", "subject": tr.out_subject}
            )

        elif tr.escalation_stage == 2:
            check = _naive_utc(tr.next_check_at)
            if check is None or now < check:
                continue
            tr.escalation_stage = 3
            tr.status = RequestStatus.regulator
            tr.response_note = regulator_route(tr)
            tr.next_check_at = None
            from .engine_adapter import append_history

            append_history(tr, f"Eskalation abgeschlossen: {tr.response_note}")
            actions.append(
                {"id": tr.id, "broker": broker.name, "action": "Aufsichtsbehörde", "subject": ""}
            )

    if actions:
        db.commit()
    return actions
