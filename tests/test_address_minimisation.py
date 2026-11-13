"""Address minimisation (O14; Vera, 2026-09-30, 19:55; kintsugi.skills.location_privacy).

Mutual-aid needs and offers and community assets keep a location that may be a person's street address. Everyone but
the record's owner, admins included, sees a coarse area in its place, in every list, match, status, search, report and
map view, and never a point computed from the address. The full location goes to the owner only: main has no step that
releases it to a confirmed helper (O15's consent flow waits for Vera's design read), so nobody else sees it. Matching
and search compare areas, never addresses.

The area rule and its tests (the first section) are the October org-scoping branch's, from 3a80102, unchanged. The
second section is new for main: it goes through the real HTTP app, where the acting user is the authenticated key, with
two member keys of one org (the owner and another member) and an admin key, and checks the structured data and that a
sentinel address string is absent from the whole body wherever it must not appear.

    .venv/bin/python -m pytest tests/test_address_minimisation.py -q
"""

from __future__ import annotations

import hashlib
import uuid

import httpx
import pytest

from kintsugi.skills import location_privacy as lp
from kintsugi.skills.community_aid import CommunityAssetMapperChip
from tests.conftest import mint


def new_org() -> str:
    return f"org-{uuid.uuid4().hex[:10]}"


def street(kind: str = "St") -> str:
    """A sentinel street address that appears nowhere else."""
    return f"4417 Sentinel{uuid.uuid4().hex[:12]} {kind}"


# ---------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------


def test_a_postcode_is_cut_to_its_district():
    for code, district in (("94612-1234", "94612"), ("94612", "94612"), ("SW1A 1AA", "SW1A"),
                           ("sw1a 1aa", "SW1A"), ("K1A 0B1", "K1A"), ("SW1A1AA", "SW1A"),
                           ("K1A0B1", "K1A"), (" 1234 AB ", "1234")):
        assert lp.postcode_district(code) == district, code
    for blank in (None, "", "   ", 7):
        assert lp.postcode_district(blank) is None


def test_a_postcode_in_location_text_is_found_and_cut():
    assert lp.postcode_in_text("12 Elm St, Oakland CA 94612-1234") == "94612"
    assert lp.postcode_in_text("Springfield, IL, 62701") == "62701"
    assert lp.postcode_in_text("12 Elm St, London SW1A 1AA") == "SW1A"
    assert lp.postcode_in_text("Oakland CA 94601, then Berkeley CA 94704") == "94704"  # the last
    # A house number is not a ZIP, lower-case is not a UK postcode, and plain words are no area
    for text in ("12345 Elm St", "12 elm st, london sw1a 1aa", "downtown", "on A1 2nd street",
                 "", None):
        assert lp.postcode_in_text(text) is None, text


def test_a_house_unit_or_box_number_is_never_taken_for_a_zip():
    """The verifiers' round-3 probe: any five-digit number after the first word counted as a ZIP,
    so a house number after a unit designator became the area every member sees. A ZIP counts only
    right after a state's two-letter code, in capitals."""
    for text in ("Apt 4, 12345 Elm St", "Unit 7 10234 Oak Ave", "#3 22150 Main St, Springfield",
                 "PO Box 12345", "PO BOX 12345", "4417 Elm St, Apt 12345", "4417 Elm St, RM 12345",
                 "12 Elm St, oakland ca 94612"):
        assert lp.postcode_in_text(text) is None, text
        assert lp.coarse_area(text) is None, text


