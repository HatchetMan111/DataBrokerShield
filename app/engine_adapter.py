"""Reply-Verarbeitung (Phase 3 des Merge-Plans).

Broker-Antworten werden mit der fdb-Klassifikation eingeordnet und zu
Statuswechseln + fertigen Antwort-Entwürfen im Ausgang (out_subject/out_body)
geführt. Eskalationslogik („twice refused → final notice") folgt fdb's
read_reply-Regel, aber gegen BrokerShields SQLite.
"""

from __future__ import annotations

import re
from datetime import timedelta

from . import engine as fdb
from .config import get_settings
from .fdb_common import law_key, to_fdb_broker, to_fdb_profile, to_fdb_request
from .models import Broker, Profile, RequestStatus, TakedownRequest, utcnow

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def append_history(tr: TakedownRequest, text: str) -> None:
    history = list(tr.history or [])
    history.append({"at": utcnow().isoformat(), "entry": text})
    tr.history = history


def _email_matches_domain(candidate: str, broker: Broker) -> bool:
    """fdb-Regel: nur eine Adresse auf der eigenen Domain des Brokers wird
    geglaubt; alles andere könnte jeder behaupten."""
    if not broker.email or "@" not in broker.email:
        return False
    own_domain = broker.email.rsplit("@", 1)[-1].lower()
    return candidate.split("@", 1)[-1].lower() == own_domain


def process_reply(
    db, tr: TakedownRequest, profile: Profile, broker: Broker, text: str
) -> dict:
    """Verarbeitet eine eingefügte Broker-Antwort und setzt Status + Entwurf."""
    if not str(text).strip():
        raise ValueError("Die Antwort ist leer — bitte den Text des Brokers einfügen.")

    kind = fdb.classify(text)
    meaning = fdb.MEANING.get(kind, kind)
    result = {"kind": kind, "meaning": meaning, "draft": False}
    tr.reply_category = kind
    now = utcnow()

    if kind == "moved":
        moved = next(
            (
                m
                for m in EMAIL_RE.findall(text)
                if m.lower() != (broker.email or "").lower()
                and _email_matches_domain(m, broker)
            ),
            "",
        )
        if moved:
            broker.email = moved
            tr.status = RequestStatus.planned
            tr.sent_at = None
            from .templates_mail import build_request_letter

            subj, body = build_request_letter(profile, broker, tr.law_basis, tr.ref)
            tr.out_subject, tr.out_body = subj, body
            meaning += f" Neue Adresse auf eigener Domain: {moved}. Brief liegt neu im Ausgang."
            result["draft"] = True
        else:
            meaning += (
                " Keine Adresse auf eigener Domain erkannt — bitte selbst auf der "
                "Website des Brokers prüfen."
            )

    elif kind == "done":
        # „Sie sagen gelöscht" — Bestätigung, Wiedervorlage zur Kontrolle.
        tr.status = RequestStatus.confirmed
        tr.response_at = now
        tr.confirmation_pending = True
        tr.next_check_at = now + timedelta(days=get_settings().recheck_days)
        meaning += " Bitte auf der Broker-Website prüfen, ob es stimmt (Wiedervorlage gesetzt)."

    elif kind == "no_record":
        tr.status = RequestStatus.no_record
        tr.response_at = now

    elif kind == "received":
        # Automatische Empfangsbestätigung: die Frist läuft weiter.
        tr.confirmation_pending = True

    elif kind == "bounced":
        tr.status = RequestStatus.planned
        tr.sent_at = None
        from .templates_mail import build_request_letter

        subj, body = build_request_letter(profile, broker, tr.law_basis, tr.ref)
        tr.out_subject, tr.out_body = subj, body
        meaning += " Adresse tot — Brief liegt neu im Ausgang, bitte Kontakt prüfen."
        result["draft"] = True

    elif kind == "use_form":
        tr.status = RequestStatus.wants_form
        tr.confirmation_pending = True
        tr.manual_action_url = fdb.form_url(to_fdb_broker(broker))
        tr.out_subject, tr.out_body = fdb.answer_letter(
            to_fdb_profile(profile),
            to_fdb_broker(broker),
            law_key(tr),
            to_fdb_request(tr),
            "use_form",
        )
        result["draft"] = True

    elif kind == "wants_id":
        # Ausweis verlangen ist die klassische Wand: schriftlich antworten,
        # ohne Daten preiszugeben; ohne E-Mail direkt zur Aufsichtsbehörde.
        if broker.email:
            tr.status = RequestStatus.wants_id
            tr.out_subject, tr.out_body = fdb.answer_letter(
                to_fdb_profile(profile),
                to_fdb_broker(broker),
                law_key(tr),
                to_fdb_request(tr),
                "wants_id",
            )
            result["draft"] = True
        else:
            regulator, how = fdb.REGULATOR[law_key(tr)]
            tr.status = RequestStatus.regulator
            meaning = (
                "Keine E-Mail-Adresse und nur ein Formular mit Ausweis-Pflicht: "
                "das ist eine Verweigerung von vornherein. "
                + (f"Beschwerde: {regulator}. {how}" if regulator else "Kein Gesetz stützt die Anfrage.")
            )

    elif kind in ("wants_details", "refused"):
        kinds = list(tr.reply_kinds or [])
        if kind in kinds or "final_notice" in kinds:
            # Zweimal verweigert: Final Notice mit 7 Tagen, dann Aufsicht.
            regulator, _ = fdb.REGULATOR[law_key(tr)]
            if regulator:
                tr.status = RequestStatus.final_notice
                tr.out_subject, tr.out_body = fdb.final_notice(
                    to_fdb_profile(profile),
                    to_fdb_broker(broker),
                    law_key(tr),
                    to_fdb_request(tr),
                )
                kinds.append("final_notice")
                tr.reply_kinds = kinds
                meaning += " Final Notice mit 7-Tage-Frist liegt im Ausgang."
                result["draft"] = True
            else:
                meaning += " Kein Gesetz stützt diese Anfrage — sie endet hier."
        else:
            kinds.append(kind)
            tr.reply_kinds = kinds
            tr.out_subject, tr.out_body = fdb.answer_letter(
                to_fdb_profile(profile),
                to_fdb_broker(broker),
                law_key(tr),
                to_fdb_request(tr),
                kind,
            )
            result["draft"] = True

    elif kind == "confirm_link":
        meaning += " Den Link nicht klicken — vorher prüfen, wohin er führt."

    # unclear: nur einordnen, nichts automatisieren.

    tr.response_note = meaning
    append_history(tr, f"Antwort verarbeitet ({kind}): {meaning}")
    db.commit()
    return result


