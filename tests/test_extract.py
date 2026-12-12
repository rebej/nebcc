"""
Extraction tests. Backends are tested against a local HTTP server and a
local command, so no network or API key is needed. Integration tests need the
database (and, for the snapshot test, the Bedford corpus).
"""

import json
import sys
import threading
import uuid
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import connect_or_skip

from extract.models import CommandModel, ModelError, OpenAICompatibleModel, make_model, parse_json_answer
from extract.prompt import INSTRUCTIONS, SCHEMA
from extract.validate import validate

ANSWER = {"controls": [], "no_controls_reason": "scope only"}


class FakeContext:
    """The lookups validate() needs, without a database."""

    def __init__(self, sections):
        self.sections = sections

    def has(self, number):
        number = number.removeprefix("Section ").strip()
        return number if number in self.sections else None

    def text_of(self, key):
        return self.sections[key]

    def lineage_text(self, key):
        return self.sections[key]


CTX = FakeContext(
    {
        "803.4": "Sample foam boards must not form an interior finish unless Section 2603.9 allows it.",
        "2603.9": "Sample approval text that relaxes the foam board rule.",
        "804.4": "Sample floor rule one. Exception: Where a sample condition holds, rule two applies.",
    }
)


def rec(**over):
    base = {"statement": "No foam plastic interior finish", "evidence_quote": "Sample foam boards must not form",
            "applicability": {"element": ["interior finish"]}, "exceptions": []}  # fmt: skip
    return base | over


# ------------------------------------------------------------------ validation


def test_validate_accepts_exact_quote_and_real_links():
    resp = {"controls": [rec(exceptions=[{"section": "2603.9", "quote": "", "note": "special approval"}])]}
    v = validate(resp, "803.4", CTX)
    assert len(v.valid) == 1 and not v.rejected
    assert v.valid[0].exceptions[0].section_key == "2603.9"
    assert v.valid[0].applicability["occupancy"] == []  # missing keys filled


def test_validate_rejects_paraphrase_bad_links_and_unquoted_inline_exception():
    resp = {
        "controls": [
            rec(evidence_quote="Sample foam boards may not form"),
            rec(exceptions=[{"section": "9999.9", "quote": "", "note": ""}]),
            rec(exceptions=[{"section": "803.4", "quote": "", "note": "inline"}]),
            rec(exceptions=[{"section": "2603.9", "quote": "not in that section", "note": ""}]),
        ]
    }
    reasons = [r["reasons"][0] for r in validate(resp, "803.4", CTX).rejected]
    assert len(reasons) == 4
    assert "exact substring" in reasons[0] and "9999.9" in reasons[1]
    assert "needs its quote" in reasons[2] and "exact substring of 2603.9" in reasons[3]


def test_validate_inline_exception_with_quote():
    ex = {"section": "804.4", "quote": "Where a sample condition holds, rule two applies.", "note": ""}
    v = validate({"controls": [rec(evidence_quote="Sample floor rule one.", exceptions=[ex])]}, "804.4", CTX)
    assert v.valid and v.valid[0].exceptions[0].quote.startswith("Where")


def test_validate_drops_placeholder_exceptions_and_reads_unnumbered_ones_here():
    quoted = {"section": "", "quote": "Where a sample condition holds, rule two applies.", "note": ""}
    exceptions = [
        {"section": "", "quote": "", "note": ""},
        {"section": "none", "quote": "not specified", "note": "No exceptions found in the section."},
        quoted,
        dict(quoted, section="this section"),
    ]
    v = validate({"controls": [rec(evidence_quote="Sample floor rule one.", exceptions=exceptions)]}, "804.4", CTX)
    assert not v.rejected
    assert [e.section_key for e in v.valid[0].exceptions] == ["804.4", "804.4"]


def test_validate_drops_placeholder_labels():
    junk = [".", "Types", "Not applicable", "None mentioned", "any type", "VI", "IX", "all groups"]
    app = {"other": [*junk, "basement"],
           "hazard": ["no hazard mentioned", "not mentioned in evidence", "flood hazard area"],
           "element": ["all elements", "not applicable to building elements", "truss"]}  # fmt: skip
    v = validate({"controls": [rec(applicability=app)]}, "803.4", CTX)
    got = v.valid[0].applicability
    assert got["other"] == ["basement"] and got["hazard"] == ["flood hazard area"] and got["element"] == ["truss"]


