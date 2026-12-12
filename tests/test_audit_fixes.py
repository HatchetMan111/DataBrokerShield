"""Regressionstests aus dem Repo-Audit 2026-12-12: jeder Test deckt einen
konkreten gefundenen Bug ab (Dashboard-Chip, Bulk-Formular, Migrations-
CHECK, LLM-Fehlerpfad, IMAP-Verbindungsfehler, mark_sent-Übergänge,
Pagination, Rechecks-Ansicht nach Eskalationslauf)."""

import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal
from app.models import Broker, RequestStatus, TakedownRequest, utcnow


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("BROKERSHIELD_DB", ":memory:")
    monkeypatch.delenv("BROKERSHIELD_OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("BROKERSHIELD_OLLAMA_URL", raising=False)
    monkeypatch.delenv("BROKERSHIELD_IMAP_HOST", raising=False)
    get_settings.cache_clear()
    from app.main import app

    with TestClient(app) as c:
        c.post("/login", data={"password": get_settings().admin_password})
        yield c


@pytest.fixture()
def profile_id(client):
    resp = client.post(
        "/profiles/save",
        data={
            "first_name": "Erika", "last_name": "Muster",
            "email": "erika@example.com", "city": "Berlin",
            "zip_code": "10115", "country": "DE",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    from app.models import Profile

    with SessionLocal() as db:
        return db.query(Profile).order_by(Profile.id.desc()).first().id


def _broker_pk(broker_id: str) -> int:
    with SessionLocal() as db:
        return db.query(Broker).filter(Broker.broker_id == broker_id).first().id


def _create_request(client, profile_id: int, broker_pk: int) -> str:
    resp = client.post(
        "/requests/create",
        data={"profile_id": profile_id, "broker_pk": broker_pk, "law_basis": "DSGVO Art. 17"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return resp.headers["location"].rsplit("/", 1)[-1]


# ---------------------------------------------------------------- Dashboard-Chip

def test_dashboard_recent_shows_status_chip(client, profile_id):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    client.post(f"/requests/{rid}/status", data={"status": "mahnung"}, follow_redirects=False)
    text = client.get("/").text
    recent = text.split("Letzte Aktivität", 1)[1]
    # Vor dem Fix: r.status war ein String, Template las .value -> leerer Chip.
    assert "mahnung</span>" in recent


def test_dashboard_distribution_hides_zero_rows(client, profile_id):
    _create_request(client, profile_id, _broker_pk("spokeo"))
    text = client.get("/").text
    distribution = text.split("Status-Verteilung", 1)[1].split("Letzte Aktivität")[0]
    # Nur Status mit Anzahl > 0 erscheinen in der Verteilung.
    assert "geplant</span>" in distribution
    assert "aufsichtsbehörde</span>" not in distribution


# ---------------------------------------------------------------- Bulk-Formular

def test_bulk_bar_controls_belong_to_form(client, profile_id):
    text = client.get("/brokers").text
    # Vor dem Fix: Selects außerhalb des <form> ohne form=-Attribut ->
    # profile_id wurde im Browser nie mitgeschickt (422 beim Absenden).
    assert re.search(r'id="bulk-profile"[^>]*form="bulk-form"', text)
    assert re.search(r'id="bulk-law-select"[^>]*name="law_basis"[^>]*form="bulk-form"', text)
    assert 'id="bulk-law"' not in text  # verstecktes Sync-Feld ist weg


# ---------------------------------------------------------------- Migration

def test_legacy_status_check_is_rebuilt(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy_check.db"
    conn = sqlite3.connect(db_file)
    conn.execute("""CREATE TABLE takedown_requests (
        id INTEGER PRIMARY KEY, profile_id INTEGER, broker_id INTEGER,
        status VARCHAR(12) NOT NULL CHECK (status IN ('planned','sent','confirmed','deleted','resurfaced','blocked')),
        law_basis VARCHAR(7) NOT NULL, sent_at DATETIME, response_at DATETIME,
        deleted_at DATETIME, next_check_at DATETIME,
        confirmation_pending BOOLEAN, manual_action_url VARCHAR(512),
        response_note TEXT, request_text TEXT, history JSON,
        created_at DATETIME, updated_at DATETIME)""")
    conn.execute("CREATE INDEX ix_takedown_requests_status ON takedown_requests (status)")
    conn.execute(
        "INSERT INTO takedown_requests (id, profile_id, broker_id, status, law_basis)"
        " VALUES (7, 1, 1, 'sent', 'gdpr')"
    )
    conn.commit(); conn.close()

    monkeypatch.setenv("BROKERSHIELD_DB", str(db_file))
    get_settings.cache_clear()
    file_settings = get_settings()
    from sqlalchemy import create_engine

    from app import main as app_main

    monkeypatch.setattr(app_main, "settings", file_settings)
    monkeypatch.setattr(app_main, "engine", create_engine(file_settings.db_url))
    app_main.ensure_schema()

    conn = sqlite3.connect(db_file)
    row = conn.execute("SELECT status, ref FROM takedown_requests WHERE id = 7").fetchone()
    assert row == ("sent", "req-00000007")  # Daten erhalten, Ref backfilled
    # Neuer Status darf jetzt geschrieben werden (vorher: CHECK-Verstoß).
    conn.execute("UPDATE takedown_requests SET status = 'chased' WHERE id = 7")
    conn.commit()
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    assert "takedown_requests_migbak" not in tables
    conn.close()

    app_main.ensure_schema()  # zweiter Lauf: sauberer No-op, kein Index-Konflikt


# ---------------------------------------------------------------- LLM-Fehlerpfad

def test_openrouter_invalid_json_raises_llmerror(monkeypatch):
    from app import llm

    class _Resp:
        status_code = 200
        text = "<html>not json</html>"

        def json(self):
            raise ValueError("bad json")

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None):
            return _Resp()

    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda *a, **k: _Client())
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    get_settings.cache_clear()

    import asyncio

    # Vor dem Fix: NameError ('data' unbound) statt LLMError.
    with pytest.raises(llm.LLMError):
        asyncio.run(llm._chat_openrouter("hi", ""))


# ---------------------------------------------------------------- IMAP-Fehler

def test_imap_connect_error_is_wrapped(monkeypatch):
    import imaplib

    from app import imap_poll

    class _Boom:
        def __init__(self, host, port):
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    monkeypatch.setattr(imap_poll.imaplib, "IMAP4_SSL", _Boom)
    monkeypatch.setenv("BROKERSHIELD_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_USER", "second@example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_PASSWORD", "wrong")
    get_settings.cache_clear()

    from app.imap_poll import poll_mailbox

    with pytest.raises(RuntimeError, match="IMAP-Verbindung/Login fehlgeschlagen"):
        poll_mailbox()


# ---------------------------------------------------------------- mark_sent

def _patch_smtp(monkeypatch):
    monkeypatch.setattr(
        "app.routers.requests.smtp_ready", lambda: True
    )
    monkeypatch.setattr(
        "app.routers.requests.send_request", lambda to, subj, body: "ok"
    )


def test_send_from_wants_form_transitions_to_sent(client, profile_id, monkeypatch):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    _patch_smtp(monkeypatch)
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        tr.status = RequestStatus.wants_form
        tr.out_body = "Formular-Antwortentwurf"
        tr.out_subject = "Re: test"
        db.commit()
    resp = client.post(f"/requests/{rid}/send", follow_redirects=False)
    assert resp.status_code == 303
    with SessionLocal() as db:
        # Vor dem Fix blieb der Status 'formular-erforderlich' hängen.
        assert db.get(TakedownRequest, int(rid)).status == RequestStatus.sent


def test_send_chased_resets_escalation_clock(client, profile_id, monkeypatch):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    _patch_smtp(monkeypatch)
    past = utcnow() - timedelta(days=13)  # Entwurf liegt seit 13 Tagen
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        tr.status = RequestStatus.chased
        tr.escalation_stage = 1
        tr.out_body = "Mahnungstext"
        tr.out_subject = "Re: test"
        tr.next_check_at = past
        db.commit()
    client.post(f"/requests/{rid}/send", follow_redirects=False)
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.sent
        naive_now = datetime.now(timezone.utc).replace(tzinfo=None)
        # Vor dem Fix: next_check_at blieb in der Vergangenheit -> Final Notice
        # würde beim nächsten Lauf sofort feuern.
        assert tr.next_check_at > naive_now + timedelta(days=13)


# ---------------------------------------------------------------- Pagination

def test_requests_pagination(client, profile_id):
    with SessionLocal() as db:
        ids = [b.id for b in db.query(Broker.id).order_by(Broker.id).limit(55).all()]
    client.post(
        "/requests/bulk-create",
        data={"profile_id": profile_id, "broker_pks": ids, "law_basis": "DSGVO Art. 17"},
        follow_redirects=False,
    )
    text = client.get("/requests", params={"page": 2}).text
    assert "Seite 2" in text
    assert "weiter" in text or "zurück" in text


# ---------------------------------------------------------------- Rechecks

def test_rechecks_post_shows_remaining_due(client, profile_id):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        tr.status = RequestStatus.deleted
        tr.next_check_at = utcnow() - timedelta(days=1)
        db.commit()
    text = client.post("/rechecks/run").text
    # Vor dem Fix lieferte der POST immer rows=[] -> „Keine fälligen".
    assert f"/requests/{rid}" in text


def test_assistant_empty_prompt_keeps_model_hint(client):
    text = client.post("/assistant/ask", data={"prompt": ""}).text
    assert "Bitte eine Frage eingeben" in text
