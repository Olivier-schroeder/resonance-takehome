"""How well does the claim check work? Measured on the history, without fooling ourselves.

- Full-history replay with document-only rules: nothing is fitted, so every past claim is
  fair test data.
- Walk-forward for anything learned from outcomes: test on each month of date of service
  (Jul..Oct), learning only from claims whose date of service and submission were before that
  month. Three variants show what each piece adds (ablation):
    V1 documents only, neutral code order (D01..D10)
    V2 + Summit's inferred whole-hours rule, used only once the training months show it
    V3 + the payer priority order learned from the training months
- Bootstrap confidence intervals; per-code precision and recall; errors in dollars.
"""

import datetime as dt
from dataclasses import dataclass

import polars as pl

from claimcheck.engine import run, to_frame
from claimcheck.markdown import pct, table, usd
from claimcheck.precedence import learn_priority
from claimcheck.rules import DENIAL_CODES, Priority, RuleSet

TEST_MONTHS = [7, 8, 9, 10]  # July..October 2026 (June is the first training month)
YEAR = 2026
MIN_DENIALS_TO_KNOW_A_RULE = 3  # an inferred rule is "known" once training shows this many
BOOTSTRAP_SAMPLES = 1000
NEUTRAL = Priority(order=list(DENIAL_CODES), source="Neutral order (D01..D10): nothing learned")

# Denials a biller can fix before submitting (D03: window closed; D05: just don't send it).
FIXABLE = ["D01", "D02", "D04", "D06", "D07", "D08", "D09", "D10"]


@dataclass(frozen=True)
class Variant:
    name: str
    description: str
    inferred_rules: bool
    learned_priority: bool


VARIANTS = [
    Variant("V1", "Documents only (neutral code order)", False, False),
    Variant("V2", "+ inferred Summit whole-hours rule", True, False),
    Variant("V3", "+ learned payer priority order", True, True),
]


# --- Rule sets for a variant ----------------------------------------------------------------


def documents_only(rules: RuleSet) -> RuleSet:
    """Drop rules marked undocumented (inferred from denials)."""
    payers = {
        name: p.model_copy(
            update={
                "billing_increment": p.billing_increment
                if p.billing_increment and p.billing_increment.documented
                else None
            }
        )
        for name, p in rules.payers.items()
    }
    return rules.model_copy(update={"payers": payers})


def with_priority(rules: RuleSet, orders: dict[str, Priority]) -> RuleSet:
    payers = {
        name: p.model_copy(update={"priority": orders.get(name, NEUTRAL)})
        for name, p in rules.payers.items()
    }
    return rules.model_copy(update={"payers": payers})


# --- Walk-forward ---------------------------------------------------------------------------


def month_start(month: int) -> dt.date:
    return dt.date(YEAR, month, 1)


def known_before(test_month: int) -> pl.Expr:
    """Past claims whose outcome was knowable before the test month began: date of service
    and submission both earlier (adjudication lag ignored)."""
    start = month_start(test_month)
    return (
        (pl.col("source") == "history")
        & (pl.col("date_of_service") < start)
        & (pl.col("submitted_date") < start)
    )


def claims_in_month(verdicts: pl.DataFrame, test_month: int) -> pl.DataFrame:
    return verdicts.filter(
        (pl.col("source") == "history") & (pl.col("date_of_service").dt.month() == test_month)
    )


def rules_for_fold(
    rules: RuleSet, stream: pl.DataFrame, variant: Variant, test_month: int
) -> RuleSet:
    """The rules a variant would have had at the start of `test_month`."""
    neutral = with_priority(rules, {})
    base = documents_only(neutral)
    if not variant.inferred_rules:
        return base
    # The inferred rule counts as known only if the training months already show it.
    train = stream.filter(known_before(test_month))
    known = train.filter(pl.col("actual_code") == "D10").height >= MIN_DENIALS_TO_KNOW_A_RULE
    with_inferred = neutral if known else base
    if not variant.learned_priority:
        return with_inferred
    # Learn the order from the training months only.
    train_ids = set(train["claim_id"])
    train_verdicts = [v for v in run(stream, with_inferred) if v.claim.claim_id in train_ids]
    start = month_start(test_month)
    learned = {
        payer: Priority(order=order, source=f"Learned from claims before {start}")
        for payer, order in learn_priority(train_verdicts).items()
    }
    return with_priority(with_inferred, learned)


def walk_forward(stream: pl.DataFrame, rules: RuleSet) -> pl.DataFrame:
    """Predictions for every test month and variant, one row per (variant, claim)."""
    frames = []
    for variant in VARIANTS:
        for month in TEST_MONTHS:
            fold_rules = rules_for_fold(rules, stream, variant, month)
            verdicts = to_frame(run(stream, fold_rules))
            frames.append(
                claims_in_month(verdicts, month).with_columns(
                    variant=pl.lit(variant.name), test_month=pl.lit(month)
                )
            )
    return pl.concat(frames)


