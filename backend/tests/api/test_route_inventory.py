"""A new write endpoint must be put through the ownership tests, or consciously exempted here."""

from app.main import app
from tests.api.test_accounts_api import WRITES

SAFE = {"GET", "HEAD", "OPTIONS"}

# Writes that are not "edit this trip as its owner", each with the test that covers it.
EXEMPT = {
    (
        "POST",
        "/api/trips",
    ): "create: test_creating_a_trip_shows_what_is_left_and_the_limit_stops_the_next",
    ("POST", "/api/trips/{trip_id}/claim"): "test_an_anonymous_trip_belongs_to_its_browser...",
    (
        "POST",
        "/api/trips/{trip_id}/chat",
    ): "proposes only; applying goes through PATCH (test_chat_edit)",
    ("POST", "/api/auth/google"): "sign-in (test_accounts_api)",
    ("POST", "/api/auth/logout"): "sign-out (test_accounts_api)",
}


def test_every_write_under_trips_is_in_the_ownership_matrix_or_exempted():
    covered = {(m, p.replace("{id}", "{trip_id}")) for m, p, _ in WRITES} | set(EXEMPT)
    # the OpenAPI document lists every route however the routers are mounted
    found = {
        (method.upper(), path)
        for path, item in app.openapi()["paths"].items()
        if path.startswith(("/api/trips", "/api/auth"))
        for method in item
        if method.upper() not in SAFE
    }
    assert found - covered == set(), "write endpoint without an ownership test"
    assert covered - found == set(), "the matrix lists an endpoint that no longer exists"
