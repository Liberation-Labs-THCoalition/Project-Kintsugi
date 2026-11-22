"""One malformed row in the key file no longer takes every key down (round 5's verifier, LOW, pre-existing).

KeyStore._read was ``KeyRecord(**r)`` for every row, so one row with a field missing or unknown, or that wasn't an
object at all, raised a TypeError on every request: a 500 for every key, valid ones included. A hash that wasn't a
string of ASCII did the same from hmac.compare_digest. Now such a row is skipped and logged the way a bad org or role
is (by position and id, never the hash), it stays in the file for a human to fix, and every valid key keeps working;
presenting the malformed row's own key gets the unknown-key 401.

Each app-level test writes a valid member key, a valid admin key and one malformed row into the process's key file;
the malformed row carries the hash of a key the test holds, so its 401 is the row's, not an unknown key's.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import uuid
from pathlib import Path

import httpx
import pytest

from kintsugi.api.auth import UNAUTHORIZED
from kintsugi.config.settings import settings
from kintsugi.main import app
from kintsugi.security.api_keys import PREFIX, KeyStore, get_key_store, row_problem
from tests.conftest import mint


def _key() -> str:
    return PREFIX + secrets.token_urlsafe(32)          # made here; never a real key


def _row(org_id: str, role: str, plaintext: str) -> dict:
    return {"id": uuid.uuid4().hex[:12], "org_id": org_id, "role": role, "label": "planted",
            "prefix": plaintext[len(PREFIX):len(PREFIX) + 6], "key_hash": hashlib.sha256(plaintext.encode()).hexdigest(),
            "created_at": "2026-11-21T00:00:00+00:00", "revoked_at": None, "person": ""}


def _without(row: dict, name: str) -> dict:
    return {k: v for k, v in row.items() if k != name}


# Each: a name, and how to make the malformed row from a well-formed one (a dict, or a value that isn't one).
MALFORMED = [
    ("missing label", lambda r: _without(r, "label")),
    ("missing key_hash", lambda r: _without(r, "key_hash")),
    ("missing org_id", lambda r: _without(r, "org_id")),
    ("missing role", lambda r: _without(r, "role")),
    ("missing id", lambda r: _without(r, "id")),
    ("missing created_at", lambda r: _without(r, "created_at")),
    ("an unknown field", lambda r: {**r, "operator": True}),
    ("two unknown fields", lambda r: {**r, "scopes": ["*"], "is_operator": 1}),
    ("id an int", lambda r: {**r, "id": 7}),
    ("id null", lambda r: {**r, "id": None}),
    ("label null", lambda r: {**r, "label": None}),
    ("prefix an int", lambda r: {**r, "prefix": 123}),
    ("created_at null", lambda r: {**r, "created_at": None}),
    ("person a list", lambda r: {**r, "person": ["a"]}),
    ("revoked_at an int", lambda r: {**r, "revoked_at": 0}),
    ("key_hash an int", lambda r: {**r, "key_hash": 12345}),
    ("key_hash not ASCII", lambda r: {**r, "key_hash": "é" * 64}),
    ("key_hash upper case", lambda r: {**r, "key_hash": r["key_hash"].upper()}),
    ("key_hash 63 characters", lambda r: {**r, "key_hash": r["key_hash"][:63]}),
    ("key_hash 65 characters", lambda r: {**r, "key_hash": r["key_hash"] + "0"}),
    ("a string, not an object", lambda r: "garbage"),
    ("a number", lambda r: 5),
    ("null", lambda r: None),
    ("a list", lambda r: [r]),
]


@pytest.fixture
async def call():
    """One request through the real app, answered as a client sees it: an exception in the app is the 500 it sends,
    not an exception raised into the test (Starlette re-raises after answering, and httpx passes that on by default).
    The old failure was exactly that 500 for every key, so these tests must see it as a status (round 6's mutant M11
    raised instead, and an exception is not a kill)."""
    spawned: list[tuple[str, dict]] = []

    async def _call(method: str, path: str, headers: dict, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            r = await c.request(method, path, **kw)
        if method == "POST" and path == "/api/v1/agents" and r.status_code == 201:
            spawned.append((r.json()["id"], headers))
        return r

    yield _call
    for agent, headers in spawned:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            await c.delete(f"/api/v1/agents/{agent}")


def _append(*rows) -> None:
    """Rows written straight into the process's key file, outside the store, as a hand edit would."""
    path = Path(settings.API_KEYS_FILE).expanduser()
    existing = json.loads(path.read_text()) if path.exists() else []
    path.write_text(json.dumps(existing + list(rows)))
    get_key_store()._cache = None      # the cache is keyed on mtime, which a write this quick may not change


def _bearer(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}


