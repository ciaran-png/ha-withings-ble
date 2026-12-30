"""Hearing a device: everything that it sends, under whatever address."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from .beacon import SERVICE_DATA_UUID, Beacon, parse_beacon
from .protocol import Kind

# Also what a proxy hears that cannot connect. If that one is the closest, Home
# Assistant may not pass on what the others hear.
_MATCHERS = {
    Kind.WATCH: BluetoothCallbackMatcher(
        service_data_uuid=SERVICE_DATA_UUID, connectable=False
    ),
    # Everything. A cuff is taken to say who it is in a service UUID that ends in
    # its own address, and a matcher needs the whole of a UUID.
    Kind.CUFF: BluetoothCallbackMatcher(connectable=False),
}


class Listener:
    """Passes on what devices of one kind send.

    ``heard`` gets an advertisement and whether it was sent right now: Home
    Assistant also tells what it heard before.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        kind: Kind,
        heard: Callable[[BluetoothServiceInfoBleak, Beacon, bool], None],
    ) -> None:
        """Begin to listen."""
        self._hass = hass
        self._kind = kind
        self._heard = heard
        self._addresses: dict[str, list[CALLBACK_TYPE]] = {}
        self._live = False
        # This passes on what is new, and right away what was heard before.
        self._stop = bluetooth.async_register_callback(
            hass, self._async_new, _MATCHERS[kind], BluetoothScanningMode.PASSIVE
        )
        self._live = True

    @callback
    def async_stop(self) -> None:
        """Listen no more."""
        self._stop()
        for address in list(self._addresses):
            self._async_forget(address)

    @callback
    def _async_new(
        self, info: BluetoothServiceInfoBleak, _change: BluetoothChange
    ) -> None:
        if info.address in self._addresses or not self._async_pass_on(info):
            return
        # From now on everything from this address counts, also if it is the
        # same again.
        self._addresses[info.address] = [
            bluetooth.async_register_advertisement_callback(
                self._hass, self._async_pass_on, info.address
            ),
            bluetooth.async_track_unavailable(
                self._hass,
                lambda gone: self._async_forget(gone.address),
                info.address,
                connectable=False,
            ),
        ]

    @callback
    def _async_pass_on(self, info: BluetoothServiceInfoBleak) -> bool:
        """Return whether this is a device of the right kind."""
        beacon = parse_beacon(info)
        if beacon is None or beacon.kind is not self._kind:
            return False
        # A device that nobody can connect to is of no use.
        if info.connectable or bluetooth.async_address_present(
            self._hass, info.address, connectable=True
        ):
            self._heard(info, beacon, self._live)
        return True

    @callback
    def _async_forget(self, address: str) -> None:
        for stop in self._addresses.pop(address, []):
            stop()


@asynccontextmanager
async def async_looking_closer(hass: HomeAssistant) -> AsyncIterator[None]:
    """Have the adapters and proxies ask for all that the devices have to say.

    Most of the time they only listen, to spare the batteries of the devices.
    This is for as long as somebody waits for one.
    """

    async def ask() -> None:
        while True:
            # Returns at once if there is no adapter that has to be told.
            await bluetooth.async_request_active_scan(hass, 30)
            await asyncio.sleep(1)

    asking = hass.async_create_background_task(ask(), "withings_ble active scan")
    try:
        yield
    finally:
        asking.cancel()
