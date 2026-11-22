"""Per-org API keys (Kintsugi step 3).

A key is ``kin_`` plus ``secrets.token_urlsafe(32)``. It is shown once, at creation, and only its SHA-256 is kept. The
key is high-entropy random, so a slow hash buys nothing; comparison uses ``hmac.compare_digest``. The ``kin_`` prefix
makes a leaked key greppable and recognisable to secret scanners.

The store is a JSON file (``settings.API_KEYS_FILE``, mode 0600) rather than a database table: the framework layer runs
without Postgres (agents, sessions and the Oracle Loop are process-local), and authentication must not depend on a
database that is optional. Writes are atomic (temporary file, then rename) and serialised with an advisory lock, so the
CLI and a running server can share the file.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
import re
from contextlib import contextmanager
from dataclasses import MISSING, asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Literal

Role = Literal["member", "admin"]
ROLES: tuple[str, ...] = ("member", "admin")
PREFIX = "kin_"

logger = logging.getLogger(__name__)


@dataclass
class KeyRecord:
    id: str
    org_id: str
    role: str
    label: str
    prefix: str          # the first characters after kin_, for telling keys apart in listings; never the whole key
    key_hash: str        # SHA-256 hex of the full key
    created_at: str
    revoked_at: str | None = None
    # Who holds the key, when one person holds several: consent counts people, not keys (Vera, 10-18 follow-ons).
    person: str = ""

    def problem(self) -> str | None:
        """Why this record can't be a key, or None. create() never writes such a record, but one can arrive by a hand
        edit, a migration or another writer, and a key with no org would read as every org's (Vera's review of
        0dd8de6, 2026-11-21)."""
        if not isinstance(self.org_id, str) or not self.org_id.strip():
            return "no org, or a blank one"
        if self.role not in ROLES:
            return f"a role other than {ROLES}"
        return None


_FIELDS = {f.name for f in fields(KeyRecord)}
_REQUIRED = {f.name for f in fields(KeyRecord) if f.default is MISSING and f.default_factory is MISSING}
_TEXT = ("id", "label", "prefix", "created_at", "person")   # org_id and role are problem()'s: it says what's wrong
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def row_problem(row: object) -> str | None:
    """Why a key-file row can't be read as a record at all, or None. Such a row (not an object, a field missing or
    unknown, a field of the wrong type) once raised in _read and made every request a 500, valid keys included (round
    5's verifier). The hash must be what _hash() writes: anything else could never match a key, and a non-ASCII one
    made hmac.compare_digest raise."""
    if not isinstance(row, dict):
        return "not a JSON object"
    missing = _REQUIRED - row.keys()
    if missing:
        return f"missing {', '.join(sorted(missing))}"
    unknown = row.keys() - _FIELDS
    if unknown:
        return f"unknown fields {', '.join(sorted(map(repr, unknown)))}"
    for name in _TEXT:
        if name in row and not isinstance(row[name], str):
            return f"{name} is not a string"
    if not isinstance(row["key_hash"], str) or not _SHA256_HEX.fullmatch(row["key_hash"]):
        return "key_hash is not a SHA-256 hex digest"
    if row.get("revoked_at") is not None and not isinstance(row["revoked_at"], str):
        return "revoked_at is neither a string nor null"
    return None


def _row_label(n: int, row: object) -> str:
    """A malformed row, named for the log: its position, and its id only if that is a short string that isn't a key."""
    rid = row.get("id") if isinstance(row, dict) else None
    if isinstance(rid, str) and len(rid) <= 40 and not rid.startswith(PREFIX):
        return f"row {n} (id {rid!r})"
    return f"row {n}"


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class KeyStore:
    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(os.path.expanduser(str(path)))
        # (mtime, the records, the rows that couldn't be read as records: kept so a write puts them back)
        self._cache: tuple[float, list[KeyRecord], list] | None = None
        # (the _cache it was resolved from, the listed ids, the operator key ids): resolved, and logged, once per new read
        # of the file or change to the list. Keyed on the read itself, not the mtime: a revoke a moment after the last
        # write can leave the mtime as it was, and the operator set must not outlive the revoke.
        self._operators: tuple[object, frozenset[str], frozenset[str]] | None = None

    # --- file handling ---
    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        with open(lock, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _read(self) -> list[KeyRecord]:
        if not self.path.exists():
            self._cache = None          # nothing cached outlives the file (operator_ids keys on it)
            return []
        mtime = self.path.stat().st_mtime
        if self._cache and self._cache[0] == mtime:
            return self._cache[1]
        rows = json.loads(self.path.read_text() or "[]")
        if not isinstance(rows, list):
            # Not rows at all: nothing here can be read one row at a time, and a write would lose the file. Every
            # request fails closed (the generic 500, as before) until a human fixes it.
            raise TypeError("the API key file is not a JSON list")
        records, unread = [], []
        for n, row in enumerate(rows):
            # A row that can't be a record at all is skipped, logged and kept, the way a bad org or role is below; every
            # other key keeps working (it used to raise here, a 500 for every request).
            shape = row_problem(row)
            if shape:
                logger.error("API key file %s is skipped as malformed (%s); it stays in the file", _row_label(n, row),
                             shape)
                unread.append(row)
            else:
                records.append(KeyRecord(**row))
        for rec in records:
            # Kept in the file, so a write doesn't drop it unseen, but never a key: lookup refuses it. Logged once per
            # change to the file (the cache), by id and label only.
            reason = rec.problem()
            if reason:
                logger.error("API key record %r (%s) is refused as unknown: %s", rec.id, rec.label or "no label",
                             reason)
        self._cache = (mtime, records, unread)
        return records

    def _write(self, records: list[KeyRecord]) -> None:
        """Called under the lock, right after _read: the malformed rows that read skipped go back in, after the
        records, as they were, for a human to fix."""
        unread = self._cache[2] if self._cache else []
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump([asdict(r) for r in records] + unread, fh, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        self._cache = None

    # --- operations ---
    def create(self, org_id: str, role: str, label: str = "", person: str = "") -> tuple[KeyRecord, str]:
        """Mint a key. Returns (record, plaintext); the plaintext is never stored and cannot be recovered."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        if not str(org_id or "").strip():
            raise ValueError("org_id is required")         # blank too: lookup would refuse the record (problem())
        plaintext = PREFIX + secrets.token_urlsafe(32)
        rec = KeyRecord(id=uuid.uuid4().hex[:12], org_id=str(org_id), role=role, label=label,
                        prefix=plaintext[len(PREFIX):len(PREFIX) + 6], key_hash=_hash(plaintext), created_at=_now(),
                        person=person)
        with self._locked():
            records = list(self._read())
            records.append(rec)
            self._write(records)
        return rec, plaintext

    def lookup(self, plaintext: str) -> KeyRecord | None:
        """The live record for this key, or None (unknown, revoked, malformed, or a record with no org or an unknown
        role, alike). Every stored hash is compared,
        in constant time per comparison, so the scan's length does not depend on where a match sits."""
        if not isinstance(plaintext, str) or not plaintext.startswith(PREFIX):
            return None
        digest = _hash(plaintext)
        found = None
        for rec in self._read():
            if hmac.compare_digest(rec.key_hash, digest) and found is None:
                found = rec
        if found is not None and found.problem() is not None:
            return None                                     # a record create() would never write: see _read
        return found if found is not None and found.revoked_at is None else None

    def revoke(self, key_id: str) -> bool:
        with self._locked():
            records = list(self._read())
            hit = False
            for rec in records:
                if rec.id == key_id and rec.revoked_at is None:
                    rec.revoked_at = _now()
                    hit = True
            if hit:
                self._write(records)
        return hit

    def set_person(self, key_id: str, person: str) -> bool:
        """Record who holds a key. Returns False if there's no such key."""
        with self._locked():
            records = list(self._read())
            hit = False
            for rec in records:
                if rec.id == key_id:
                    rec.person = person
                    hit = True
            if hit:
                self._write(records)
        return hit

    def operator_ids(self, listed: frozenset[str]) -> frozenset[str]:
        """The listed ids that are operator keys: each must be the id of exactly one row in the file, and that row a
        well-formed, live admin key. Every other listed id grants nothing and is logged; each operator key is logged
        too, by id, label and org, so the cross-org power is on the record. Both once per change to the file or the
        list (Vera's review of 0dd8de6, 2026-11-21, question 2)."""
        records = self._read()
        if self._operators and self._operators[0] is self._cache and self._operators[1] == listed:
            return self._operators[2]
        unread = self._cache[2] if self._cache else []
        operators = set()
        for kid in sorted(listed):
            hits = [r for r in records if r.id == kid]
            also = sum(isinstance(row, dict) and row.get("id") == kid for row in unread)
            if not hits and not also:
                why = "no key has this id"
            elif len(hits) + also > 1:
                why = "more than one row in the key file has this id"
            elif not hits:
                why = "its row in the key file is malformed"
            elif hits[0].problem():
                why = f"its record is refused: {hits[0].problem()}"
            elif hits[0].revoked_at is not None:
                why = "the key is revoked"
            elif hits[0].role != "admin":
                why = f"it is a {hits[0].role} key, not an admin key"
            else:
                operators.add(kid)
                logger.warning("operator key: %s (%s), org %s: it sees every org on the dashboard and the event "
                               "stream (KINTSUGI_OPERATOR_KEYS)", kid, hits[0].label or "no label", hits[0].org_id)
                continue
            shown = "an entry that looks like a key itself, not a key id (not logged)" if kid.startswith(PREFIX) \
                else repr(kid[:40])
            logger.error("KINTSUGI_OPERATOR_KEYS lists %s, which grants nothing: %s", shown, why)
        result = frozenset(operators)
        self._operators = (self._cache, listed, result)
        return result

    def get(self, key_id: str) -> KeyRecord | None:
        return next((r for r in self._read() if r.id == key_id), None)

    def list(self) -> list[KeyRecord]:
        return list(self._read())


def person_of(identity: str) -> str:
    """The person behind an acting identity: "key:<id>" becomes "person:<name>" when that key names its holder, so
    two keys of one person count as one for consent. Anything else, or a key with no person, stays as it is."""
    if isinstance(identity, str) and identity.startswith("key:"):
        rec = get_key_store().get(identity[len("key:"):])
        if rec is not None and rec.person:
            return f"person:{rec.person}"
    return identity


def listed_ids(setting: str) -> frozenset[str]:
    """The key ids in a comma-separated setting, each stripped; blank entries name nothing."""
    return frozenset(part.strip() for part in (setting or "").split(",") if part.strip())


def operator_keys() -> frozenset[str]:
    """The ids of the operator keys: those listed in settings.KINTSUGI_OPERATOR_KEYS that are live admin keys in the
    store (KeyStore.operator_ids). Nothing listed: no operator."""
    from kintsugi.config.settings import settings

    listed = listed_ids(settings.KINTSUGI_OPERATOR_KEYS)
    return get_key_store().operator_ids(listed) if listed else frozenset()


NO_PERSON_NOTE = "approver's person isn't set; the two-person rule assumes distinct keys are distinct people"


def admin_keys_without_person() -> list[str]:
    """Live admin keys that name no person: for each, the two-person rule has to trust that it's a different person
    from every other key (Vera, 10-19). Warned about at startup, by id and label, never the key."""
    return [f"{r.id} ({r.label or 'no label'})" for r in get_key_store().list()
            if r.role == "admin" and not r.revoked_at and not r.person]


_store: KeyStore | None = None


def get_key_store() -> KeyStore:
    """The process-wide store at settings.API_KEYS_FILE (re-created if the setting changes, which tests rely on)."""
    global _store
    from kintsugi.config.settings import settings

    if _store is None or _store.path != Path(os.path.expanduser(settings.API_KEYS_FILE)):
        _store = KeyStore(settings.API_KEYS_FILE)
    return _store
