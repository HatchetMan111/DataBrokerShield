"""Tests für den fdb-Merge: Naht, Seed-Import, Brief-Engine, Reply-Verarbeitung,
Eskalationsleiter und Migration."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal
from app.engine_adapter import process_noid, process_reply
from app.escalation import run_escalations
from app.models import Broker, RequestStatus, TakedownRequest, utcnow
from app.seed_fdb import import_fdb, normalize_name
from app.templates_mail import build_request_letter


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("BROKERSHIELD_DB", ":memory:")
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
            "first_name": "Erika",
            "last_name": "Muster",
            "email": "erika@example.com",
            "address": "Testweg 1",
            "city": "Berlin",
            "zip_code": "10115",
            "country": "DE",
            "phone": "030 123456",
            "date_of_birth": "1980-01-01",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    from app.models import Profile

    with SessionLocal() as db:
        row = db.query(Profile).order_by(Profile.id.desc()).first()
        assert row.last_name == "Muster"
        return row.id


def _broker_pk(broker_id: str) -> int:
    from app.database import SessionLocal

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


# ---------------------------------------------------------------- Naht (engine)

def test_engine_seam_classify():
    from app import engine as fdb

    assert fdb.classify("We are pleased to inform you that your data has been deleted.") == "done"
    assert (
        fdb.classify("Please upload a copy of your government-issued photo ID.")
        == "wants_id"
    )
    assert fdb.classify("We have received your request and it is under review.") == "received"
    assert fdb.classify("Please use our online form to submit privacy requests.") == "use_form"
    assert fdb.REGULATOR["gdpr"][0]
    assert fdb.DEADLINE_DAYS["gdpr"] == 30
    assert fdb.DEADLINE_DAYS["ccpa"] == 45


def test_engine_state_store_not_used():
    # Die Engine darf keinen eigenen State anlegen — Shield's SQLite ist die Quelle.
    from app.engine import fuck_data_brokers as fdb_mod

    assert not hasattr(fdb_mod, "STATE")


# ---------------------------------------------------------------- Seed-Import

def test_normalize_name():
    assert normalize_name("01Advertising Inc.") == "01advertising inc"
    assert normalize_name("Swarm Holdings, Inc.") == "swarm holdings inc"


def test_import_fdb_insert_and_merge(client, tmp_path):
    # Ein neuer Broker + ein Duplikat per E-Mail (SCHUFA) + ein Duplikat per Name.
    fdb_file = tmp_path / "brokers.json"
    fdb_file.write_text(
        json.dumps(
            {
                "brokers": {
                    "ca-new1": {
                        "email": "privacy@brandnewbroker.example",
                        "name": "Brand New Broker",
                        "rights_url": "https://brandnewbroker.example/privacy",
                        "source": "california registry",
                        "website": "https://brandnewbroker.example",
                    },
                    "ca-schufa": {
                        "email": "datenschutz@schufa.de",
                        "name": "SCHUFA Holding AG",
                        "source": "texas registry",
                    },
                    "ca-boniv": {
                        "email": "anders@boniversum.example",
                        "name": "Boniversum GmbH (CRIF)",
                        "source": "oregon registry",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    from app.database import SessionLocal
    from app.models import Broker as B

    with SessionLocal() as db:
        before = db.query(B).count()
    stats = import_fdb(fdb_file)
    assert stats["inserted"] == 1
    assert stats["merged"] == 2
    with SessionLocal() as db:
        assert db.query(B).count() == before + 1
        new = db.query(B).filter(B.broker_id == "ca-new1").first()
        assert new.region == "us"
        assert new.source == "fdb-california"
        assert new.opt_out_url == "https://brandnewbroker.example/privacy"
        # Kuratierte DE-Broker unberührt (Quelle bleibt curated, Region eu)
        schufa = db.query(B).filter(B.broker_id == "schufa-holding").first()
        assert schufa.source == "curated"
        assert schufa.region == "eu"


# ---------------------------------------------------------------- Brief-Engine

def test_letter_us_minimal_data(client, profile_id):
    from app.database import SessionLocal
    from app.models import Profile

    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.ref.startswith("req-")
        assert len(tr.ref) == 12
        assert "[" + tr.ref + "]" in tr.subject  # Referenz im Betreff
        assert "Berlin" in tr.request_text
        assert "erika@example.com" in tr.request_text
        # Datenminimierung: keine Straße, kein Geburtsdatum, keine Telefonnummer
        assert "Testweg" not in tr.request_text
        assert "1980-01-01" not in tr.request_text
        assert "030 123456" not in tr.request_text
        assert tr.out_body == tr.request_text  # Ausgang gefüllt


def test_letter_eu_full_data_german(client, profile_id):
    from app.database import SessionLocal

    schufa = _broker_pk("schufa-holding")
    rid = _create_request(client, profile_id, schufa)
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert "Art. 21" in tr.request_text  # Widerspruch
        assert "Art. 12" in tr.request_text  # Frist
        assert "Testweg 1" in tr.request_text  # vollständige Identifikation
        assert "Sehr geehrte" in tr.request_text  # deutscher Brief


def test_letter_us_english_gdpr_articles(client, profile_id):
    from app.database import SessionLocal

    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert "Article 17(1)" in tr.request_text
        assert "Article 21" in tr.request_text
        assert tr.law_basis.value == "DSGVO Art. 17"


# ---------------------------------------------------------------- Reply-Flow

def _mark_sent(client, rid: str):
    resp = client.post(f"/requests/{rid}/status", data={"status": "angefragt"}, follow_redirects=False)
    assert resp.status_code == 303


def test_reply_done_and_wants_id(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)

    r = client.post(
        f"/requests/{rid}/reply",
        data={"reply_text": "We have completed your request and your data has been deleted."},
        follow_redirects=False,
    )
    assert r.status_code == 303
    from app.database import SessionLocal

    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.confirmed
        assert tr.next_check_at is not None  # Wiedervorlage zur Kontrolle
        assert tr.reply_category == "done"

    # Zweite Anfrage: Ausweis-Forderung → Entwurf der Verweigerung im Ausgang
    rid2 = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid2)
    client.post(
        f"/requests/{rid2}/reply",
        data={"reply_text": "To verify your identity, please provide a copy of your government-issued photo ID."},
        follow_redirects=False,
    )
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid2))
        assert tr.status == RequestStatus.wants_id
        assert "I do not agree to send one" in tr.out_body
        assert tr.out_subject.startswith("Re: ")


def test_reply_use_form_then_noid(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)
    client.post(
        f"/requests/{rid}/reply",
        data={"reply_text": "Please submit your request through our web form at https://example.com/optout."},
        follow_redirects=False,
    )
    from app.database import SessionLocal

    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.wants_form
        assert tr.manual_action_url
        assert "I made it in writing" in tr.out_body  # use_form-Antwort

    # noid: schriftlich weiter ohne Ausweis
    r = client.post(f"/requests/{rid}/noid", follow_redirects=False)
    assert r.status_code == 303
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.wants_id
        assert "identity document, which I do not agree to provide" in tr.out_body


def test_reply_refused_twice_final_notice(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)
    client.post(
        f"/requests/{rid}/reply",
        data={"reply_text": "We are unable to process your request and decline it."},
        follow_redirects=False,
    )
    client.post(
        f"/requests/{rid}/reply",
        data={"reply_text": "We decline your request again and will not act on it."},
        follow_redirects=False,
    )
    from app.database import SessionLocal

    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.final_notice
        assert "file a complaint" in tr.out_body.lower() or "complaint" in tr.out_body.lower()


def test_forms_page_lists_wants_form(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)
    client.post(
        f"/requests/{rid}/reply",
        data={"reply_text": "Please use our online form."},
        follow_redirects=False,
    )
    r = client.get("/forms")
    assert r.status_code == 200
    assert "Formular öffnen" in r.text


# ---------------------------------------------------------------- Eskalation

def _backdate_sent(rid: str, days: int):
    from app.database import SessionLocal

    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        tr.sent_at = utcnow() - timedelta(days=days)
        tr.out_body = ""  # versendet
        db.commit()


def _clear_check(rid: str, days_ago: int):
    from app.database import SessionLocal

    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        tr.next_check_at = utcnow() - timedelta(days=days_ago)
        tr.out_body = ""
        db.commit()


def test_escalation_ladder(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)

    # Stufe 0 → 1: Frist (30 Tage DSGVO) verstrichen → Mahnung
    _backdate_sent(rid, 40)
    with SessionLocal() as db:
        actions = [a for a in run_escalations(db) if a["id"] == int(rid)]
        assert len(actions) == 1
        tr = db.get(TakedownRequest, int(rid))
        assert tr.escalation_stage == 1
        assert tr.status == RequestStatus.chased
        assert tr.next_check_at is not None
        assert "no answer" in tr.out_body

    # Stufe 1 → 2: 14 Tage Stille → Final Notice
    _clear_check(rid, 15)
    with SessionLocal() as db:
        run_escalations(db)
        tr = db.get(TakedownRequest, int(rid))
        assert tr.escalation_stage == 2
        assert tr.status == RequestStatus.final_notice
        assert "complaint" in tr.out_body.lower()

    # Stufe 2 → 3: 7 Tage verstrichen → Aufsichtsbehörde
    _clear_check(rid, 8)
    with SessionLocal() as db:
        run_escalations(db)
        tr = db.get(TakedownRequest, int(rid))
        assert tr.escalation_stage == 3
        assert tr.status == RequestStatus.regulator
        assert "data protection authority" in tr.response_note.lower()

    # Nichts weiter zu tun
    with SessionLocal() as db:
        assert run_escalations(db) == []


def test_escalation_run_button(client, profile_id):
    spokeo = _broker_pk("spokeo")
    rid = _create_request(client, profile_id, spokeo)
    _mark_sent(client, rid)
    _backdate_sent(rid, 40)
    r = client.post("/rechecks/run", follow_redirects=False)
    assert r.status_code == 200
    assert "Mahnung vorbereitet" in r.text


# ---------------------------------------------------------------- Migration

def test_ensure_schema_backfills_refs(tmp_path, monkeypatch):
    db_file = tmp_path / "legacy.db"
    import sqlite3

    # Altes Schema ohne fdb-Spalten simulieren
    conn = sqlite3.connect(db_file)
    conn.execute(
        """CREATE TABLE takedown_requests (
            id INTEGER PRIMARY KEY,
            profile_id INTEGER, broker_id INTEGER, status VARCHAR(20),
            law_basis VARCHAR(20), sent_at DATETIME, response_at DATETIME,
            deleted_at DATETIME, next_check_at DATETIME,
            confirmation_pending BOOLEAN, manual_action_url VARCHAR(512),
            response_note TEXT, request_text TEXT, history JSON,
            created_at DATETIME, updated_at DATETIME)"""
    )
    conn.execute(
        "INSERT INTO takedown_requests (id, profile_id, broker_id) VALUES (7, 1, 1)"
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("BROKERSHIELD_DB", str(db_file))
    get_settings.cache_clear()
    file_settings = get_settings()

    from sqlalchemy import create_engine

    from app import main as app_main

    monkeypatch.setattr(app_main, "settings", file_settings)
    monkeypatch.setattr(app_main, "engine", create_engine(file_settings.db_url))
    app_main.ensure_schema()

    conn = sqlite3.connect(db_file)
    row = conn.execute("SELECT ref FROM takedown_requests WHERE id = 7").fetchone()
    assert row[0] == "req-00000007"
    cols = {r[1] for r in conn.execute("PRAGMA table_info(takedown_requests)")}
    assert {"ref", "subject", "out_subject", "out_body", "escalation_stage", "reply_kinds"} <= cols
    conn.close()
