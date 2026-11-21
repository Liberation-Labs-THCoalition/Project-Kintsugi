"""The dashboard's live feed renders event data as text, never as markup (O12; the October org-scoping branch's a813cca,
carried to main 2026-11-12).

On c69386c the page's script built each feed row with ``row.innerHTML`` from ``e.type``, ``e.agent_id`` and
``JSON.stringify(e.data)``. A member key chooses an agent's id at spawn and writes the message whose preview an event
carries, so a member's markup ran in an admin's dashboard. Rows are now DOM nodes filled with ``textContent``.

The first test reads the page's own script as the real app serves it. The second runs that script under node, with a
minimal DOM whose HTML sinks throw, and feeds it hostile events: one with a probe in every field, and the events a
member key really produced through the API with a hostile message (a hostile agent id is refused when the agent is
made, since round 3). The third pins that the server-side partials escape a hostile agent id (Jinja's autoescape), so
the whole dashboard shows it as text, the Oracle partial's verdict table included; the fourth renders that partial
straight from its template.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from urllib.parse import quote

import httpx
import pytest

from kintsugi.dashboard.routes import templates
from kintsugi.main import app
from tests.conftest import mint

HTML_SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "DOMParser",
              "createContextualFragment", "setHTMLUnsafe", "parseHTMLUnsafe")
PROBE = '<img src=x onerror="window.pwned=1">'


@pytest.fixture
async def call():
    spawned: list[tuple[str, dict]] = []

    async def _call(method: str, path: str, headers: dict, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            r = await c.request(method, path, **kw)
        if method == "POST" and path == "/api/v1/agents" and r.status_code == 201:
            spawned.append((r.json()["id"], headers))
        return r

    yield _call
    for agent, headers in spawned:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            await c.delete(f"/api/v1/agents/{agent}")


async def feed_script(call) -> str:
    """The inline script of the dashboard page as the real app serves it."""
    r = await call("GET", "/dashboard", mint("admin", f"org-{uuid.uuid4().hex[:8]}"))
    assert r.status_code == 200
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", r.text, re.S)    # nonce'd since 2026-11-21
    [script] = [s for s in scripts if "EventSource" in s]
    return script


async def hostile_agent(call) -> tuple[str, str]:
    """A member key sends the probe as a message to an agent it spawned. Returns (id, org). The probe as the agent's id
    is refused now (agent ids are checked when made: round 3, the dashboard action-URL finding), so the id is plain and
    the probe rides in the message, whose preview the message.received event carries."""
    org = f"org-{uuid.uuid4().hex[:8]}"
    member = mint("member", org)
    r = await call("POST", "/api/v1/agents", member, json={"personality": "default", "agent_id": f"{PROBE}x"})
    assert r.status_code == 422, r.text
    agent_id = f"probe-{uuid.uuid4().hex[:6]}"
    r = await call("POST", "/api/v1/agents", member, json={"personality": "default", "agent_id": agent_id})
    assert r.status_code == 201, r.text
    r = await call("POST", f"/api/v1/agents/{agent_id}/messages", member, json={"message": PROBE})
    assert r.status_code == 200, r.text
    return agent_id, org


async def test_the_live_feed_never_parses_event_data_as_html(call):
    script = await feed_script(call)
    for sink in HTML_SINKS:
        assert sink not in script, sink
    assert script.count(".textContent = ") >= 1


HARNESS = """
const created = [];
class El {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ""; this.className = "";
  }
  set innerHTML(v) { throw new Error("innerHTML sink"); }
  get innerHTML() { return ""; }
  set outerHTML(v) { throw new Error("outerHTML sink"); }
  insertAdjacentHTML() { throw new Error("insertAdjacentHTML sink"); }
  appendChild(c) { this.children.push(c); return c; }
  prepend(c) { this.children.unshift(c); }
  replaceChildren(...c) { this.children = c; }
  removeChild(c) { this.children = this.children.filter(x => x !== c); return c; }
  get lastChild() { return this.children[this.children.length - 1]; }
}
const feedEl = new El("div");
globalThis.document = {
  getElementById: () => feedEl,
  createElement: (t) => { const e = new El(t); created.push(e); return e; },
  write: () => { throw new Error("document.write sink"); },
};
let source = null;
globalThis.EventSource = class { constructor(url) { source = this; this.url = url; } };
%SCRIPT%
for (const frame of JSON.parse(process.argv[2])) source.onmessage({data: frame});
const dump = (e) => ({tag: e.tag, cls: e.className, text: e.textContent,
                      children: e.children.map(dump)});
console.log(JSON.stringify({url: source.url, tags: created.map(e => e.tag),
                            feed: feedEl.children.map(dump)}));
