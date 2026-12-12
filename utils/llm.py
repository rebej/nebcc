"""
What the two model-facing modules share: extract/models.py (a model that proposes controls) and
evals/agents.py (a model that answers questions with the MCP tools). Each keeps its own interface; this holds
the backend names, defaults, configuration from the environment, the Claude client and the OpenAI-compatible
HTTP call.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

BACKENDS = ("claude", "openai-compatible", "command")
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
DEFAULT_LOCAL_URL = "http://localhost:11434/v1"  # Ollama's OpenAI-compatible endpoint

# If a safety classifier declines, the API retries on a fallback model in the same call.
CLAUDE_FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


class LLMError(Exception):
    """A backend could not be built or did not answer."""


@dataclass
class BackendConfig:
    backend: str
    model: str
    base_url: str
    api_key: str | None
    command: str
    label: str | None


def backend_config(prefix: str, default_backend: str, backend=None, model=None, base_url=None, api_key_env=None,
                   command=None, label=None) -> BackendConfig:  # fmt: skip
    """Arguments win; otherwise the {prefix}BACKEND, MODEL, BASE_URL, API_KEY_ENV and COMMAND variables.

    API_KEY_ENV names the variable that holds the key, so the key itself never appears on a command line."""
    env = os.environ.get
    backend = backend or env(prefix + "BACKEND") or default_backend
    if backend not in BACKENDS:
        raise LLMError(f"unknown backend {backend!r}; choose one of {', '.join(BACKENDS)}")
    model = model or env(prefix + "MODEL") or ""
    key_var = api_key_env or env(prefix + "API_KEY_ENV")
    return BackendConfig(
        backend=backend,
        model=model or (DEFAULT_CLAUDE_MODEL if backend == "claude" else ""),
        base_url=(base_url or env(prefix + "BASE_URL") or DEFAULT_LOCAL_URL).rstrip("/"),
        api_key=env(key_var) if key_var else None,
        command=command or env(prefix + "COMMAND") or "",
        label=label or model or None,
    )


def anthropic_client(error: type[Exception] = LLMError):
    """An Anthropic client: ANTHROPIC_API_KEY or an `ant auth login` profile."""
    try:
        import anthropic
    except ImportError as e:  # optional dependency
        raise error("the claude backend needs the anthropic package: uv sync --extra dev --extra hosted") from e
    return anthropic.Anthropic()


def post_chat(base_url: str, api_key: str | None, body: dict, timeout: float, error: type[Exception] = LLMError):
    """POST {base_url}/chat/completions and return the parsed JSON; HTTP and network failures raise `error`."""
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"} | ({"Authorization": f"Bearer {api_key}"} if api_key else {}),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise error(f"HTTP {e.code} from {base_url}: {e.read()[:200]!r}") from e
    except urllib.error.URLError as e:
        raise error(f"cannot reach {base_url}: {e.reason}") from e
