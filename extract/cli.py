"""
Extraction command line.

    python -m extract.cli prepare IBC-2021 --chapter 8 --model claude-subagent --out data/extract/ibc8
    python -m extract.cli import data/extract/ibc8/answers.jsonl --model claude-subagent
    python -m extract.cli run IBC-2021 --chapter 8 --backend openai-compatible --model qwen2.5:14b   # local Ollama
    python -m extract.cli run IBC-2021 --chapter 8 --backend claude                                # Claude API
    python -m extract.cli run IBC-2021 --chapter 8 --backend command --command "./my-agent"        # any program

See docs/extraction.md.
    python -m extract.cli status IBC-2021 --chapter 8
    python -m extract.cli run --snapshot MA-BOSTON/residential/2025-03-01 --backend openai-compatible \
        --model qwen2.5:14b   # amended sections only

Prompts contain section text from your own copy of the code. Sending them to a
hosted model is your decision under the publisher's terms (docs/licensing.md).
"""

from __future__ import annotations

from pathlib import Path

import click

from database.connection import connect
from utils.cli import SNAPSHOT

from .prompt import PROMPT_VERSION


@click.group()
def cli():
    """Offline control extraction."""


SNAPSHOT_HELP = "Instead of a document: the state and town amended sections of this snapshot (id or label)."


def _source(document_id: str | None, snapshot_id: int | None) -> str:
    if (document_id is None) == (snapshot_id is None):
        raise click.UsageError("give a DOCUMENT_ID or --snapshot, not both")
    return f"snapshot:{snapshot_id}" if snapshot_id is not None else document_id


@cli.command()
@click.argument("document_id", required=False)
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT, help=SNAPSHOT_HELP)
@click.option("--chapter", type=int, help="Only this chapter.")
@click.option(
    "--model", "model_name", required=True, help="Name the answers will be imported under, e.g. agent:claude-code."
)
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--limit", type=int)
def prepare(document_id, snapshot_id, chapter, model_name, out, limit):
    """Write pending sections as tasks for answering outside this program."""
    from .run import prepare as do_prepare

    n = do_prepare(connect(), _source(document_id, snapshot_id), chapter, model_name, out, limit)
    click.echo(
        f"{n} tasks in {out / 'tasks.jsonl'} (prompt {PROMPT_VERSION}); instructions.md and schema.json beside it"
    )


@cli.command("import")
@click.argument("answers", type=click.Path(exists=True, path_type=Path))
@click.option("--model", "model_name", required=True)
def import_cmd(answers, model_name):
    """Validate and store answers ({"task_id", "response"} per line)."""
    from .run import import_answers

    _report(import_answers(connect(), answers, model_name))


@cli.command()
@click.argument("document_id", required=False)
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT, help=SNAPSHOT_HELP)
@click.option("--chapter", type=int)
@click.option(
    "--backend",
    type=click.Choice(["openai-compatible", "claude", "command"]),
    help="Default: NEBCC_LLM_BACKEND, else openai-compatible.",
)
@click.option("--model", "model_name", help="Model id for the backend (NEBCC_LLM_MODEL).")
@click.option("--base-url", help="openai-compatible: server URL (NEBCC_LLM_BASE_URL; default Ollama on localhost).")
@click.option("--api-key-env", help="openai-compatible: name of the environment variable holding the key.")
@click.option("--command", "command", help="command: program to run per section (NEBCC_LLM_COMMAND).")
@click.option(
    "--effort",
    default="high",
    type=click.Choice(["low", "medium", "high", "xhigh", "max"]),
    help="claude: thinking effort.",
)
@click.option("--limit", type=int, help="At most this many sections (try a few first).")
def run(document_id, snapshot_id, chapter, backend, model_name, base_url, api_key_env, command, effort, limit):
    """Propose controls section by section with the chosen model backend."""
    from .models import ModelError, make_model
    from .run import run_model

    source = _source(document_id, snapshot_id)
    try:
        model = make_model(backend, model_name, base_url, api_key_env, command, effort=effort)
    except ModelError as e:
        raise click.ClickException(str(e))
    click.echo(f"model: {model.name}, prompt {PROMPT_VERSION}")
    stats = run_model(
        connect(), model, source, chapter, limit,
        progress=lambda i, n, key, p, r: click.echo(f"  [{i}/{n}] {key}: {p} proposed, {r} rejected"),
    )  # fmt: skip
    _report(stats)


