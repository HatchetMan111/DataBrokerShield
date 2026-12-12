"""Einheitlicher LLM-Client: OpenRouter (Cloud, OpenAI-kompatibel) oder Ollama
(externer Server). Priorität: OpenRouter-API-Key vorhanden → OpenRouter,
sonst Ollama-URL. Beides leer = deaktiviert; alle Funktionen arbeiten dann
mit klaren Fehlertexten statt Absturz.

Der Key wird im env-File (chmod 600) gehalten und niemals geloggt oder an
die UI zurückgegeben (nur gesetzt/nicht-gesetzt).
"""

from __future__ import annotations

from typing import Any

import httpx

from .config import get_settings

TIMEOUT = httpx.Timeout(90.0, connect=5.0)


class LLMError(RuntimeError):
    pass


def active_backend() -> str:
    """'openrouter' | 'ollama' | '' (nichts konfiguriert)."""
    s = get_settings()
    if s.openrouter_api_key.strip():
        return "openrouter"
    if s.ollama_url.strip():
        return "ollama"
    return ""


async def chat(prompt: str, system: str = "") -> str:
    backend = active_backend()
    if backend == "openrouter":
        return await _chat_openrouter(prompt, system)
    if backend == "ollama":
        from . import ollama_client

        return await ollama_client.chat(prompt, system)
    raise LLMError(
        "Kein LLM-Backend konfiguriert. UI: Einstellungen → OpenRouter-API-Key "
        "oder Ollama-URL setzen."
    )


async def _chat_openrouter(prompt: str, system: str) -> str:
    s = get_settings()
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload = {"model": s.openrouter_model, "messages": messages}
    headers: dict[str, str] = {
        "Authorization": f"Bearer {s.openrouter_api_key.strip()}",
        "Content-Type": "application/json",
        "X-Title": "BrokerShield",
    }
    url = f"{s.openrouter_base.rstrip('/')}/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise LLMError(f"OpenRouter nicht erreichbar ({exc!r}).") from exc
    if resp.status_code != 200:
        raise LLMError(
            f"OpenRouter-Fehler {resp.status_code}: {resp.text[:300]} "
            "(API-Key/Guthaben/Modell prüfen — Key hat Guthaben nötig: openrouter.ai/credits)"
        )
    try:
        data = resp.json()
        return (data["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, ValueError) as exc:
        raise LLMError(
            f"OpenRouter-Antwort unerwartet (HTTP {resp.status_code}): {resp.text[:300]}"
        ) from exc


async def healthy() -> dict[str, Any]:
    """Status-Info für UI/Diagnose, wirft nie."""
    backend = active_backend()
    if backend == "openrouter":
        return {
            "enabled": True,
            "backend": "openrouter",
            "model": get_settings().openrouter_model,
        }
    if backend == "ollama":
        from . import ollama_client

        return dict(await ollama_client.healthy(), backend="ollama")
    return {"enabled": False, "backend": "", "ok": False, "error": "nicht konfiguriert"}