def test_a_flat_or_floor_in_capitals_is_never_taken_for_a_uk_postcode():
    """The verifiers' round-4 minor: capitalised unit identifiers read as UK postcodes ("B2 3RD"
    in "APT B2 3RD FL"). A UK postcode in text counts only in full valid form, where the address
    ends, and not right after a unit word (round 6 pins each of those on its own, below)."""
    for text in ("APT B2 3RD FL", "UNIT A1 2ND FLOOR, 44 HIGH ST",
                 "SUITE C3 4TH FLOOR 100 MAIN ST",
                 # a valid form at a part's end, right after a unit word or "#", with or
                 # without the punctuation a unit is written with
                 "FLAT B2 3RD, 44 HIGH ST", "Apt B2 3RD, 44 High St", "#B2 3RD, 44 HIGH ST",
                 "APT. B2 3RD, 44 HIGH ST", "FLOOR M1 1AE", "APT: B2 3RD, 44 HIGH ST",
                 "UNIT-B2 3RD, 44 HIGH ST", "APT #B2 3RD, 44 HIGH ST",
                 # a valid form after no unit word, but not at a part's end
                 "B2 3RD FLOOR, 44 HIGH ST", "12 HIGH ST M1 1AE UK",
                 # at a part's end after no unit word, but not a valid form: A and C are no
                 # one-letter area, and C, I, K, M, O and V never end a postcode
                 "44 HIGH ST, A1 2ND", "12 MAIN ST, C3 4TH", "12 HIGH ST, M1 1AC",
                 "12 HIGH ST, M1 1IA"):
        assert lp.postcode_in_text(text) is None, text
        assert lp.coarse_area(text) is None, text
    # Real postcodes are still found where the address ends ("10 Downing St, London, SW1A 2AA,
    # UK" no longer is, since round 6: its final part is "UK")
    for text, district in (("SW1A 1AA", "SW1A"), ("M1 1AE", "M1"), ("W1A 0AX", "W1A"),
                           ("EC1A1BB", "EC1A"), ("12 Elm St, London SW1A 1AA", "SW1A"),
                           ("Flat 3, 12 High St, Manchester M1 1AE", "M1"),
                           ("12 Elm St\nLondon SW1A 1AA", "SW1A"),
                           ("UNIT 5, 44 HIGH ST, B2 3RD", "B2"),
                           # a word that only ends or starts like a unit word is none
                           ("44 HIGH ST, OLD FARM B2 3RD", "B2"),
                           ("12 ELM FLATS, B2 3RD", "B2")):
        assert lp.postcode_in_text(text) == district, text
    assert lp.postcode_in_text("10 Downing St, London, SW1A 2AA, UK") is None


UNIT_WORDS = ("APT", "APARTMENT", "UNIT", "SUITE", "STE", "FLAT", "RM", "ROOM", "FL", "FLOOR",
              "LEVEL", "BLDG", "BUILDING", "BLOCK", "LOT", "DEPT")


def test_a_uk_postcode_counts_only_where_the_address_ends():
    """The verifiers' round-5 minor: STE was missing from the unit words, so "STE B2 3RD, 44 HIGH
    ST" published B2, after rounds 3 and 4 had each added the words a probe found. The rule is a
    shape now (CC, 2026-10-06): a UK postcode counts only at the end of the address's final part,
    after the last comma, semicolon or line break, with no other digit before it in that part.
    The unit words stay as a backstop for an address that is a flat alone."""
    # The verifiers' strings, and a postcode's shape in a part that is not the last
    for text in ("STE B2 3RD, 44 HIGH ST", "ROOM N1 1ST, 44 HIGH ST", "APT B2 3RD, 44 HIGH ST",
                 "B2 3RD, 44 HIGH ST", "SW1A 1AA, 12 ELM ST", "B2 3RD; 44 HIGH ST",
                 "B2 3RD\n44 HIGH ST", "B2 3RD\r\n44 HIGH ST",
                 # a digit before the code in its part: a house or flat number
                 "12 HIGH ST M1 1AE", "FLAT 2 B2 3RD", "44 B2 3RD",
                 # the code is not at the end of the final part
                 "B2 3RD FLOOR", "M1 1AE UK", "London SW1A 1AA, UK"):
        assert lp.postcode_in_text(text) is None, text
        assert lp.coarse_area(text) is None, text
    # The backstop: each unit word, in any case, with or without a unit's punctuation, right
    # before a code that is the whole address
    for word in UNIT_WORDS:
        for text in (f"{word} B2 3RD", f"{word.lower()} B2 3RD", f"{word}: B2 3RD",
                     f"{word}-B2 3RD", f"{word}. #B2 3RD"):
            assert lp.postcode_in_text(text) is None, text
    assert lp.postcode_in_text("#B2 3RD") is None
    # Real postcodes, at the end of the address or after its last comma, semicolon or line break
    for text, district in (("SW1A 1AA", "SW1A"), ("London SW1A 1AA", "SW1A"),
                           ("Manchester M1 1AE", "M1"), ("SW1A1AA", "SW1A"),
                           ("12 Elm St, London SW1A 1AA", "SW1A"),
                           ("12 Elm St; London SW1A 1AA", "SW1A"),
                           ("12 Elm St\nLondon SW1A 1AA", "SW1A"),
                           ("12 Elm St\r\nLondon SW1A 1AA", "SW1A"),
                           ("12 Elm St\rLondon SW1A 1AA", "SW1A"),
                           ("Flat 3, 12 High St, Manchester M1 1AE  ", "M1"),
                           # a word that only ends or starts like a unit word is none
                           ("44 HIGH ST, STEEPLE B2 3RD", "B2"),
                           ("9 LOTUS RD, ABLOT B2 3RD", "B2")):
        assert lp.postcode_in_text(text) == district, text