@cli.command()
@click.argument("document_id", required=False)
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT, help=SNAPSHOT_HELP)
@click.option("--model", "model_name", help="Only this model's runs (as stored, e.g. openai-compatible:qwen2.5:14b).")
def revalidate(document_id, snapshot_id, model_name):
    """Check stored rejected answers again with today's validator; store those that now pass as proposed.

    No model is called. Use it after a validator fix, e.g.
    `just extract-revalidate --snapshot MA-BOSTON/residential/2025-03-01`.
    """
    from .run import revalidate as revalidate_runs

    checked, recovered, still = revalidate_runs(connect(), _source(document_id, snapshot_id), model_name)
    click.echo(f"{checked} runs with rejections: {recovered} controls now valid (stored as proposed), "
               f"{still} still rejected")  # fmt: skip


@cli.command()
@click.argument("document_id", required=False)
@click.option("--snapshot", "snapshot_id", type=SNAPSHOT, help=SNAPSHOT_HELP)
@click.option("--chapter", type=int)
def status(document_id, snapshot_id, chapter):
    """Runs and controls per model for a document, or for a snapshot's amended sections."""
    from corpus.snapshot_builder import chapter_of

    _source(document_id, snapshot_id)
    if snapshot_id is not None:  # runs and controls on the snapshot's state and town text
        live = """SELECT ss.number, ss.section_sha256 FROM snapshot_section ss
                  WHERE ss.snapshot_id = %(id)s AND ss.origin <> 'base'"""
    else:
        live = """SELECT number, sha256 FROM section WHERE document_id = %(id)s AND expired_at IS NULL"""
    conn = connect()
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT r.section_number, r.model_name, r.prompt_version, r.proposed, r.rejected, r.no_controls_reason
                FROM extraction_run r JOIN ({live}) l (number, sha) ON l.number = r.section_number
                     AND l.sha = r.section_sha256""",
            {"id": snapshot_id if snapshot_id is not None else document_id},
        )
        runs = [r for r in cur.fetchall() if chapter is None or chapter_of(r["section_number"]) == chapter]
        cur.execute(
            f"""SELECT c.review_state, count(DISTINCT c.id) AS n FROM control c
                JOIN control_source cs ON cs.control_id = c.id
                JOIN ({live}) l (number, sha) ON l.number = cs.section_number AND l.sha = cs.section_sha256
                GROUP BY 1""",
            {"id": snapshot_id if snapshot_id is not None else document_id},
        )
        states = {r["review_state"]: r["n"] for r in cur.fetchall()}
    by_model: dict = {}
    for r in runs:
        m = by_model.setdefault((r["model_name"], r["prompt_version"]), [0, 0, 0, 0])
        m[0] += 1
        m[1] += r["proposed"]
        m[2] += r["rejected"]
        m[3] += r["no_controls_reason"] is not None
    for (model, pv), (n, p, rj, empty) in sorted(by_model.items()):
        click.echo(f"{model} / {pv}: {n} sections, {p} controls proposed, {rj} rejected, {empty} with no requirement")
    click.echo("controls (live text): " + ", ".join(f"{k} {v}" for k, v in sorted(states.items())))


def _report(stats):
    click.echo(
        f"{stats.sections} sections: {stats.proposed} controls stored as proposed, {stats.rejected} rejected "
        f"by validation, {stats.empty} with no requirement"
        + (f", {stats.skipped} already done" if stats.skipped else "")
    )
    for e in stats.errors:
        click.echo(f"  error: {e}")


if __name__ == "__main__":
    cli()
