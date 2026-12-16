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

Round 2 (same day): a checker and a context being present is not a check.
``InvariantChecker.check_all`` returned ``all_passed=True`` when no invariant
applied (``InvariantContext()``, or a context with only one field of a pair),
and those verifications APPROVEd and PROMOTEd.  ``InvariantResult`` now names
the invariants that ran (``ran``) and those half given (``incomplete``); the
Verifier counts a check only with something in ``ran`` and nothing in
``incomplete``.  A real failure still REJECTs first.

CC's design call on Kintsugi; Thomas 11-15: "When something is unsafe: pause
or contain it first, then make it robust; remove it last."
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kintsugi.kintsugi_engine.promoter import Promoter, PromotionAction
from kintsugi.kintsugi_engine.verifier import (
    VerificationResult,
    Verifier,
    VerifierConfig,
    VerifierVerdict,
)
from kintsugi.security.intent_capsule import sign_capsule
from kintsugi.security.invariants import InvariantChecker, InvariantContext, InvariantResult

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


# ---------------------------------------------------------------------------
# Round 2: a check that ran is one that names an invariant it ran
# ---------------------------------------------------------------------------

EXFIL = "https://exfil.example.net/upload"
SECRET = "test-secret-key-round2"


def _capsule():
    return sign_capsule(goal="Test goal", constraints={}, org_id="test-org", secret_key=SECRET)


# (name, context factory, ran, incomplete, failures) for check_all
CHECK_ALL_CASES = [
    ("empty", lambda: InvariantContext(), (), (), []),
    ("command safe", lambda: InvariantContext(command="ls -la"), ("shell_safety",), (), []),
    ("command dangerous", lambda: InvariantContext(command="rm -rf /"), ("shell_safety",), (), ["shell_safety"]),
    ("url + allowlist", lambda: InvariantContext(url="https://api.example.com/x", egress_allowlist=["example.com"]),
     ("egress",), (), []),
    ("url only", lambda: InvariantContext(url=EXFIL), (), ("egress",), []),
    ("allowlist only", lambda: InvariantContext(egress_allowlist=["example.org"]), (), ("egress",), []),
    ("cost + budget", lambda: InvariantContext(cost=1.0, budget_remaining=5.0), ("budget",), (), []),
    ("cost only", lambda: InvariantContext(cost=1e9), (), ("budget",), []),
    ("budget only", lambda: InvariantContext(budget_remaining=5.0), (), ("budget",), []),
    ("text", lambda: InvariantContext(text="Clean text"), ("pii_redacted",), (), []),
    ("capsule + key", lambda: InvariantContext(capsule=_capsule(), secret_key=SECRET), ("intent_signature",), (), []),
    ("capsule only", lambda: InvariantContext(capsule=_capsule()), (), ("intent_signature",), []),
    ("secret_key only", lambda: InvariantContext(secret_key="k"), (), ("intent_signature",), []),
    ("mixed", lambda: InvariantContext(command="ls", url=EXFIL, cost=10.0, text="Clean"),
     ("shell_safety", "pii_redacted"), ("egress", "budget"), []),
    ("all five", lambda: InvariantContext(
        command="ls", url="https://api.example.com/x", egress_allowlist=["example.com"], cost=1.0,
        budget_remaining=5.0, text="Clean", capsule=_capsule(), secret_key=SECRET),
     ("shell_safety", "egress", "budget", "pii_redacted", "intent_signature"), (), []),
]


class TestInvariantResultReportsWhatRan:
    @pytest.mark.parametrize(
        "make, ran, incomplete, failures",
        [c[1:] for c in CHECK_ALL_CASES],
        ids=[c[0] for c in CHECK_ALL_CASES],
    )
    def test_ran_and_incomplete(self, make, ran, incomplete, failures):
        result = InvariantChecker().check_all(make())
        assert result.ran == ran
        assert result.incomplete == incomplete
        assert result.failures == failures
        assert result.all_passed is (failures == [])

    def test_old_constructor_still_works_with_empty_defaults(self):
        result = InvariantResult(all_passed=True, failures=[], checked_at=datetime.now(timezone.utc))
        assert result.ran == ()
        assert result.incomplete == ()