def test_validate_records_empty_result_and_garbage():
    assert validate(ANSWER, "803.4", CTX).no_controls_reason == "scope only"
    assert validate({"oops": 1}, "803.4", CTX).rejected


# ------------------------------------------------------------------ backends


def test_parse_json_answer_tolerates_fences_and_prose():
    assert parse_json_answer('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_answer('Here you go: {"a": 1} hope that helps') == {"a": 1}
    with pytest.raises(ModelError):
        parse_json_answer("no json here")


@pytest.fixture
def chat_server():
    """A minimal /v1/chat/completions server. It can refuse response_format like some servers do."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        reject_format = False

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body, self.headers.get("Authorization")))
            if Handler.reject_format and "response_format" in body:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'{"error": "response_format not supported"}')
                return
            out = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(ANSWER)}}]}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen, Handler
    server.shutdown()


def test_openai_compatible_backend_structured(chat_server):
    url, seen, _ = chat_server
    m = OpenAICompatibleModel("local-model", url, api_key="k")
    assert m.propose(INSTRUCTIONS, "SECTION ...", SCHEMA) == ANSWER
    path, body, auth = seen[0]
    assert path == "/v1/chat/completions" and auth == "Bearer k"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert m.name == "openai-compatible:local-model"


def test_openai_compatible_backend_falls_back_without_response_format(chat_server):
    url, seen, handler = chat_server
    handler.reject_format = True
    m = OpenAICompatibleModel("local-model", url)
    assert m.propose(INSTRUCTIONS, "SECTION ...", SCHEMA) == ANSWER
    assert "response_format" not in seen[-1][1] and "JSON schema" in seen[-1][1]["messages"][0]["content"]


def test_openai_compatible_backend_unreachable():
    with pytest.raises(ModelError, match="cannot reach"):
        OpenAICompatibleModel("m", "http://127.0.0.1:9/v1", timeout=2).propose("s", "p", SCHEMA)


def test_command_backend_gets_payload_on_stdin(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(
        "import json, sys\n"
        "p = json.load(sys.stdin)\n"
        "assert set(p) == {'instructions', 'prompt', 'schema'}\n"
        "print('```json'); print(json.dumps({'controls': [], 'no_controls_reason': p['prompt']})); print('```')\n"
    )
    m = CommandModel(f"{sys.executable} {script}", label="test-agent")
    assert m.propose("instr", "the prompt", SCHEMA)["no_controls_reason"] == "the prompt"
    assert m.name == "command:test-agent"


def test_command_backend_failure_is_reported():
    with pytest.raises(ModelError, match="exited 3"):
        CommandModel(f"{sys.executable} -c 'import sys; sys.exit(3)'").propose("s", "p", SCHEMA)


def test_agent_adapter_turns_payload_into_text(tmp_path):
    echo = tmp_path / "echo_agent.py"  # stands in for an agent CLI: answers with what it was told
    echo.write_text(
        "import json, sys\nt = sys.stdin.read()\n"
        "assert 'JSON schema for your answer' in t and 'SECTION 1' in t\n"
        "print(json.dumps({'controls': [], 'no_controls_reason': 'ok'}))\n"
    )
    m = CommandModel(f"{sys.executable} -m extract.agent_adapter {sys.executable} {echo}")
    assert m.propose("instr", "SECTION 1", SCHEMA) == {"controls": [], "no_controls_reason": "ok"}


def test_make_model_from_environment(monkeypatch):
    monkeypatch.setenv("NEBCC_LLM_BACKEND", "openai-compatible")
    monkeypatch.setenv("NEBCC_LLM_MODEL", "qwen")
    monkeypatch.setenv("NEBCC_LLM_BASE_URL", "http://example.invalid/v1")
    monkeypatch.setenv("NEBCC_LLM_API_KEY_ENV", "MY_KEY")
    monkeypatch.setenv("MY_KEY", "secret")
    m = make_model()
    assert (m.name, m.base_url, m.api_key) == ("openai-compatible:qwen", "http://example.invalid/v1", "secret")
    with pytest.raises(ModelError):
        make_model("nonsense")
    with pytest.raises(ModelError):
        make_model("command", command="")


# ------------------------------------------------------------------ integration


@pytest.fixture(scope="module")
def conn():

    c = connect_or_skip("extraction_run")
    yield c
    c.close()


def _delete_controls(conn, ids):
    with conn, conn.cursor() as cur:  # test data only
        cur.execute("DELETE FROM control_exception WHERE control_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM control_source WHERE control_id = ANY(%s)", (ids,))
        cur.execute("DELETE FROM control WHERE id = ANY(%s)", (ids,))


@pytest.fixture
def test_document(conn):
    doc_id = f"TEST-{uuid.uuid4().hex[:8]}"
    with conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO document (id, publisher, title, edition, code_type) "
            "VALUES (%s, 'test', 'test', '1', 'building')",
            (doc_id,),
        )
    yield doc_id
    with conn, conn.cursor() as cur:
        cur.execute("SELECT control_id FROM control_source WHERE document_id = %s", (doc_id,))
        ids = [r["control_id"] for r in cur.fetchall()]
    _delete_controls(conn, ids)
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM extraction_run WHERE document_id = %s", (doc_id,))
        cur.execute("DELETE FROM section WHERE document_id = %s", (doc_id,))
        cur.execute("DELETE FROM document WHERE id = %s", (doc_id,))


def _sec(number, text, doc):
    from corpus.pdf_sections import Section

    s = Section("IBC", number, f"T {number}", "", "", 1, 1, [text])
    s.document_id = doc
    return s


def test_changed_source_returns_controls_to_proposed(conn, test_document):
    from controls.review import author, load, set_state
    from corpus.ingest import ingest_sections

    d = test_document
    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d), _sec("2603.9", CTX.sections["2603.9"], d)])
    cid = author(conn, d, "803.4", "No foam plastic interior finish", "Sample foam boards must not form",
                 exceptions=[("2603.9", None)])  # fmt: skip
    with pytest.raises(ValueError, match="exact substring"):
        author(conn, d, "803.4", "x", "a paraphrase that is not there")
    set_state(conn, [cid], "accepted", "tester")
    assert load(conn, [cid])[0].review_state == "accepted"

    changed = CTX.sections["803.4"].replace("2603.9", "2603.10")
    report = ingest_sections(conn, d, [_sec("803.4", changed, d), _sec("2603.9", CTX.sections["2603.9"], d)])
    assert report.changed == ["803.4"] and report.controls_reopened == 1
    view = load(conn, [cid])[0]
    assert view.review_state == "proposed" and view.source_changed and "changed" in view.review_note


def test_store_is_keyed_by_hash_model_and_prompt(conn, test_document):
    from extract.context import ContextBuilder
    from extract.run import pending, store

    d = test_document
    from corpus.ingest import ingest_sections

    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d), _sec("2603.9", CTX.sections["2603.9"], d)])
    ctx = ContextBuilder(conn, d)
    answer = {"controls": [rec(exceptions=[{"section": "2603.9", "quote": "", "note": ""}])], "no_controls_reason": ""}
    assert store(conn, ctx, "803.4", answer, "test:model") == (1, 0, False)
    assert store(conn, ctx, "803.4", answer, "test:model") == (0, 0, False)  # repeat does no new work
    assert pending(conn, ctx, "test:model", None) == ["2603.9"]
    assert set(pending(conn, ctx, "test:other", None)) == {"803.4", "2603.9"}


def test_revalidate_recovers_answers_a_validator_fix_accepts(conn, test_document):
    import json

    from corpus.ingest import ingest_sections
    from extract.context import ContextBuilder
    from extract.run import revalidate, store

    d = test_document
    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d), _sec("2603.9", CTX.sections["2603.9"], d)])
    ctx = ContextBuilder(conn, d)
    assert store(conn, ctx, "803.4", {"controls": [rec(evidence_quote="a paraphrase")]}, "test:model") == (0, 1, False)
    # An answer an older validator rejected, as it was stored then.
    old = rec(statement="Second", exceptions=[{"section": "", "quote": "", "note": ""}])
    with conn, conn.cursor() as cur:
        cur.execute("UPDATE extraction_run SET rejected = 2, rejections = rejections || %s::jsonb "
                    "WHERE document_id = %s", (json.dumps([{"record": old, "reasons": ["old"]}]), d))  # fmt: skip
    assert revalidate(conn, d, "test:model") == (1, 1, 1)
    assert revalidate(conn, d, "test:model") == (1, 0, 1)  # what passed is no longer a rejection
    with conn.cursor() as cur:
        cur.execute("SELECT proposed, rejected FROM extraction_run WHERE document_id = %s", (d,))
        assert tuple(cur.fetchone().values()) == (1, 1)


def test_town_amendment_drops_control_from_snapshot(conn):
    """Controls attach to section hashes: Bedford replaces R303.7, so a control on the base R303.7 drops out."""
    from controls.review import author, for_snapshot, set_state
    from corpus.snapshot_builder import build_snapshot

    with conn.cursor() as cur:
        cur.execute(
            "SELECT number, text FROM section WHERE document_id = 'IRC-2021' AND expired_at IS NULL "
            "AND number IN ('R301.1', 'R303.7')"
        )
        texts = {r["number"]: r["text"] for r in cur.fetchall()}
        cur.execute(
            "SELECT count(*) AS n FROM amendment_op o JOIN adoption a ON a.id = o.adoption_id AND o.expired_at IS NULL "
            "WHERE a.record_key = 'NH-BEDFORD-CH92-IRC2021'"
        )
        if len(texts) < 2 or cur.fetchone()["n"] == 0:
            pytest.skip("IRC-2021 and Bedford amendments not loaded")
    kept = author(conn, "IRC-2021", "R301.1", "test control (kept)", texts["R301.1"][:40])
    dropped = author(conn, "IRC-2021", "R303.7", "test control (dropped)", texts["R303.7"][:40])
    try:
        set_state(conn, [kept, dropped], "accepted", "tester")
        bedford = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
        boston = build_snapshot(conn, "MA-BOSTON", "residential", date(2026, 12, 10))
        assert kept in for_snapshot(conn, bedford.id) and dropped not in for_snapshot(conn, bedford.id)
        assert {kept, dropped} <= set(for_snapshot(conn, boston.id))  # unamended IRC keeps both
        assert dropped not in for_snapshot(conn, boston.id, state="proposed")
        # By hand on the town's text: quoted from the snapshot, it applies there.
        from extract.context import ContextBuilder

        town_text = ContextBuilder.for_snapshot(conn, bedford.id).text_of("R303.7")
        with pytest.raises(ValueError, match="exact substring"):
            author(conn, "IRC-2021", "R303.7", "test control (town)", town_text[:40] + " not there")
        town = author(conn, "IRC-2021", "R303.7", "test control (town)", town_text[:40], snapshot_id=bedford.id)
        dropped_town = [town]
        assert town in for_snapshot(conn, bedford.id, state="proposed")
    finally:
        _delete_controls(conn, [kept, dropped, *locals().get("dropped_town", [])])


def test_snapshot_extraction_covers_amended_text(conn):
    """extract --snapshot: only state and town sections, with their amended text; controls on it stay live."""
    from controls.review import for_snapshot, load
    from corpus.snapshot_builder import build_snapshot
    from extract.context import ContextBuilder
    from extract.run import store

    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM amendment_op o JOIN adoption a ON a.id = o.adoption_id AND o.expired_at IS NULL "
            "WHERE a.record_key = 'NH-BEDFORD-CH92-IRC2021'"
        )
        if cur.fetchone()["n"] == 0:
            pytest.skip("IRC-2021 and Bedford amendments not loaded")
    snap = build_snapshot(conn, "NH-BEDFORD", "residential", date(2025, 3, 1))
    ctx = ContextBuilder.for_snapshot(conn, snap.id)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT ss.number, st.text FROM snapshot_section ss JOIN section_text st ON st.sha256 = ss.section_sha256
               WHERE ss.snapshot_id = %s AND ss.origin <> 'base'""",
            (snap.id,),
        )
        amended = {r["number"]: r["text"] for r in cur.fetchall()}
        cur.execute("SELECT count(*) AS n FROM snapshot_section WHERE snapshot_id = %s", (snap.id,))
        in_snapshot = cur.fetchone()["n"]
    assert set(ctx.keys()) == set(amended) and "R303.7" in amended  # Bedford's own amendment
    assert ctx.text_of("R303.7") == amended["R303.7"]
    assert len(ctx.rows) == in_snapshot  # sections the amendments deleted are not context
    assert ctx.label == f"snapshot:{snap.id}"

    quote = amended["R303.7"][:40]
    answer = {"controls": [rec(evidence_quote=quote)], "no_controls_reason": ""}
    sha = ctx.rows["R303.7"][3]
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM extraction_run WHERE section_sha256 = %s AND model_name = 'test:snapshot'", (sha,))
    try:
        assert store(conn, ctx, "R303.7", answer, "test:snapshot") == (1, 0, False)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT control_id FROM control_source WHERE section_sha256 = %s AND control_id IN "
                "(SELECT id FROM control WHERE model_name = 'test:snapshot')",
                (sha,),
            )
            (cid,) = [r["control_id"] for r in cur.fetchall()]
        assert cid in for_snapshot(conn, snap.id, state="proposed")
        assert not load(conn, [cid])[0].source_changed  # amended text held by a snapshot counts as live
    finally:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT id FROM control WHERE model_name = 'test:snapshot'")
            ids = [r["id"] for r in cur.fetchall()]
        _delete_controls(conn, ids)
        with conn, conn.cursor() as cur:
            cur.execute("DELETE FROM extraction_run WHERE model_name = 'test:snapshot'")


