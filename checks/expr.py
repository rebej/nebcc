"""
The small expression language rules are written in, evaluated without eval().

    pv.ridge_setback_in >= 18
    stair.interior and stair.risers >= 6
    plumbing.vent_height_above_roof_in >= max(18, roof.snow_accumulation_in + 6)
    plumbing.sewer == "public"

Names are dotted paths into the project's facts. Allowed: numbers, strings,
true/false, comparisons, and/or/not, + - * /, and max/min. A fact the project
does not give is reported as missing, so the rule needs data rather than fails.
"""

from __future__ import annotations

import ast
import operator

_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
        ast.Eq: operator.eq, ast.NotEq: operator.ne}  # fmt: skip
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_FUNCS = {"max": max, "min": min}
_CONST = {"true": True, "false": False}


class ExprError(ValueError):
    """The expression uses something the language does not allow."""


def parse(source: str) -> ast.Expression:
    try:
        tree = ast.parse(source.strip(), mode="eval")
    except SyntaxError as e:
        raise ExprError(f"cannot parse {source!r}: {e.msg}") from None
    for node in ast.walk(tree):
        ok = isinstance(node, (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub,
                               ast.Compare, ast.BinOp, ast.Name, ast.Attribute, ast.Constant, ast.Load,
                               *_CMP, *_BIN))  # fmt: skip
        if isinstance(node, ast.Call):
            ok = isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords
        if not ok:
            raise ExprError(f"{source!r}: {type(node).__name__} is not allowed")
    return tree


def _path(node) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _path(node.value)
        return f"{head}.{node.attr}" if head else None
    return None


def facts_used(source: str) -> list[str]:
    """The fact paths an expression reads, in order."""
    out = []
    for node in ast.walk(parse(source)):
        if isinstance(node, (ast.Name, ast.Attribute)) and not isinstance(getattr(node, "ctx", None), ast.Store):
            p = _path(node)
            if p and p not in _FUNCS and p not in _CONST and p not in out:
                if not any(o.startswith(p + ".") for o in out):
                    out = [o for o in out if not p.startswith(o + ".")] + [p]
    return out


def lookup(facts: dict, path: str):
    """A fact's value, or KeyError naming the path."""
    cur = facts
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(path)
        cur = cur[part]
    return cur


def missing(source: str, facts: dict) -> list[str]:
    out = []
    for p in facts_used(source):
        try:
            lookup(facts, p)
        except KeyError:
            out.append(p)
    return out


def evaluate(source: str, facts: dict):
    """The expression's value. Raises KeyError for a missing fact; call missing() first to list them all."""

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, (ast.Name, ast.Attribute)):
            p = _path(n)
            if p in _CONST:
                return _CONST[p]
            return lookup(facts, p)
        if isinstance(n, ast.BoolOp):
            vals = (ev(v) for v in n.values)
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.UnaryOp):
            return (not ev(n.operand)) if isinstance(n.op, ast.Not) else -ev(n.operand)
        if isinstance(n, ast.BinOp):
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Call):
            return _FUNCS[n.func.id](*(ev(a) for a in n.args))
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, right in zip(n.ops, n.comparators):
                r = ev(right)
                if not _CMP[type(op)](left, r):
                    return False
                left = r
            return True
        raise ExprError(f"cannot evaluate {type(n).__name__}")

    return ev(parse(source))


def explain(source: str, facts: dict) -> str:
    """The facts an expression read, with their values: "pv.ridge_setback_in = 12"."""
    parts = []
    for p in facts_used(source):
        try:
            v = lookup(facts, p)
            parts.append(f"{p} = {str(v).lower() if isinstance(v, bool) else repr(v)}")
        except KeyError:
            parts.append(f"{p} = (not given)")
    return "; ".join(parts)
