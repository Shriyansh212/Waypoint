import httpx
import pytest

from app.config import Settings
from app.tools import MissingApiKeyError, NotFoundError, ProviderError, geocode


def ok_response(load_fixture):
    return httpx.Response(200, json=load_fixture("geocode_jaipur.1.json"))


def test_retries_server_errors_then_succeeds(run_async, make_client, settings, load_fixture):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) < 3 else ok_response(load_fixture)

    async def go():
        async with make_client(handler) as client:
            return await geocode("Jaipur", client=client, settings=settings)

    assert run_async(go()).name == "Jaipur, Rajasthan, India"
    assert len(calls) == 3  # first try + 2 retries


def test_gives_up_after_two_retries(run_async, make_client, settings):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(500, text="boom")

    async def go():
        async with make_client(handler) as client:
            await geocode("Jaipur", client=client, settings=settings)

    with pytest.raises(ProviderError) as info:
        run_async(go())
    assert len(calls) == 3
    assert info.value.status == 500


def test_retries_timeouts_and_connection_errors(run_async, make_client, settings, load_fixture):
    attempts = []

    def handler(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectTimeout("slow")
        if len(attempts) == 2:
            raise httpx.ConnectError("refused")
        return ok_response(load_fixture)

    async def go():
        async with make_client(handler) as client:
            return await geocode("Jaipur", client=client, settings=settings)

    assert run_async(go()).lat == pytest.approx(26.9154)
    assert len(attempts) == 3


def test_does_not_retry_client_errors(run_async, make_client, settings):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"message": "invalid key"})

    async def go():
        async with make_client(handler) as client:
            await geocode("Jaipur", client=client, settings=settings)

    with pytest.raises(ProviderError) as info:
        run_async(go())
    assert len(calls) == 1
    assert info.value.status == 401


def test_error_messages_never_contain_the_api_key(run_async, make_client, settings):
    def handler(request):
        return httpx.Response(500)

    async def go():
        async with make_client(handler) as client:
            await geocode("Jaipur", client=client, settings=settings)

    with pytest.raises(ProviderError) as info:
        run_async(go())
    assert "test-key" not in str(info.value)


def test_non_json_body_is_a_provider_error(run_async, make_client, settings):
    async def go():
        async with make_client(lambda r: httpx.Response(200, text="<html>")) as client:
            await geocode("Jaipur", client=client, settings=settings)

    with pytest.raises(ProviderError):
        run_async(go())


def test_missing_key_fails_before_any_request(run_async, make_client):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={})

    async def go():
        async with make_client(handler) as client:
            await geocode(
                "Jaipur", client=client, settings=Settings(_env_file=None, geoapify_key="")
            )

    with pytest.raises(MissingApiKeyError):
        run_async(go())
    assert calls == []


def test_geocode_with_no_results_raises_not_found(run_async, make_client, settings):
    async def go():
        handler = lambda r: httpx.Response(200, json={"results": []})  # noqa: E731
        async with make_client(handler) as client:
            await geocode("Nowhereville", client=client, settings=settings)

    with pytest.raises(NotFoundError):
        run_async(go())
