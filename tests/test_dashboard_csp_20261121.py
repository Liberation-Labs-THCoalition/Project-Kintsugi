"""Defence in depth under the dashboard's autoescape (O12's survivors; Vera's review of 0dd8de6, 2026-11-21).

Round 2 left three mutants alive: ``|safe`` on sessions.html:7 (an agent id), chat_turn.html:6 (the sent message) or
chat_turn.html:14 (the response), all three together passing the full suite. Vera: "a template lint test would kill
all three ... As defence in depth, set htmx.config.allowEval = false and allowScriptTags = false, and send a CSP header."

- The lint: no dashboard template contains ``|safe``, ``{% filter safe %}`` or ``{% autoescape false %}``, and Jinja
  autoescapes every one of them.
- htmx: the page's first ``htmx-config`` meta, in head, turns off allowEval and allowScriptTags, and the bundled htmx
  reads that meta. No template carries an attribute htmx would have to evaluate (hx-on, hx-vars, js: values, trigger
  filters), so turning eval off breaks nothing; the chat form's reset moved from hx-on into a nonce'd script, which is
  run here under node.
- Every dashboard response carries a Content-Security-Policy whose script-src is one fresh nonce and nothing else, and
  every script on the page carries that nonce.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import httpx
import pytest
from jinja2 import nodes

from kintsugi.dashboard.routes import DashboardRoute, router, static_dir, templates
from kintsugi.main import app
from tests.conftest import mint

TEMPLATES = Path(templates.env.loader.searchpath[0])
KNOWN = {"index.html", "partials/agents.html", "partials/chat_turn.html", "partials/oracle.html",
         "partials/sessions.html", "partials/skills.html"}
UNESCAPED = [re.compile(r"\|\s*safe\b"), re.compile(r"\{%-?\s*autoescape\s+false", re.I),
             re.compile(r"\{%-?\s*filter\s+safe\b")]
# Attribute names are case-insensitive, and htmx 1.9.12 evaluates both js: and javascript: values (round 5's
# verifier, V4h and V4i: 'javascript:' and an upper-case HX-ON went unseen).
EVALUATED = [re.compile(r"\s(data-)?hx-on\b", re.I), re.compile(r"\s(data-)?hx-vars\s*=", re.I),
             re.compile(r"\s(data-)?hx-(vals|headers)\s*=\s*['\"]?\s*(js|javascript):", re.I),
             re.compile(r"\s(data-)?hx-trigger\s*=\s*['\"]?[^'\"]*\[", re.I),
             re.compile(r"\son[a-z]+\s*=", re.I)]
# A script that changes htmx's config would undo the page's meta (round 5's verifier, V4c2: a guarded override passed
# every test). No dashboard script has a reason to touch it, so any mention fails: htmx.config in any spelling, or a
# config key by name.
HTMX_CONFIG = [re.compile(r"\bhtmx\s*(\?\.|\.)\s*config\b|\bhtmx\s*\[\s*['\"`]config['\"`]\s*\]"),
               re.compile(r"\b(allowEval|allowScriptTags|inlineScriptNonce|selfRequestsOnly|historyCacheSize|"
                          r"includeIndicatorStyles|getCacheBusterParam)\b")]
# The page's whole policy, held here rather than read from the route: every directive and every source, so dropping
# one or widening one fails (round 5's verifier, V4d-f: form-action dropped, connect-src or img-src https: survived).
EXPECTED_POLICY = {
    "default-src": ["'none'"],
    "script-src": ["'nonce-{nonce}'"],
    "style-src": ["'self'", "'unsafe-inline'"],
    "connect-src": ["'self'"],
    "img-src": ["'self'"],
    "form-action": ["'self'"],
    "base-uri": ["'none'"],
    "frame-ancestors": ["'none'"],
}
PAGES = ["/dashboard", "/dashboard/partials/agents", "/dashboard/partials/sessions", "/dashboard/partials/oracle",
         "/dashboard/partials/skills"]


def _template_files() -> dict[str, str]:
    return {p.relative_to(TEMPLATES).as_posix(): p.read_text() for p in TEMPLATES.rglob("*") if p.is_file()}


def _markup(text: str) -> str:
    """A template's markup: script bodies and HTML comments blanked (each script's opening tag kept, and every newline,
    so line numbers hold). Attributes are what htmx would evaluate; a comment is not."""
    def blank(s: str) -> str:
        return re.sub(r"[^\n]", " ", s)
    text = re.sub(r"<!--.*?-->", lambda m: blank(m.group(0)), text, flags=re.S)
    # Each script's body only, from its own opening tag: round 5's mutant 4k found that a lookbehind on any '>' blanked
    # everything from the doctype to the first </script>, so an hx-on put back on the chat form went unseen.
    return re.sub(r"(<script\b[^>]*>)(.*?)(</script>)", lambda m: m.group(1) + blank(m.group(2)) + m.group(3), text,
                  flags=re.S | re.I)


@pytest.fixture
async def call():
    async def _call(method: str, path: str, headers: dict, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            return await c.request(method, path, **kw)
    return _call


def _admin() -> dict:
    return mint("admin", f"org-{uuid.uuid4().hex[:8]}")


# --- the lint ------------------------------------------------------------------------------------------------------

def test_the_lint_reads_every_dashboard_template():
    assert KNOWN <= set(_template_files())


@pytest.mark.parametrize("pattern", UNESCAPED, ids=lambda p: p.pattern)
def test_no_dashboard_template_turns_escaping_off(pattern):
    hits = [(name, n + 1) for name, text in _template_files().items()
            for n, line in enumerate(text.splitlines()) if pattern.search(line)]
    assert hits == [], hits


def test_jinja_autoescapes_every_dashboard_template():
    auto = templates.env.autoescape
    for name in _template_files():
        assert (auto(name) if callable(auto) else auto) is True, name


@pytest.mark.parametrize("line", ["{{ s.agent_id|safe }}", "{{ x | safe }}", "{% autoescape false %}",
                                  "{%- autoescape False %}", "{% filter safe %}"])
def test_the_lint_catches(line):
    assert any(p.search(line) for p in UNESCAPED), line


def _unescaped(source: str) -> list[str]:
    """Every place a template turns escaping off, from Jinja's own parse of it, so no spelling or line break hides
    one (round 5's verifier, V4a and V4m: {% autoescape none %} and a |safe split across lines passed the line lint):
    any use of the safe filter, in an expression, a set or a filter block; any autoescape modifier whose value isn't
    the constant true."""
    tree = templates.env.parse(source)
    found = [f"line {n.lineno}: |safe" for n in tree.find_all(nodes.Filter) if n.name == "safe"]
    for n in tree.find_all(nodes.EvalContextModifier):           # {% autoescape %} is the scoped subclass
        for option in n.options:
            if option.key == "autoescape" and not (isinstance(option.value, nodes.Const) and option.value.value is True):
                found.append(f"line {n.lineno}: autoescape {option.value}")
    return found


@pytest.mark.parametrize("name", sorted(KNOWN))
def test_no_dashboard_template_turns_escaping_off_by_its_parse(name):
    assert _unescaped(_template_files()[name]) == [], name


def test_the_parse_lint_reads_every_template_in_the_folder():
    for name, text in _template_files().items():
        assert _unescaped(text) == [], name


@pytest.mark.parametrize("source", [
    "{{ s.agent_id|safe }}", "{{ x | safe }}", "{{ s.user_id|\n safe }}", "{{ x|e|safe }}", "{% set y = x|safe %}",
    "{% filter safe %}x{% endfilter %}", "{% autoescape false %}x{% endautoescape %}",
    "{% autoescape False %}x{% endautoescape %}", "{% autoescape none %}x{% endautoescape %}",
    "{% autoescape None %}x{% endautoescape %}", "{% autoescape 0 %}x{% endautoescape %}",
    "{% autoescape '' %}x{% endautoescape %}", "{% autoescape x %}y{% endautoescape %}",
    "{%- autoescape\n none -%}x{% endautoescape %}"])
def test_the_parse_lint_catches(source):
    assert _unescaped(source), source


@pytest.mark.parametrize("source", ["{{ x }}", "{{ x|e }}", "{{ safe }}", "{{ x.safe }}",
                                    "{% autoescape true %}x{% endautoescape %}", "{{ x|tojson }}"])
def test_the_parse_lint_passes(source):
    assert _unescaped(source) == [], source


# --- htmx never evaluates --------------------------------------------------------------------------------------------

async def test_the_page_turns_off_htmx_eval_and_script_tags_in_the_first_config_it_reads(call):
    r = await call("GET", "/dashboard", _admin())
    assert r.status_code == 200
    head, _, _ = r.text.partition("</head>")
    metas = re.findall(r"<meta\s+name=[\"']htmx-config[\"']\s+content='([^']*)'", r.text)
    assert metas, "no htmx-config meta"
    assert metas[0] in head and head.index(metas[0]) < head.index("htmx.min.js")
    config = json.loads(metas[0])
    assert config.get("allowEval") is False and config.get("allowScriptTags") is False
    assert "inlineScriptNonce" not in config        # htmx would stamp the page's nonce on swapped-in scripts


def test_the_bundled_htmx_reads_its_config_from_that_meta():
    js = (static_dir / "htmx.min.js").read_text()
    assert 'querySelector(\'meta[name="htmx-config"]\')' in js
    assert 'version:"1.9.12"' in js                 # the version this was read against; an upgrade re-reads it


@pytest.mark.parametrize("pattern", EVALUATED, ids=lambda p: p.pattern)
def test_no_template_needs_evaluation(pattern):
    hits = [(name, n + 1) for name, text in _template_files().items()
            for n, line in enumerate(_markup(text).splitlines()) if pattern.search(line)]
    assert hits == [], hits


def test_the_evaluation_lint_reads_attributes_and_skips_comments_and_script_bodies():
    attrs = ['<form hx-on::after-request="x()">', '<div data-hx-on="click: x()">', '<div hx-vars="a:b">',
             """<div hx-vals='js:{a: b}'>""", '<div hx-trigger="click[ctrlKey]">', '<img src=x onerror="x()">']
    for attr in attrs:
        assert any(p.search(_markup(attr)) for p in EVALUATED), attr
    quiet = '<!-- an hx-on attribute --><script nonce="n">el.addEventListener("x", f); // hx-on onerror=\n</script>'
    assert not any(p.search(_markup(quiet)) for p in EVALUATED)
    assert _markup(quiet).count("\n") == quiet.count("\n")
    # Markup before and between scripts is still read: the page's own shape, an attribute ahead of its scripts
    page = ('<!DOCTYPE html>\n<html><head><script src="/static/htmx.min.js" nonce="n"></script></head><body>\n'
            '<form id="chat-form"\n      hx-on::after-request="this.reset()">\n</form>\n'
            '<script nonce="n">document.body;</script><div onclick="x()"></div><script nonce="n">y</script>')
    marked = _markup(page)
    assert 'hx-on::after-request="this.reset()"' in marked and 'onclick="x()"' in marked
    assert "document.body" not in marked and marked.count("\n") == page.count("\n")
    # Case and both prefixes htmx evaluates
    for attr in ['<button HX-ON:click="alert(1)">', '<div Hx-On="click: x()">', """<div hx-vals='javascript:{m: 1}'>""",
                 """<div HX-VALS='JavaScript:{m: 1}'>""", """<div data-hx-headers="js:{a: b}">""",
                 '<div data-hx-trigger="click[ctrlKey]">', '<div hx-vals=js:{a:1}>']:
        assert any(p.search(_markup(attr)) for p in EVALUATED), attr
    for attr in ['<div hx-vals=\'{"m": 1}\'>', '<div hx-trigger="load, every 5s">', '<div hx-post="/x">']:
        assert not any(p.search(_markup(attr)) for p in EVALUATED), attr


def _scripts() -> list[tuple[str, str]]:
    """(where, body) for every script the dashboard can run: each template's inline script bodies, and every JS file in
    static/ but the vendored htmx itself (read against its version by test_the_bundled_htmx_reads_its_config...)."""
    out = [(f"{name}:{text[:m.start(1)].count(chr(10)) + 1}", m.group(1)) for name, text in _template_files().items()
           for m in re.finditer(r"<script\b[^>]*>(.*?)</script>", text, re.S | re.I)]
    out += [(p.name, p.read_text()) for p in static_dir.rglob("*.js") if p.name != "htmx.min.js"]
    return out


@pytest.mark.parametrize("pattern", HTMX_CONFIG, ids=lambda p: p.pattern[:40])
def test_no_dashboard_script_changes_htmx_config(pattern):
    assert len([w for w, _ in _scripts() if w.startswith("index.html")]) >= 2        # the chat form's and the feed's
    hits = [where for where, body in _scripts() if pattern.search(body)]
    assert hits == [], hits


@pytest.mark.parametrize("body", [
    "htmx.config.allowEval = true;", "if (globalThis.htmx) { htmx.config.allowEval = true; }",
    "window.htmx.config.allowScriptTags = true", "htmx?.config && 1", 'htmx["config"].x = 1', "htmx['config']",
    "Object.assign(htmx.config, {a: 1})", "const c = htmx . config;", "const o = {allowEval: true};",
    "x.inlineScriptNonce = n", "cfg.selfRequestsOnly = false"])
def test_the_htmx_config_lint_catches(body):
    assert any(p.search(body) for p in HTMX_CONFIG), body


def test_the_htmx_config_lint_passes_the_pages_own_scripts():
    quiet = ['form.addEventListener("htmx:afterRequest", f)', "document.body.addEventListener('htmx:load', g)",
             "const configured = 1;"]
    for body in quiet:
        assert not any(p.search(body) for p in HTMX_CONFIG), body


CHAT_HARNESS = """
const calls = [];
const log = {scrollTop: 0};
const form = {
  listeners: {},
  addEventListener(type, fn) { this.listeners[type] = fn; },
  reset() { calls.push("reset"); },
};
globalThis.document = {getElementById: (id) => ({"chat-form": form, "chat-log": log})[id]};
%SCRIPT%
form.listeners["htmx:afterRequest"].call(form, {});
console.log(JSON.stringify({events: Object.keys(form.listeners), calls, scrollTop: log.scrollTop}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")
async def test_the_chat_form_still_resets_and_scrolls_after_a_send(call, tmp_path):
    r = await call("GET", "/dashboard", _admin())
    [script] = [s for s in re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", r.text, re.S) if "chat-form" in s]
    (tmp_path / "chat.js").write_text(CHAT_HARNESS.replace("%SCRIPT%", script))
    # node runs this in well under a second; the timeout only stops a hung run holding the suite
    out = subprocess.run(["node", str(tmp_path / "chat.js")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"events": ["htmx:afterRequest"], "calls": ["reset"], "scrollTop": 1e9}
    assert 'id="chat-form"' in r.text


# --- the Content-Security-Policy -----------------------------------------------------------------------------------

def _policy(r: httpx.Response) -> dict[str, list[str]]:
    headers = r.headers.get_list("content-security-policy")
    assert len(headers) == 1, (r.request.url, headers)          # none, or two (a browser enforces both), is wrong
    out = {}
    for part in headers[0].split(";"):
        if not part.strip():
            continue                                             # a trailing ';' is allowed
        name, *sources = part.split()
        assert name.lower() not in out, (name, headers[0])      # a browser keeps the first; a second would mislead
        out[name.lower()] = sources
    return out


def _nonce(policy: dict[str, list[str]]) -> str:
    sources = policy.get("script-src", [])
    assert len(sources) == 1, sources               # one source: the nonce, and no 'unsafe-inline', 'self' or host
    m = re.fullmatch(r"'nonce-([A-Za-z0-9_-]{22,})'", sources[0])
    assert m, sources
    return m.group(1)


def _assert_strict(policy: dict[str, list[str]]) -> None:
    assert policy.get("default-src") == ["'none'"]
    assert policy.get("frame-ancestors") == ["'none'"] and policy.get("base-uri") == ["'none'"]
    assert "object-src" not in policy or policy["object-src"] == ["'none'"]
    for name, sources in policy.items():
        assert not {"'unsafe-eval'", "*", "data:", "'strict-dynamic'"} & set(sources), name
    nonce = _nonce(policy)
    expected = {name: [s.replace("{nonce}", nonce) for s in sources] for name, sources in EXPECTED_POLICY.items()}
    assert policy == expected                       # the whole policy: no directive dropped, added or widened


def _response(header: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-security-policy": header}, request=httpx.Request("GET", "http://t/"))


GOOD_POLICY = ("default-src 'none'; script-src 'nonce-AAAAAAAAAAAAAAAAAAAAAAAA'; style-src 'self' 'unsafe-inline'; "
               "connect-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def test_the_policy_check_passes_the_policy_it_expects():
    _assert_strict(_policy(_response(GOOD_POLICY)))
    _assert_strict(_policy(_response(GOOD_POLICY + ";")))


@pytest.mark.parametrize("header", [
    GOOD_POLICY.replace(" form-action 'self';", ""),                               # V4d: falls back to nothing
    GOOD_POLICY.replace("connect-src 'self'", "connect-src 'self' https:"),        # V4e
    GOOD_POLICY.replace("img-src 'self'", "img-src 'self' https:"),                # V4f
    GOOD_POLICY.replace("style-src 'self' 'unsafe-inline'", "style-src *"),
    GOOD_POLICY + "; worker-src 'self'",
    GOOD_POLICY + "; script-src 'unsafe-inline'",                                  # a second, misleading directive
    GOOD_POLICY.replace("base-uri 'none'", "base-uri 'self'"),
    GOOD_POLICY.replace("'nonce-AAAAAAAAAAAAAAAAAAAAAAAA'", "'nonce-AAAAAAAAAAAAAAAAAAAAAAAA' 'self'"),
])
def test_the_policy_check_fails_a_dropped_added_or_widened_directive(header):
    with pytest.raises(AssertionError):
        _assert_strict(_policy(_response(header)))


async def test_every_dashboard_page_sends_a_strict_policy_with_a_fresh_nonce(call):
    admin = _admin()
    nonces = []
    for path in PAGES + PAGES:
        r = await call("GET", path, admin)
        assert r.status_code == 200, path
        policy = _policy(r)
        _assert_strict(policy)
        nonces.append(_nonce(policy))
        assert r.headers.get("x-content-type-options") == "nosniff"
    assert len(set(nonces)) == len(nonces)          # a fresh nonce on every response


async def test_the_dashboard_actions_send_the_policy_too(call):
    from kintsugi.agents.manager import get_agent_manager

    org = f"org-{uuid.uuid4().hex[:8]}"
    admin = mint("admin", org)
    try:
        for path, data in (("/dashboard/actions/spawn", {"personality": "default"}),
                           ("/dashboard/actions/stop/no-such-agent", {}),
                           ("/dashboard/actions/oracle-mode", {"mode": "nonsense"}),   # refused: the mode stays
                           ("/dashboard/actions/chat", {"message": "hello", "personality": "default"})):
            r = await call("POST", path, admin, data=data)
            assert r.status_code == 200, path
            _assert_strict(_policy(r))
    finally:
        for agent in get_agent_manager().list():        # the spawn's and the chat's agents
            if agent.org_id == org:
                get_agent_manager().stop(agent.id)


async def test_every_script_on_the_page_carries_the_responses_nonce(call):
    r = await call("GET", "/dashboard", _admin())
    nonce = _nonce(_policy(r))
    tags = re.findall(r"<script\b[^>]*>", r.text)
    assert len(tags) >= 3                            # htmx, the chat form, the feed
    for tag in tags:
        assert f'nonce="{nonce}"' in tag, tag


def test_every_dashboard_route_is_a_dashboard_route():
    assert router.routes and all(isinstance(route, DashboardRoute) for route in router.routes)