def test_controls_export_is_self_contained(conn, test_document, tmp_path):
    from controls.export import FORMAT, export_records, write_export
    from controls.review import author, set_state
    from corpus.ingest import ingest_sections

    d = test_document
    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d), _sec("2603.9", CTX.sections["2603.9"], d)])
    cid = author(conn, d, "803.4", "No foam plastic interior finish", "Sample foam boards must not form",
                 exceptions=[("2603.9", None)])  # fmt: skip
    set_state(conn, [cid], "accepted", "tester", note="checked")

    records = export_records(conn, state="accepted", document_id=d, chapter=8)
    assert [r["id"] for r in records] == [cid]
    r = records[0]
    assert (r["review_state"], r["reviewer"], r["review_note"]) == ("accepted", "tester", "checked")
    assert r["sources"][0]["section_number"] == "803.4" and len(r["sources"][0]["section_sha256"]) == 64
    assert r["exceptions"][0]["section_number"] == "2603.9"
    assert export_records(conn, document_id=d, chapter=26) == []  # filtered by the control's own section

    path = write_export(records, tmp_path / "out.jsonl")
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert lines[0]["format"] == FORMAT and lines[0]["controls"] == 1 and lines[1]["id"] == cid


def test_controls_import_restores_reviews_and_handles_changes(conn, test_document, tmp_path):
    from controls.export import export_records, write_export
    from controls.importer import CHANGED_NOTE, import_records, read_export
    from controls.review import author, load, set_state
    from corpus.ingest import ingest_sections

    d = test_document
    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d), _sec("2603.9", CTX.sections["2603.9"], d)])
    a = author(conn, d, "803.4", "Control A", "Sample foam boards must not form", exceptions=[("2603.9", None)])
    b = author(conn, d, "2603.9", "Control B", "Sample approval text")
    set_state(conn, [a], "accepted", "tester", note="ok")
    records = export_records(conn, document_id=d)
    path = write_export(records, tmp_path / "x.jsonl")

    # Same database: nothing new; a review in the file restores onto a proposed copy.
    set_state(conn, [a], "accepted", "tester")
    with conn, conn.cursor() as cur:
        cur.execute("UPDATE control SET review_state = 'proposed', reviewer = NULL, reviewed_at = NULL WHERE id = %s",
                    (a,))  # fmt: skip
    rep = import_records(conn, read_export(path))
    assert (rep.added, rep.restored, rep.duplicates) == (0, 1, 1)
    assert load(conn, [a])[0].review_state == "accepted"

    # A copy reviewed differently in the database is kept, and reported.
    set_state(conn, [a], "rejected", "someone")
    rep = import_records(conn, read_export(path))
    assert len(rep.conflicts) == 1 and load(conn, [a])[0].review_state == "rejected"

    # After the controls are gone and 803.4's text changed: re-added, but the accepted one goes back to proposed.
    _delete_controls(conn, [a, b])
    changed = CTX.sections["803.4"].replace("2603.9", "2603.10")
    ingest_sections(conn, d, [_sec("803.4", changed, d), _sec("2603.9", CTX.sections["2603.9"], d)])
    dry = import_records(conn, read_export(path), dry_run=True)
    assert dry.added == 2 and export_records(conn, document_id=d) == []  # dry run changed nothing
    rep = import_records(conn, read_export(path))
    assert (rep.added, rep.reopened) == (2, 1)
    restored = {r["statement"]: r for r in export_records(conn, document_id=d)}
    assert restored["Control A"]["review_state"] == "proposed" and restored["Control A"]["review_note"] == CHANGED_NOTE
    assert restored["Control A"]["exceptions"][0]["section_number"] == "2603.9"
    assert restored["Control B"]["review_state"] == "proposed"