def process_noid(db, tr: TakedownRequest, profile: Profile, broker: Broker) -> str:
    """Der Formular-verlangt-Ausweis-Flow aus fdb (noid): schriftlich weiter
    mit ID_WALL-Begründung — oder, ohne jegliche E-Mail, direkt zur Aufsicht."""
    if broker.email:
        subj, body = fdb.first_letter(
            to_fdb_profile(profile), to_fdb_broker(broker), law_key(tr), tr.ref
        )
        body = body.replace(
            "\n\nReference " + tr.ref + ".",
            "\n\n" + fdb.ID_WALL + "\n\nReference " + tr.ref + ".",
        )
        tr.out_subject, tr.out_body = subj, body
        tr.status = RequestStatus.wants_id
        meaning = (
            "Richtig: Tab geschlossen. Die Anfrage geht schriftlich an die "
            "E-Mail-Adresse und erklärt, warum kein Ausweis kommt (Entwurf im Ausgang)."
        )
    else:
        regulator, how = fdb.REGULATOR[law_key(tr)]
        tr.status = RequestStatus.regulator
        meaning = (
            "Dieser Broker veröffentlicht keine E-Mail-Adresse und sein Formular "
            "verlangt einen Ausweis — das ist eine Verweigerung von vornherein. "
            + (f"Beschwerde: {regulator}. {how}" if regulator else "Kein Gesetz stützt die Anfrage.")
        )
    tr.reply_category = "wants_id"
    tr.response_note = meaning
    append_history(tr, f"Formular verlangt Ausweis — noid-Flow: {meaning}")
    db.commit()
    return meaning
