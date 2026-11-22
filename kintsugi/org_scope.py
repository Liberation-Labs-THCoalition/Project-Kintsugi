"""Which orgs' records a read may return: one org's, or ``ALL_ORGS`` (Vera's review of 0dd8de6, question 1, 2026-11-21).

The stores that hold every org's records together, the Oracle monitor's verdicts and the event bus's history, take the
reader's org as a keyword with no default. ``ALL_ORGS`` is the operator's unscoped read: every org's records, and those
of none. Only ``Principal.console_scope`` produces it, for the operator key (a test reads the source for that). None is
refused with TypeError: a forgotten or missing org must read nothing, never everything, as in October. A blank org reads
nothing. A key with no org never gets this far (require_principal).

``ALL_ORGS`` is an object, not a string, so no org id in a key file can equal it.
"""

from __future__ import annotations

from typing import Union


class _AllOrgs:
    """The type of ``ALL_ORGS``; one instance only."""

    __slots__ = ()
    _instance: "_AllOrgs | None" = None

    def __new__(cls) -> "_AllOrgs":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "ALL_ORGS"

    def __reduce__(self) -> str:
        return "ALL_ORGS"           # a copy or a pickle is the same object


ALL_ORGS = _AllOrgs()

Scope = Union[str, _AllOrgs]


def reader_scope(org_id: object) -> Scope:
    """The reader's scope, checked: ``ALL_ORGS`` or an org id (a blank one reads nothing). Anything else, None first,
    raises TypeError."""
    if org_id is ALL_ORGS or isinstance(org_id, str):
        return org_id  # type: ignore[return-value]
    raise TypeError(f"a read takes the reader's org, or ALL_ORGS for the operator's unscoped view, not {org_id!r}")


def in_scope(record_org: object, scope: object) -> bool:
    """Whether a record of ``record_org`` is shown to a reader scoped to ``scope``. A record with no org, or a blank
    one, is shown only to ``ALL_ORGS``."""
    scope = reader_scope(scope)
    return scope is ALL_ORGS or (bool(scope) and record_org == scope)
