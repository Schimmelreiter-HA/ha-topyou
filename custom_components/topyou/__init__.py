"""Topyou parcel tracker custom component for Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.start import async_at_started

from .api import TopyouApiClient
from .const import HAND_OFF_CARRIERS, PLATFORMS
from .contents import ContentsStore
from .coordinator import TopyouCoordinator
from .handoff import HandOff, async_clear_issues
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)


@dataclass
class TopyouData:
    """Runtime data attached to the Topyou config entry."""

    client: TopyouApiClient
    coordinator: TopyouCoordinator


type TopyouConfigEntry = ConfigEntry[TopyouData]


async def async_setup_entry(hass: HomeAssistant, entry: TopyouConfigEntry) -> bool:
    """Set up Topyou from a config entry."""
    # No auth: Topyou tracking is public, so the HA-managed session is fine.
    client = TopyouApiClient(async_get_clientsession(hass))
    coordinator = TopyouCoordinator(hass, client, entry)

    await coordinator.contents_store.async_load()
    await coordinator.handoff.async_load()

    # Fetch initial data here, before forwarding to platforms. Raising
    # ConfigEntryNotReady from a forwarded platform is too late for HA to catch
    # cleanly (it logs a warning and half-sets-up the entry); doing the first
    # refresh here lets a transient failure fail the whole entry so HA retries
    # it with backoff.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = TopyouData(client=client, coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Apply option changes (added/removed parcels, history) live via a
    # coordinator refresh — no reload — so per-parcel sensors appear and
    # disappear immediately. The update listener does NOT reload, so it does
    # not trip the config-entry-listener deprecation. This is also the resume
    # path after polling fully suspended: adding a parcel back triggers this
    # refresh, which recomputes the tier and re-arms scheduling.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_setup_services(hass)

    async def _hand_off_after_start(_: HomeAssistant) -> None:
        # The first refresh can run before the carriers' actions exist.
        if coordinator.hand_off_pending:
            await coordinator.async_request_refresh()

    @callback
    def _carrier_event(event: Event) -> None:
        # The carrier's first own scan ends the time both list the parcel.
        domain = str(event.event_type).partition("_parcel_")[0]
        if coordinator.handoff.async_note_carrier_event(domain, event.data) and (
            coordinator.hand_off_pending
        ):
            hass.async_create_task(coordinator.async_request_refresh())

    for domain in HAND_OFF_CARRIERS:
        for name in ("status_changed", "delivered"):
            entry.async_on_unload(
                hass.bus.async_listen(f"{domain}_parcel_{name}", _carrier_event)
            )

    if hass.state is not CoreState.running:
        entry.async_on_unload(async_at_started(hass, _hand_off_after_start))

    return True


async def _async_options_updated(hass: HomeAssistant, entry: TopyouConfigEntry) -> None:
    """Apply changed options by refreshing the coordinator."""
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: TopyouConfigEntry) -> bool:
    """Unload the Topyou config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    # Single-instance integration (single_config_entry), so the services can
    # always go when the entry unloads.
    async_unload_services(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: TopyouConfigEntry) -> None:
    """Delete what was stored for the removed entry."""
    async_clear_issues(hass)
    await HandOff(hass, entry.entry_id).async_remove()
    await ContentsStore(hass, entry.entry_id).async_remove()
