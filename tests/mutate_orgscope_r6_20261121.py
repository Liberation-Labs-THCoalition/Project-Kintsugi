"""Round 6 mutants for fix/org-scope-20261112: each new guarantee broken on purpose in a frozen copy must fail a test's
assertion, and so must round 5's verifier's eleven survivors, rerun exactly as it wrote them.

    KINTSUGI_MUTATE_SCOPE=1 ~/project-kintsugi/.venv/bin/python tests/mutate_orgscope_r6_20261121.py <commit> <new workdir> [id ...]

The machinery is round 5's (tests/mutate_orgscope_20261121.py): the tree frozen once with `git archive`, a fresh copy
per mutant, kills counted only from JUnit failures whose message is an assertion, every anchor found exactly once.
Gates first: the copy imports its own kintsugi, and the unmutated copy passes every target file whole (the slow
start-up control included). A mutant runs only the file that holds its check; item 1's skip that control, which
imports the whole app cold (about 100 s on a loaded box) and pins nothing a mutant here breaks.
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

OPK = ["tests/test_operator_keys_20261121.py", "-k", "not goes_ahead"]
MAL = ["tests/test_key_rows_malformed_20261121.py"]
KEYS = ["tests/test_key_records_20261121.py"]
COMP = ["tests/test_compose_exposure_20261121.py"]
CSP = ["tests/test_dashboard_csp_20261121.py"]
V2 = ["tests/test_agent_v2_unmounted_20261121.py"]
BASELINE = sorted({OPK[0], *MAL, *KEYS, *COMP, *CSP, *V2, "tests/test_console_org_scope_20261112.py",
                   "tests/test_org_scope_sentinel_20261121.py"})

AUTH = "kintsugi/api/auth.py"
STORE = "kintsugi/security/api_keys.py"
SETTINGS = "kintsugi/config/settings.py"
COMPOSE = "docker-compose.yml"
ROUTES = "kintsugi/dashboard/routes.py"
INDEX = "kintsugi/dashboard/templates/index.html"
REQ_RD = "${REDIS_PASSWORD:?set REDIS_PASSWORD, see the top of docker-compose.yml}"
CSP_LINE = '            response.headers["Content-Security-Policy"] = content_security_policy(nonce)\n'
VALIDATOR = ('    @field_validator("KINTSUGI_OPERATOR_ORG")\n    @classmethod\n'
             "    def _operator_org_is_retired(cls, v: str | None) -> None:\n")

# (id, description, [(file, old, new), ...], tests)
MUTANTS = [
    # --- item 1: the operator is named by key id (Vera's question 2)
    ("O1", "is_operator: every admin of a listed key's org (the org-wide setting back)", [(AUTH,
        "        return self.key_id in operator_keys()",
        "        return any(get_key_store().get(k) is not None and get_key_store().get(k).org_id == self.org_id"
        " for k in operator_keys())")], OPK),
    ("O2", "is_operator: no admin check of its own", [(AUTH,
        "if not self.is_admin or settings.KINTSUGI_AUTH_DISABLED:", "if settings.KINTSUGI_AUTH_DISABLED:")], OPK),
    ("O3", "is_operator: auth off can be the operator", [(AUTH,
        "if not self.is_admin or settings.KINTSUGI_AUTH_DISABLED:", "if not self.is_admin:")], OPK),
    ("O4", "store: a listed member key is an operator", [(STORE,
        '            elif hits[0].role != "admin":', "            elif False:")], OPK),
    ("O5", "store: a listed revoked key is an operator", [(STORE,
        "            elif hits[0].revoked_at is not None:", "            elif False:")], OPK),
    ("O6", "store: an id on two rows is an operator", [(STORE,
        "            elif len(hits) + also > 1:", "            elif False:")], OPK),
    ("O7", "store: malformed rows don't count toward a shared id", [(STORE,
        '            also = sum(isinstance(row, dict) and row.get("id") == kid for row in unread)',
        "            also = 0")], OPK),
    ("O8", "store: a listed record the store refuses is an operator", [(STORE,
        "            elif hits[0].problem():", "            elif False:")], OPK),
    ("O9", "the list isn't trimmed", [(STORE,
        'frozenset(part.strip() for part in (setting or "").split(",") if part.strip())',
        'frozenset(part for part in (setting or "").split(",") if part.strip())')], OPK),
    ("O10", "blank entries name a blank id", [(STORE,
        'frozenset(part.strip() for part in (setting or "").split(",") if part.strip())',
        'frozenset(part.strip() for part in (setting or "").split(","))')], OPK),
    ("O11", "the retired setting is ignored", [(SETTINGS,
        "        if v is not None:\n            raise ValueError(OPERATOR_ORG_RETIRED)",
        "        if False:\n            raise ValueError(OPERATOR_ORG_RETIRED)")], OPK),
    ("O12", "the retired setting refuses only a non-empty value", [(SETTINGS,
        "        if v is not None:\n            raise ValueError(OPERATOR_ORG_RETIRED)",
        "        if v:\n            raise ValueError(OPERATOR_ORG_RETIRED)")], OPK),
    ("O13", "the tombstone dropped (extra=ignore swallows the old variable)", [
        (SETTINGS, "    KINTSUGI_OPERATOR_ORG: str | None = None\n", ""),
        (SETTINGS, VALIDATOR, "    def _operator_org_is_retired(cls, v: str | None) -> None:\n")], OPK),
    ("O14", "startup doesn't resolve the operator keys", [("kintsugi/main.py",
        "\n        operator_keys()\n", "\n        pass\n")], OPK),
    ("O15", "a listed id that grants nothing isn't logged", [(STORE,
        '            logger.error("KINTSUGI_OPERATOR_KEYS lists %s', '            logger.debug("KINTSUGI_OPERATOR_KEYS lists %s')],
     OPK),
    ("O16", "a key pasted into the list is logged", [(STORE, "if kid.startswith(PREFIX)", "if False")], OPK),
    ("O17", "the operator set outlives a revoke (cached on the list alone)", [(STORE,
        "if self._operators and self._operators[0] is self._cache and self._operators[1] == listed:",
        "if self._operators and self._operators[1] == listed:")], OPK),
    ("O18", "an operator key isn't logged", [(STORE,
        '                logger.warning("operator key: %s', '                logger.debug("operator key: %s')], OPK),
    # --- item 2: a malformed key row is skipped, logged and kept
    ("M1", "_read trusts every row's shape again", [(STORE, "            shape = row_problem(row)",
                                                     "            shape = None")], MAL),
    ("M2", "the hash's form unchecked", [(STORE,
        '    if not isinstance(row["key_hash"], str) or not _SHA256_HEX.fullmatch(row["key_hash"]):',
        '    if not isinstance(row["key_hash"], str):')], MAL),
    ("M3", "unknown fields pass", [(STORE, "    if unknown:\n", "    if False:\n")], MAL),
    ("M4", "missing fields pass", [(STORE, "    if missing:\n", "    if False:\n")], MAL),
    ("M5", "text fields' types unchecked", [(STORE, '_TEXT = ("id", "label", "prefix", "created_at", "person")',
                                             "_TEXT = ()")], MAL),
    ("M6", "revoked_at's type unchecked", [(STORE,
        '    if row.get("revoked_at") is not None and not isinstance(row["revoked_at"], str):', "    if False:")], MAL),
    ("M7", "a write drops the malformed rows", [(STORE,
        "json.dump([asdict(r) for r in records] + unread, fh, indent=1)",
        "json.dump([asdict(r) for r in records], fh, indent=1)")], MAL),
    ("M8", "a malformed row isn't logged", [(STORE, '                logger.error("API key file %s is skipped',
                                             '                logger.debug("API key file %s is skipped')], MAL),
    ("M9", "a key-like id is logged", [(STORE,
        "    if isinstance(rid, str) and len(rid) <= 40 and not rid.startswith(PREFIX):",
        "    if isinstance(rid, str):")], MAL),
    ("M10", "a file that isn't a list is read row by row", [(STORE, "        if not isinstance(rows, list):\n",
                                                             "        if False:\n")], MAL),
    ("M11", "a row that isn't an object passes the shape check", [(STORE,
        '    if not isinstance(row, dict):\n        return "not a JSON object"',
        '    if False:\n        return "not a JSON object"')], MAL),
    # --- item 3: round 5's verifier's survivors, its edits verbatim (orgscope_r5/verify/vmutate.py)
    ("V1a", "wrong-type org passes both key layers", [
        (AUTH, "if not isinstance(rec.org_id, str) or not rec.org_id.strip() or rec.role not in ROLES:",
         "if rec.org_id is None or (isinstance(rec.org_id, str) and not rec.org_id.strip()) or rec.role not in ROLES:"),
        (STORE, "if not isinstance(self.org_id, str) or not self.org_id.strip():",
         "if self.org_id is None or (isinstance(self.org_id, str) and not self.org_id.strip()):")], KEYS),
    ("V3e", "Redis password ${VAR?} (set-but-empty allowed)", [
        (COMPOSE, f'"--requirepass", "{REQ_RD}"]', '"--requirepass", "${REDIS_PASSWORD?x}"]')], COMP),
    ("V3f", "a literal Redis password in a healthcheck", [
        (COMPOSE, '      - "127.0.0.1:6379:6379"\n',
         '      - "127.0.0.1:6379:6379"\n    healthcheck:\n      test: ["CMD", "redis-cli", "-a", "hunter2", "ping"]\n')],
     COMP),
    ("V4a", "{% autoescape none %} around sessions.html", [
        ("kintsugi/dashboard/templates/partials/sessions.html", "{% if sessions %}", "{% autoescape none %}{% if sessions %}"),
        ("kintsugi/dashboard/templates/partials/sessions.html", "{% endif %}", "{% endif %}{% endautoescape %}")], CSP),
    ("V4c", "a script turns htmx eval back on", [
        (INDEX, '  document.getElementById("chat-form").addEventListener(',
         '  htmx.config.allowEval = true; htmx.config.allowScriptTags = true;\n'
         '  document.getElementById("chat-form").addEventListener(')], CSP),
    ("V4c2", "a guarded script turns htmx eval back on", [
        (INDEX, '  document.getElementById("chat-form").addEventListener(',
         '  if (globalThis.htmx) { htmx.config.allowEval = true; htmx.config.allowScriptTags = true; }\n'
         '  document.getElementById("chat-form").addEventListener(')], CSP),
    ("V4d", "CSP form-action dropped", [(ROUTES, "        \"form-action 'self'\",\n", "")], CSP),
    ("V4e", "CSP connect-src https:", [(ROUTES, "\"connect-src 'self'\",", "\"connect-src 'self' https:\",")], CSP),
    ("V4f", "CSP img-src https:", [(ROUTES, "\"img-src 'self'\",", "\"img-src 'self' https:\",")], CSP),
    ("V4h", "hx-vals javascript: on a partial", [
        ("kintsugi/dashboard/templates/partials/oracle.html", 'hx-post="/dashboard/actions/oracle-mode"',
         """hx-post="/dashboard/actions/oracle-mode" hx-vals='javascript:{m: 1}'""")], CSP),
    ("V4i", "uppercase HX-ON on a partial", [
        ("kintsugi/dashboard/templates/partials/agents.html", '<button type="submit">+ spawn agent</button>',
         '<button type="submit" HX-ON:click="alert(1)">+ spawn agent</button>')], CSP),
    ("V4m", "|safe split across a line break", [
        ("kintsugi/dashboard/templates/partials/sessions.html", "<td>{{ s.user_id }}</td>", "<td>{{ s.user_id|\n safe }}</td>")],
     CSP),
    # --- item 3: neighbours of those, for the new checks' own reach
    ("X1", "{% autoescape 0 %} around skills.html", [
        ("kintsugi/dashboard/templates/partials/skills.html", "{% if skills %}", "{% autoescape 0 %}{% if skills %}"),
        ("kintsugi/dashboard/templates/partials/skills.html", "{% endif %}", "{% endif %}{% endautoescape %}")], CSP),
    ("X2", "|safe split across lines in index.html", [(INDEX,
        '<option value="{{ p.name }}">{{ p.display_name }}</option>',
        '<option value="{{ p.name }}">{{ p.display_name|\n    safe }}</option>')], CSP),
    ("X3", "htmx['config'] in the feed script", [(INDEX, "  // Live event feed via SSE",
                                                  "  htmx['config'].allowEval = true;\n  // Live event feed via SSE")], CSP),
    ("X4", "a data-hx-trigger filter on a partial", [("kintsugi/dashboard/templates/partials/agents.html",
        '<button type="submit">+ spawn agent</button>',
        '<button type="submit" data-hx-trigger="click[ctrlKey]">+ spawn agent</button>')], CSP),
    ("X5", "a second, open Content-Security-Policy header", [(ROUTES, CSP_LINE,
        CSP_LINE + '            response.headers.append("Content-Security-Policy", "script-src *")\n')], CSP),
    ("X6", "a CMD-SHELL healthcheck with a literal -a", [(COMPOSE, '      - "127.0.0.1:6379:6379"\n',
        '      - "127.0.0.1:6379:6379"\n    healthcheck:\n      test: ["CMD-SHELL", "redis-cli -a hunter2 ping"]\n')],
     COMP),
    ("X7", "--requirepass with nothing after it", [(COMPOSE, f'"--requirepass", "{REQ_RD}"]', '"--requirepass"]')],
     COMP),
    # --- item 4: agent_v2 stays unmounted
    ("A1", "agent_v2's import fixed, so it mounts unscoped", [("kintsugi/api/routes/agent.py", "_orchestrator = None\n",
        "_orchestrator = None\n\n\ndef _get_llm_client():\n    return _llm_client\n")], V2),
]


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
    if not where.startswith(str(base) + "/"):
        print(f"IMPORT GATE FAILS: {where}")
        sys.exit(2)
    rc, rows = r5.run_tests(base, BASELINE, work / "baseline.log")
    results["gates"]["baseline_rc"] = rc
    results["gates"]["baseline_failures"] = [f"{k} {t}: {m[:160]}" for k, t, m in rows][:10]
    print(f"baseline rc={rc} ({len(BASELINE)} files) {rows[:5]}", flush=True)
    (work / "results.json").write_text(json.dumps(results, indent=1))
    if rc != 0:
        print("BASELINE FAILS")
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
            rc, rows = r5.run_tests(d, tests, work / f"m{mid}.log")
            by_assertion, other = r5.classify(rows)
            result = "killed" if by_assertion else ("NOT KILLED BY ASSERTION" if rc != 0 else "SURVIVED")
            row = {"id": mid, "why": why, "result": result, "rc": rc, "by_assertion": by_assertion[:6],
                   "n_by_assertion": len(by_assertion), "other": other[:4]}
        shutil.rmtree(d)
        results["mutants"].append(row)
        print(f"{mid} {row['result']:<24} {why}  ({row.get('n_by_assertion', 0)} assertion fails)", flush=True)
        (work / "results.json").write_text(json.dumps(results, indent=1))
    killed = sum(r["result"] == "killed" for r in results["mutants"])
    print(f"\n{killed}/{len(results['mutants'])} killed by assertion")
    sys.exit(0 if killed == len(results["mutants"]) else 1)        # any survivor, bad anchor or non-assertion fails


if __name__ == "__main__":
    main()