"""


def run_feed(script: str, events: list[dict], tmp_path) -> dict:
    """The page's script under node, fed *events* as SSE frames, in order; returns what it built."""
    (tmp_path / "feed.js").write_text(HARNESS.replace("%SCRIPT%", script))
    frames = json.dumps([json.dumps(e) for e in events])
    # node starts and runs this in well under a second; the timeout only stops a hung run holding the suite
    out = subprocess.run(["node", str(tmp_path / "feed.js"), frames], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")
async def test_the_live_feed_renders_a_hostile_event_as_text(call, tmp_path):
    script = await feed_script(call)
    event = {"seq": 1, "type": f"x{PROBE}", "agent_id": PROBE, "session_id": None,
             "timestamp": "2026-09-30T12:00:00+00:00", "data": {"preview": PROBE}}
    result = run_feed(script, [event], tmp_path)
    assert result["url"] == "/api/v1/events/stream"
    assert set(result["tags"]) <= {"div", "span"}                 # no <img> was ever created
    [row] = result["feed"]
    texts = [c["text"] for c in row["children"]]
    assert texts[1:3] == [f"x{PROBE}", PROBE]                     # the type and agent, as text
    assert PROBE.replace('"', '\\"') in texts[3]                  # the data, as JSON text
    assert all(c["children"] == [] for c in row["children"])


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")
async def test_the_events_a_member_really_produces_render_as_text(call, tmp_path):
    agent_id, org = await hostile_agent(call)
    admin = mint("admin", org)
    r = await call("GET", "/api/v1/events/recent?limit=500", admin)
    assert r.status_code == 200
    events = [e for e in r.json()["events"] if e["agent_id"] == agent_id]
    assert any(e["type"] == "message.received" for e in events)   # the preview carries the probe
    result = run_feed(await feed_script(call), events, tmp_path)
    assert set(result["tags"]) <= {"div", "span"}
    assert len(result["feed"]) == len(events)
    for row in result["feed"]:
        texts = [c["text"] for c in row["children"]]
        assert texts[2] == agent_id                               # the id, as text
        assert all(c["children"] == [] for c in row["children"])
    previews = [row["children"][3]["text"] for row in result["feed"]]
    assert any(PROBE.replace('"', '\\"') in p for p in previews)


async def test_the_dashboard_partials_show_a_hostile_agent_id_as_text(call):
    """An id made before ids were checked: the API and the manager refuse the probe now, and spawn is the only way an
    agent enters the manager, so the agent is put into the manager's table directly, as one left from before would be.
    From there the id reaches the Oracle partial the way any verdict's does: a member key of its org messages it
    through the API, and the agent's own turn records the verdict (round 3 had dropped the Oracle partial from this
    test, since the planted agent had no verdict to show)."""
    from kintsugi.agents.instance import AgentInstance
    from kintsugi.agents.manager import get_agent_manager
    from kintsugi.agents.personality import get_personality_registry

    org = f"org-{uuid.uuid4().hex[:8]}"
    agent_id = f"{PROBE}{uuid.uuid4().hex[:6]}"
    manager = get_agent_manager()
    manager._agents[agent_id] = AgentInstance(get_personality_registry().get("default"), org_id=org,
                                              agent_id=agent_id)
    try:
        r = await call("POST", f"/api/v1/agents/{quote(agent_id, safe='')}/messages", mint("member", org),
                       json={"message": "hello"})
        assert r.status_code == 200, r.text
        assert r.json()["agent_id"] == agent_id
        admin = mint("admin", org)
        for page in ("/dashboard", "/dashboard/partials/agents", "/dashboard/partials/oracle"):
            r = await call("GET", page, admin)
            assert r.status_code == 200, page
            assert PROBE not in r.text, page
            assert "&lt;img src=x onerror=" in r.text, page
    finally:
        manager.remove(agent_id)


def test_the_oracle_partial_renders_a_verdicts_agent_id_as_text():
    """A second layer under the route test above, which needs a planted agent: the partial rendered straight from the
    template, with a verdict whose agent id is the probe. The id is the one field it shows that a member ever chose
    (the status comes from the admin-chosen Oracle endpoint)."""
    verdict = {"timestamp": "2026-11-14T05:00:00+00:00", "agent_id": PROBE, "status": "clean", "blocked": False,
               "score": 0.0, "latency_ms": 1.0}
    oracle = {"mode": "observe", "hooks": ["null"], "monitored": False,
              "stats": {"reviewed": 1, "flagged": 0, "blocked": 0, "errors": 0}}
    html = templates.get_template("partials/oracle.html").render(oracle=oracle, verdicts=[verdict])
    assert PROBE not in html
    assert "<td>&lt;img src=x onerror=&#34;window.pwned=1&#34;&gt;</td>" in html
