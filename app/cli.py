"""CLI für systemd-Timer auf dem Proxmox-LXC.

    python -m app.cli update-brokers [--file /opt/fdb/brokers.json]
    python -m app.cli escalate

Die Datenbank kommt wie beim Web-Server aus BROKERSHIELD_DB (bzw. Default).
"""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_update = sub.add_parser("update-brokers", help="fdb-Brokerliste importieren/aktualisieren")
    p_update.add_argument("--file", default="/opt/fdb/brokers.json")

    sub.add_parser("escalate", help="Eskalationsleiter fahren (Mahnung/Final Notice/Aufsicht)")

    p_imap = sub.add_parser("imap-poll", help="Broker-Antworten aus der Zweit-E-Mail einlesen")
    p_imap.add_argument("--limit", type=int, default=None, help="max. Mails pro Lauf (Default: BROKERSHIELD_IMAP_LIMIT)")

    args = parser.parse_args(argv)

    # Timer können vor/neben den Web-Service laufen — Schema selbst sicherstellen.
    from .main import ensure_schema

    ensure_schema()

    if args.cmd == "update-brokers":
        from .seed_fdb import import_fdb

        try:
            stats = import_fdb(args.file)
        except FileNotFoundError as exc:
            print(f"Fehler: {exc}", file=sys.stderr)
            return 1
        print(
            f"fdb-Import: {stats['total_in_file']} in Datei, {stats['inserted']} neu, "
            f"{stats['updated']} ergänzt, {stats['merged']} doppelt"
        )
        return 0

    if args.cmd == "imap-poll":
        return _run_imap_poll(args.limit)

    from .database import SessionLocal
    from .escalation import run_escalations

    with SessionLocal() as db:
        actions = run_escalations(db)
    print(f"Eskalationslauf: {len(actions)} Aktion(en)")
    for a in actions:
        line = f"  #{a['id']} {a['broker']}: {a['action']}"
        if a.get("subject"):
            line += f" — {a['subject']}"
        print(line)
    return 0


def _run_imap_poll(limit: int | None) -> int:
    from .config import get_settings

    if not get_settings().imap_ready:
        # Normalzustand ohne IMAP-Setup — kein Fehler, sonst Failed-Unit alle 30 min.
        print("IMAP-Poll übersprungen: nicht konfiguriert (Einstellungen → IMAP-Host/User setzen).")
        return 0

    from .imap_poll import poll_mailbox

    try:
        stats = poll_mailbox(limit=limit)
    except RuntimeError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    print(
        f"IMAP-Poll: {stats['fetched']} gelesen, {stats['processed']} verarbeitet, "
        f"{stats['unclear']} unclear, {stats['no_ref']} ohne Referenz, "
        f"{stats['errors']} Fehler"
        + (f" — {stats['limit']} weitere im Postfach" if stats.get("limit") else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
