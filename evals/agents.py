"""
The model under test: anything that can answer a question by calling tools.

Every backend gets the same things - the server's instructions, the user's
question, the tool list from the MCP server, and a call_tool function - and
returns a Transcript: each tool call with its result, the final answer and the
token usage. Grading happens afterwards in code (evals/graders.py), the same for
every backend.

Backends (choose with --backend or NEBCC_EVAL_BACKEND):

- ``claude``             Claude through the Anthropic SDK (`uv sync --extra hosted`).
- ``openai-compatible``  POST /v1/chat/completions with function tools: local servers (Ollama,
  llama.cpp server, vLLM, LM Studio) and hosted vendors offering that API. Standard library only.
- ``command``            Any local program, speaking JSON lines on stdin/stdout:
    harness -> {"type": "start", "instructions": ..., "prompt": ..., "tools": [...]}
    program -> {"type": "call", "name": ..., "args": {...}}
    harness -> {"type": "result", "text": ..., "is_error": false}
    program -> {"type": "final", "text": ..., "usage": {...}}      (usage optional)
  Use it to plug in an agent framework, or the scripted baseline in evals/scripted_agent.py.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Protocol

from utils.llm import (
    CLAUDE_FALLBACK,
    DEFAULT_CLAUDE_MODEL,
    DEFAULT_LOCAL_URL,
    LLMError,
    anthropic_client,
    backend_config,
    post_chat,
)

SYSTEM = (
    "You answer building-code questions for people in New England, using only the tools provided. "
    "The server's instructions follow.\n\n"
)

CallTool = Callable[[str, dict], tuple[str, bool]]


@dataclass
class ToolCall:
    name: str
    args: dict
    result: str
    is_error: bool


@dataclass
class Transcript:
    model: str
    answer: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)  # input_tokens, output_tokens, ...
    seconds: float = 0.0
    error: str = ""  # the run did not finish: refusal, cut off, too many turns, backend failure

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Transcript:
        return cls(**{**d, "calls": [ToolCall(**c) for c in d.get("calls", [])]})


class Agent(Protocol):
    name: str  # "<backend>:<model>", recorded with every run

    def run(self, instructions: str, prompt: str, tools: list[dict], call_tool: CallTool) -> Transcript: ...


class AgentError(LLMError):
    pass


def _add(usage: dict, **counts) -> None:
    for k, v in counts.items():
        if v:
            usage[k] = usage.get(k, 0) + int(v)


class ClaudeAgent:
    """Claude with the MCP tools as client tools, in a manual tool-use loop."""

    def __init__(self, model: str = DEFAULT_CLAUDE_MODEL, effort: str = "high", max_turns: int = 20):
        self.client = anthropic_client(AgentError)
        self.model, self.effort, self.max_turns = model, effort, max_turns
        self.name = f"claude:{model}"

    def run(self, instructions: str, prompt: str, tools: list[dict], call_tool: CallTool) -> Transcript:
        t = Transcript(self.name)
        start = time.monotonic()
        specs = [{"name": x["name"], "description": x["description"], "input_schema": x["input_schema"]} for x in tools]
        messages: list = [{"role": "user", "content": prompt}]
        for _ in range(self.max_turns):
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                # Tools and instructions are the same for every case: cache them.
                system=[{"type": "text", "text": SYSTEM + instructions, "cache_control": {"type": "ephemeral"}}],
                tools=specs,
                messages=messages,
                output_config={"effort": self.effort},
                # Each turn resends the conversation so far (tool results included): cache it as it grows.
                cache_control={"type": "ephemeral"},
                **CLAUDE_FALLBACK,
            )
            u = response.usage
            _add(t.usage, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                 cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0),
                 cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0))  # fmt: skip
            if response.stop_reason == "refusal":
                t.error = f"model declined: {getattr(response.stop_details, 'category', None)}"
                break
            if response.stop_reason == "max_tokens":
                t.error = "answer cut off at max_tokens"
                break
            # The whole assistant turn goes back unchanged (thinking blocks included).
            messages.append({"role": "assistant", "content": response.content})
            uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not uses:
                t.answer = "\n".join(b.text for b in response.content if b.type == "text").strip()
                break
            results = []
            for b in uses:
                text, is_error = call_tool(b.name, dict(b.input))
                t.calls.append(ToolCall(b.name, dict(b.input), text, is_error))
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": is_error})
            messages.append({"role": "user", "content": results})
        else:
            t.error = f"no answer after {self.max_turns} turns"
        t.seconds = round(time.monotonic() - start, 1)
        return t


class OpenAICompatibleAgent:
    """Any server implementing POST {base_url}/chat/completions with function tools (OpenAI chat format)."""

    def __init__(self, model: str, base_url: str = DEFAULT_LOCAL_URL, api_key: str | None = None,
                 timeout: float = 600.0, max_turns: int = 20):  # fmt: skip
        if not model:
            raise AgentError("the openai-compatible backend needs --model (e.g. qwen2.5:14b for Ollama)")
        self.model, self.base_url, self.api_key = model, base_url.rstrip("/"), api_key
        self.timeout, self.max_turns = timeout, max_turns
        self.name = f"openai-compatible:{model}"

    def _post(self, body: dict) -> dict:
        return post_chat(self.base_url, self.api_key, body, self.timeout, AgentError)

    def run(self, instructions: str, prompt: str, tools: list[dict], call_tool: CallTool) -> Transcript:
        t = Transcript(self.name)
        start = time.monotonic()
        specs = [{"type": "function", "function": {"name": x["name"], "description": x["description"],
                                                   "parameters": x["input_schema"]}} for x in tools]  # fmt: skip
        messages: list = [{"role": "system", "content": SYSTEM + instructions}, {"role": "user", "content": prompt}]
        try:
            for _ in range(self.max_turns):
                data = self._post({"model": self.model, "messages": messages, "tools": specs})
                choice = data["choices"][0]
                msg = choice["message"]
                u = data.get("usage") or {}
                _add(t.usage, input_tokens=u.get("prompt_tokens"), output_tokens=u.get("completion_tokens"))
                if choice.get("finish_reason") == "length":
                    t.error = "answer cut off at the length limit"
                    break
                calls = msg.get("tool_calls") or []
                messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
                if not calls:
                    t.answer = (msg.get("content") or "").strip()
                    break
                for c in calls:
                    name = c["function"]["name"]
                    try:
                        args = json.loads(c["function"].get("arguments") or "{}")
                    except json.JSONDecodeError:
                        text, is_error, args = "arguments are not valid JSON", True, {}
                    else:
                        text, is_error = call_tool(name, args)
                    t.calls.append(ToolCall(name, args, text, is_error))
                    messages.append({"role": "tool", "tool_call_id": c.get("id", ""), "content": text})
            else:
                t.error = f"no answer after {self.max_turns} turns"
        except (AgentError, KeyError, IndexError, TypeError) as e:
            t.error = f"backend failed: {e}"
        t.seconds = round(time.monotonic() - start, 1)
        return t


class CommandAgent:
    """A local program as the agent, speaking the JSON-lines protocol in the module docstring."""

    def __init__(self, command: str, label: str | None = None, timeout: float = 900.0, max_calls: int = 50):
        if not command:
            raise AgentError("the command backend needs --command")
        self.argv = shlex.split(command)
        self.timeout, self.max_calls = timeout, max_calls
        self.name = f"command:{label or os.path.basename(self.argv[-1])}"

    def run(self, instructions: str, prompt: str, tools: list[dict], call_tool: CallTool) -> Transcript:
        t = Transcript(self.name)
        start = time.monotonic()
        proc = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        try:
            send({"type": "start", "instructions": instructions, "prompt": prompt, "tools": tools})
            while True:
                if time.monotonic() - start > self.timeout:
                    t.error = f"no answer within {self.timeout:.0f} s"
                    break
                line = proc.stdout.readline()
                if not line:
                    t.error = f"command ended without an answer (exit {proc.poll()})"
                    break
                msg = json.loads(line)
                if msg.get("type") == "final":
                    t.answer = (msg.get("text") or "").strip()
                    _add(t.usage, **(msg.get("usage") or {}))
                    break
                if msg.get("type") != "call":
                    t.error = f"unexpected message from command: {line[:120]!r}"
                    break
                if len(t.calls) >= self.max_calls:
                    t.error = f"more than {self.max_calls} tool calls"
                    break
                args = msg.get("args") or {}
                text, is_error = call_tool(msg.get("name", ""), args)
                t.calls.append(ToolCall(msg.get("name", ""), args, text, is_error))
                send({"type": "result", "text": text, "is_error": is_error})
        except (OSError, json.JSONDecodeError) as e:
            t.error = f"command failed: {e}"
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        t.seconds = round(time.monotonic() - start, 1)
        return t


def make_agent(backend: str | None = None, model: str | None = None, base_url: str | None = None,
               api_key_env: str | None = None, command: str | None = None, label: str | None = None,
               effort: str = "high") -> Agent:  # fmt: skip
    """Build a backend from arguments, falling back to NEBCC_EVAL_* environment variables."""
    try:
        c = backend_config("NEBCC_EVAL_", "claude", backend, model, base_url, api_key_env, command, label)
    except LLMError as e:
        raise AgentError(str(e)) from e
    if c.backend == "claude":
        return ClaudeAgent(c.model, effort)
    if c.backend == "openai-compatible":
        return OpenAICompatibleAgent(c.model, c.base_url, c.api_key)
    return CommandAgent(c.command, c.label)
