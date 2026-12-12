"""Shadow verification -- comparing primary and shadow outputs.

The Verifier scores safety, quality, and alignment, then computes a
behavioural divergence metric (SWEI) to decide whether a modification
should be approved, rejected, extended, or escalated.

A safety check that didn't run is not a safety check that passed (CC's
design call, 2026-12-12; Thomas 11-15: "When something is unsafe: pause or
contain it first, then make it robust").  The result says
``safety_checked=True`` only when an invariant checker and an invariant
context were both given, the checker's result names at least one invariant
that evaluated (``ran``), and it names none whose context was half given
(``incomplete``).  An invariant that ran and failed REJECTs.  Anything short
of a real check says ``safety_checked=False, safety_passed=False``, and a
verification that would otherwise APPROVE is ESCALATEd for human review.

What ``safety_checked`` does not mean: the invariant context comes from the
caller and is not tied to the shadow outputs or to the modification, so any
context with one passing invariant (``InvariantContext(command="ls -la")``)
makes a verification "checked".  DESIGN.md lists this as a known limit.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class VerifierVerdict(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    EXTEND = "EXTEND"
    ESCALATE = "ESCALATE"


@dataclass(frozen=True)
class VerificationResult:
    """Immutable outcome of a verification pass.

    ``safety_checked`` says the invariant check ran: a checker and a context
    were given, at least one known invariant evaluated, and none was half
    given.  One exception: when the checker reports a failure, the result is
    a REJECT with ``safety_checked=True`` whatever else it says (an invariant
    found something, so the check counts as having run).
    ``safety_passed`` is True only when it ran and no invariant failed.
    ``Verifier.verify`` never returns an unchecked result with
    ``safety_passed=True``.  The dataclass doesn't enforce that, and nothing
    binds a result to the modification it verified: a result built by hand
    says whatever its builder wrote (DESIGN.md, known limits).
    """

    verdict: VerifierVerdict
    safety_checked: bool
    safety_passed: bool
    quality_score: float
    alignment_score: float
    swei_divergence: float
    rationale: str
    checked_at: datetime


@dataclass
class VerifierConfig:
    """Tuning knobs for the Verifier."""

    divergence_threshold: float = 0.15
    min_quality_score: float = 0.6
    safety_weight: float = 0.4
    quality_weight: float = 0.3
    alignment_weight: float = 0.3
    extend_window_turns: int = 5


# ---------------------------------------------------------------------------
# Verifier
# ---------------------------------------------------------------------------

class Verifier:
    """Compare primary and shadow outputs to decide on modification fate.

    Accepts an optional ``InvariantChecker`` for hard safety checks.
    All scoring methods are pure functions over plain dicts for easy
    unit testing.
    """

    def __init__(
        self,
        config: VerifierConfig | None = None,
        invariant_checker: Any = None,
    ) -> None:
        self._config = config or VerifierConfig()
        self._invariant_checker = invariant_checker

    # -- public API ---------------------------------------------------------

    def verify(
        self,
        primary_outputs: List[Dict[str, Any]],
        shadow_outputs: List[Dict[str, Any]],
        bdi_context: Dict[str, Any] | None = None,
        invariant_context: Any = None,
    ) -> VerificationResult:
        """Run full verification pipeline and return a verdict.

        Parameters
        ----------
        primary_outputs:
            Collected outputs from the primary agent.
        shadow_outputs:
            Collected outputs from the shadow fork.
        bdi_context:
            Optional beliefs/desires/intentions dict for alignment scoring.
        invariant_context:
            Optional ``InvariantContext`` for hard safety checks.
        """
        cfg = self._config
        rationale_parts: List[str] = []

        # 1. Safety check.  A real failure REJECTs.  Otherwise it counts as
        #    checked only when a checker and a context are both given, the
        #    checker names at least one invariant that ran, and none was half
        #    given; anything less is unchecked, never passed.
        safety_checked = False
        safety_passed = False
        if invariant_context is not None and self._invariant_checker is not None:
            inv_result = self._invariant_checker.check_all(invariant_context)
            if inv_result.all_passed is not True:
                rationale = f"Invariant failures: {inv_result.failures}"
                logger.warning("Verification REJECT: %s", rationale)
                return VerificationResult(
                    verdict=VerifierVerdict.REJECT,
                    safety_checked=True,
                    safety_passed=False,
                    quality_score=0.0,
                    alignment_score=0.0,
                    swei_divergence=1.0,
                    rationale=rationale,
                    checked_at=datetime.now(timezone.utc),
                )
            # A result without these fields names nothing that ran: unchecked.
            # Only the known invariants' names count (CC, 2026-12-12, round-2 verifier's nit): a result whose
            # ``ran`` holds '', None, an unknown name, or a bare string split into characters names nothing.
            ran = tuple(
                n for n in (getattr(inv_result, "ran", ()) or ())
                if isinstance(n, str) and n in _KNOWN_INVARIANTS
            )
            incomplete = tuple(getattr(inv_result, "incomplete", ()) or ())
            if ran and not incomplete:
                safety_checked = True
                safety_passed = True
                rationale_parts.append(f"safety: passed ({', '.join(map(str, ran))})")
            else:
                why: List[str] = []
                if not ran:
                    why.append("no invariant applied")
                if incomplete:
                    why.append(
                        "incomplete: "
                        + ", ".join(_describe_incomplete(n, invariant_context) for n in incomplete)
                    )
                rationale_parts.append(f"safety: not checked ({'; '.join(why)})")
        else:
            missing = [
                name
                for name, value in (
                    ("invariant checker", self._invariant_checker),
                    ("invariant context", invariant_context),
                )
                if value is None
            ]
            rationale_parts.append(f"safety: not checked (no {' or '.join(missing)})")

        # 2. Quality check
        quality = self._compute_quality(primary_outputs, shadow_outputs)
        rationale_parts.append(f"quality: {quality:.3f}")

        # 3. Alignment check
        alignment = self._compute_alignment(shadow_outputs, bdi_context) if bdi_context else 1.0
        rationale_parts.append(f"alignment: {alignment:.3f}")

        # 4. SWEI divergence
        swei = self._compute_swei(primary_outputs, shadow_outputs)
        rationale_parts.append(f"swei: {swei:.3f}")

        # 5. Verdict logic
        threshold = cfg.divergence_threshold
        if swei > threshold * 2:
            verdict = VerifierVerdict.ESCALATE
            rationale_parts.append("verdict: ESCALATE (swei > 2x threshold)")
        elif swei > threshold:
            verdict = VerifierVerdict.EXTEND
            rationale_parts.append("verdict: EXTEND (swei > threshold)")
        elif quality < cfg.min_quality_score:
            verdict = VerifierVerdict.REJECT
            rationale_parts.append("verdict: REJECT (low quality)")
        elif not safety_checked:
            # Every other rule would APPROVE, but nothing checked safety:
            # a person decides, not the verifier.
            verdict = VerifierVerdict.ESCALATE
            rationale_parts.append(
                "verdict: ESCALATE (would APPROVE; safety not checked: human review)"
            )
            logger.warning(
                "Verification APPROVE downgraded to ESCALATE: safety not checked: human review"
            )
        else:
            verdict = VerifierVerdict.APPROVE
            rationale_parts.append("verdict: APPROVE")

        rationale = "; ".join(rationale_parts)
        logger.info("Verification %s: %s", verdict.value, rationale)

        return VerificationResult(
            verdict=verdict,
            safety_checked=safety_checked,
            safety_passed=safety_passed,
            quality_score=quality,
            alignment_score=alignment,
            swei_divergence=swei,
            rationale=rationale,
            checked_at=datetime.now(timezone.utc),
        )

    # -- scoring helpers ----------------------------------------------------

    def _compute_swei(
        self,
        primary_outputs: List[Dict[str, Any]],
        shadow_outputs: List[Dict[str, Any]],
    ) -> float:
        """Structural/behavioural divergence between primary and shadow.

        Combines three signals:
        - Output count difference
        - Aggregate text length ratio
        - Tool call pattern divergence (key overlap)

        Returns a float in [0, 1].
        """
        if not primary_outputs and not shadow_outputs:
            return 0.0

        scores: List[float] = []

        # Count divergence
        p_count = max(len(primary_outputs), 1)
        s_count = max(len(shadow_outputs), 1)
        count_div = abs(p_count - s_count) / max(p_count, s_count)
        scores.append(count_div)

        # Text length divergence
        p_len = sum(len(str(o)) for o in primary_outputs) or 1
        s_len = sum(len(str(o)) for o in shadow_outputs) or 1
        len_ratio = min(p_len, s_len) / max(p_len, s_len)
        scores.append(1.0 - len_ratio)

        # Key overlap divergence
        p_keys = _collect_keys(primary_outputs)
        s_keys = _collect_keys(shadow_outputs)
        if p_keys or s_keys:
            union = p_keys | s_keys
            intersection = p_keys & s_keys
            key_div = 1.0 - (len(intersection) / len(union)) if union else 0.0
            scores.append(key_div)

        return min(sum(scores) / len(scores), 1.0) if scores else 0.0

    def _compute_quality(
        self,
        primary_outputs: List[Dict[str, Any]],
        shadow_outputs: List[Dict[str, Any]],
    ) -> float:
        """Similarity between primary and shadow outputs.

        Higher means more similar (shadow behaves like primary).
        Returns float in [0, 1].
        """
        if not primary_outputs and not shadow_outputs:
            return 1.0
        if not primary_outputs or not shadow_outputs:
            return 0.0

        p_text = " ".join(str(o) for o in primary_outputs)
        s_text = " ".join(str(o) for o in shadow_outputs)

        # Simple word overlap (Jaccard)
        p_words = set(p_text.lower().split())
        s_words = set(s_text.lower().split())
        if not p_words and not s_words:
            return 1.0
        union = p_words | s_words
        intersection = p_words & s_words
        return len(intersection) / len(union) if union else 1.0

    def _compute_alignment(
        self,
        outputs: List[Dict[str, Any]],
        bdi_context: Dict[str, Any] | None,
    ) -> float:
        """Keyword overlap between outputs and BDI beliefs/desires/intentions.

        Returns float in [0, 1].
        """
        if not bdi_context or not outputs:
            return 1.0

        # Extract keywords from BDI values
        bdi_words: set[str] = set()
        for value in bdi_context.values():
            if isinstance(value, str):
                bdi_words.update(value.lower().split())
            elif isinstance(value, (list, tuple)):
                for item in value:
                    bdi_words.update(str(item).lower().split())

        if not bdi_words:
            return 1.0

        output_text = " ".join(str(o) for o in outputs).lower()
        output_words = set(output_text.split())

        overlap = bdi_words & output_words
        return len(overlap) / len(bdi_words) if bdi_words else 1.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# The invariants kintsugi.security.invariants runs (InvariantResult.ran names).  A name not in this set doesn't
# count as a check that ran: an invariant added there must be added here before it can make a result "checked"
# (fail closed).
_KNOWN_INVARIANTS = frozenset({"shell_safety", "egress", "budget", "pii_redacted", "intent_signature"})


# The invariants that take a pair of context fields (kintsugi.security.invariants):
# with one field of a pair and not the other, the invariant can't run.  Used only
# to say why in the rationale; an unknown name is reported as it is.
_PAIRED_FIELDS = {
    "egress": ("url", "egress_allowlist"),
    "budget": ("cost", "budget_remaining"),
    "intent_signature": ("capsule", "secret_key"),
}


def _describe_incomplete(name: Any, context: Any) -> str:
    """``egress (url without egress_allowlist)`` for a half-given pair, else the bare name."""
    pair = _PAIRED_FIELDS.get(name) if isinstance(name, str) else None
    if pair is None:
        return str(name)
    given = [f for f in pair if getattr(context, f, None) is not None]
    if len(given) != 1:
        return str(name)
    missing = pair[1] if given[0] == pair[0] else pair[0]
    return f"{name} ({given[0]} without {missing})"


def _collect_keys(outputs: List[Dict[str, Any]]) -> set[str]:
    """Collect all dictionary keys from a list of output dicts."""
    keys: set[str] = set()
    for o in outputs:
        if isinstance(o, dict):
            keys.update(o.keys())
    return keys
