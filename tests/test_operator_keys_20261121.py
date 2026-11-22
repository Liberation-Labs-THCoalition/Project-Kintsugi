"""The operator is named by key id, not by org (Vera's review of 0dd8de6, 2026-11-21, question 2).

Vera: "With the setting, every admin key ever minted for that org is the operator, including keys minted later for
other reasons, and nothing in the key file shows it. Cross-tenant power should attach to one key that you can see,
audit and revoke. Keep is_admin true for the operator so the existing checks hold. If the setting stays for this
branch, make it name key ids, not an org."

- KINTSUGI_OPERATOR_KEYS lists key ids, comma-separated. Only an admin key whose id is listed is the operator, and it
  stays an admin. Unset or empty: no operator.
- A listed id that is no key, a member key, a revoked key, a record the store refuses, or the id of more than one row
  grants nothing and is logged (an entry that looks like a key itself is logged without it). The operators are logged
  too, at startup and whenever the file or the list changes.
- KINTSUGI_OPERATOR_ORG, set at all, stops the settings from loading, so the server refuses to start, with a message
  naming the new setting. Nothing is quietly widened or narrowed.

The app-level tests go through the real app with real keys; each test names the layer it pins where there are two.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

import kintsugi
from kintsugi.agents.events import get_event_bus
from kintsugi.api.auth import Principal
from kintsugi.config.settings import Settings, settings
from kintsugi.main import app
from kintsugi.security.api_keys import PREFIX, KeyStore, get_key_store, listed_ids, operator_keys
from tests.conftest import mint

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path(kintsugi.__file__).resolve().parent
LOG = "kintsugi.security.api_keys"


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


def key(role: str, org: str, label: str = "test"):
    """A key minted by the store: (its record, the Authorization header for it)."""
    rec, plaintext = get_key_store().create(org, role, label)
    return rec, {"Authorization": f"Bearer {plaintext}"}


def plant(row_id: str, org_id, role: str, **extra) -> dict[str, str]:
    """A row written straight into the key file, as a hand edit would; the Authorization header for its key."""
    plaintext = PREFIX + secrets.token_urlsafe(32)          # made here; never a real key
    path = Path(settings.API_KEYS_FILE).expanduser()
    rows = json.loads(path.read_text()) if path.exists() else []
    rows.append({"id": row_id, "org_id": org_id, "role": role, "label": "planted",
                 "prefix": plaintext[len(PREFIX):len(PREFIX) + 6],
                 "key_hash": hashlib.sha256(plaintext.encode()).hexdigest(),
                 "created_at": "2026-11-21T00:00:00+00:00", "revoked_at": None, "person": "", **extra})
    path.write_text(json.dumps(rows))
    get_key_store()._cache = None      # the cache is keyed on mtime, which a write this quick may not change
    return {"Authorization": f"Bearer {plaintext}"}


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


async def busy_agent(call, org: str) -> str:
    """An agent of this org with one turn behind it, so one verdict and its events."""
    member = mint("member", org)
    r = await call("POST", "/api/v1/agents", member, json={"personality": "default"})
    assert r.status_code == 201, r.text
    agent = r.json()["id"]
    r = await call("POST", f"/api/v1/agents/{agent}/messages", member, json={"message": "hello"})
    assert r.status_code == 200, r.text
    return agent


async def console(call, headers: dict) -> str:
    """Everything the admin console shows a key, as one text: the partials, the page and the events feed."""
    out = []
    for path in ("/dashboard/partials/oracle", "/dashboard/partials/agents", "/dashboard/partials/sessions",
                 "/dashboard", "/api/v1/events/recent?limit=500"):
        r = await call("GET", path, headers)
        assert r.status_code == 200, (path, r.status_code, r.text)
        out.append(r.text)
    return "\n".join(out)


@pytest.fixture
async def two_orgs(call):
    """Org A's and org B's agents, each with a verdict, and an event that belongs to no org: what only the operator
    reads. (agent_a, agent_b, the org-less event's marker)."""
    agent_a, agent_b = await busy_agent(call, new_org()), await busy_agent(call, new_org())
    marker = uuid.uuid4().hex
    get_event_bus().publish("test.orgless", {"marker": marker})
    return agent_a, agent_b, marker


def sees_every_org(text: str, two_orgs) -> bool:
    agent_a, agent_b, marker = two_orgs
    found = [agent_a in text, agent_b in text, marker in text]
    assert all(found) or not any(found), found         # all or nothing: a partial view is its own bug
    return all(found)


def _errors(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == LOG and r.levelno >= logging.ERROR]


# --- who the operator is -------------------------------------------------------------------------------------------

async def test_only_the_listed_admin_key_is_the_operator_not_another_admin_of_its_org(call, two_orgs, monkeypatch):
    org_op = new_org()
    op, op_h = key("admin", org_op, "operator")
    peer, peer_h = key("admin", org_op, "peer")
    assert not sees_every_org(await console(call, op_h), two_orgs)          # nothing listed: no operator

    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    assert sees_every_org(await console(call, op_h), two_orgs)
    later, later_h = key("admin", org_op, "minted later")                   # a key minted after the listing
    for headers in (peer_h, later_h):
        assert not sees_every_org(await console(call, headers), two_orgs)
    # The operator stays an admin key, so the admin checks hold for it (the events feed is admin-only)
    assert Principal(org_id=org_op, key_id=op.id, role="admin").is_admin
    assert operator_keys() == {op.id}


async def test_a_listed_member_key_is_not_the_operator(call, monkeypatch):
    org = new_org()
    member, member_h = key("member", org)
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", member.id)
    assert (await call("GET", "/api/v1/events/recent", member_h)).status_code == 403
    assert (await call("GET", "/dashboard/partials/oracle", member_h)).status_code == 403
    # Two layers, each pinned: the store doesn't count a member key, and the principal's own role check holds even
    # for a principal that claims admin over a member key's id
    assert operator_keys() == frozenset()
    assert not Principal(org_id=org, key_id=member.id, role="admin").is_operator
    op, _ = key("admin", org)
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    assert operator_keys() == {op.id}
    assert not Principal(org_id=org, key_id=op.id, role="member").is_operator


async def test_a_revoked_listed_key_is_not_the_operator(call, two_orgs, monkeypatch, caplog):
    op, op_h = key("admin", new_org(), "operator")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    assert sees_every_org(await console(call, op_h), two_orgs)
    assert get_key_store().revoke(op.id)
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert (await call("GET", "/api/v1/events/recent", op_h)).status_code == 401
        assert operator_keys() == frozenset()                               # not a cached answer from before
        assert not Principal(org_id=op.org_id, key_id=op.id, role="admin").is_operator
    assert any(op.id in m and "revoked" in m for m in _errors(caplog)), _errors(caplog)


async def test_a_listed_id_that_is_no_key_grants_nothing_and_is_logged(call, two_orgs, monkeypatch, caplog):
    org = new_org()
    admin, admin_h = key("admin", org)
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "nosuchkey001")
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert not sees_every_org(await console(call, admin_h), two_orgs)
        assert operator_keys() == frozenset()
        assert not Principal(org_id=org, key_id="nosuchkey001", role="admin").is_operator
    assert any("nosuchkey001" in m and "no key has this id" in m for m in _errors(caplog)), _errors(caplog)