def test_a_trailing_separator_hides_no_uk_postcode():
    """The local review of round 6 (2026-10-06): "SW1A 1AA," left an empty last part, so the code
    was missed and the poster lost the area label. The final part is the last one that is not
    blank; the structural rule is otherwise unchanged."""
    for text, district in (("SW1A 1AA,", "SW1A"), ("12 Elm St, London SW1A 1AA;", "SW1A"),
                           ("London SW1A 1AA,\n", "SW1A"), ("Manchester M1 1AE , ", "M1")):
        assert lp.postcode_in_text(text) == district, text
    for text in ("B2 3RD, 44 HIGH ST,", "APT B2 3RD,", "FLAT 2 B2 3RD;", "B2 3RD FLOOR,", ",",
                 " ; "):
        assert lp.postcode_in_text(text) is None, text


def test_the_area_is_the_neighbourhood_else_the_postcode_else_the_text_else_none():
    loc = "12 Elm St, Oakland CA 94601"
    assert lp.coarse_area(loc, neighbourhood=" Fruitvale ", postcode="94612") == "Fruitvale"
    assert lp.coarse_area(loc, neighbourhood="  ", postcode="94612-1") == "94612"
    assert lp.coarse_area(loc) == "94601"
    assert lp.coarse_area("12 Elm St") is None                # free text is never an area
    assert lp.coarse_area(None) is None
    assert lp.area_hints({"neighborhood": "Eastside", "zip_code": "94612"}) == {
        "neighbourhood": "Eastside", "postcode": "94612"}
    assert lp.area_hints({"neighbourhood": "", "neighborhood": "B", "postal_code": "X1"}) == {
        "neighbourhood": "B", "postcode": "X1"}
    assert lp.area_hints(None) == {"neighbourhood": None, "postcode": None}


def test_areas_match_unless_both_are_given_and_differ():
    assert lp.same_area("Fruitvale", "fruitvale")
    assert not lp.same_area("Fruitvale", "Eastlake")
    for a, b in ((None, "Eastlake"), ("Fruitvale", None), (None, None), ("", "x")):
        assert lp.same_area(a, b)


def test_an_areas_point_comes_from_its_label_alone():
    """Every record in one area shares one point; labels compare case-folded, as same_area
    compares them; no area, no point."""
    point = lp.area_point("Fruitvale")
    assert point == lp.area_point("fruitvale") == lp.area_point("  FRUITVALE ")
    assert point != lp.area_point("Eastlake")
    assert 30 <= point["lat"] < 40 and -120 <= point["lng"] < -115
    for blank in (None, "", "   ", 7):
        assert lp.area_point(blank) is None



# ---------------------------------------------------------------------------
# Through the real app
# ---------------------------------------------------------------------------


@pytest.fixture
def run():
    """Execute one chip intent over HTTP with a key; returns the response."""
    from kintsugi.main import app
    from kintsugi.skills.bootstrap import register_builtin_chips

    register_builtin_chips()

    async def _run(chip: str, headers: dict, intent: str, **entities) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
            r = await c.post(f"/api/v1/skills/{chip}/execute",
                             json={"intent": intent, "raw_input": intent, "entities": entities})
        assert r.status_code == 200, r.text
        return r

    return _run


class Org:
    """One new org's keys for one chip. Each name is its own key, so its own acting user; "admin" is an admin key."""

    def __init__(self, run, chip: str) -> None:
        self.name, self._run, self._chip, self._keys = new_org(), run, chip, {}

    async def __call__(self, who: str, intent: str, **entities) -> httpx.Response:
        if who not in self._keys:
            self._keys[who] = mint("admin" if who == "admin" else "member", self.name, who)
        return await self._run(self._chip, self._keys[who], intent, **entities)


def aid(run) -> Org:
    return Org(run, "mutual_aid_coordinator")


def coarse(view: dict, area: str | None) -> None:
    """The coarse view: no location, and the area."""
    assert "location" not in view
    assert view.get("area", "(no area field)") == area


