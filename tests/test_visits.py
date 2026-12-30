"""When a device is visited, what comes of it, and what is shown."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import datetime
from typing import Any
from unittest.mock import patch

from bleak.exc import BleakError
import pytest

from custom_components.withings_ble.const import DOMAIN
from custom_components.withings_ble.protocol import Kind, allowed
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .helpers import (
    DAY,
    HOUR,
    MINUTE,
    ClientSessionGenerator,
    Clock,
    MockConfigEntry,
    entry_of,
    get_diagnostics_for_config_entry,
)
from .simulated_devices import (
    OLD_WATCH_UUID,
    OTHER_KEY,
    SimulatedAdapter,
    SimulatedClient,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
    Taken,
    blood_oxygen,
    breathing,
    heart_rate,
    moved,
    slept,
    temperature,
    variability,
)

type SetUp = Callable[[SimulatedDevice], Awaitable[MockConfigEntry]]
type Tick = Callable[..., Awaitable[None]]

WATCH = "scanwatch_2"
CUFF = "bpm_connect"
STREAMS = [
    "movement",
    "heart_rate",
    "blood_oxygen",
    "body_temperature",
    "heart_rate_variability",
    "respiratory_rate",
]


async def settle(hass: HomeAssistant) -> None:
    """Let everything that was started come to its end."""
    await hass.async_block_till_done(wait_background_tasks=True)


async def hear(
    hass: HomeAssistant, adapter: SimulatedAdapter, device: Any, rssi: int = -60
) -> None:
    """Hear a device once, and wait until what follows is over."""
    adapter.hear(device, rssi)
    await settle(hass)


def state(hass: HomeAssistant, name: str, device: str = WATCH) -> str | None:
    """Return the state of an entity by its name."""
    for platform in ("sensor", "binary_sensor"):
        if found := hass.states.get(f"{platform}.{device}_{name}"):
            return found.state
    return None


def attributes(hass: HomeAssistant, name: str, device: str = WATCH) -> dict[str, Any]:
    """Return what else is known of a value."""
    found = hass.states.get(f"sensor.{device}_{name}")
    assert found
    return dict(found.attributes)


def moment(timestamp: float) -> str:
    """Return a time as a state."""
    return dt_util.utc_from_timestamp(timestamp).isoformat()


async def press(hass: HomeAssistant) -> None:
    """Press Read now."""
    await hass.services.async_call(
        "button", "press", {"entity_id": f"button.{WATCH}_read_now"}, blocking=True
    )


def issues(hass: HomeAssistant) -> set[str]:
    """Return what the owner is told under Repairs."""
    return {
        issue.translation_key
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.active and issue.translation_key
    }


def a_day(clock: Clock) -> dict[str, list[Any]]:
    """Return the records since yesterday evening."""
    return {
        "movement": [
            moved(clock.at(21, -1), HOUR, 300, 210, 9),
            moved(clock.at(22, -1), HOUR),
            slept(clock.at(23, -1), 4 * HOUR, 1),
            slept(clock.at(3), 2 * HOUR, 2),
            slept(clock.at(5), 30 * MINUTE, 0),
            slept(clock.at(5.5), 90 * MINUTE, 3),
            moved(clock.at(7), HOUR, 1000, 700, 31.5),
            moved(clock.at(8), HOUR),
            moved(clock.at(9), HOUR, 500, 350, 15),
        ],
        "heart_rate": [
            heart_rate(clock.at(3), 52),
            heart_rate(clock.at(9.5), 71),
        ],
        "blood_oxygen": [
            blood_oxygen(clock.at(4), 97.5),
            blood_oxygen(clock.at(4.5), 0, wrong=1),
        ],
        "body_temperature": [
            temperature(clock.at(4), 36.6),
            temperature(clock.at(9), 36.9, attribute=5),
        ],
        "heart_rate_variability": [variability(clock.at(4), 48)],
        "respiratory_rate": [breathing(clock.at(4), 14)],
    }


# A watch


async def test_a_visit(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    entry = await set_up(watch)
    for name in ("heart_rate", "steps_today", "battery", "last_read"):
        assert state(hass, name) == "unknown"
    assert state(hass, "nearby") == "off"
    assert state(hass, "time_asleep") is None

    await hear(hass, adapter, watch)
    assert watch.client is None
    assert watch.questions == ["battery", *STREAMS]
    assert {start for _, start in watch.asked_from} == {int(clock.time()) - DAY}
    for message in watch.received:
        assert allowed(message, Kind.WATCH, clock.time())

    assert state(hass, "nearby") == "on"
    assert state(hass, "battery") == "62"
    assert state(hass, "last_read") == moment(clock.time())
    assert state(hass, "newest_measurement") == moment(clock.at(10))
    assert state(hass, "heart_rate") == "71"
    assert attributes(hass, "heart_rate")["measured_at"] == dt_util.utc_from_timestamp(
        clock.at(9.5)
    )
    assert state(hass, "blood_oxygen") == "97.5"
    assert state(hass, "body_temperature") == "36.6"
    assert state(hass, "heart_rate_variability") == "48"
    assert state(hass, "respiratory_rate") == "14"
    assert state(hass, "steps_today") == "1500"
    assert float(state(hass, "distance_today") or 0) == 1.05
    assert float(state(hass, "active_calories_today") or 0) == 46.5
    assert state(hass, "sleep_start") == moment(clock.at(23, -1))
    assert state(hass, "sleep_end") == moment(clock.at(7))
    today = datetime.fromtimestamp(clock.time()).date().isoformat()
    for name, hours in {
        "time_asleep": 7.5,
        "awake": 0.5,
        "light_sleep": 4,
        "deep_sleep": 2,
        "rem_sleep": 1.5,
    }.items():
        assert float(state(hass, name) or -1) == hours
        assert attributes(hass, name)["night"] == today

    # Home Assistant would take these for values of right now.
    with_statistics = [
        each.entity_id
        for each in hass.states.async_all()
        if "state_class" in each.attributes
    ]
    assert with_statistics == ["sensor.scanwatch_2_battery"]

    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.name, device.manufacturer) == ("ScanWatch 2", "Withings")
    assert (device.model, device.sw_version) == ("ScanWatch 2", "1234")


async def test_once_an_hour_while_it_is_heard(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(watch)
    for _ in range(3):
        await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(59 * MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(MINUTE)
    # The very same packet again
    await hear(hass, adapter, watch)
    assert watch.visits == 2


async def test_each_kind_goes_on_from_its_own_place(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The one that is behind the most comes first."""
    watch.records = a_day(clock)
    await set_up(watch)
    await hear(hass, adapter, watch)
    watch.asked_from.clear()
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert watch.asked_from == [
        ("blood_oxygen", clock.at(2)),
        ("body_temperature", clock.at(2)),
        ("heart_rate_variability", clock.at(2)),
        ("respiratory_rate", clock.at(2)),
        ("movement", clock.at(7)),
        ("heart_rate", clock.at(7)),
    ]
    assert state(hass, "steps_today") == "1500"
    # In the afternoon it is asked for more than the last night, once.
    clock.forward(2 * HOUR)
    for start in (clock.at(1, -1), clock.at(7)):
        watch.asked_from.clear()
        await hear(hass, adapter, watch)
        assert dict(watch.asked_from)["movement"] == start
        clock.forward(HOUR)
    assert state(hass, "steps_today") == "1500"


