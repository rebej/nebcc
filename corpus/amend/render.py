"""
Render an amendment history (view.py) as terminal text or as one HTML page.

Both show code text from your local corpus. The HTML page is written under
data/, which is never committed.
"""

from __future__ import annotations

import html
import re
import textwrap

import click

from ..snapshot_builder import number_key
from .view import History, Layer, word_diff

VERB = {"add": "added", "replace": "replaced", "append": "appended to", "substitute": "edited", "delete": "deleted"}


def _span(numbers: list[str]) -> str:
    numbers = sorted(numbers, key=number_key)
    if len(numbers) <= 4:
        return ", ".join(numbers)
    return f"{len(numbers)} sections, {numbers[0]} … {numbers[-1]}"


def items(layer: Layer) -> list[tuple[str, list[tuple[str, list[str]]]]]:
    """A layer's operations grouped by amendment item (source_ref), then by operation, in first-seen order."""
    grouped: dict[str, dict[str, list[str]]] = {}  # insertion order: first appearance of each item
    for o in layer.ops:
        grouped.setdefault(o.source_ref or "(no reference)", {}).setdefault(o.operation, []).append(o.target_number)
    return [(ref, list(by_op.items())) for ref, by_op in grouped.items()]


def _header(h: History) -> list[str]:
    s = h.snapshot
    chain = " → ".join(f"{layer.name} ({layer.origin}{f', {len(layer.ops)} operations' if layer.ops else ''})"
                       for layer in h.layers)  # fmt: skip
    return [
        f"{s.jurisdiction_id} {s.code_type} code on {s.as_of}: snapshot {s.id} {s.label}",
        f"layers: {chain}",
        f"replaying the layers reproduces the snapshot's Merkle root {s.merkle_root[:12]}",
    ]


