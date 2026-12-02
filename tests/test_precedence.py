"""Learning the payer's priority order from past denials."""

from claimcheck.checks import Failure
from claimcheck.engine import Verdict
from claimcheck.precedence import learn_priority
from claimcheck.rules import DenialCode
from tests.toy import claim


def _denial(payer: str, failed: list[DenialCode], reported: str) -> Verdict:
    c = claim(payer=payer, source="history", actual_status="denied", actual_code=reported)
    failures = [Failure(code, "", "", "") for code in failed]
    return Verdict(c, "denied", failed[0], failures, needs_review=False, review_reason=None)


def _before(order: list[DenialCode], a: DenialCode, b: DenialCode) -> bool:
    return order.index(a) < order.index(b)


def test_head_to_head_evidence_decides_the_order() -> None:
    history = [_denial("PY03", ["D09", "D10"], "D10")] * 3 + [
        _denial("PY03", ["D09", "D03"], "D09"),
        _denial("PY03", ["D09", "D02"], "D09"),
    ]
    order = learn_priority(history)["PY03"]
    assert _before(order, "D10", "D09")  # direct evidence beats overall win counts
    assert _before(order, "D09", "D03")


def test_each_payer_has_its_own_order() -> None:
    history = [
        _denial("PY01", ["D07", "D09"], "D09"),
        _denial("PY03", ["D07", "D09"], "D07"),
    ]
    learned = learn_priority(history)
    assert _before(learned["PY01"], "D09", "D07")
    assert _before(learned["PY03"], "D07", "D09")


def test_a_payer_without_evidence_for_a_pair_borrows_from_the_others() -> None:
    history = [
        _denial("PY01", ["D02", "D03"], "D03"),
        _denial("PY02", ["D04", "D09"], "D09"),
    ]
    learned = learn_priority(history)
    assert _before(learned["PY02"], "D03", "D02")  # PY02 never showed this pair


def test_claims_with_a_single_failure_or_unexplained_code_are_ignored() -> None:
    history = [_denial("PY01", ["D03"], "D03"), _denial("PY01", ["D03", "D09"], "D99")]
    learned = learn_priority(history)
    assert learned["PY01"][:3] == ["D01", "D02", "D03"]  # no evidence: default order