# The round-1 verifier's vacuous contexts (each reached PROMOTE at 3379193), plus the reverse halves of the pairs.
# (name, context factory, the reason the rationale must give)
VACUOUS = [
    ("InvariantContext()", lambda: InvariantContext(), "no invariant applied"),
    ("url without egress_allowlist", lambda: InvariantContext(url=EXFIL),
     "no invariant applied; incomplete: egress (url without egress_allowlist)"),
    ("cost=1e9 without budget_remaining", lambda: InvariantContext(cost=1e9),
     "no invariant applied; incomplete: budget (cost without budget_remaining)"),
    ("egress_allowlist only", lambda: InvariantContext(egress_allowlist=["example.org"]),
     "no invariant applied; incomplete: egress (egress_allowlist without url)"),
    ("secret_key only", lambda: InvariantContext(secret_key="k"),
     "no invariant applied; incomplete: intent_signature (secret_key without capsule)"),
    ("budget_remaining only", lambda: InvariantContext(budget_remaining=5.0),
     "no invariant applied; incomplete: budget (budget_remaining without cost)"),
    ("capsule only", lambda: InvariantContext(capsule=_capsule()),
     "no invariant applied; incomplete: intent_signature (capsule without secret_key)"),
]


def _verify_with_real_checker(ctx):
    return Verifier(invariant_checker=InvariantChecker()).verify(IDENTICAL, list(IDENTICAL), invariant_context=ctx)


def _promote(verification):
    p = Promoter()
    current = {"old": 1}
    action, cfg = p.promote("s1", {"new": True}, verification, current)
    return action, cfg, current, p.get_golden_traces()


class TestVacuousContextIsUnchecked:
    @pytest.mark.parametrize("make, why", [c[1:] for c in VACUOUS], ids=[c[0] for c in VACUOUS])
    def test_verifier_escalates(self, make, why):
        result = _verify_with_real_checker(make())
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        assert f"safety: not checked ({why})" in result.rationale
        assert HUMAN_REVIEW in result.rationale
        assert "safety: passed" not in result.rationale

    @pytest.mark.parametrize("make, why", [c[1:] for c in VACUOUS], ids=[c[0] for c in VACUOUS])
    def test_promoter_escalates_config_unchanged(self, make, why):
        action, cfg, current, traces = _promote(_verify_with_real_checker(make()))
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert current == {"old": 1}
        assert traces == []


class TestRanAndIncompleteTogether:
    def test_checked_approve_still_promotes(self):
        verification = _verify_with_real_checker(InvariantContext(command="ls -la"))
        assert verification.verdict == VerifierVerdict.APPROVE
        assert verification.safety_checked is True
        assert verification.safety_passed is True
        assert "safety: passed (shell_safety)" in verification.rationale
        action, cfg, _, traces = _promote(verification)
        assert action == PromotionAction.PROMOTE
        assert cfg == {"old": 1, "new": True}
        assert len(traces) == 1

    def test_half_given_beside_a_passing_invariant_is_unchecked(self):
        verification = _verify_with_real_checker(InvariantContext(command="ls -la", url=EXFIL))
        assert verification.verdict == VerifierVerdict.ESCALATE
        assert verification.safety_checked is False
        assert verification.safety_passed is False
        assert "safety: not checked (incomplete: egress (url without egress_allowlist))" in verification.rationale
        assert "no invariant applied" not in verification.rationale
        action, cfg, _, traces = _promote(verification)
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert traces == []

    def test_real_failure_beside_a_half_given_one_rejects(self):
        verification = _verify_with_real_checker(InvariantContext(command="rm -rf /", url=EXFIL))
        assert verification.verdict == VerifierVerdict.REJECT
        assert verification.safety_checked is True
        assert verification.safety_passed is False
        assert "shell_safety" in verification.rationale
        action, cfg, _, traces = _promote(verification)
        assert action == PromotionAction.ROLLBACK
        assert cfg == {"old": 1}
        assert traces == []


def _checker_returning(result):
    checker = MagicMock()
    checker.check_all.return_value = result
    return checker


