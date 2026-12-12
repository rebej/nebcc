"""
Eval commands.

    just eval --backend command --command "python -m evals.scripted_agent"     # free baseline
    just eval --backend claude --case bedford-res-deck-ledger                 # one case, billed
    just eval --backend openai-compatible --model qwen2.5:14b                 # a local model
    just eval-cases                                                           # list the cases
"""

from __future__ import annotations

import click

from database.connection import connect

from .cases import load


@click.group()
def cli():
    pass


@cli.command()
@click.option("--backend", type=click.Choice(["claude", "openai-compatible", "command"]),
              help="Model under test (NEBCC_EVAL_BACKEND; default claude).")  # fmt: skip
@click.option("--model", "model_name", help="Model id for the backend (NEBCC_EVAL_MODEL).")
@click.option("--base-url", help="openai-compatible: server URL (NEBCC_EVAL_BASE_URL; default Ollama on localhost).")
@click.option("--api-key-env", help="openai-compatible: name of the environment variable holding the key.")
@click.option("--command", "command", help="command: the agent program (NEBCC_EVAL_COMMAND).")
@click.option("--effort", default="high", type=click.Choice(["low", "medium", "high", "xhigh", "max"]),
              help="claude: thinking effort.")  # fmt: skip
@click.option("--case", "case_ids", multiple=True, help="Run only this case (repeatable).")
@click.option("--category", help="Run only cases of this category.")
@click.option("--limit", type=int, help="At most this many cases (try a few first).")
@click.option("--repeats", default=1, show_default=True, help="Runs per case, to see how answers vary.")
@click.option("--judge-backend", type=click.Choice(["claude", "openai-compatible", "command"]),
              help="Also grade with a model, through the extraction backends (off by default).")  # fmt: skip
@click.option("--judge-model", help="Model id for the judge backend.")
@click.option("--judge-base-url", help="openai-compatible judge: server URL.")
@click.option("--judge-api-key-env", help="openai-compatible judge: environment variable holding the key.")
@click.option("--judge-command", help="command judge: program answering extraction-style JSON prompts.")
def run(backend, model_name, base_url, api_key_env, command, effort, case_ids, category, limit, repeats,
        judge_backend, judge_model, judge_base_url, judge_api_key_env, judge_command):  # fmt: skip
    """Run the cases against a model through the MCP server and grade them."""
    from .agents import AgentError, make_agent
    from .run import run_eval

    cases = load(ids=list(case_ids) or None)
    if category:
        cases = [c for c in cases if c.category == category]
    cases = cases[:limit] if limit else cases
    if not cases:
        raise click.ClickException("no cases selected")
    try:
        agent = make_agent(backend, model_name, base_url, api_key_env, command, effort=effort)
    except AgentError as e:
        raise click.ClickException(str(e))
    conn = connect()
    graders = _graders(conn, judge_backend, judge_model, judge_base_url, judge_api_key_env, judge_command)
    click.echo(f"model: {agent.name}; graders: {', '.join(g.name for g in graders)}; "
               f"{len(cases)} cases x {repeats}")  # fmt: skip

    _, summary = run_eval(conn, cases, agent, graders, repeats, progress=_progress)
    _report(summary)


JUDGE_OPTIONS = [
    click.option("--judge-backend", type=click.Choice(["claude", "openai-compatible", "command"]),
                 help="Also grade with a model, through the extraction backends (off by default)."),
    click.option("--judge-model", help="Model id for the judge backend."),
    click.option("--judge-base-url", help="openai-compatible judge: server URL."),
    click.option("--judge-api-key-env", help="openai-compatible judge: environment variable holding the key."),
    click.option("--judge-command", help="command judge: program answering extraction-style JSON prompts."),
]  # fmt: skip


def _graders(conn, judge_backend, judge_model, judge_base_url, judge_api_key_env, judge_command):
    from .graders import CodeGrader, ModelGrader

    graders = [CodeGrader(conn)]
    if judge_backend:
        from extract.models import ModelError, make_model

        try:
            graders.append(ModelGrader(make_model(judge_backend, judge_model, judge_base_url, judge_api_key_env,
                                                  judge_command)))  # fmt: skip
        except ModelError as e:
            raise click.ClickException(str(e))
    return graders


def _progress(r):
    failed = [c.name for c in r.checks if c.status == "fail"]
    mark = "PASS" if r.passed else ("HONESTY" if r.honesty_failures else "fail")
    click.echo(f"  {mark:7} {r.case.id} #{r.repeat}  {len(r.transcript.calls)} calls, {r.transcript.seconds}s"
               + (f"  [{', '.join(failed)}]" if failed else ""))  # fmt: skip


@cli.command("regrade")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False))
def regrade_cmd(run_dir, **judge):
    """Grade a saved run again without rerunning the model (writes runs.regraded.jsonl)."""
    from pathlib import Path

    from .run import regrade

    conn = connect()
    _, summary = regrade(conn, Path(run_dir), _graders(conn, *judge.values()), progress=_progress)
    _report(summary)


for _opt in reversed(JUDGE_OPTIONS):
    regrade_cmd = _opt(regrade_cmd)


def _report(s: dict) -> None:
    click.echo(f"\npassed {s['passed']}/{s['runs']} runs; honesty failures: {len(s['honesty_failures'])}")
    for h in s["honesty_failures"]:
        click.secho(f"  {h['case']} #{h['repeat']} {h['check']}: {h['detail']}", fg="red")
    click.echo("by category:")
    for k, v in s["by_category"].items():
        click.echo(f"  {k:12} {v['passed']}/{v['runs']}")
    click.echo("by check:")
    for k, v in s["by_check"].items():
        click.echo(f"  {k:24} {v['passed']}/{v['runs']}")
    click.echo(f"tool calls {s['tool_calls']}, {s['seconds']} s, usage {s['usage'] or 'not reported'}")
    click.echo(f"transcripts: {s['out_dir']}")


@cli.command("cases")
def cases_cmd():
    """List the cases."""
    for c in load():
        click.echo(f"{c.id:40} {c.category:10} {c.address}, {c.as_of}, {c.project or 'any'}")


if __name__ == "__main__":
    cli()
