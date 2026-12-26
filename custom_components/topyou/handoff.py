"""Pass parcels on to the national carrier that delivers them.

Once Topyou names the carrier's own number (``transferNo``), that carrier's
integration knows more than Topyou: the delivery window, the pickup point, the
live position. The parcel is given to its ``track_parcel`` action.

Topyou still has news after that, such as customs clearance, while the carrier
only knows the order. So the parcel stays here until the carrier has scanned it,
listed under the carrier's name and number: whoever adds up the parcels of
several integrations then sees one parcel, not two.

The other direction needs nothing in this module: shops such as Amazon hand
their parcels to ``topyou.track_parcel``, see :mod:`.services`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    CARRIER_PAGES,
    CONF_CONTENTS,
    CONF_TRACKING_CODE,
    DOCS_CARRIERS_URL,
    DOMAIN,
    HAND_OFF_CARRIERS,
    SERVICE_TRACK_PARCEL,
    SERVICE_UNTRACK_PARCEL,
    ParcelStatus,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
FORGET_AFTER = timedelta(days=90)

# vol.Invalid: an older carrier release whose schema lacks one of the fields.
_REFUSALS = (HomeAssistantError, vol.Invalid, aiohttp.ClientError, TimeoutError)

# Only number formats that belong to a single carrier. DPD, GLS and Hermes also
# use plain digit runs that overlap, so those need Topyou to name the carrier.
_NUMBER_FORMATS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"1Z[0-9A-Z]{16}"), "ups"),
    (re.compile(r"00340434\d{12}"), "dhl"),
    # Postal numbers: the last two letters are the country whose post delivers.
    (re.compile(r"[A-Z]{2}\d{9}AT"), "oesterreichische_post"),
    (re.compile(r"[A-Z]{2}\d{9}BE"), "bpost"),
    (re.compile(r"[A-Z]{2}\d{9}CH"), "swiss_post"),
    (re.compile(r"[A-Z]{2}\d{9}DE"), "dhl"),
    (re.compile(r"[A-Z]{2}\d{9}ES"), "correos"),
    (re.compile(r"[A-Z]{2}\d{9}FR"), "laposte"),
    (re.compile(r"[A-Z]{2}\d{9}IT"), "poste_italiane"),
    (re.compile(r"[A-Z]{2}\d{9}NL"), "postnl"),
    (re.compile(r"[A-Z]{2}\d{9}US"), "usps"),
    (re.compile(r"H\d{19}"), "hermes"),
    # 6, the date as MMDDYY, six digits; Topyou names no carrier for these.
    (re.compile(r"6(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{8}"), "imile"),
)


# What a number must look like before Topyou's ``carrierCode`` is believed.
_PLAUSIBLE_NUMBERS: dict[str, re.Pattern[str]] = {
    "dhl": re.compile(r"\d{12}|\d{20}|JJD\w+"),
    "dpd": re.compile(r"\d{14}"),
    "gls": re.compile(r"\d{11,12}|[A-Z0-9]{8}"),
    "hermes": re.compile(r"\d{14}|\d{16}"),
}

# Arrived in the destination country, customs clearance, delivery exception.
_ARRIVED_STATUSES = frozenset({"20", "25", "35"})


# Logged once per session.
_guesses_logged: set[str] = set()

# What a carrier shows for a parcel it has not seen yet.
_NOT_SCANNED = frozenset({None, ParcelStatus.REGISTERED, ParcelStatus.UNKNOWN})


def _clean_number(value: object) -> str:
    """Return a tracking code in capitals, without separators."""
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def transfer_number(raw: dict[str, Any]) -> str | None:
    """Return the national carrier's number, or ``None`` before the handover."""
    number = _clean_number(raw.get("transferNo"))
    return number if number and number != raw.get("trackNumber") else None


def _named_carrier(text: str) -> str | None:
    """Return the domain whose carrier ``text`` names, when it is only one."""
    words = set(re.split(r"[^a-z0-9]+", text.lower()))
    # "Deutsche Post", "DHL-DE": also compare the text without separators.
    words.add(re.sub(r"[^a-z0-9]+", "", text.lower()))
    found = {
        domain for domain, (_, names) in HAND_OFF_CARRIERS.items() if names & words
    }
    return found.pop() if len(found) == 1 else None


