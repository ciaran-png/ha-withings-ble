"""When to visit a device, and what came of it."""

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import datetime
from hashlib import sha256
import logging
import time
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from . import history
from .beacon import Beacon
from .const import CONF_KEY, CONF_MODEL, DOMAIN, NAMES
from .digest import Totals
from .listen import Listener
from .memory import Memory
from .protocol import Key, Kind
from .session import DeviceError, KeyRefusedError, NeedsPairingError, OtherDeviceError
from .visit import PAUSE, Visit, async_visit

_LOGGER = logging.getLogger(__name__)

HOUR = 3600
DAY = 24 * HOUR
# The pause after a visit that brought less than all doubles each time, up to this.
LONGEST_PAUSE = 4 * HOUR
# After this many refusals in a row, the owner is asked for a new key.
REFUSALS = 2

# A watch that asks for a sync is left to its phone for this long.
PHONE_FIRST = 10 * 60
# It is not visited at night, unless it was not read for this long: it may be
# out of range all day.
MORNING, EVENING = 7, 23
UNREAD = 12 * HOUR
# dBm. A weaker signal is not worth a try.
WEAKEST = -85
# A watch may say nothing for minutes, and still be here.
NEARBY = 15 * 60
# If something was not read for this long, something is wrong.
OVERDUE = 3 * DAY
# How often to ask the adapters to look closer for a watch, and for how long
LOOK, LOOK_FOR = HOUR, 30

# A cuff that was silent for this long has slept, and is used again.
ASLEEP = HOUR

# What the owner is told. The first three are settled when the device was read.
UNREADABLE = ("needs_pairing", "new_key", "not_read")
ISSUES = (*UNREADABLE, "nothing_new")

type WithingsConfigEntry = ConfigEntry[WithingsCoordinator]


def device_id(mac: str) -> str:
    """Return what tells a device from others without giving its address away."""
    return sha256(mac.encode()).hexdigest()[:16]


@callback
def async_entry_of(hass: HomeAssistant, beacon: Beacon) -> ConfigEntry | None:
    """Return the entry of a device that was heard, if it is set up."""
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        key = Key.parse(entry.data[CONF_KEY])
        if (
            key
            and entry.data[CONF_MODEL] == beacon.kind
            and beacon.fits(key, entry.unique_id)
        ):
            return entry
    return None


def storage(hass: HomeAssistant, mac: str) -> Store[dict[str, Any]]:
    """Return where the memory of a device is kept."""
    return Store(hass, 1, f"{DOMAIN}.{device_id(mac)}", private=True)


async def async_save(store: Store[dict[str, Any]], memory: Memory) -> None:
    """Save the memory of a device now, or say that it was not possible.

    Home Assistant raises the error from 2027.1 on. What comes next, an unload or
    the end of the setup, goes on all the same.
    """
    try:
        await store.async_save(memory.dump())
    except WriteError as err:
        _LOGGER.error("What the device said could not be saved: %s", err)


@callback
def async_settle(
    hass: HomeAssistant, entry: ConfigEntry, issues: Iterable[str]
) -> None:
    """Take back what the owner was told, because it is over.

    Only then: with an issue goes the note that the owner has ignored it.
    """
    for issue in issues:
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry.entry_id}")


