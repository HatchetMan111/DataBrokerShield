"""Gemeinsame Brücke zwischen BrokerShield (SQLite) und der fdb-Engine.

Die vendorierte Engine (app/engine) liefert die reine Logik: Brief-Texte,
Reply-Klassifikation, Antwort-/Mahnungs-/Final-Notice-Schreiben, Fristen und
Beschwerde-Wege. Hier werden BrokerShield-Objekte auf fdb-Dicts abgebildet.
fdb's eigener State-Store (state.json) wird nicht benutzt.
"""

from __future__ import annotations

from datetime import timezone

from . import engine as fdb
from .models import Broker, LawBasis, Profile, TakedownRequest, utcnow

LAW_KEYS = {
    LawBasis.gdpr: "gdpr",
    LawBasis.ccpa: "ccpa",
    LawBasis.generic: "policy",
}

DEFAULT_DEADLINE_DAYS = 30


def law_key(tr: TakedownRequest) -> str:
    return LAW_KEYS.get(tr.law_basis, "policy")


def deadline_days(tr: TakedownRequest) -> int:
    """Frist in Tagen, die der Broker laut anwendbarem Recht hat."""
    return fdb.DEADLINE_DAYS.get(law_key(tr), DEFAULT_DEADLINE_DAYS)


def to_fdb_profile(profile: Profile) -> dict:
    """Minimal-Profil für die fdb-Engine: Name, E-Mail, Ort — nichts anderes.

    US-Broker bekommen genau diese drei Angaben (fdbs Datenminimierung).
    Vollständige Identifikatoren (Anschrift, Telefon, Geburtsdatum) fließen
    nur in den deutschen Brief für EU-/DE-Broker (siehe templates_mail).
    """
    return {
        "name": f"{profile.first_name} {profile.last_name}".strip(),
        "email": profile.email or "",
        "city": profile.city or "",
        "region": "",
        "country": profile.country or "",
    }


def to_fdb_broker(broker: Broker) -> dict:
    return {
        "name": broker.name,
        "email": broker.email or "",
        "website": broker.website or "",
        "rights_url": broker.opt_out_url or "",
    }


def _epoch(dt) -> float:
    """Epoch-Sekunden; naive Datetimes (SQLite liefert so zurück) als UTC
    lesen statt als lokale Zeit — sonst verschiebt .timestamp() die Frist."""
    if dt is None:
        return utcnow().timestamp()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def to_fdb_request(tr: TakedownRequest) -> dict:
    sent = tr.sent_at
    return {
        "ref": tr.ref or f"req-{tr.id:08x}",
        "subject": tr.subject or tr.out_subject or "",
        "sent_at": _epoch(sent),
        "law": law_key(tr),
        "answers": list(tr.reply_kinds or []),
    }
