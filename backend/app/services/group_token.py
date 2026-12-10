"""Signed tokens for group trips. Members have no accounts: a link carries a token instead.

A token is `<payload>.<signature>`: the payload is URL-safe base64 of a small JSON object and
the signature is an HMAC-SHA256 of it under the server's secret, so it cannot be forged or
edited. Three kinds:
  invite     what the organiser shares; lets someone join the group (and nothing else)
  member     what a member gets on joining; lets them read the group, submit and vote
  organiser  the member token of whoever created the group; may also plan and close votes
Invite tokens carry a nonce stored on the group, so rotating it revokes every old invite link.
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Literal

Kind = Literal["invite", "member", "organiser"]


class BadToken(Exception):
    """The token is malformed, forged or expired."""


@dataclass(frozen=True)
class Claims:
    kind: Kind
    group_id: str
    member_id: str | None = None
    nonce: str | None = None  # invites only


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, payload: str) -> str:
    return _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())


def issue(
    secret: str, claims: Claims, *, ttl_s: float | None = None, now: float | None = None
) -> str:
    body: dict[str, object] = {"k": claims.kind, "g": claims.group_id}
    if claims.member_id:
        body["m"] = claims.member_id
    if claims.nonce:
        body["n"] = claims.nonce
    if ttl_s is not None:
        body["x"] = int((time.time() if now is None else now) + ttl_s)
    payload = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    return f"{payload}.{_sign(secret, payload)}"


def verify(secret: str, token: str, *, now: float | None = None) -> Claims:
    try:
        payload, signature = token.split(".")
    except ValueError:
        raise BadToken("malformed token") from None
    if not hmac.compare_digest(signature, _sign(secret, payload)):
        raise BadToken("bad signature")
    try:
        body = json.loads(_unb64(payload))
        kind, group_id = body["k"], body["g"]
    except (ValueError, KeyError, TypeError):
        raise BadToken("malformed token") from None
    if kind not in ("invite", "member", "organiser") or not isinstance(group_id, str):
        raise BadToken("malformed token")
    expires = body.get("x")
    if expires is not None and (time.time() if now is None else now) > expires:
        raise BadToken("expired token")
    return Claims(kind, group_id, body.get("m"), body.get("n"))