async def post_need(call, owner: str, address: str, **entities) -> str:
    r = await call(owner, "need_post", category=entities.pop("category", "housing"),
                   description="a room", location=address, **entities)
    assert r.json()["success"] is True
    return r.json()["data"]["need_id"]


async def test_a_needs_post_reply_gives_its_owner_the_area(run):
    call = aid(run)
    address = street()
    r = await call("alice", "need_post", category="housing", description="a room", location=address,
                   neighbourhood="Fruitvale")
    assert r.json()["data"].get("area") == "Fruitvale"
    r = await call("bob", "offer_post", categories=["housing"], location=street(), postcode="94601-2222")
    assert r.json()["data"].get("area") == "94601"


async def test_a_needs_status_shows_its_address_to_its_owner_only(run):
    call = aid(run)
    address = street()
    need_id = await post_need(call, "alice", address, neighbourhood="Fruitvale")

    for other in ("bob", "admin"):                       # another member of the org, and an admin of it
        r = await call(other, "aid_status", need_id=need_id)
        assert r.json()["success"] is True
        assert address not in r.text, other
        coarse(r.json()["data"], "Fruitvale")
    own = await call("alice", "aid_status", need_id=need_id)
    assert (own.json()["data"].get("location"), own.json()["data"].get("area")) == (address, "Fruitvale")


async def test_a_status_change_reply_shows_the_address_to_the_owner_only(run):
    call = aid(run)
    address = street()
    need_id = await post_need(call, "alice", address, neighbourhood="Fruitvale")

    own = await call("alice", "aid_status", need_id=need_id, new_status="pending")
    assert own.json()["success"] is True and own.json()["data"].get("location") == address
    by_admin = await call("admin", "aid_status", need_id=need_id, new_status="pending")
    assert by_admin.json()["success"] is True
    assert address not in by_admin.text
    coarse(by_admin.json()["data"], "Fruitvale")
    refused = await call("bob", "aid_status", need_id=need_id, new_status="cancelled")
    assert refused.json()["success"] is False and address not in refused.text


async def test_the_own_list_holds_the_callers_records_in_full_and_no_one_elses(run):
    call = aid(run)
    a_need, a_offer, b_need = street(), street("Ave"), street("Rd")
    alice_need = await post_need(call, "alice", a_need, neighbourhood="Fruitvale")
    r = await call("alice", "offer_post", categories=["food"], location=a_offer, neighbourhood="Fruitvale")
    alice_offer = r.json()["data"]["offer_id"]
    bob_need = await post_need(call, "bob", b_need)

    mine = await call("alice", "aid_status")
    needs, offers = mine.json()["data"]["needs"], mine.json()["data"]["offers"]
    assert [(n["id"], n.get("location"), n.get("area")) for n in needs] == [(alice_need, a_need, "Fruitvale")]
    assert [(o["id"], o.get("location"), o.get("area")) for o in offers] == [(alice_offer, a_offer, "Fruitvale")]
    assert b_need not in mine.text

    bobs = await call("bob", "aid_status")
    assert [(n["id"], n.get("location")) for n in bobs.json()["data"]["needs"]] == [(bob_need, b_need)]
    assert bobs.json()["data"]["offers"] == []
    assert a_need not in bobs.text and a_offer not in bobs.text

    admins = await call("admin", "aid_status")
    assert admins.json()["data"] == {"needs": [], "offers": []}
    for address in (a_need, a_offer, b_need):
        assert address not in admins.text


async def test_the_needs_matching_an_offer_show_each_owner_alone_its_address(run):
    call = aid(run)
    a, c, d = street(), street("Ave"), street("Rd")
    need_a = await post_need(call, "alice", a, neighbourhood="Fruitvale")
    need_c = await post_need(call, "carol", c, postcode="94601-2222")
    need_d = await post_need(call, "carol", d)                    # no area given: the area is withheld
    bob_offer = (await call("bob", "offer_post", categories=["housing"],
                            location=street())).json()["data"]["offer_id"]
    alice_offer = (await call("alice", "offer_post", categories=["housing"],
                              location=street())).json()["data"]["offer_id"]

    for who, offer_id in (("bob", bob_offer), ("admin", bob_offer), ("alice", alice_offer)):
        r = await call(who, "match_request", offer_id=offer_id)
        views = {v["id"]: v for v in r.json()["data"]["needs"]}
        assert set(views) == {need_a, need_c, need_d}, who
        assert c not in r.text and d not in r.text, who
        coarse(views[need_c], "94601")
        coarse(views[need_d], None)
        if who == "alice":                                        # her own need, in full
            assert (views[need_a].get("location"), views[need_a].get("area")) == (a, "Fruitvale")
        else:
            assert a not in r.text, who
            coarse(views[need_a], "Fruitvale")


