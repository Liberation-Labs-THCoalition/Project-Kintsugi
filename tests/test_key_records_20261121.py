"""A key record the store would never mint is no key (Vera's review of 0dd8de6, 2026-11-21, "the one fix before merge").

create() refuses an empty org, but a record can reach the key file another way: a hand edit, a migration, a future
writer. On 0dd8de6 such a record became a Principal with whatever it held, and the branch's own default (None means
every org) made a null-org record an operator: /api/v1/oracle/verdicts returned every org's verdicts for any role, and
the events feed's console_scope was None, so it showed every event. Now:

- require_principal refuses a record with no org, a blank one, or a role other than member and admin, with the same 401
  as an unknown key;
- KeyStore._read logs each such record, by id and label, and lookup refuses it, so the store doesn't trust it either.

Each layer has its own test. The app-level tests plant records in the real key file, next to a valid planted record
that must work (so a 401 means the record, not the planting). The require_principal test uses a store that hands the
bad record over, so the store's own refusal can't hide a missing check in auth.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from kintsugi.api import auth
from kintsugi.api.auth import UNAUTHORIZED, Principal, require_principal
from kintsugi.config.settings import settings
from kintsugi.main import app
from kintsugi.security.api_keys import PREFIX, KeyRecord, KeyStore, get_key_store
from tests.conftest import mint

# Not only a missing or blank org: one of another type (round 5's verifier, V1a: letting a non-string org through
# both layers failed no test). Each is what a hand edit can put in JSON.
BAD_ORGS = [None, "", "   ", 0, 7, True, False, [], ["org-real"], {}, {"a": 1}]
BAD_ROLES = ["operator", "Admin", "", None]
# Every planted record that must read nothing: no org or a blank one, for each role, and an unknown role in a real org.
BAD = [(org, role) for org in BAD_ORGS for role in ("member", "admin")] + [("org-real", role) for role in BAD_ROLES]


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


def record(org_id, role) -> tuple[dict, str]:
    """A raw key-file row, as a hand edit would write it, and its plaintext key (made here; never a real key)."""
    plaintext = PREFIX + secrets.token_urlsafe(32)
    row = {"id": uuid.uuid4().hex[:12], "org_id": org_id, "role": role, "label": "planted",
           "prefix": plaintext[len(PREFIX):len(PREFIX) + 6], "key_hash": hashlib.sha256(plaintext.encode()).hexdigest(),
           "created_at": "2026-11-21T00:00:00+00:00", "revoked_at": None, "person": ""}
    return row, plaintext


def plant(org_id, role) -> dict[str, str]:
    """Write a record straight into the process's key file, outside the store; the Authorization header for it."""
    path = Path(settings.API_KEYS_FILE).expanduser()
    rows = json.loads(path.read_text()) if path.exists() else []
    row, plaintext = record(org_id, role)
    path.write_text(json.dumps(rows + [row]))
    get_key_store()._cache = None      # the cache is keyed on mtime, which a write this quick may not change
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.fixture(autouse=True)
def _no_operator(monkeypatch):
    monkeypatch.setattr(settings, "KINTSUGI_OPERATOR_KEYS", "")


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


async def busy_agent(call) -> tuple[str, str]:
    """An agent of a fresh org that has produced one verdict and its events: (agent id, org)."""
    org = new_org()
    member = mint("member", org)
    r = await call("POST", "/api/v1/agents", member, json={"personality": "default"})
    assert r.status_code == 201, r.text
    agent = r.json()["id"]
    r = await call("POST", f"/api/v1/agents/{agent}/messages", member, json={"message": "hello"})
    assert r.status_code == 200, r.text
    return agent, org


async def stream_status(call, headers: dict):
    """The status the events stream answers with, or None if it opened (or broke) instead of answering. A stream that
    opens never ends, so the request is bounded; the bound is a hang guard, not a measurement (a refused key is
    answered before any streaming starts)."""
    try:
        r = await asyncio.wait_for(call("GET", "/api/v1/events/stream", headers), timeout=20)
    except Exception:
        return None
    return r.status_code, r.text


