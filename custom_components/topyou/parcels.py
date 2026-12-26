"""Canonical parcel shape, status mapping and list helpers.

Pure functions only: no I/O and no Home Assistant objects beyond the config
entry's options. The window, sort and filter helpers at the bottom are
suite-wide and kept identical across carriers.
"""

from __future__ import annotations

from collections.abc import Iterable
import contextlib
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry

from .const import (
    CARRIER_UTC_OFFSET_HOURS,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    HISTORY_MAX_EVENTS,
    TRACKING_URL,
    ParcelStatus,
)
from .handoff import carrier_page

_LOGGER = logging.getLogger(__name__)

# The courier's own words, passed on by Topyou, which has no code for these. Not
# "Shipment is out for delivery": that one is a handover between carriers.
_TEXT_RULES: tuple[tuple[re.Pattern[str], ParcelStatus], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), status)
    for pattern, status in (
        (
            r"(driver|associate|courier) is out for delivery"
            r"|(^|, )in delivery\W*$|loaded onto the delivery vehicle",
            ParcelStatus.OUT_FOR_DELIVERY,
        ),
        (
            r"ready for pickup|handed over to pickup parcel shop",
            ParcelStatus.AT_PICKUP_POINT,
        ),
        (r"consignee not present", ParcelStatus.PROBLEM),
    )
)
# Not seen on a real Topyou parcel yet: reported once when it matches.
_UNSEEN_TEXT = re.compile(
    r"(driver|delivery associate) is out for delivery", re.IGNORECASE
)

# Topyou's numeric parcel ``status`` -> canonical ParcelStatus. The codes and
# their labels come from Topyou's own tracking page. There is no code for "out
# for delivery" or "ready for pickup": the national carrier reports those.
_STATUS_MAP: dict[int, ParcelStatus] = {
    0: ParcelStatus.REGISTERED,  # announced, not scanned yet
    5: ParcelStatus.IN_TRANSIT,  # received at the first warehouse
    10: ParcelStatus.IN_TRANSIT,  # left the first warehouse
    13: ParcelStatus.IN_TRANSIT,  # transfer
    15: ParcelStatus.IN_TRANSIT,  # in transit
    20: ParcelStatus.IN_TRANSIT,  # arrived in the destination country
    25: ParcelStatus.IN_TRANSIT,  # customs clearance
    30: ParcelStatus.DELIVERED,
    35: ParcelStatus.PROBLEM,  # delivery exception
    40: ParcelStatus.RETURNING,
}

CARRIER_ZONE = timezone(timedelta(hours=CARRIER_UTC_OFFSET_HOURS))

# Relayed courier scans state +08:00 but are on a UTC clock: labelled ones at any
# time, and after arrival everything that is not one of Topyou's own lines.
_LABELLED_SCAN = re.compile(
    r"(Order Creation|Pick Up|Received|In Transit|Delivery|Delivered|Return[^,]*), "
)
_OWN_LINE = re.compile(r"\s*(Shipment|Carrier) ", re.IGNORECASE)
# Topyou's own wording for something the courier scanned, on the courier's clock.
_OWN_LINE_OF_COURIER = re.compile(
    r"\s*Shipment (is out for delivery|delivered to customer|is undeliverable)",
    re.IGNORECASE,
)
_ARRIVED_STATUS = 20

# Logged once per session, so a chatty parcel does not flood the log.
_unmapped_statuses_logged: set[str] = set()
_unparseable_times_logged: set[str] = set()
_unseen_texts_logged: set[str] = set()


def map_parcel_status(status: object) -> ParcelStatus:
    """Map Topyou's parcel status; an unseen code is ``unknown``, warned once."""
    if status is None:
        return ParcelStatus.UNKNOWN
    try:
        return _STATUS_MAP[int(str(status))]
    except (KeyError, ValueError):
        if str(status) not in _unmapped_statuses_logged:
            _unmapped_statuses_logged.add(str(status))
            _LOGGER.warning("Unrecognised Topyou status %s", status)
        return ParcelStatus.UNKNOWN


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string to an aware datetime, or ``None`` on failure.

    Naive values are treated as UTC so a list always sorts without crashing on
    a mixed set.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _is_courier_scan(event: dict) -> bool:
    """Whether the event is on the courier's clock (UTC) instead of Topyou's."""
    record = str(event.get("record") or "")
    if _LABELLED_SCAN.match(record) or _OWN_LINE_OF_COURIER.match(record):
        return True
    try:
        arrived = int(str(event.get("status"))) >= _ARRIVED_STATUS
    except ValueError:
        return False
    return arrived and not _OWN_LINE.match(record)


