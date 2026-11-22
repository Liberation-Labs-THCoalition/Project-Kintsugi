"""Round 5 mutants for fix/org-scope-20261112 (Vera's review of 0dd8de6, 2026-11-21): each guarantee broken on purpose
in a frozen copy must fail a test's assertion.

    ~/project-kintsugi/.venv/bin/python tests/mutate_orgscope_20261121.py <commit> <new workdir> [mutant id ...]

- The tree is frozen once with `git archive <commit>` into <workdir>/base; every mutant runs in its own fresh copy.
- Gates first: the copy imports its own kintsugi, and the unmutated copy passes every target test file.
- A kill counts only when pytest's JUnit report has a failed test whose message is an assertion (assert /
  AssertionError / Failed: from pytest.raises or pytest.fail). Errors in setup or collection, and other exception types,
  don't count. (Not the terminal summary: off a terminal, pytest drops the reason from long test names.)
- Each anchor must occur exactly once in its file (a new-file mutant has old=None and a path that doesn't exist).
- Tests run one at a time; with KINTSUGI_MUTATE_SCOPE=1, niced 19 in a MemoryMax=1500M systemd user scope (how
  round 5 ran them on a loaded box). The gating rc is pytest's own (or the scope's, which passes it through).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

WT = Path(__file__).resolve().parents[1]
PY = sys.executable

KEYS = ["tests/test_key_records_20261121.py"]
SENT = ["tests/test_org_scope_sentinel_20261121.py", "tests/test_oracle_verdicts_per_org_20261112.py",
        "tests/test_console_org_scope_20261112.py"]
COMP = ["tests/test_compose_exposure_20261121.py"]
CSP = ["tests/test_dashboard_csp_20261121.py"]
FEED = ["tests/test_dashboard_feed_text_20261112.py"]
CONF = ["tests/test_agent_id_conflict_20261121.py"]

REQ_PG = "${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD, see the top of docker-compose.yml}"
REQ_RD = "${REDIS_PASSWORD:?set REDIS_PASSWORD, see the top of docker-compose.yml}"
META = """<meta name="htmx-config" content='{"allowEval": false, "allowScriptTags": false}'>\n"""
AUTH_CHECK = """    if not isinstance(rec.org_id, str) or not rec.org_id.strip() or rec.role not in ROLES:
        raise _unauthorized()
