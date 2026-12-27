"""Tests for the Topyou parcel mapping and the suite-wide list helpers."""

from datetime import UTC, datetime, timedelta

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.topyou.const import (
    CAPABILITIES,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DOMAIN,
    HISTORY_MAX_EVENTS,
    KNOWN_CAPABILITIES,
    ParcelStatus,
)
from custom_components.topyou.parcels import (
    apply_delivered_filter,
    build_history,
    map_parcel_status,
    normalize_parcel,
    parse_iso,
    sort_parcels_by_ts,
    tracking_url,
)

from .payloads import (
    active_sample,
    delivered_sample,
    event,
    scanned_sample,
    track,
    transferred_sample,
)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (0, ParcelStatus.REGISTERED),
        (5, ParcelStatus.IN_TRANSIT),
        ("10", ParcelStatus.IN_TRANSIT),
        (13, ParcelStatus.IN_TRANSIT),
        (15, ParcelStatus.IN_TRANSIT),
        (20, ParcelStatus.IN_TRANSIT),
        (25, ParcelStatus.IN_TRANSIT),
        (30, ParcelStatus.DELIVERED),
        (35, ParcelStatus.PROBLEM),
        (40, ParcelStatus.RETURNING),
        (None, ParcelStatus.UNKNOWN),
    ],
)
def test_status_map(status, expected):
    assert map_parcel_status(status) is expected


def test_unknown_status_warns_once(caplog):
    assert map_parcel_status(99) is ParcelStatus.UNKNOWN
    assert map_parcel_status(99) is ParcelStatus.UNKNOWN
    assert map_parcel_status("x") is ParcelStatus.UNKNOWN
    assert caplog.text.count("Unrecognised Topyou status 99") == 1


def test_parse_iso():
    assert parse_iso("2026-05-01T10:00:00Z").tzinfo is not None
    assert parse_iso("2026-05-01T10:00:00").tzinfo is UTC
    assert parse_iso("nonsense") is None
    assert parse_iso(None) is None


def test_delivered_parcel():
    parcel = normalize_parcel(delivered_sample())
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-12-24T14:00:00+08:00"
    assert parcel["raw_status"] == "Aachen, Delivered"
    assert parcel["history"] is None


def test_newest_event_is_found_in_any_order():
    raw = active_sample()
    raw["trackInfo"] = raw["trackInfo"][::-1]
    assert normalize_parcel(raw)["raw_status"] == "Frankfurt, Arrived"


def test_placeholder_is_unknown():
    parcel = normalize_parcel({"trackNumber": "X"})
    assert parcel["barcode"] == "X"
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] is None


def test_status_code_stands_in_without_events():
    parcel = normalize_parcel(track("X", 30))
    assert parcel["raw_status"] == "30"
    assert parcel["delivered_at"] is None


def test_national_number_is_never_the_barcode():
    parcel = normalize_parcel(transferred_sample("X"))
    assert parcel["barcode"] == "X"
    assert parcel["raw"]["transferNo"] == "00340434161094000001"


def test_history_is_sorted_capped_and_skips_bad_events(caplog):
    good = [event(f"2026-12-01 10:{i:02}", "A", str(i)) for i in range(30)]
    raw = {"trackInfo": [*good[::-1], "junk", event("", "", ""), event("??", "", "")]}
    history = build_history(raw)
    assert build_history(raw) == history
    assert len(history) == HISTORY_MAX_EVENTS
    assert history[-1] == {
        "timestamp": "2026-12-01T10:29:00+08:00",
        "status": None,
        "raw_status": "A, 29",
    }
    assert caplog.text.count("unreadable changeDate") == 1
    assert build_history({}) == []


def test_an_offset_in_the_event_wins():
    raw = {"trackInfo": [event("2026-12-01T10:00:00+01:00", "", "x")]}
    assert build_history(raw)[0]["timestamp"] == "2026-12-01T10:00:00+01:00"