def _event_timestamp(event: dict) -> str | None:
    """Return the event's ``changeDate`` as ISO 8601, or ``None``."""
    value = str(event.get("changeDate") or "").strip().replace("/", "-")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        if value not in _unparseable_times_logged:
            _unparseable_times_logged.add(value)
            _LOGGER.warning("Topyou event has an unreadable changeDate %r", value)
        return None
    if parsed.tzinfo is None:
        zone = CARRIER_ZONE
        if _is_courier_scan(event):
            zone = UTC
        elif event.get("timeZone"):
            with contextlib.suppress(ValueError):
                offset = datetime.strptime(str(event["timeZone"]).strip(), "%z")
                zone = offset.tzinfo or CARRIER_ZONE
        parsed = parsed.replace(tzinfo=zone)
    return parsed.isoformat()


def _timeline(raw: dict) -> list[tuple[datetime, str, dict]]:
    """Return ``(moment, iso, event)`` oldest first; undated events are left out."""
    timeline = []
    for event in raw.get("trackInfo") or []:
        if not isinstance(event, dict):
            continue
        timestamp = _event_timestamp(event)
        parsed = parse_iso(timestamp)
        if timestamp is not None and parsed is not None:
            timeline.append((parsed, timestamp, event))
    timeline.sort(key=lambda item: item[0])
    return timeline


def _event_text(event: dict) -> str | None:
    """Return what Topyou wrote about an event, with its place."""
    parts = [str(event.get(key) or "").strip() for key in ("location", "record")]
    return ", ".join(part for part in parts if part) or None


def _event_status(event: dict) -> ParcelStatus | None:
    """Return the canonical status of one event, or ``None`` without a code."""
    if (text_status := _text_status(event)) is not None:
        return text_status
    status = map_parcel_status(event.get("status"))
    return None if status is ParcelStatus.UNKNOWN else status


def _text_status(event: dict) -> ParcelStatus | None:
    """Return the status the courier's words give, or ``None``."""
    record = str(event.get("record") or "")
    if (unseen := _UNSEEN_TEXT.search(record)) is not None:
        phrase = unseen.group().lower()
        if phrase not in _unseen_texts_logged:
            _unseen_texts_logged.add(phrase)
            _LOGGER.warning(
                "Topyou text '%s' decided a parcel's status, which has not been"
                " confirmed on a real parcel yet; please report whether it was right",
                phrase,
            )
    for pattern, status in _TEXT_RULES:
        if pattern.search(record):
            return status
    return None


def _weight_kg(raw: dict) -> float | None:
    """Return the weight in kilograms (checked against a warehouse scale photo)."""
    try:
        return float(raw.get("weight") or 0) or None
    except (TypeError, ValueError):
        return None


def build_history(raw: dict, *, max_events: int = HISTORY_MAX_EVENTS) -> list[dict]:
    """Build the canonical ``history`` list, oldest first, newest kept."""
    return [
        {
            "timestamp": iso,
            "status": _event_status(event),
            "raw_status": _event_text(event),
        }
        for _, iso, event in _timeline(raw)
    ][-max_events:]


def tracking_url(tracking_code: str | None) -> str | None:
    """Return the consumer tracking page with the code filled in."""
    if not tracking_code:
        return None
    return TRACKING_URL.format(tracking_code=tracking_code)