def print_summary(h: History) -> None:
    for i, line in enumerate(_header(h)):
        click.secho(line, bold=i == 0)
    counts: dict[str, int] = {}
    for c in h.changes():
        counts[c.kind] = counts.get(c.kind, 0) + 1
    click.echo("net change from the base: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())))
    for layer in h.layers[1:]:
        click.echo()
        click.secho(
            f"{layer.origin.upper()}  {layer.name}", bold=True, fg="blue" if layer.origin == "state" else "green"
        )
        if layer.citation:
            click.echo(textwrap.fill(layer.citation, 100, initial_indent="  ", subsequent_indent="  "))
        for ref, ops in items(layer):
            what = "; ".join(f"{VERB.get(op, op)} {_span(nums)}" for op, nums in ops)
            click.echo(textwrap.fill(f"{ref}: {what}", 100, initial_indent="  ", subsequent_indent="      "))
        for w in layer.warnings:
            click.secho(textwrap.fill(f"warning: {w}", 100, initial_indent="  ", subsequent_indent="    "), fg="yellow")
    click.echo()
    click.echo("Show one section's history: add its number, e.g. R303.7. --html writes every change to one page.")


CONTEXT_WORDS = 12
BASE_CHARS = 700


def _marked(runs, full: bool = False) -> str:
    """The diff as plain text with [-removed-] and {+added+} markers.

    Unless full, unchanged stretches keep CONTEXT_WORDS words on each side of a change and the rest becomes " … ".
    """
    out = []
    for i, (tag, t) in enumerate(runs):
        if tag != "same":
            out.append(f"[-{t}-]" if tag == "del" else f"{{+{t}+}}")
            continue
        words = t.split(" ")
        if full or len(words) <= 2 * CONTEXT_WORDS + 1:
            out.append(t)
            continue
        head = " ".join(words[:CONTEXT_WORDS]) if i > 0 else ""
        tail = " ".join(words[-CONTEXT_WORDS:]) if i < len(runs) - 1 else ""
        out.append(
            f"{head} … {tail}".strip() if i not in (0, len(runs) - 1) else (f"… {tail}" if i == 0 else f"{head} …")
        )
    return "".join(out)


def _colour(wrapped: str) -> str:
    """Colour the markers after wrapping, so escape codes do not count toward the line width."""
    wrapped = re.sub(r"\[-(.*?)-\]", lambda m: click.style(m.group(0), fg="red"), wrapped, flags=re.S)
    return re.sub(r"\{\+(.*?)\+\}", lambda m: click.style(m.group(0), fg="green"), wrapped, flags=re.S)


def print_section(h: History, number: str, full: bool = False) -> None:
    versions = h.versions(number)
    if all(s is None for _, s in versions):
        raise click.ClickException(f"{number} is in no layer of snapshot {h.snapshot.id}")
    click.secho(_header(h)[0], bold=True)
    ops = h.ops_for(number)
    if not ops:
        _, s = versions[-1]
        click.echo(f"{number} is unamended: the {h.layers[0].name} text applies as published.")
        return
    prev = None
    for layer, sec in versions:
        touched = [op for lay, op in ops if lay is layer]
        if layer.origin != "base" and not touched:
            continue
        click.echo()
        click.secho(f"{layer.origin.upper()}  {layer.name}", bold=True)
        for op in touched:
            line = f"{VERB.get(op.operation, op.operation)} by {op.source_ref or 'an unreferenced operation'}"
            click.echo(textwrap.fill(line + (f" ({op.note})" if op.note else ""), 100, initial_indent="  ",
                                     subsequent_indent="    "))  # fmt: skip
        if sec is None:
            click.echo("  (not in this layer)" if prev is None else "  (deleted)")
        else:
            title = f"{number}  {sec.title or ''}".rstrip()
            if prev is not None:
                body = _marked(word_diff(prev.text, sec.text), full)
            elif full or len(sec.text) <= BASE_CHARS:
                body = sec.text
            else:
                body = sec.text[:BASE_CHARS].rsplit(" ", 1)[0] + " … (--full prints the whole text)"
            click.secho("  " + title, bold=True)
            click.echo(_colour(textwrap.fill(body, 100, initial_indent="  ", subsequent_indent="  ")))
        prev = sec
    click.echo()
    click.echo(
        "[-removed-] {+added+} compared with the layer before" + ("." if full else "; … is unchanged text (--full).")
    )


def _html_diff(runs) -> str:
    out = []
    for tag, text in runs:
        t = html.escape(text)
        out.append(t if tag == "same" else f"<del>{t}</del>" if tag == "del" else f"<ins>{t}</ins>")
    return "".join(out)


def page(h: History) -> str:
    """One self-contained page: the summary, then every added or changed section with its history."""
    head = "".join(f"<p>{html.escape(x)}</p>" for x in _header(h)[1:])
    parts = []
    for layer in h.layers[1:]:
        rows = "".join(
            f"<tr><td>{html.escape(ref)}</td><td>"
            + "; ".join(f"{VERB.get(op, op)} {html.escape(_span(nums))}" for op, nums in ops)
            + "</td></tr>"
            for ref, ops in items(layer)
        )
        parts.append(f"<h2 class='{layer.origin}'>{layer.origin} · {html.escape(layer.name)}</h2>"
                     f"<p class='cite'>{html.escape(layer.citation or '')}</p><table>{rows}</table>")  # fmt: skip
    for c in h.changes():
        if c.kind == "deleted":
            continue
        cols, prev = [], None
        for layer, sec in h.versions(c.number):
            if sec is None and prev is None:
                cols.append(f"<td class='none'>{html.escape(layer.name)}: not present</td>")
            elif sec is None:
                cols.append(f"<td class='none'>{html.escape(layer.name)}: deleted</td>")
            else:
                body = html.escape(sec.text) if prev is None else _html_diff(word_diff(prev.text, sec.text))
                refs = "; ".join(html.escape(op.source_ref or "") for lay, op in c.by if lay is layer)
                cols.append(f"<td><div class='layer {layer.origin}'>{html.escape(layer.name)}"
                            f"{f' · {refs}' if refs else ''}</div>{body}</td>")  # fmt: skip
            prev = sec
        title = next((s.title for _, s in reversed(h.versions(c.number)) if s and s.title), "")
        parts.append(f"<h3 id='{html.escape(c.number)}'>{html.escape(c.number)} {html.escape(title or '')}"
                     f" <small>{c.kind}</small></h3><table class='diff'><tr>{''.join(cols)}</tr></table>")  # fmt: skip
    deleted = [c.number for c in h.changes() if c.kind == "deleted"]
    if deleted:
        parts.append(f"<h3>Deleted ({len(deleted)})</h3><p class='deleted'>{html.escape(', '.join(deleted))}</p>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(h.snapshot.label)}: amendments</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 1400px; margin: 2rem auto; padding: 0 1rem; color: #1f2328; }}
h1 {{ font-size: 1.4rem; }} h2 {{ margin-top: 2rem; text-transform: capitalize; }} h3 small {{ color: #666; }}
table {{ border-collapse: collapse; width: 100%; }}
td {{ vertical-align: top; padding: .5rem; border: 1px solid #ddd; }}
table.diff td {{ width: 33%; white-space: pre-wrap; }} td.none {{ color: #888; font-style: italic; }}
del {{ background: #ffd7d5; color: #82071e; }} ins {{ background: #ccffd8; color: #055d20; text-decoration: none; }}
.layer {{ font-size: .8rem; font-weight: 600; margin-bottom: .3rem; }} .state {{ color: #0550ae; }}
.town {{ color: #1a7f37; }} .cite {{ color: #555; }} .deleted {{ font-size: .85rem; color: #555; }}
</style></head><body>
<h1>{html.escape(_header(h)[0])}</h1>{head}
<p>Code text from your local corpus. Not for publication; the building official decides what applies.</p>
{''.join(parts)}
</body></html>
"""
