"""The daily generation allowance, as the API reports it."""

from datetime import datetime

from pydantic import BaseModel


class Quota(BaseModel):
    """How many trip generations are left today (UTC). Planning a trip or a group costs one."""

    limit: int
    used: int
    remaining: int
    resets_at: datetime