def full_history_documents_only(stream: pl.DataFrame, rules: RuleSet) -> pl.DataFrame:
    """Nothing fitted: every past claim is test data."""
    verdicts = to_frame(run(stream, documents_only(with_priority(rules, {}))))
    return verdicts.filter(pl.col("source") == "history")


# --- Metrics --------------------------------------------------------------------------------

STATUS_OK = pl.col("status") == pl.col("actual_status")
CODE_OK = STATUS_OK & pl.col("denial_code").eq_missing(pl.col("actual_code"))


def accuracy(df: pl.DataFrame) -> tuple[float, float]:
    """(paid/denied accuracy, exact denial-code accuracy)."""
    out = df.select(STATUS_OK.mean().alias("status_ok"), CODE_OK.mean().alias("code_ok"))
    return float(out.item(0, 0)), float(out.item(0, 1))


def bootstrap_ci(
    df: pl.DataFrame, samples: int = BOOTSTRAP_SAMPLES
) -> dict[str, tuple[float, float]]:
    """95% intervals for both accuracies, by resampling claims with replacement."""
    status, code = [], []
    for seed in range(samples):
        s, c = accuracy(df.sample(fraction=1.0, with_replacement=True, seed=seed))
        status.append(s)
        code.append(c)

    def interval(values: list[float]) -> tuple[float, float]:
        values = sorted(values)
        return values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]

    return {"status": interval(status), "code": interval(code)}


def per_code(df: pl.DataFrame) -> pl.DataFrame:
    """Precision and recall per denial code ('paid' included as a class)."""
    labelled = df.with_columns(
        actual=pl.col("actual_code").fill_null("paid"),
        predicted=pl.col("denial_code").fill_null("paid"),
    )
    rows = []
    for code in ["paid", *DENIAL_CODES, "D99"]:
        actual = labelled.filter(pl.col("actual") == code).height
        predicted = labelled.filter(pl.col("predicted") == code).height
        hit = labelled.filter((pl.col("actual") == code) & (pl.col("predicted") == code)).height
        if actual or predicted:
            rows.append(
                {
                    "code": code,
                    "actual": actual,
                    "predicted": predicted,
                    "precision": hit / predicted if predicted else None,
                    "recall": hit / actual if actual else None,
                }
            )
    return pl.DataFrame(rows)


def error_costs(df: pl.DataFrame) -> dict[str, float]:
    """The two kinds of error in claims and dollars, and the denied dollars caught in time."""
    missed = df.filter((pl.col("actual_status") == "denied") & (pl.col("status") == "paid"))
    false_alarm = df.filter((pl.col("actual_status") == "paid") & (pl.col("status") == "denied"))
    denied = df.filter(pl.col("actual_status") == "denied")
    caught = denied.filter(pl.col("status") == "denied")
    fixable = caught.filter(pl.col("actual_code").is_in(FIXABLE))
    return {
        "missed_denials": missed.height,
        "missed_denials_usd": float(missed["billed_amount"].sum()),
        "false_alarms": false_alarm.height,
        "false_alarms_usd": float(false_alarm["billed_amount"].sum()),
        "denied_usd": float(denied["billed_amount"].sum()),
        "caught_usd": float(caught["billed_amount"].sum()),
        "caught_fixable_usd": float(fixable["billed_amount"].sum()),
    }


def top_errors(df: pl.DataFrame, n: int = 8) -> pl.DataFrame:
    return (
        df.filter(~CODE_OK)
        .with_columns(
            actual=pl.col("actual_code").fill_null("paid"),
            predicted=pl.col("denial_code").fill_null("paid"),
        )
        .group_by("actual", "predicted")
        .len()
        .sort("len", "actual", "predicted", descending=[True, False, False])  # ties: stable
        .head(n)
    )


# --- Report ---------------------------------------------------------------------------------

HOW_IT_IS_TESTED = f"""\
- **Walk-forward by month of date of service.** For each test month (July to October),
  anything learned from outcomes uses only past claims whose date of service and submission
  were both before that month. No random folds: they would leak effective dates and break
  the order-dependent checks.
- **Ablation.** V1 uses only the payer documents. V2 adds Summit's whole-hours rule, inferred
  from denials and switched on only once the training months show at least
  {MIN_DENIALS_TO_KNOW_A_RULE} such denials. V3 adds each payer's priority order, learned from
  the training months.
- **Running totals** (duplicates, authorization units, daily maximum) use the actual outcome
  of earlier past claims and the predicted outcome of claims to check."""

