"""Setting up a watch or a cuff: enter its key, then wait until it is heard.

A new device and a new key take the same way. Nothing is saved before the device
has accepted the key. The visit that finds that out also reads the device: a cuff
sleeps until the next blood pressure reading.
"""

import asyncio
from collections.abc import Mapping
from contextlib import nullcontext
import logging
import time
from typing import Any

import probatio as pb

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .beacon import Beacon, describe, parse_beacon
from .const import CONF_KEY, CONF_MODEL, DOMAIN, KEY_URL, NAMES
from .coordinator import async_entry_of, async_save, storage
from .listen import Listener, async_looking_closer
from .memory import Memory
from .protocol import Key, Kind
from .visit import async_visit

_LOGGER = logging.getLogger(__name__)

# Seconds. A watch may say nothing for minutes.
PATIENCE = 180
# How long after it was heard a device may still answer
RECENT = {Kind.WATCH: 120, Kind.CUFF: 10}


class WithingsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a device, or give it a new key."""

    def __init__(self) -> None:
        """Know nothing yet."""
        self._kind = Kind.WATCH
        self._text = ""
        self._memory = Memory()
        self._mac: str | None = None
        # What the check came to. The next form shows it.
        self._error: str | None = None
        self._task: asyncio.Task[None] | None = None

    # Four ways in

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Offer a device that was heard: once, however often its address changes."""
        if (beacon := parse_beacon(discovery_info)) is None:
            _LOGGER.debug("Not supported: %s", describe([discovery_info]))
            return self.async_abort(reason="not_supported")
        self._kind = beacon.kind
        if async_entry_of(self.hass, beacon) or (
            # It does not say which one it is.
            not beacon.ready
            and any(
                entry.data[CONF_MODEL] == beacon.kind
                for entry in self._async_current_entries(include_ignore=False)
            )
        ):
            # Before a unique ID is set. After that, Home Assistant would note
            # the address in the entry and load it anew each time.
            return self.async_abort(reason="already_configured")
        # Nothing tells two unknown watches apart, so there is one card for each
        # model. The key decides later which device it is.
        card = _card(beacon.kind)
        for flow in self._async_in_progress(
            include_uninitialized=True, match_context={"unique_id": card}
        ):
            if not _unopened(flow):
                return self.async_abort(reason="already_in_progress")
            # Perhaps it is for an address that is gone.
            self.hass.config_entries.flow.async_abort(flow["flow_id"])
        await self.async_set_unique_id(card)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": NAMES[self._kind]}
        return await self.async_step_key()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Begin by hand."""
        if not bluetooth.async_scanner_count(self.hass, connectable=True):
            return self.async_abort(reason="no_bluetooth")
        return self.async_show_menu(step_id="user", menu_options=["watch", "cuff"])

    async def async_step_watch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a watch."""
        self._kind = Kind.WATCH
        return await self.async_step_key()

    async def async_step_cuff(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a cuff."""
        self._kind = Kind.CUFF
        return await self.async_step_key()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Begin because the device does not accept its key any more."""
        self._kind = Kind(entry_data[CONF_MODEL])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new key."""
        return await self._async_ask_for_key("reauth_confirm", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Begin to change the key."""
        self._kind = Kind(self._get_reconfigure_entry().data[CONF_MODEL])
        return await self._async_ask_for_key("reconfigure", user_input)

    # One way through

    async def async_step_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the key of a new device."""
        return await self._async_ask_for_key("key", user_input)

    async def _async_ask_for_key(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        error, self._error = self._error, None
        # A finished check comes here with an input that nobody made.
        if user_input and not error:
            if not (key := Key.parse(user_input[CONF_KEY].strip())):
                error = "invalid_key"
            else:
                self._text = ":".join(dict.fromkeys(key))
                if self._kind is Kind.CUFF:
                    return await self.async_step_wait_cuff()
                return await self.async_step_checking()
        return self.async_show_form(
            step_id=step_id,
            # What was entered is not sent back to the browser.
            data_schema=pb.Schema(
                {
                    pb.Required(CONF_KEY): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD, autocomplete="off"
                        )
                    )
                }
            ),
            errors={CONF_KEY: error} if error else {},
            description_placeholders=self._placeholders(),
        )

    async def async_step_wait_watch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say what helps to have the watch heard."""
        return await self._async_wait("wait_watch", user_input)

    async def async_step_wait_cuff(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say that a reading is needed."""
        return await self._async_wait("wait_cuff", user_input)

    async def _async_wait(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        error, self._error = self._error, None
        if user_input is not None and not error:
            return await self.async_step_checking()
        return self.async_show_form(
            step_id=step_id,
            errors={"base": error} if error else {},
            description_placeholders=self._placeholders(),
        )

    async def async_step_checking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Try the key on the device."""
        name = self._kind.name.lower()
        if self._task is None:
            self._task = self.hass.async_create_task(self._async_check(self._entry()))
        if not self._task.done():
            return self.async_show_progress(
                step_id="checking",
                progress_action=f"checking_{name}",
                progress_task=self._task,
            )
        task, self._task = self._task, None
        if err := task.exception():
            _LOGGER.error("Unexpected error while checking a key", exc_info=err)
            self._error = "unknown"
        if self._error is None:
            return self.async_show_progress_done(next_step_id="finish")
        if self._error in ("wrong_key", "no_match", "other_device"):
            return self.async_show_progress_done(next_step_id=self._key_step)
        return self.async_show_progress_done(next_step_id=f"wait_{name}")

    @property
    def _key_step(self) -> str:
        return {SOURCE_REAUTH: "reauth_confirm", SOURCE_RECONFIGURE: "reconfigure"}.get(
            self.source, "key"
        )

    async def _async_check(self, entry: ConfigEntry | None) -> None:
        """Wait until the device is heard, visit it once, and read it."""
        key = Key.parse(self._text)
        assert key
        async with (
            entry.runtime_data.async_paused()
            if entry and entry.state is ConfigEntryState.LOADED
            else nullcontext(self._memory)
        ) as memory:
            mac = entry.unique_id if entry else None
            if heard := await self._async_hear(key, entry):
                info, beacon = heard
                visit = await async_visit(
                    info.device, self._kind, key, memory, mac or beacon.mac
                )
                # A read that broke off goes on later. The key is right.
                self._mac = visit.mac
                self._error = (
                    visit.error.reason if visit.error and not visit.mac else None
                )

    async def _async_hear(
        self, key: Key, entry: ConfigEntry | None
    ) -> tuple[BluetoothServiceInfoBleak, Beacon] | None:
        """Wait for the device that has this key."""
        found: asyncio.Future[tuple[BluetoothServiceInfoBleak, Beacon]] = (
            self.hass.loop.create_future()
        )
        self._error = "not_heard"
        mac = entry.unique_id if entry else None
        logged = set()

        @callback
        def heard(info: BluetoothServiceInfoBleak, beacon: Beacon, live: bool) -> None:
            if found.done() or time.monotonic() - info.time > RECENT[self._kind]:
                return
            if fits := beacon.fits(key, mac):
                found.set_result((info, beacon))
            elif async_entry_of(self.hass, beacon) not in (None, entry):
                return
            else:
                # It may be somebody else's, so the right one may still come.
                self._error = "no_match" if beacon.ready else "setup_mode"
            result = "it has this key" if fits else self._error
            if (info.address, result) not in logged:
                logged.add((info.address, result))
                _LOGGER.debug("Heard a %s: %s", NAMES[self._kind], result)

        try:
            async with asyncio.timeout(PATIENCE), async_looking_closer(self.hass):
                listener = Listener(self.hass, self._kind, heard)
                try:
                    return await found
                finally:
                    listener.async_stop()
        except TimeoutError:
            _LOGGER.debug(
                "Heard no %s with this key. In the air: %s",
                NAMES[self._kind],
                describe(bluetooth.async_discovered_service_info(self.hass, False)),
            )
            return None

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save what the device has accepted."""
        assert self._mac
        data = {CONF_KEY: self._text, CONF_MODEL: int(self._kind)}
        # The card of this device is of no use any more. If somebody has opened one,
        # it may be for another device of this model.
        for flow in self._async_in_progress(
            match_context={"unique_id": _card(self._kind)}
        ):
            if _unopened(flow):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
        if entry := self._entry():
            return self.async_update_reload_and_abort(entry, data=data)
        if entry := await self.async_set_unique_id(self._mac, raise_on_progress=False):
            # It got a new key in the Withings app, and was added once more.
            if entry.state is ConfigEntryState.LOADED:
                entry.runtime_data.data.refusals = 0
            for flow in entry.async_get_active_flows(self.hass, {SOURCE_REAUTH}):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])
            return self.async_update_reload_and_abort(
                entry, data=data, reason="already_configured"
            )
        await async_save(storage(self.hass, self._mac), self._memory)
        return self.async_create_entry(title=NAMES[self._kind], data=data)

    def _entry(self) -> ConfigEntry | None:
        """Return the device that gets a new key. None: it is a new one."""
        if self.source not in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            return None
        if entry := self.hass.config_entries.async_get_entry(self.context["entry_id"]):
            return entry
        raise AbortFlow("entry_removed")

    def _placeholders(self) -> dict[str, str]:
        entry = self._entry()
        return {
            "name": entry.title if entry else NAMES[self._kind],
            "key_url": KEY_URL,
        }


def _card(kind: Kind) -> str:
    return f"model_{kind.value}"


def _unopened(flow: ConfigFlowResult) -> bool:
    """Tell whether this is a card that nobody has opened so far."""
    context = flow["context"]
    return context["source"] == SOURCE_BLUETOOTH and not context.get(
        "dismiss_protected"
    )