"""
LOOKUP_CHECK = """        if found is not None and found.problem() is not None:
            return None"""

# (id, description, [(file, old, new), ...], tests)
MUTANTS = [
    # --- item 1: a bad key record is an unknown key
    ("1a", "auth: the record check removed", [("kintsugi/api/auth.py", AUTH_CHECK, "")], KEYS),
    ("1b", "auth: a blank org passes", [("kintsugi/api/auth.py", "not isinstance(rec.org_id, str) or not rec.org_id.strip() or ",
                                         "not isinstance(rec.org_id, str) or ")], KEYS),
    ("1c", "auth: a whitespace org passes (no strip)", [("kintsugi/api/auth.py", "not rec.org_id.strip()", "not rec.org_id")], KEYS),
    ("1d", "auth: an unknown role passes", [("kintsugi/api/auth.py", " or rec.role not in ROLES:", ":")], KEYS),
    ("1e", "store: lookup trusts a bad record", [("kintsugi/security/api_keys.py", LOOKUP_CHECK,
                                                  "        if False:\n            return None")], KEYS),
    ("1f", "store: only a null org is a problem", [("kintsugi/security/api_keys.py",
        "if not isinstance(self.org_id, str) or not self.org_id.strip():", "if self.org_id is None:")], KEYS),
    ("1g", "store: an unknown role is no problem", [("kintsugi/security/api_keys.py",
        '        if self.role not in ROLES:\n            return f"a role other than {ROLES}"\n', "")], KEYS),
    ("1h", "store: a bad record is not logged", [("kintsugi/security/api_keys.py",
        "            if reason:\n                logger.error(", "            if False:\n                logger.error(")], KEYS),
    ("1i", "both layers removed", [("kintsugi/api/auth.py", AUTH_CHECK, ""),
                                   ("kintsugi/security/api_keys.py", LOOKUP_CHECK, "        if False:\n            return None")],
     KEYS),
    ("1j", "create takes a whitespace org", [("kintsugi/security/api_keys.py", 'if not str(org_id or "").strip():',
                                              "if not org_id:")], KEYS),
    # --- item 2: no default, None raises, ALL_ORGS only from the operator path
    ("2a", "recent_verdicts: a forgotten org reads nothing (a default)", [("kintsugi/oracle/monitor.py",
        "def recent_verdicts(self, limit: int = 50, *, org_id: Scope)", 'def recent_verdicts(self, limit: int = 50, *, org_id: Scope = "")')], SENT),
    ("2b", "recent_verdicts: 0dd8de6's None-means-every-org default", [("kintsugi/oracle/monitor.py",
        "def recent_verdicts(self, limit: int = 50, *, org_id: Scope)", "def recent_verdicts(self, limit: int = 50, *, org_id: Scope = None)"),
        ("kintsugi/oracle/monitor.py", "        org_id = reader_scope(org_id)        #",
         "        org_id = reader_scope(org_id) if org_id is not None else __import__('kintsugi.org_scope').org_scope.ALL_ORGS  #")],
     SENT),
    ("2c", "EventBus.recent: a forgotten org reads nothing (a default)", [("kintsugi/agents/events.py",
        "*, org_id: Scope) -> list[FrameworkEvent]:", '*, org_id: Scope = "") -> list[FrameworkEvent]:')], SENT),
    ("2d", "reader_scope: None means every org", [("kintsugi/org_scope.py",
        "    if org_id is ALL_ORGS or isinstance(org_id, str):\n",
        "    if org_id is None:\n        return ALL_ORGS\n    if org_id is ALL_ORGS or isinstance(org_id, str):\n")], SENT),
    ("2e", "recent_verdicts: no up-front check (empty store takes None)", [("kintsugi/oracle/monitor.py",
        "        org_id = reader_scope(org_id)        # checked before the history is read, so an empty one refuses None too\n", "")],
     SENT),
    ("2f", "EventBus.recent: no up-front check", [("kintsugi/agents/events.py",
        "        org_id = reader_scope(org_id)        # checked before the history is read, so an empty one refuses None too\n", "")],
     SENT),
    ("2g", "console_scope: every admin gets ALL_ORGS", [("kintsugi/api/auth.py",
        "return ALL_ORGS if self.is_operator else self.org_id", "return ALL_ORGS if self.is_admin else self.org_id")], SENT),
    ("2h", "the Oracle route hands an admin ALL_ORGS", [("kintsugi/api/routes/oracle.py",
        "org_id=principal.org_id)}", "org_id=__import__('kintsugi.org_scope').org_scope.ALL_ORGS if principal.is_admin else principal.org_id)}")],
     SENT),
    ("2i", "in_scope: the blank guard removed", [("kintsugi/org_scope.py",
        "return scope is ALL_ORGS or (bool(scope) and record_org == scope)", "return scope is ALL_ORGS or record_org == scope")], SENT),
    ("2j", "stream: scope not checked before it opens", [("kintsugi/api/routes/events.py",
        "scope = reader_scope(principal.console_scope)", "scope = principal.console_scope")], SENT),
    ("2k", "dashboard _in_scope: None fails open", [("kintsugi/dashboard/routes.py",
        "    return in_scope(org_id, scope)\n", "    return scope is None or in_scope(org_id, scope)\n")], SENT),
    # --- item 3: compose
    ("3a", "Postgres on every interface", [("docker-compose.yml", '"127.0.0.1:5432:5432"', '"5432:5432"')], COMP),
    ("3b", "Redis on every interface", [("docker-compose.yml", '"127.0.0.1:6379:6379"', '"6379:6379"')], COMP),
    ("3c", "Postgres on 0.0.0.0", [("docker-compose.yml", '"127.0.0.1:5432:5432"', '"0.0.0.0:5432:5432"')], COMP),
    ("3d", "Postgres password literal", [("docker-compose.yml", f'POSTGRES_PASSWORD: "{REQ_PG}"', "POSTGRES_PASSWORD: kintsugi")], COMP),
    ("3e", "Postgres password defaulted", [("docker-compose.yml", f'POSTGRES_PASSWORD: "{REQ_PG}"',
                                           'POSTGRES_PASSWORD: "${POSTGRES_PASSWORD:-kintsugi}"')], COMP),
    ("3f", "the engine's DATABASE_URL literal", [("docker-compose.yml", f"kintsugi:{REQ_PG}@db", "kintsugi:kintsugi@db")], COMP),
    ("3g", "Redis without --requirepass", [("docker-compose.yml", f'    command: ["redis-server", "--requirepass", "{REQ_RD}"]\n', "")], COMP),
    ("3h", "Redis password literal", [("docker-compose.yml", f'"--requirepass", "{REQ_RD}"]', '"--requirepass", "hunter2"]')], COMP),
    ("3i", "the engine's REDIS_URL literal", [("docker-compose.yml", f"redis://:{REQ_RD}@redis", "redis://:hunter2@redis")], COMP),
    ("3j", "the seed file grows a public Redis", [("docker-compose.seed.yml", "    restart: unless-stopped\n\nvolumes:",
        '    restart: unless-stopped\n  redis:\n    image: redis:7-alpine\n    ports:\n      - "6379:6379"\n\nvolumes:')], COMP),
    ("3k", "a new, unlisted compose file", [("deployments/elsewhere/docker-compose.yml", None,
        'services:\n  db:\n    image: postgres:16\n    environment:\n      POSTGRES_PASSWORD: "${PW:?x}"\n')], COMP),
    # --- item 4: lint, htmx, CSP
    ("4a", "|safe on sessions.html:7 (O12 survivor)", [("kintsugi/dashboard/templates/partials/sessions.html",
        "<td>{{ s.agent_id }}</td>", "<td>{{ s.agent_id|safe }}</td>")], CSP),
    ("4b", "|safe on chat_turn.html:6 (O12 survivor)", [("kintsugi/dashboard/templates/partials/chat_turn.html",
        "{{ sent_message }}", "{{ sent_message|safe }}")], CSP),
    ("4c", "|safe on chat_turn.html:14 (O12 survivor)", [("kintsugi/dashboard/templates/partials/chat_turn.html",
        "{{ turn.response }}", "{{ turn.response | safe }}")], CSP),
    ("4d", "autoescape false around skills.html", [("kintsugi/dashboard/templates/partials/skills.html", "{% if skills %}",
        "{% autoescape false %}{% if skills %}"), ("kintsugi/dashboard/templates/partials/skills.html", "{% endif %}",
        "{% endif %}{% endautoescape %}")], CSP),
    ("4e", "Jinja autoescape off", [("kintsugi/dashboard/routes.py", 'templates = Jinja2Templates(directory=str(_here / "templates"))\n',
        'templates = Jinja2Templates(directory=str(_here / "templates"))\ntemplates.env.autoescape = False\n')], CSP),
    ("4f", "allowEval true", [("kintsugi/dashboard/templates/index.html", '"allowEval": false', '"allowEval": true')], CSP),
    ("4g", "allowScriptTags true", [("kintsugi/dashboard/templates/index.html", '"allowScriptTags": false', '"allowScriptTags": true')], CSP),
    ("4h", "the htmx-config meta removed", [("kintsugi/dashboard/templates/index.html", META, "")], CSP),
    ("4i", "inlineScriptNonce set to the page's nonce", [("kintsugi/dashboard/templates/index.html",
        '"allowScriptTags": false}', '"allowScriptTags": false, "inlineScriptNonce": "{{ csp_nonce }}"}')], CSP),
    ("4j", "the meta moved into body, after htmx", [("kintsugi/dashboard/templates/index.html", META, ""),
        ("kintsugi/dashboard/templates/index.html", "<body>\n", "<body>\n" + META)], CSP),
    ("4k", "hx-on back on the chat form", [("kintsugi/dashboard/templates/index.html",
        'hx-target="#chat-log" hx-swap="beforeend">', 'hx-target="#chat-log" hx-swap="beforeend"\n              hx-on::after-request="this.reset()">')],
     CSP),
    ("4l", "the chat listener doesn't reset", [("kintsugi/dashboard/templates/index.html", "    this.reset();\n", "")], CSP),
    ("4m", "no CSP header", [("kintsugi/dashboard/routes.py",
        '            response.headers["Content-Security-Policy"] = content_security_policy(nonce)\n', "")], CSP),
    ("4n", "script-src allows inline", [("kintsugi/dashboard/routes.py", "f\"script-src 'nonce-{nonce}'\",",
                                         "f\"script-src 'nonce-{nonce}' 'unsafe-inline'\",")], CSP),
    ("4o", "frame-ancestors dropped", [("kintsugi/dashboard/routes.py", "        \"frame-ancestors 'none'\",\n", "")], CSP),
    ("4p", "a constant nonce", [("kintsugi/dashboard/routes.py", "nonce = secrets.token_urlsafe(18)", 'nonce = "n" * 24')], CSP),
    ("4q", "the route class dropped", [("kintsugi/dashboard/routes.py", "include_in_schema=False, route_class=DashboardRoute,",
                                        "include_in_schema=False,")], CSP),
    ("4r", "the feed script loses its nonce", [("kintsugi/dashboard/templates/index.html",
        '<script nonce="{{ csp_nonce }}">\n  // Live event feed', "<script>\n  // Live event feed")], CSP),
    ("4s", "default-src relaxed to self", [("kintsugi/dashboard/routes.py", "\"default-src 'none'\",", "\"default-src 'self'\",")], CSP),
    ("4t", "nosniff dropped", [("kintsugi/dashboard/routes.py", '            response.headers["X-Content-Type-Options"] = "nosniff"\n', "")],
     CSP),
    ("4u", "script-src allows eval", [("kintsugi/dashboard/routes.py", "f\"script-src 'nonce-{nonce}'\",",
                                       "f\"script-src 'nonce-{nonce}' 'unsafe-eval'\",")], CSP),
    # --- item 5: another org's id answers 404
    ("5a", "spawn: another org's id is 'already exists' again", [("kintsugi/agents/manager.py",
        "            if existing.org_id != org_id:\n", "            if False:\n")], CONF),
    ("5b", "spawn: its own org's taken id is 404 too", [("kintsugi/agents/manager.py",
        '            raise ValueError(f"agent id {agent.id!r} already exists")', '            raise KeyError(f"unknown agent {agent.id!r}")')], CONF),
    ("5c", "spawn: the org comparison inverted", [("kintsugi/agents/manager.py",
        "            if existing.org_id != org_id:\n", "            if existing.org_id == org_id:\n")], CONF),
    ("5d", "own_agent: the not-found body is str(KeyError) again", [("kintsugi/api/routes/fleet.py",
        '    except KeyError:\n        raise HTTPException(status_code=404, detail=f"unknown agent {agent_id!r}")',
        "    except KeyError as exc:\n        raise HTTPException(status_code=404, detail=str(exc))")], CONF),
    ("5e", "spawn: the 404 body is str(KeyError) again", [("kintsugi/api/routes/fleet.py",
        "detail=exc.args[0] if exc.args else str(exc))", "detail=str(exc))")], CONF),
]

ASSERTION = re.compile(r"^(assert\b|AssertionError|Failed:)")


def run_tests(root: Path, tests: list[str], log: Path) -> tuple[int, list[str]]:
    cmd = [PY, "-m", "pytest", "-q", "-rfE", "-p", "no:cacheprovider", f"--junitxml={log.with_suffix('.xml')}",
           f"--basetemp={log.with_suffix('.pt')}", *tests]
    if os.environ.get("KINTSUGI_MUTATE_SCOPE") == "1":
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=1500M", "nice", "-n", "19", *cmd]
    with open(log, "w") as fh:
        proc = subprocess.run(cmd, cwd=root, stdout=fh, stderr=subprocess.STDOUT, timeout=3000)
    return proc.returncode, junit(log.with_suffix(".xml"))


def junit(xml: Path) -> list[tuple[str, str, str]]:
    """(kind, test, message) for every failure and error in a JUnit report; one 'missing' row if there's no report."""
    if not xml.exists():
        return [("missing", str(xml), "no JUnit report")]
    rows = []
    for case in ET.parse(xml).getroot().iter("testcase"):
        name = f"{case.get('classname')}::{case.get('name')}"
        for kind in ("failure", "error"):
            for el in case.findall(kind):
                rows.append((kind, name, (el.get("message") or "").strip()))
    return rows


