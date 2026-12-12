"""Name normalization and the six New England states."""

from __future__ import annotations

import re
import unicodedata

STATES = {
    # postal: (FIPS, full name)
    "CT": ("09", "Connecticut"),
    "ME": ("23", "Maine"),
    "MA": ("25", "Massachusetts"),
    "NH": ("33", "New Hampshire"),
    "RI": ("44", "Rhode Island"),
    "VT": ("50", "Vermont"),
}
FIPS_TO_STATE = {fips: st for st, (fips, _) in STATES.items()}
STATE_BY_NAME = {name.lower(): st for st, (_, name) in STATES.items()}
STATE_ABBREV_VARIANTS = {"mass": "MA", "conn": "CT", "verm": "VT"}


def norm(name: str) -> str:
    """Comparable form of a place name: 'St. Albans' == 'Saint Albans' == 'st albans'."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bmount\b", "mt", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def slug(name: str) -> str:
    return norm(name).upper().replace(" ", "-")


def parse_state(token: str) -> str | None:
    """'NH', 'N.H.', 'New Hampshire', 'Mass' -> postal code, or None."""
    t = re.sub(r"\s+", " ", token.strip().lower())
    if t in STATE_BY_NAME:
        return STATE_BY_NAME[t]
    compact = t.replace(".", "").replace(" ", "")
    if compact.upper() in STATES:
        return compact.upper()
    return STATE_ABBREV_VARIANTS.get(compact)
