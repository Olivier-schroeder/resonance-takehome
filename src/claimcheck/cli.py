"""Command line: `uv run claimcheck <command>`."""

import subprocess
import sys
from pathlib import Path

import polars as pl
import typer

from claimcheck import drafting_eval, review
from claimcheck.clean import clean
from claimcheck.drafting import PROPOSALS_DIR, DraftingError, draft
from claimcheck.engine import run, to_frame
from claimcheck.evaluate import full_history_documents_only, render_report, walk_forward
from claimcheck.ingest import RAW_DIR, load_raw
from claimcheck.prepare import claim_stream
from claimcheck.quality import errors, render_markdown, run_checks
from claimcheck.rules import RULES_PATH, load_rules

PROJECT_DIR = RAW_DIR.parents[1]
REPORTS_DIR = PROJECT_DIR / "reports"

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    """Pre-submission claim check for home care billing."""


@app.command()
def quality(out: Path = REPORTS_DIR / "data_quality.md") -> None:
    """Load, clean and validate the data; write the data-quality report."""
    raw = load_raw()
    cleaned = clean(raw)
    findings = run_checks(cleaned)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = render_markdown(raw, cleaned, findings)
    out.write_text(report, encoding="utf-8", newline="\n")  # same bytes on Windows and CI
    typer.echo(f"Report written to {out}")
    failed = errors(findings)
    for f in failed:
        typer.echo(f"ERROR {f.table}: {f.check} ({f.rows} rows)", err=True)
    if failed:
        raise typer.Exit(code=1)


@app.command()
def predict(
    predictions: Path = PROJECT_DIR / "predictions.csv",
    details: Path = REPORTS_DIR / "verdicts_to_check.csv",
) -> None:
    """Check every claim; write predictions.csv and the detailed verdicts (reasons, fixes)."""
    verdicts = to_frame(run(claim_stream(clean(load_raw())), load_rules()))
    to_check = verdicts.filter(pl.col("source") == "to_check").sort("claim_id")

    to_check.select("claim_id", "status", "denial_code").write_csv(predictions)
    to_check.drop("source", "actual_status", "actual_code").write_csv(details)

    denied = to_check.filter(pl.col("status") == "denied").height
    review = to_check.filter(pl.col("needs_review")).height
    typer.echo(f"{to_check.height} claims checked: {denied} predicted denied, {review} for review")
    typer.echo(f"Written: {predictions} and {details}")


@app.command()
def evaluate(out: Path = REPORTS_DIR / "evaluation.md") -> None:
    """Measure accuracy on the history (walk-forward) and write the evaluation report."""
    stream, rules = claim_stream(clean(load_raw())), load_rules()
    report = render_report(full_history_documents_only(stream, rules), walk_forward(stream, rules))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8", newline="\n")
    typer.echo(report.split("\n\n")[2])  # the headline
    typer.echo(f"Report written to {out}")


@app.command("draft-rule")
def draft_rule(
    document: Path,
    payer: str = typer.Option(..., help="Payer ID, e.g. PY02"),
    rules_file: Path = typer.Option(RULES_PATH, "--rules", help="Rules file to draft against"),
    refresh: bool = typer.Option(False, help="Ask the LLM again instead of the saved answer"),
) -> None:
    """LLM drafts a rule change from a payer document; code checks it; you approve it."""
    rules = load_rules(rules_file)
    text = document.read_text(encoding="utf-8")
    current = rules.payers[payer]
    try:
        d = draft(document.name, text, current, refresh=refresh)
    except DraftingError as e:
        typer.echo(f"No proposal: {e}", err=True)
        raise typer.Exit(code=1) from e
    r = review.review(payer, document.name, text, d, current)
    if r.passed:
        stream = claim_stream(clean(load_raw()))
        r.impact = review.impact(stream, rules, payer, d.proposal.proposed_rules)
    page, _ = review.save(r, PROPOSALS_DIR, rules_file)
    typer.echo(page.read_text(encoding="utf-8"))
    typer.echo(f"Review page: {page}")
    if not r.passed:
        raise typer.Exit(code=1)


@app.command()
def approve(
    proposal: Path,
    by: str = typer.Option(..., "--by", help="Name of the person approving"),
) -> None:
    """Apply a checked proposal to the rules file it was drafted against (a person's decision)."""
    try:
        fields, target = review.approve(proposal, by)
    except ValueError as e:
        typer.echo(f"Not applied: {e}", err=True)
        raise typer.Exit(code=1) from e
    typer.echo(f"Approved by {by}. Changed in {target}: {', '.join(fields) or 'nothing'}.")
    typer.echo("Next: re-run `claimcheck evaluate` and commit the change for review.")


@app.command("eval-drafting")
def eval_drafting(
    refresh: bool = typer.Option(False, help="Ask the LLM again instead of saved answers"),
    out: Path = REPORTS_DIR / "rule_drafting_eval.md",
) -> None:
    """Measure the LLM step on four documents with a known right answer."""
    results = [
        drafting_eval.run_case(c, refresh=refresh) for c in drafting_eval.cases(load_rules())
    ]
    report = drafting_eval.render(results)
    out.write_text(report, encoding="utf-8", newline="\n")
    typer.echo(report)
    typer.echo(f"Report written to {out}")


@app.command("app")
def run_app() -> None:
    """Open the demo app in the browser (Streamlit)."""
    script = Path(__file__).with_name("app.py")
    # Fixed command, no user input: runs this project's own Streamlit app.
    code = subprocess.call([sys.executable, "-m", "streamlit", "run", str(script)])  # noqa: S603
    raise typer.Exit(code=code)
