"""Command line: `uv run claimcheck <command>`."""

from pathlib import Path

import typer

from claimcheck.clean import clean
from claimcheck.ingest import RAW_DIR, load_raw
from claimcheck.quality import errors, render_markdown, run_checks

REPORTS_DIR = RAW_DIR.parents[1] / "reports"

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