def test_the_first_real_scan():
    parcel = normalize_parcel(scanned_sample("X"), include_history=True)
    assert parcel["status"] is ParcelStatus.IN_TRANSIT
    assert parcel["raw_status"] == "Carrier received the shipment"
    assert parcel["weight"] == 0.217
    assert parcel["url"] == "https://track.szty56.com/?track=X#/"
    assert parcel["history"] == [
        {
            "timestamp": "2026-12-17T15:59:31+08:00",
            "status": ParcelStatus.IN_TRANSIT,
            "raw_status": "Carrier received the shipment",
        }
    ]


def test_the_event_time_zone_is_used():
    late = {**event("2026/12/24 14:00:00", "", "x"), "timeZone": "+01:00"}
    odd = {**late, "timeZone": "Berlin"}
    stamps = [build_history({"trackInfo": [e]})[0]["timestamp"] for e in (late, odd)]
    assert stamps == ["2026-12-24T14:00:00+01:00", "2026-12-24T14:00:00+08:00"]


@pytest.mark.parametrize(
    ("record", "status"),
    [
        ("The driver is out for delivery", ParcelStatus.OUT_FOR_DELIVERY),
        (
            "Delivery, Our delivery associate is out for delivery.",
            ParcelStatus.OUT_FOR_DELIVERY,
        ),
        ("Courier is out for delivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("In delivery", ParcelStatus.OUT_FOR_DELIVERY),
        (
            "The shipment has been loaded onto the delivery vehicle",
            ParcelStatus.OUT_FOR_DELIVERY,
        ),
        ("Ready For Pickup", ParcelStatus.AT_PICKUP_POINT),
        (
            "Parcel was handed over to Pickup parcel shop",
            ParcelStatus.AT_PICKUP_POINT,
        ),
        ("consignee not present", ParcelStatus.PROBLEM),
        (
            "Delivery, Delivery attempt finished, return to Local logistics"
            " company warehouse",
            ParcelStatus.PROBLEM,
        ),
        ("Parcel was not picked up", ParcelStatus.PROBLEM),
        ("In delivery area", ParcelStatus.IN_TRANSIT),
        ("Shipment is out for delivery", ParcelStatus.IN_TRANSIT),
    ],
)
def test_the_couriers_words_refine_the_status(record, status):
    raw = track("X", 20, [event("2026/12/24 08:00:00", "", record)])
    assert normalize_parcel(raw)["status"] is status
    raw["trackInfo"].append(event("2026/12/24 12:00:00", "", "Signed"))
    assert normalize_parcel({**raw, "status": 30})["delivered"] is True


@pytest.mark.parametrize(
    ("record", "status", "offset"),
    [
        # Topyou's own lines: China time
        ("Carrier received the shipment ", "5", "+08:00"),
        ("Shipment arrived in the destination country ", "20", "+08:00"),
        ("Shipment completed the customs clearance process", "20", "+08:00"),
        ("Departed from the warehouse", "10", "+08:00"),
        ("Arrived in destination country/region", "20", "+08:00"),
        (
            "The destination port cargo terminal notifies the delivery",
            "20",
            "+08:00",
        ),
        ("Import clearance success", "20", "+08:00"),
        ("Parcel in transit", "20", "+08:00"),
        ("Customs clearance warehouse entry", "20", "+08:00"),
        ("Customs clearance warehouse outbound", "20", "+08:00"),
        ("Cargo handling completed, awaiting final delivery", "20", "+08:00"),
        # the courier's scans: UTC, whatever the number looks like
        ("Delivery, Your order has arrived at X", None, "+00:00"),
        ("Votre colis est arrivé en France", "20", "+00:00"),
        ("In delivery", 20, "+00:00"),
        ("Shipment is out for delivery", "20", "+00:00"),
        ("Shipment delivered to customer", "30", "+00:00"),
    ],
)
def test_the_scan_text_decides_the_clock(record, status, offset):
    scan = {
        **event("2026/12/22 09:00:00", "", record),
        "timeZone": "+08:00",
        "status": status,
    }
    stamp = build_history({"trackInfo": [scan]})[0]["timestamp"]
    assert stamp == f"2026-12-22T09:00:00{offset}"


def test_unmapped_status_takes_the_newest_known_event(caplog):
    known = {**event("2026/12/22 09:00:00", "", "Arrived"), "status": "20"}
    odd = {**event("2026/12/23 09:00:00", "", "Hm"), "status": "99"}
    assert normalize_parcel(track("X", 99, [known, odd]))["status"] is (
        ParcelStatus.IN_TRANSIT
    )
    assert normalize_parcel(track("X", 99, [odd]))["status"] is ParcelStatus.UNKNOWN
    assert caplog.text.count("Unrecognised Topyou status 99") == 1


def test_a_visit_to_a_pickup_point_is_remembered():
    shop = event("2026/12/22 09:00:00", "", "Ready For Pickup")
    later = event("2026/12/23 09:00:00", "", "Signed")
    assert normalize_parcel(track("X", 30, [shop, later]))["pickup"] is True


def test_odd_weights():
    assert normalize_parcel(track("X", weight="heavy"))["weight"] is None
    assert normalize_parcel(track("X", weight="0"))["weight"] is None


def test_tracking_url():
    assert tracking_url("X") == "https://track.szty56.com/?track=X#/"
    assert tracking_url(None) is None


# ---------------------------------------------------------------------------
# sort_parcels_by_ts
# ---------------------------------------------------------------------------


def test_sort_parcels_ascending_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "planned_from": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "planned_from": None},
        {"barcode": "c", "planned_from": "2026-05-01T10:00:00Z"},
    ]
    ordered = [p["barcode"] for p in sort_parcels_by_ts(parcels, "planned_from")]
    assert ordered == ["c", "a", "b"]