def test_controls_import_skips_missing_documents_and_remaps_links(conn, test_document):
    from controls.importer import import_records
    from corpus.ingest import ingest_sections

    d = test_document
    ingest_sections(conn, d, [_sec("803.4", CTX.sections["803.4"], d)])
    from utils.hashing import section_sha256

    sha = section_sha256(CTX.sections["803.4"])
    base = {
        "applicability": {},
        "evidence_quote": "q",
        "review_state": "proposed",
        "reviewer": None,
        "reviewed_at": None,
        "model_name": None,
        "prompt_version": None,
        "review_note": None,
        "created_at": None,
    }
    src = [{"document_id": d, "section_number": "803.4", "section_sha256": sha}]
    link = {"document_id": None, "section_number": None, "target_control_id": 901, "quote": None, "note": "by 901"}
    elsewhere = [{"document_id": "NOT-INGESTED", "section_number": "1", "section_sha256": sha}]
    records = [
        base | {"id": 901, "statement": "target", "sources": src, "exceptions": []},
        base | {"id": 902, "statement": "linked", "sources": src, "exceptions": [link]},
        base | {"id": 903, "statement": "elsewhere", "sources": elsewhere, "exceptions": []},
    ]
    rep = import_records(conn, records)
    assert rep.added == 2 and len(rep.skipped) == 1 and "NOT-INGESTED" in rep.skipped[0]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT e.target_control_id, t.statement FROM control_exception e "
            "JOIN control t ON t.id = e.target_control_id "
            "JOIN control_source s ON s.control_id = e.control_id WHERE s.document_id = %s",
            (d,),
        )
        row = cur.fetchone()
    assert row["statement"] == "target" and row["target_control_id"] != 901  # remapped to the new id
    with conn, conn.cursor() as cur:  # links first, so the fixture can delete the controls
        cur.execute("DELETE FROM control_exception WHERE target_control_id = %s", (row["target_control_id"],))


def test_read_export_rejects_wrong_or_truncated_files(tmp_path):
    from controls.importer import read_export

    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"format": "other"}\n')
    with pytest.raises(ValueError, match="not a"):
        read_export(bad)
    short = tmp_path / "short.jsonl"
    short.write_text('{"format": "nebcc-controls/1", "controls": 2}\n{"id": 1}\n')
    with pytest.raises(ValueError, match="truncated"):
        read_export(short)
