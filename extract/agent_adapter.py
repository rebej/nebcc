"""
Adapter for the ``command`` backend: turns the backend's JSON payload into one
plain-text prompt and runs a non-interactive agent CLI on it.

    python -m extract.cli run IBC-2021 --chapter 8 --backend command \\
        --command "python -m extract.agent_adapter <agent command and flags>"

The agent command gets the prompt on stdin and must print the JSON answer;
everything after ``extract.agent_adapter`` is the agent's own command line.
See docs/extraction.md for examples.
"""

from __future__ import annotations

import json
import subprocess
import sys


def to_text(payload: dict) -> str:
    return (
        f"{payload['instructions']}\n\nJSON schema for your answer:\n{json.dumps(payload['schema'])}\n\n"
        f"{payload['prompt']}\n\nReply with the JSON object only: no prose, no code fences."
    )


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m extract.agent_adapter <agent command...>", file=sys.stderr)
        return 2
    proc = subprocess.run(argv, input=to_text(json.load(sys.stdin)), capture_output=True, text=True)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
