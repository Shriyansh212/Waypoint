"""Accounts, sessions and the generation allowance (Phase 10.6)."""

from datetime import date, datetime

from pydantic import BaseModel


class User(BaseModel):
    id: str
    email: str
    name: str | None = None


class Quota(BaseModel):
    """How many trip generations are left today (UTC). Planning a trip or a group costs one."""

    limit: int
    used: int
    remaining: int
    resets_at: datetime


class Me(BaseModel):
    user: User | None  # None: browsing anonymously
    quota: Quota | None  # None: this server does not limit generations
    sign_in: bool  # False when this server has no Google client id configured


class AuthConfig(BaseModel):
    google_client_id: str | None


class GoogleLogin(BaseModel):
    credential: str  # the ID token Google's button hands to the page


class TripListItem(BaseModel):
    id: str
    status: str
    destination: str | None
    start_date: date | None
    end_date: date | None
    created_at: datetime
    group_id: str | None = None
