"""Group trips: create, join, submit, plan, vote. The rules live here; the router only maps
errors to status codes.

Flow: the organiser creates a group (becoming member m1) and shares the invite link; each member
joins and submits a profile; the organiser plans (profiles are merged, one trip is planned);
members vote on a few contested stops; when everyone has voted (or the organiser closes the
vote) the winners are applied through the trip editor, which re-runs the scheduler and the
validator with the winners fixed in place.
"""

import asyncio
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as clock
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.graph.state import UserRequest
from app.models.edit import AddOp, EditOp, PinOp, RemoveOp
from app.models.group import (
    MAX_MEMBERS,
    Ballot,
    CreateGroupRequest,
    CreateGroupResponse,
    GroupContext,
    GroupView,
    JoinResponse,
    Member,
    MemberProfile,
    MemberView,
)
from app.models.trip import TERMINAL_STATUSES, TripResult
from app.services import group_token
from app.services.accounts import Principal
from app.services.group_merge import fairness, merge_profiles, winner_of
from app.services.group_token import Claims
from app.services.trip_editor import (
    EditConflict,
    EditInvalid,
    EditRefused,
    EditUnavailable,
    TripEditor,
)
from app.services.trip_runner import TripRunner
from app.store import groups as store
from app.store import trips

logger = logging.getLogger("waypoint.groups")


class GroupError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _forbidden(message: str = "That link does not work for this group.") -> GroupError:
    return GroupError(403, message)


def _ev(kind: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "message": message, **extra}


def _members(doc: dict[str, Any]) -> list[Member]:
    return [Member.model_validate(m) for m in doc["members"]]


def _ballots(doc: dict[str, Any]) -> list[Ballot]:
    return [Ballot.model_validate(b) for b in doc.get("ballots", [])]


