"""Tests für die OpenRouter-/LLM-Schnittstelle: Backend-Auflösung, Settings-
Persistenz, JSON-Extraktion und die KI-Einordnung im Reply-Flow."""

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal
from app.engine_adapter import _extract_json
from app.models import Broker, RequestStatus, TakedownRequest
from app import llm


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("BROKERSHIELD_DB", ":memory:")
    monkeypatch.delenv("BROKERSHIELD_OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("BROKERSHIELD_OLLAMA_URL", raising=False)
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


# ---------------------------------------------------------------- Backend-Logik

def test_active_backend_empty_by_default(client):
    assert llm.active_backend() == ""


def test_active_backend_prefers_openrouter(client, monkeypatch):
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    monkeypatch.setenv("BROKERSHIELD_OLLAMA_URL", "http://ollama.lan:11434")
    get_settings.cache_clear()
    assert llm.active_backend() == "openrouter"


def test_active_backend_ollama_fallback(client, monkeypatch):
    monkeypatch.delenv("BROKERSHIELD_OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("BROKERSHIELD_OLLAMA_URL", "http://ollama.lan:11434")
    get_settings.cache_clear()
    assert llm.active_backend() == "ollama"


def test_chat_without_backend_raises(client):
    with pytest.raises(llm.LLMError):
        import asyncio

        asyncio.run(llm.chat("test"))


def test_healthy_reports_openrouter(client, monkeypatch):
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    get_settings.cache_clear()
    import asyncio

    status = asyncio.run(llm.healthy())
    assert status["backend"] == "openrouter"
    assert status["model"] == "openai/gpt-4o-mini"


# ---------------------------------------------------------------- JSON-Extraktion

def test_extract_json_plain():
    assert _extract_json('{"kind": "done", "reason": "gelöscht"}')["kind"] == "done"


def test_extract_json_wrapped_in_prose_and_fences():
    raw = 'Sure! Here is my analysis:\n```json\n{"kind": "wants_id", "reason": "Ausweis verlangt"}\n```'
    assert _extract_json(raw)["kind"] == "wants_id"


def test_extract_json_garbage():
    assert _extract_json("no json here at all") == {}
    assert _extract_json('{"kind": ["a"]}') == {"kind": ["a"]}  # dict bleibt dict, kind-Fallback greift später


# ---------------------------------------------------------------- Settings-Save

def test_settings_save_persists_openrouter(client, tmp_path, monkeypatch):
    env_file = tmp_path / "brokershield.env"
    monkeypatch.setenv("BROKERSHIELD_ENV_FILE", str(env_file))
    get_settings.cache_clear()

    r = client.post(
        "/settings/save",
        data={"openrouter_api_key": "sk-or-v1-secret", "openrouter_model": "anthropic/claude-3.5-haiku"},
    )
    assert r.json()["ok"] is True
    content = env_file.read_text()
    assert "BROKERSHIELD_OPENROUTER_API_KEY=sk-or-v1-secret" in content
    assert "BROKERSHIELD_OPENROUTER_MODEL=anthropic/claude-3.5-haiku" in content

    # Leer lassen = Key behalten (wie SMTP-Passwort)
    r = client.post("/settings/save", data={"openrouter_api_key": "", "openrouter_model": ""})
    assert r.json()["ok"] is True
    content = env_file.read_text()
    assert "BROKERSHIELD_OPENROUTER_API_KEY=sk-or-v1-secret" in content
    assert "BROKERSHIELD_OPENROUTER_MODEL" not in content  # leeres Modellfeld = entfernen


# ---------------------------------------------------------------- KI-Einordnung im Flow

def _patch_ai(monkeypatch, kind: str, reason: str = "klar"):
    """ai_classify_reply deterministisch machen (kein Netz in Tests)."""
    async def fake(text):
        return kind, reason

    monkeypatch.setattr("app.routers.requests.ai_classify_reply", fake)


def test_ai_reply_wants_id_runs_full_machine(client, profile_id, monkeypatch):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    client.post(f"/requests/{rid}/status", data={"status": "angefragt"}, follow_redirects=False)
    _patch_ai(monkeypatch, "wants_id", "Broker verlangt Ausweis")

    r = client.post(
        f"/requests/{rid}/ai-reply",
        data={"reply_text": "Bitte senden Sie uns ein Ausweisdokument."},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.wants_id
        assert "I do not agree to send one" in tr.out_body  # Verweigerungs-Entwurf
        assert "KI: Broker verlangt Ausweis" in tr.response_note


def test_ai_reply_unclear_only_notes(client, profile_id, monkeypatch):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    client.post(f"/requests/{rid}/status", data={"status": "angefragt"}, follow_redirects=False)
    _patch_ai(monkeypatch, "unclear", "Die Antwort ist vage")

    client.post(
        f"/requests/{rid}/ai-reply",
        data={"reply_text": "Wir schauen uns das an."},
        follow_redirects=False,
    )
    with SessionLocal() as db:
        tr = db.get(TakedownRequest, int(rid))
        assert tr.status == RequestStatus.sent  # kein Statuswechsel
        assert tr.reply_category == "unclear"
        assert "Die Antwort ist vage" in tr.response_note


def test_ai_reply_without_backend_400(client, profile_id):
    rid = _create_request(client, profile_id, _broker_pk("spokeo"))
    r = client.post(
        f"/requests/{rid}/ai-reply",
        data={"reply_text": "irgendwas"},
        follow_redirects=False,
    )
    assert r.status_code == 400
    assert "Kein LLM-Backend" in r.json()["detail"]


def test_ai_classify_prompt_uses_fdb_categories(client, monkeypatch):
    """Der Prompt nennt die Original-Kategorien der fdb-Engine (Forced-Choice)."""
    captured = {}

    async def fake_chat(prompt, system=""):
        captured["prompt"] = prompt
        return '{"kind": "done", "reason": "gelöscht"}'

    from app.engine_adapter import ai_classify_reply

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    get_settings.cache_clear()

    import asyncio

    kind, reason = asyncio.run(ai_classify_reply("your data has been deleted"))
    assert kind == "done"
    for category in ("done", "no_record", "wants_id", "use_form", "refused"):
        assert category in captured["prompt"]


def test_assistant_page_shows_backend(client, monkeypatch):
    monkeypatch.delenv("BROKERSHIELD_OPENROUTER_API_KEY", raising=False)
    get_settings.cache_clear()
    r = client.get("/assistant")
    assert r.status_code == 200
    monkeypatch.setenv("BROKERSHIELD_OPENROUTER_API_KEY", "sk-or-v1-test")
    get_settings.cache_clear()
    r = client.get("/assistant")
    assert r.status_code == 200
