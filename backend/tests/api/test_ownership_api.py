"""Who may change a trip (the browser that planned it, or a group member), the daily generation
allowance, and the browser cookie. There are no accounts. In memory."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.main import app
from app.services.groups import GroupService
from app.services.ratelimit import GenerationLimiter
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import trips
from tests.api.test_trips_api import BODY, deps_factory
from tests.support.http import client as browser


def remove(place_id: str) -> dict:
    return {"operations": [{"op": "remove", "place_id": place_id}]}


class World:
    """The app wired with a controllable clock and small allowances."""

    def __init__(self, fake_db, settings):
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        self.weather_calls: list[str] = []

        app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
        app.state.sse_poll_seconds = 0.01
        runner = TripRunner(fake_db, settings, deps_factory())
        editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1)
        app.state.trip_runner, app.state.trip_editor = runner, editor
        self.limiter = GenerationLimiter(fake_db, per_anon=2, per_ip=3, now=lambda: self.now)
        app.state.limiter = self.limiter
        app.state.groups = GroupService(fake_db, "secret", runner, editor, app.state.tasks)

        class Weather:
            async def check(_, trip_id, force=False):
                self.weather_calls.append(trip_id)

            async def dismiss(_, trip_id):
                self.weather_calls.append(trip_id)

        app.state.weather = Weather()


@pytest.fixture
def world(fake_db, settings):
    return World(fake_db, settings)


async def settle():
    await asyncio.gather(*app.state.tasks)


async def make_trip(http) -> str:
    response = await http.post("/api/trips", json=BODY)
    assert response.status_code == 202, response.text
    await settle()
    return response.json()["id"]


GROUP = {
    "name": "Alice",
    "destination": "Jaipur",
    "start_date": "2026-12-07",
    "end_date": "2026-12-08",
}

# ---- cookie writes --------------------------------------------------------------------------


def test_cookie_writes_need_the_custom_header_so_other_sites_cannot_forge_them(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            trip_id = await make_trip(http)
        async with browser(fresh=True, header=False) as forged:
            forged.cookies.set("wp_anon", http.cookies.get("wp_anon"))
            refused = await forged.post(f"/api/trips/{trip_id}/share")
            plain = await forged.get(f"/api/trips/{trip_id}")  # reads need no header
        async with browser(fresh=True, header=False) as no_cookie:
            tokens = await no_cookie.post("/api/groups", json=GROUP)
        return refused, plain, tokens

    refused, plain, tokens = run_async(go())
    assert refused.status_code == 403 and "X-Waypoint" in refused.json()["detail"]
    assert plain.status_code == 200
    assert tokens.status_code == 201  # no cookie, nothing to forge: token flows are unaffected


# ---- ownership ------------------------------------------------------------------------------

WRITES = [
    ("PATCH", "/api/trips/{id}/items", {"operations": [{"op": "remove", "place_id": "x"}]}),
    ("POST", "/api/trips/{id}/undo", None),
    ("POST", "/api/trips/{id}/weather/check", None),
    ("POST", "/api/trips/{id}/weather/dismiss", None),
    ("POST", "/api/trips/{id}/share", None),
    ("DELETE", "/api/trips/{id}/share", None),
]


def ids(writes):
    return [f"{m} {p.split('{id}')[1]}" for m, p, _ in writes]


async def attempt(http, write, trip_id: str, **params):
    method, path, body = write
    return await http.request(method, path.format(id=trip_id), json=body, params=params)


@pytest.mark.parametrize("write", WRITES, ids=ids(WRITES))
def test_only_the_planning_browser_may_use_each_endpoint_that_writes(world, run_async, write):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
            mine = await attempt(me, write, trip_id)
            missing = await attempt(me, write, "0000000000000000")
        async with browser(fresh=True) as stranger:
            theirs = await attempt(stranger, write, trip_id)
        return mine, theirs, missing

    mine, theirs, missing = run_async(go())
    assert mine.status_code not in (401, 403), mine.text
    assert theirs.status_code == 403
    assert missing.status_code == 404


def test_the_planners_own_changes_go_through(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
            doc = (await me.get(f"/api/trips/{trip_id}")).json()
            stop = doc["result"]["days"][0]["stops"][0]["place_id"]
            edit = await me.patch(f"/api/trips/{trip_id}/items", json=remove(stop))
            shared = await me.post(f"/api/trips/{trip_id}/share")
        return doc, edit, shared

    doc, edit, shared = run_async(go())
    assert doc["can_edit"] is True and doc["can_share"] is True
    assert edit.status_code == 200 and edit.json()["version_count"] == 1
    assert shared.status_code == 200


def test_the_page_is_told_whether_the_caller_may_edit(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
            own = (await me.get(f"/api/trips/{trip_id}")).json()
        async with browser(fresh=True) as viewer:
            theirs = (await viewer.get(f"/api/trips/{trip_id}")).json()
            events = await viewer.get(f"/api/trips/{trip_id}/events")
        return own, theirs, events

    own, theirs, events = run_async(go())
    assert (own["can_edit"], theirs["can_edit"]) == (True, False)
    assert theirs["result"] and events.status_code == 200  # reading stays open by trip id
    assert "owned" not in own


def test_a_share_link_is_read_only_and_the_planner_can_revoke_it(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
            share_id = (await me.post(f"/api/trips/{trip_id}/share")).json()["share_id"]
            async with browser(fresh=True) as visitor:
                seen = await visitor.get(f"/api/shared/{share_id}")
                # the link grants reading, never writing, and it is not the trip id
                put = await visitor.patch(f"/api/shared/{share_id}/items", json=remove("x"))
                on_trip = await visitor.patch(f"/api/trips/{share_id}/items", json=remove("x"))
            await me.delete(f"/api/trips/{trip_id}/share")
            async with browser(fresh=True) as late:
                gone = await late.get(f"/api/shared/{share_id}")
        return seen, put, on_trip, gone

    seen, put, on_trip, gone = run_async(go())
    assert seen.status_code == 200 and "usage" not in seen.json()
    assert put.status_code in (404, 405) and on_trip.status_code == 404
    assert gone.status_code == 404


def test_a_trip_with_no_recorded_browser_can_be_read_but_never_changed(world, run_async):
    async def go():
        await trips.create_trip(app.state.db, "old", {"destination": "Agra"}, world.now)
        async with browser(fresh=True) as anyone:
            return await anyone.get("/api/trips/old"), await anyone.post("/api/trips/old/undo")

    read, edit = run_async(go())
    assert read.status_code == 200 and read.json()["can_edit"] is False
    assert edit.status_code == 403


def test_there_is_no_sign_in_or_claim_api(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            return [
                await http.get("/api/me"),
                await http.get("/api/me/trips"),
                await http.post("/api/auth/google", json={"credential": "x"}),
                await http.post("/api/trips/old/claim"),
            ]

    assert [r.status_code for r in run_async(go())] == [404, 404, 404, 404]


# ---- group trips ----------------------------------------------------------------------------


def test_a_group_member_may_edit_the_groups_trip_but_not_share_it(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            made = (await alice.post("/api/groups", json=GROUP)).json()
            await trips.create_trip(
                app.state.db, "gt", BODY, world.now, group_id=made["id"], anon_id="anon-alice"
            )
            joined = (
                await alice.post(
                    "/api/groups/join", json={"token": made["invite_token"], "name": "Ben"}
                )
            ).json()
            other = (
                await alice.post("/api/groups", json={**GROUP, "name": "Z", "destination": "Agra"})
            ).json()
        async with browser(fresh=True) as ben:
            undo = "/api/trips/gt/undo"
            as_member = await ben.post(undo, params={"group_token": joined["member_token"]})
            organiser_token = await ben.post(undo, params={"group_token": made["organiser_token"]})
            wrong_group = await ben.post(undo, params={"group_token": other["organiser_token"]})
            forged = await ben.post(undo, params={"group_token": "junk"})
            none = await ben.post(undo)
            share = await ben.post(
                "/api/trips/gt/share", params={"group_token": joined["member_token"]}
            )
            read = (
                await ben.get("/api/trips/gt", params={"group_token": joined["member_token"]})
            ).json()
        return as_member, organiser_token, wrong_group, forged, none, share, read

    as_member, organiser_token, wrong_group, forged, none, share, read = run_async(go())
    # allowed: the trip is not finished, so the editor says so (409), which is past the access check
    assert as_member.status_code == 409 and organiser_token.status_code == 409
    assert wrong_group.status_code == 403 and forged.status_code == 403
    assert none.status_code == 403
    assert share.status_code == 403  # sharing is the planner's
    assert read["can_edit"] is True and read["can_share"] is False and read["group_id"]


def test_planning_a_group_trip_uses_the_organisers_allowance_and_makes_them_the_planner(
    world, run_async
):
    profile = {"interests": {"history": 3, "food": 2}}

    async def go():
        async with browser(fresh=True) as alice:
            made = (await alice.post("/api/groups", json=GROUP)).json()
            token = made["organiser_token"]
            empty = await alice.post(f"/api/groups/{made['id']}/plan", params={"token": token})
            after_empty = (await alice.get("/api/quota")).json()["remaining"]
            await alice.post(
                f"/api/groups/{made['id']}/profile", params={"token": token}, json=profile
            )
            planned = await alice.post(f"/api/groups/{made['id']}/plan", params={"token": token})
            await settle()
            async with browser(fresh=True) as stranger:
                stranger_plan = await stranger.post(
                    f"/api/groups/{made['id']}/plan", params={"token": "forged"}
                )
            trip_id = planned.json()["trip_id"]
            doc = (await alice.get(f"/api/trips/{trip_id}")).json()
            return (
                empty,
                after_empty,
                planned,
                stranger_plan,
                doc,
                (await alice.get("/api/quota")).json(),
            )

    empty, after_empty, planned, stranger_plan, doc, quota = run_async(go())
    assert empty.status_code == 409 and after_empty == 2  # nothing to plan: not charged
    assert planned.status_code == 202 and planned.json()["quota"]["remaining"] == 1
    assert doc["can_edit"] is True and doc["group_id"]
    assert stranger_plan.status_code == 403 and quota["remaining"] == 1


# ---- the daily allowance --------------------------------------------------------------------


def test_creating_a_trip_shows_what_is_left_and_the_limit_stops_the_next(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            first = await me.post("/api/trips", json=BODY)
            second = await me.post("/api/trips", json=BODY)
            third = await me.post("/api/trips", json=BODY)
            left = (await me.get("/api/quota")).json()
            await settle()
            return first, second, third, left

    first, second, third, left = run_async(go())
    assert first.json()["quota"] == {
        "limit": 2,
        "used": 1,
        "remaining": 1,
        "resets_at": "2026-12-11T00:00:00Z",
    }
    assert second.json()["quota"]["remaining"] == 0
    assert third.status_code == 429
    assert third.json()["quota"]["remaining"] == 0 and "midnight" in third.json()["detail"]
    assert 0 < int(third.headers["retry-after"]) <= 12 * 3600
    assert left["remaining"] == 0 and len(app.state.tasks) == 0
    assert len(app.state.db["trips"].docs) == 2  # the refused one made no trip and no LLM call


def test_the_allowance_comes_back_the_next_day(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            for _ in range(2):
                await me.post("/api/trips", json=BODY)
            blocked = await me.post("/api/trips", json=BODY)
            world.now += timedelta(hours=13)  # past midnight UTC
            again = await me.post("/api/trips", json=BODY)
            await settle()
            return blocked, again

    blocked, again = run_async(go())
    assert blocked.status_code == 429
    assert again.status_code == 202 and again.json()["quota"]["remaining"] == 1


def test_a_request_that_is_refused_for_being_invalid_costs_nothing(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            bad = await me.post("/api/trips", json={"destination": "Jaipur"})  # no dates
            return bad, (await me.get("/api/quota")).json()

    bad, quota = run_async(go())
    assert bad.status_code == 422 and quota["used"] == 0


def test_simultaneous_requests_cannot_overspend_the_allowance(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            results = await asyncio.gather(*(me.post("/api/trips", json=BODY) for _ in range(6)))
            await settle()
            return [r.status_code for r in results]

    codes = run_async(go())
    assert sorted(codes) == [202, 202, 429, 429, 429, 429]


def test_clearing_cookies_does_not_reset_a_visitors_allowance(world, run_async):
    async def go():
        codes = []
        for _ in range(4):  # a new browser (no cookies) from the same address each time
            async with browser(fresh=True) as visitor:
                codes.append((await visitor.post("/api/trips", json=BODY)).status_code)
        await settle()
        return codes

    # the limit per cookie is 2, per address 3: the fourth newcomer is stopped by the address
    assert run_async(go()) == [202, 202, 202, 429]


def test_the_address_header_cannot_be_forged(world, run_async):
    async def go():
        # a client that invents the left-hand entries of X-Forwarded-For stays on its real address
        codes = []
        for fake in ("1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"):
            async with browser(fresh=True) as visitor:
                reply = await visitor.post(
                    "/api/trips", json=BODY, headers={"X-Forwarded-For": f"{fake}, 9.9.9.9"}
                )
                codes.append(reply.status_code)
        await settle()
        return codes

    assert run_async(go()) == [202, 202, 202, 429]  # all counted against 9.9.9.9 (cap 3)


def test_quota_reports_the_allowance_without_using_it(world, run_async):
    async def go():
        async with browser(fresh=True) as visitor:
            return (await visitor.get("/api/quota")).json(), (
                await visitor.get("/api/quota")
            ).json()

    one, two = run_async(go())
    assert one == two and one["remaining"] == 2 and one["used"] == 0


# ---- cookies across sites -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "secure", "origin", "expected"),
    [
        ("auto", True, "https://waypoint-gold-three.vercel.app", "samesite=none"),
        ("auto", True, None, "samesite=lax"),  # a direct call, or a form on this host
        ("auto", False, "https://elsewhere.example", "samesite=lax"),  # None needs Secure
        ("lax", True, "https://elsewhere.example", "samesite=lax"),
        ("none", True, None, "samesite=none"),
    ],
)
def test_the_browser_cookie_is_none_only_when_the_page_is_on_another_site(
    world, run_async, setting, secure, origin, expected
):
    """A Vercel page calling the Render API never got its own trips back as editable when the
    cookie was Lax, because a Lax cookie is not sent on a cross-site fetch."""
    app.state.settings = app.state.settings.model_copy(
        update={"session_cookie_samesite": setting, "session_cookie_secure": secure}
    )

    async def go():
        async with browser(fresh=True) as http:
            headers = {"Origin": origin} if origin else {}
            return await http.post("/api/trips", json=BODY, headers=headers)

    response = run_async(go())
    assert response.status_code == 202, response.text
    cookie = response.headers["set-cookie"].lower()
    assert "wp_anon=" in cookie and "httponly" in cookie
    assert expected in cookie
    assert ("secure" in cookie.replace("samesite", "")) == secure
