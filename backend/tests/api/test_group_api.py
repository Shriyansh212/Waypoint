"""Group trips: invite, profiles, merged planning, fairness, voting, live events.
In memory with a fake LLM and fake tools: nothing here touches the network or a real model."""

import asyncio
import re
from datetime import UTC, datetime

import pytest

from app.graph import GraphDeps
from app.graph.schemas import PickDraft, PickItem
from app.main import app
from app.models.group import MAX_MEMBERS
from app.services.group_token import Claims, issue
from app.services.groups import GroupService
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import cache, trips
from app.store import groups as group_store
from tests.api.test_trips_api import client, parse_sse
from tests.support.graph_fakes import (
    PLACES,
    WEEK,
    FakeLLM,
    brief,
    candidate_set,
    haversine_matrix,
    make_tools,
    place,
    writer,
)

SECRET = "test-secret"
BAZAAR = place(11, "Johari Bazaar", "commercial.marketplace", WEEK)
PLANETARIUM = place(12, "Planetarium", "entertainment.museum", WEEK)

# who each stop is picked for (the fake picker's answer)
SERVES = {
    "City Palace": ["m1"],
    "Amber Fort": ["m1"],
    "Hawa Mahal": ["m1"],
    "Jantar Mantar": ["m1", "m3"],
    "Nahargarh Fort": ["m1"],
    "Albert Hall Museum": ["m3"],
    "Laxmi Misthan Bhandar": ["m2"],
    "Chokhi Dhani": ["m2"],
}

ASHA = {
    "budget_max": 150,
    "interests": {"history": 5, "food": 1},
    "must_dos": ["Amber Fort"],
    "dealbreakers": ["cafe"],
}
BEN = {
    "budget_min": 20,
    "budget_max": 80,
    "interests": {"food": 5, "history": 1},
    "must_dos": ["Chokhi Dhani"],
}
CARA = {"interests": {"markets": 4, "museums": 3, "history": 1}}
TABLE = r"^(p\d\d) \| (.+?) \|"


def group_pick(prompt: str) -> PickDraft:
    table = {name: pid for pid, name in re.findall(TABLE, prompt, re.M)}
    return PickDraft(
        picks=[
            PickItem(
                id=table[name], duration_min=60, priority=3, est_cost=5, reason=name, serves=who
            )
            for name, who in SERVES.items()
            if name in table
        ]
    )


class Rig:
    def __init__(self):
        self.llms: list[FakeLLM] = []
        self.pick = group_pick
        self.crash = False


@pytest.fixture
def rig(fake_db, settings, run_async):
    rig = Rig()

    async def find_candidates(city, interests):
        base = candidate_set()
        return base.model_copy(
            update={
                "places": [*PLACES, BAZAAR, PLANETARIUM],
                "by_interest": {
                    **base.by_interest,
                    "markets": [BAZAAR.id],
                    "museums": [PLANETARIUM.id],
                },
            }
        )

    def factory(trip_id, emit, on_usage):
        if rig.crash:
            raise RuntimeError("boom")
        llm = FakeLLM(BriefDraft=brief, PickDraft=lambda p: rig.pick(p), WriterDraft=writer)
        rig.llms.append(llm)
        tools = make_tools(find_candidates=find_candidates)[0]
        return GraphDeps(llm=llm, tools=tools, emit=emit, schedule_time_limit_s=1)

    async def matrix(points):
        return haversine_matrix(points)

    app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
    app.state.sse_poll_seconds = 0.01
    runner = TripRunner(fake_db, settings, factory)
    editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1, matrix_fn=matrix)
    app.state.trip_runner, app.state.trip_editor = runner, editor
    app.state.groups = GroupService(fake_db, SECRET, runner, editor, app.state.tasks)
    run_async(cache.upsert_places(fake_db, [BAZAAR, PLANETARIUM]))
    return rig


NEW = {
    "name": "Asha",
    "destination": "Jaipur",
    "start_date": "2026-12-07",
    "end_date": "2026-12-08",
}


async def call(method: str, path: str, token: str | None = None, **kw):
    params = {"token": token} if token else {}
    async with client() as http:
        return await http.request(method, path, params=params, **kw)


