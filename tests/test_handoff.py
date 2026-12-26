"""Tests for receiving parcels from shops and passing them to national carriers."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.core import EVENT_HOMEASSISTANT_STARTED, CoreState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_mock_service,
)

from custom_components.topyou.const import DOMAIN
from custom_components.topyou.handoff import HandOff, hand_off_target, transfer_number

from .payloads import (
    ACTIVE_CODE,
    active_sample,
    delivered_sample,
    scanned_sample,
    transferred_sample,
)

NUMBER = "00340434161094000001"
API = "custom_components.topyou.api.TopyouApiClient.async_get_parcel"


@pytest.fixture
def api():
    with patch(API, new=AsyncMock(return_value=transferred_sample())) as mock:
        yield mock


async def _setup(hass, codes=(ACTIVE_CODE,), **options) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={"parcels": [{"tracking_code": code} for code in codes], **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _refresh(hass, entry):
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


def _carrier_lists(hass, status, *, domain="dhl", number=NUMBER, name="DHL"):
    """Let the carrier's integration list the parcel."""
    entity = er.async_get(hass).async_get_or_create(
        "sensor", domain, "acc_incoming_parcels"
    )
    parcel = {"carrier": name, "barcode": number, "status": status}
    hass.states.async_set(entity.entity_id, "1", {"parcels": [parcel]})
    return parcel


@pytest.mark.parametrize(
    ("raw", "target"),
    [
        ({"transferNo": "123456789012", "carrierCode": "DHL-DE"}, "dhl"),
        ({"transferNo": "123456789012", "carrierCode": "Deutsche Post"}, "dhl"),
        ({"transferNo": "01234567890123", "carrierCode": "dpd_de"}, "dpd"),
        ({"transferNo": "12345678901", "carrierCode": "GLS"}, "gls"),
        # the code names Topyou's line, the number is someone else's
        ({"transferNo": "9400100000000000000000", "carrierCode": "DHL Paket"}, None),
        ({"transferNo": "6121726000001", "carrierCode": "DHL Paket"}, "imile"),
        ({"transferNo": "1", "transferNoUrl": "https://tracking.dpd.de/x"}, "dpd"),
        ({"transferNo": "1", "transferNoUrl": "https://gls-group.eu/x"}, "gls"),
        ({"transferNo": "1", "transferNoUrl": "https://www.myhermes.de/"}, "hermes"),
        ({"transferNo": "1Z999AA10123456784"}, "ups"),
        ({"transferNo": "0034 0434 1610 9400 0001"}, "dhl"),
        ({"transferNo": "LX123456789DE"}, "dhl"),
        ({"transferNo": "LP123456789FR"}, "laposte"),
        ({"transferNo": "LP123456789AT"}, "oesterreichische_post"),
        # a post without a known integration
        ({"transferNo": "LP123456789GB"}, None),
        ({"transferNo": "H1000000000000000001"}, "hermes"),
        ({"transferNo": "6121726000001", "carrierCode": ""}, "imile"),
        # ambiguous or unknown: never guess
        ({"transferNo": "6131726000001"}, None),
        ({"transferNo": "01234567890123"}, None),
        ({"transferNo": "123456789012", "carrierCode": "Acme"}, None),
        ({"transferNo": "123456789012", "carrierCode": "DHL/DPD"}, None),
        ({"transferNo": "1", "transferNoUrl": "http://[bad"}, None),
        ({"carrierCode": "DHL"}, None),
        ({"transferNo": "X1", "trackNumber": "X1", "carrierCode": "DHL"}, None),
    ],
)
def test_target(raw, target):
    assert hand_off_target(raw) == target


def test_an_imile_number_warns_once(caplog):
    for _ in range(2):
        assert hand_off_target({"transferNo": "6121726000001"}) == "imile"
    assert caplog.text.count("by the format of its number only") == 1


def test_transfer_number_is_cleaned():
    assert transfer_number({"transferNo": " 0034-0434 "}) == "00340434"


async def test_parcel_moves_to_the_national_carrier(hass, api, hass_storage):
    calls = async_mock_service(hass, "dhl", "track_parcel")
    events = async_capture_events(hass, "topyou_parcel_handed_off")
    api.return_value = active_sample()
    entry = await _setup(hass)
    await hass.services.async_call(
        DOMAIN,
        "update_contents",
        {"tracking_code": ACTIVE_CODE, "contents": "Cat toy"},
        blocking=True,
    )
    assert len(entry.runtime_data.coordinator.data) == 1

    api.return_value = transferred_sample()
    await _refresh(hass, entry)

    assert [dict(c.data) for c in calls] == [
        {"tracking_code": NUMBER, "contents": "Cat toy"}
    ]
    # the carrier has only the order: Topyou keeps the parcel, as the carrier's
    coordinator = entry.runtime_data.coordinator
    _carrier_lists(hass, "registered")
    await _refresh(hass, entry)
    assert events == []
    assert len(calls) == 1
    assert len(entry.options["parcels"]) == 1
    parcel = coordinator.data[0]
    assert (parcel["carrier"], parcel["barcode"]) == ("DHL", NUMBER)
    assert parcel["contents"] == "Cat toy"
    assert parcel["status"] == "in_transit"

    _carrier_lists(hass, "in_transit")
    await _refresh(hass, entry)
    assert entry.options["parcels"] == []
    assert coordinator.data == []
    assert coordinator.contents_store.get(ACTIVE_CODE) is None
    assert events[0].data["new_carrier"] == "dhl"
    assert events[0].data["new_tracking_code"] == NUMBER
    assert events[0].data["contents"] == "Cat toy"
    # nothing left to follow: polling rests and nothing is handed over twice
    await _refresh(hass, entry)
    assert coordinator.update_interval is None
    assert len(calls) == 1


