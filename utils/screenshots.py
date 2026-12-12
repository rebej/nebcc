"""Terminal screenshots for the documentation, as SVG (docs/images/).

Each shot runs one command on the local database and draws its output in a terminal frame. Output that quotes
code text is removed before drawing, and each removal is marked, so the committed images hold no code text
(docs/licensing.md): `code text:` and `quote:` blocks, and the short locator snippets in snapshot warnings.

Run with `just screenshots` after the data in CONTRIBUTING.md is loaded.
"""

from __future__ import annotations

import html
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "images"

# (file, title, shell command shown and run, max lines kept)
SHOTS = [
    ("resolve", "Which code applies, and why", 'just resolve --date 2025-03-01 "15 Jenkins Rd, Bedford, NH 03110"', 44),
    ("snapshot", "The effective code: base, state and town layers",
     "just snapshot NH-BEDFORD --code residential --date 2025-03-01", 40),
    ("amendments", "What the state and the town changed",
     "just amendments-view NH-BEDFORD --code residential --date 2025-03-01", 60),
    ("check-project", "Automated control tests on a project",
     "just check-project examples/bedford-pv-basement.toml", 80),
    ("boston-str", "Another state, another answer", "just check-project examples/boston-short-term-rental.toml", 60),
    ("coverage", "Every town gets a snapshot or an explicit reason", "just coverage --date 2025-12-01", 16),
    ("guarantees", "What lasts: tests on every state, earlier snapshots still valid",
     "just amendments-expect && just controls snapshot MA-BOSTON/residential/2025-03-01/044a82ec7b13 | tail -1"
     " && just controls snapshot MA-BOSTON/residential/2025-03-01 | tail -1", 20),
]  # fmt: skip

_BLOCK = re.compile(r"^(\s*)(code text|quote):")
_NEAR = re.compile(r"near '[^']*'", re.S)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def redact(text: str) -> str:
    """Remove the parts of a command's output that quote code text, and mark each removal."""
    text = _NEAR.sub("near […]", _ANSI.sub("", text))
    out, skip_indent = [], None
    for line in text.splitlines():
        if skip_indent is not None:
            if line.strip() and len(line) - len(line.lstrip()) > skip_indent:
                continue
            skip_indent = None
        m = _BLOCK.match(line)
        if m:
            skip_indent = len(m.group(1))
            out.append(f"{m.group(1)}[{m.group(2)}: not shown, code text stays local]")
            continue
        out.append(line)
    return "\n".join(out)


def capture(command: str) -> str:
    res = subprocess.run(command, shell=True, cwd=ROOT, capture_output=True, text=True)
    noise = ("uv run python -m ", "error: Recipe ")  # just's echo of the recipe, and its note on a failing exit
    lines = [ln for ln in (res.stdout + res.stderr).splitlines() if not ln.startswith(noise)]
    return "\n".join(lines)


COLORS = {
    "FAIL": "#f28b82", "PASS": "#81c995", "WAIVED": "#8ab4f8", "NEEDS DATA": "#fdd663", "N/A": "#9aa0a6",
    "warning:": "#fdd663", "ok": "#81c995",
}  # fmt: skip
_COLORED = re.compile(r"^(FAIL|PASS|WAIVED|NEEDS DATA|N/A)\b|\b(warning:)|: (ok)$")

CHAR_W, LINE_H, PAD, BAR = 8.4, 18, 16, 30


def _line_svg(line: str, y: float) -> str:
    m = _COLORED.search(line)
    if not m:
        return f'<text x="{PAD}" y="{y}" xml:space="preserve">{html.escape(line)}</text>'
    word = next(g for g in m.groups() if g)
    a, b = m.start(m.lastindex), m.end(m.lastindex)
    parts = (
        html.escape(line[:a]) + f'<tspan fill="{COLORS[word]}" font-weight="bold">{html.escape(line[a:b])}</tspan>'
        + html.escape(line[b:])
    )  # fmt: skip
    return f'<text x="{PAD}" y="{y}" xml:space="preserve">{parts}</text>'


def svg(title: str, command: str, body: str, max_lines: int) -> str:
    lines = body.splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"… {len(lines) - max_lines} more lines"]
    prompts = [f"$ {c}" for c in command.split(" && ")]  # one prompt line per chained command
    shown = prompts + lines
    width = int(max(len(s) for s in shown + [title]) * CHAR_W + 2 * PAD)
    height = int(BAR + PAD + len(shown) * LINE_H + PAD)
    rows = [
        f'<text x="{PAD}" y="{BAR + PAD + 12 + i * LINE_H}" fill="#81c995" xml:space="preserve">{html.escape(p)}</text>'
        for i, p in enumerate(prompts)
    ]
    rows += [_line_svg(s, BAR + PAD + 12 + (len(prompts) + i) * LINE_H) for i, s in enumerate(lines)]
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}">',
            f'<rect width="{width}" height="{height}" rx="8" fill="#202124"/>',
            f'<rect width="{width}" height="{BAR}" rx="8" fill="#3c4043"/>',
            f'<rect y="{BAR - 8}" width="{width}" height="8" fill="#3c4043"/>',
            '<circle cx="18" cy="15" r="5" fill="#f28b82"/><circle cx="36" cy="15" r="5" fill="#fdd663"/>'
            '<circle cx="54" cy="15" r="5" fill="#81c995"/>',
            f'<text x="{width / 2}" y="20" fill="#bdc1c6" text-anchor="middle" '
            f'font-family="sans-serif" font-size="13">{html.escape(title)}</text>',
            '<g font-family="DejaVu Sans Mono, Menlo, Consolas, monospace" font-size="14" fill="#e8eaed">',
            *rows,
            "</g>",
            "</svg>",
        ]
    )


def main(names: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, title, command, max_lines in SHOTS:
        if names and name not in names:
            continue
        body = redact(capture(command))
        (OUT / f"{name}.svg").write_text(svg(title, command, body, max_lines) + "\n")
        print(f"wrote docs/images/{name}.svg ({len(body.splitlines())} lines)")


if __name__ == "__main__":
    main(sys.argv[1:])