def hand_off_target(raw: dict[str, Any]) -> str | None:
    """Return the integration domain of the delivering carrier, if certain.

    The host of the carrier link wins, then a number format only one carrier
    uses. ``carrierCode`` comes last: it can name Topyou's shipping line instead
    of the courier (a parcel of "DHL Paket" was delivered by USPS), so it only
    counts when the number looks like one of that carrier's.
    """
    number = transfer_number(raw)
    if number is None:
        return None
    try:
        host = urlsplit(str(raw.get("transferNoUrl") or "")).hostname or ""
    except ValueError:
        host = ""
    if target := _named_carrier(host):
        return target
    for pattern, domain in _NUMBER_FORMATS:
        if pattern.fullmatch(number):
            if domain == "imile" and domain not in _guesses_logged:
                _guesses_logged.add(domain)
                _LOGGER.warning(
                    "Took a parcel for iMile by the format of its number only;"
                    " please report it if another carrier delivers it"
                )
            return domain
    target = _named_carrier(str(raw.get("carrierCode") or ""))
    plausible = _PLAUSIBLE_NUMBERS.get(target or "")
    return target if plausible and plausible.fullmatch(number) else None


def has_arrived(raw: dict[str, Any]) -> bool:
    """Whether the parcel is in the destination country.

    Topyou knows the courier's number from the first scan in China on. Until the
    parcel has landed, only Topyou has anything to tell about it.
    """
    return str(raw.get("status")) in _ARRIVED_STATUSES


def carrier_page(raw: dict[str, Any]) -> str | None:
    """Return the carrier's own page for a parcel no integration can take."""
    if not has_arrived(raw):
        return None
    page = CARRIER_PAGES.get(hand_off_target(raw) or "")
    return page.format(number=transfer_number(raw)) if page else None


def issue_id(domain: str) -> str:
    """One Repair issue per missing carrier integration."""
    return f"carrier_not_set_up_{domain}"


def async_clear_issues(hass: HomeAssistant) -> None:
    """Drop every carrier issue."""
    for domain in HAND_OFF_CARRIERS:
        ir.async_delete_issue(hass, DOMAIN, issue_id(domain))


