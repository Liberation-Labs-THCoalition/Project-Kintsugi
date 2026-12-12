"""Mutants for fix/verifier-unchecked-safety-20261212: each guarantee broken on purpose in a frozen copy must fail a
test's assertion.

Round 1 (3379193): M1-M5.  Round 2: R1-R5 (a check counts only when InvariantResult names an invariant that ran and
none half given), and V4/V5, the two mutants the round-1 verifier saw survive.

    python3 tests/mutate_verifier_unchecked_safety_20261212.py <commit> <new workdir> [mutant id ...]

The machinery is round 5's (tests/mutate_orgscope_20261121.py): the tree frozen once with `git archive <commit>` into
<workdir>/base, a fresh copy per mutant, kills counted only from JUnit failures whose message is an assertion (not
errors in setup or collection, not other exception types), every anchor found exactly once. Gates first: the copy
imports its own kintsugi, and the unmutated copy passes every target file. Every pytest runs niced 10 in a
MemoryMax=1200M systemd user scope, one at a time.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

WT = Path(__file__).resolve().parents[1]
PY = sys.executable
_spec = importlib.util.spec_from_file_location("mutate_r5", Path(__file__).with_name("mutate_orgscope_20261121.py"))
r5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r5)

VERIFIER = "kintsugi/kintsugi_engine/verifier.py"
PROMOTER = "kintsugi/kintsugi_engine/promoter.py"
INVARIANTS = "kintsugi/security/invariants.py"
TESTS = [
    "tests/test_security_invariants.py",
    "tests/test_verifier_unchecked_safety.py",
    "tests/test_verifier.py",
    "tests/test_promoter.py",
    "tests/test_end_to_end.py",
    "tests/test_integration_pipeline.py",
]

DOWNGRADE = (
    "        elif not safety_checked:\n"
    "            # Every other rule would APPROVE, but nothing checked safety:\n"
    "            # a person decides, not the verifier.\n"
    "            verdict = VerifierVerdict.ESCALATE\n"
    "            rationale_parts.append(\n"
    '                "verdict: ESCALATE (would APPROVE; safety not checked: human review)"\n'
    "            )\n"
    "            logger.warning(\n"
    '                "Verification APPROVE downgraded to ESCALATE: safety not checked: human review"\n'
    "            )\n"
)
BOTH = (
    '            getattr(verification, "safety_checked", False) is True\n'
    '            and getattr(verification, "safety_passed", False) is True\n'
)
GUARD = (
    "        if verdict == VerifierVerdict.APPROVE and not (\n"
    + BOTH
    + "        ):\n"
    "            logger.warning(\n"
    '                "APPROVE for shadow %s without a passed safety check "\n'
    '                "(safety_checked=%r, safety_passed=%r): escalating for human "\n'
    '                "review, config unchanged",\n'
    "                shadow_id,\n"
    '                getattr(verification, "safety_checked", None),\n'
    '                getattr(verification, "safety_passed", None),\n'
    "            )\n"
    "            return PromotionAction.ESCALATE, copy.deepcopy(current_config)\n"
    "\n"
)

CHECKED_IF = "            if ran and not incomplete:\n"

# (id, description, [(file, old, new), ...], tests)
MUTANTS = [
    ("M1", "verifier: safety_passed defaults to True again", [(VERIFIER,
        "        safety_checked = False\n        safety_passed = False\n",
        "        safety_checked = False\n        safety_passed = True\n")], TESTS),
    ("M2", "verifier: the APPROVE -> ESCALATE downgrade deleted", [(VERIFIER, DOWNGRADE, "")], TESTS),
    ("M3", "promoter: the guard deleted", [(PROMOTER, GUARD, "")], TESTS),
    ("M4", "promoter: the guard checks safety_passed only", [(PROMOTER, BOTH,
        '            getattr(verification, "safety_passed", False) is True\n')], TESTS),
    ("M5", "promoter: the guard checks safety_checked only", [(PROMOTER, BOTH,
        '            getattr(verification, "safety_checked", False) is True\n')], TESTS),
    ("R1", "verifier: ran ignored (checked = no failures and nothing half given)", [(VERIFIER, CHECKED_IF,
        "            if not incomplete:\n")], TESTS),
    ("R2", "verifier: incomplete ignored (checked = something ran)", [(VERIFIER, CHECKED_IF,
        "            if ran:\n")], TESTS),
    ("R3", "verifier: the getattr default for ran made non-empty", [(VERIFIER,
        'getattr(inv_result, "ran", ())', 'getattr(inv_result, "ran", ("shell_safety",))')], TESTS),
    ("R3b", "verifier: the getattr default for incomplete made non-empty (fails closed; pins the design)", [(VERIFIER,
        'getattr(inv_result, "incomplete", ())', 'getattr(inv_result, "incomplete", ("egress",))')], TESTS),
    ("R4", "check_all: shell_safety no longer recorded in ran", [(INVARIANTS,
        '            ran.append("shell_safety")\n', "")], TESTS),
    ("R5", "check_all: egress's half-given case no longer recorded in incomplete", [(INVARIANTS,
        '            incomplete.append("egress")\n', "            pass\n")], TESTS),
    ("V4", "verifier: 'all_passed is not True' -> 'not bool(all_passed)'", [(VERIFIER,
        "            if inv_result.all_passed is not True:\n",
        "            if not bool(inv_result.all_passed):\n")], TESTS),
    ("V5", "promoter: the guard's getattr defaults False -> True", [(PROMOTER, BOTH,
        '            getattr(verification, "safety_checked", True) is True\n'
        '            and getattr(verification, "safety_passed", True) is True\n')], TESTS),
]


def run_tests(root: Path, tests: list[str], log: Path) -> tuple[int, list]:
    cmd = ["nice", "-n", "10", "systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=1200M",
           PY, "-m", "pytest", "-q", "-rfE", "-p", "no:cacheprovider", f"--junitxml={log.with_suffix('.xml')}",
           f"--basetemp={log.with_suffix('.pt')}", *tests]
    with open(log, "w") as fh:
        # A hang bound only: the five files ran in about 2 s on 2026-12-12; 30 min is room for a loaded box.
        proc = subprocess.run(cmd, cwd=root, stdout=fh, stderr=subprocess.STDOUT, timeout=1800)
    return proc.returncode, r5.junit(log.with_suffix(".xml"))


def main() -> None:
    commit, work = sys.argv[1], Path(sys.argv[2])
    only = set(sys.argv[3:])
    work.mkdir(parents=True, exist_ok=False)
    base = work / "base"
    base.mkdir()
    archive = subprocess.run(["git", "-C", str(WT), "archive", commit], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(base)], input=archive, check=True)
    results = {"commit": commit, "gates": {}, "mutants": []}

    where = subprocess.run([PY, "-c", "import kintsugi; print(kintsugi.__file__)"], cwd=base, capture_output=True,
                           text=True).stdout.strip()
    results["gates"]["import"] = where
    if not where.startswith(str(base)):
        print(f"IMPORT GATE FAILS: {where}")
        sys.exit(2)
    rc, rows = run_tests(base, TESTS, work / "baseline.log")
    results["gates"]["baseline_rc"] = rc
    print(f"baseline rc={rc} ({len(TESTS)} files) {rows[:5]}", flush=True)
    if rc != 0 or rows:
        print("BASELINE FAILS")
        (work / "results.json").write_text(json.dumps(results, indent=1))
        sys.exit(3)

    for mid, why, edits, tests in MUTANTS:
        if only and mid not in only:
            continue
        d = work / f"m{mid}"
        shutil.copytree(base, d)
        bad = None
        for f, old, new in edits:
            p = d / f
            s = p.read_text()
            if s.count(old) != 1:
                bad = f"{f}: anchor found {s.count(old)}x"
                break
            p.write_text(s.replace(old, new))
        if bad:
            row = {"id": mid, "why": why, "result": "BAD MUTANT", "detail": bad}
        else:
            rc, rows = run_tests(d, tests, work / f"m{mid}.log")
            by_assertion, other = r5.classify(rows)
            result = "killed" if by_assertion else ("NOT KILLED BY ASSERTION" if rc != 0 else "SURVIVED")
            row = {"id": mid, "why": why, "result": result, "rc": rc, "by_assertion": by_assertion,
                   "n_by_assertion": len(by_assertion), "other": other[:4]}
        shutil.rmtree(d)
        results["mutants"].append(row)
        print(f"{mid:<4} {row['result']:<24} {why}  ({row.get('n_by_assertion', 0)} assertion fails)", flush=True)
        for line in row.get("by_assertion", []):
            print(f"    {line}", flush=True)
        (work / "results.json").write_text(json.dumps(results, indent=1))
    killed = sum(r["result"] == "killed" for r in results["mutants"])
    print(f"\n{killed}/{len(results['mutants'])} killed by assertion")
    sys.exit(0 if killed == len(results["mutants"]) else 1)        # any survivor, bad anchor or non-assertion fails


if __name__ == "__main__":
    main()