async def test_matches_and_the_report_name_no_address(run):
    call = aid(run)
    address = street()
    need_id = await post_need(call, "alice", address, neighbourhood="Fruitvale")
    await call("bob", "offer_post", categories=["housing"], location=street(), neighbourhood="Fruitvale")

    for who in ("alice", "bob", "admin"):
        r = await call(who, "match_request", need_id=need_id)
        assert r.json()["success"] is True and r.json()["data"]["matches"], who
        assert address not in r.text, who
        report = await call(who, "aid_report")
        assert report.json()["data"]["total_needs"] == 1 and address not in report.text, who


async def test_matching_compares_areas_never_addresses(run):
    """An offer posted at a guessed address must match exactly as one posted anywhere else, or a member could confirm
    the guess."""
    call = aid(run)
    address = street()
    need_id = await post_need(call, "alice", address, category="food")
    at_address = (await call("mallory", "offer_post", categories=["food"],
                             location=address)).json()["data"]["offer_id"]
    elsewhere = (await call("mallory", "offer_post", categories=["food"],
                            location="1 Nowhere Rd")).json()["data"]["offer_id"]
    r = await call("mallory", "match_request", need_id=need_id)
    assert {m["offer_id"] for m in r.json()["data"]["matches"]} == {at_address, elsewhere}

    # With areas, the areas decide: same area matches, another area does not, whatever the address
    need2 = await post_need(call, "alice", address, category="legal", postcode="94601-2222")
    same = (await call("bob", "offer_post", categories=["legal"], location="2 Far Rd",
                       zip_code="94601")).json()["data"]["offer_id"]
    other = (await call("bob", "offer_post", categories=["legal"], location=address,
                        neighbourhood="Eastlake")).json()["data"]["offer_id"]
    r = await call("bob", "match_request", need_id=need2)
    assert {m["offer_id"] for m in r.json()["data"]["matches"]} == {same}
    assert other not in r.text and address not in r.text


def mapper(run) -> Org:
    return Org(run, "community_asset_mapper")


async def add_asset(am, owner: str, name: str, address: str, **area) -> str:
    r = await am(owner, "asset_add", asset_type="equipment", name=name, description="tools",
                 address=address, categories=["workshop"], **area)
    assert r.json()["success"] is True
    return r.json()["data"]["asset_id"]


async def views_of(am, viewer: str, query: str) -> tuple[list, dict[str, dict]]:
    """Every response a member gets about the org's assets (a search, the list map and the GeoJSON map), and the geo
    each one gives per asset id: {"search": {id: geo}, ...}."""
    found = await am(viewer, "asset_search", query=query)
    listed = await am(viewer, "asset_map", format="list")
    geojson = await am(viewer, "asset_map", format="geojson")
    geo = {
        "search": {v["id"]: v["geo"] for v in found.json()["data"]["assets"]},
        "list": {v["id"]: v["geo"] for v in listed.json()["data"]["assets"]},
        "geojson": {f["properties"]["id"]: dict(zip(("lng", "lat"), f["geometry"]["coordinates"], strict=True))
                    for f in geojson.json()["data"]["geojson"]["features"]},
    }
    return [found, listed, geojson], geo