class WithingsCoordinator(DataUpdateCoordinator[Memory]):
    """Visits one device when it is heard."""

    config_entry: WithingsConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WithingsConfigEntry) -> None:
        """Take what the setup found out about the device."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=entry.title)
        self.data = Memory()
        self.kind = Kind(entry.data[CONF_MODEL])
        self.mac = str(entry.unique_id)
        # Whether a watch was heard in the last minutes
        self.nearby = False
        # For the diagnostics
        self.visits = 0
        self.error: DeviceError | None = None

        key = Key.parse(entry.data[CONF_KEY])
        assert key
        self._key = key
        self._storage = storage(hass, self.mac)
        self._listener: Listener | None = None
        self._task: asyncio.Task[None] | None = None
        # How many setups have the device for themselves right now
        self._paused = 0
        # Visits in a row that did not bring all, or no new reading of a cuff
        self._failures = 0
        # The last that was heard of the device
        self._heard: BluetoothServiceInfoBleak | None = None
        # Addresses of other devices, and until when they are left alone
        self._others: dict[str, float] = {}
        # Since when a watch asks for a sync
        self._asking: float | None = None
        # When another watch was heard that has another key
        self._stranger = 0.0
        self._looked = 0.0

    # Life of an entry

    async def async_load(self) -> None:
        """Go on where the last run of Home Assistant stopped, or the setup."""
        self.data = data = Memory.load(await self._storage.async_load())
        if self.kind is Kind.CUFF and data.people_before is None:
            data.people_before = await history.async_count_people(
                self.hass, device_id(self.mac)
            )

    @callback
    def async_listen(self) -> None:
        """Wait for the device to be heard."""
        self._async_take_over()
        if self.data.refusals >= REFUSALS:
            self.config_entry.async_start_reauth(self.hass)
        self._listener = Listener(self.hass, self.kind, self._async_heard)
        if self.kind is Kind.WATCH:
            self.config_entry.async_on_unload(
                async_track_time_change(
                    self.hass, self._async_tick, minute=range(0, 60, 5), second=0
                )
            )

    async def async_stop(self) -> None:
        """End a visit that is going on, and keep what it brought."""
        if self._listener:
            self._listener.async_stop()
        await self._async_end_visit()
        await async_save(self._storage, self.data)
        if self.config_entry.disabled_by:
            async_settle(self.hass, self.config_entry, ISSUES)

    @asynccontextmanager
    async def async_paused(self) -> AsyncIterator[Memory]:
        """Leave the device to the setup. It takes one connection at a time."""
        self._paused += 1
        try:
            await self._async_end_visit()
            yield self.data
        finally:
            self._paused -= 1

    async def _async_update_data(self) -> Memory:
        """Return what is known. A device is read when it is heard, not on demand."""
        return self.data

    # What the entities show

    def _unread(self, stream: str | None = None) -> float:
        """Return for how many seconds a device or one of its streams was not read."""
        last = self.data.read.get(stream) if stream else self.data.last_read
        return time.time() - (last or self.config_entry.created_at.timestamp())

    def overdue(self, stream: str | None = None) -> bool:
        """Return whether the last values of a watch say nothing about now.

        A cuff is only heard when it is used, so silence says nothing.
        """
        return self.kind is Kind.WATCH and self._unread(stream) > OVERDUE

    @property
    def today(self) -> Totals:
        """Return what a watch has counted today, as far as it was read."""
        return self.data.today(time.time(), dt_util.get_default_time_zone())

    async def async_read_now(self) -> None:
        """Visit a watch at once. Return when that is done."""
        if self._visiting or self._paused:
            raise self._error("read_in_progress")
        if self.data.refusals >= REFUSALS:
            raise self._error("wrong_key")
        if not self.nearby or self._heard is None:
            raise self._error("not_nearby")
        task = self._async_start(self._heard)
        await asyncio.wait({task})
        if task.cancelled():
            raise self._error("cut_off")
        if self.error:
            raise self._error(self.error.reason) from self.error

    # Listening

    @callback
    def _async_heard(
        self, info: BluetoothServiceInfoBleak, beacon: Beacon, live: bool
    ) -> None:
        """Visit the device if this is it and a visit is due. Runs for each packet."""
        now = time.time()
        if not live or now < self._others.get(info.address, 0):
            return
        if not beacon.fits(self._key, self.mac):
            if beacon.ready and not async_entry_of(self.hass, beacon):
                self._stranger = now
            return
        last, self._heard = self._heard, info
        if self.kind is Kind.WATCH:
            self._asking = (self._asking or now) if beacon.wants_sync else None
            self._async_set_nearby(True)
        elif last and info.time - last.time > ASLEEP:
            # Most likely there is a new reading, or there will be in a minute.
            self._failures = 0
            self.data.next_visit = 0
        if (
            self._due
            and not (self._visiting or self._paused)
            and self.data.refusals < REFUSALS
            and (self.kind is Kind.CUFF or info.rssi >= WEAKEST)
        ):
            self._async_start(info)

    @property
    def _due(self) -> bool:
        now = time.time()
        # A longer wait than there is means that a clock was wrong.
        if 0 < self.data.next_visit - now <= LONGEST_PAUSE:
            return False
        if self.kind is Kind.CUFF:
            # It does not say whether it has a new reading.
            return True
        if self._asking and now - self._asking < PHONE_FIRST:
            return False
        hour = datetime.fromtimestamp(now, dt_util.get_default_time_zone()).hour
        return MORNING <= hour < EVENING or now - (self.data.last_read or 0) > UNREAD

    @callback
    def _async_tick(self, _now: datetime) -> None:
        """See what has changed only because time has passed."""
        if self._heard and time.monotonic() - self._heard.time > NEARBY:
            self._async_set_nearby(False)
        self._async_look_for_trouble()
        now = time.time()
        if self._due and not self.nearby and now - self._looked >= LOOK:
            # Most of the time the adapters only listen. A watch may say who it
            # is only if it is asked.
            self._looked = now
            self.config_entry.async_create_background_task(
                self.hass,
                bluetooth.async_request_active_scan(self.hass, LOOK_FOR),
                f"{DOMAIN} active scan",
            )
        self.async_update_listeners()

    @callback
    def _async_set_nearby(self, nearby: bool) -> None:
        if nearby != self.nearby:
            self.nearby = nearby
            self.async_update_listeners()

    # Visiting

    @property
    def _visiting(self) -> bool:
        return self._task is not None and not self._task.done()

    async def _async_end_visit(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})
            # It was not the device that ended it.
            self.data.next_visit = 0

    @callback
    def _async_start(self, info: BluetoothServiceInfoBleak) -> asyncio.Task[None]:
        # If this visit brings Home Assistant down, the next start knows of it.
        self._storage.async_delay_save(self.data.dump, 1)
        self._task = self.config_entry.async_create_background_task(
            self.hass, self._async_visit(info), f"{DOMAIN} visit", eager_start=False
        )
        return self._task

    async def _async_visit(self, info: BluetoothServiceInfoBleak) -> None:
        """Visit the device once, and see what follows from it."""
        self.visits += 1
        data = self.data
        visit = await async_visit(info.device, self.kind, self._key, data, self.mac)
        last, self.error = self.error, visit.error
        if isinstance(visit.error, OtherDeviceError):
            # It only looked like the right one.
            self._others[info.address] = time.time() + DAY
            data.next_visit = 0
            return
        self._failures = 0 if visit.complete else self._failures + 1
        if isinstance(visit.error, KeyRefusedError):
            data.refusals += 1
            data.next_visit = time.time() + HOUR
            if data.refusals >= REFUSALS:
                self.config_entry.async_start_reauth(self.hass)
        elif self._failures:
            data.next_visit = time.time() + self._pause_after(visit)
        # Once can come from what was remembered of the device.
        again = isinstance(last, NeedsPairingError)
        if visit.progress:
            async_settle(self.hass, self.config_entry, UNREADABLE)
            self._async_look_for_new()
        elif again and isinstance(visit.error, NeedsPairingError):
            self._async_tell("needs_pairing")
        self._async_take_over()

    def _pause_after(self, visit: Visit) -> float:
        """Return for how long to leave a device alone that was not read as a whole."""
        if self.kind is Kind.CUFF and visit.error and self._failures == 1:
            # It is about to go back to sleep.
            return 0
        longest = LONGEST_PAUSE
        if self.kind is Kind.WATCH and visit.progress:
            # What it does answer still comes once an hour.
            longest = HOUR
        return min(PAUSE[self.kind] * 2 ** (self._failures - 1), longest)

    @callback
    def _async_take_over(self) -> None:
        """Write down what is new, and show it."""
        zone = dt_util.get_default_time_zone()
        device = self.async_register()
        title = device.name_by_user or self.config_entry.title
        history.async_write(self.hass, device_id(self.mac), title, self.data, zone)
        self.data.take_night(zone)
        self.data.drop_old()
        self._storage.async_delay_save(self.data.dump, 1)
        self._async_look_for_trouble()
        self.async_set_updated_data(self.data)

    # What the owner is told

    @callback
    def async_register(self) -> dr.DeviceEntry:
        """Describe the device, with the firmware it has now."""
        return dr.async_get(self.hass).async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, self.mac)},
            name=self.config_entry.title,
            manufacturer="Withings",
            model=NAMES[self.kind],
            sw_version=self.data.firmware,
        )

    @callback
    def _async_look_for_trouble(self) -> None:
        """Tell the owner if a watch was not read for long."""
        if self.overdue():
            self._async_tell("not_read")
        stranger = self.kind is Kind.WATCH and time.time() - self._stranger < HOUR
        if stranger and self._unread() > DAY:
            self._async_tell("new_key")

    @callback
    def _async_look_for_new(self) -> None:
        """Tell the owner if a watch is read, but has had nothing new for days."""
        newest = max(self.data.newest, self.config_entry.created_at.timestamp())
        if self.kind is Kind.WATCH and time.time() - newest > OVERDUE:
            self._async_tell("nothing_new")
        else:
            async_settle(self.hass, self.config_entry, ["nothing_new"])

    @callback
    def _async_tell(self, issue: str) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{issue}_{self.config_entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue,
            translation_placeholders={"name": self.config_entry.title},
        )

    def _error(self, key: str) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": self.config_entry.title},
        )
