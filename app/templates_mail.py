"""Brief-Engine (Phase 2 des Merge-Plans): regionabhängige Anfragen.

EU-/DE-Broker: deutscher Brief mit vollständigen Identifikatoren — die können
sonst nicht zuordnen. Zitiert Art. 17 (Löschung), Art. 21 (Widerspruch),
Art. 12(3) (Frist), Art. 17(2) (Dritte informieren) und Art. 19.

US-/globale Broker: englischer Brief aus der fdb-Engine. Datenminimierung:
nur Name, E-Mail und Ort — keine Straße, kein Geburtsdatum, keine Telefon-
nummer. Zusätzlich Zweckbindungssatz (Art. 5(1)(b)) und Passgenau-Satz gegen
Namensverwechslungen.
"""

from __future__ import annotations

from . import engine as fdb
from .fdb_common import LAW_KEYS, to_fdb_broker, to_fdb_profile
from .models import Broker, LawBasis, Profile


def _full_name(p: Profile) -> str:
    return f"{p.first_name} {p.last_name}".strip()


def _identity_block(p: Profile) -> list[str]:
    """Vollständige Identifikation — nur für EU-/DE-Broker."""
    address = ", ".join(
        x for x in [p.address, f"{p.zip_code} {p.city}".strip(), p.country] if x
    )
    lines = [f"  Name           : {_full_name(p)}"]
    if address:
        lines.append(f"  Anschrift      : {address}")
    if p.email:
        lines.append(f"  E-Mail         : {p.email}")
    if p.phone:
        lines.append(f"  Telefon        : {p.phone}")
    if p.date_of_birth:
        lines.append(f"  Geburtsdatum   : {p.date_of_birth}")
    return lines


def _gdpr_de_subject(ref: str) -> str:
    return (
        "Antrag auf Löschung personenbezogener Daten (Art. 17 DSGVO) "
        f"und Widerspruch (Art. 21 DSGVO) [{ref}]"
    )


def _gdpr_de_body(p: Profile, broker_name: str, ref: str) -> str:
    lines = [
        f"Sehr geehrte Damen und Herren bei {broker_name},",
        "",
        "hiermit fordere ich Sie gemäß Art. 17 Abs. 1 der Datenschutz-Grundverordnung",
        "(DSGVO) auf, sämtliche personenbezogenen Daten, die Sie über mich gespeichert",
        "haben, unverzüglich zu löschen. Gleichzeitig lege ich gemäß Art. 21 Abs. 1 und",
        "Abs. 2 DSGVO Widerspruch gegen jede weitere Verarbeitung meiner Daten ein —",
        "insbesondere gegen Direktwerbung und gegen Profiling.",
        "",
        "Nach Art. 12 Abs. 3 DSGVO haben Sie innerhalb eines Monats zu antworten. Nach",
        "Art. 17 Abs. 2 DSGVO sind Sie verpflichtet, alle Verantwortlichen, denen Sie",
        "meine Daten mitgeteilt haben, über die Löschung zu informieren (Art. 19 DSGVO).",
        "",
        "Zu meiner Identifikation:",
        *_identity_block(p),
        "",
        "Bitte nutzen Sie diese Angaben ausschließlich zur Bearbeitung dieser Anfrage",
        "(Art. 5 Abs. 1 lit. b DSGVO) und löschen Sie sie, sobald die Anfrage abgeschlossen",
        "ist. Bitte bestätigen Sie mir die Löschung mit Datum schriftlich bzw. per",
        "E-Mail oder teilen Sie mir den konkreten Grund einer Ablehnung mit.",
        "",
        f"Referenz: {ref}",
        "",
        "Mit freundlichen Grüßen",
        _full_name(p),
    ]
    return "\n".join(lines)


def build_request_letter(
    p: Profile, broker: Broker, law: LawBasis, ref: str
) -> tuple[str, str]:
    """Erzeugt (Betreff, Text) je nach Broker-Region. Der Betreff trägt die
    Referenz — Broker-Antworten zitieren ihn und lassen sich so zuordnen."""
    if broker.region == "eu":
        return _gdpr_de_subject(ref), _gdpr_de_body(p, broker.name, ref)
    # US-/globaler Broker: englischer Brief aus der fdb-Engine, minimale Daten.
    key = LAW_KEYS.get(law, "policy")
    return fdb.first_letter(to_fdb_profile(p), to_fdb_broker(broker), key, ref)


def build_request_text(p: Profile, broker_name: str, law: LawBasis) -> str:
    """Rückwärtskompatibel: nur Text (ohne Betreff), Broker nur mit Namen."""
    stub = Broker(name=broker_name, broker_id="stub", region="us")
    return build_request_letter(p, stub, law, "req-00000000")[1]
