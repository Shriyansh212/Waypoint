"""Accounts (Phase 10.6): Google sign-in with a session cookie, ownership of trips, claiming,
My trips, and the daily generation allowance. In memory; Google is replaced by a fake verifier."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.main import app
from app.services.accounts import Accounts, Identity, SignInError
from app.services.groups import GroupService
from app.services.ratelimit import GenerationLimiter
from app.services.trip_editor import TripEditor
from app.services.trip_runner import TripRunner
from app.store import trips
from tests.api.test_trips_api import BODY, deps_factory
from tests.support.http import client as browser


def remove(place_id: str) -> dict:
    return {"operations": [{"op": "remove", "place_id": place_id}]}


PEOPLE = {
    "token-alice": Identity("g-alice", "alice@example.com", "Alice"),
    "token-bob": Identity("g-bob", "bob@example.com", "Bob"),
}


class World:
    """The app wired with a fake Google, a controllable clock and small allowances."""

    def __init__(self, fake_db, settings):
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        self.weather_calls: list[str] = []

        async def verify(credential: str) -> Identity:
            if credential not in PEOPLE:
                raise SignInError("not a Google token")
            return PEOPLE[credential]

        app.state.db, app.state.settings, app.state.tasks = fake_db, settings, set()
        app.state.sse_poll_seconds = 0.01
        runner = TripRunner(fake_db, settings, deps_factory())
        editor = TripEditor(fake_db, time_limit_s=1, probe_limit_s=1)
        app.state.trip_runner, app.state.trip_editor = runner, editor
        app.state.accounts = Accounts(fake_db, verify, session_days=30, now=lambda: self.now)
        self.limiter = GenerationLimiter(
            fake_db, per_user=2, per_anon=1, per_ip=2, now=lambda: self.now
        )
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


async def sign_in(http, who: str = "alice"):
    response = await http.post("/api/auth/google", json={"credential": f"token-{who}"})
    assert response.status_code == 200, response.text
    return response


async def make_trip(http) -> str:
    response = await http.post("/api/trips", json=BODY)
    assert response.status_code == 202, response.text
    await settle()
    return response.json()["id"]


# ---- signing in -----------------------------------------------------------------------------


def test_signing_in_sets_an_httponly_session_cookie_and_returns_the_user(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            response = await sign_in(http)
            me = (await http.get("/api/me")).json()
            return response, me, http.cookies.get("wp_session")

    response, me, token = run_async(go())
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower() and "Path=/" in cookie
    assert response.json()["user"]["email"] == "alice@example.com"
    assert me["user"]["name"] == "Alice" and me["sign_in"] is True
    # only a hash of the token is stored: a copy of the database cannot be replayed
    stored = app.state.db["sessions"].docs
    assert token and token not in stored and len(stored) == 1


def test_a_credential_google_does_not_vouch_for_is_refused(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            response = await http.post("/api/auth/google", json={"credential": "forged"})
            return response, (await http.get("/api/me")).json()

    response, me = run_async(go())
    assert response.status_code == 401 and "set-cookie" not in response.headers
    assert me["user"] is None


def test_the_same_google_account_is_the_same_user_each_time(world, run_async):
    async def go():
        async with browser(fresh=True) as a, browser(fresh=True) as b, browser(fresh=True) as c:
            first = (await sign_in(a)).json()["user"]["id"]
            again = (await sign_in(b)).json()["user"]["id"]
            other = (await sign_in(c, "bob")).json()["user"]["id"]
            return first, again, other

    first, again, other = run_async(go())
    assert first == again and first != other


def test_signing_out_ends_the_session_even_for_a_copied_cookie(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            await sign_in(http)
            token = http.cookies.get("wp_session")
            out = await http.post("/api/auth/logout")
            after = (await http.get("/api/me")).json()
        async with browser(fresh=True) as thief:
            thief.cookies.set("wp_session", token)
            replay = (await thief.get("/api/me")).json()
        return out, after, replay

    out, after, replay = run_async(go())
    assert out.status_code == 204
    assert after["user"] is None and replay["user"] is None


def test_a_session_expires(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            await sign_in(http)
            world.now += timedelta(days=29)
            during = (await http.get("/api/me")).json()["user"]
            world.now += timedelta(days=2)
            after = (await http.get("/api/me")).json()["user"]
            return during, after

    during, after = run_async(go())
    assert during is not None and after is None


def test_sign_in_is_off_when_no_google_client_is_configured(world, run_async):
    app.state.accounts = Accounts(app.state.db, None)

    async def go():
        async with browser(fresh=True) as http:
            return (
                await http.get("/api/auth/config"),
                await http.post("/api/auth/google", json={"credential": "x"}),
            )

    config, attempt = run_async(go())
    assert config.json() == {"google_client_id": None} and attempt.status_code == 503


def test_cookie_writes_need_the_custom_header_so_other_sites_cannot_forge_them(world, run_async):
    async def go():
        async with browser(fresh=True) as http:
            await sign_in(http)
            trip_id = await make_trip(http)
        async with browser(fresh=True, header=False) as forged:
            forged.cookies.set("wp_session", http.cookies.get("wp_session"))
            refused = await forged.post(f"/api/trips/{trip_id}/share")
            plain = await forged.get(f"/api/trips/{trip_id}")  # reads need no header
        async with browser(fresh=True, header=False) as no_cookie:
            tokens = await no_cookie.post(
                "/api/groups",
                json={
                    "name": "A",
                    "destination": "X",
                    "start_date": "2026-12-07",
                    "end_date": "2026-12-08",
                },
            )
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
def test_only_the_owner_may_use_each_endpoint_that_writes(world, run_async, write):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            trip_id = await make_trip(alice)
            mine = await attempt(alice, write, trip_id)
        async with browser(fresh=True) as stranger:
            anonymous = await attempt(stranger, write, trip_id)
        async with browser(fresh=True) as bob:
            await sign_in(bob, "bob")
            other_user = await attempt(bob, write, trip_id)
            missing = await attempt(bob, write, "0000000000000000")
        return mine, anonymous, other_user, missing

    mine, anonymous, other_user, missing = run_async(go())
    assert mine.status_code not in (401, 403), mine.text
    assert anonymous.status_code == 401  # owned by an account: sign in
    assert other_user.status_code == 403
    assert missing.status_code == 404


def test_the_owners_own_changes_go_through(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            trip_id = await make_trip(alice)
            doc = (await alice.get(f"/api/trips/{trip_id}")).json()
            stop = doc["result"]["days"][0]["stops"][0]["place_id"]
            edit = await alice.patch(
                f"/api/trips/{trip_id}/items",
                json=remove(stop),
            )
            shared = await alice.post(f"/api/trips/{trip_id}/share")
        return doc, edit, shared

    doc, edit, shared = run_async(go())
    assert doc["can_edit"] is True and doc["owned"] is True
    assert edit.status_code == 200 and edit.json()["version_count"] == 1
    assert shared.status_code == 200


def test_the_page_is_told_whether_the_caller_may_edit(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            trip_id = await make_trip(alice)
            own = (await alice.get(f"/api/trips/{trip_id}")).json()
        async with browser(fresh=True) as viewer:
            theirs = (await viewer.get(f"/api/trips/{trip_id}")).json()
            events = await viewer.get(f"/api/trips/{trip_id}/events")
        return own, theirs, events

    own, theirs, events = run_async(go())
    assert (own["can_edit"], theirs["can_edit"]) == (True, False)
    assert theirs["result"] and events.status_code == 200  # reading stays open by trip id


def test_a_share_link_is_read_only_and_the_owner_can_revoke_it(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            trip_id = await make_trip(alice)
            share_id = (await alice.post(f"/api/trips/{trip_id}/share")).json()["share_id"]
            async with browser(fresh=True) as visitor:
                seen = await visitor.get(f"/api/shared/{share_id}")
                # the link grants reading, never writing, and it is not the trip id
                put = await visitor.patch(
                    f"/api/shared/{share_id}/items",
                    json=remove("x"),
                )
                on_trip = await visitor.patch(
                    f"/api/trips/{share_id}/items",
                    json=remove("x"),
                )
            await alice.delete(f"/api/trips/{trip_id}/share")
            async with browser(fresh=True) as late:
                gone = await late.get(f"/api/shared/{share_id}")
        return seen, put, on_trip, gone

    seen, put, on_trip, gone = run_async(go())
    assert seen.status_code == 200 and "usage" not in seen.json()
    assert put.status_code in (404, 405) and on_trip.status_code == 404
    assert gone.status_code == 404


def test_an_anonymous_trip_belongs_to_its_browser_until_it_signs_in(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
            mine = (await me.get(f"/api/trips/{trip_id}")).json()
            share = await me.post(f"/api/trips/{trip_id}/share")
        async with browser(fresh=True) as other:
            theirs = (await other.get(f"/api/trips/{trip_id}")).json()
            undo = await other.post(f"/api/trips/{trip_id}/undo")
            share_other = await other.delete(f"/api/trips/{trip_id}/share")
        return mine, share, theirs, undo, share_other

    mine, share, theirs, undo, share_other = run_async(go())
    assert mine["can_edit"] is True and mine["owned"] is False and share.status_code == 200
    assert theirs["can_edit"] is False
    assert undo.status_code == 403 and share_other.status_code == 403  # not 401: no account owns it


def test_trips_made_before_signing_in_are_claimed_on_login(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            first = await make_trip(me)
            world.now += timedelta(days=1)  # anonymous visitors get one a day
            second = await make_trip(me)
            before = await me.get("/api/me/trips")
            await sign_in(me)
            after = (await me.get("/api/me/trips")).json()
            doc = (await me.get(f"/api/trips/{first}")).json()
            undo = await me.post(f"/api/trips/{first}/undo")
        async with browser(fresh=True) as bob:
            await sign_in(bob, "bob")
            bobs = (await bob.get("/api/me/trips")).json()
            steal = await bob.post(f"/api/trips/{first}/undo")
        return first, second, before, after, doc, undo, bobs, steal

    first, second, before, after, doc, undo, bobs, steal = run_async(go())
    assert before.status_code == 401
    assert {t["id"] for t in after} == {first, second}
    assert after[0]["destination"] == "Jaipur" and after[0]["status"] == "complete"
    assert doc["owned"] is True and doc["can_edit"] is True
    assert undo.status_code == 409  # allowed; there is just nothing to undo
    assert bobs == [] and steal.status_code == 403
    docs = app.state.db["trips"].docs
    assert all("anon_id" not in d and d["owner_id"] for d in docs.values())


def test_my_trips_lists_only_my_trips_newest_first(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            one = await make_trip(alice)
            await asyncio.sleep(0.01)  # created_at differs
            two = await make_trip(alice)
            alices = (await alice.get("/api/me/trips")).json()
        async with browser(fresh=True) as bob:
            await sign_in(bob, "bob")
            await make_trip(bob)
            bobs = (await bob.get("/api/me/trips")).json()
        return one, two, alices, bobs

    one, two, alices, bobs = run_async(go())
    assert [t["id"] for t in alices] == [two, one]
    assert len(bobs) == 1 and bobs[0]["id"] not in (one, two)


def test_a_trip_from_before_accounts_can_be_read_but_not_changed_until_claimed(world, run_async):
    async def go():
        await trips.create_trip(app.state.db, "old", {"destination": "Agra"}, world.now)
        async with browser(fresh=True) as alice:
            read = await alice.get("/api/trips/old")
            edit = await alice.post("/api/trips/old/undo")
            nobody = await alice.post("/api/trips/old/claim")
            await sign_in(alice)
            claimed = await alice.post("/api/trips/old/claim")
            again = await alice.post("/api/trips/old/claim")
            missing = await alice.post("/api/trips/nope/claim")
            listed = (await alice.get("/api/me/trips")).json()
        async with browser(fresh=True) as bob:
            await sign_in(bob, "bob")
            late = await bob.post("/api/trips/old/claim")
            change = await bob.post("/api/trips/old/undo")
        return read, edit, nobody, claimed, again, missing, listed, late, change

    read, edit, nobody, claimed, again, missing, listed, late, change = run_async(go())
    assert read.status_code == 200 and read.json()["can_edit"] is False
    assert edit.status_code == 403 and nobody.status_code == 401
    assert claimed.status_code == 200 and claimed.json()["owned"] is True
    assert again.status_code == 409 and late.status_code == 409 and missing.status_code == 404
    assert [t["id"] for t in listed] == ["old"] and change.status_code == 403


def test_someone_elses_anonymous_trip_cannot_be_claimed_by_its_id(world, run_async):
    async def go():
        async with browser(fresh=True) as me:
            trip_id = await make_trip(me)
        async with browser(fresh=True) as bob:
            await sign_in(bob, "bob")
            return await bob.post(f"/api/trips/{trip_id}/claim")

    assert run_async(go()).status_code == 409


# ---- group trips ----------------------------------------------------------------------------


def test_a_group_member_may_edit_the_groups_trip_but_not_share_it(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            made = (
                await alice.post(
                    "/api/groups",
                    json={
                        "name": "Alice",
                        "destination": "Jaipur",
                        "start_date": "2026-12-07",
                        "end_date": "2026-12-08",
                    },
                )
            ).json()
            await trips.create_trip(
                app.state.db, "gt", BODY, world.now, group_id=made["id"], owner_id="u-alice"
            )
            joined = (
                await alice.post(
                    "/api/groups/join", json={"token": made["invite_token"], "name": "Ben"}
                )
            ).json()
            other = (
                await alice.post(
                    "/api/groups",
                    json={
                        "name": "Z",
                        "destination": "Agra",
                        "start_date": "2026-12-07",
                        "end_date": "2026-12-08",
                    },
                )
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
    assert wrong_group.status_code == 401 and forged.status_code == 401 and none.status_code == 401
    assert share.status_code == 401  # sharing is the owner's
    assert read["can_edit"] is True and read["group_id"]


def test_planning_a_group_trip_uses_the_organisers_allowance_and_makes_them_the_owner(
    world, run_async
):
    profile = {"interests": {"history": 3, "food": 2}}

    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            made = (
                await alice.post(
                    "/api/groups",
                    json={
                        "name": "Alice",
                        "destination": "Jaipur",
                        "start_date": "2026-12-07",
                        "end_date": "2026-12-08",
                    },
                )
            ).json()
            token = made["organiser_token"]
            empty = await alice.post(f"/api/groups/{made['id']}/plan", params={"token": token})
            after_empty = (await alice.get("/api/me")).json()["quota"]["remaining"]
            await alice.post(
                f"/api/groups/{made['id']}/profile", params={"token": token}, json=profile
            )
            planned = await alice.post(f"/api/groups/{made['id']}/plan", params={"token": token})
            await settle()
            stranger_plan = None
            async with browser(fresh=True) as stranger:
                stranger_plan = await stranger.post(
                    f"/api/groups/{made['id']}/plan", params={"token": "forged"}
                )
            trip_id = planned.json()["trip_id"]
            return (
                empty,
                after_empty,
                planned,
                stranger_plan,
                app.state.db["trips"].docs[trip_id],
                (await alice.get("/api/me")).json()["quota"],
            )

    empty, after_empty, planned, stranger_plan, trip, quota = run_async(go())
    assert empty.status_code == 409 and after_empty == 2  # nothing to plan: not charged
    assert planned.status_code == 202 and planned.json()["quota"]["remaining"] == 1
    assert trip["owner_id"] and trip["group_id"]
    assert stranger_plan.status_code == 403 and quota["remaining"] == 1


# ---- the daily allowance --------------------------------------------------------------------


def test_creating_a_trip_shows_what_is_left_and_the_limit_stops_the_next(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            first = await alice.post("/api/trips", json=BODY)
            second = await alice.post("/api/trips", json=BODY)
            third = await alice.post("/api/trips", json=BODY)
            me = (await alice.get("/api/me")).json()
            await settle()
            return first, second, third, me

    first, second, third, me = run_async(go())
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
    assert me["quota"]["remaining"] == 0 and len(app.state.tasks) == 0
    assert len(app.state.db["trips"].docs) == 2  # the refused one made no trip and no LLM call


def test_the_allowance_comes_back_the_next_day(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            for _ in range(2):
                await alice.post("/api/trips", json=BODY)
            blocked = await alice.post("/api/trips", json=BODY)
            world.now += timedelta(hours=13)  # past midnight UTC
            again = await alice.post("/api/trips", json=BODY)
            await settle()
            return blocked, again

    blocked, again = run_async(go())
    assert blocked.status_code == 429
    assert again.status_code == 202 and again.json()["quota"]["remaining"] == 1


def test_a_request_that_is_refused_for_being_invalid_costs_nothing(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            bad = await alice.post("/api/trips", json={"destination": "Jaipur"})  # no dates
            return bad, (await alice.get("/api/me")).json()["quota"]

    bad, quota = run_async(go())
    assert bad.status_code == 422 and quota["used"] == 0


def test_simultaneous_requests_cannot_overspend_the_allowance(world, run_async):
    async def go():
        async with browser(fresh=True) as alice:
            await sign_in(alice)
            results = await asyncio.gather(*(alice.post("/api/trips", json=BODY) for _ in range(6)))
            await settle()
            return [r.status_code for r in results]

    codes = run_async(go())
    assert sorted(codes) == [202, 202, 429, 429, 429, 429]


def test_signed_in_users_and_anonymous_visitors_have_separate_allowances(world, run_async):
    async def go():
        async with browser(fresh=True) as alice, browser(fresh=True) as bob:
            await sign_in(alice)
            await sign_in(bob, "bob")
            a = [(await alice.post("/api/trips", json=BODY)).status_code for _ in range(3)]
            b = [(await bob.post("/api/trips", json=BODY)).status_code for _ in range(3)]
            await settle()
            return a, b

    a, b = run_async(go())
    assert a == b == [202, 202, 429]  # one person's use does not eat into another's


def test_clearing_cookies_does_not_reset_an_anonymous_visitors_allowance(world, run_async):
    async def go():
        codes = []
        for _ in range(3):  # a new browser (no cookies) from the same address each time
            async with browser(fresh=True) as visitor:
                codes.append((await visitor.post("/api/trips", json=BODY)).status_code)
        await settle()
        # the limit per cookie is 1, per address 2: the third newcomer is stopped by the address
        return codes

    assert run_async(go()) == [202, 202, 429]


def test_an_anonymous_visitor_has_a_smaller_allowance_and_the_address_header_cannot_be_forged(
    world, run_async
):
    async def go():
        async with browser(fresh=True) as visitor:
            first = await visitor.post("/api/trips", json=BODY)
            second = await visitor.post("/api/trips", json=BODY)  # same cookie: limit is 1
        # a client that invents the left-hand entries of X-Forwarded-For stays on its real address
        codes = []
        for fake in ("1.1.1.1", "2.2.2.2", "3.3.3.3"):
            async with browser(fresh=True) as visitor:
                reply = await visitor.post(
                    "/api/trips", json=BODY, headers={"X-Forwarded-For": f"{fake}, 9.9.9.9"}
                )
                codes.append(reply.status_code)
        await settle()
        return first, second, codes

    first, second, codes = run_async(go())
    assert first.status_code == 202 and first.json()["quota"]["limit"] == 1
    assert second.status_code == 429
    assert codes == [202, 202, 429]  # all counted against 9.9.9.9 (cap 2), whatever they claimed


def test_me_reports_the_allowance_without_using_it(world, run_async):
    async def go():
        async with browser(fresh=True) as visitor:
            return (await visitor.get("/api/me")).json(), (await visitor.get("/api/me")).json()

    one, two = run_async(go())
    assert one == two and one["user"] is None and one["quota"]["remaining"] == 1
    assert one["quota"]["used"] == 0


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
    """Found live: a Vercel page calling the Render API never got its own trips back as editable,
    because a Lax cookie is not sent on a cross-site fetch."""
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