@pytest.mark.parametrize("why,make", MALFORMED, ids=[m[0] for m in MALFORMED])
async def test_one_malformed_row_leaves_every_valid_key_working_and_its_own_key_gets_401(call, why, make):
    org = f"org-{uuid.uuid4().hex[:10]}"
    minted = mint("member", org)                       # a key the store made, before the hand edit
    r = await call("POST", "/api/v1/agents", minted, json={"personality": "default"})
    assert r.status_code == 201, r.text
    agent = r.json()["id"]
    r = await call("POST", f"/api/v1/agents/{agent}/messages", minted, json={"message": "hello"})
    assert r.status_code == 200, r.text

    member_key, admin_key, bad_key = _key(), _key(), _key()
    _append(_row(org, "member", member_key), _row(org, "admin", admin_key), make(_row(org, "admin", bad_key)))

    for headers in (minted, _bearer(member_key)):
        r = await call("GET", "/api/v1/oracle/verdicts", headers)
        assert r.status_code == 200, (why, r.status_code, r.text)
        assert agent in r.text, why
    r = await call("GET", "/api/v1/events/recent?limit=500", _bearer(admin_key))
    assert r.status_code == 200, (why, r.status_code, r.text)
    assert agent in r.text, why

    for path in ("/api/v1/oracle/verdicts", "/api/v1/events/recent?limit=500"):
        r = await call("GET", path, _bearer(bad_key))
        assert r.status_code == 401, (why, path, r.status_code, r.text)
        assert r.json() == {"detail": UNAUTHORIZED}, (why, path)


def test_the_store_skips_logs_and_keeps_malformed_rows(tmp_path, caplog):
    path = tmp_path / "keys.json"
    good_key = _key()
    good = _row("org-real", "member", good_key)
    bad = [(why, make(_row("org-real", "admin", _key()))) for why, make in MALFORMED]
    path.write_text(json.dumps([good] + [row for _, row in bad]))
    store = KeyStore(path)
    with caplog.at_level(logging.ERROR, logger="kintsugi.security.api_keys"):
        for _ in range(3):                                         # logged once per change to the file, not per call
            assert store.lookup(good_key).id == good["id"]
            assert [r.id for r in store.list()] == [good["id"]]
    logged = [r.getMessage() for r in caplog.records
              if r.name == "kintsugi.security.api_keys" and r.levelno >= logging.ERROR]
    assert len(logged) == len(bad), logged
    for n, (why, row) in enumerate(bad, start=1):
        assert sum(f"row {n} " in m for m in logged) == 1, (why, logged)        # by position (and id), once
    for _, row in bad:
        if isinstance(row, dict) and isinstance(row.get("key_hash"), str):
            assert not any(row["key_hash"] in m for m in logged), row            # never the hash
    # A write keeps every malformed row, as it was, for a human to fix; each operation that writes
    made, _ = store.create("org-real", "member", "after")
    store.set_person(made.id, "ana")
    store.revoke(made.id)
    kept = json.loads(path.read_text())
    for _, row in bad:
        assert row in kept, row
    assert store.lookup(good_key).id == good["id"]


def test_a_malformed_row_whose_id_is_a_key_is_logged_without_it(tmp_path, caplog):
    path = tmp_path / "keys.json"
    leaked = _key()
    path.write_text(json.dumps([{"id": leaked, "org_id": "org-real"}]))
    with caplog.at_level(logging.ERROR, logger="kintsugi.security.api_keys"):
        assert KeyStore(path).list() == []
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "row 0" in text and leaked not in text and leaked[len(PREFIX):len(PREFIX) + 10] not in text


@pytest.mark.parametrize("content", ['{"a": 1}', '"garbage"', "7", "null"])
def test_a_key_file_that_is_not_a_list_fails_closed_and_is_not_written_over(tmp_path, content):
    path = tmp_path / "keys.json"
    path.write_text(content)
    store = KeyStore(path)
    with pytest.raises(TypeError):
        store.lookup(_key())
    with pytest.raises(TypeError):
        store.create("org-real", "member")
    assert path.read_text() == content


def test_the_row_check_takes_a_good_row_and_names_each_near_miss():
    good = _row("org-real", "member", _key())
    assert row_problem(good) is None
    assert row_problem({**good, "revoked_at": "2026-11-21T00:00:00+00:00"}) is None
    assert row_problem(_without(good, "person")) is None and row_problem(_without(good, "revoked_at")) is None
    for why, make in MALFORMED:
        assert row_problem(make(dict(good))), why
    # org and role are left to KeyRecord.problem(), which refuses them by name; the row itself reads
    assert row_problem({**good, "org_id": None}) is None and row_problem({**good, "role": "operator"}) is None
