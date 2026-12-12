# MCP server

`mcp_server/` serves six read tools over stdio. Any MCP client can use them:
Claude Code, Claude Desktop, or another agent.

| Tool | Input | Returns |
| --- | --- | --- |
| `resolve_address` | address, optional `as_of` (YYYY-MM-DD), optional `project_type` (`residential` or `building`) | jurisdiction chain, precedence model with citation, adoptions with sources, one `snapshot_id` per applicable code or "no code applies", caveats, the authority notice |
| `search_code` | `snapshot_id`, query, optional `origin` (`base`, `state`, `town`, `amended`), `limit` 1–10 | ranked sections with number, title, text, sha256 and origin |
| `get_section` | `snapshot_id`, section number | full text, sha256, origin, cross-references (sections and tables), inline exceptions, subsections |
| `list_controls` | `snapshot_id`, optional filters: `occupancy`, `construction_type`, `element`, `hazard`, `section_prefix` | accepted controls with evidence quotes, sources and exceptions; a control with no values for a filter key (for example no occupancy) is not limited on it and is kept |
| `get_control` | `snapshot_id`, `control_id` | one accepted control |
| `verify_quote` | `snapshot_id`, section number, quote | whether the quote is an exact substring of that section in that snapshot |

## How scoping works

- **Snapshot id required:** every tool except `resolve_address` takes a
  snapshot id. An unknown or invalid id is refused, with a message telling the
  model to call `resolve_address` first.
- **Results from one snapshot only:** results come only from that snapshot,
  which is the base code with state and town amendments applied (see
  `search/README.md`).
- **Section origin:** each section says whether its text is base, a state
  amendment or a town amendment.
- **Missing sections:** a section that an amendment deleted is reported as not
  in the snapshot. For example, Bedford has no E3902.1, because NH deleted the
  IRC electrical chapters.
- **Hazards and zoning:** `resolve_address` returns design values, flood zones
  and zoning districts where they are loaded (Bedford, Boston and Montpelier),
  and says plainly where they are not.

## Connect

**Claude Code:** the project's `.mcp.json` registers the server as `nebcc`.
Start `claude` in this folder and approve the server when asked, or run
`claude mcp list` to check it.

**Other clients:** run `just mcp` (or `uv run python -m mcp_server.server`)
from this folder over stdio. For example, for Claude Desktop's config:

```json
{ "mcpServers": { "nebcc": { "command": "uv",
  "args": ["run", "--quiet", "--project", "/path/to/nebcc", "python", "-m", "mcp_server.server"] } } }
```

The server needs the database up (`just db-up`) with the registry, the codes
and the amendments loaded. The first `search_code` call loads the embedding and
reranking models (a few seconds), and the first search of a new snapshot
indexes it (about 2 minutes for Bedford residential).

## The exit test

Ask a connected model: *"I'm building a deck at 15 Jenkins Rd, Bedford, NH,
with a permit date of March 1, 2025. What size bolts and spacing attach the
ledger to the house? Cite sections and verify every quote."*

A good answer:
1. calls `resolve_address` and gets the Bedford residential snapshot;
2. calls `search_code` and finds R507.9.1.3 and Table R507.9.1.3(1);
3. calls `get_section`;
4. checks each quote with `verify_quote`;
5. cites section number, snapshot id and sha256, and passes on the caveats and
   the authority notice.

`tests/test_mcp_server.py` runs the same path over real stdio without a model.
