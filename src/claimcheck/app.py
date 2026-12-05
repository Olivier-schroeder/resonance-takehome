"""Demo app: `uv run claimcheck app` (Streamlit).

Five screens, one per user:
- Claims to check  (billing specialist): what will be denied, why, how to fix it
- Rule updates     (rules owner): LLM drafts a change from a payer document, code checks it,
                   a person approves it
- How well it works (manager / reviewer): the evaluation reports
- Data quality     (analyst): what cleaning changed and what was found
- Open shifts      (scheduling coordinator, option 2 group case): who to offer each called-out
                   shift to, best first (`shifts` filters, `shiftmatch` scores)

The app only displays and triggers existing functions; all logic lives in the package.
"""

import os
import re
from pathlib import Path

import polars as pl
import streamlit as st
import yaml

from claimcheck import review
from claimcheck.clean import clean
from claimcheck.drafting import PROPOSALS_DIR, DraftingError, draft
from claimcheck.engine import run, to_frame
from claimcheck.evaluate import FIXABLE
from claimcheck.ingest import RAW_DIR, load_raw
from claimcheck.prepare import claim_stream
from claimcheck.rules import RULES_PATH, load_rules
from shiftmatch.load import Data, OpenShift
from shiftmatch.load import load as load_shift_data
from shiftmatch.pipeline import rank_all
from shiftmatch.rank import Ranking

PROJECT_DIR = RAW_DIR.parents[1]
REPORTS_DIR = PROJECT_DIR / "reports"
DEMO_RULES = PROJECT_DIR / "config" / "demo" / "rules_before_harbor_notice.yaml"
DOCUMENT_DIRS = [RAW_DIR / "payers", PROJECT_DIR / "tests" / "fixtures" / "documents"]


# --- Data (cached: the pipeline runs once per rules-file version) ---------------------------


def denial_meanings() -> dict[str, str]:
    """Code -> meaning, read from the data pack's denial_codes.md table."""
    text = (RAW_DIR / "denial_codes.md").read_text(encoding="utf-8")
    return dict(re.findall(r"^\| (D\d\d) \| (.+?) \|$", text, flags=re.MULTILINE))


@st.cache_data(show_spinner="Checking every claim...")
def verdicts(rules_mtime: float) -> pl.DataFrame:
    """All verdicts; `rules_mtime` makes the cache refresh when rules.yaml changes."""
    del rules_mtime
    return to_frame(run(claim_stream(clean(load_raw())), load_rules()))


@st.cache_data(show_spinner=False)
def stream() -> pl.DataFrame:
    return claim_stream(clean(load_raw()))


def smaller_headings(markdown: str) -> str:
    """Report headings are sized for a file; inside a tab they are shown three levels smaller."""
    return re.sub(r"^(#{1,3}) ", lambda m: "#" * (len(m.group(1)) + 3) + " ", markdown, flags=re.M)


def usd(value: object) -> str:
    return f"${float(str(value)):,.0f}"


# --- Screen 1: claims to check --------------------------------------------------------------


