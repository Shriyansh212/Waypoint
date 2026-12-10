"""Who is calling. There are no accounts: a browser is identified by an httpOnly cookie."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    anon_id: str | None = None
    ip: str = ""