def classify(rows: list[tuple[str, str, str]]) -> tuple[list[str], list[str]]:
    by_assertion, other = [], []
    for kind, test, message in rows:
        if kind == "failure" and ASSERTION.match(message):
            by_assertion.append(f"{test}: {message[:120]}")
        else:
            other.append(f"{kind} {test}: {message[:160]}")
    return by_assertion, other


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
    every = sorted({t for *_, tests in MUTANTS for t in tests} | set(FEED))
    rc, lines = run_tests(base, every, work / "baseline.log")
    results["gates"]["baseline_rc"] = rc
    print(f"baseline rc={rc} ({len(every)} files) {lines[:5]}", flush=True)
    if rc != 0:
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
            if old is None:
                if p.exists():
                    bad = f"{f} exists"
                    break
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(new)
                continue
            s = p.read_text()
            if s.count(old) != 1:
                bad = f"{f}: anchor found {s.count(old)}x"
                break
            p.write_text(s.replace(old, new))
        if bad:
            row = {"id": mid, "why": why, "result": "BAD MUTANT", "detail": bad}
        else:
            rc, lines = run_tests(d, tests, work / f"m{mid}.log")
            by_assertion, other = classify(lines)
            result = "killed" if by_assertion else ("NOT KILLED BY ASSERTION" if rc != 0 else "SURVIVED")
            row = {"id": mid, "why": why, "result": result, "rc": rc, "by_assertion": by_assertion[:6],
                   "n_by_assertion": len(by_assertion), "other": other[:4]}
        shutil.rmtree(d)
        results["mutants"].append(row)
        print(f"M{mid} {row['result']:<24} {why}  ({row.get('n_by_assertion', 0)} assertion fails)", flush=True)
        (work / "results.json").write_text(json.dumps(results, indent=1))
    killed = sum(r["result"] == "killed" for r in results["mutants"])
    print(f"\n{killed}/{len(results['mutants'])} killed by assertion")
    sys.exit(0 if killed == len(results["mutants"]) else 1)        # any survivor, bad anchor or non-assertion fails


if __name__ == "__main__":
    main()