def claims_screen() -> None:
    all_claims = verdicts(RULES_PATH.stat().st_mtime).filter(pl.col("source") == "to_check")
    payer_names = {pid: p.name for pid, p in load_rules().payers.items()}
    denied = all_claims.filter(pl.col("status") == "denied")
    fixable = denied.filter(pl.col("denial_code").is_in(FIXABLE))

    st.subheader("Claims to check before submission")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Claims", f"{all_claims.height}", help="Not yet submitted")
    c2.metric(
        "Predicted denied",
        f"{denied.height}",
        f"{usd(denied['billed_amount'].sum())} billed",
        delta_color="off",
        delta_arrow="off",  # an amount, not a change: no up/down arrow
    )
    c3.metric(
        "Fixable before submission",
        f"{fixable.height}",
        f"{usd(fixable['billed_amount'].sum())} billed",
        delta_color="off",
        delta_arrow="off",
        help="Fixable codes: everything except late filing (D03) and duplicates (D05)",
    )
    c4.metric(
        "For human review",
        f"{all_claims['needs_review'].sum()}",
        help="Corrected claims, and claims resting on an undocumented payer rule",
    )

    f1, f2, f3 = st.columns([2, 2, 3])
    show = f1.selectbox(
        "Show", ["Predicted denied", "For human review", "Predicted paid", "All claims"]
    )
    payers = f2.multiselect(
        "Payer", list(payer_names), format_func=lambda p: f"{p} {payer_names[p]}"
    )
    search = f3.text_input("Claim, patient or agency ID", placeholder="e.g. C019037")

    table = all_claims
    if show == "Predicted denied":
        table = table.filter(pl.col("status") == "denied")
    elif show == "For human review":
        table = table.filter(pl.col("needs_review"))
    elif show == "Predicted paid":
        table = table.filter(pl.col("status") == "paid")
    if payers:
        table = table.filter(pl.col("payer").is_in(payers))
    if search:
        needle = search.strip().upper()
        table = table.filter(
            pl.any_horizontal(
                pl.col(c).str.contains(needle, literal=True)
                for c in ("claim_id", "patient_id", "agency_id")
            )
        )
    table = table.sort("billed_amount", "claim_id", descending=[True, False])  # money first

    shown = table.select(
        pl.col("claim_id").alias("Claim"),
        pl.col("payer").replace_strict(payer_names).alias("Payer"),
        pl.col("agency_id").alias("Agency"),
        pl.col("service_code").alias("Service"),
        pl.col("date_of_service").dt.strftime("%Y-%m-%d").alias("Date of service"),
        pl.col("units").alias("Units"),
        pl.col("billed_amount").alias("Billed"),
        pl.when(pl.col("status") == "paid")
        .then(pl.lit("paid"))
        .otherwise(pl.concat_str(pl.lit("denied "), pl.col("denial_code")))
        .alias("Prediction"),
        pl.col("needs_review").alias("Review"),
    )
    st.caption(f"{table.height} claims. Click a row to see why and how to fix it.")
    event = st.dataframe(
        shown,
        hide_index=True,
        width="stretch",
        height=320,
        on_select="rerun",
        selection_mode="single-row",
        key="claims_table",
        column_config={"Billed": st.column_config.NumberColumn(format="$%.2f")},
    )
    rows = event.selection.rows if event else []
    if table.height == 0:
        return
    claim_detail(table.row(rows[0] if rows else 0, named=True), payer_names)


def claim_detail(claim: dict[str, object], payer_names: dict[str, str]) -> None:
    meanings = denial_meanings()
    st.divider()
    payer = payer_names[str(claim["payer"])]
    st.markdown(
        f"**{claim['claim_id']}** · {payer} · {claim['service_code']} · "
        f"{claim['date_of_service']} · {claim['units']} units · {usd(claim['billed_amount'])}"
    )
    if claim["status"] == "paid":
        st.success("Expected to be **paid**: no payer rule is broken.")
    else:
        code = str(claim["denial_code"])
        st.error(f"Expected to be **denied {code}**: {meanings.get(code, '')}.")
    if claim["needs_review"]:
        st.warning(f"For human review: {claim['review_reason']}")

    reasons = str(claim["reasons"]).split(" | ") if claim["reasons"] else []
    fixes = str(claim["fixes"]).split(" | ") if claim["fixes"] else []
    sources = str(claim["sources"]).split(" | ") if claim["sources"] else []
    codes = str(claim["failed_rules"]).split(",") if claim["failed_rules"] else []
    if len(codes) > 1:
        st.caption(
            f"{len(codes)} rules broken. The payer reports one code (the first below, by this "
            "payer's order); fix all of them before submitting."
        )
    for code, reason, fix, source in zip(codes, reasons, fixes, sources, strict=True):
        with st.container(border=True):
            st.markdown(f"**{code}: {meanings.get(code, '')}**")
            st.markdown(f"{reason}  \n**Fix:** {fix}")
            st.caption(f"Rule source: {source}")


# --- Screen 2: rule updates -----------------------------------------------------------------


def documents() -> list[Path]:
    return sorted(p for d in DOCUMENT_DIRS for p in d.glob("PY*.md"))