async def test_refusal_keeps_the_parcel_and_is_tried_again(hass, api, caplog):
    answers = [ServiceValidationError("unknown parcel"), HomeAssistantError("down")]
    taken = []

    async def _track(call):
        if answers:
            raise answers.pop(0)
        taken.append(call.data["tracking_code"])

    hass.services.async_register("dhl", "track_parcel", _track)
    entry = await _setup(hass)
    assert len(entry.runtime_data.coordinator.data) == 1
    await _refresh(hass, entry)
    assert len(entry.runtime_data.coordinator.data) == 1
    assert caplog.text.count("did not accept") == 1
    await _refresh(hass, entry)
    assert taken == [NUMBER]
    assert entry.runtime_data.coordinator.data[0]["barcode"] == NUMBER


async def test_missing_integration_raises_an_issue_until_it_is_there(hass, api):
    entry = await _setup(hass)
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "carrier_not_set_up_dhl")
    assert len(entry.runtime_data.coordinator.data) == 1
    calls = async_mock_service(hass, "dhl", "track_parcel")
    await _refresh(hass, entry)
    assert len(calls) == 1
    assert registry.async_get_issue(DOMAIN, "carrier_not_set_up_dhl") is None


async def test_a_parcel_still_in_china_stays(hass, api, caplog):
    """The courier's number is there from the first scan on."""
    calls = async_mock_service(hass, "imile", "track_parcel")
    api.return_value = scanned_sample()
    entry = await _setup(hass)
    coordinator = entry.runtime_data.coordinator
    assert calls == []
    assert coordinator.data[0]["url"].startswith("https://track.szty56.com/")
    api.return_value = {**scanned_sample(), "status": 20}
    await _refresh(hass, entry)
    assert calls[0].data["tracking_code"] == "6121726000001"
    parcel = coordinator.data[0]
    assert (parcel["carrier"], parcel["barcode"]) == ("iMile", "6121726000001")


async def test_imile_without_its_integration_is_no_repair_case(hass, api, caplog):
    api.return_value = {**scanned_sample(), "status": 20}
    entry = await _setup(hass)
    parcel = entry.runtime_data.coordinator.data[0]
    assert parcel["url"] == "https://www.imile.com/track?waybillNo=6121726000001"
    assert not ir.async_get(hass).issues
    assert "not recognised" not in caplog.text


async def test_switched_off(hass, api):
    calls = async_mock_service(hass, "dhl", "track_parcel")
    entry = await _setup(hass, hand_off=False)
    assert calls == []
    assert len(entry.runtime_data.coordinator.data) == 1
    assert entry.runtime_data.coordinator.hand_off_pending is False


async def test_delivered_and_unrecognised_parcels_stay(hass, api, caplog):
    api.side_effect = lambda code: (
        {**delivered_sample(code), "transferNo": NUMBER, "carrierCode": "DHL"}
        if code == "DONE"
        else transferred_sample(code, transferNo="1", carrierCode="Acme")
    )
    calls = async_mock_service(hass, "dhl", "track_parcel")
    entry = await _setup(hass, ("DONE", "OPEN"))
    await _refresh(hass, entry)
    assert calls == []
    assert len(entry.options["parcels"]) == 2
    assert caplog.text.count("carrierCode=Acme") == 1


async def test_waits_for_start_up(hass, api):
    hass.set_state(CoreState.starting)
    entry = await _setup(hass)
    calls = async_mock_service(hass, "dhl", "track_parcel")
    assert len(entry.runtime_data.coordinator.data) == 1
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _refresh(hass, entry)
    assert len(calls) == 1


