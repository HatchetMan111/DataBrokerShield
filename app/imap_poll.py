"""IMAP-Poll (der dritte Automatik-Baustein): liest ungelesene Mails aus dem
Broker-Postfach der Zweitadresse und verarbeitet sie durch die bestehende
Reply-Maschine.

Ablauf pro Mail:
  1. Referenz `req-xxxxxxxx` im Betreff (bevorzugt) oder Text gegen SQLite matchen
  2. Einordnung: zuerst die kostenlose Regex-Klassifikation der fdb-Engine;
     nur bei „unclear" schaltet die KI zu (OpenRouter/Ollama), wenn aktiv
  3. process_reply → Statuswechsel, Antwort-Entwurf im Ausgang, Eskalation
  4. Mail als gelesen markieren (verarbeitet ODER ohne Referenz — sonst
     würde sie bei jedem Poll erneut auftauchen)

Bewusst NICHT Teil dessen: der Versand. Ausgang-Entwürfe gehen nur per
Klick in der UI raus (Design-Entscheidung: Mensch im Loop bei Outgoing).
"""

from __future__ import annotations

import asyncio
import email
import email.header
import email.message
import email.utils
import html as html_mod
import imaplib
import re
from typing import Any

from sqlalchemy import select

from . import engine as fdb
from . import llm
from .config import get_settings
from .database import SessionLocal
from .engine_adapter import ai_classify_reply, process_reply
from .models import Broker, Profile, TakedownRequest

REF_RE = re.compile(r"req-[0-9a-f]{8}")
MAX_BODY_CHARS = 8000


def _connect() -> imaplib.IMAP4_SSL:
    """Verbindung zum Postfach. Tests überschreiben diese Funktion (Fake-IMAP)."""
    s = get_settings()
    try:
        imap = imaplib.IMAP4_SSL(s.imap_host, s.imap_port)
        imap.login(s.imap_user, s.imap_password)
        typ, _ = imap.select(s.imap_folder or "INBOX")
        if typ != "OK":
            raise RuntimeError(
                f"IMAP-Ordner '{s.imap_folder}' nicht geöffnet ({typ}). "
                "Ordnername in den Einstellungen prüfen (z. B. INBOX)."
            )
    except (imaplib.IMAP4.error, OSError) as exc:
        raise RuntimeError(
            f"IMAP-Verbindung/Login fehlgeschlagen ({s.imap_host}:{s.imap_port}): {exc!r}. "
            "Host/Port/User/App-Passwort prüfen (Gmail/Outlook: App-Passwort, Zwei-Faktor an)."
        ) from exc
    return imap


def _decode_header_value(raw: Any) -> str:
    parts = email.header.decode_header(str(raw or ""))
    out = []
    for data, charset in parts:
        if isinstance(data, bytes):
            out.append(data.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(str(data))
    return "".join(out).strip()


def _decode_payload(payload: bytes, charset: str | None) -> str:
    for cs in (charset, "utf-8", "latin-1"):
        if cs:
            try:
                return payload.decode(cs, errors="replace")
            except (LookupError, UnicodeDecodeError):
                continue
    return payload.decode("utf-8", errors="replace")


def _html_to_text(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    text = html_mod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_text(msg: email.message.Message) -> str:
    """Text aus einer Mail: text/plain bevorzugt; sonst text/html mit grobem
    Tag-Strip (reicht für die Klassifikation)."""
    plain: list[str] = []
    html: list[str] = []
    for part in msg.walk():
        if part.get_filename():
            continue  # Anhänge ignorieren
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset()
        ctype = part.get_content_type()
        if ctype == "text/plain":
            plain.append(_decode_payload(payload, charset))
        elif ctype == "text/html":
            html.append(_decode_payload(payload, charset))
    if plain:
        return "\n".join(plain)
    if html:
        return _html_to_text("\n".join(html))
    return ""


def find_request_by_ref(db, subject: str, body: str) -> TakedownRequest | None:
    """Betreff-Referenz hat Vorrang (Broker zitieren den Betreff meist unverändert)."""
    for source in (subject, body):
        refs = [r for r in REF_RE.findall(source.lower())]
        if not refs:
            continue
        row = db.execute(
            select(TakedownRequest).where(TakedownRequest.ref.in_(refs))
        ).first()
        if row is not None:
            return row[0]
    return None


def poll_mailbox(limit: int | None = None) -> dict:
    """Ein Poll-Lauf. Liefert Statistik für CLI/Dashboard. Wirft bei
    Konfigurations-/Verbindungsfehlern — die Timer-Unit loggt sie ins Journal."""
    s = get_settings()
    if not s.imap_ready:
        raise RuntimeError(
            "IMAP nicht konfiguriert (BROKERSHIELD_IMAP_HOST/-USER fehlen). "
            "UI: Einstellungen → IMAP-Poll setzen."
        )
    stats = {"fetched": 0, "processed": 0, "unclear": 0, "no_ref": 0, "errors": 0, "limit": 0}
    fetch_limit = limit or s.imap_limit

    imap = _connect()
    try:
        typ, data = imap.search(None, "UNSEEN")
        if typ != "OK":
            raise RuntimeError(f"IMAP-Search fehlgeschlagen: {typ}")
        ids = (data[0] or b"").split()
        for num in ids[:fetch_limit]:
            if len(ids) > fetch_limit:
                stats["limit"] = len(ids) - fetch_limit
            stats["fetched"] += 1
            try:
                typ, fdata = imap.fetch(num, "(RFC822)")
                raw = fdata[0][1]
                msg = email.message_from_bytes(raw)
                subject = _decode_header_value(msg.get("Subject"))
                sender = _decode_header_value(msg.get("From"))
                body = extract_text(msg)
                search_text = f"{subject}\n{body}"

                with SessionLocal() as db:
                    tr = find_request_by_ref(db, subject, body)
                    if tr is None:
                        stats["no_ref"] += 1
                        imap.store(num, "+FLAGS", "\\Seen")  # sonst ewig re-poll
                        continue
                    profile = db.get(Profile, tr.profile_id)
                    broker = db.get(Broker, tr.broker_id)
                    if profile is None or broker is None:
                        stats["errors"] += 1
                        continue  # nicht markieren — Datenlage klären

                    kind = fdb.classify(search_text)
                    note = f"IMAP-Import von {sender}: {subject}"
                    if kind == "unclear" and llm.active_backend():
                        try:
                            kind, reason = asyncio.run(ai_classify_reply(search_text[:MAX_BODY_CHARS]))
                            note = f"{note} | KI: {reason}" if reason else note
                        except llm.LLMError as exc:
                            kind = "unclear"
                            note = f"{note} | KI-Fehler: {exc}"
                    if kind == "unclear":
                        stats["unclear"] += 1
                        process_reply(
                            db, tr, profile, broker,
                            search_text[:MAX_BODY_CHARS], kind=None,
                            note_extra=note + " | Bitte von Hand prüfen",
                        )
                    else:
                        stats["processed"] += 1
                        process_reply(
                            db, tr, profile, broker,
                            search_text[:MAX_BODY_CHARS], kind=kind,
                            note_extra=note,
                        )
                imap.store(num, "+FLAGS", "\\Seen")
            except Exception:
                stats["errors"] += 1
                continue  # nicht markieren — nächster Poll versucht es erneut
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return stats
