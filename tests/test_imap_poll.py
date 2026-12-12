"""Tests für den IMAP-Poll: Text-Extraktion, Referenz-Matching, der ganze
Poll-Flow mit Fake-IMAP (verarbeitet/unclear/ohne Referenz) und die
Regex→KI-Kaskade."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal
from app.imap_poll import extract_text, find_request_by_ref, poll_mailbox
from app.models import Broker, Profile, RequestStatus, TakedownRequest


class FakeIMAP:
    """imaplib-Teilmenge, wie poll_mailbox sie nutzt."""

    def __init__(self, mails: dict[bytes, bytes]):
        self.mails = mails
        self.stored: list[bytes] = []

    def login(self, user, password):
        assert user and password

    def select(self, folder):
        assert folder == "INBOX"
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        assert criteria == ("UNSEEN",)
        return "OK", [b" ".join(self.mails.keys())]

    def fetch(self, num, spec):
        raw = self.mails[num]
        return "OK", [(num + b" (RFC822 {" + str(len(raw)).encode() + b"}", raw), b")"]

    def store(self, num, op, flags):
        assert flags == "\\Seen"
        self.stored.append(num)
        return "OK", [num]

    def logout(self):
        pass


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


def _create_request(client, profile_id: int, broker_pk: int) -> tuple[str, str]:
    resp = client.post(
        "/requests/create",
        data={"profile_id": profile_id, "broker_pk": broker_pk, "law_basis": "DSGVO Art. 17"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    rid = resp.headers["location"].rsplit("/", 1)[-1]
    with SessionLocal() as db:
        ref = db.get(TakedownRequest, int(rid)).ref
    return rid, ref


def _mark_sent(client, rid: str):
    client.post(f"/requests/{rid}/status", data={"status": "angefragt"}, follow_redirects=False)


def _make_mail(subject: str, body: str) -> bytes:
    from email.message import EmailMessage

    m = EmailMessage()
    m["From"] = "privacy@broker.example"
    m["Subject"] = subject
    m.set_content(body)
    return m.as_bytes()


# ---------------------------------------------------------------- Parsing

def test_extract_text_plain_and_multipart():
    from email.message import EmailMessage

    m = EmailMessage()
    m["Subject"] = "test"
    m.set_content("Hallo Welt")
    assert "Hallo Welt" in extract_text(m)

    m.add_alternative("<p>HTML-Variante</p>", subtype="html")
    text = extract_text(m)
    assert "Hallo Welt" in text  # plain gewinnt
    assert "<p>" not in text


def test_extract_text_html_fallback():
    from email.message import EmailMessage

    m = EmailMessage()
    m["Subject"] = "test"
    m.add_alternative("<p>Nur&nbsp;HTML &amp; mehr</p>", subtype="html")
    text = extract_text(m)
    assert "Nur HTML & mehr" in text


def test_ref_matching_prefers_subject(client, profile_id):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    with SessionLocal() as db:
        # Body enthält eine andere Referenz, Betreff die richtige
        found = find_request_by_ref(db, f"Re: our answer [{ref}]", "see req-deadbeef")
        assert found.id == int(rid)
        # Nur Body → auch zugeordnet
        found = find_request_by_ref(db, "no ref here", f"regarding {ref}")
        assert found.id == int(rid)
        # Nichts → None
        assert find_request_by_ref(db, "no refs", "nothing") is None


# ---------------------------------------------------------------- Poll-Flow

def _with_fake_imap(monkeypatch, mails: dict[bytes, bytes]) -> FakeIMAP:
    fake = FakeIMAP(mails)
    monkeypatch.setattr("app.imap_poll._connect", lambda: fake)
    monkeypatch.setenv("BROKERSHIELD_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_USER", "second@example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_PASSWORD", "app-pw")
    get_settings.cache_clear()
    return fake


def test_poll_processes_deleted_reply(client, profile_id, monkeypatch):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    _mark_sent(client, rid)
    fake = _with_fake_imap(
        monkeypatch,
        {b"1": _make_mail(f"Re: our answer [{ref}]", "We are pleased to inform you that your data has been deleted.")},
    )
    stats = poll_mailbox()
    assert stats["processed"] == 1
    assert fake.stored == [b"1"]
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.confirmed
        assert "IMAP-Import" in tr.response_note
        assert tr.next_check_at is not None  # Wiedervorlage gesetzt


def test_poll_wants_id_draft(client, profile_id, monkeypatch):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    _mark_sent(client, rid)
    _with_fake_imap(
        monkeypatch,
        {b"1": _make_mail(f"Re: request [{ref}]", "Please provide a copy of your government-issued photo ID.")},
    )
    poll_mailbox()
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.wants_id
        assert "I do not agree to send one" in tr.out_body


def test_poll_no_ref_marks_seen_and_skips(client, profile_id, monkeypatch):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    _mark_sent(client, rid)
    fake = _with_fake_imap(
        monkeypatch,
        {b"1": _make_mail("Newsletter", "Sie erhalten diesen Newsletter, weil …")},
    )
    stats = poll_mailbox()
    assert stats["no_ref"] == 1
    assert stats["processed"] == 0
    assert fake.stored == [b"1"]  # sonst endlos re-poll
    with SessionLocal() as db:
        assert db.get(TakedownRequest, int(rid)).status == RequestStatus.sent  # unverändert


def test_poll_unclear_uses_ai_kascade(client, profile_id, monkeypatch):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    _mark_sent(client, rid)
    fake = _with_fake_imap(
        monkeypatch,
        {b"1": _make_mail(f"Re: request [{ref}]", "Wir werden uns in Kürze bei Ihnen melden, versprochen.")},
    )

    async def fake_ai(text):
        return "wants_details", "Sie bitten um mehr Details"

    monkeypatch.setattr("app.imap_poll.ai_classify_reply", fake_ai)
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    get_settings.cache_clear()

    stats = poll_mailbox()
    assert stats["processed"] == 1
    assert fake.stored == [b"1"]
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.reply_category == "wants_details"
        assert "KI: Sie bitten um mehr Details" in tr.response_note


def test_poll_without_config_raises(client, monkeypatch):
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="IMAP nicht konfiguriert"):
        poll_mailbox()


def test_poll_fetch_error_counts_not_marked(client, profile_id, monkeypatch):
    rid, ref = _create_request(client, profile_id, _broker_pk("spokeo"))
    _mark_sent(client, rid)

    class BrokenIMAP(FakeIMAP):
        def fetch(self, num, spec):
            raise RuntimeError("imap kaputt")

    fake = BrokenIMAP({b"1": _make_mail("x", "y")})
    monkeypatch.setattr("app.imap_poll._connect", lambda: fake)
    monkeypatch.setenv("BROKERSHIELD_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_USER", "second@example.com")
    monkeypatch.setenv("BROKERSHIELD_IMAP_PASSWORD", "app-pw")
    get_settings.cache_clear()

    stats = poll_mailbox()
    assert stats["errors"] == 1
    assert fake.stored == []  # nicht als gelesen markiert


# ---------------------------------------------------------------- CLI-Verdichtung

def test_cli_imap_poll_missing_config_is_skip(tmp_path, monkeypatch, capsys):
    # Nicht konfiguriert = ruhiges Überspringen (Exit 0), sonst Failed-Unit alle 30 min.
    monkeypatch.setenv("BROKERSHIELD_DB", str(tmp_path / "cli.db"))
    monkeypatch.delenv("BROKERSHIELD_IMAP_HOST", raising=False)
    monkeypatch.delenv("BROKERSHIELD_IMAP_USER", raising=False)
    get_settings.cache_clear()
    from app.cli import main

    assert main(["imap-poll"]) == 0
    assert "übersprungen" in capsys.readouterr().out
