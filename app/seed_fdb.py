"""Broker-Import aus der fdb-Engine-Liste (Phase 1 des Merge-Plans).

Quelle: gary23w/f-ck_data_brokers, brokers.json — 1477+ Broker aus den
offiziellen Registern (Kalifornien, Oregon, Texas), upstream stündlich
aktualisiert. Auf dem LXC liegt ein Clone unter /opt/fdb; ein wöchentlicher
Timer zieht per git pull neue Broker nach und ruft dieses Modul auf.

Dedupe gegen Bestand: per E-Mail und normiertem Namen. Fehlende Felder
bestehender Broker werden ergänzt, kuratierte EU-/DE-Broker (region='eu')
bleiben unberührt — sie decken genau die Lücke der US-Register.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from sqlalchemy import select

from .database import SessionLocal
from .models import Broker

DEFAULT_FDB_FILE = Path("/opt/fdb/brokers.json")


def normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name).lower()).strip()


def source_tag(source: str) -> str:
    s = (source or "").lower()
    if "california" in s:
        return "fdb-california"
    if "oregon" in s:
        return "fdb-oregon"
    if "texas" in s:
        return "fdb-texas"
    return "fdb-other"


def import_fdb(path: Path | str = DEFAULT_FDB_FILE) -> dict:
    """Importiert/aktualisiert Broker aus fdb's brokers.json. Upsert only —
    nie löschen, damit bestehende Anfragen nicht verwaisen."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"fdb-Brokerliste fehlt: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("brokers", {})

    inserted = updated = merged = 0
    with SessionLocal() as db:
        rows = db.execute(select(Broker)).scalars().all()
        by_email = {b.email.strip().lower(): b for b in rows if b.email}
        by_name = {normalize_name(b.name): b for b in rows}

        for key, entry in entries.items():
            email = (entry.get("email") or "").strip()
            email_l = email.lower()
            name = (entry.get("name") or key).strip()
            existing = by_email.get(email_l) if email_l else None
            existing = existing or by_name.get(normalize_name(name))

            if existing is not None:
                changed = False
                if not existing.email and email:
                    existing.email = email
                    changed = True
                if not existing.website and entry.get("website"):
                    existing.website = entry["website"]
                    changed = True
                if not existing.opt_out_url and entry.get("rights_url"):
                    existing.opt_out_url = entry["rights_url"]
                    changed = True
                if existing.source == "eraser":
                    existing.source = source_tag(entry.get("source"))
                    changed = True
                if existing.region == "global":
                    existing.region = "us"
                    changed = True
                if changed:
                    updated += 1
                merged += 1
                continue

            db.add(
                Broker(
                    broker_id=str(key),
                    name=name,
                    email=email,
                    website=entry.get("website", ""),
                    opt_out_url=entry.get("rights_url", ""),
                    region="us",
                    category="marketing",
                    source=source_tag(entry.get("source")),
                )
            )
            if email_l:
                by_email[email_l] = None  # Platzhalter: keine zweite Aufnahme nötig
            inserted += 1

        db.commit()

    return {
        "file": str(path),
        "total_in_file": len(entries),
        "inserted": inserted,
        "updated": updated,
        "merged": merged,
    }


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_FDB_FILE
    stats = import_fdb(path)
    print(
        f"fdb-Import: {stats['total_in_file']} in Datei, "
        f"{stats['inserted']} neu, {stats['updated']} ergänzt, {stats['merged']} doppelt"
    )
