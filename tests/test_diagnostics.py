"""Tests for Topyou diagnostics."""

from unittest.mock import MagicMock

from custom_components.topyou.diagnostics import async_get_config_entry_diagnostics


async def test_diagnostics_redacts_and_counts(hass):
    """Nothing identifying may survive in what users paste into issues."""
    entry = MagicMock()
    entry.options = {"parcels": [{"tracking_code": "TYZRB0000000001YQ"}]}
    entry.runtime_data.coordinator.data = [
        {
            "barcode": "TYZRB0000000001YQ",
            "sender": None,
            "receiver": None,
            "contents": "Running shoes",
            "status": "out_for_delivery",
            "raw": {
                "trackNumber": "TYZRB0000000001YQ",
                "transferNo": "00340434161094000001",
                "dCountry": "DE",
                "trackInfo": [{"location": "Aachen", "record": "Signed by X"}],
            },
        }
    ]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.handoff.handed = {}

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["counts"] == {
        "incoming_active": 1,
        "delivered": 0,
        "skipped_from_fetch": 0,
        "handed_off": 0,
    }
    # tracking codes and payload PII are redacted, at every nesting level
    assert result["entry_options"]["parcels"][0]["tracking_code"] == "**REDACTED**"
    assert result["incoming"][0]["barcode"] == "**REDACTED**"
    assert result["incoming"][0]["contents"] == "**REDACTED**"
    raw = result["incoming"][0]["raw"]
    assert raw["trackNumber"] == raw["transferNo"] == "**REDACTED**"
    assert raw["trackInfo"] == [{"location": "**REDACTED**", "record": "**REDACTED**"}]
    assert result["incoming"][0]["status"] == "out_for_delivery"
    assert raw["dCountry"] == "DE"