async def test_not_at_night(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(watch)
    clock.forward(12.9 * HOUR)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(2 * HOUR)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    # The button works at any time.
    await press(hass)
    assert watch.visits == 2
    clock.forward(clock.at(7) - clock.time())
    await hear(hass, adapter, watch)
    assert watch.visits == 3


async def test_a_watch_that_is_only_heard_at_night(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The only proxy may be in the bedroom."""
    await set_up(watch)
    clock.forward(14 * HOUR)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(3 * HOUR)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(21 * HOUR)
    await hear(hass, adapter, watch)
    assert watch.visits == 2


async def test_the_phone_comes_first(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """A watch that asks for a sync is left to its app for ten minutes."""
    await set_up(watch)
    watch.wants_sync = True
    await hear(hass, adapter, watch)
    clock.forward(9 * MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 0
    clock.forward(MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    # The app has been there in between.
    watch.wants_sync = False
    clock.forward(HOUR - MINUTE)
    await hear(hass, adapter, watch)
    watch.wants_sync = True
    clock.forward(MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 1


async def test_only_if_it_is_heard_well(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    await set_up(watch)
    await hear(hass, adapter, watch, rssi=-86)
    assert state(hass, "nearby") == "on"
    assert watch.visits == 0
    await hear(hass, adapter, watch, rssi=-85)
    assert watch.visits == 1


async def test_nearby(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    tick: Tick,
) -> None:
    await set_up(watch)
    await tick()
    assert state(hass, "nearby") == "off"
    await hear(hass, adapter, watch)
    await tick(15 * MINUTE)
    assert state(hass, "nearby") == "on"
    await tick(1)
    assert state(hass, "nearby") == "off"
    with pytest.raises(HomeAssistantError, match="not heard in the last 15 minutes"):
        await press(hass)
    await hear(hass, adapter, watch)
    assert state(hass, "nearby") == "on"


async def test_the_adapters_look_closer_now_and_then(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    tick: Tick,
) -> None:
    """Most of the time they only listen. A watch may not say who it is then."""
    await set_up(watch)
    with patch("homeassistant.components.bluetooth.async_request_active_scan") as ask:
        await tick(5 * MINUTE)
        await tick(5 * MINUTE)
        assert len(ask.mock_calls) == 1
        await tick(55 * MINUTE)
        assert len(ask.mock_calls) == 2
        await hear(hass, adapter, watch)
        assert watch.visits == 1
        # Neither while it is here, nor before the next visit is due
        await tick(50 * MINUTE)
        assert state(hass, "nearby") == "off"
        assert len(ask.mock_calls) == 2
        await tick(10 * MINUTE)
        assert len(ask.mock_calls) == 3


async def test_another_address(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """A watch changes it now and then."""
    watch.records = a_day(clock)
    entry = await set_up(watch)
    for i in range(3):
        watch.address = f"4{i}:00:00:00:00:01"
        watch.salt = bytes((i, 7))
        await hear(hass, adapter, watch)
        assert watch.visits == i + 1
        assert entry.runtime_data.data.address == watch.address
        clock.forward(HOUR)
    assert state(hass, "steps_today") == "1500"
    assert (
        len(dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)) == 1
    )


async def test_older_firmware(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    watch.uuids = (OLD_WATCH_UUID,)
    await set_up(watch)
    await hear(hass, adapter, watch)
    assert state(hass, "battery") == "62"


async def test_a_proxy_that_only_listens(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(watch)
    with closing(
        SimulatedAdapter(
            hass,
            "02:00:00:00:00:FE",
            "Garage proxy",
            connects=False,
            monotonic=clock.monotonic,
        )
    ) as other:
        await hear(hass, other, watch, rssi=-40)
        assert watch.visits == 0
        await hear(hass, adapter, watch)
        assert watch.visits == 1


async def test_somebody_elses_watch(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
) -> None:
    await set_up(watch)
    other = SimulatedWatch(address="42:00:00:00:00:09", key=OTHER_KEY)
    await hear(hass, adapter, other)
    assert other.visits == 0
    assert state(hass, "nearby") == "off"


async def test_a_watch_that_only_looks_right(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One in 65536 does. It learns nothing, and is left alone for a day."""
    await set_up(watch)
    other = SimulatedWatch(mac="02:00:00:00:00:09", address="42:00:00:00:00:09")
    await hear(hass, adapter, other)
    assert [each[1:3].hex() for each in other.received] == ["0101"]
    assert other.client is None
    for _ in range(3):
        clock.forward(5 * HOUR)
        await hear(hass, adapter, other)
    assert other.visits == 1
    # The right one is not kept waiting by it.
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(9 * HOUR)
    await hear(hass, adapter, other)
    assert other.visits == 2
    assert not hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    )


async def test_two_watches_and_a_cuff(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    now = int(clock.time())
    watch.records = {"heart_rate": [heart_rate(now - 60, 61)]}
    second = SimulatedWatch(
        mac="02:00:00:00:00:03",
        address="42:00:00:00:00:03",
        key=OTHER_KEY,
        records={"heart_rate": [heart_rate(now - 60, 83)]},
    )
    cuff.readings = [Taken(now - 60, 7001, 123, 45, 67)]
    entries = [await set_up(each) for each in (watch, second, cuff)]
    for each in (cuff, second, watch):
        adapter.hear(each)
    await settle(hass)
    assert (watch.visits, second.visits, cuff.visits) == (1, 1, 1)
    assert state(hass, "heart_rate") == "61"
    assert state(hass, "heart_rate_2") == "83"
    assert state(hass, "pulse", CUFF) == "67"
    for entry in entries:
        assert entry.runtime_data.error is None
    assert not issues(hass)


# When something goes wrong


async def test_a_read_that_breaks_off(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    now = int(clock.time())
    watch.records = {"movement": [moved(now - i * 60, 60, 1) for i in range(1, 601)]}
    entry = await set_up(watch)
    # Hello, proof, battery, and half of the ten hours
    watch.breaks_after = 28
    await hear(hass, adapter, watch)
    data = entry.runtime_data.data
    assert data.cut == ["movement"]
    # 25 messages with 12 minutes each. The hour in which it stopped is left out.
    assert state(hass, "steps_today") == "240"
    assert data.last_read is None
    assert watch.client is None

    # A quarter of an hour later it goes on. Again the link breaks, but later.
    watch.breaks_after = 38
    clock.forward(14 * MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 2
    assert state(hass, "steps_today") == "360"
    assert data.marks["movement"] == clock.at(6) - MINUTE

    # From then on there is less to read each time.
    watch.breaks_after = None
    clock.forward(30 * MINUTE)
    watch.asked_from.clear()
    await hear(hass, adapter, watch)
    assert dict(watch.asked_from)["movement"] == clock.at(3)
    assert state(hass, "steps_today") == "600"
    assert data.last_read == clock.time()


async def test_it_is_left_alone_for_longer_each_time(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    clock.forward(clock.at(7) - clock.time())
    watch.unreachable = True
    entry = await set_up(watch)
    with patch.object(
        SimulatedClient, "connect", side_effect=BleakError("no slot"), autospec=True
    ) as connect:
        tries = 0
        for minutes in (15, 30, 60, 120, 240, 240):
            await hear(hass, adapter, watch)
            assert len(connect.mock_calls) > tries
            tries = len(connect.mock_calls)
            assert "no slot" in str(entry.runtime_data.error)
            clock.forward(minutes * MINUTE - 1)
            await hear(hass, adapter, watch)
            assert len(connect.mock_calls) == tries
            clock.forward(1)
    watch.unreachable = False
    await hear(hass, adapter, watch)
    assert entry.runtime_data.error is None
    clock.forward(HOUR)
    watch.unreachable = True
    await hear(hass, adapter, watch)
    clock.forward(15 * MINUTE)
    watch.unreachable = False
    await hear(hass, adapter, watch)
    assert entry.runtime_data.error is None


async def test_a_visit_has_a_limit(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    watch.hangs = True
    entry = await set_up(watch)
    with (
        patch("custom_components.withings_ble.session.ANSWER", 10),
        patch("custom_components.withings_ble.visit.FIRST_LIMIT", 0.05),
    ):
        await hear(hass, adapter, watch)
    assert "too long" in str(entry.runtime_data.error)
    assert watch.client is None


async def test_the_key_is_refused(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Twice, an hour apart. Then the owner is asked, and the watch left alone."""
    packet = watch.packet()
    entry = await set_up(watch)
    watch.key = OTHER_KEY

    def asked() -> list[Any]:
        return hass.config_entries.flow.async_progress_by_handler(DOMAIN)

    with patch.object(watch, "packet", lambda: packet):
        await hear(hass, adapter, watch)
        clock.forward(HOUR - 1)
        await hear(hass, adapter, watch)
        assert watch.visits == 1
        assert not asked()
        clock.forward(1)
        await hear(hass, adapter, watch)
        assert watch.visits == 2
        (flow,) = asked()
        assert flow["context"]["source"] == SOURCE_REAUTH
        assert flow["step_id"] == "reauth_confirm"
        clock.forward(DAY)
        await hear(hass, adapter, watch)
        with pytest.raises(HomeAssistantError, match="does not accept its key"):
            await press(hass)
        assert watch.visits == 2
        # After a restart as well
        hass.config_entries.flow.async_abort(flow["flow_id"])
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hear(hass, adapter, watch)
        assert watch.visits == 2
        assert len(asked()) == 1


async def test_a_watch_that_is_busy(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One list has to wait for the next visit. The others are read."""
    watch.records = a_day(clock)
    watch.refuses = {"heart_rate": (-2, 2)}
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    assert watch.questions.count("heart_rate") == 2
    assert state(hass, "respiratory_rate") == "14"
    assert state(hass, "heart_rate") == "unknown"
    assert state(hass, "last_read") == "unknown"
    assert "error -2" in str(entry.runtime_data.error)
    clock.forward(15 * MINUTE)
    await hear(hass, adapter, watch)
    assert state(hass, "heart_rate") == "71"
    assert state(hass, "last_read") == moment(clock.time())


async def test_a_question_that_the_firmware_does_not_know(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    watch.refuses = {"body_temperature": (-3, 1), "battery": (-3, 1)}
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    assert entry.runtime_data.error is None
    assert state(hass, "last_read") == moment(clock.time())
    assert state(hass, "body_temperature") == "unknown"
    assert state(hass, "battery") == "unknown"
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert watch.questions.count("body_temperature") == 1
    assert state(hass, "battery") == "62"
    # An update may have changed that.
    watch.firmware += 1
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert watch.questions.count("body_temperature") == 2
    assert state(hass, "body_temperature") == "36.6"


async def test_a_firmware_that_knows_nothing(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    watch.refuses = dict.fromkeys(STREAMS, (-3, 1))
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    assert "none of the questions" in str(entry.runtime_data.error)
    assert state(hass, "last_read") == "unknown"


@pytest.mark.parametrize("more", [{"needs_pairing": True}, {"uuids": ()}])
async def test_a_watch_that_asks_to_be_paired(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    set_up: SetUp,
    clock: Clock,
    more: dict[str, Any],
) -> None:
    watch = SimulatedWatch(**more)
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    # Once may be an accident.
    assert not issues(hass)
    # The text of the Bluetooth stack has the address in it.
    assert watch.address not in str(entry.runtime_data.error)
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert issues(hass) == {"needs_pairing"}
    assert watch.received == []
    watch.needs_pairing, watch.uuids = False, SimulatedWatch().uuids
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert not issues(hass)


async def test_a_watch_that_was_not_read_for_days(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    tick: Tick,
) -> None:
    watch.records = a_day(clock)
    await set_up(watch)
    await hear(hass, adapter, watch)
    read = clock.time()
    await tick(3 * DAY)
    assert state(hass, "heart_rate") == "71"
    assert not issues(hass)
    await tick(1)
    assert issues(hass) == {"not_read"}
    for name in ("heart_rate", "steps_today", "time_asleep", "battery"):
        assert state(hass, name) == "unavailable"
    assert state(hass, "last_read") == moment(read)
    assert state(hass, "newest_measurement") == moment(read)
    await hear(hass, adapter, watch)
    assert not issues(hass)
    assert state(hass, "heart_rate") == "71"


async def test_a_watch_with_a_new_key(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    tick: Tick,
) -> None:
    """It cannot be told from another watch, but there is a hint."""
    await set_up(watch)
    await hear(hass, adapter, watch)
    watch.key = OTHER_KEY
    for _ in range(8):
        clock.forward(3 * HOUR)
        # The very same packet each time
        await hear(hass, adapter, watch)
    await tick()
    assert not issues(hass)
    await tick(1)
    assert issues(hass) == {"new_key"}
    # It may have been a visitor.
    await tick(HOUR)
    assert not issues(hass)


async def test_steps_start_again_at_midnight(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    tick: Tick,
) -> None:
    watch.records = a_day(clock)
    await set_up(watch)
    await hear(hass, adapter, watch)
    assert state(hass, "steps_today") == "1500"
    clock.forward(clock.at(24) - clock.time())
    await tick(MINUTE)
    # Nobody knows yet.
    assert state(hass, "steps_today") == "unknown"
    clock.forward(8 * HOUR)
    watch.records["movement"].append(moved(clock.at(7), 60, 12))
    await hear(hass, adapter, watch)
    assert state(hass, "steps_today") == "12"


async def test_the_last_night_stays_until_the_next_one(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    night = attributes(hass, "time_asleep")["night"]
    clock.forward(2 * DAY)
    watch.records["movement"].append(moved(int(clock.time()) - 60))
    await hear(hass, adapter, watch)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert float(state(hass, "time_asleep") or 0) == 7.5
    assert attributes(hass, "time_asleep")["night"] == night


# The button


async def test_read_now(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    await set_up(watch)
    with pytest.raises(HomeAssistantError, match="not heard"):
        await press(hass)
    await hear(hass, adapter, watch)
    clock.forward(MINUTE)
    watch.records = {"heart_rate": [heart_rate(int(clock.time()) - 5, 77)]}
    await press(hass)
    assert watch.visits == 2
    assert state(hass, "heart_rate") == "77"
    watch.unreachable = True
    with pytest.raises(HomeAssistantError, match="could not be read"):
        await press(hass)
    watch.unreachable = False
    watch.asked.clear()
    first = asyncio.create_task(press(hass))
    await watch.asked.wait()
    with pytest.raises(HomeAssistantError, match="being read right now"):
        await press(hass)
    await first
    assert watch.visits == 3


async def test_only_the_button_reads_at_once(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
) -> None:
    """Something else may ask for an update as often as it likes."""
    assert await async_setup_component(hass, "homeassistant", {})
    await set_up(watch)
    await hear(hass, adapter, watch)
    entity = f"sensor.{WATCH}_battery"
    for _ in range(3):
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": entity}, blocking=True
        )
    await settle(hass)
    assert watch.visits == 1
    assert state(hass, "battery") == "62"


# Home Assistant comes and goes


async def test_a_restart(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    before = {each.entity_id: each.state for each in hass.states.async_all()}
    clock.forward(30 * MINUTE)
    assert await hass.config_entries.async_reload(entry.entry_id)
    # Everything is there at once, and nobody is in a hurry.
    after = {each.entity_id: each.state for each in hass.states.async_all()}
    before["binary_sensor.scanwatch_2_nearby"] = "off"
    assert after == before
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(30 * MINUTE)
    watch.asked_from.clear()
    await hear(hass, adapter, watch)
    assert watch.visits == 2
    assert dict(watch.asked_from)["movement"] == clock.at(7)
    assert state(hass, "steps_today") == "1500"


async def test_unload_during_a_visit(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The watch is free at once, and what came so far is kept."""
    watch.records = a_day(clock)
    watch.stops_after = 5
    entry = await set_up(watch)
    with patch("custom_components.withings_ble.session.ANSWER", 60):
        adapter.hear(watch)
        while "heart_rate" not in watch.questions:
            watch.asked.clear()
            await watch.asked.wait()
        assert watch.client
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert watch.client is None
    watch.stops_after = None
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert state(hass, "steps_today") == "1500"
    await hear(hass, adapter, watch)
    assert watch.visits == 2
    assert state(hass, "heart_rate") == "71"


async def test_nothing_is_heard_after_an_unload(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    data = entry.runtime_data.data
    assert await hass.config_entries.async_unload(entry.entry_id)
    data.next_visit = 0
    await hear(hass, adapter, watch)
    assert watch.visits == 1


async def test_a_clock_that_was_ahead(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """A computer without a clock may start in another year."""
    entry = await set_up(watch)
    clock.forward(1000 * DAY)
    await hear(hass, adapter, watch)
    clock.forward(-1000 * DAY)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hear(hass, adapter, watch)
    assert watch.visits == 2


# A cuff


async def test_a_reading(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    now = int(clock.time())
    await set_up(cuff)
    assert state(hass, "systolic_blood_pressure", CUFF) == "unknown"
    assert "person" not in attributes(hass, "systolic_blood_pressure", CUFF)
    cuff.readings = [
        Taken(now - 30, 7001, 123, 45, 67),
        Taken(now - DAY, 7002, 130, 80, 70),
    ]
    await hear(hass, adapter, cuff)
    assert cuff.questions == ["count", "readings", "battery"]
    for message in cuff.received:
        assert allowed(message, Kind.CUFF, clock.time())
    assert state(hass, "systolic_blood_pressure", CUFF) == "123"
    assert state(hass, "diastolic_blood_pressure", CUFF) == "45"
    assert state(hass, "pulse", CUFF) == "67"
    assert state(hass, "last_measurement", CUFF) == moment(now - 30)
    assert state(hass, "last_read", CUFF) == moment(now)
    assert state(hass, "battery", CUFF) == "62"
    found = attributes(hass, "systolic_blood_pressure", CUFF)
    assert found["person"] == "2"
    assert found["measured_at"] == dt_util.utc_from_timestamp(now - 30)
    assert found["unit_of_measurement"] == "mmHg"
    # It is not here unless it is used, and cannot be asked.
    assert hass.states.get("button.bpm_connect_read_now") is None
    assert hass.states.get("binary_sensor.bpm_connect_nearby") is None


async def test_each_time_a_cuff_wakes_up(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One visit, however long it is awake, and not within five minutes."""
    await set_up(cuff)
    # It works at night as well. Nobody is woken by it.
    clock.forward(15 * HOUR)
    for _ in range(10):
        await hear(hass, adapter, cuff)
        clock.forward(60)
    assert cuff.visits == 1
    clock.forward(1)
    await hear(hass, adapter, cuff)
    assert cuff.visits == 2
    clock.forward(299)
    await hear(hass, adapter, cuff)
    assert cuff.visits == 2
    # It is still awake when the five minutes are over.
    clock.forward(1)
    await hear(hass, adapter, cuff)
    assert cuff.visits == 3


async def test_a_weak_signal_is_better_than_none(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, set_up: SetUp
) -> None:
    await set_up(cuff)
    await hear(hass, adapter, cuff, rssi=-95)
    assert cuff.visits == 1


async def test_a_cuff_whose_readings_nobody_takes(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """If there are more each time, the visits may be in the way of the app."""
    entry = await set_up(cuff)
    visits = []
    for day in range(6):
        cuff.readings.append(Taken(int(clock.time()) - 9, 7001, 120 + day, 80, 60))
        await hear(hass, adapter, cuff)
        visits.append(cuff.visits)
        clock.forward(DAY)
    assert visits == [1, 2, 3, 3, 4, 5]
    assert state(hass, "systolic_blood_pressure", CUFF) == "125"
    # What was not heard meanwhile came later.
    assert len(entry.runtime_data.data.readings) == 3


async def test_an_empty_cuff(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, set_up: SetUp
) -> None:
    """The app has taken all readings."""
    entry = await set_up(cuff)
    await hear(hass, adapter, cuff)
    assert cuff.questions == ["count", "battery"]
    assert entry.runtime_data.error is None
    assert state(hass, "systolic_blood_pressure", CUFF) == "unknown"


async def test_a_cuff_that_falls_asleep(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The last reading that arrived may lack something."""
    now = int(clock.time())
    cuff.readings = [
        Taken(now - i * 60, 7001, 120 + i, 80, 60) for i in range(8, 0, -1)
    ]
    # Hello, proof, count and one of two messages with four readings each
    cuff.breaks_after = 4
    entry = await set_up(cuff)
    await hear(hass, adapter, cuff)
    data = entry.runtime_data.data
    assert [each.systolic_blood_pressure for each in data.readings.values()] == [
        128,
        127,
        126,
    ]
    assert data.last_read is None
    cuff.breaks_after = None
    clock.forward(5 * MINUTE)
    await hear(hass, adapter, cuff)
    assert len(data.readings) == 8
    assert state(hass, "systolic_blood_pressure", CUFF) == "121"


async def test_a_cuff_in_setup_mode(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, set_up: SetUp
) -> None:
    """Somebody has pressed its button. It does not ask for a key then."""
    await set_up(cuff)
    cuff.set_up = False
    await hear(hass, adapter, cuff)
    assert cuff.visits == 0


async def test_somebody_elses_cuff(
    hass: HomeAssistant, adapter: SimulatedAdapter, cuff: SimulatedCuff, set_up: SetUp
) -> None:
    await set_up(cuff)
    other = SimulatedCuff(mac="02:00:00:00:00:08", address="42:00:00:00:00:08")
    await hear(hass, adapter, other)
    assert other.visits == 0


async def test_a_cuff_may_be_silent(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    cuff.readings = [Taken(int(clock.time()) - 9, 7001, 123, 45, 67)]
    entry = await set_up(cuff)
    await hear(hass, adapter, cuff)
    clock.forward(30 * DAY)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert state(hass, "systolic_blood_pressure", CUFF) == "123"
    assert not issues(hass)


# Diagnostics


async def test_diagnostics(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    hass_client: ClientSessionGenerator,
) -> None:
    """They say how the reading goes, and nothing about the watch or its owner."""
    await async_setup_component(hass, "diagnostics", {})
    watch.records = a_day(clock)
    watch.refuses = {"respiratory_rate": (-3, 1), "heart_rate": (-2, 2)}
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    clock.forward(HOUR)
    found: Any = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert found == {
        "model": "ScanWatch 2",
        "firmware": "1234",
        "nearby": True,
        "visits": 1,
        "error": "RefusedError('error -2')",
        "refusals": 0,
        "last_read_hours_ago": None,
        "newest_record_hours_ago": {
            "movement": 2.0,
            "blood_oxygen": 7.0,
            "body_temperature": 7.0,
            "heart_rate_variability": 7.0,
        },
        "broke_off": [],
        "not_known_to_the_watch": ["respiratory_rate"],
        "windows": 9,
        "readings_in_the_cuff": 0,
        "people": 0,
        "ignored": 0,
    }


async def test_the_registry_does_not_give_the_key_away(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    await set_up(watch)
    for entity in er.async_get(hass).entities.values():
        assert watch.key not in repr(entity)
    assert entry_of(watch).unique_id == watch.mac.lower()
