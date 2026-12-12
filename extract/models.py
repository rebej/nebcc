"""
The model interface for control extraction, and its backends.

Every backend gets the same three things - the instructions
(extract.prompt.INSTRUCTIONS), one section's prompt, and the JSON schema
(extract.prompt.SCHEMA) - and returns the parsed JSON answer. Validation and
storage happen afterwards in code, the same for every backend, so no vendor
is trusted to decide what is stored.

Backends (choose with --backend or NEBCC_LLM_BACKEND; see docs/extraction.md):

- ``openai-compatible``  HTTP POST to any /v1/chat/completions endpoint: local
  servers (Ollama, llama.cpp server, vLLM, LM Studio) and hosted vendors that
  offer that API. Standard library only.
- ``claude``             Claude through the Anthropic SDK (`uv sync --extra hosted`).
- ``command``            Any local program: the prompt goes to its stdin as
  JSON, the answer comes back on stdout. Use it to plug in a local agent.
- File round trip        Not a backend: `extract prepare` writes tasks,
  anything answers them, `extract import` stores the answers.

This and evals/agents.py (the model under test in the MCP evals) are the only modules that talk to an LLM.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from typing import Protocol

from utils.llm import (  # noqa: F401  (BACKENDS is part of this module's interface)
    BACKENDS,
    CLAUDE_FALLBACK,
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_LOCAL_URL,
    LLMError,
    anthropic_client,
    backend_config,
    post_chat,
)


class Model(Protocol):
    name: str  # recorded with every run and control: "<backend>:<model>"

    def propose(self, system: str, prompt: str, schema: dict) -> dict: ...


class ModelError(LLMError):
    pass


def parse_json_answer(text: str) -> dict:
    """The JSON object in a model's text answer, tolerating code fences or prose around it."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
    raise ModelError(f"answer is not JSON: {text[:120]!r}")


class OpenAICompatibleModel:
    """Any server implementing POST {base_url}/chat/completions (OpenAI chat format)."""

    def __init__(self, model: str, base_url: str = DEFAULT_LOCAL_URL, api_key: str | None = None,
                 timeout: float = 600.0, structured: bool = True):  # fmt: skip
        if not model:
            raise ModelError("the openai-compatible backend needs --model (e.g. qwen2.5:14b for Ollama)")
        self.model, self.base_url, self.api_key = model, base_url.rstrip("/"), api_key
        self.timeout, self.structured = timeout, structured
        self.name = f"openai-compatible:{model}"

    def _post(self, body: dict) -> dict:
        return post_chat(self.base_url, self.api_key, body, self.timeout, ModelError)

    def propose(self, system: str, prompt: str, schema: dict) -> dict:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system + "\n\nJSON schema:\n" + json.dumps(schema)},
                {"role": "user", "content": prompt},
            ],
        }
        if self.structured:  # constrained decoding where the server supports it
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "controls", "schema": schema, "strict": True},
            }
        try:
            data = self._post(body)
        except ModelError as e:
            if not self.structured or "HTTP 4" not in str(e):
                raise
            self.structured = False  # server rejects response_format: fall back to the schema in the prompt
            body.pop("response_format")
            data = self._post(body)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise ModelError(f"unexpected response shape: {str(data)[:200]}") from e
        if choice.get("finish_reason") == "length":
            raise ModelError("answer cut off at the length limit")
        return parse_json_answer(text or "")


class ClaudeModel:
    """Claude via the Anthropic SDK, with structured output so the answer always parses."""

    def __init__(self, model: str = DEFAULT_CLAUDE_MODEL, effort: str = "high"):
        self.client = anthropic_client(ModelError)
        self.model, self.effort = model, effort
        self.name = f"claude:{model}"

    def propose(self, system: str, prompt: str, schema: dict) -> dict:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            # The instructions are identical for every section: cache them.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            **CLAUDE_FALLBACK,
        )
        if response.stop_reason == "refusal":
            raise ModelError(f"model declined: {getattr(response.stop_details, 'category', None)}")
        if response.stop_reason == "max_tokens":
            raise ModelError("answer cut off at max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ModelError("no text in the answer")
        return json.loads(text)


class CommandModel:
    """
    A local program as the model. Its stdin gets one JSON object
    {"instructions": ..., "prompt": ..., "schema": ...}; its stdout must contain
    the JSON answer (code fences or surrounding prose are tolerated).
    """

    def __init__(self, command: str, label: str | None = None, timeout: float = 900.0):
        if not command:
            raise ModelError("the command backend needs --command")
        self.argv = shlex.split(command)
        self.timeout = timeout
        self.name = f"command:{label or os.path.basename(self.argv[0])}"

    def propose(self, system: str, prompt: str, schema: dict) -> dict:
        payload = json.dumps({"instructions": system, "prompt": prompt, "schema": schema})
        try:
            proc = subprocess.run(self.argv, input=payload, capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ModelError(f"command failed: {e}") from e
        if proc.returncode != 0:
            raise ModelError(f"command exited {proc.returncode}: {proc.stderr.strip()[:200]}")
        return parse_json_answer(proc.stdout)


def make_model(backend: str | None = None, model: str | None = None, base_url: str | None = None,
               api_key_env: str | None = None, command: str | None = None, label: str | None = None,
               effort: str = "high") -> Model:  # fmt: skip
    """Build a backend from arguments, falling back to NEBCC_LLM_* environment variables."""
    try:
        c = backend_config("NEBCC_LLM_", "openai-compatible", backend, model, base_url, api_key_env, command, label)
    except LLMError as e:
        raise ModelError(str(e)) from e
    if c.backend == "openai-compatible":
        return OpenAICompatibleModel(c.model, c.base_url, c.api_key)
    if c.backend == "claude":
        return ClaudeModel(c.model, effort)
    return CommandModel(c.command, c.label)