def _moment(value: Any, zone: tzinfo) -> tuple[datetime, bool, str] | None:
    """Return ``(aware datetime, date_only, text)`` for a carrier time, or ``None``.

    A naive time or a bare date gets ``zone``; an aware time keeps its offset
    and, when it came in as a string, its own spelling.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time.min, tzinfo=zone)
        return moment, True, moment.isoformat()
    elif isinstance(value, str) and value:
        try:
            if len(value) == 10:
                moment = datetime.combine(
                    date.fromisoformat(value), time.min, tzinfo=zone
                )
                return moment, True, moment.isoformat()
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo:
            return parsed, False, value
    else:
        return None
    moment = parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)
    return moment, False, moment.isoformat()


def _end_of_day(moment: datetime, zone: tzinfo) -> datetime:
    local = moment.astimezone(zone)
    return datetime.combine(local.date(), time(23, 59, 59), tzinfo=zone)


def planned_window(
    start: Any, end: Any, *, zone: tzinfo
) -> tuple[str | None, str | None]:
    """Return ``(planned_from, planned_to)`` in the canonical window shape.

    ``start`` and ``end`` are ISO strings, dates or datetimes, or ``None``; an
    epoch number must be converted first (see ``to_iso_timestamp``). A window
    keeps both ends. One moment with a time ends at ``23:59:59`` the same local
    day; a date covers ``00:00:00`` to ``23:59:59``; two dates run from the
    first day's start to the last day's end. Equal values are one moment,
    reversed values are swapped, and ``planned_to`` is never set without
    ``planned_from``. ``zone`` is the carrier's own zone: it dates naive times
    and bare dates and decides which day a moment ends on, so a ``Z`` moment
    still ends on the carrier's local day. When nothing is left of that day
    after the moment, there is no ``planned_to``.
    """
    first = _moment(start, zone)
    last = _moment(end, zone)
    if first is None:
        first, last = last, None
    if first is None:
        return None, None

    def closing(moment: tuple[datetime, bool, str]) -> datetime:
        return _end_of_day(moment[0], zone) if moment[1] else moment[0]

    if last is not None and closing(last) < first[0]:
        first, last = last, first
    if last is not None and closing(last) == first[0]:
        last = None

    if last is None:
        end_of_day = _end_of_day(first[0], zone)
        return first[2], end_of_day.isoformat() if end_of_day > first[0] else None
    return first[2], closing(last).isoformat() if last[1] else last[2]


_NO_WINDOW_STATUSES = frozenset(
    {ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING, ParcelStatus.DELIVERED}
)


def planned_for_status(
    status: ParcelStatus, planned_from: str | None, planned_to: str | None
) -> tuple[str | None, str | None]:
    """Empty the delivery window once the parcel is at its destination or done."""
    if status in _NO_WINDOW_STATUSES:
        return None, None
    return planned_from, planned_to


def is_pickup(
    route_flag: bool | None,
    status: ParcelStatus,
    event_statuses: Iterable[ParcelStatus | None] = (),
) -> bool:
    """Whether the delivery route ends at a pickup point.

    The carrier's own route flag wins; otherwise the parcel having reached
    ``AT_PICKUP_POINT`` at any point counts, so the value survives collection.
    """
    if route_flag:
        return True
    return status is ParcelStatus.AT_PICKUP_POINT or any(
        event is ParcelStatus.AT_PICKUP_POINT for event in event_statuses
    )


def normalize_parcel(raw: dict, *, include_history: bool = False) -> dict:
    """Return a carrier-agnostic parcel dict with the payload under ``raw``.

    The keys are the suite's contract: always all of them, in this order, with
    ``None`` for what Topyou does not expose. ``transferNo`` is the national
    carrier's number, so it stays under ``raw`` and is never the barcode.
    """
    barcode = raw.get("trackNumber")
    timeline = _timeline(raw)
    event_statuses = [_event_status(event) for _, _, event in timeline]
    status = map_parcel_status(raw.get("status"))
    if status is ParcelStatus.UNKNOWN and raw.get("status") is not None:
        known = [event for event in event_statuses if event is not None]
        status = known[-1] if known else status
    elif status is ParcelStatus.IN_TRANSIT and timeline:
        status = _text_status(timeline[-1][2]) or status
    delivered = status is ParcelStatus.DELIVERED
    planned_from, planned_to = planned_for_status(status, None, None)

    raw_status = _event_text(timeline[-1][2]) if timeline else None
    if raw_status is None and raw.get("status") is not None:
        raw_status = str(raw["status"])

    return {
        "carrier": "Topyou",
        "barcode": barcode,
        "sender": None,
        "receiver": None,
        "contents": None,
        "status": status,
        "raw_status": raw_status,
        "delivered": delivered,
        "delivered_at": timeline[-1][1] if delivered and timeline else None,
        "planned_from": planned_from,
        "planned_to": planned_to,
        "pickup": is_pickup(None, status, event_statuses),
        "pickup_point": None,
        "url": carrier_page(raw) or tracking_url(barcode),
        "weight": _weight_kg(raw),
        "dimensions": None,
        "history": build_history(raw) if include_history else None,
        "raw": dict(raw),
    }


def sort_parcels_by_ts(
    parcels: list[dict], key_field: str, *, descending: bool = False
) -> list[dict]:
    """Return normalised parcels sorted by the ISO timestamp at ``key_field``.

    The suite's sort contract: incoming/outgoing ascending on ``planned_from``,
    delivered descending on ``delivered_at``. Parcels whose value is missing or
    unparseable always sort to the end, regardless of ``descending``.
    """
    with_ts: list[tuple[datetime, dict]] = []
    without_ts: list[dict] = []
    for parcel in parcels:
        parsed = parse_iso(parcel.get(key_field))
        if parsed is None:
            without_ts.append(parcel)
        else:
            with_ts.append((parsed, parcel))
    with_ts.sort(key=lambda item: item[0], reverse=descending)
    return [parcel for _, parcel in with_ts] + without_ts


def apply_delivered_filter(parcels: list[dict], entry: ConfigEntry) -> list[dict]:
    """Trim the delivered list per the entry's retention option.

    ``parcels`` must already be sorted newest-first. ``days`` keeps deliveries
    from the last N days (an unparseable ``delivered_at`` is kept rather than
    silently dropped); the ``parcels`` type keeps the N most recent. Parcels
    stay *tracked* either way — this only controls what the delivered sensor
    shows.
    """
    options = entry.options
    filter_type = options.get(CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE)
    amount = int(
        options.get(CONF_DELIVERED_FILTER_AMOUNT, DEFAULT_DELIVERED_FILTER_AMOUNT)
    )
    if filter_type == "days":
        cutoff = datetime.now(UTC) - timedelta(days=amount)
        return [
            parcel
            for parcel in parcels
            if (parsed := parse_iso(parcel.get("delivered_at"))) is None
            or parsed >= cutoff
        ]
    return parcels[:amount]
