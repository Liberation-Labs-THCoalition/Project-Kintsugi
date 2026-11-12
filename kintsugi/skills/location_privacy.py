"""Coarse locations for records that may hold a person's address (Vera, 2026-09-30, 19:55).

Ported to main on 2026-11-12 from ``fix/chip-org-scoping`` at ``3a80102`` (O14 of that day's reconcile report). The area
rule below is that branch's, unchanged: it went through seven review rounds there. What is not ported is that branch's
consent flow (O15: pending offers, the owner's confirmation releasing an address to one helper, offer caps, lapses),
which waits for Vera's design read, and its entity checks (O21).

Mutual-aid needs and offers and community assets keep a location that may be a street address. The people in those
stores are often the most exposed people a deployment serves, so a list, a match, a search, a report or a map must not
make addresses enumerable inside an org. The rules every chip that stores such a location follows:

- A record keeps its full location and, beside it, a coarse area. Everyone but the record's owner sees the area only,
  never the address and never a point computed from it, in every view: list, match, search, report, export and map.
  Admins and coordinators too: an org role is not consent.
- The full location goes to the record's owner only (the same org and the same acting user, which the API takes from
  the authenticated key). Main has no step that releases it to a confirmed helper: a match confirmation shares nothing
  (mutual_aid_coordinator's ``share_requester_info``). So nobody else sees it, which is the tight side.
- The area is what the poster gave as one: a neighbourhood (entity ``neighbourhood`` or
  ``neighborhood``), else a postcode (``postcode``, ``postal_code`` or ``zip_code``) cut to its
  district. Failing both, a postcode written in the location text is used, cut the same way.
  Failing that there is no area and the location is withheld: free text cannot be told apart from
  a street address, so it is never shown as an area.
- A postcode's district is its part before the first space or hyphen ("94612-1234" -> "94612",
  "SW1A 1AA" -> "SW1A", "K1A 0B1" -> "K1A"); a UK or Canadian postcode written without the space
  loses its last three characters ("SW1A1AA" -> "SW1A"). In location text, a US ZIP counts only
  right after a state's two-letter code in capitals ("Oakland CA 94612"). Any other five-digit
  number may be a house, unit or box number: in "12345 Elm St", "Apt 4, 12345 Elm St" or
  "PO Box 12345" it is part of the address, and taken for a ZIP it would be published as the area.
- A UK postcode in location text counts only in capitals and in full valid form (an outward code
  with a real one-letter area, B E G L M N S W, or two letters in the positions UK codes allow,
  then a digit and two letters that are never C I K M O V), and only where an address ends: at
  the end of its final part, after the last comma, semicolon or line break, with no other digit
  before it in that part (CC, 2026-10-06, round 6). "London SW1A 1AA" and "Flat 3, 12 High St,
  Manchester M1 1AE" count. In "STE B2 3RD, 44 HIGH ST" the final part is "44 HIGH ST", and in
  "12 HIGH ST M1 1AE" a house number stands before the code in its part. The rule is a shape, not
  a list: rounds 3 to 5 each named the unit words a probe had found, and the next probe used one
  missing from the list ("STE"). A real postcode followed by anything ("London SW1A 1AA, UK") is
  not found: the area is then withheld, which costs a poster a label, never a member an address.
  A unit word right before the code (APT, APARTMENT, UNIT, SUITE, STE, FLAT, RM, ROOM, FL, FLOOR,
  LEVEL, BLDG, BUILDING, BLOCK, LOT, DEPT, in any case, as a whole word) or "#", whatever spaces
  and ". : # -" stand between, still rules it out: a backstop for an address that is a flat and
  nothing else ("STE B2 3RD", "APT: B2 3RD").
- Matching compares areas, never full locations, so a member cannot confirm a guessed address by
  posting an offer at it and watching what matches. Two records match on location unless both have
  an area and the areas differ.
- Anyone but a record's owner receives no value computed from its exact address (CC,
  2026-10-06). A map point for them is the point of the record's area (``area_point``), computed
  from the area label alone, so every record in one area shares one point and a record with no
  area has none. Round 4 rounded the address's own coordinates to two decimal places, but the
  simulated geocoder derives coordinates from a hash of the address, so the rounded point still
  carried about 19 bits of that hash and any member could confirm a guessed home address.
  The label is hashed as UTF-8 with any invalid character replaced, so an area that is not valid
  Unicode (one written into a store directly) still has a point (round 6).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

NEIGHBOURHOOD_KEYS = ("neighbourhood", "neighborhood")
POSTCODE_KEYS = ("postcode", "postal_code", "zip_code")

_UK_COMPACT = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}$")
_CA_COMPACT = re.compile(r"^[A-Z]\d[A-Z]\d[A-Z]\d$")
# What separates the parts of an address: a comma, a semicolon or a line break
_PART_BREAK = re.compile(r"[,;\r\n]")
# A UK postcode ending a part: the outward code (captured), an optional space, the inward code,
# then only optional space
_UK_AT_END = re.compile(
    r"\b([BEGLMNSW]\d{1,2}|[BEGLMNSW]\d[A-HJKPSTUW]|[A-PR-UWYZ][A-HK-Y]\d{1,2}"
    r"|[A-PR-UWYZ][A-HK-Y]\d[ABEHMNPRVWXY])\s?\d[ABD-HJLNP-UW-Z]{2}\s*$")
_DIGIT = re.compile(r"\d")
# What makes such a code a flat and a floor: a unit word, or "#", right before it, with nothing
# but spaces and the punctuation a unit is written with (". : # -") between
_UNIT_BEFORE = re.compile(
    r"(?:\b(?:APT|APARTMENT|UNIT|SUITE|STE|FLAT|RM|ROOM|FL|FLOOR|LEVEL|BLDG|BUILDING|BLOCK|LOT"
    r"|DEPT)|#)[\s.:#-]*$", re.IGNORECASE)
# A ZIP in text: a USPS state or territory code, then five digits (and an optional +4)
_US_IN_TEXT = re.compile(r"\b([A-Z]{2}),?\s+(\d{5})(?:-\d{4})?\b")
_US_STATES = frozenset((
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
    "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY AS GU MP PR VI AA AE AP"
).split())

def _text(value: Any) -> str | None:
    """A non-blank string, trimmed, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def postcode_district(code: Any) -> str | None:
    """The district part of a postcode, upper-cased, or None for a blank one."""
    code = _text(code)
    if code is None:
        return None
    code = code.upper()
    head = re.split(r"[\s-]", code, maxsplit=1)[0]
    if head == code and (_UK_COMPACT.match(code) or _CA_COMPACT.match(code)):
        return code[:-3]
    return head