async def test_an_id_on_two_rows_makes_neither_the_operator(call, two_orgs, monkeypatch, caplog):
    """A hand edit that copies the operator's id onto another org's admin row can't make that row an operator, nor
    leave the real one in doubt: an id that names two rows names no operator."""
    op, op_h = key("admin", new_org(), "operator")
    copy_h = plant(op.id, new_org(), "admin")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    with caplog.at_level(logging.ERROR, logger=LOG):
        for headers in (op_h, copy_h):
            assert not sees_every_org(await console(call, headers), two_orgs)
        assert operator_keys() == frozenset()
    assert any(op.id in m and "more than one row" in m for m in _errors(caplog)), _errors(caplog)


def test_an_id_shared_with_a_malformed_row_names_no_operator(monkeypatch, caplog):
    op, _ = key("admin", new_org(), "operator")
    plant(op.id, op.org_id, "admin", operator=True)                         # an unknown field: a malformed row
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", op.id)
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert operator_keys() == frozenset()
    assert any(op.id in m and "more than one row" in m for m in _errors(caplog)), _errors(caplog)


@pytest.mark.parametrize("org,role,why", [("", "admin", "refused"), (None, "admin", "refused"),
                                          ("org-x", "operator", "refused")])
def test_a_listed_record_the_store_refuses_is_not_the_operator(org, role, why, monkeypatch, caplog):
    plant("plantedid001", org, role)
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "plantedid001")
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert operator_keys() == frozenset()
    assert any("plantedid001" in m and why in m for m in _errors(caplog)), _errors(caplog)