def proposal_status(path: Path) -> dict[str, object]:
    data: dict[str, object] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def rules_screen() -> None:
    st.subheader("Rule updates: the LLM drafts, code checks, a person approves")
    st.caption(
        "The only LLM step: Claude reads a payer document and proposes new settings for that "
        "payer. It never writes code or decides a claim. Saved answers are reused, so this "
        "works offline."
    )

    with st.expander("Draft a change from a payer document", expanded=False):
        docs = documents()
        default = next(
            (i for i, d in enumerate(docs) if d.name.startswith("PY02_harbor_bulletin")), 0
        )
        doc = st.selectbox("Payer document", docs, index=default, format_func=lambda p: p.name)
        st.markdown(doc.read_text(encoding="utf-8"))
        which = st.radio(
            "Draft against",
            ["Demo: rules before Harbor's weekend notice", "Live rules"],
            horizontal=True,
        )
        rules_file = DEMO_RULES if which.startswith("Demo") else RULES_PATH
        if st.button("Draft with the LLM", type="primary"):
            draft_proposal(doc, rules_file)

    proposals = sorted(PROPOSALS_DIR.glob("*.md"))
    if not proposals:
        st.info("No proposals yet.")
        return
    page = st.selectbox(
        "Proposal",
        proposals,
        index=len(proposals) - 1,
        format_func=lambda p: p.stem,
        key="proposal",
    )
    data_path = page.with_suffix(".yaml")
    status = proposal_status(data_path)
    approvable = status["checks_passed"] and status["status"] == "needs approval"

    left, right = st.columns([3, 1])
    with right, st.container(border=True):
        st.markdown(f"**Status:** {status['status']}")
        if status.get("approved_by"):
            st.markdown(f"Approved by {status['approved_by']} at {status['approved_at']}")
        st.caption(f"Rules file: `{status['rules_file']}`")
        name = st.text_input("Your name", disabled=not approvable)
        if st.button("Approve", disabled=not (approvable and name), type="primary"):
            try:
                fields, target = review.approve(data_path, name)
            except ValueError as e:
                st.error(str(e))
            else:
                st.cache_data.clear()
                st.success(f"Approved. Changed in {target.name}: {', '.join(fields)}.")
                st.rerun()
    with left:
        text = page.read_text(encoding="utf-8").split("## Decision")[0]
        # The page was written at draft time; show the proposal's current status instead.
        text = re.sub(r"\*\*Status: [^*]+\.\*\*", f"**Status: {status['status']}.**", text)
        st.markdown(smaller_headings(text))


def draft_proposal(doc: Path, rules_file: Path) -> None:
    payer_id = doc.name[:4]
    rules = load_rules(rules_file)
    current = rules.payers[payer_id]
    text = doc.read_text(encoding="utf-8")
    try:
        with st.spinner("Drafting (saved answer if this exact question was asked before)..."):
            d = draft(doc.name, text, current)
    except DraftingError as e:
        st.error(f"No proposal: {e}")
        return
    except Exception as e:  # e.g. no saved answer and no API key
        key_set = bool(os.environ.get("ANTHROPIC_API_KEY"))
        hint = "" if key_set else " No saved answer exists and ANTHROPIC_API_KEY is not set."
        st.error(f"Could not draft: {type(e).__name__}.{hint}")
        return
    r = review.review(payer_id, doc.name, text, d, current)
    if r.passed:
        r.impact = review.impact(stream(), rules, payer_id, d.proposal.proposed_rules)
    page, _ = review.save(r, PROPOSALS_DIR, rules_file)
    st.session_state["proposal"] = page
    st.success(f"Proposal written: {page.name} ({'saved answer' if d.from_cache else 'new call'}).")


# --- Screens 3 and 4: reports ---------------------------------------------------------------


def report(name: str, command: str) -> None:
    path = REPORTS_DIR / name
    if path.exists():
        st.markdown(smaller_headings(path.read_text(encoding="utf-8")))
    else:
        st.info(f"Report not generated yet: run `uv run claimcheck {command}`.")


# --- Screen 5: open shifts ------------------------------------------------------------------


@st.cache_resource(show_spinner="Ranking caregivers for the open shifts...")
def open_shift_results() -> tuple[Data, list[tuple[OpenShift, Ranking]]]:
    """Read-only after loading, so cached as a resource (no copy per rerun)."""
    data = load_shift_data()
    return data, rank_all(data)


