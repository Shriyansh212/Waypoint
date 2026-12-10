"""Group trips, the pure parts: tokens, merging, dealbreakers, fairness, ballots, tallies."""

from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.models.group import Ballot, Member, MemberProfile, Option
from app.planning.models import DayPlan, Stop
from app.services import group_token
from app.services.group_filter import filter_candidates, interests_of, violates
from app.services.group_merge import build_ballots, fairness, merge_profiles, winner_of
from app.services.group_token import BadToken, Claims
from tests.support.graph_fakes import PLACES, place

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def member(n: int, name: str, **profile) -> Member:
    return Member(
        id=f"m{n}",
        name=name,
        joined_at=NOW,
        profile=MemberProfile(**profile) if profile else None,
    )


# ---- tokens -----------------------------------------------------------------------------


def test_a_token_round_trips_and_carries_its_claims():
    token = group_token.issue("s3cret", Claims("member", "g1", "m2"))
    assert group_token.verify("s3cret", token) == Claims("member", "g1", "m2", None)


def test_a_forged_edited_or_foreign_token_is_refused():
    token = group_token.issue("s3cret", Claims("member", "g1", "m2"))
    payload, signature = token.split(".")
    forged = group_token.issue("other", Claims("organiser", "g1", "m1"))
    for bad in (
        token + "x",  # signature changed
        f"{forged.split('.')[0]}.{signature}",  # another payload, this signature
        forged,  # signed with another secret
        "nonsense",
        "a.b.c",
        "",
    ):
        with pytest.raises(BadToken):
            group_token.verify("s3cret", bad)


def test_an_expired_token_is_refused():
    token = group_token.issue("s", Claims("invite", "g", nonce="n"), ttl_s=60, now=1000)
    assert group_token.verify("s", token, now=1059).nonce == "n"
    with pytest.raises(BadToken, match="expired"):
        group_token.verify("s", token, now=1061)


# ---- profiles ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"interests": {"skydiving": 3}},
        {"interests": {"food": 6}},
        {"interests": {"food": 0}},
        {"budget_min": 200, "budget_max": 100},
        {"budget_max": 0},
    ],
)
def test_profiles_are_validated(bad):
    with pytest.raises(ValidationError):
        MemberProfile(**bad)


def test_profile_lists_are_tidied():
    p = MemberProfile(must_dos=["  Amber   Fort ", "amber fort", ""], dealbreakers=["Zoo", "zoo"])
    assert p.must_dos == ["Amber Fort"] and p.dealbreakers == ["Zoo"]


# ---- merging ----------------------------------------------------------------------------


def test_nobody_submitted_means_nothing_to_merge():
    assert merge_profiles([member(1, "Asha"), member(2, "Ben")]) is None


def test_the_merged_profile_follows_the_rules():
    asha = member(
        1,
        "Asha",
        budget_max=150,
        interests={"history": 5, "food": 1},
        must_dos=["Amber Fort"],
        dealbreakers=["nightlife"],
    )
    ben = member(
        2,
        "Ben",
        budget_min=20,
        budget_max=60,
        interests={"food": 5, "history": 2, "nightlife": 5},
        must_dos=["amber fort", "Chokhi Dhani"],
    )
    cara = member(3, "Cara", interests={"nature": 3})  # no budget given
    late = member(4, "Dev")  # has not submitted
    merged = merge_profiles([asha, ben, cara, late])
    assert merged is not None
    assert merged.budget_per_person == 60  # the lowest maximum
    # weights are summed; nightlife is gone because Asha refuses it
    assert list(merged.interest_weights) == ["history", "food", "nature"]  # by total weight
    assert merged.interest_weights["history"] == 7 and merged.interest_weights["food"] == 6
    assert "nightlife" not in merged.interest_weights
    assert merged.dealbreakers == ["nightlife"]
    # one must-do with two owners, one with one; the same name in another case is the same ask
    by_name = {m.name: m.members for m in merged.must_dos}
    assert by_name == {"Amber Fort": ["m1", "m2"], "Chokhi Dhani": ["m2"]}
    assert [m.id for m in merged.members] == ["m1", "m2", "m3"]  # only those who submitted


