"""Withings watches and blood pressure cuffs in Home Assistant over Bluetooth."""

from bleak_retry_connector import close_stale_connections_by_address

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .beacon import parse_beacon
from .const import CONF_MODEL, PLATFORMS
from .coordinator import (
    ISSUES,
    WithingsConfigEntry,
    WithingsCoordinator,
    async_settle,
    storage,
)


async def async_setup_entry(hass: HomeAssistant, entry: WithingsConfigEntry) -> bool:
    """Set up a device. It is read when it is heard, so this never waits for it."""
    entry.runtime_data = coordinator = WithingsCoordinator(hass, entry)
    await coordinator.async_load()
    if coordinator.data.address:
        # A link left open by a crash would keep the device from everybody.
        await close_stale_connections_by_address(coordinator.data.address)
    coordinator.async_register()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_listen()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WithingsConfigEntry) -> bool:
    """End what is going on with the device."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: WithingsConfigEntry) -> None:
    """Forget the device, and let it be found again."""
    await storage(hass, str(entry.unique_id)).async_remove()
    async_settle(hass, entry, ISSUES)
    for info in list(bluetooth.async_discovered_service_info(hass)):
        beacon = parse_beacon(info)
        if beacon and beacon.kind == entry.data[CONF_MODEL]:
            bluetooth.async_rediscover_address(hass, info.address)