async def test_an_assets_address_reaches_only_its_owner(run):
    am = mapper(run)
    address, name = street(), f"Spare room {uuid.uuid4().hex[:6]}"
    r = await am("sam", "asset_add", asset_type="space", name=name, description="a room",
                 address=address, neighbourhood="Fruitvale", categories=["housing"])
    added = r.json()["data"]
    assert added["geo_location"]                                           # the owner's own reply, in full

    for other in ("rita", "admin"):                      # another member of the org, and an admin of it
        responses, geo = await views_of(am, other, name)
        for r in responses:
            assert address not in r.text, other
        for r in responses[:2]:                          # the search and the list map
            [view] = [v for v in r.json()["data"]["assets"] if v["id"] == added["asset_id"]]
            assert "address" not in view, other
            assert (view.get("area"), view["geo"]) == ("Fruitvale", lp.area_point("Fruitvale")), other
        assert geo["geojson"][added["asset_id"]] == lp.area_point("Fruitvale"), other

    own = {"lat": added["geo_location"]["lat"], "lng": added["geo_location"]["lng"]}
    responses, geo = await views_of(am, "sam", name)
    assert address in responses[0].json()["content"]                       # the search text names it to her
    for r in responses[:2]:
        views = [v for v in r.json()["data"]["assets"] if v["id"] == added["asset_id"]]
        assert [(v.get("address"), v["geo"], v.get("area")) for v in views] == [(address, own, "Fruitvale")]
    assert geo["geojson"][added["asset_id"]] == own
    assert added.get("area") == "Fruitvale"


async def test_a_text_search_never_matches_an_address(run):
    am = mapper(run)
    address = street()
    asset_id = await add_asset(am, "sam", f"Drill {uuid.uuid4().hex[:6]}", address, neighbourhood="Fruitvale")
    for who in ("rita", "admin", "sam"):                 # not even its owner: the search has no address oracle
        r = await am(who, "asset_search", query=address.split()[1])
        assert r.json()["data"]["assets"] == [], who
    for who in ("rita", "sam"):                          # the area is searchable
        r = await am(who, "asset_search", query="fruitvale")
        assert [v["id"] for v in r.json()["data"]["assets"]] == [asset_id], who


async def test_the_map_summary_and_the_gap_report_name_no_address(run):
    am = mapper(run)
    address = street()
    await add_asset(am, "sam", f"Saw {uuid.uuid4().hex[:6]}", address, neighbourhood="Fruitvale")
    for who in ("sam", "rita"):
        summary = await am(who, "asset_map")
        gaps = await am(who, "gap_analysis", area="Fruitvale")
        assert summary.json()["data"]["total_assets"] == 1, who
        for r in (summary, gaps):
            assert r.json()["success"] is True and address not in r.text, who


async def test_a_non_owner_gets_one_point_per_area_whatever_the_address(run):
    """Round 4 of the October branch rounded each asset's own geocoded point, which the simulated geocoder derives from
    a hash of the address, so the rounded point still carried part of it. A non-owner gets the area's point: identical
    for two addresses in one area, the same for an asset with no address at all, different only between areas, and
    none without an area."""
    am = mapper(run)
    tag = uuid.uuid4().hex[:8]
    one_area = [await add_asset(am, "sam", f"Ladder {tag} a", street(), neighbourhood="Fruitvale"),
                await add_asset(am, "tia", f"Ladder {tag} b", street("Ave"), neighbourhood="fruitvale"),  # by case
                await add_asset(am, "uma", f"Ladder {tag} c", "", neighbourhood="Fruitvale")]
    eastlake = await add_asset(am, "vic", f"Ladder {tag} d", street(), neighbourhood="Eastlake")
    no_area = await add_asset(am, "wes", f"Ladder {tag} e", street())
    point = lp.area_point("Fruitvale")

    _responses, geo = await views_of(am, "rita", tag)
    for where in ("search", "list", "geojson"):
        assert [geo[where][i] for i in one_area] == [point] * 3, where
        assert geo[where][eastlake] == lp.area_point("Eastlake") != point, where
    assert geo["search"][no_area] is None and geo["list"][no_area] is None
    assert no_area not in geo["geojson"]                 # no area: not on a non-owner's map at all


# Fixed addresses, so the probe below is deterministic: a chance equality between a guess's rounded point and a number
# in the views would fail every run, never one run in a million
PROBED = ("4417 Probe Lane", "18 Quarry Rd, Apt 3", "702 Larkspur Ct")


def numbers_in(value) -> set[float]:
    """Every number in a parsed JSON value."""
    if isinstance(value, bool):
        return set()
    if isinstance(value, int | float):
        return {float(value)}
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return set().union(*(numbers_in(v) for v in items)) if items else set()


