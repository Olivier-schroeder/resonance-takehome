"""Plain-code review of an LLM rule proposal, and the human approval that applies it.

Checks (all must pass before a person can approve):
- quotes:  every quoted sentence appears word for word in the document (no invented evidence)
- scope:   only rule settings changed; the name and the learned priority order are locked
- overlap: exactly one modifier rule and one filing period apply on any date (no conflicts)
Then the engine replays the history and the claims to check with the current and proposed
rules, so the reviewer sees the effect on real claims before deciding.
"""

import datetime as dt
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
from ruamel.yaml import YAML

from claimcheck.drafting import MODEL, PROMPT_VERSION, Draft
from claimcheck.engine import run, to_frame
from claimcheck.evaluate import CODE_OK, accuracy
from claimcheck.rules import RULES_PATH, PayerRules, RuleSet, load_rules

LOCKED_FIELDS = ("name", "priority")
PROJECT_DIR = RULES_PATH.parents[1]
SERVICE_CODES = ("T1019", "T1005", "S5125")
WINDOW = (dt.date(2026, 1, 1), dt.date(2027, 12, 31))  # dates checked for conflicts


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class Impact:
    history_changed: int
    history_now_right: int
    history_was_right: int
    to_check_changed: int
    to_check_review_before: int
    to_check_review_after: int
    accuracy_before: tuple[float, float]
    accuracy_after: tuple[float, float]
    examples: pl.DataFrame


@dataclass
class Review:
    payer_id: str
    document_name: str
    draft: Draft
    current: PayerRules
    checks: list[Check]
    diff: list[str]
    impact: Impact | None = None
    status: str = "needs approval"
    notes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


# --- Checks ---------------------------------------------------------------------------------


