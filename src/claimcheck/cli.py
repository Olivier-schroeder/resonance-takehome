"""Command line: `uv run claimcheck <command>`."""

from pathlib import Path

import polars as pl
import typer

from claimcheck.clean import clean
from claimcheck.engine import run, to_frame
from claimcheck.evaluate import full_history_documents_only, render_report, walk_forward
from claimcheck.ingest import RAW_DIR, load_raw
from claimcheck.prepare import claim_stream
from claimcheck.quality import errors, render_markdown, run_checks
from claimcheck.rules import load_rules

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
