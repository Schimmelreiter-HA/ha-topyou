"""The parcel contract's checks, run over every normalised sample."""

from datetime import UTC, datetime

import pytest

from custom_components.topyou.const import ParcelStatus
from custom_components.topyou.parcels import (
    is_pickup,
    normalize_parcel,
    planned_for_status,
    planned_window,
)

from .payloads import (
    active_sample,
    delivered_sample,
    problem_sample,
    transferred_sample,
)

CANONICAL_KEYS = [
    "carrier",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "status",
    "raw_status",
    "delivered",
    "delivered_at",
    "planned_from",
    "planned_to",
    "pickup",
    "pickup_point",
    "url",
    "weight",
    "dimensions",
    "history",
    "raw",
]


SAMPLES = {
    "delivered": delivered_sample,
    "active": active_sample,
    "problem": problem_sample,
    "transferred": transferred_sample,
    "bare": lambda: {"trackNumber": "X"},
}


@pytest.fixture(params=SAMPLES)
def parcel(request) -> dict:
    return normalize_parcel(SAMPLES[request.param]())


def test_keys_and_order(parcel):
    assert list(parcel) == CANONICAL_KEYS


def test_delivered_follows_status(parcel):
    assert parcel["delivered"] is (parcel["status"] is ParcelStatus.DELIVERED)


def test_delivered_at_only_when_delivered(parcel):
    if not parcel["delivered"]:
        assert parcel["delivered_at"] is None


def test_planned_is_empty(parcel):
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_pickup_is_a_bool_and_the_point_needs_it(parcel):
    assert isinstance(parcel["pickup"], bool)
    assert parcel["pickup_point"] is None


def test_is_pickup_route_flag_wins():
    assert is_pickup(True, ParcelStatus.IN_TRANSIT) is True
    assert is_pickup(None, ParcelStatus.IN_TRANSIT) is False


def test_planned_for_status_empties_done_states():
    for status in (
        ParcelStatus.DELIVERED,
        ParcelStatus.AT_PICKUP_POINT,
        ParcelStatus.RETURNING,
    ):
        assert planned_for_status(status, "a", "b") == (None, None)
    assert planned_for_status(ParcelStatus.IN_TRANSIT, "a", "b") == ("a", "b")


def test_a_moment_ends_at_the_end_of_that_day():
    start, end = planned_window("2099-04-29T13:00:00Z", None, zone=UTC)
    assert start == "2099-04-29T13:00:00Z"
    assert datetime.fromisoformat(end) == datetime(2099, 4, 29, 23, 59, 59, tzinfo=UTC)


def test_a_date_covers_the_whole_day():
    start, end = planned_window("2099-04-29", None, zone=UTC)
    assert datetime.fromisoformat(start) == datetime(2099, 4, 29, tzinfo=UTC)
    assert datetime.fromisoformat(end) == datetime(2099, 4, 29, 23, 59, 59, tzinfo=UTC)
