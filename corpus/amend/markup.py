"""
Apply a marked-up section (strikethrough deleted, underline inserted) to the base text it was printed from.

The marked-up copy may differ from the base in small ways (hyphenation, spacing, an older printing), so the
deleted and kept tokens are aligned to the base before the change is applied.
"""

from __future__ import annotations

import difflib
import re

from utils.hashing import normalize_text

TOKEN_RE = re.compile(r"\w+|[^\w\s]")


def _norm_token(t: str) -> str:
    return normalize_text(t).lower()


def _deleted_span(to_base: dict[int, int], start: int, end: int, n: int) -> tuple[int, int, bool] | None:
    """Base token range for deleted reprint tokens [start, end): exact if every token aligned in order,
    approximate if most did and the range is about the same length."""
    idx = [to_base.get(i) for i in range(start, end)]
    if None not in idx and idx == list(range(idx[0], idx[0] + len(idx))):
        return idx[0], idx[-1], True
    mapped = [x for x in idx if x is not None]
    if len(mapped) < max(2, len(idx) // 2) or mapped != sorted(mapped):
        return None
    lead = next(i for i, x in enumerate(idx) if x is not None)
    trail = next(i for i, x in enumerate(reversed(idx)) if x is not None)
    first, last = max(0, mapped[0] - lead), min(n - 1, mapped[-1] + trail)
    if not 0.7 <= (last - first + 1) / len(idx) <= 1.4:
        return None
    return first, last, False


def _align(old: list[str], base: list[str], passes: int = 3, min_block: int = 3) -> dict[int, int]:
    """Map reprint token index -> base token index. The first pass keeps order; later passes align
    what is left over, so blocks the two texts hold in a different order still match."""
    to_base: dict[int, int] = {}
    freq: dict[str, int] = {}
    for t in base:
        freq[t] = freq.get(t, 0) + 1
    for n in range(passes):
        rest_old = [i for i in range(len(old)) if i not in to_base]
        used = set(to_base.values())
        rest_base = [j for j in range(len(base)) if j not in used]
        if not rest_old or not rest_base:
            break
        sm = difflib.SequenceMatcher(None, [old[i] for i in rest_old], [base[j] for j in rest_base], autojunk=False)
        added = 0
        for blk in sm.get_matching_blocks():
            if n and (blk.size < min_block or not any(freq[base[rest_base[blk.b + k]]] <= 2 for k in range(blk.size))):
                continue  # leftovers: only runs long and distinctive enough not to be chance ("NA NA NA")
            for k in range(blk.size):
                to_base[rest_old[blk.a + k]] = rest_base[blk.b + k]
            added += blk.size
        if not added:
            break
    return to_base


def _solid_run(to_base: dict[int, int], side: range, base: list[str], freq: dict[str, int]) -> bool:
    """The aligned reprint words on one side of an insertion: at least three in a row that map to
    consecutive base words, one of them distinctive (at most twice in the base)."""
    run: list[int] = []
    for i in side:
        if i not in to_base:
            if run:
                break
            continue
        if run and to_base[i] != run[-1] + (1 if side.step > 0 else -1):
            break
        run.append(to_base[i])
    return len(run) >= 3 and any(freq[base[j]] <= 2 for j in run)


def _squash(text: str) -> str:
    return "".join(_norm_token(t) for t in TOKEN_RE.findall(text))


def _starts_with(text: str, prefix: str) -> bool:
    """text begins with prefix, ignoring spaces, case and typography."""
    want = _squash(prefix)
    if not want:
        return True
    got = "".join(ch for ch in normalize_text(text[: len(prefix) * 2 + 8]).lower() if not ch.isspace())
    return got.startswith(want)


def apply_markup(base: str, segments: list[tuple[str, str]], title: str | None = None) -> tuple[str, list[str]]:
    """
    Apply a marked-up reprint of a section to its base text.

    ``segments`` is the reprint as [(kind, text)] with kind "eq", "del" or "ins".
    The reprint's old wording (eq + del) is aligned word by word with the base,
    so a partial reprint ("remainder of section unchanged") or small wording
    differences still place each change. Words the reprint has in a different
    order (a table whose footnotes come first in the base) are aligned in a
    second pass. ``title`` is the base section title: an insertion it already
    holds is not reported. Returns the new text and a list of changes that could
    not be placed.
    """
    old: list[str] = []  # reprint's old-wording tokens
    groups: list[list] = []  # [old_start, old_end, inserted text]
    open_group = None
    for kind, text in segments:
        if kind == "eq":
            if text.strip():
                open_group = None
            old.extend(TOKEN_RE.findall(text))
            continue
        if open_group is None:
            open_group = [len(old), len(old), ""]
            groups.append(open_group)
        if kind == "del":
            old.extend(TOKEN_RE.findall(text))
            open_group[1] = len(old)
        else:
            open_group[2] += text
    groups = [g for g in groups if g[1] > g[0] or g[2].strip()]

    spans = [(m.start(), m.end()) for m in TOKEN_RE.finditer(base)]
    base_tokens = [_norm_token(base[a:b]) for a, b in spans]
    to_base = _align([_norm_token(t) for t in old], base_tokens)
    freq: dict[str, int] = {}
    for t in base_tokens:
        freq[t] = freq.get(t, 0) + 1

    edits, failed = [], []
    for start, end, ins in groups:
        ins = " ".join(ins.split())
        where = " ".join(old[max(0, start - 4) : end + 1])[:80]
        if end > start:
            span = _deleted_span(to_base, start, end, len(spans))
            if span is None:
                failed.append(f"could not place deletion near {where!r}")
                continue
            first, last, exact = span
            if not exact:
                failed.append(f"placed approximately (wording differs from the base text) near {where!r}")
            a, b = spans[first][0], spans[last][1]
            if end < len(old) and end not in to_base and old[end] in ",;:" and base[b : b + 1] != old[end]:
                # "second [or], third": the reprint keeps a comma the base lacks; it belongs to the change.
                ins = old[end] + (f" {ins}" if ins else "")
                if a > 0 and base[a - 1] == " ":
                    a -= 1
            if not ins:  # drop one neighbouring space with the deleted words
                if b < len(base) and base[b] == " ":
                    b += 1
                elif a > 0 and base[a - 1] == " ":
                    a -= 1
            edits.append((a, b, ins))
            continue
        before_i = next((i for i in range(start - 1, max(start - 4, -1), -1) if i in to_base), None)
        after_i = next((i for i in range(start, min(start + 3, len(old))) if i in to_base), None)
        before = to_base[before_i] if before_i is not None else None
        after_ = to_base[after_i] if after_i is not None else None
        # The reprint's words between the anchor and the insertion that did not align, e.g. "g" after an
        # inserted "2" where the base already has "2g": they decide whether the insertion is already there.
        lead = " ".join(old[before_i + 1 : start]) if before_i is not None else ""
        tail = " ".join(old[start:after_i]) if after_i is not None else ""
        if before is not None and _starts_with(base[spans[before][1] :], f"{lead} {ins}"):
            continue  # already there: a false underline (often a table rule under a cell)
        if after_ is not None and _starts_with(base[: spans[after_][0]][::-1], f"{ins} {tail}"[::-1]):
            continue
        if title and len(ins.split()) >= 4 and _squash(ins) in _squash(title):
            continue  # a heading change the base title already has (the base keeps headings as titles)
        one_side = before if after_ is None else after_ if before is None else None
        short = len(ins.split()) < 6  # a sentence or more (a new footnote) is safe to place by one neighbour
        side = range(start - 1, -1, -1) if after_ is None else range(start, len(old))
        if one_side is not None and short and not _solid_run(to_base, side, base_tokens, freq):
            # Anchored on one side only, by a word the base repeats ("NA", a footnote letter): no safe place.
            failed.append(f"could not place insertion {ins[:60]!r} (no distinctive neighbouring words)")
            continue
        if before is not None:
            b = spans[before][1]
            if after_ is not None and not 0 <= after_ - before <= 3:
                # The words before and after point to different places (repeated table cells such as
                # "NA"): leaving it out, with a warning, beats putting a value in the wrong row.
                failed.append(f"could not place insertion {ins[:60]!r} (the words around it do not line up)")
                continue
            sep = "" if ins[:1] in ".,;:)" or base[b - 1 : b] in "(" else " "
            after = "" if b >= len(base) or base[b] in " .,;:)" else " "
            edits.append((b, b, sep + ins + after))
        elif after_ is not None:
            a = spans[after_][0]
            edits.append((a, a, ins + ("" if base[a : a + 1] in ".,;:)" else " ")))
        elif title and _squash(ins) in _squash(title):
            continue  # the insertion is in the heading, which the base keeps as its title
        else:
            failed.append(f"could not place insertion {ins[:60]!r}")
    text = base
    last = len(base) + 1
    # From the end backwards; insertions at the same point keep the reprint's order.
    order = sorted(range(len(edits)), key=lambda i: (edits[i][0], i), reverse=True)
    for a, b, ins in (edits[i] for i in order):
        if b > last:
            failed.append(f"overlapping change at {a}; skipped")
            continue
        text = text[:a] + ins + text[b:]
        last = a
    return " ".join(text.split()), failed