def test_a_listed_malformed_row_is_not_the_operator(monkeypatch, caplog):
    plant("plantedid002", "org-x", "admin", operator=True)
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "plantedid002")
    with caplog.at_level(logging.ERROR, logger=LOG):
        assert operator_keys() == frozenset()
    assert any("plantedid002" in m and "malformed" in m and "grants nothing" in m for m in _errors(caplog))


@pytest.mark.parametrize("setting", ["", " ", ",", " , ,", ",,,"])
async def test_unset_empty_or_blank_entries_mean_no_operator(setting, call, two_orgs, monkeypatch):
    """A row with a blank id (a hand edit) is the one an unchecked blank entry would name."""
    blank_h = plant("", new_org(), "admin")
    _, admin_h = key("admin", new_org())
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", setting)
    assert listed_ids(setting) == frozenset() and operator_keys() == frozenset()
    for headers in (blank_h, admin_h):
        assert not sees_every_org(await console(call, headers), two_orgs)


async def test_the_list_is_comma_separated_and_each_id_trimmed(call, two_orgs, monkeypatch):
    one, one_h = key("admin", new_org(), "one")
    two, two_h = key("admin", new_org(), "two")
    _, other_h = key("admin", one.org_id, "not listed")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", f" {one.id} ,{two.id}\t,, ")
    assert operator_keys() == {one.id, two.id}
    for headers in (one_h, two_h):
        assert sees_every_org(await console(call, headers), two_orgs)
    assert not sees_every_org(await console(call, other_h), two_orgs)


async def test_with_auth_off_there_is_no_operator(call, two_orgs, monkeypatch):
    """Auth off serves loopback as one admin principal with no key. Even a row whose id is that principal's, listed,
    doesn't make it an operator."""
    plant("auth-disabled", settings.KINTSUGI_AUTH_DISABLED_ORG, "admin")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "auth-disabled")
    assert operator_keys() == {"auth-disabled"}                             # the row itself is a live admin key
    monkeypatch.setattr(settings, "KINTSUGI_AUTH_DISABLED", True)
    assert not Principal(org_id="default", key_id="auth-disabled", role="admin").is_operator
    r = await call("GET", "/api/v1/events/recent?limit=500", {})           # ASGITransport's client is loopback
    monkeypatch.setattr(settings, "KINTSUGI_AUTH_DISABLED", False)          # before teardown stops the agents by key
    assert r.status_code == 200, r.text
    assert not sees_every_org(r.text, two_orgs)


def test_a_key_listed_by_mistake_is_never_logged(monkeypatch, caplog):
    _, plaintext = get_key_store().create(new_org(), "admin", "pasted")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", plaintext)
    with caplog.at_level(logging.DEBUG):
        assert operator_keys() == frozenset()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "looks like a key" in text
    assert plaintext not in text and plaintext[len(PREFIX):len(PREFIX) + 8] not in text


def test_each_operator_and_each_id_that_grants_nothing_is_logged_once_per_change(tmp_path, caplog):
    store = KeyStore(tmp_path / "keys.json")
    op, _ = store.create("org-op", "admin", "the operator")
    listed = frozenset({op.id, "nosuchkey003"})
    with caplog.at_level(logging.WARNING, logger=LOG):
        for _ in range(3):
            assert store.operator_ids(listed) == {op.id}
    messages = [r.getMessage() for r in caplog.records if r.name == LOG]
    assert sum(op.id in m and "operator key" in m and "the operator" in m and "org-op" in m for m in messages) == 1
    assert sum("nosuchkey003" in m for m in messages) == 1
    store.revoke(op.id)                                                     # the file changed: resolved and logged again
    with caplog.at_level(logging.WARNING, logger=LOG):
        assert store.operator_ids(listed) == frozenset()
    assert any(op.id in r.getMessage() and "revoked" in r.getMessage() for r in caplog.records)


