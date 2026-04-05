"""
phase5/llm_config.py — Dynamic LLM provider and model configuration.

Supports:
  - Anthropic Claude  (via anthropic SDK or REST)
  - Google Gemini     (via google-genai SDK; falls back to google-generativeai)

Live model fetching
-------------------
When an API key is provided, this module calls the provider's model list
endpoint and returns only models suitable for code generation (text→text).
Falls back to a curated static list if the API call fails or the SDK is absent.

Static fallback lists are kept current as of April 2026.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional


# ── Provider constants ───────────────────────────────────────────────────────
PROVIDER_CLAUDE  = "Anthropic Claude"
PROVIDER_GEMINI  = "Google Gemini"
PROVIDER_GROQ    = "Groq (Free)"
PROVIDER_MISTRAL = "Mistral AI (Free)"
PROVIDERS        = [PROVIDER_CLAUDE, PROVIDER_GEMINI, PROVIDER_GROQ, PROVIDER_MISTRAL]


# ── Static fallback model lists ──────────────────────────────────────────────
# Updated April 2026. These are used when live fetching is unavailable.

CLAUDE_MODELS_STATIC: list[dict] = [
    {"id": "claude-opus-4-6",            "display": "Claude Opus 4.6   (most capable, highest cost)"},
    {"id": "claude-sonnet-4-6",          "display": "Claude Sonnet 4.6 (best balance — recommended)"},
    {"id": "claude-haiku-4-5-20251001",  "display": "Claude Haiku 4.5  (fastest, lowest cost)"},
    {"id": "claude-sonnet-4-5-20250929", "display": "Claude Sonnet 4.5 (previous generation)"},
    {"id": "claude-opus-4-5-20250514",   "display": "Claude Opus 4.5   (previous generation)"},
]

GEMINI_MODELS_STATIC: list[dict] = [
    {"id": "gemini-2.0-flash",              "display": "Gemini 2.0 Flash         (fast, efficient — recommended)"},
    {"id": "gemini-2.0-flash-lite",         "display": "Gemini 2.0 Flash Lite    (lightest, lowest cost)"},
    {"id": "gemini-2.5-flash-preview-05-20","display": "Gemini 2.5 Flash Preview (latest generation)"},
    {"id": "gemini-1.5-flash-002",          "display": "Gemini 1.5 Flash         (stable, widely available)"},
    {"id": "gemini-1.5-pro-002",            "display": "Gemini 1.5 Pro           (large context)"},
]

GROQ_MODELS_STATIC: list[dict] = [
    {"id": "llama-3.3-70b-versatile",  "display": "Llama 3.3 70B Versatile  (recommended — strong code, 14.4K req/day free)"},
    {"id": "llama-3.1-8b-instant",     "display": "Llama 3.1 8B Instant     (fastest, lightest)"},
    {"id": "llama3-70b-8192",          "display": "Llama 3 70B              (large context)"},
    {"id": "mixtral-8x7b-32768",       "display": "Mixtral 8x7B             (32K context)"},
    {"id": "gemma2-9b-it",             "display": "Gemma 2 9B               (Google, instruction-tuned)"},
]

MISTRAL_MODELS_STATIC: list[dict] = [
    {"id": "mistral-small-latest",  "display": "Mistral Small  (fast, free tier — recommended)"},
    {"id": "open-mistral-nemo",     "display": "Mistral Nemo   (12B, Apache 2.0)"},
    {"id": "open-mixtral-8x22b",    "display": "Mixtral 8x22B  (most capable free model)"},
    {"id": "codestral-latest",      "display": "Codestral      (code-specialised — may require paid)"},
]

DEFAULT_MODEL = {
    PROVIDER_CLAUDE:  "claude-sonnet-4-6",
    PROVIDER_GEMINI:  "gemini-2.5-flash",
    PROVIDER_GROQ:    "llama-3.3-70b-versatile",
    PROVIDER_MISTRAL: "mistral-small-latest",
}


# ── Config dataclass ─────────────────────────────────────────────────────────

@dataclass
class LLMConfig:
    """
    Holds the user's chosen LLM provider, model, and API key.
    Stored in Streamlit session state as st.session_state['llm_config'].
    Passed to convert_with_llm() and the Phase 5 converter.
    """
    provider:   str = PROVIDER_GEMINI          # default to Gemini (originally hardcoded)
    model_id:   str = "gemini-2.0-flash"
    api_key:    str = ""
    connected:  bool = False                   # True after successful test_connection()
    error_msg:  str = ""

    def is_ready(self) -> bool:
        return bool(self.api_key.strip()) and bool(self.model_id)

    def display_label(self) -> str:
        if self.connected:
            return f"✓ {self.provider} · {self.model_id}"
        if self.is_ready():
            return f"⚙ {self.provider} · {self.model_id} (not tested)"
        return "⚠ Not configured"

    def env_key_name(self) -> str:
        if self.provider == PROVIDER_CLAUDE:
            return "ANTHROPIC_API_KEY"
        if self.provider == PROVIDER_GROQ:
            return "GROQ_API_KEY"
        if self.provider == PROVIDER_MISTRAL:
            return "MISTRAL_API_KEY"
        return "GEMINI_API_KEY"

    def apply_to_env(self):
        """Write the API key to the OS environment for SDK auto-detection."""
        key_name = self.env_key_name()
        if self.api_key:
            os.environ[key_name] = self.api_key


# ── Live model fetching ──────────────────────────────────────────────────────

def fetch_claude_models(api_key: str) -> tuple[list[dict], str]:
    """
    Fetch available Claude models from Anthropic's Models API.
    Returns (model_list, error_message). model_list is empty on error.
    """
    if not api_key.strip():
        return [], "API key is required"

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        response = client.models.list()
        models = []
        for m in response.data:
            model_id = m.id
            # Filter to current generation text models only
            if any(skip in model_id for skip in
                   ["claude-2", "claude-3-haiku", "claude-3-sonnet",
                    "claude-3-opus", "instant"]):
                continue
            display_name = getattr(m, "display_name", model_id)
            models.append({"id": model_id, "display": f"{display_name} ({model_id})"})
        # Sort newest first (Anthropic returns most recent first already)
        if not models:
            return CLAUDE_MODELS_STATIC, ""
        return models, ""

    except ImportError:
        # anthropic SDK not installed — try REST
        return _fetch_claude_models_rest(api_key)
    except Exception as e:
        return CLAUDE_MODELS_STATIC, f"API call failed: {str(e)[:120]}. Showing curated list."


def _fetch_claude_models_rest(api_key: str) -> tuple[list[dict], str]:
    """Fallback: fetch Claude models via plain HTTP (no SDK needed)."""
    import urllib.request
    import json
    try:
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/models",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        models = []
        for m in data.get("data", []):
            model_id = m["id"]
            if any(skip in model_id for skip in ["claude-2", "instant"]):
                continue
            display = m.get("display_name", model_id)
            models.append({"id": model_id, "display": f"{display} ({model_id})"})
        return (models or CLAUDE_MODELS_STATIC), ""
    except Exception as e:
        return CLAUDE_MODELS_STATIC, f"REST call failed: {str(e)[:120]}. Showing curated list."


def fetch_gemini_models(api_key: str) -> tuple[list[dict], str]:
    """
    Fetch available Gemini models using the new google-genai SDK.
    Falls back to the old google-generativeai SDK, then to the static list.
    """
    if not api_key.strip():
        return [], "API key is required"

    # ── Try new SDK first (google-genai) ──────────────────────────────────
    try:
        from google import genai as new_genai
        client = new_genai.Client(api_key=api_key)
        models = []
        for m in client.models.list():
            name = m.name.replace("models/", "") if hasattr(m, "name") else str(m)
            if not name.startswith("gemini"):
                continue
            if any(skip in name for skip in ["embedding", "aqa", "vision"]):
                continue
            display = getattr(m, "display_name", name) or name
            models.append({"id": name, "display": f"{display} ({name})"})
        models.sort(key=lambda x: (
            0 if "flash" in x["id"] else 1 if "pro" in x["id"] else 2,
            x["id"]
        ))
        return (models or GEMINI_MODELS_STATIC), ""
    except ImportError:
        pass  # fall through to old SDK
    except Exception as e:
        return GEMINI_MODELS_STATIC, f"API call failed: {str(e)[:120]}. Showing curated list."

    # ── Fall back to old SDK (google-generativeai) ────────────────────────
    try:
        import google.generativeai as genai_old
        genai_old.configure(api_key=api_key)
        models = []
        for m in genai_old.list_models():
            name = m.name.replace("models/", "")
            if "generateContent" not in (m.supported_generation_methods or []):
                continue
            if any(skip in name for skip in ["embedding", "aqa", "attribution", "vision"]):
                continue
            display = getattr(m, "display_name", name) or name
            models.append({"id": name, "display": f"{display} ({name})"})
        models.sort(key=lambda x: (
            0 if "flash" in x["id"] else 1 if "pro" in x["id"] else 2,
            x["id"]
        ))
        return (models or GEMINI_MODELS_STATIC), ""
    except ImportError:
        return GEMINI_MODELS_STATIC, "Neither google-genai nor google-generativeai is installed. Showing curated list."
    except Exception as e:
        return GEMINI_MODELS_STATIC, f"API call failed: {str(e)[:120]}. Showing curated list."


def fetch_groq_models(api_key: str) -> tuple[list[dict], str]:
    """Fetch available Groq models. Uses openai SDK (openai-compatible endpoint)."""
    if not api_key.strip():
        return [], "API key is required"
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
        resp   = client.models.list()
        models = []
        for m in resp.data:
            mid = m.id
            if any(skip in mid for skip in ["whisper", "guard", "embed"]):
                continue
            models.append({"id": mid, "display": f"{mid}"})
        models.sort(key=lambda x: (0 if "70b" in x["id"] else 1, x["id"]))
        return (models or GROQ_MODELS_STATIC), ""
    except ImportError:
        return GROQ_MODELS_STATIC, "openai package not installed. Run: pip install openai"
    except Exception as e:
        return GROQ_MODELS_STATIC, f"Groq API error: {str(e)[:120]}. Showing curated list."


def fetch_mistral_models(api_key: str) -> tuple[list[dict], str]:
    """Fetch available Mistral models."""
    if not api_key.strip():
        return [], "API key is required"
    try:
        import urllib.request, json
        req = urllib.request.Request(
            "https://api.mistral.ai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        models = []
        for m in data.get("data", []):
            mid = m.get("id", "")
            if not mid or "embed" in mid:
                continue
            models.append({"id": mid, "display": mid})
        models.sort(key=lambda x: x["id"])
        return (models or MISTRAL_MODELS_STATIC), ""
    except Exception as e:
        return MISTRAL_MODELS_STATIC, f"Mistral API error: {str(e)[:120]}. Showing curated list."


def fetch_models(provider: str, api_key: str) -> tuple[list[dict], str]:
    """Unified model fetch — dispatches to the appropriate provider."""
    if provider == PROVIDER_CLAUDE:
        return fetch_claude_models(api_key)
    if provider == PROVIDER_GEMINI:
        return fetch_gemini_models(api_key)
    if provider == PROVIDER_GROQ:
        return fetch_groq_models(api_key)
    if provider == PROVIDER_MISTRAL:
        return fetch_mistral_models(api_key)
    return [], f"Unknown provider: {provider}"


# ── Connection test ──────────────────────────────────────────────────────────

def _test_groq(api_key: str, model_id: str) -> tuple[bool, str]:
    """Test Groq connection using openai-compatible SDK."""
    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
        resp = client.chat.completions.create(
            model=model_id,
            messages=[{"role": "user", "content": "Reply with the single word OK"}],
            max_tokens=8,
        )
        text = resp.choices[0].message.content if resp.choices else ""
        return True, f"Connected · {model_id} · response: {text[:30]}"
    except ImportError:
        return False, "openai package not installed. Run: pip install openai"
    except Exception as e:
        err = str(e)
        if "401" in err or "invalid_api_key" in err.lower():
            return False, f"Invalid API key for Groq. Get a free key at console.groq.com"
        return False, f"Groq error: {err[:150]}"


def _test_mistral(api_key: str, model_id: str) -> tuple[bool, str]:
    """Test Mistral connection."""
    try:
        import urllib.request, json
        body = json.dumps({
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with the single word OK"}],
            "max_tokens": 8,
        }).encode()
        req = urllib.request.Request(
            "https://api.mistral.ai/v1/chat/completions",
            data=body, method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read())
        text = data["choices"][0]["message"]["content"][:30] if data.get("choices") else ""
        return True, f"Connected · {model_id} · response: {text}"
    except Exception as e:
        err = str(e)
        if "401" in err:
            return False, "Invalid API key for Mistral. Get a free key at console.mistral.ai"
        return False, f"Mistral error: {err[:150]}"


def test_connection(config: LLMConfig) -> tuple[bool, str]:
    """
    Send a minimal test message to verify the API key and model are valid.
    Returns (success, message).
    """
    if not config.is_ready():
        return False, "Provider, model, and API key are all required."

    try:
        if config.provider == PROVIDER_CLAUDE:
            return _test_claude(config.api_key, config.model_id)
        if config.provider == PROVIDER_GEMINI:
            return _test_gemini(config.api_key, config.model_id)
        if config.provider == PROVIDER_GROQ:
            return _test_groq(config.api_key, config.model_id)
        if config.provider == PROVIDER_MISTRAL:
            return _test_mistral(config.api_key, config.model_id)
        return False, f"Unknown provider: {config.provider}"
    except Exception as e:
        return False, f"Unexpected error: {e}"


def _test_claude(api_key: str, model_id: str) -> tuple[bool, str]:
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model=model_id,
            max_tokens=16,
            messages=[{"role": "user", "content": "Reply OK"}],
        )
        text = resp.content[0].text if resp.content else ""
        return True, f"Connected · {model_id} · response: {text[:30]}"
    except ImportError:
        return _test_claude_rest(api_key, model_id)
    except Exception as e:
        return False, f"Claude error: {str(e)[:150]}"


def _test_claude_rest(api_key: str, model_id: str) -> tuple[bool, str]:
    import urllib.request, json
    body = json.dumps({
        "model": model_id,
        "max_tokens": 16,
        "messages": [{"role": "user", "content": "Reply OK"}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        method="POST",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        text = data.get("content", [{}])[0].get("text", "")[:30]
        return True, f"Connected · {model_id} · response: {text}"
    except Exception as e:
        return False, f"Claude REST error: {str(e)[:150]}"


def _test_gemini(api_key: str, model_id: str) -> tuple[bool, str]:
    """
    Test Gemini connection. Tries the new google-genai SDK first,
    falls back to old google-generativeai SDK.
    Single attempt only — no retry loop to avoid burning quota on 429s.
    """
    # ── New SDK (google-genai) ────────────────────────────────────────────
    try:
        from google import genai as new_genai
        from google.genai import types as genai_types
        client = new_genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_id,
            contents="Reply with the single word OK",
            config=genai_types.GenerateContentConfig(max_output_tokens=8),
        )
        text = ""
        if hasattr(response, "text"):
            text = (response.text or "")[:30]
        elif hasattr(response, "candidates") and response.candidates:
            text = str(response.candidates[0])[:30]
        return True, f"Connected · {model_id} · response: {text}"
    except ImportError:
        pass  # fall through to old SDK
    except Exception as e:
        err = str(e)
        if "429" in err:
            return False, (
                f"Quota exceeded (429) for model '{model_id}'. "
                f"Try a different model or wait and retry. "
                f"Avoid clicking Test Connection repeatedly as each call uses quota."
            )
        return False, f"Gemini error (new SDK): {err[:150]}"

    # ── Old SDK (google-generativeai) fallback ────────────────────────────
    try:
        import google.generativeai as genai_old
        import google.generativeai.types as genai_old_types
        genai_old.configure(api_key=api_key)
        model = genai_old.GenerativeModel(model_name=model_id)
        config = genai_old_types.GenerationConfig(max_output_tokens=8)
        resp   = model.generate_content("Reply with the single word OK",
                                         generation_config=config)
        text   = (resp.text or "")[:30] if hasattr(resp, "text") else ""
        return True, f"Connected · {model_id} · response: {text}"
    except ImportError:
        return False, (
            "Neither google-genai nor google-generativeai is installed. "
            "Run: pip install google-genai"
        )
    except Exception as e:
        err = str(e)
        if "429" in err:
            return False, (
                f"Quota exceeded (429) for model '{model_id}'. "
                f"Try a different model or wait and retry."
            )
        return False, f"Gemini error (old SDK): {err[:150]}"