def test_no_budget_from_anyone_means_no_budget():
    merged = merge_profiles([member(1, "A", interests={"food": 1})])
    assert merged and merged.budget_per_person is None


def test_the_merged_interest_list_is_capped():
    every = {i: 1 for i in ("history", "museums", "art", "food", "markets", "shopping", "nature")}
    merged = merge_profiles([member(1, "A", interests=every)])
    assert merged and len(merged.interest_weights) == 5


# ---- dealbreakers -----------------------------------------------------------------------


def test_dealbreakers_match_interests_category_words_and_names():
    bar = place(20, "Blue Lounge", "catering.bar")
    zoo = place(21, "Jaipur Zoo", "tourism.attraction")
    cafe = place(22, "Tapri", "catering.cafe")
    fort = place(23, "Nahargarh Fort", "tourism.sights")
    assert violates(bar, ["nightlife"])  # an interest the place belongs to
    assert violates(cafe, ["cafe"])  # a category word
    assert violates(zoo, ["zoo"])  # a word in the name
    assert not violates(fort, ["zoo", "cafe", "nightlife"])
    assert not violates(place(24, "Zooey Gardens", "leisure.park"), ["zoo"])  # whole words only
    assert interests_of(["catering.bar"]) == {"nightlife"}


def test_filtering_removes_places_from_the_list_and_from_every_interest():
    places, by_interest, removed = filter_candidates(
        PLACES, {"food": ["geoapify:7", "geoapify:9"], "history": ["geoapify:1"]}, ["cafe"]
    )
    assert removed == ["geoapify:9"]
    assert "geoapify:9" not in {p.id for p in places}
    assert by_interest == {"food": ["geoapify:7"], "history": ["geoapify:1"]}
    assert filter_candidates(PLACES, {}, [])[2] == []


# ---- fairness ---------------------------------------------------------------------------


def stop(pid: str, hour: int) -> Stop:
    t = time(hour)
    return Stop(place_id=pid, arrive=t, start=t, depart=time(hour + 1), travel_min_from_previous=5)


def day(*stops: Stop) -> DayPlan:
    return DayPlan(
        date=date(2026, 12, 7),
        hotel_id="h",
        hotel_depart=time(9),
        hotel_return=time(18),
        stops=list(stops),
        travel_min=10,
    )


def test_fairness_counts_the_share_of_interests_and_must_dos_in_the_plan():
    asha = member(1, "Asha", interests={"history": 4, "nightlife": 1}, must_dos=["Amber Fort"])
    ben = member(2, "Ben", interests={"food": 5}, must_dos=["Chokhi Dhani", "Hawa Mahal"])
    cara = member(3, "Cara")  # has not submitted: no row
    by_id = {p.id: p for p in PLACES}
    days = [day(stop("geoapify:2", 9), stop("geoapify:7", 12))]  # Amber Fort, Laxmi (a restaurant)
    shortlist = [
        SimpleNamespace(place_id="geoapify:2", serves=["m1"]),
        SimpleNamespace(place_id="geoapify:7", serves=["m2"]),
        SimpleNamespace(place_id="geoapify:1", serves=["m1"]),  # not scheduled: not counted
    ]
    rows = fairness([asha, ben, cara], days, list(by_id.values()), shortlist)
    a, b = rows
    assert (a.member_id, b.member_id) == ("m1", "m2")
    assert a.interest_pct == 80  # history 4 of 4+1; nightlife has no stop
    assert a.must_do_pct == 100 and a.must_dos[0].place == "Amber Fort"
    assert a.stops_serving == 1
    assert b.interest_pct == 100
    assert b.must_do_pct == 0 and [m.covered for m in b.must_dos] == [False, False]
    assert {(i.interest, i.stops) for i in a.interests} == {("history", 1), ("nightlife", 0)}