async def test_no_function_of_an_address_reaches_a_non_owner(run):
    """The hash-confirmation probe: a member who guesses an address and hashes it, or geocodes it as the chip does and
    rounds the point to any precision, matches nothing in what a non-owner sees. The owner still sees her own record in
    full."""
    am = mapper(run)
    tag = uuid.uuid4().hex[:8]
    owners = {}
    for n, address in enumerate(PROBED):
        owners[await add_asset(am, f"owner{n}", f"Bench {tag} {n}", address,
                               neighbourhood="Fruitvale")] = (f"owner{n}", address)
    responses, _geo = await views_of(am, "rita", tag)
    seen = set().union(*(numbers_in(r.json()) for r in responses))
    texts = [r.text for r in responses]

    geocoder = CommunityAssetMapperChip()
    for asset_id, (owner, address) in owners.items():
        exact = await geocoder._geocode_address(address)
        guesses = {round(c, places) for c in (exact.latitude, exact.longitude) for places in range(1, 8)}
        assert not guesses & seen, (address, guesses & seen)
        digests = [h(address.encode()).hexdigest() for h in (hashlib.md5, hashlib.sha1, hashlib.sha256)]
        for text in texts:
            assert address not in text
            for digest in digests:
                assert digest[:8] not in text, (address, digest[:8])

        # The owner sees her own: the address and the point it was geocoded to
        own_views, own_geo = await views_of(am, owner, tag)
        own = [(v.get("address"), v["geo"]) for v in own_views[0].json()["data"]["assets"] if v["id"] == asset_id]
        assert own == [(address, {"lat": exact.latitude, "lng": exact.longitude})]
        assert own_geo["geojson"][asset_id] == {"lat": exact.latitude, "lng": exact.longitude}


async def consensus_call(org: Org, who: str, method: str, path: str) -> httpx.Response:
    """A consensus route as one of the org's keys (made on first use, like Org's own calls)."""
    from kintsugi.main import app

    if who not in org._keys:
        org._keys[who] = mint("admin" if who == "admin" else "member", org.name, who)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=org._keys[who]) as c:
        r = await (c.post(path, json={"rationale": "ok"}) if method == "post" else c.get(path))
    assert r.status_code == 200, r.text
    return r


@pytest.mark.parametrize("output_format", ["list", "geojson"])
async def test_a_published_asset_map_is_the_public_view_even_of_the_requesters_own_assets(run, output_format):
    """Batch 8's verifier (HIGH): the approved run of asset_map share_publicly replays as the requester, so it built the
    owner view, and the approving admin's reply and the stored item carried the requester's street address and the
    point geocoded from it. Asking to publish an area map is not consent to publishing a home address: the published
    map is the coarse view of every asset, the requester's own included, for the admin, another member and the owner."""
    am = mapper(run)
    address, name = street(), f"Tool shed {uuid.uuid4().hex[:6]}"
    r = await am("sam", "asset_add", asset_type="equipment", name=name, description="tools",
                 address=address, neighbourhood="Fruitvale", categories=["workshop"])
    added = r.json()["data"]
    exact = {"lat": added["geo_location"]["lat"], "lng": added["geo_location"]["lng"]}
    assert exact != lp.area_point("Fruitvale")                   # else the point check below could not tell them apart

    held = await am("sam", "asset_map", share_publicly=True, format=output_format)
    assert held.json()["requires_consensus"] is True
    item_id = held.json()["data"]["consent_id"]

    approved = await consensus_call(am, "admin", "post", f"/api/v1/consensus/{item_id}/approve")
    result = approved.json()["result"]
    assert result["success"] is True, result
    reads = [approved] + [await consensus_call(am, who, "get", f"/api/v1/consensus/{item_id}")
                          for who in ("admin", "rita", "sam")]
    for r in reads:
        assert address not in r.text
        assert address.split()[1] not in r.text                  # not even the sentinel street name
    admin_get, rita_get, sam_get = (r.json() for r in reads[1:])
    assert rita_get["result"] is None                            # another member sees no result at all
    results = [approved.json()["result"], approved.json()["item"]["result"], admin_get["result"], sam_get["result"]]
    for data in (res["data"] for res in results):                # the admin's reply and reads, and the owner's
        if output_format == "list":
            [view] = [v for v in data["assets"] if v["id"] == added["asset_id"]]
            assert "address" not in view
            assert (view.get("area"), view["geo"]) == ("Fruitvale", lp.area_point("Fruitvale"))
        else:
            [feature] = [f for f in data["geojson"]["features"] if f["properties"]["id"] == added["asset_id"]]
            point = lp.area_point("Fruitvale")
            assert feature["geometry"]["coordinates"] == [point["lng"], point["lat"]]
            assert feature["geometry"]["coordinates"] != [exact["lng"], exact["lat"]]
