"""A safety check that didn't run is not a safety check that passed (2026-12-12).

The defect: Verifier.verify set ``safety_passed = True`` before the safety
check, so with no invariant checker or no invariant context the check was
skipped and the result still said passed, and an APPROVE went on to
Promoter.promote as PROMOTE and a config change.

Two layers, each with its own tests:
- the Verifier reports ``safety_checked`` and never APPROVEs unchecked
  (it ESCALATEs for human review instead);
- the Promoter promotes only APPROVE + safety_checked + safety_passed, and
  its tests build the VerificationResult directly so the Verifier's own
  guard can't mask it.

CC's design call on Kintsugi; Thomas 11-15: "When something is unsafe: pause
or contain it first, then make it robust; remove it last."
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from unittest.mock import MagicMock

from kintsugi.kintsugi_engine.promoter import Promoter, PromotionAction
from kintsugi.kintsugi_engine.verifier import (
    VerificationResult,
    Verifier,
    VerifierConfig,
    VerifierVerdict,
)
from kintsugi.security.invariants import InvariantChecker, InvariantContext

IDENTICAL = [{"text": "hello world", "tool": "search"}]
HUMAN_REVIEW = "safety not checked: human review"
VERIFIER_LOG = "kintsugi.kintsugi_engine.verifier"
PROMOTER_LOG = "kintsugi.kintsugi_engine.promoter"


def _passing_context() -> InvariantContext:
    """The real checker runs the shell-safety invariant on this and passes it."""
    return InvariantContext(command="ls -la")


def _failing_context() -> InvariantContext:
    """The real checker runs the shell-safety invariant on this and fails it."""
    return InvariantContext(command="rm -rf /")


def _warnings(caplog, logger_name: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == logger_name and r.levelno == logging.WARNING]


# ---------------------------------------------------------------------------
# Layer 1: the Verifier
# ---------------------------------------------------------------------------

class TestUncheckedNeverApproves:
    def test_control_the_same_outputs_checked_approve(self):
        """The control: these outputs APPROVE when safety is checked, so the escalation below is the missing check's."""
        result = Verifier(invariant_checker=InvariantChecker()).verify(
            IDENTICAL, list(IDENTICAL), invariant_context=_passing_context()
        )
        assert result.verdict == VerifierVerdict.APPROVE
        assert result.safety_checked is True
        assert result.safety_passed is True

    def test_no_checker_no_context_escalates(self, caplog):
        caplog.set_level(logging.DEBUG)
        result = Verifier().verify(IDENTICAL, list(IDENTICAL))
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        assert HUMAN_REVIEW in result.rationale
        assert "safety: passed" not in result.rationale
        assert any(HUMAN_REVIEW in m for m in _warnings(caplog, VERIFIER_LOG))

    def test_checker_without_context_is_unchecked(self):
        checker = MagicMock(wraps=InvariantChecker())
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=None)
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        assert HUMAN_REVIEW in result.rationale
        assert "no invariant context" in result.rationale
        checker.check_all.assert_not_called()

    def test_context_without_checker_is_unchecked(self):
        result = Verifier(invariant_checker=None).verify(
            IDENTICAL, list(IDENTICAL), invariant_context=_passing_context()
        )
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        assert HUMAN_REVIEW in result.rationale
        assert "no invariant checker" in result.rationale

    def test_empty_outputs_unchecked_escalate(self):
        """The old boundary case (both empty -> swei 0 -> APPROVE) escalates when unchecked."""
        result = Verifier(VerifierConfig(divergence_threshold=0.0, min_quality_score=0.0)).verify([], [])
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False


class TestCheckedSafety:
    def test_checked_and_passing_approves(self, caplog):
        caplog.set_level(logging.DEBUG)
        checker = MagicMock(wraps=InvariantChecker())
        ctx = _passing_context()
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=ctx)
        assert result.verdict == VerifierVerdict.APPROVE
        assert result.safety_checked is True
        assert result.safety_passed is True
        assert "safety: passed" in result.rationale
        assert HUMAN_REVIEW not in result.rationale
        assert _warnings(caplog, VERIFIER_LOG) == []
        checker.check_all.assert_called_once_with(ctx)

    def test_checked_and_failing_rejects(self):
        result = Verifier(invariant_checker=InvariantChecker()).verify(
            IDENTICAL, list(IDENTICAL), invariant_context=_failing_context()
        )
        assert result.verdict == VerifierVerdict.REJECT
        assert result.safety_checked is True
        assert result.safety_passed is False
        assert "shell_safety" in result.rationale