def test_startup_names_the_operator_keys_and_each_listed_id_that_grants_nothing(monkeypatch, caplog):
    from fastapi.testclient import TestClient

    op, _ = get_key_store().create(new_org(), "admin", "startup operator")
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", f"{op.id},nosuchkey004")
    with caplog.at_level(logging.WARNING), TestClient(app):                # starting runs the lifespan
        pass
    messages = [r.getMessage() for r in caplog.records if r.name == LOG]
    assert any(op.id in m and "operator key" in m for m in messages), messages
    assert any("nosuchkey004" in m and "grants nothing" in m for m in messages), messages


# --- the retired setting -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["org-op", "", "   "])
def test_the_retired_org_setting_refuses_to_load_and_names_the_new_one(value):
    with pytest.raises(ValidationError) as refused:
        Settings(KINTSUGI_OPERATOR_ORG=value)
    message = str(refused.value)
    assert "KINTSUGI_OPERATOR_ORG is retired" in message and "KINTSUGI_OPERATOR_KEYS" in message


@pytest.mark.parametrize("name", ["KINTSUGI_OPERATOR_ORG", "kintsugi_operator_org"])
def test_the_retired_org_setting_refuses_from_the_environment_and_a_dotenv(name, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)                                             # Settings reads ./.env
    monkeypatch.setenv(name, "org-op")
    with pytest.raises(ValidationError, match="KINTSUGI_OPERATOR_KEYS"):
        Settings()
    monkeypatch.delenv(name)
    (tmp_path / ".env").write_text(f"{name}=org-op\n")
    with pytest.raises(ValidationError, match="KINTSUGI_OPERATOR_KEYS"):
        Settings()
    (tmp_path / ".env").unlink()
    loaded = Settings()                                                     # unset: loads, and there's no operator
    assert loaded.KINTSUGI_OPERATOR_ORG is None and loaded.KINTSUGI_OPERATOR_KEYS == ""


def _start(tmp_path: Path, **env) -> subprocess.CompletedProcess:
    """Import the app in a fresh interpreter (what `uvicorn kintsugi.main:app` does first), from an empty folder, with
    a bare environment, so nothing of this process or of the tree's own .env reaches it."""
    code = "import kintsugi; print(kintsugi.__file__, flush=True); import kintsugi.main"
    bare = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "PYTHONPATH": str(ROOT), **env}
    # A cold import of the whole app takes seconds on a loaded box; the bound only stops a hung run holding the suite
    return subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=bare, capture_output=True, text=True,
                          timeout=600)


@pytest.mark.parametrize("value", ["org-op", ""])
def test_startup_refuses_with_the_retired_setting_and_says_what_to_set(value, tmp_path):
    refused = _start(tmp_path, KINTSUGI_OPERATOR_ORG=value)
    assert refused.stdout.strip().startswith(str(PACKAGE)), refused.stdout   # this tree's kintsugi, not another
    assert refused.returncode != 0, refused.stdout
    assert "KINTSUGI_OPERATOR_ORG is retired" in refused.stderr and "KINTSUGI_OPERATOR_KEYS" in refused.stderr


def test_startup_goes_ahead_without_the_retired_setting(tmp_path):
    """The control for the refusal above: the same start, without the variable."""
    started = _start(tmp_path)
    assert started.stdout.strip().startswith(str(PACKAGE)), started.stdout
    assert started.returncode == 0, started.stderr[-2000:]


def test_nothing_in_the_package_reads_the_retired_setting():
    """Only settings.py names it as code: the field that refuses it. Docstrings and comments may mention it."""
    readers = []
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text()
        if "KINTSUGI_OPERATOR_ORG" not in text:               # a reader must spell it (getattr tricks aside)
            continue
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "KINTSUGI_OPERATOR_ORG":
                readers.append(f"{path.relative_to(PACKAGE)}:{node.lineno}")
            elif isinstance(node, ast.Constant) and node.value == "KINTSUGI_OPERATOR_ORG" \
                    and path.name != "settings.py":
                readers.append(f"{path.relative_to(PACKAGE)}:{node.lineno}")
    assert readers == []
