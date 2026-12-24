"""Constants for the Topyou parcel tracker integration."""

from enum import StrEnum

from homeassistant.const import Platform

DOMAIN = "topyou"


class ParcelStatus(StrEnum):
    """Carrier-agnostic parcel status.

    **Do not extend or rename these members.** Every integration in the parcel
    suite publishes exactly this vocabulary on the ``status`` field of each
    normalised parcel, so cross-carrier automations and the aggregator can
    target ``status: out_for_delivery`` regardless of carrier. Listed in
    roughly the order a parcel moves through.
    """

    REGISTERED = "registered"  # Sender announced the parcel; not handed over yet
    IN_TRANSIT = "in_transit"  # In the carrier's network
    OUT_FOR_DELIVERY = "out_for_delivery"  # On a delivery vehicle today
    AT_PICKUP_POINT = "at_pickup_point"  # Ready to collect at a pickup location
    DELIVERED = "delivered"  # Handed over
    RETURNING = "returning"  # Failed delivery, going back to sender
    PROBLEM = "problem"  # Carrier reports an exception/issue
    UNKNOWN = "unknown"  # Raw status we have not mapped yet


PLATFORMS = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Every optional key the parcel contract defines. CAPABILITIES below must be a
# subset of this — it exists so a typo in CAPABILITIES fails a test instead of
# silently dropping this carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {
        "weight",
        "dimensions",
        "delivery_window",
        "pickup_point",
        "url",
        "history",
        "contents",
    }
)

# Which optional contract fields this carrier populates. Keep in lockstep with
# normalize_parcel(): everything else comes back as ``None`` there.
CAPABILITIES = frozenset({"url", "history", "weight"})

# The JSON endpoint behind Topyou's own tracking page. Keyless; takes
# ``{"ids": [...]}``.
TRACKING_API_URL = "https://track.szty56.com/order/track"
# The page fills its search box from ``track``; the user still has to press search.
TRACKING_URL = "https://track.szty56.com/?track={tracking_code}#/"

# For events that come without their own ``timeZone``.
CARRIER_UTC_OFFSET_HOURS = 8

# Tracked parcels live in the config entry options as a list of
# ``{tracking_code}`` dicts — this carrier has no account or parcel feed, so the
# user enters the codes themselves. Kept as dicts so future per-parcel fields
# slot in without an options migration.
CONF_PARCELS = "parcels"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONTENTS = "contents"

# Delivered-parcels retention: keep delivered parcels visible for the last N
# days, or keep only the N most recent — identical across the suite.
CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# Dynamic, status-driven polling — unconditional, no user-facing interval
# option.
#
# Quiet window: no polling between these local hours except the two anchors
# below, for overnight / end-of-day catch-up.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Cadence while polling is active (minutes). Hot = at least one tracked,
# not-yet-delivered parcel is out_for_delivery within HOT_LOOKAHEAD_HOURS of
# its planned_from (or has no planned_from at all); mid = anything else still
# in flight. This is a barcode-based coordinator (Section 2.1): when every
# tracked parcel is delivered, or nothing is tracked, polling stops entirely
# instead of falling to the mid tier — see coordinator.py's
# ``_hottest_tier_minutes``.
HOT_INTERVAL_MINUTES = 15
# Topyou parcels travel for weeks, so this is slower than the suite's usual 45.
MID_INTERVAL_MINUTES = 120
HOT_LOOKAHEAD_HOURS = 1

# Small, stable per-install offset added to every computed interval so
# different installs don't all hit an anchor or tier boundary at the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7

# Per-parcel status history is opt-in and off by default, identical across the
# suite. Keep it off by default even when — as here — the timeline arrives in
# the same response and costs no extra request: it is a large attribute, and on
# carriers that need a second call per parcel the cost is real.
CONF_INCLUDE_HISTORY = "include_history"
DEFAULT_INCLUDE_HISTORY = False

# Cap each parcel's history to the most recent N events so the attribute stays
# well under HA's ~16 KB state-attribute limit.
HISTORY_MAX_EVENTS = 20

# Passing a parcel on to the national carrier that delivers it.
CONF_HAND_OFF = "hand_off"
DEFAULT_HAND_OFF = True
SERVICE_TRACK_PARCEL = "track_parcel"
SERVICE_UNTRACK_PARCEL = "untrack_parcel"
EVENT_HANDED_OFF = f"{DOMAIN}_parcel_handed_off"
DOCS_CARRIERS_URL = "https://ha-parcel-integrations.github.io/carriers/"

# Integration domain -> (display name, words that name the carrier in
# ``carrierCode`` or in the host of ``transferNoUrl``). Words are compared whole.
HAND_OFF_CARRIERS: dict[str, tuple[str, frozenset[str]]] = {
    "dhl": ("DHL", frozenset({"dhl", "dhlde", "deutschepost"})),
    "dpd": ("DPD", frozenset({"dpd", "dpdde", "dpdgroup"})),
    "gls": ("GLS", frozenset({"gls", "glsde", "glsgroup"})),
    "hermes": (
        "Hermes",
        frozenset({"hermes", "hermesde", "myhermes", "hermesworld"}),
    ),
    "ups": ("UPS", frozenset({"ups", "upsde"})),
    "imile": ("iMile", frozenset({"imile"})),
    "fedex": ("FedEx", frozenset({"fedex"})),
    "postnl": ("PostNL", frozenset({"postnl"})),
    "bpost": ("bpost", frozenset({"bpost"})),
    "laposte": ("La Poste", frozenset({"laposte", "colissimo"})),
    "oesterreichische_post": (
        "Österreichische Post",
        frozenset({"austrianpost", "oesterreichischepost"}),
    ),
    "swiss_post": ("Swiss Post", frozenset({"swisspost"})),
    "poste_italiane": ("Poste Italiane", frozenset({"posteitaliane"})),
    "correos": ("Correos", frozenset({"correos"})),
    "inpost": ("InPost", frozenset({"inpost"})),
    "evri": ("Evri", frozenset({"evri"})),
    "usps": ("USPS", frozenset({"usps"})),
}

# Carriers whose integration is not in any store (ha-imile is a separate project):
# without it there is no Repair issue, and the parcel links to the carrier's page.
CARRIER_PAGES = {"imile": "https://www.imile.com/track?waybillNo={number}"}