async def test_shop_hands_over_untracks_and_tracks_again(hass, api):
    """What ha-amazon does: track with contents, later untrack the old code."""
    tracked = async_mock_service(hass, "dhl", "track_parcel")
    untracked = async_mock_service(hass, "dhl", "untrack_parcel")
    entry = await _setup(hass, ())
    data = {"tracking_code": ACTIVE_CODE, "contents": "Cat toy"}
    await hass.services.async_call(DOMAIN, "track_parcel", data, blocking=True)
    await hass.async_block_till_done()
    await _refresh(hass, entry)
    assert [c.data["contents"] for c in tracked] == ["Cat toy"]
    handoff = entry.runtime_data.coordinator.handoff
    assert handoff.handed[ACTIVE_CODE]["domain"] == "dhl"

    code = {"tracking_code": ACTIVE_CODE}
    await hass.services.async_call(DOMAIN, "untrack_parcel", code, blocking=True)
    assert [c.data["tracking_code"] for c in untracked] == [NUMBER]
    assert handoff.handed == {}
    # a code that never moved on reaches no other carrier
    await hass.services.async_call(DOMAIN, "untrack_parcel", code, blocking=True)
    assert len(untracked) == 1


async def test_refused_untrack_is_logged(hass, api, caplog):
    async_mock_service(hass, "dhl", "track_parcel")
    hass.services.async_register(
        "dhl", "untrack_parcel", AsyncMock(side_effect=HomeAssistantError("no"))
    )
    entry = await _setup(hass)
    assert ACTIVE_CODE in entry.runtime_data.coordinator.handoff.handed
    await hass.services.async_call(
        DOMAIN, "untrack_parcel", {"tracking_code": ACTIVE_CODE}, blocking=True
    )
    assert "did not untrack" in caplog.text


async def test_old_hand_offs_are_forgotten(hass, hass_storage):
    def handed(days):
        since = dt_util.utcnow() - timedelta(days=days)
        return {"domain": "dhl", "tracking_code": "1", "since": since.isoformat()}

    hass_storage["topyou.hand_off.e1"] = {
        "version": 1,
        "data": {"handed": {"OLD": handed(91), "NEW": handed(1)}},
    }
    handoff = HandOff(hass, "e1")
    await handoff.async_load()
    assert list(handoff.handed) == ["NEW"]


async def test_removing_the_entry_removes_the_store(hass, api, hass_storage):
    async_mock_service(hass, "dhl", "track_parcel")
    entry = await _setup(hass)
    assert f"topyou.hand_off.{entry.entry_id}" in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    assert f"topyou.hand_off.{entry.entry_id}" not in hass_storage


async def test_the_carriers_event_ends_the_wait_at_once(hass, api):
    async_mock_service(hass, "dhl", "track_parcel")
    entry = await _setup(hass)
    coordinator = entry.runtime_data.coordinator
    parcel = _carrier_lists(hass, "registered")
    for data in (
        parcel,
        {**parcel, "status": "in_transit", "barcode": "OTHER"},
    ):
        hass.bus.async_fire("dhl_parcel_status_changed", data)
        await hass.async_block_till_done()
        assert len(coordinator.data) == 1
    # another carrier with the same number is not ours
    hass.bus.async_fire("ups_parcel_delivered", {**parcel, "status": "delivered"})
    await hass.async_block_till_done()
    assert len(coordinator.data) == 1

    # fired before the carrier's sensor is written
    hass.bus.async_fire("dhl_parcel_status_changed", {**parcel, "status": "in_transit"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert coordinator.data == []
    assert entry.options["parcels"] == []


async def test_the_new_number_is_no_new_parcel(hass, api):
    """The barcode changes with the hand-off; that must not look like an arrival."""
    async_mock_service(hass, "dhl", "track_parcel")
    api.return_value = active_sample()
    entry = await _setup(hass)
    registered = async_capture_events(hass, "topyou_parcel_registered")
    changed = async_capture_events(hass, "topyou_parcel_status_changed")
    api.return_value = transferred_sample()
    await _refresh(hass, entry)
    await _refresh(hass, entry)
    assert entry.runtime_data.coordinator.data[0]["barcode"] == NUMBER
    assert registered == []
    assert changed == []


async def test_waiting_survives_a_restart_and_the_switch(hass, api):
    calls = async_mock_service(hass, "dhl", "track_parcel")
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "hand_off": False}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    assert coordinator.data[0]["barcode"] == NUMBER
    assert coordinator.hand_off_pending is True
    assert len(calls) == 1
    _carrier_lists(hass, "out_for_delivery")
    await _refresh(hass, entry)
    assert coordinator.data == []


async def test_services_take_the_carriers_number_while_waiting(hass, api):
    async_mock_service(hass, "dhl", "track_parcel")
    untracked = async_mock_service(hass, "dhl", "untrack_parcel")
    entry = await _setup(hass)
    coordinator = entry.runtime_data.coordinator
    for contents in ("Cat toy", "Ball"):
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {"tracking_code": NUMBER, "contents": contents},
            blocking=True,
        )
        assert coordinator.data[0]["contents"] == contents
    await hass.services.async_call(
        DOMAIN, "untrack_parcel", {"tracking_code": NUMBER}, blocking=True
    )
    await hass.async_block_till_done()
    assert [c.data["tracking_code"] for c in untracked] == [NUMBER]
    assert entry.options["parcels"] == []
    assert coordinator.contents_store.get(ACTIVE_CODE) is None
