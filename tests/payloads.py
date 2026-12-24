"""Topyou payloads for the tests.

``not_found_sample`` and ``scanned_sample`` are real answers (2026-12-17). The others use the same
envelope and the field names Topyou's own tracking page reads; their values are
made up, because no later parcel has been captured yet.
"""

ACTIVE_CODE = "TYZRB0000000001YQ"
DELIVERED_CODE = "TYZRB0000000002YQ"
NOT_FOUND_CODE = "TYZRB0000000009YQ"


def event(date: str, location: str, record: str) -> dict:
    return {"changeDate": date, "location": location, "record": record}


def scanned_sample(code: str = ACTIVE_CODE) -> dict:
    """The first real answer with an event (2026-12-17), numbers changed."""
    return track(
        code,
        5,
        [
            {
                "id": "1",
                "trackNumber": code,
                "changeDate": "2026/12/17 15:59:31",
                "location": None,
                "record": "Carrier received the shipment ",
                "url": None,
                "status": "5",
                "timeZone": "+08:00",
                "flightNo": None,
            }
        ],
        dCountry="DE",
        weight="0.217",
        transferNo="6121726000001",
        carrierCode="",
    )


def track(code: str, status: int = 0, events: list | None = None, **extra) -> dict:
    return {
        "error": None,
        "success": "true",
        "trackNumber": code,
        "trackInfo": events,
        "dCountry": None,
        "weight": None,
        "status": status,
        "transferNo": None,
        "transferNoUrl": None,
        "carrierCode": None,
        **extra,
    }


def not_found_sample(code: str = NOT_FOUND_CODE) -> dict:
    return track(code)


_FIRST = event("2026-12-17 08:00:00", "Shenzhen", "Received")
_ARRIVED = event("2026-12-22 09:30:00", "Frankfurt", "Arrived")


def active_sample(code: str = ACTIVE_CODE) -> dict:
    return track(code, 20, [_FIRST, _ARRIVED], dCountry="DE")


def problem_sample(code: str = ACTIVE_CODE) -> dict:
    return track(
        code,
        35,
        [_FIRST, _ARRIVED, event("2026-12-23 11:00:00", "Aachen", "Failed")],
        dCountry="DE",
    )


def delivered_sample(code: str = DELIVERED_CODE) -> dict:
    return track(
        code,
        30,
        [_FIRST, event("2026-12-24 14:00:00", "Aachen", "Delivered")],
        dCountry="DE",
    )


def transferred_sample(code: str = ACTIVE_CODE, **extra) -> dict:
    values = {
        "transferNo": "00340434161094000001",
        "carrierCode": "DHL",
        "dCountry": "DE",
        **extra,
    }
    return track(code, values.pop("status", 20), [_FIRST, _ARRIVED], **values)


def envelope(*tracks: dict) -> dict:
    """The real envelope; note ``success`` is a bool outside, a string inside."""
    return {
        "success": True,
        "type": "DataResponse",
        "data": {"error": {"errorCode": "0"}, "success": "true", "tracks": [*tracks]},
    }