def test_sort_parcels_descending_still_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "delivered_at": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "delivered_at": "nonsense"},
        {"barcode": "c", "delivered_at": "2026-05-01T10:00:00Z"},
    ]
    ordered = [
        p["barcode"]
        for p in sort_parcels_by_ts(parcels, "delivered_at", descending=True)
    ]
    assert ordered == ["a", "c", "b"]


# ---------------------------------------------------------------------------
# apply_delivered_filter
# ---------------------------------------------------------------------------


def _entry(filter_type: str, amount: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_DELIVERED_FILTER_TYPE: filter_type,
            CONF_DELIVERED_FILTER_AMOUNT: amount,
        },
        unique_id=DOMAIN,
    )


def _delivered_pair() -> list[dict]:
    now = datetime.now(UTC)
    return [
        {"barcode": "RECENT", "delivered_at": (now - timedelta(days=1)).isoformat()},
        {"barcode": "OLD", "delivered_at": (now - timedelta(days=30)).isoformat()},
    ]


def test_delivered_filter_by_days():
    kept = apply_delivered_filter(_delivered_pair(), _entry("days", 7))
    assert [p["barcode"] for p in kept] == ["RECENT"]


def test_delivered_filter_by_count():
    parcels = _delivered_pair()
    assert apply_delivered_filter(parcels, _entry("parcels", 1)) == parcels[:1]


def test_delivered_filter_keeps_unparseable_timestamp():
    """Better to show a parcel with a broken date than to silently drop it."""
    parcels = [{"barcode": "WEIRD", "delivered_at": "nonsense"}]
    assert apply_delivered_filter(parcels, _entry("days", 7)) == parcels


def test_capabilities_are_known_values():
    """A typo here would silently misreport this carrier on the docs site."""
    assert CAPABILITIES <= KNOWN_CAPABILITIES


def test_capabilities_are_url_and_history_only():
    assert {"url", "history", "weight"} == CAPABILITIES
    assert "contents" in KNOWN_CAPABILITIES
    assert "contents" not in CAPABILITIES