def uk_postcode_in_text(location: str) -> str | None:
    """The district of a UK postcode ending *location*, or None: it must end the address's final
    part, with no other digit before it in that part and no unit word right before it. The final
    part is the last one that is not blank, so a trailing comma ("SW1A 1AA,") hides nothing."""
    final = next((part for part in reversed(_PART_BREAK.split(location)) if part.strip()), "")
    match = _UK_AT_END.search(final)
    if match is None:
        return None
    before = final[:match.start()]
    if _DIGIT.search(before) or _UNIT_BEFORE.search(before):
        return None
    return match.group(1)


def postcode_in_text(location: Any) -> str | None:
    """The district of a postcode written in free location text, or None if there is none."""
    location = _text(location)
    if location is None:
        return None
    uk = uk_postcode_in_text(location)
    if uk is not None:
        return uk
    zips = [m.group(2) for m in _US_IN_TEXT.finditer(location) if m.group(1) in _US_STATES]
    return zips[-1] if zips else None


def _first(entities: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = _text(entities.get(key))
        if value is not None:
            return value
    return None


def area_hints(entities: Mapping[str, Any] | None) -> dict[str, str | None]:
    """The neighbourhood and postcode a request gave, under any of their accepted names."""
    entities = entities or {}
    return {"neighbourhood": _first(entities, NEIGHBOURHOOD_KEYS),
            "postcode": _first(entities, POSTCODE_KEYS)}


def coarse_area(location: Any, *, neighbourhood: Any = None, postcode: Any = None) -> str | None:
    """The area shown in place of *location*: the neighbourhood given, else the postcode's
    district, else a postcode found in the location text, else None (withheld)."""
    return _text(neighbourhood) or postcode_district(postcode) or postcode_in_text(location)


def same_area(a: str | None, b: str | None) -> bool:
    """Whether two records are compatible on location: unless both have an area and they differ."""
    if not a or not b:
        return True
    return a.casefold() == b.casefold()


def area_point(area: Any) -> dict[str, float] | None:
    """The map point every record in *area* shares, for anyone but a record's owner, or None when
    there is no area.

    It is computed from the area label alone, case-folded as ``same_area`` compares labels, never
    from an address: the label is already shown to every member, so the point tells them nothing
    more. A deployment with a geocoder would return the area's centroid; like the chips' simulated
    address geocoder, this derives a stable pseudo-point from a hash, here of the label."""
    label = _text(area)
    if label is None:
        return None
    folded = label.casefold().encode("utf-8", errors="replace")
    digest = int(hashlib.sha256(folded).hexdigest()[:16], 16)
    return {"lat": round(30.0 + (digest % 1_000_000) / 100_000, 5),           # 30 to 40
            "lng": round(-120.0 + ((digest >> 24) % 500_000) / 100_000, 5)}   # -120 to -115
