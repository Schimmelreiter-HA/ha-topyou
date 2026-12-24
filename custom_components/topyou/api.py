"""Topyou public tracking API client.

One keyless endpoint: the JSON call behind Topyou's own tracking page. The
not-found signal lives in the body, never in the HTTP status.
"""

from __future__ import annotations

from typing import Any

import aiohttp

from .const import TRACKING_API_URL


class TopyouApiError(Exception):
    """Raised when a Topyou API call returns an unexpected response."""

    def __init__(self, detail: str) -> None:
        """Store the detail that triggered the error."""
        super().__init__(f"Topyou API request failed: {detail}")
        self.detail = detail


def _is_true(value: Any) -> bool:
    """Read a flag Topyou sends as a string in one place and a bool in another."""
    return str(value).strip().lower() == "true"


class TopyouApiClient:
    """Client for the public Topyou tracking endpoint (no authentication)."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialise the client with an aiohttp session."""
        self._session = session

    async def async_get_parcel(self, tracking_code: str) -> dict[str, Any] | None:
        """Fetch one parcel, or ``None`` while Topyou has nothing to say about it.

        An announced parcel and a mistyped code look the same (``status: 0``
        and every other field null), so this is a normal state, not an error.
        Malformed bodies raise :class:`TopyouApiError`; network errors
        propagate as ``aiohttp.ClientError``.
        """
        async with self._session.post(
            TRACKING_API_URL,
            json={"ids": [tracking_code]},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as response:
            if response.status != 200:
                raise TopyouApiError(f"HTTP {response.status}")
            try:
                payload = await response.json(content_type=None)
            except (aiohttp.ClientError, ValueError) as err:
                raise TopyouApiError(f"unreadable body ({err})") from err

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not _is_true(data.get("success")):
            raise TopyouApiError("unexpected body (no successful data object)")
        tracks = data.get("tracks")
        if not isinstance(tracks, list):
            raise TopyouApiError("unexpected body (no tracks list)")

        for track in tracks:
            if isinstance(track, dict) and track.get("trackNumber") == tracking_code:
                break
        else:
            raise TopyouApiError("the requested code is missing from the answer")

        if not _is_true(track.get("success")) or not any(
            track.get(key) for key in ("status", "trackInfo", "dCountry", "transferNo")
        ):
            return None
        return track