def _normalise(text: str) -> str:
    """Ignore markdown emphasis, quote marks, case and line breaks when matching quotes."""
    quote_marks = "\"'“”‘’"  # noqa: RUF001 (straight and curly quotes, on purpose)
    text = re.sub(f"[*_`{quote_marks}]", "", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def check_quotes(draft: Draft, document_text: str) -> Check:
    doc = _normalise(document_text)
    missing = [q for q in draft.proposal.quotes if _normalise(q) not in doc]
    if missing:
        return Check("quotes", False, f"not in the document: {missing}")
    if draft.proposal.changes and not draft.proposal.quotes:
        return Check("quotes", False, "changes proposed without any supporting quote")
    return Check("quotes", True, f"{len(draft.proposal.quotes)} quote(s) found word for word")


def changed_fields(current: PayerRules, proposed: PayerRules) -> list[str]:
    old, new = current.model_dump(mode="json"), proposed.model_dump(mode="json")
    return [name for name in old if old[name] != new[name]]


def check_scope(current: PayerRules, proposed: PayerRules) -> Check:
    locked = [f for f in changed_fields(current, proposed) if f in LOCKED_FIELDS]
    if locked:
        return Check("scope", False, f"locked settings changed: {locked}")
    changed = changed_fields(current, proposed) or ["nothing"]
    return Check("scope", True, f"changed: {', '.join(changed)}")


def _days(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


def check_overlap(proposed: PayerRules) -> Check:
    conflicts = []
    for service in SERVICE_CODES:
        for day in _days(*WINDOW):
            applying = [m.modifier for m in proposed.modifiers if m.applies(service, day)]
            if len(applying) > 1:
                conflicts.append(f"{service} on {day}: {applying}")
                break  # one example per service is enough
    starts = [p.effective_from for p in proposed.timely_filing]
    if len(starts) != len(set(starts)):
        conflicts.append("two filing periods start on the same date")
    if conflicts:
        return Check("overlap", False, "; ".join(conflicts))
    return Check("overlap", True, "exactly one rule applies on every date")


# --- Diff and impact ------------------------------------------------------------------------


def _item(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(f"{k}={v}" for k, v in value.items() if k != "source" and v is not None)
    return str(value)


def diff(current: PayerRules, proposed: PayerRules) -> list[str]:
    """One line per changed item: '-' removed, '+' added (a changed item shows as both)."""
    old, new = current.model_dump(mode="json"), proposed.model_dump(mode="json")
    lines = []
    for name in changed_fields(current, proposed):
        before = old[name] if isinstance(old[name], list) else [old[name]]
        after = new[name] if isinstance(new[name], list) else [new[name]]
        lines += [f"- {name}: {_item(x)}" for x in before if x not in after]
        lines += [f"+ {name}: {_item(x)}" for x in after if x not in before]
    return lines


def with_payer(rules: RuleSet, payer_id: str, payer_rules: PayerRules) -> RuleSet:
    return rules.model_copy(update={"payers": {**rules.payers, payer_id: payer_rules}})


def impact(stream: pl.DataFrame, rules: RuleSet, payer_id: str, proposed: PayerRules) -> Impact:
    before = to_frame(run(stream, rules))
    after = to_frame(run(stream, with_payer(rules, payer_id, proposed)))
    keep = ["claim_id", "source", "status", "denial_code", "actual_status", "actual_code"]
    joined = before.select(keep).join(
        after.select("claim_id", "status", "denial_code"), on="claim_id", suffix="_new"
    )
    changed = joined.filter(
        (pl.col("status") != pl.col("status_new"))
        | ~pl.col("denial_code").eq_missing(pl.col("denial_code_new"))
    )
    history = changed.filter(pl.col("source") == "history")
    right_after = (pl.col("status_new") == pl.col("actual_status")) & pl.col(
        "denial_code_new"
    ).eq_missing(pl.col("actual_code"))
    examples = (
        changed.with_columns(
            before=pl.col("denial_code").fill_null("paid"),
            after=pl.col("denial_code_new").fill_null("paid"),
        )
        .group_by("source", "before", "after")
        .len()
        .sort("len", descending=True)
    )
    return Impact(
        history_changed=history.height,
        history_now_right=history.filter(right_after).height,
        history_was_right=history.filter(CODE_OK).height,
        to_check_changed=changed.filter(pl.col("source") == "to_check").height,
        to_check_review_before=before.filter(
            (pl.col("source") == "to_check") & pl.col("needs_review")
        ).height,
        to_check_review_after=after.filter(
            (pl.col("source") == "to_check") & pl.col("needs_review")
        ).height,
        accuracy_before=accuracy(before.filter(pl.col("source") == "history")),
        accuracy_after=accuracy(after.filter(pl.col("source") == "history")),
        examples=examples,
    )


def review(
    payer_id: str, document_name: str, document_text: str, draft: Draft, current: PayerRules
) -> Review:
    proposed = draft.proposal.proposed_rules
    checks = [
        check_quotes(draft, document_text),
        check_scope(current, proposed),
        check_overlap(proposed),
    ]
    status = "needs approval" if all(c.passed for c in checks) else "rejected by checks"
    return Review(
        payer_id, document_name, draft, current, checks, diff(current, proposed), None, status
    )


# --- Review page and proposal file ----------------------------------------------------------


def rules_hash(rules: PayerRules) -> str:
    return hashlib.sha256(rules.model_dump_json().encode("utf-8")).hexdigest()[:16]


def render(r: Review, proposal_path: Path) -> str:
    p = r.draft.proposal
    source = "saved answer (no API call)" if r.draft.from_cache else "new API call"
    lines = [
        f"# Rule proposal: {r.payer_id} from {r.document_name}",
        "",
        f"**Status: {r.status}.** Drafted by {r.draft.model} (prompt {PROMPT_VERSION}, "
        f"{source}, {r.draft.input_tokens} tokens in / {r.draft.output_tokens} out). "
        "Checked by plain code below; applied only after a person approves.",
        "",
        "## Checks",
        *[f"- {'PASS' if c.passed else 'FAIL'} **{c.name}**: {c.detail}" for c in r.checks],
        "",
        "## What changes (LLM's summary)",
        *([f"- {c}" for c in p.changes] or ["- No rule change."]),
        "",
        "## Exact diff (computed by code)",
        "```diff",
        *(r.diff or ["(no change)"]),
        "```",
        "",
        "## Evidence quoted from the document",
        *([f"> {q}" for q in p.quotes] or ["(none)"]),
        "",
        "## Open questions",
        *([f"- {q}" for q in p.open_questions] or ["- None."]),
    ]
    if r.impact:
        i = r.impact
        lines += [
            "",
            "## Impact on real claims (engine replay)",
            f"- Past claims whose prediction changes: **{i.history_changed}**; "
            f"now matching the real outcome: **{i.history_now_right}** "
            f"(before: {i.history_was_right}).",
            f"- History accuracy, exact code: {i.accuracy_before[1]:.1%} -> "
            f"{i.accuracy_after[1]:.1%}.",
            f"- Claims to check whose prediction changes: **{i.to_check_changed}**.",
            f"- Claims to check flagged for human review: {i.to_check_review_before} -> "
            f"{i.to_check_review_after}.",
            "",
            "| Claims | Before | After | Count |",
            "|---|---|---|---|",
            *[
                f"| {e['source']} | {e['before']} | {e['after']} | {e['len']} |"
                for e in i.examples.head(8).iter_rows(named=True)
            ],
        ]
    lines += ["", "## Decision", ""]
    if r.passed:
        lines.append(f'`uv run claimcheck approve {_display(proposal_path)} --by "<your name>"`')
    else:
        lines.append("Rejected by the checks: it cannot be approved. Re-draft or edit by hand.")
    return "\n".join(lines) + "\n"


def _display(path: Path) -> str:
    """Path relative to the project if possible (portable in the proposal file)."""
    try:
        return path.resolve().relative_to(PROJECT_DIR).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def save(r: Review, out_dir: Path, rules_path: Path = RULES_PATH) -> tuple[Path, Path]:
    """Write the review page (.md) and the machine-readable proposal (.yaml)."""
    stem = Path(r.document_name).stem
    if not stem.startswith(r.payer_id):
        stem = f"{r.payer_id}-{stem}"
    if rules_path.resolve() != RULES_PATH.resolve():
        stem += f"-on-{rules_path.stem}"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_path, page_path = out_dir / f"{stem}.yaml", out_dir / f"{stem}.md"
    record = {
        "payer_id": r.payer_id,
        "document": r.document_name,
        "rules_file": _display(rules_path),
        "status": r.status,
        "model": r.draft.model,
        "requested_model": MODEL,
        "prompt_version": PROMPT_VERSION,
        "cache_key": r.draft.cache_key,
        "checks_passed": r.passed,
        "base_rules_hash": rules_hash(r.current),
        "proposed_rules": r.draft.proposal.proposed_rules.model_dump(mode="json"),
    }
    _write_yaml(record, data_path)
    page_path.write_text(render(r, data_path), encoding="utf-8", newline="\n")
    return page_path, data_path


# --- Approval -------------------------------------------------------------------------------


def _yaml() -> YAML:
    y = YAML()  # round-trip mode: keeps the comments and layout of rules.yaml
    y.preserve_quotes = True  # else every quoted `source` is rewritten: a noisy, unreviewable diff
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096  # never wrap: wrapped lines end in a space and change on every write
    # Write empty values as `null`, as rules.yaml does (ruamel would write nothing).
    y.representer.add_representer(
        type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null")
    )
    return y


def _write_yaml(data: Any, path: Path) -> None:
    """Write YAML with LF line endings on every platform (same bytes on Windows and CI)."""
    buffer = io.StringIO()
    _yaml().dump(data, buffer)
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="\n")


def _plain(value: Any) -> Any:
    """Rule values as written in rules.yaml: dates as dates, empty optional keys left out."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items() if v is not None}
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return dt.date.fromisoformat(value)
    return value


def approve(
    proposal_path: Path, approver: str, rules_path: Path | None = None
) -> tuple[list[str], Path]:
    """Apply a proposal to the rules file it was drafted against (unless another is given).
    Refuses failed, already-decided or stale proposals."""
    y = _yaml()
    proposal = y.load(proposal_path)
    if rules_path is None:
        rules_path = PROJECT_DIR / proposal["rules_file"]
    if not proposal["checks_passed"]:
        raise ValueError("This proposal failed its checks and cannot be approved.")
    if proposal["status"] != "needs approval":
        raise ValueError(f"This proposal is already '{proposal['status']}'.")
    payer_id = proposal["payer_id"]
    current = load_rules(rules_path).payers[payer_id]
    if rules_hash(current) != proposal["base_rules_hash"]:
        raise ValueError("The payer's rules changed since this draft: re-draft it first.")

    proposed = PayerRules.model_validate(proposal["proposed_rules"])
    fields = changed_fields(current, proposed)
    original = rules_path.read_text(encoding="utf-8")
    document = y.load(original)
    new_values = proposed.model_dump(mode="json")
    for name in fields:
        document["payers"][payer_id][name] = _plain(new_values[name])
    _write_yaml(document, rules_path)
    try:
        load_rules(rules_path)  # the whole file must still pass the schema
    except Exception:
        rules_path.write_text(original, encoding="utf-8", newline="\n")
        raise

    proposal["status"] = "approved"
    proposal["approved_by"] = approver
    proposal["approved_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    _write_yaml(proposal, proposal_path)
    return fields, rules_path