def shifts_screen() -> None:
    data, results = open_shift_results()
    filled = sum(1 for _, r in results if r.candidates)

    st.subheader("Open shifts: who to offer each one to")
    st.caption(
        "Agency rules decide who may cover (shifts.eligibility); the score ranks them on "
        "continuity with the patient, reliability, reply speed, distance, preferred gender and "
        "spare hours. Plain code, no LLM."
    )
    c1, c2, c3 = st.columns(3)
    c1.metric("Open shifts", f"{len(results)}", help="Call-outs on Mon 30 Nov and Tue 1 Dec")
    c2.metric("With candidates", f"{filled}", help="At least one caregiver meets every rule")
    c3.metric(
        "Need a coordinator",
        f"{len(results) - filled}",
        help="Nobody meets every agency rule: escalate, with near misses where there are any",
    )
    disagree = [s.shift_id for s, r in results if r.disagreements]
    if disagree:
        st.warning(f"The two eligibility rule sets disagree on {', '.join(disagree)}: check.")

    overview = pl.DataFrame(
        [
            {
                "Shift": s.shift_id,
                "Patient": s.patient_id,
                "When": f"{s.start:%a %d %b %H:%M}-{s.end:%H:%M}",
                "Call-out reason": s.call_out_reason,
                "Candidates": len(r.candidates),
                "Top caregiver": r.candidates[0].name if r.candidates else "nobody suitable",
                "Top score": r.candidates[0].score if r.candidates else None,
            }
            for s, r in results
        ]
    )
    st.caption(f"{len(results)} shifts. Click a row to see the ranked caregivers.")
    event = st.dataframe(
        overview,
        hide_index=True,
        width="stretch",
        height=320,
        on_select="rerun",
        selection_mode="single-row",
        key="shifts_table",
        column_config={"Top score": st.column_config.NumberColumn(format="%.1f")},
    )
    rows = event.selection.rows if event else []
    shift, ranking = results[rows[0] if rows else 0]
    shift_detail(shift, ranking, data)


def shift_detail(shift: OpenShift, ranking: Ranking, data: Data) -> None:
    p = data.patients[shift.patient_id]
    st.divider()
    needs = [p.care_needs, p.language, *sorted(p.required_certifications)]
    if p.gender_rule != "none":
        needs.append(f"{p.gender_rule} {p.gender}")
    st.markdown(
        f"**{shift.shift_id}** · patient {p.patient_id} · "
        f"{shift.start:%a %d %b %H:%M}-{shift.end:%H:%M} · {' · '.join(needs)}"
    )
    st.caption(
        f"{shift.original_caregiver_id} called out at {shift.reported_at:%a %H:%M} "
        f"({shift.call_out_reason})."
    )

    if ranking.candidates:
        st.success(f"Offer in this order: {len(ranking.candidates)} caregivers meet every rule.")
        table = pl.DataFrame(
            [
                {
                    "Rank": i,
                    "Caregiver": c.caregiver_id,
                    "Name": c.name,
                    "Score": c.score,
                    "Visits to patient": c.visits_together,
                    "km": c.distance_km,
                    "Flags": ", ".join(f.replace("_", " ") for f in c.flags),
                    **{k.replace("_", " ").capitalize(): v for k, v in c.parts.items()},
                }
                for i, c in enumerate(ranking.candidates, 1)
            ]
        )
        st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            column_config={
                "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.1f")
            },
        )
        st.caption(
            "Score parts are 0-1. 'needs overtime approval': a coordinator must approve before "
            "the offer goes out. 'text first': the caregiver asked to be texted, not called."
        )
    else:
        st.error("Nobody meets every agency rule: escalate to a coordinator.")
        misses = ranking.near_misses()
        if misses:
            st.markdown("**Near misses** (fail one rule a coordinator could work around):")
            st.dataframe(
                pl.DataFrame(
                    {
                        "Caregiver": [e.caregiver_id for e in misses],
                        "Name": [data.caregivers[e.caregiver_id].name for e in misses],
                        "Only blocker": [e.reasons[0] for e in misses],
                    }
                ),
                hide_index=True,
                width="stretch",
            )
        else:
            st.caption(
                "No near misses: everyone fails a rule that protects the patient (language, "
                "gender, skill, certification) or agency policy."
            )

    with st.expander(f"Why the other {len(ranking.excluded)} caregivers are excluded"):
        st.dataframe(
            pl.DataFrame(
                {
                    "Caregiver": [e.caregiver_id for e in ranking.excluded],
                    "Name": [data.caregivers[e.caregiver_id].name for e in ranking.excluded],
                    "Reasons": ["; ".join(e.reasons) for e in ranking.excluded],
                }
            ),
            hide_index=True,
            width="stretch",
        )


def main() -> None:
    st.set_page_config(page_title="claimcheck", layout="wide")
    st.title("claimcheck: pre-submission claim check")
    st.caption(
        "Exchange4Health case (synthetic data). Payer rules are checked by plain code; an LLM "
        "only drafts rule updates, which a person approves."
    )
    tabs = st.tabs(
        ["Claims to check", "Rule updates", "How well it works", "Data quality", "Open shifts"]
    )
    with tabs[0]:
        claims_screen()
    with tabs[1]:
        rules_screen()
    with tabs[2]:
        report("evaluation.md", "evaluate")
        st.divider()
        report("rule_drafting_eval.md", "eval-drafting")
    with tabs[3]:
        report("data_quality.md", "quality")
    with tabs[4]:
        shifts_screen()


main()