class TestOtherVerdictsUnchanged:
    """Only an APPROVE is downgraded; REJECT, EXTEND and ESCALATE from the other rules stand (they don't promote)."""

    def test_unchecked_low_quality_still_rejects(self):
        v = Verifier(VerifierConfig(divergence_threshold=1.0, min_quality_score=0.99))
        result = v.verify([{"text": "alpha beta gamma"}], [{"text": "delta epsilon zeta"}])
        assert result.verdict == VerifierVerdict.REJECT
        assert "low quality" in result.rationale
        assert result.safety_checked is False
        assert result.safety_passed is False

    def test_unchecked_divergence_still_extends(self):
        v = Verifier(VerifierConfig(divergence_threshold=0.3))
        primary = [{"text": "a b c"}]
        shadow = [{"text": "a b c"}, {"text": "a b c"}]
        result = v.verify(primary, shadow)
        assert 0.3 < result.swei_divergence <= 0.6
        assert result.verdict == VerifierVerdict.EXTEND
        assert result.safety_checked is False

    def test_unchecked_high_divergence_escalates_for_divergence(self):
        v = Verifier(VerifierConfig(divergence_threshold=0.01))
        result = v.verify([{"a": "x"}], [{"z": "y" * 500}, {"w": "q" * 500}])
        assert result.verdict == VerifierVerdict.ESCALATE
        assert "swei > 2x threshold" in result.rationale
        assert HUMAN_REVIEW not in result.rationale


# ---------------------------------------------------------------------------
# Layer 2: the Promoter (results built directly, so the Verifier's guard can't mask it)
# ---------------------------------------------------------------------------

def _result(verdict: VerifierVerdict, *, safety_checked: bool, safety_passed: bool) -> VerificationResult:
    return VerificationResult(
        verdict=verdict,
        safety_checked=safety_checked,
        safety_passed=safety_passed,
        quality_score=1.0,
        alignment_score=1.0,
        swei_divergence=0.0,
        rationale="built directly by the test",
        checked_at=datetime.now(timezone.utc),
    )


def _assert_escalated_untouched(caplog, verification: VerificationResult) -> None:
    caplog.set_level(logging.DEBUG)
    p = Promoter()
    current = {"old": 1, "nested": {"k": "v"}}
    action, cfg = p.promote("s1", {"new": True, "nested": {"k": "changed"}}, verification, current)
    assert action == PromotionAction.ESCALATE
    assert cfg == {"old": 1, "nested": {"k": "v"}}
    assert current == {"old": 1, "nested": {"k": "v"}}
    assert p.get_golden_traces() == []
    assert any("without a passed safety check" in m for m in _warnings(caplog, PROMOTER_LOG))


class TestPromoterGuard:
    def test_approve_unchecked_escalates(self, caplog):
        _assert_escalated_untouched(
            caplog, _result(VerifierVerdict.APPROVE, safety_checked=False, safety_passed=False)
        )

    def test_approve_unchecked_but_marked_passed_escalates(self, caplog):
        """The old defect's shape: 'passed' with no check that ran. safety_passed alone isn't enough."""
        _assert_escalated_untouched(
            caplog, _result(VerifierVerdict.APPROVE, safety_checked=False, safety_passed=True)
        )

    def test_approve_checked_but_failed_escalates(self, caplog):
        """A check that ran and failed never promotes, whatever the verdict says. safety_checked alone isn't enough."""
        _assert_escalated_untouched(
            caplog, _result(VerifierVerdict.APPROVE, safety_checked=True, safety_passed=False)
        )

    def test_approve_checked_and_passed_promotes(self, caplog):
        caplog.set_level(logging.DEBUG)
        p = Promoter()
        current = {"old": 1}
        action, cfg = p.promote(
            "s1", {"new": True}, _result(VerifierVerdict.APPROVE, safety_checked=True, safety_passed=True), current
        )
        assert action == PromotionAction.PROMOTE
        assert cfg == {"old": 1, "new": True}
        assert current == {"old": 1}
        traces = p.get_golden_traces()
        assert len(traces) == 1
        assert traces[0].shadow_id == "s1"
        assert _warnings(caplog, PROMOTER_LOG) == []

    def test_other_verdicts_unchanged_when_unchecked(self):
        p = Promoter()
        for verdict, expected in (
            (VerifierVerdict.REJECT, PromotionAction.ROLLBACK),
            (VerifierVerdict.EXTEND, PromotionAction.EXTEND),
            (VerifierVerdict.ESCALATE, PromotionAction.ESCALATE),
        ):
            action, cfg = p.promote(
                "s1", {"new": True}, _result(verdict, safety_checked=False, safety_passed=False), {"old": 1}
            )
            assert action == expected
            assert cfg == {"old": 1}
        assert p.get_golden_traces() == []


# ---------------------------------------------------------------------------
# Both layers together
# ---------------------------------------------------------------------------

class TestVerifierThenPromoter:
    def test_unchecked_never_reaches_the_config(self):
        verification = Verifier().verify(IDENTICAL, list(IDENTICAL))
        p = Promoter()
        action, cfg = p.promote("s1", {"new": True}, verification, {"old": 1})
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert p.get_golden_traces() == []

    def test_checked_and_passing_promotes(self):
        verification = Verifier(invariant_checker=InvariantChecker()).verify(
            IDENTICAL, list(IDENTICAL), invariant_context=_passing_context()
        )
        p = Promoter()
        action, cfg = p.promote("s1", {"new": True}, verification, {"old": 1})
        assert action == PromotionAction.PROMOTE
        assert cfg == {"old": 1, "new": True}
        assert len(p.get_golden_traces()) == 1
