"""
NEBCC MCP server: six read tools over stdio.

    uv run python -m mcp_server.server        # or: just mcp

The tools are in tools.py. This module registers them, keeps one database
connection and the search models loaded, and turns refusals into tool errors
the client model can read.
"""

from __future__ import annotations

import functools
import threading
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPToolError
from mcp.types import ToolAnnotations

from . import tools

ROOT = Path(__file__).resolve().parent.parent
MODEL_CACHE = ROOT / ".cache" / "fastembed"

INSTRUCTIONS = """\
New England building codes, scoped to one place and date.

1. Call resolve_address first. It returns one snapshot_id per applicable code
   (residential: one- and two-family dwellings and townhouses; building:
   everything else). Where there is no snapshot it says why: no_code_applies
   means the law requires none there; no_snapshot means a code may apply but
   this server cannot show it (no adoption recorded for the date, or the code's
   text is not loaded). Never tell the user "no code applies" for no_snapshot.
2. Pass that snapshot_id to every other tool. Results come only from that
   snapshot, which is the base model code with state and town amendments applied.
3. Cite sections as returned: section number, snapshot id and sha256. Before
   quoting code text in an answer, check the quote with verify_quote.
4. Pass on the caveats and the authority notice: the local building official
   has the final say.
"""

mcp = MCPServer("nebcc", title="New England Building Code Controls", instructions=INSTRUCTIONS)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

_lock = threading.Lock()  # one psycopg2 connection; tools run one at a time
_state: dict = {}


def _conn():
    if "conn" not in _state or _state["conn"].closed:
        from database.connection import connect

        _state["conn"] = connect()
    return _state["conn"]


def _models():
    if "embedder" not in _state:
        from search.engine import BgeEmbedder, CrossEncoderReranker

        _state["embedder"] = BgeEmbedder(cache_dir=str(MODEL_CACHE))
        _state["reranker"] = CrossEncoderReranker(cache_dir=str(MODEL_CACHE))
    return _state["embedder"], _state["reranker"]


def _guard(fn):
    """Serialize access, end the transaction after every call, and report refusals as tool errors.

    The connection is long-lived: a transaction left open between calls would hold locks on the tables it read
    (blocking schema changes) and keep vacuum from cleaning up, for as long as the client stays connected.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _lock:
            conn = _conn()
            try:
                result = fn(*args, **kwargs)
                conn.commit()
                return result
            except tools.ToolError as e:
                conn.rollback()
                raise MCPToolError(str(e)) from None
            except Exception:
                conn.rollback()
                raise

    return wrapper


@mcp.tool(annotations=READ_ONLY)
@_guard
def resolve_address(
    address: str,
    as_of: str | None = None,
    project_type: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict:
    """Find which building codes apply at an address on a date.

    Returns the jurisdiction chain (state, town), the state's precedence model,
    the code adoptions with their sources, and one snapshot_id per applicable
    code. Codes without a snapshot are listed with the reason: no_code_applies
    (the law requires none) or no_snapshot (no adoption recorded for the date,
    or the code's text is not loaded; a code may still apply). as_of is the permit
    date (YYYY-MM-DD, default today). project_type is "residential" (one- and
    two-family dwellings, townhouses) or "building" (everything else); omit it
    to get both.

    hazards holds the town's design values (ground snow load, wind speed,
    seismic design category, climate zone, ...) each with its basis, source and
    verification level, and the FEMA flood map. A flood zone depends on the
    exact site: pass lat and lon for the zone at a point; without them the
    flood entry lists the zones mapped in the town. zoning gives the zoning
    district (and overlays) at lat/lon where the town's zoning map is loaded,
    or the districts in the town without a point; zoning.ordinance carries a
    snapshot_id for the zoning ordinance text (search_code / get_section) where
    the town's ordinance is loaded.
    """
    return tools.resolve_address(_conn(), address, as_of, project_type, lat, lon)


@mcp.tool(annotations=READ_ONLY)
@_guard
def search_code(snapshot_id: int, query: str, origin: str | None = None, limit: int = 5) -> dict:
    """Search the code text of one snapshot.

    Plain-language queries work ("how far apart can deck railing balusters be").
    Returns ranked sections with number, title, full text, sha256 and origin
    (base, state or town amendment). origin filters to "base", "state", "town"
    or "amended" (state or town). limit is 1-10.
    """
    embedder, reranker = _models()
    return tools.search_code(_conn(), embedder, reranker, snapshot_id, query, origin, limit)


@mcp.tool(annotations=READ_ONLY)
@_guard
def get_section(snapshot_id: int, section_number: str) -> dict:
    """Get one section's effective text in a snapshot.

    Returns the full text, sha256, origin, cross-references, inline exceptions
    and subsection numbers. Section numbers look like R507.9.1.3, 803.4,
    "Table R507.9.1.3(1)" or "R202:DECK" for definitions.
    """
    return tools.get_section(_conn(), snapshot_id, section_number)


@mcp.tool(annotations=READ_ONLY)
@_guard
def list_controls(
    snapshot_id: int,
    occupancy: str | None = None,
    construction_type: str | None = None,
    element: str | None = None,
    hazard: str | None = None,
    section_prefix: str | None = None,
) -> dict:
    """List the reviewed, accepted controls (atomic requirements) that apply in a snapshot.

    Each control has a plain statement, an exact evidence quote, its source
    sections with hashes, and exception links. Filters match words in the
    control's applicability (e.g. element="interior finish") or a source section
    prefix (e.g. "803"). A control that lists no values for a filter's key is not
    limited on that key, so it is kept: it applies to every occupancy, element, etc.
    """
    return tools.list_controls(_conn(), snapshot_id, occupancy, construction_type, element, hazard, section_prefix)


@mcp.tool(annotations=READ_ONLY)
@_guard
def get_control(snapshot_id: int, control_id: int) -> dict:
    """Get one accepted control of a snapshot, with its evidence quote, source sections and exceptions."""
    return tools.get_control(_conn(), snapshot_id, control_id)


@mcp.tool(annotations=READ_ONLY)
@_guard
def verify_quote(snapshot_id: int, section_number: str, quote: str) -> dict:
    """Check that a quote is an exact substring of a section's text in a snapshot.

    Call this before quoting code text in an answer. verified is true only for
    an exact match; otherwise the reason says what is wrong.
    """
    return tools.verify_quote(_conn(), snapshot_id, section_number, quote)


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