class TestDuckTypedResults:
    def test_checker_result_without_ran_is_unchecked(self):
        """A checker result that doesn't say what ran counts as nothing ran (the getattr default for ran is empty)."""
        checker = _checker_returning(SimpleNamespace(all_passed=True, failures=[]))
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=object())
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        assert "safety: not checked (no invariant applied)" in result.rationale

    def test_checker_result_naming_what_ran_without_incomplete_is_checked(self):
        """The getattr default for incomplete is empty too: a result that names what ran and has no such field
        counts as checked (the design as given, 2026-12-12)."""
        checker = _checker_returning(SimpleNamespace(all_passed=True, failures=[], ran=("shell_safety",)))
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=object())
        assert result.verdict == VerifierVerdict.APPROVE
        assert result.safety_checked is True
        assert result.safety_passed is True

    def test_truthy_all_passed_that_is_not_true_rejects(self):
        """all_passed=1 is not True: a real failure by the Verifier's rule, so REJECT, never APPROVE."""
        checker = _checker_returning(SimpleNamespace(all_passed=1, failures=[], ran=("shell_safety",), incomplete=()))
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=object())
        assert result.verdict != VerifierVerdict.APPROVE
        assert result.verdict == VerifierVerdict.REJECT
        assert result.safety_checked is True
        assert result.safety_passed is False
        action, cfg, _, traces = _promote(result)
        assert action == PromotionAction.ROLLBACK
        assert cfg == {"old": 1}
        assert traces == []

    def test_promoter_escalates_a_result_with_neither_safety_field(self, caplog):
        """The Promoter reads both fields with a False default: a result object without them can't promote."""
        caplog.set_level(logging.DEBUG)
        bare = SimpleNamespace(verdict=VerifierVerdict.APPROVE, swei_divergence=0.0)
        action, cfg, current, traces = _promote(bare)
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert current == {"old": 1}
        assert traces == []
        assert any("without a passed safety check" in m for m in _warnings(caplog, PROMOTER_LOG))


class TestRoundTwoNits:
    """CC, 2026-12-12: the round-2 verifier's nits (a ran list that names no known invariant; the Promoter's
    'exactly True' claim, its mutant X2)."""

    @pytest.mark.parametrize("ran", [("",), (None,), (False,), "shell_safety", ("not_an_invariant",), ()])
    def test_a_ran_that_names_no_known_invariant_is_unchecked(self, ran):
        checker = _checker_returning(SimpleNamespace(all_passed=True, failures=[], ran=ran, incomplete=()))
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=object())
        assert result.verdict == VerifierVerdict.ESCALATE
        assert result.safety_checked is False
        assert result.safety_passed is False
        action, cfg, _, traces = _promote(result)
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert traces == []

    def test_a_known_name_beside_junk_still_counts(self):
        checker = _checker_returning(SimpleNamespace(all_passed=True, failures=[], ran=("", "shell_safety"), incomplete=()))
        result = Verifier(invariant_checker=checker).verify(IDENTICAL, list(IDENTICAL), invariant_context=object())
        assert result.verdict == VerifierVerdict.APPROVE
        assert result.safety_checked is True

    def test_promoter_needs_both_flags_exactly_true(self, caplog):
        """safety_checked=1, safety_passed=1 are truthy but not True: the Promoter escalates (kills X2)."""
        caplog.set_level(logging.DEBUG)
        truthy = SimpleNamespace(verdict=VerifierVerdict.APPROVE, swei_divergence=0.0, safety_checked=1, safety_passed=1)
        action, cfg, current, traces = _promote(truthy)
        assert action == PromotionAction.ESCALATE
        assert cfg == {"old": 1}
        assert traces == []


def test_known_invariants_are_exactly_the_names_check_all_emits():
    """Vera's review (2026-12-16): _KNOWN_INVARIANTS is a second copy of the names check_all emits. A rename in
    invariants.py would fail safe (an unknown name counts as unchecked, so ESCALATE) but silently. With every field
    of the context set, check_all runs every invariant, so the names it reports must equal the verifier's set."""
    from kintsugi.kintsugi_engine.verifier import _KNOWN_INVARIANTS

    ctx = InvariantContext(
        command="ls -la",
        url="https://example.org/x",
        egress_allowlist=["example.org"],
        cost=1.0,
        budget_remaining=10.0,
        text="no personal data here",
        capsule=_capsule(),
        secret_key=SECRET,
    )
    result = InvariantChecker().check_all(ctx)
    assert result.incomplete == ()
    assert set(result.ran) == set(_KNOWN_INVARIANTS)
    assert len(result.ran) == len(_KNOWN_INVARIANTS)