async def create(**overrides):
    response = await call("POST", "/api/groups", json={**NEW, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


async def join(invite: str, name: str):
    response = await call("POST", "/api/groups/join", json={"token": invite, "name": name})
    assert response.status_code == 200, response.text
    return response.json()["member_token"]


async def submit(group_id: str, token: str, profile: dict):
    response = await call("POST", f"/api/groups/{group_id}/profile", token, json=profile)
    assert response.status_code == 200, response.text
    return response.json()


async def view(group_id: str, token: str) -> dict:
    return (await call("GET", f"/api/groups/{group_id}", token)).json()


async def vote(gid: str, token: str, ballot: dict, place_id: str):
    return await call(
        "POST", f"/api/groups/{gid}/ballots/{ballot['id']}/vote", token, json={"place_id": place_id}
    )


async def three_people():
    """A group of Asha (organiser), Ben and Cara who have all submitted. -> (id, tokens)"""
    made = await create()
    gid = made["id"]
    tokens = {
        "asha": made["organiser_token"],
        "ben": await join(made["invite_token"], "Ben"),
        "cara": await join(made["invite_token"], "Cara"),
    }
    await submit(gid, tokens["asha"], ASHA)
    await submit(gid, tokens["ben"], BEN)
    await submit(gid, tokens["cara"], CARA)
    return gid, tokens


async def planned_group():
    gid, tokens = await three_people()
    response = await call("POST", f"/api/groups/{gid}/plan", tokens["asha"])
    assert response.status_code == 202, response.text
    await asyncio.gather(*app.state.tasks)
    return gid, tokens, response.json()["trip_id"]


async def trip(trip_id: str) -> dict:
    async with client() as http:
        return (await http.get(f"/api/trips/{trip_id}")).json()


def stop_ids(doc: dict) -> list[str]:
    return [s["place_id"] for d in doc["result"]["days"] for s in d["stops"]]


def alternative(ballot: dict) -> dict:
    return next(o for o in ballot["options"] if not o["current"])


def current(ballot: dict) -> dict:
    return next(o for o in ballot["options"] if o["current"])


# ---- invite, tokens and profiles ------------------------------------------------------------


def test_the_organiser_shares_an_invite_and_members_join_without_accounts(rig, run_async):
    async def go():
        made = await create()
        gid = made["id"]
        mine = await view(gid, made["organiser_token"])
        member_token = await join(made["invite_token"], "  Ben  ")
        theirs = await view(gid, member_token)
        return made, mine, theirs, member_token

    made, mine, theirs, member_token = run_async(go())
    assert mine["status"] == "collecting" and mine["you"]["role"] == "organiser"
    assert mine["invite_token"]
    assert [m["name"] for m in theirs["members"]] == ["Asha", "Ben"]
    assert theirs["you"] == {
        "id": "m2",
        "name": "Ben",
        "role": "member",
        "submitted": False,
        "you": True,
    }
    assert theirs["invite_token"] is None  # only the organiser can hand out the link
    assert member_token != made["organiser_token"]


def test_tokens_cannot_be_forged_swapped_or_used_across_groups(rig, run_async):
    async def go():
        a, b = await create(), await create(name="Zed")
        out = {}
        forged = issue("not-the-secret", Claims("organiser", a["id"], "m1"))
        out["forged"] = await call("GET", f"/api/groups/{a['id']}", forged)
        out["other_group"] = await call("GET", f"/api/groups/{a['id']}", b["organiser_token"])
        out["invite_as_member"] = await call("GET", f"/api/groups/{a['id']}", a["invite_token"])
        out["no_token"] = await call("GET", f"/api/groups/{a['id']}")
        out["unknown"] = await call("GET", "/api/groups/nope", a["organiser_token"])
        member = issue(SECRET, Claims("member", a["id"], "m1"))  # m1 is the organiser's seat
        out["wrong_kind"] = await call("GET", f"/api/groups/{a['id']}", member)
        out["bad_invite"] = await call("POST", "/api/groups/join", json={"token": "x", "name": "Q"})
        out["member_as_invite"] = await call(
            "POST", "/api/groups/join", json={"token": a["organiser_token"], "name": "Q"}
        )
        out["blank"] = await call(
            "POST", "/api/groups/join", json={"token": a["invite_token"], "name": "  "}
        )
        return out

    out = run_async(go())
    assert out["forged"].status_code == 403 and out["other_group"].status_code == 403
    assert out["invite_as_member"].status_code == 403 and out["wrong_kind"].status_code == 403
    assert out["no_token"].status_code == 422 and out["unknown"].status_code == 403
    assert out["bad_invite"].status_code == 403 and out["member_as_invite"].status_code == 403
    assert out["blank"].status_code == 422


def test_an_expired_invite_does_not_work(rig, run_async):
    async def go():
        made = await create()
        old = issue(SECRET, Claims("invite", made["id"], nonce="x"), ttl_s=10, now=1)
        return await call("POST", "/api/groups/join", json={"token": old, "name": "Late"})

    assert run_async(go()).status_code == 403


def test_rotating_the_invite_revokes_the_old_link(rig, run_async):
    async def go():
        made = await create()
        gid = made["id"]
        member = await join(made["invite_token"], "Ben")
        denied = await call("POST", f"/api/groups/{gid}/invite/rotate", member)
        rotated = await call("POST", f"/api/groups/{gid}/invite/rotate", made["organiser_token"])
        old = await call(
            "POST", "/api/groups/join", json={"token": made["invite_token"], "name": "Cy"}
        )
        fresh = rotated.json()["invite_token"]
        new = await call("POST", "/api/groups/join", json={"token": fresh, "name": "Cy"})
        return denied, old, new

    denied, old, new = run_async(go())
    assert denied.status_code == 403 and old.status_code == 403 and new.status_code == 200


def test_a_group_holds_a_limited_number_of_people_and_simultaneous_joins_all_land(rig, run_async):
    async def go():
        made = await create()
        joins = (
            call("POST", "/api/groups/join", json={"token": made["invite_token"], "name": f"P{i}"})
            for i in range(MAX_MEMBERS - 1)
        )
        results = await asyncio.gather(*joins)
        extra = await call(
            "POST", "/api/groups/join", json={"token": made["invite_token"], "name": "Over"}
        )
        return await view(made["id"], made["organiser_token"]), results, extra

    seen, results, extra = run_async(go())
    assert all(r.status_code == 200 for r in results)
    assert sorted(m["id"] for m in seen["members"]) == sorted(
        f"m{i}" for i in range(1, MAX_MEMBERS + 1)
    )
    assert extra.status_code == 409


def test_submitting_a_profile_marks_the_member_and_stays_private(rig, run_async):
    async def go():
        made = await create()
        gid = made["id"]
        ben = await join(made["invite_token"], "Ben")
        bad = await call(
            "POST", f"/api/groups/{gid}/profile", ben, json={"interests": {"skydiving": 3}}
        )
        await submit(gid, ben, BEN)
        return await view(gid, made["organiser_token"]), await view(gid, ben), bad

    organiser_sees, ben_sees, bad = run_async(go())
    assert bad.status_code == 422
    assert [(m["name"], m["submitted"]) for m in organiser_sees["members"]] == [
        ("Asha", False),
        ("Ben", True),
    ]
    assert organiser_sees["your_profile"] is None  # you only ever see your own
    assert ben_sees["your_profile"]["budget_max"] == 80
    assert organiser_sees["merged"]["budget_per_person"] == 80


# ---- planning with the merged profile -------------------------------------------------------


def test_only_the_organiser_plans_and_someone_must_have_submitted(rig, run_async):
    async def go():
        made = await create()
        gid = made["id"]
        ben = await join(made["invite_token"], "Ben")
        none = await call("POST", f"/api/groups/{gid}/plan", made["organiser_token"])
        await submit(gid, ben, BEN)
        member = await call("POST", f"/api/groups/{gid}/plan", ben)
        return none, member

    none, member = run_async(go())
    assert none.status_code == 409 and member.status_code == 403
    assert not app.state.tasks and not app.state.db["trips"].docs


def test_the_trip_is_planned_from_the_merged_profile(rig, run_async):
    async def go():
        gid, tokens, trip_id = await planned_group()
        return await view(gid, tokens["ben"]), await trip(trip_id), trip_id

    seen, doc, trip_id = run_async(go())
    req = doc["request"]
    assert req["budget"] == 240 and req["travellers"] == 3  # lowest maximum (80) x 3 people
    assert req["interests"] == ["history", "food", "markets", "museums"]
    assert req["must_do"] == ["Amber Fort", "Chokhi Dhani"]
    assert req["group"]["dealbreakers"] == ["cafe"]
    assert seen["status"] == "planned" and seen["trip_id"] == trip_id
    assert app.state.db["trips"].docs[trip_id]["group_id"] == seen["id"]
    names = {p["name"] for p in doc["result"]["places"]}
    assert {"Amber Fort", "Chokhi Dhani"} <= names  # both members' must-dos are in the plan


def test_the_picker_sees_the_merged_profile_and_never_a_dealbreaker(rig, run_async):
    run_async(planned_group())
    prompt = rig.llms[0].prompts("PickDraft")[0]
    assert "GROUP TRIP for 3 people" in prompt
    assert "m1 (Asha): history 5, food 1" in prompt and "m3 (Cara): markets 4" in prompt
    assert "Who asked for each must-do: Amber Fort (m1)" in prompt
    assert "Chokhi Dhani (m2)" in prompt
    assert "Dealbreakers" in prompt and "cafe" in prompt
    assert "Tapri Central" not in prompt  # a cafe: filtered out before the model sees it
    assert "Johari Bazaar" in prompt  # Cara's interest made it into the candidates
    assert len(rig.llms) == 1


def test_picker_serves_are_checked(rig, run_async):
    def messy(prompt: str) -> PickDraft:
        table = {name: pid for pid, name in re.findall(TABLE, prompt, re.M)}
        picks = [
            PickItem(
                id=table[n], duration_min=60, priority=3, reason="x", serves=["m2", "m9", "m2"]
            )
            for n in ("City Palace", "Hawa Mahal")
        ]
        picks.append(  # names nobody
            PickItem(id=table["Jantar Mantar"], duration_min=60, priority=3, reason="x")
        )
        return PickDraft(picks=picks)

    rig.pick = messy

    async def go():
        _, _, trip_id = await planned_group()
        return await trip(trip_id)

    doc = run_async(go())
    serves = {e["name"]: e["serves"] for e in doc["result"]["shortlist"]}
    assert serves["City Palace"] == ["m2"]  # the made-up m9 and the repeat are gone
    assert serves["Jantar Mantar"] == ["m1", "m2", "m3"]  # all like history: filled in by code
    # a must-do the model left out is added back, for whoever asked
    assert serves["Amber Fort"] == ["m1"] and serves["Chokhi Dhani"] == ["m2"]
    events = app.state.db["trips"].docs[doc["id"]]["events"]
    assert any("by interest" in e["message"] for e in events)


def test_a_dealbreaker_beats_another_members_must_do(rig, run_async):
    async def go():
        made = await create()
        gid = made["id"]
        cara = await join(made["invite_token"], "Cara")
        organiser = made["organiser_token"]
        await submit(gid, organiser, {"interests": {"history": 3}, "must_dos": ["Amber Fort"]})
        await submit(gid, cara, {"interests": {"history": 3}, "dealbreakers": ["fort"]})
        response = await call("POST", f"/api/groups/{gid}/plan", organiser)
        await asyncio.gather(*app.state.tasks)
        return await trip(response.json()["trip_id"])

    doc = run_async(go())
    assert "Amber Fort" in doc["result"]["unmatched_must_dos"]
    assert not any("Fort" in p["name"] for p in doc["result"]["places"])


def test_the_fairness_panel_shows_each_member_what_the_plan_covers(rig, run_async):
    async def go():
        gid, tokens, _ = await planned_group()
        return await view(gid, tokens["cara"])

    seen = run_async(go())
    rows = {r["name"]: r for r in seen["fairness"]}
    assert set(rows) == {"Asha", "Ben", "Cara"}
    asha = rows["Asha"]
    assert asha["must_do_pct"] == 100 and asha["must_dos"][0]["place"] == "Amber Fort"
    assert rows["Ben"]["must_do_pct"] == 100 and rows["Ben"]["interest_pct"] == 100
    assert rows["Cara"]["must_do_pct"] is None  # she asked for none
    # Cara's markets and museums have no stop in this plan, only her minor interest in history
    stops = {i["interest"]: i["stops"] for i in rows["Cara"]["interests"]}
    assert stops["museums"] == 0 and stops["markets"] == 0 and stops["history"] > 0
    assert rows["Cara"]["interest_pct"] == 12  # history 1 of 1 + 3 + 4
    assert rows["Asha"]["stops_serving"] == 5 and rows["Ben"]["stops_serving"] == 2


def test_a_failed_planning_run_is_reported_and_can_be_retried(rig, run_async):
    async def go():
        gid, tokens = await three_people()
        rig.crash = True
        await call("POST", f"/api/groups/{gid}/plan", tokens["asha"])
        await asyncio.gather(*app.state.tasks)
        failed = await view(gid, tokens["asha"])
        rig.crash = False
        await call("POST", f"/api/groups/{gid}/plan", tokens["asha"])
        await asyncio.gather(*app.state.tasks)
        return failed, await view(gid, tokens["asha"])

    failed, again = run_async(go())
    assert failed["status"] == "failed" and "try again" in failed["error"]
    assert again["status"] == "planned" and again["error"] is None


def test_a_group_left_planning_by_a_dead_process_is_closed_when_read(rig, run_async):
    async def go():
        gid, tokens = await three_people()

        def stuck(doc):
            doc["status"], doc["trip_id"] = "planning", "t1"

        await group_store.change(app.state.db, gid, stuck)
        await trips.create_trip(app.state.db, "t1", {}, datetime.now(UTC), group_id=gid)
        await trips.finish_trip(app.state.db, "t1", "failed", None, "died", datetime.now(UTC))
        return await view(gid, tokens["asha"])

    assert run_async(go())["status"] == "failed"


# ---- voting ---------------------------------------------------------------------------------


def test_contested_stops_come_with_two_or_three_options(rig, run_async):
    async def go():
        gid, tokens, _ = await planned_group()
        return (await view(gid, tokens["ben"]))["ballots"]

    ballots = run_async(go())
    assert 1 <= len(ballots) <= 3
    for b in ballots:
        assert 2 <= len(b["options"]) <= 3 and sum(o["current"] for o in b["options"]) == 1
        assert b["status"] == "open" and b["votes"] == {}
    picked = [o["place_id"] for b in ballots for o in b["options"] if not o["current"]]
    assert len(set(picked)) == len(picked)  # the same alternative is not offered twice
    assert set(picked) <= {BAZAAR.id, PLANETARIUM.id, "geoapify:10"}  # unscheduled places only


def test_when_everyone_has_voted_the_winner_is_scheduled_without_the_llm(rig, run_async):
    async def go():
        gid, tokens, trip_id = await planned_group()
        before = await trip(trip_id)
        ballots = (await view(gid, tokens["asha"]))["ballots"]
        first = ballots[0]
        alt, cur = alternative(first), current(first)
        for other in ballots[1:]:  # keep the plan on the other slots, so only this one changes
            for who in tokens.values():
                await vote(gid, who, other, current(other)["place_id"])
        for who in ("asha", "ben", "cara"):
            last = await vote(gid, tokens[who], first, alt["place_id"])
        after = await trip(trip_id)
        return before, after, await view(gid, tokens["ben"]), alt, cur, last

    before, after, seen, alt, cur, last = run_async(go())
    assert last.status_code == 200
    assert alt["place_id"] in stop_ids(after) and cur["place_id"] not in stop_ids(after)
    assert after["result"]["checks"]["failed"] == 0
    assert after["version_count"] >= 1  # the scheduler and validator re-ran on the saved plan
    assert len(after["usage_calls"]) == len(before["usage_calls"])  # and no LLM call was made
    ballots = {b["id"]: b for b in seen["ballots"]}
    assert ballots["b1"]["status"] == "applied" and ballots["b1"]["winner"] == alt["place_id"]
    assert all(b["status"] == "applied" for b in ballots.values())
    assert any(r["stops_serving"] for r in seen["fairness"] if r["member_id"] in alt["serves"])


def test_a_stop_that_keeps_its_place_is_pinned_at_its_time(rig, run_async):
    async def go():
        gid, tokens, trip_id = await planned_group()
        ballots = (await view(gid, tokens["asha"]))["ballots"]
        for b in ballots:
            for who in tokens.values():
                await vote(gid, who, b, current(b)["place_id"])
        return ballots, await trip(trip_id)

    ballots, after = run_async(go())
    for b in ballots:
        assert after["pins"][current(b)["place_id"]] == b["start"]
    assert {current(b)["place_id"] for b in ballots} <= set(stop_ids(after))


def test_votes_are_secret_until_a_ballot_closes_and_can_be_changed(rig, run_async):
    async def go():
        gid, tokens, _ = await planned_group()
        b = (await view(gid, tokens["asha"]))["ballots"][0]
        alt, cur = alternative(b), current(b)
        await vote(gid, tokens["ben"], b, alt["place_id"])
        await vote(gid, tokens["ben"], b, cur["place_id"])  # changed their mind
        mine = (await view(gid, tokens["ben"]))["ballots"][0]
        theirs = (await view(gid, tokens["cara"]))["ballots"][0]
        bad = await vote(gid, tokens["cara"], b, "geoapify:424242")
        missing = await vote(gid, tokens["cara"], {"id": "b99"}, "x")
        return mine, theirs, bad, missing, cur

    mine, theirs, bad, missing, cur = run_async(go())
    assert mine["votes"] == {"m2": cur["place_id"]} and mine["voted"] == ["m2"]
    assert theirs["votes"] == {} and theirs["voted"] == ["m2"]  # who voted, not what
    assert bad.status_code == 422 and missing.status_code == 404


def test_someone_who_has_not_submitted_cannot_vote(rig, run_async):
    async def go():
        gid, tokens, _ = await planned_group()
        invite = (await view(gid, tokens["asha"]))["invite_token"]
        dev = await join(invite, "Dev")
        b = (await view(gid, tokens["asha"]))["ballots"][0]
        return await vote(gid, dev, b, current(b)["place_id"])

    assert run_async(go()).status_code == 409


def test_the_organiser_can_close_voting_early_and_only_the_organiser(rig, run_async):
    async def go():
        gid, tokens, trip_id = await planned_group()
        ballots = (await view(gid, tokens["asha"]))["ballots"]
        first = ballots[0]
        alt = alternative(first)
        await vote(gid, tokens["cara"], first, alt["place_id"])
        denied = await call("POST", f"/api/groups/{gid}/votes/close", tokens["cara"])
        closed = await call("POST", f"/api/groups/{gid}/votes/close", tokens["asha"])
        again = await call("POST", f"/api/groups/{gid}/votes/close", tokens["asha"])
        return denied, closed, again, await trip(trip_id), alt, current(first), ballots

    denied, closed, again, after, alt, cur, ballots = run_async(go())
    assert denied.status_code == 403 and closed.status_code == 200 and again.status_code == 200
    # one vote for the alternative beats nobody else voting; ballots nobody voted on keep the plan
    assert alt["place_id"] in stop_ids(after) and cur["place_id"] not in stop_ids(after)
    final = {b["id"]: b for b in closed.json()["ballots"]}
    assert final[ballots[0]["id"]]["winner"] == alt["place_id"]
    assert all(b["status"] == "applied" for b in final.values())


def test_a_winner_that_cannot_be_scheduled_leaves_the_plan_as_it_was(rig, run_async):
    async def go():
        gid, tokens, trip_id = await planned_group()
        first = (await view(gid, tokens["asha"]))["ballots"][0]
        ghost = {"place_id": "geoapify:424242", "name": "Ghost", "serves": ["m3"], "current": False}

        def swap(doc):
            doc["ballots"][0]["options"][1] = ghost

        await group_store.change(app.state.db, gid, swap)
        before = await trip(trip_id)
        for who in tokens.values():
            await vote(gid, who, first, "geoapify:424242")
        await call("POST", f"/api/groups/{gid}/votes/close", tokens["asha"])
        return before, await trip(trip_id), await view(gid, tokens["asha"])

    before, after, seen = run_async(go())
    first = seen["ballots"][0]
    assert first["status"] == "failed" and "unknown" in first["note"].lower()
    assert "geoapify:424242" not in stop_ids(after)
    # no other ballot changed anything that this one did not ask for
    assert set(stop_ids(before)) - set(stop_ids(after)) <= {
        o["place_id"] for b in seen["ballots"][1:] for o in b["options"]
    }


# ---- live updates ---------------------------------------------------------------------------


async def events(gid: str, token: str, **params):
    async with client() as http:
        response = await http.get(
            f"/api/groups/{gid}/events", params={"token": token, "seconds": 0, **params}
        )
    ok = response.status_code == 200 and response.text.strip()
    return response, parse_sse(response.text) if ok else []


def test_every_join_submission_plan_and_vote_is_streamed(rig, run_async):
    async def go():
        gid, tokens, _ = await planned_group()
        b = (await view(gid, tokens["asha"]))["ballots"][0]
        await vote(gid, tokens["ben"], b, alternative(b)["place_id"])
        return await events(gid, tokens["cara"])

    response, seen = run_async(go())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    kinds = [e["event"] for e in seen]
    assert kinds[:2] == ["joined", "joined"]
    assert kinds.count("submitted") == 3
    assert kinds.index("planning") < kinds.index("planned") < kinds.index("voted")
    assert kinds[-1] == "end"
    ids = [int(e["id"]) for e in seen if "id" in e]
    assert ids == sorted(set(ids))  # strictly increasing
    joined = next(e["data"] for e in seen if e["event"] == "joined")
    assert joined["message"] == "Ben joined" and joined["member_id"] == "m2"
    # an event says that someone voted, never what for
    assert all("place_id" not in e["data"] for e in seen if e["event"] == "voted")


def test_a_reconnecting_client_resumes_after_the_last_event_it_saw(rig, run_async):
    async def go():
        gid, tokens = await three_people()
        _, before = await events(gid, tokens["asha"])
        last = int(before[-2]["id"])  # the last real event (the final one is "end")
        await call("POST", f"/api/groups/{gid}/plan", tokens["asha"])
        await asyncio.gather(*app.state.tasks)
        _, by_query = await events(gid, tokens["asha"], after=last)
        async with client() as http:
            by_header = await http.get(
                f"/api/groups/{gid}/events",
                params={"token": tokens["asha"], "seconds": 0},
                headers={"Last-Event-ID": str(last)},
            )
        return last, by_query, parse_sse(by_header.text)

    last, by_query, by_header = run_async(go())
    assert [e["event"] for e in by_query] == ["planning", "planned", "end"]
    assert by_query == by_header  # Last-Event-ID and ?after= agree
    assert all(int(e["id"]) > last for e in by_query if "id" in e)


def test_a_new_event_reaches_a_client_that_is_already_listening(rig, run_async):
    async def go():
        made = await create()
        # the stream is open for a second; the join happens while it is open
        listener = asyncio.create_task(events(made["id"], made["organiser_token"], seconds=1))
        await asyncio.sleep(0.2)
        await join(made["invite_token"], "Ben")
        return (await listener)[1]

    seen = run_async(go())
    assert [e["event"] for e in seen] == ["joined", "end"]
    assert seen[0]["data"]["message"] == "Ben joined"


def test_the_event_stream_needs_a_valid_token(rig, run_async):
    async def go():
        made = await create()
        other = await create(name="Zed")
        wrong = await events(made["id"], other["organiser_token"])
        junk = await events(made["id"], "junk")
        return wrong[0], junk[0]

    wrong, junk = run_async(go())
    assert wrong.status_code == 403 and junk.status_code == 403