def test_a_member_with_nothing_to_cover_gets_no_percentage():
    row = fairness([member(1, "A", budget_max=50)], [day(stop("geoapify:2", 9))], PLACES, [])[0]
    assert row.interest_pct is None and row.must_do_pct is None


# ---- ballots and votes ------------------------------------------------------------------


def three() -> list[Member]:
    return [
        member(1, "Asha", interests={"history": 5}),
        member(2, "Ben", interests={"food": 5}),
        member(3, "Cara", interests={"markets": 4, "museums": 2}),
    ]


def test_ballots_offer_alternatives_for_stops_that_leave_members_out():
    people = three()
    group = merge_profiles(people)
    assert group
    market = place(30, "Johari Bazaar", "commercial.marketplace")
    museum = place(31, "Planetarium", "entertainment.museum")
    nothing = place(32, "Car Park", "parking")  # suits nobody: never offered
    days = [day(stop("geoapify:2", 9), stop("geoapify:7", 12))]
    shortlist = [
        SimpleNamespace(
            place_id="geoapify:2",
            name="Amber Fort",
            serves=["m1"],
            must_do=True,
            priority=5,
            duration_min=90,
        ),
        SimpleNamespace(
            place_id="geoapify:7",
            name="Laxmi",
            serves=["m2"],
            must_do=False,
            priority=2,
            duration_min=60,
        ),
    ]
    ballots = build_ballots(days, shortlist, [market, museum, nothing], group)
    assert len(ballots) == 1  # the must-do is never contested
    b = ballots[0]
    assert (b.day, b.position, b.start, b.duration_min) == (1, 2, "12:00", 60)
    assert [o.place_id for o in b.options][0] == "geoapify:7" and b.options[0].current
    assert {o.place_id for o in b.options[1:]} == {"geoapify:30", "geoapify:31"}
    assert 2 <= len(b.options) <= 3
    assert all(o.serves == ["m3"] for o in b.options[1:])


def test_no_ballots_for_a_single_member_or_when_everyone_is_served():
    solo = merge_profiles([member(1, "A", interests={"food": 1})])
    assert solo
    days = [day(stop("geoapify:7", 12))]
    entry = SimpleNamespace(
        place_id="geoapify:7", name="L", serves=["m1"], must_do=False, priority=2, duration_min=60
    )
    assert build_ballots(days, [entry], PLACES, solo) == []
    both = merge_profiles(
        [member(1, "A", interests={"food": 1}), member(2, "B", interests={"food": 2})]
    )
    assert both
    entry.serves = ["m1", "m2"]
    assert build_ballots(days, [entry], PLACES, both) == []


def ballot(votes: dict[str, str]) -> Ballot:
    return Ballot(
        id="b1",
        day=1,
        position=1,
        start="10:00",
        duration_min=60,
        options=[
            Option(place_id="cur", name="Current", serves=["m1"], current=True),
            Option(place_id="a", name="A", serves=["m2"]),
            Option(place_id="b", name="B", serves=["m3"]),
        ],
        votes=votes,
    )


def test_the_most_votes_win_and_a_tie_keeps_the_current_stop():
    assert winner_of(ballot({"m1": "a", "m2": "a", "m3": "b"}), ["m1", "m2", "m3"]) == "a"
    assert winner_of(ballot({"m1": "cur", "m2": "a"}), ["m1", "m2"]) == "cur"  # tie
    assert winner_of(ballot({"m1": "b", "m2": "a"}), ["m1", "m2"]) == "a"  # tie, no current: first
    assert winner_of(ballot({}), ["m1"]) == "cur"  # nobody voted: the plan stays


def test_votes_from_people_who_do_not_count_are_ignored():
    votes = {"m1": "a", "m9": "b", "m8": "b"}
    assert winner_of(ballot(votes), ["m1", "m2"]) == "a"
    assert winner_of(ballot({"m1": "nowhere"}), ["m1"]) == "cur"