async def test_a_valid_planted_record_works_so_the_refusals_below_are_the_records(call):
    agent, org = await busy_agent(call)
    r = await call("GET", "/api/v1/oracle/verdicts", plant(org, "member"))
    assert r.status_code == 200, r.text
    assert agent in r.text
    r = await call("GET", "/api/v1/events/recent?limit=500", plant(org, "admin"))
    assert r.status_code == 200, r.text
    assert agent in r.text


@pytest.mark.parametrize("org,role", BAD)
async def test_a_planted_record_with_no_org_or_an_unknown_role_reads_nothing(call, org, role):
    agent, _ = await busy_agent(call)
    headers = plant(org, role)
    for path in ("/api/v1/oracle/verdicts", "/api/v1/events/recent?limit=500"):
        r = await call("GET", path, headers)
        assert r.status_code == 401, (path, r.status_code, r.text)
        assert r.json() == {"detail": UNAUTHORIZED}, path          # the same body as an unknown key
        assert agent not in r.text, path
    assert await stream_status(call, headers) == (401, json.dumps({"detail": UNAUTHORIZED}, separators=(",", ":")))


async def test_the_refusal_is_the_unknown_key_refusal(call):
    unknown = {"Authorization": f"Bearer {PREFIX}{secrets.token_urlsafe(32)}"}
    blank = plant("", "admin")
    a = await call("GET", "/api/v1/oracle/verdicts", unknown)
    b = await call("GET", "/api/v1/oracle/verdicts", blank)
    assert (a.status_code, a.text, a.headers.get("www-authenticate")) == \
           (b.status_code, b.text, b.headers.get("www-authenticate")) == (401, a.text, "Bearer")


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"authorization", b"Bearer anything")],
                    "client": ("203.0.113.9", 1234), "query_string": b""})


@pytest.mark.parametrize("org,role", BAD)
def test_require_principal_refuses_a_bad_record_even_when_the_store_hands_it_over(org, role, monkeypatch):
    rec = KeyRecord(id="planted", org_id=org, role=role, label="", prefix="", key_hash="", created_at="")

    class Store:
        def lookup(self, plaintext):
            return rec

    monkeypatch.setattr(auth, "get_key_store", lambda: Store())
    with pytest.raises(HTTPException) as refused:
        require_principal(_request())
    assert (refused.value.status_code, refused.value.detail) == (401, UNAUTHORIZED)


def test_require_principal_still_takes_a_good_record_the_store_hands_over(monkeypatch):
    for role in ("member", "admin"):
        rec = KeyRecord(id="k1", org_id="org-real", role=role, label="", prefix="", key_hash="", created_at="")
        monkeypatch.setattr(auth, "get_key_store", lambda rec=rec: type("S", (), {"lookup": lambda self, p: rec})())
        assert require_principal(_request()) == Principal(org_id="org-real", key_id="k1", role=role)


def test_the_store_logs_each_bad_record_once_and_refuses_it_but_keeps_it_in_the_file(tmp_path, caplog):
    path = tmp_path / "keys.json"
    good, good_key = record("org-real", "member")
    bad = [record(org, role) for org, role in BAD]
    path.write_text(json.dumps([good] + [row for row, _ in bad]))
    store = KeyStore(path)
    with caplog.at_level(logging.ERROR, logger="kintsugi.security.api_keys"):
        for _ in range(3):                                          # three passes: logged on read, not per lookup
            assert store.lookup(good_key).id == good["id"]
            for row, key in bad:
                assert store.lookup(key) is None, row
    logged = [r.getMessage() for r in caplog.records
              if r.name == "kintsugi.security.api_keys" and r.levelno >= logging.ERROR]
    for row, _ in bad:
        assert sum(row["id"] in m for m in logged) == 1, (row, logged)
    assert not any(good["id"] in m for m in logged)
    assert not any(row["key_hash"] in m for row, _ in bad for m in logged)    # by id and label, never the hash
    assert all(store.get(row["id"]) is not None for row, _ in bad)
    store.create("org-real", "member", "after")                     # a write keeps the bad rows for a human to fix
    kept = {r["id"] for r in json.loads(path.read_text())}
    assert {row["id"] for row, _ in bad} <= kept


@pytest.mark.parametrize("org", ["", "   ", None])
def test_create_refuses_a_blank_org(tmp_path, org):
    with pytest.raises(ValueError):
        KeyStore(tmp_path / "keys.json").create(org, "member")