class HandOff:
    """Makes the hand-off calls and remembers where each parcel went."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialise; :meth:`async_load` reads the stored state."""
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.hand_off.{entry_id}"
        )
        # Topyou code -> {"domain", "tracking_code", "since"}
        self.handed: dict[str, dict[str, str]] = {}
        self._warned: set[str] = set()
        # Topyou codes whose carrier reported a scan of its own on the event bus.
        self._scanned: set[str] = set()

    async def async_load(self) -> None:
        """Read the stored state and forget old hand-offs."""
        stored = await self._store.async_load() or {}
        cutoff = dt_util.utcnow() - FORGET_AFTER
        self.handed = {
            code: handed
            for code, handed in stored.get("handed", {}).items()
            if (since := dt_util.parse_datetime(handed["since"])) is None
            or since >= cutoff
        }

    async def async_remove(self) -> None:
        """Delete the stored state when the entry is removed."""
        await self._store.async_remove()

    async def _save(self) -> None:
        await self._store.async_save({"handed": self.handed})

    def _warn_once(self, code: str, message: str, *args: object) -> None:
        if code not in self._warned:
            self._warned.add(code)
            _LOGGER.warning(message, *args)

    async def async_hand_off(self, parcel: dict[str, Any]) -> dict[str, str] | None:
        """Hand one parcel over; return where it went, or ``None`` if refused.

        A refusal is tried again on every later poll: the national carrier
        often does not know a number yet when Topyou announces it.
        """
        # Other integrations' actions are not all there before start-up is done.
        if self._hass.state is not CoreState.running:
            return None
        raw = parcel["raw"]
        code = parcel["barcode"]
        number = transfer_number(raw)
        if parcel["delivered"] or number is None or not has_arrived(raw):
            return None
        domain = hand_off_target(raw)
        if domain is None:
            self._warn_once(
                code,
                "Topyou passed parcel %s on as %s, but the carrier is not"
                " recognised (carrierCode=%s, transferNoUrl=%s); it stays with"
                " Topyou",
                code,
                number,
                raw.get("carrierCode"),
                raw.get("transferNoUrl"),
            )
            return None
        if not self._hass.services.has_service(domain, SERVICE_TRACK_PARCEL):
            if domain not in CARRIER_PAGES:
                self._create_issue(domain)
            return None
        ir.async_delete_issue(self._hass, DOMAIN, issue_id(domain))

        data = {CONF_TRACKING_CODE: number}
        if parcel.get("contents"):
            data[CONF_CONTENTS] = parcel["contents"]
        try:
            await self._hass.services.async_call(
                domain, SERVICE_TRACK_PARCEL, data, blocking=True
            )
        except _REFUSALS as err:
            self._warn_once(
                code,
                "The %s integration did not accept %s yet (%s); parcel %s stays"
                " with Topyou and is offered again on the next update",
                domain,
                number,
                err,
                code,
            )
            return None

        handed = {
            "domain": domain,
            CONF_TRACKING_CODE: number,
            "since": dt_util.utcnow().isoformat(),
        }
        self.handed[code] = handed
        await self._save()
        _LOGGER.info("Parcel %s is now tracked by %s as %s", code, domain, number)
        return handed

    def own_code(self, number: str) -> str:
        """Return the Topyou code behind a carrier's number, else ``number``."""
        cleaned = _clean_number(number)
        for code, handed in self.handed.items():
            if handed[CONF_TRACKING_CODE] == cleaned:
                return code
        return number

    def _carrier_record(self, handed: dict[str, str]) -> dict[str, Any] | None:
        """Return the parcel as the carrier's own integration lists it."""
        for entity in er.async_get(self._hass).entities.values():
            if entity.platform != handed["domain"]:
                continue
            state = self._hass.states.get(entity.entity_id)
            parcels = state.attributes.get("parcels") if state else None
            for parcel in parcels if isinstance(parcels, list) else ():
                if (
                    isinstance(parcel, dict)
                    and _clean_number(parcel.get("barcode"))
                    == handed[CONF_TRACKING_CODE]
                ):
                    return parcel
        return None

    @callback
    def async_note_carrier_event(self, domain: str, data: Mapping[str, Any]) -> bool:
        """Note a carrier's parcel event; True when it scanned one of ours."""
        if data.get("status") in _NOT_SCANNED:
            return False
        number = _clean_number(data.get("barcode"))
        for code, handed in self.handed.items():
            if handed["domain"] == domain and handed[CONF_TRACKING_CODE] == number:
                self._scanned.add(code)
                return True
        return False

    def as_carrier_parcel(
        self, code: str, parcel: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Return a handed-over parcel under the carrier's name and number.

        ``None`` once the carrier has scanned it: from then on its integration
        has the news.
        """
        if code in self._scanned:
            return None
        handed = self.handed[code]
        record = self._carrier_record(handed) or {}
        if record.get("status") not in _NOT_SCANNED:
            return None
        return {
            **parcel,
            "carrier": record.get("carrier") or HAND_OFF_CARRIERS[handed["domain"]][0],
            "barcode": record.get("barcode") or handed[CONF_TRACKING_CODE],
        }

    async def async_forget(self, code: str) -> None:
        """Forget a hand-off, so the parcel can be tracked here again."""
        self._scanned.discard(code)
        if self.handed.pop(code, None) is not None:
            await self._save()

    async def async_untrack(self, code: str) -> None:
        """Pass an untrack on to the carrier that took the parcel over.

        A shop untracks the code it once gave us, for example after a relabel,
        and does not know that the parcel moved on.
        """
        handed = self.handed.get(code)
        if handed is None:
            return
        domain = handed["domain"]
        if self._hass.services.has_service(domain, SERVICE_UNTRACK_PARCEL):
            try:
                await self._hass.services.async_call(
                    domain,
                    SERVICE_UNTRACK_PARCEL,
                    {CONF_TRACKING_CODE: handed[CONF_TRACKING_CODE]},
                    blocking=True,
                )
            except _REFUSALS as err:
                _LOGGER.warning(
                    "The %s integration did not untrack %s (%s); remove it there"
                    " by hand",
                    domain,
                    handed[CONF_TRACKING_CODE],
                    err,
                )
        await self.async_forget(code)

    def _create_issue(self, domain: str) -> None:
        url = f"{DOCS_CARRIERS_URL}#{domain.replace('_', '-')}"
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            issue_id(domain),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="carrier_not_set_up",
            translation_placeholders={
                "carrier": HAND_OFF_CARRIERS[domain][0],
                "url": url,
            },
            learn_more_url=url,
        )
