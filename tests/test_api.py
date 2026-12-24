"""Tests for the Topyou API client."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.topyou.api import TopyouApiClient, TopyouApiError

from .payloads import ACTIVE_CODE, active_sample, envelope, not_found_sample, track


def _client(body, status: int = 200) -> TopyouApiClient:
    response = MagicMock(status=status)
    response.json = (
        AsyncMock(side_effect=body)
        if isinstance(body, Exception)
        else AsyncMock(return_value=body)
    )
    session = MagicMock()
    session.post.return_value.__aenter__ = AsyncMock(return_value=response)
    session.post.return_value.__aexit__ = AsyncMock(return_value=False)
    return TopyouApiClient(session)


async def test_returns_the_parcel():
    client = _client(envelope(active_sample()))
    assert await client.async_get_parcel(ACTIVE_CODE) == active_sample()
    assert client._session.post.call_args.kwargs["json"] == {"ids": [ACTIVE_CODE]}


@pytest.mark.parametrize(
    "answer",
    [not_found_sample(ACTIVE_CODE), {**active_sample(), "success": "false"}],
)
async def test_nothing_known_is_none(answer):
    assert await _client(envelope(answer)).async_get_parcel(ACTIVE_CODE) is None


async def test_announced_parcel_is_not_nothing():
    answer = track(ACTIVE_CODE, 0, None, dCountry="DE")
    assert await _client(envelope(answer)).async_get_parcel(ACTIVE_CODE) == answer


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"data": {"success": "false", "tracks": []}},
        {"data": {"success": "true", "tracks": None}},
        envelope(active_sample("SOMETHINGELSE")),
        ValueError("no json"),
    ],
)
async def test_malformed_bodies_raise(body):
    with pytest.raises(TopyouApiError):
        await _client(body).async_get_parcel(ACTIVE_CODE)


async def test_http_error_raises():
    with pytest.raises(TopyouApiError):
        await _client({}, 500).async_get_parcel(ACTIVE_CODE)