class GroupService:
    def __init__(
        self,
        db: AsyncDatabase,
        secret: str,
        runner: TripRunner,
        editor: TripEditor,
        tasks: set[asyncio.Task],
        invite_days: int = 30,
        clock_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._db = db
        self._secret = secret
        self._runner = runner
        self._editor = editor
        self._tasks = tasks
        self._invite_ttl = invite_days * 86400
        self._now = clock_fn
        runner.on_group_done = self.plan_finished

    # ---- tokens -------------------------------------------------------------------------

    def _invite(self, group_id: str, nonce: str) -> str:
        return group_token.issue(
            self._secret, Claims("invite", group_id, nonce=nonce), ttl_s=self._invite_ttl
        )

    def _member_token(self, group_id: str, member: Member) -> str:
        kind = "organiser" if member.role == "organiser" else "member"
        return group_token.issue(self._secret, Claims(kind, group_id, member.id))

    async def authenticate(self, group_id: str, token: str) -> tuple[dict[str, Any], Member]:
        """The group and the member a member/organiser token belongs to, or a 403/404."""
        try:
            claims = group_token.verify(self._secret, token)
        except group_token.BadToken:
            raise _forbidden() from None
        if claims.group_id != group_id or claims.kind == "invite" or not claims.member_id:
            raise _forbidden()
        doc = await store.get(self._db, group_id)
        if doc is None:
            raise GroupError(404, "group not found")
        member = next((m for m in _members(doc) if m.id == claims.member_id), None)
        if member is None or (claims.kind == "organiser") != (member.role == "organiser"):
            raise _forbidden()
        return doc, member

    # ---- creating and joining -----------------------------------------------------------

    async def create(self, body: CreateGroupRequest) -> CreateGroupResponse:
        if body.end_date < body.start_date:
            raise GroupError(422, "end_date must not be before start_date")
        group_id, nonce, now = secrets.token_hex(8), secrets.token_hex(4), self._now()
        organiser = Member(id="m1", name=body.name, role="organiser", joined_at=now)
        await store.create(
            self._db,
            {
                "_id": group_id,
                "status": "collecting",
                "created_at": now,
                "updated_at": now,
                "base": {
                    "destination": body.destination,
                    "start_date": body.start_date.isoformat(),
                    "end_date": body.end_date.isoformat(),
                    "pace": body.pace,
                    "free_text": body.free_text,
                },
                "members": [organiser.model_dump(mode="json")],
                "invite_nonce": nonce,
                "trip_id": None,
                "ballots": [],
                "error": None,
            },
        )
        return CreateGroupResponse(
            id=group_id,
            member_id=organiser.id,
            organiser_token=self._member_token(group_id, organiser),
            invite_token=self._invite(group_id, nonce),
        )

    async def join(self, invite: str, name: str) -> JoinResponse:
        try:
            claims = group_token.verify(self._secret, invite)
        except group_token.BadToken:
            raise _forbidden("This invite link is not valid, or it has expired.") from None
        if claims.kind != "invite":
            raise _forbidden("That is not an invite link.")
        name = " ".join(name.split())
        if not name:
            raise GroupError(422, "Please give a name.")
        joined: dict[str, Member] = {}

        def add(doc: dict[str, Any]):
            if claims.nonce != doc["invite_nonce"]:
                raise _forbidden("This invite link was replaced. Ask for the new one.")
            if len(doc["members"]) >= MAX_MEMBERS:
                raise GroupError(409, f"A group holds at most {MAX_MEMBERS} people.")
            member = Member(id=f"m{len(doc['members']) + 1}", name=name, joined_at=self._now())
            doc["members"].append(member.model_dump(mode="json"))
            joined["member"] = member
            return [_ev("joined", f"{name} joined", member_id=member.id)]

        await self._change(claims.group_id, add)
        member = joined["member"]
        return JoinResponse(
            group_id=claims.group_id,
            member_id=member.id,
            member_token=self._member_token(claims.group_id, member),
        )

    async def rotate_invite(self, group_id: str, token: str) -> str:
        doc, member = await self.authenticate(group_id, token)
        self._need_organiser(member)

        def swap(d: dict[str, Any]):
            d["invite_nonce"] = secrets.token_hex(4)
            return [
                _ev("invite_rotated", "A new invite link was made; the old one stopped working")
            ]

        saved = await self._change(group_id, swap)
        return self._invite(group_id, saved["invite_nonce"])

    # ---- profiles -----------------------------------------------------------------------

    async def submit(self, group_id: str, token: str, profile: MemberProfile) -> GroupView:
        _, member = await self.authenticate(group_id, token)

        def put(doc: dict[str, Any]):
            for m in doc["members"]:
                if m["id"] == member.id:
                    again = m["profile"] is not None
                    m["profile"] = profile.model_dump(mode="json")
                    verb = "updated" if again else "submitted"
                    return [
                        _ev(
                            "submitted",
                            f"{member.name} {verb} their preferences",
                            member_id=m["id"],
                        )
                    ]
            raise _forbidden()

        await self._change(group_id, put)
        return await self.view(group_id, token)

    # ---- planning -----------------------------------------------------------------------

    @staticmethod
    def request_for(doc: dict[str, Any], context: GroupContext) -> UserRequest:
        """The ordinary trip request a group plans: the merged profile in the fields the
        planner already knows, plus the profile itself for pick_places."""
        base = doc["base"]
        people = len(context.members)
        budget = round(context.budget_per_person * people, 2) if context.budget_per_person else None
        return UserRequest(
            destination=base["destination"],
            start_date=base["start_date"],
            end_date=base["end_date"],
            interests=list(context.interest_weights),
            pace=base.get("pace"),
            budget=budget,
            must_do=[m.name for m in context.must_dos],
            travellers=min(people, 20),
            free_text=base.get("free_text"),
            group=context,
        )

    async def plan(self, group_id: str, token: str, owner: Principal | None = None) -> str:
        doc, member = await self.authenticate(group_id, token)
        self._need_organiser(member)
        picked: dict[str, GroupContext] = {}

        def begin(d: dict[str, Any]):
            if d["status"] == "planning":
                raise GroupError(409, "The trip is already being planned.")
            context = merge_profiles(_members(d))
            if context is None:
                raise GroupError(409, "Nobody has submitted their preferences yet.")
            picked["context"] = context
            d["status"], d["ballots"], d["error"] = "planning", [], None
            waiting = len(d["members"]) - len(context.members)
            tail = f" ({waiting} still to submit, left out)" if waiting else ""
            return [_ev("planning", f"Planning for {len(context.members)} people{tail}")]

        await self._change(group_id, begin)
        request = self.request_for(doc, picked["context"])
        trip_id = secrets.token_hex(8)
        await trips.create_trip(
            self._db,
            trip_id,
            request.model_dump(mode="json"),
            self._now(),
            group_id=group_id,
            owner_id=owner.user_id if owner else None,
            anon_id=owner.anon_id if owner else None,
        )

        def attach(d: dict[str, Any]):
            d["trip_id"] = trip_id

        await self._change(group_id, attach)
        task = asyncio.create_task(
            self._runner.run(trip_id, request, group_id=group_id), name=f"trip-{trip_id}"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return trip_id

    async def plan_finished(
        self, group_id: str, trip_id: str, status: str, ballots: list[Ballot]
    ) -> None:
        def done(doc: dict[str, Any]):
            if doc.get("trip_id") != trip_id or doc["status"] != "planning":
                return None  # an older plan finishing late
            if status in ("complete", "needs_user_input"):
                doc["status"] = "planned"
                doc["ballots"] = [b.model_dump(mode="json") for b in ballots]
                extra = f", with {len(ballots)} things to vote on" if ballots else ""
                return [_ev("planned", f"The trip is planned{extra}", trip_id=trip_id)]
            doc["status"], doc["error"] = "failed", "Planning failed. The organiser can try again."
            return [_ev("plan_failed", "Planning failed", trip_id=trip_id)]

        await self._change(group_id, done)

    # ---- voting -------------------------------------------------------------------------

    async def vote(self, group_id: str, token: str, ballot_id: str, place_id: str) -> GroupView:
        _, member = await self.authenticate(group_id, token)
        result: dict[str, bool] = {}

        def cast(doc: dict[str, Any]):
            result["claimed"] = False
            ballots = _ballots(doc)
            ballot = next((b for b in ballots if b.id == ballot_id), None)
            if ballot is None:
                raise GroupError(404, "ballot not found")
            if ballot.status != "open":
                raise GroupError(409, "Voting on this one has closed.")
            if place_id not in {o.place_id for o in ballot.options}:
                raise GroupError(422, "That is not one of the options.")
            if not next(m for m in _members(doc) if m.id == member.id).profile:
                raise GroupError(409, "Submit your preferences before voting.")
            ballot.votes[member.id] = place_id
            events = [
                _ev(
                    "voted",
                    f"{member.name} voted on day {ballot.day}",
                    member_id=member.id,
                    ballot_id=ballot.id,
                )
            ]
            voters = [m.id for m in _members(doc) if m.profile]
            if all(v in ballot.votes for v in voters):
                ballot.status, ballot.winner = "closed", winner_of(ballot, voters)
                events.append(_closed_event(ballot))
            doc["ballots"] = [b.model_dump(mode="json") for b in ballots]
            result["claimed"] = (
                all(b.status != "open" for b in ballots) and ballot.status == "closed"
            )
            return events

        await self._change(group_id, cast)
        if result["claimed"]:
            await self.apply(group_id)
        return await self.view(group_id, token)

    async def close_votes(self, group_id: str, token: str) -> GroupView:
        _, member = await self.authenticate(group_id, token)
        self._need_organiser(member)
        result: dict[str, bool] = {}

        def close(doc: dict[str, Any]):
            ballots = _ballots(doc)
            voters = [m.id for m in _members(doc) if m.profile]
            events = []
            for ballot in ballots:
                if ballot.status == "open":
                    ballot.status, ballot.winner = "closed", winner_of(ballot, voters)
                    events.append(_closed_event(ballot))
            result["claimed"] = bool(events)
            doc["ballots"] = [b.model_dump(mode="json") for b in ballots]
            return events

        await self._change(group_id, close)
        if result["claimed"]:
            await self.apply(group_id)
        return await self.view(group_id, token)

    async def apply(self, group_id: str) -> None:
        """Put the winners into the plan: the scheduler and validator re-run with each winner
        fixed in its slot (an added stop on its day and position, a kept stop at its time).
        If the whole set cannot be scheduled, each ballot is tried on its own, so one that does
        not fit does not undo the others."""
        doc = await store.get(self._db, group_id)
        if doc is None or not doc.get("trip_id"):
            return
        trip_id = doc["trip_id"]
        todo = [b for b in _ballots(doc) if b.status == "closed" and b.winner]
        if not todo:
            return

        async def attempt(group: list[Ballot]) -> str | None:
            """None when the edit was saved, else why it was not."""
            ops = [op for b in group for op in _ops_for(b)]
            if not ops:
                return None
            for _ in range(2):  # a conflict means the plan moved on; read it again once
                try:
                    await self._editor.edit(trip_id, ops)
                    return None
                except EditRefused as refused:
                    problem = (
                        refused.rejection.problems[0].message if refused.rejection.problems else ""
                    )
                    return problem or refused.rejection.detail
                except (EditInvalid, EditUnavailable) as exc:
                    return str(exc)
                except EditConflict:
                    continue
            return "The plan was being changed at the same moment."

        outcome: dict[str, str | None] = {}
        failure = await attempt(todo)
        if failure is None:
            outcome = {b.id: None for b in todo}
        else:
            for ballot in todo:
                outcome[ballot.id] = await attempt([ballot])

        def record(d: dict[str, Any]):
            ballots = _ballots(d)
            changed = 0
            for ballot in ballots:
                if ballot.id in outcome and ballot.status == "closed":
                    why = outcome[ballot.id]
                    ballot.status = "applied" if why is None else "failed"
                    ballot.note = why
                    changed += why is None and not _keeps(ballot)
            d["ballots"] = [b.model_dump(mode="json") for b in ballots]
            failed = sum(v is not None for v in outcome.values())
            tail = f"; {failed} could not be fitted in" if failed else ""
            return [
                _ev(
                    "plan_updated",
                    f"Votes applied: {changed} stop(s) changed{tail}",
                    trip_id=trip_id,
                )
            ]

        await self._change(group_id, record)

    # ---- reading ------------------------------------------------------------------------

    async def view(self, group_id: str, token: str) -> GroupView:
        doc, me = await self.authenticate(group_id, token)
        doc = await self._reconcile(doc)
        members = _members(doc)
        context = merge_profiles(members)
        ballots = _ballots(doc)
        fair = []
        trip = await trips.get_trip(self._db, doc["trip_id"]) if doc.get("trip_id") else None
        if trip and trip.get("result") and doc["status"] == "planned":
            result = TripResult.model_validate(trip["result"])
            fair = fairness(
                members, result.days, result.places, _with_winners(result.shortlist, ballots)
            )
        voters = {m.id for m in members if m.profile}
        for ballot in ballots:
            if ballot.status == "open":  # a secret ballot until it closes: only your own vote
                ballot.voted = sorted(set(ballot.votes) & voters)
                ballot.votes = {k: v for k, v in ballot.votes.items() if k == me.id}
        base = doc["base"]
        return GroupView(
            id=doc["_id"],
            status=doc["status"],
            destination=base["destination"],
            start_date=base["start_date"],
            end_date=base["end_date"],
            pace=base.get("pace"),
            you=_member_view(me, me),
            your_profile=me.profile,
            members=[_member_view(m, me) for m in members],
            merged=context,
            trip_id=doc.get("trip_id"),
            fairness=fair,
            ballots=ballots,
            invite_token=(
                self._invite(group_id, doc["invite_nonce"]) if me.role == "organiser" else None
            ),
            last_event=doc["rev"],
            error=doc.get("error"),
        )

    async def _reconcile(self, doc: dict[str, Any]) -> dict[str, Any]:
        """A group left "planning" because the process died before the trip said so: look at the
        trip itself and close the gap."""
        if doc["status"] != "planning" or not doc.get("trip_id"):
            return doc
        trip = await trips.get_trip(self._db, doc["trip_id"])
        if trip is None or trip["status"] not in TERMINAL_STATUSES:
            return doc
        await self.plan_finished(doc["_id"], doc["trip_id"], trip["status"], [])
        return await store.get(self._db, doc["_id"]) or doc

    async def events(self, group_id: str, after: int) -> tuple[list[dict[str, Any]], int]:
        doc = await store.get(self._db, group_id)
        if doc is None:
            return [], after
        return [e for e in doc.get("events", []) if e["seq"] > after], doc["rev"]

    # ---- helpers ------------------------------------------------------------------------

    @staticmethod
    def _need_organiser(member: Member) -> None:
        if member.role != "organiser":
            raise _forbidden("Only the organiser can do that.")

    async def _change(self, group_id: str, apply: store.Change) -> dict[str, Any]:
        try:
            return await store.change(self._db, group_id, apply)
        except LookupError:
            raise GroupError(404, "group not found") from None
        except store.Conflict as exc:
            raise GroupError(409, str(exc)) from exc


def _member_view(member: Member, me: Member) -> MemberView:
    return MemberView(
        id=member.id,
        name=member.name,
        role=member.role,
        submitted=member.profile is not None,
        you=member.id == me.id,
    )


@dataclass
class _Served:
    place_id: str
    serves: list[str]


def _with_winners(shortlist, ballots: list[Ballot]) -> list:
    """The shortlist, plus the members each voted-in stop suits (an added stop has no entry
    that says so, because only the picker fills `serves`)."""
    known = {e.place_id for e in shortlist if e.serves}
    extra = [
        _Served(o.place_id, o.serves)
        for b in ballots
        if b.status == "applied"
        for o in b.options
        if o.place_id == b.winner and not o.current and o.place_id not in known
    ]
    return [*shortlist, *extra]


def _closed_event(ballot: Ballot) -> dict[str, Any]:
    name = next(o.name for o in ballot.options if o.place_id == ballot.winner)
    return _ev("ballot_closed", f"Day {ballot.day}: {name} won", ballot_id=ballot.id)


def _keeps(ballot: Ballot) -> bool:
    return any(o.current and o.place_id == ballot.winner for o in ballot.options)


def _ops_for(ballot: Ballot) -> list[EditOp]:
    """The edit that makes a ballot's winner so. A kept stop is pinned at its time; a new one
    replaces the old on the same day, in the same position."""
    current = next(o for o in ballot.options if o.current)
    if ballot.winner == current.place_id:
        return [PinOp(op="pin", place_id=current.place_id, time=clock.fromisoformat(ballot.start))]
    return [
        RemoveOp(op="remove", place_id=current.place_id),
        AddOp(
            op="add",
            place_id=ballot.winner or "",
            day=ballot.day,
            position=ballot.position,
            duration_min=min(max(ballot.duration_min, 15), 300),
        ),
    ]