LIMITS = """\
- **About 2% of denials cannot be predicted.** 'Denied - contact payer' and 'Under review'
  carry no reason, and those claims break no rule. They look random: similar rates by payer,
  agency, service and month.
- **Label noise.** Some whole-hours (amendment 3) denials are coded D99, not D10.
- **Drift is visible.** In July the whole-hours rule is not yet known, so those denials are
  missed; from August it is learned. A new rule costs about a month of misses unless a person
  or the rule-drafting step catches it earlier.
- **Synthetic data generated by rules.** A rules engine fits it unusually well. Real payers
  are noisier, so live accuracy must be monitored, not assumed.
- **Assumptions.** An earlier claim's outcome is known when a later one is checked
  (adjudication lag ignored); same-day submissions are ordered by claim ID."""


def _accuracy_row(label: str, df: pl.DataFrame) -> list[str]:
    status, code = accuracy(df)
    return [label, str(df.height), pct(status), pct(code)]


def _variant(wf: pl.DataFrame, name: str, month: int | None = None) -> pl.DataFrame:
    df = wf.filter(pl.col("variant") == name)
    return df if month is None else df.filter(pl.col("test_month") == month)


def render_report(full: pl.DataFrame, wf: pl.DataFrame) -> str:
    final = _variant(wf, "V3")
    ci = bootstrap_ci(final)
    status, code = accuracy(final)
    costs = error_costs(final)
    baseline = final.filter(pl.col("actual_status") == "paid").height / final.height

    headline = (
        f"**Walk-forward, Jul-Oct 2026 ({final.height} past claims, final variant V3): "
        f"paid/denied {pct(status)} (95% CI {pct(ci['status'][0])} to {pct(ci['status'][1])}), "
        f"exact denial code {pct(code)} (95% CI {pct(ci['code'][0])} to {pct(ci['code'][1])}).** "
        f"Predicting 'paid' for everything scores {pct(baseline)}."
    )
    ablation = table(
        ["Variant", "Claims", "Paid/denied", "Exact code"],
        [["Baseline: predict 'paid' for everything", str(final.height), pct(baseline), "-"]]
        + [_accuracy_row(f"{v.name}: {v.description}", _variant(wf, v.name)) for v in VARIANTS],
    )
    reference = table(
        ["Replay", "Claims", "Paid/denied", "Exact code"],
        [_accuracy_row("Full history Jun-Oct, documents only (nothing fitted)", full)],
    )
    months = table(
        ["Test month", "Claims", "V1 code", "V2 code", "V3 code"],
        [
            [month_start(m).strftime("%B"), str(_variant(wf, "V3", m).height)]
            + [pct(accuracy(_variant(wf, v, m))[1]) for v in ("V1", "V2", "V3")]
            for m in TEST_MONTHS
        ],
    )
    code_table = table(
        ["Code", "Actual", "Predicted", "Precision", "Recall"],
        [
            [
                r["code"],
                str(r["actual"]),
                str(r["predicted"]),
                pct(r["precision"]),
                pct(r["recall"]),
            ]
            for r in per_code(final).iter_rows(named=True)
        ],
    )
    errors = table(
        ["Actual", "Predicted", "Claims"],
        [
            [r["actual"], r["predicted"], str(r["len"])]
            for r in top_errors(final).iter_rows(named=True)
        ],
    )
    n_denied = str(final.filter(pl.col("actual_status") == "denied").height)
    money = table(
        ["Measure", "Claims", "Billed"],
        [
            ["Denied in the test months", n_denied, usd(costs["denied_usd"])],
            ["Denials caught before submission", "", usd(costs["caught_usd"])],
            ["... of which fixable by the biller", "", usd(costs["caught_fixable_usd"])],
            [
                "Missed: predicted paid, actually denied (the costly error)",
                str(costs["missed_denials"]),
                usd(costs["missed_denials_usd"]),
            ],
            [
                "False alarm: predicted denied, actually paid",
                str(costs["false_alarms"]),
                usd(costs["false_alarms_usd"]),
            ],
        ],
    )
    sections = [
        "# Evaluation report",
        "Generated by `uv run claimcheck evaluate`. Do not edit by hand.",
        headline,
        "## How it is tested",
        HOW_IT_IS_TESTED,
        "## Results",
        ablation,
        reference,
        "### By test month",
        months,
        "### By denial code (V3)",
        code_table,
        "### Most frequent errors (V3)",
        errors,
        "## In dollars (V3)",
        money,
        "## Limits",
        LIMITS,
    ]
    return "\n\n".join(sections) + "\n"
