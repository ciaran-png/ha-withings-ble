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
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError

from .helpers import (
    DAY,
    HOUR,
    MINUTE,
    ZONE,
    ClientSessionGenerator,
    Clock,
    MockConfigEntry,
    async_mock_service,
    entry_of,
    example,
    get_diagnostics_for_config_entry,
)
from .simulated_devices import (
    KEY,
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
    frame,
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


async def visits_while_heard(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    device: SimulatedDevice,
    clock: Clock,
    *,
    seconds: float,
    every: float = 15 * MINUTE,
) -> list[float]:
    """Hear a device again and again. Return when somebody tried to visit it."""
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    coordinator = entry.runtime_data
    visits = []
    for _ in range(round(seconds / every)):
        before = coordinator.visits
        await hear(hass, adapter, device)
        if coordinator.visits > before:
            visits.append(clock.time())
        clock.forward(every)
    return visits


def hour_of(timestamp: float) -> int:
    """Return the hour of a day."""
    return datetime.fromtimestamp(timestamp, ZONE).hour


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


def issues(hass: HomeAssistant, *, ignored: bool | None = None) -> set[str]:
    """Return what the owner is told under Repairs."""
    return {
        issue.translation_key
        for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
        and issue.active
        and issue.translation_key
        and ignored in (None, issue.dismissed_version is not None)
    }


def ignore_all(hass: HomeAssistant) -> None:
    """Choose Ignore for everything under Repairs."""
    for domain, issue in list(ir.async_get(hass).issues):
        ir.async_ignore_issue(hass, domain, issue, True)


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
        for visits in (0, 1):
            await hear(hass, other, watch, rssi=-40)
            assert watch.visits == visits
            await hear(hass, adapter, watch)
            assert watch.visits == visits + 1
            clock.forward(HOUR)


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

    # A quarter of an hour later it goes on, with the other lists first. Again the
    # link breaks, but later.
    watch.breaks_after = 43
    clock.forward(14 * MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 1
    clock.forward(MINUTE)
    await hear(hass, adapter, watch)
    assert watch.visits == 2
    assert watch.questions[-1] == "movement"
    assert state(hass, "steps_today") == "360"
    assert data.marks["movement"] == clock.at(6) - MINUTE
    assert "movement" not in data.read

    # From then on there is less to read each time.
    watch.breaks_after = None
    clock.forward(30 * MINUTE)
    watch.asked_from.clear()
    await hear(hass, adapter, watch)
    assert dict(watch.asked_from)["movement"] == clock.at(3)
    assert state(hass, "steps_today") == "600"
    assert data.last_read == data.read["movement"] == clock.time()


@pytest.mark.parametrize(
    "more",
    [
        {"refuses": {"respiratory_rate": (-1, 1000)}},
        {"refuses": {"respiratory_rate": (-2, 1000)}},
        {"refuses": {"respiratory_rate": (-3, 1000)}},
        {"mute": ("respiratory_rate",)},
    ],
    ids=["refused", "busy", "unknown", "silent"],
)
async def test_one_question_that_is_never_answered(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    set_up: SetUp,
    clock: Clock,
    tick: Tick,
    more: dict[str, Any],
) -> None:
    """It is asked at each visit, and in the way of nothing else."""
    watch = SimulatedWatch(records=a_day(clock), **more)
    entry = await set_up(watch)
    with patch("custom_components.withings_ble.session.ANSWER", 0.05):
        for day in range(4):
            watch.records["heart_rate"].append(
                heart_rate(int(clock.time()) - 60, 60 + day)
            )
            visits = await visits_while_heard(hass, adapter, watch, clock, seconds=DAY)
            # From seven to eleven, once an hour. At first the pauses are shorter.
            assert 15 <= len(visits) <= 16 + 2 * (day == 0)
            assert all(7 <= hour_of(each) < 23 for each in visits)
            assert state(hass, "heart_rate") == str(60 + day)
            await tick()
    data = entry.runtime_data.data
    assert list(data.failed) == ["respiratory_rate"]
    assert clock.time() - data.last_read < 12 * HOUR
    # The others are not taken for old.
    assert state(hass, "heart_rate") == "63"
    assert state(hass, "respiratory_rate") == "unavailable"
    assert state(hass, "battery") == "62"
    assert not issues(hass)


async def test_the_other_lists_come_first(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """One that gets no answer ends the visit: the answer may still come later."""
    watch.mute = ("heart_rate",)
    entry = await set_up(watch)
    with patch("custom_components.withings_ble.session.ANSWER", 0.05):
        await hear(hass, adapter, watch)
        assert watch.questions == ["battery", "movement", "heart_rate"]
        assert entry.runtime_data.data.failed == {"heart_rate": None}
        watch.received.clear()
        clock.forward(15 * MINUTE)
        await hear(hass, adapter, watch)
    others = [each for each in STREAMS if each != "heart_rate"]
    assert watch.questions == ["battery", *others, "heart_rate"]


async def test_a_watch_that_does_not_tell_its_battery(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    watch.mute = ("battery",)
    entry = await set_up(watch)
    with patch("custom_components.withings_ble.session.ANSWER", 0.05):
        await hear(hass, adapter, watch)
    assert state(hass, "battery") == "unknown"
    assert state(hass, "steps_today") == "1500"
    assert entry.runtime_data.data.failed == {}


async def test_a_list_without_an_end(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = a_day(clock)
    say = watch._say_list

    def answers(message: bytes) -> list[bytes]:
        return list(say(message))[:-1]

    watch._say_respiratory_rate = answers  # type: ignore[attr-defined]
    await set_up(watch)
    with patch("custom_components.withings_ble.session.ANSWER", 0.05):
        visits = await visits_while_heard(hass, adapter, watch, clock, seconds=2 * DAY)
    assert 30 <= len(visits) <= 34
    assert all(7 <= hour_of(each) < 23 for each in visits)
    assert state(hass, "steps_today") == "unknown"
    assert state(hass, "heart_rate") == "71"


@pytest.mark.parametrize("stream", ["movement", "respiratory_rate"])
async def test_a_record_that_cannot_be_read(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    stream: str,
) -> None:
    """It stays in the memory of the watch. The rest has to come all the same."""
    watch.records = a_day(clock)
    watch.batch = 1
    # The last one of the list. An object in it is longer than it is.
    say = watch._say_list

    def answers(message: bytes) -> list[bytes]:
        *before, odd, end = say(message)
        return [*before, odd[:7] + b"\xff" + odd[8:], end]

    setattr(watch, f"_say_{stream}", answers)
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    data = entry.runtime_data.data
    assert data.failed == {}
    assert data.ignored == 1
    assert state(hass, "heart_rate") == "71"
    assert state(hass, "steps_today") == ("1000" if stream == "movement" else "1500")
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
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
        for tries, minutes in enumerate((15, 30, 60, 120, 240, 240), 1):
            await hear(hass, adapter, watch)
            assert connect.call_count == tries
            assert str(entry.runtime_data.error) == "BleakConnectionError"
            clock.forward(minutes * MINUTE - 1)
            await hear(hass, adapter, watch)
            assert connect.call_count == tries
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
    data = entry.runtime_data.data
    assert watch.questions.count("heart_rate") == 2
    assert state(hass, "respiratory_rate") == "14"
    assert state(hass, "heart_rate") == "unknown"
    assert state(hass, "last_read") == moment(clock.time())
    assert data.failed == {"heart_rate": -2}
    clock.forward(15 * MINUTE)
    await hear(hass, adapter, watch)
    assert state(hass, "heart_rate") == "71"
    assert data.failed == {}


@pytest.mark.parametrize("code", [-1, -3, -8, -9])
async def test_a_question_that_is_refused_once(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    code: int,
) -> None:
    """Whatever the reason was, it may be over."""
    watch.records = a_day(clock)
    watch.refuses = {"body_temperature": (code, 1), "battery": (code, 1)}
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    assert entry.runtime_data.error is None
    assert entry.runtime_data.data.failed == {"body_temperature": code}
    assert state(hass, "body_temperature") == "unknown"
    assert state(hass, "battery") == "unknown"
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
    assert state(hass, "body_temperature") == "36.6"
    assert state(hass, "battery") == "62"


async def test_a_firmware_that_knows_nothing(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    watch.refuses = dict.fromkeys(STREAMS, (-3, 1))
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    assert "none of the questions" in str(entry.runtime_data.error)
    assert state(hass, "last_read") == "unknown"


async def test_something_that_nobody_has_thought_of(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The log has the details, and the next visit takes place."""
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    with (
        patch("custom_components.withings_ble.visit._read_watch", side_effect=KeyError),
        pytest.raises(HomeAssistantError, match="Its log says what"),
    ):
        await press(hass)
    (error,) = (each for each in caplog.records if each.levelname == "ERROR")
    assert error.name == "custom_components.withings_ble.visit"
    assert watch.client is None
    await press(hass)
    assert entry.runtime_data.error is None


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
    # It may have been a visitor. Only the watch itself can tell.
    await tick(2 * HOUR)
    assert issues(hass) == {"new_key"}
    watch.key = KEY
    await hear(hass, adapter, watch)
    assert not issues(hass)


async def test_what_was_ignored_stays_ignored(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
    tick: Tick,
) -> None:
    """Until it is over. If it happens again after that, it is news."""
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    neighbor = SimulatedWatch(address="42:00:00:00:00:09", key=OTHER_KEY)
    await tick(2 * DAY)
    for told in ({"new_key"}, {"new_key", "not_read"}):
        await hear(hass, adapter, neighbor)
        await tick()
        assert issues(hass) == told
        ignore_all(hass)
        for hours in (0.1, 2, 6):
            await tick(hours * HOUR)
            await hear(hass, adapter, neighbor)
        assert issues(hass, ignored=False) == set()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await tick()
        assert issues(hass, ignored=True) == told
        await tick(DAY)
    watch.records = a_day(clock)
    await hear(hass, adapter, watch)
    assert not issues(hass)
    await tick(3 * DAY + 1)
    assert issues(hass, ignored=False) == {"not_read"}


async def test_nobody_is_told_about_a_watch_that_is_switched_off_here(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    tick: Tick,
) -> None:
    for end in ("disabled", "removed"):
        entry = await set_up(watch)
        await hear(hass, adapter, watch)
        await tick(3 * DAY + 1)
        assert issues(hass) == {"not_read"}
        if end == "disabled":
            await hass.config_entries.async_set_disabled_by(
                entry.entry_id, ConfigEntryDisabler.USER
            )
        else:
            await hass.config_entries.async_remove(entry.entry_id)
        assert not issues(hass)
        await settle(hass)
        if end == "disabled":
            await hass.config_entries.async_remove(entry.entry_id)


async def test_a_watch_that_has_nothing_new(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Its clock may be wrong after its battery was empty."""
    watch.records = a_day(clock)
    await set_up(watch)
    # It went back to 1970, and is read as always.
    watch.records["heart_rate"].append(heart_rate(9000, 60))
    await visits_while_heard(hass, adapter, watch, clock, seconds=3 * DAY, every=HOUR)
    assert not issues(hass)
    await visits_while_heard(hass, adapter, watch, clock, seconds=DAY, every=HOUR)
    assert issues(hass) == {"nothing_new"}
    watch.records["heart_rate"].append(heart_rate(int(clock.time()) - 60, 60))
    clock.forward(HOUR)
    await hear(hass, adapter, watch)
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


async def test_read_now_is_cut_off(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    """Nothing was read, so it does not look as if it was."""
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    watch.stops_after = 3
    watch.asked.clear()
    with patch("custom_components.withings_ble.session.ANSWER", 60):
        task = asyncio.create_task(press(hass))
        await watch.asked.wait()
        assert await hass.config_entries.async_reload(entry.entry_id)
        with pytest.raises(HomeAssistantError, match="was interrupted"):
            await task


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


async def test_unload_while_nothing_can_be_saved(
    hass: HomeAssistant,
    watch: SimulatedWatch,
    set_up: SetUp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant 2027.1 raises the error. Earlier releases only log it."""
    entry = await set_up(watch)
    no_space = WriteError("No space left on device")
    with patch.object(Store, "_async_write_data", side_effect=no_space):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert "No space left on device" in caplog.text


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


async def test_the_automation_in_the_readme(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """It runs once for each reading, and never without one."""
    calls = async_mock_service(hass, "persistent_notification", "create")
    assert await async_setup_component(hass, "automation", {"automation": example(0)})
    entry = await set_up(cuff)

    def told() -> list[str]:
        messages = [call.data["message"] for call in calls]
        calls.clear()
        return messages

    assert told() == []
    for pressure in (121, 135):
        cuff.readings.append(
            Taken(int(clock.time()) - 9, 1001, pressure, pressure - 40, 60)
        )
        for _ in range(3):
            await hear(hass, adapter, cuff)
            clock.forward(HOUR)
        assert told() == [f"{pressure} / {pressure - 40}"]

        assert await hass.config_entries.async_reload(entry.entry_id)
        for disabled in (ConfigEntryDisabler.USER, None):
            await hass.config_entries.async_set_disabled_by(entry.entry_id, disabled)
        await settle(hass)
        assert state(hass, "systolic_blood_pressure", CUFF) == str(pressure)
        assert told() == []


async def test_a_cuff_that_is_heard_all_the_time(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Nobody has shown when a BPM Connect can be heard, or for how long.

    It does not say whether it has a new reading, so the pauses get longer.
    """
    await set_up(cuff)
    cuff.readings = [Taken(int(clock.time()) - 9, 7001, 120, 80, 60)]
    begin = clock.time()

    async def visits(seconds: float, every: float) -> list[int]:
        found = await visits_while_heard(
            hass, adapter, cuff, clock, seconds=seconds, every=every
        )
        return [round((each - begin) / MINUTE) for each in found]

    assert await visits(HOUR, 30) == [0, 1, 2, 4, 8, 16, 32]
    assert await visits(11 * HOUR, 30) == [64, 128, 256, 496]
    # It works at night as well. Nobody is woken by it.
    assert await visits(12 * HOUR, 5 * MINUTE) == [740, 980, 1220]
    # A new reading comes within that time, and the pauses are short again.
    cuff.readings = [Taken(int(clock.time()) - 9, 7001, 150, 90, 60)]
    assert await visits(HOUR, 30) == [1460, 1461, 1462, 1464, 1468, 1476, 1492]
    assert state(hass, "systolic_blood_pressure", CUFF) == "150"


@pytest.mark.parametrize(
    "more",
    [{}, {"unreachable": True}, {"silent": True}, {"refuses": {"readings": (-1, 999)}}],
    ids=["good", "unreachable", "silent", "refuses"],
)
async def test_a_cuff_that_is_heard_now_and_then(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    set_up: SetUp,
    clock: Clock,
    more: dict[str, Any],
) -> None:
    """With a weak signal, minutes pass between two packets."""
    cuff = SimulatedCuff(readings=[Taken(int(clock.time()) - 9, 7001, 120, 80, 60)])
    for name, value in more.items():
        setattr(cuff, name, value)
    await set_up(cuff)
    with patch("custom_components.withings_ble.session.GREETING", 0.05):
        visits = await visits_while_heard(
            hass, adapter, cuff, clock, seconds=2 * DAY, every=6 * MINUTE
        )
    assert 14 <= len(visits) <= 20


async def test_a_second_reading(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Two in a row are usual. The cuff is heard for a minute after each."""
    await set_up(cuff)
    shown = []
    for pressure in (150, 131, 128):
        cuff.readings.append(Taken(int(clock.time()) - 9, 7001, pressure, 80, 60))
        await visits_while_heard(hass, adapter, cuff, clock, seconds=60, every=5)
        shown.append(state(hass, "systolic_blood_pressure", CUFF))
        clock.forward(60)
    assert shown == ["150", "131", "128"]


async def test_a_reading_that_is_not_over_yet(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The cuff may be heard from the moment on in which somebody turns it on."""
    await set_up(cuff)
    for day in range(3):
        await visits_while_heard(hass, adapter, cuff, clock, seconds=40, every=5)
        cuff.readings.append(Taken(int(clock.time()) - 1, 7001, 120 + day, 80, 60))
        await visits_while_heard(hass, adapter, cuff, clock, seconds=60, every=5)
        assert state(hass, "systolic_blood_pressure", CUFF) == str(120 + day)
        clock.forward(DAY)


@pytest.mark.parametrize("after", [2, 4])
async def test_a_link_that_breaks_once(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
    after: int,
) -> None:
    """There is one more try at once, and then after a minute, while it is awake."""
    await set_up(cuff)
    cuff.readings = [Taken(int(clock.time()) - 9, 7001, 150, 90, 60)]
    cuff.breaks_after = after
    await hear(hass, adapter, cuff)
    assert state(hass, "systolic_blood_pressure", CUFF) == "unknown"
    clock.forward(1)
    await hear(hass, adapter, cuff)
    assert cuff.visits == 2
    cuff.breaks_after = None
    for visits in (2, 3):
        clock.forward(60)
        await hear(hass, adapter, cuff)
        assert cuff.visits == visits
    assert state(hass, "systolic_blood_pressure", CUFF) == "150"


async def test_a_cuff_that_was_silent_is_used_again(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """However long the pause is, it is over then."""
    entry = await set_up(cuff)
    await visits_while_heard(hass, adapter, cuff, clock, seconds=6 * HOUR)
    before = cuff.visits
    clock.forward(HOUR)
    assert entry.runtime_data.data.next_visit > clock.time()
    await hear(hass, adapter, cuff)
    assert cuff.visits == before + 1


@pytest.mark.parametrize(
    "answer", [None, [], [(0x0115, b"")], [(0x0114, b"\0\0")]], ids=str
)
async def test_a_count_that_nobody_understands(
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
    answer: list[tuple[int, bytes]] | None,
) -> None:
    """The readings are asked for all the same."""
    if answer is None:
        cuff.refuses = {"count": (-3, 1)}
    else:
        cuff._say_count = lambda _: iter(  # type: ignore[method-assign]
            [frame(0x010F, *answer)]
        )
    cuff.readings = [Taken(int(clock.time()) - 9, 7001, 150, 90, 60)]
    entry = await set_up(cuff)
    await hear(hass, adapter, cuff)
    assert cuff.questions == ["count", "readings", "battery"]
    assert entry.runtime_data.data.count is None
    assert state(hass, "systolic_blood_pressure", CUFF) == "150"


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
    """Each one is fetched, however many there are."""
    entry = await set_up(cuff)
    for day in range(10):
        cuff.readings.append(Taken(int(clock.time()) - 9, 7001, 120 + day, 80, 60))
        await hear(hass, adapter, cuff)
        assert state(hass, "systolic_blood_pressure", CUFF) == str(120 + day)
        clock.forward(DAY)
    assert cuff.visits == 10
    assert entry.runtime_data.data.count == 10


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
    clock.forward(5)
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
    watch.records["body_temperature"].append(temperature(clock.at(5), 50))
    entry = await set_up(watch)
    await hear(hass, adapter, watch)
    clock.forward(HOUR)
    found: Any = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert found == {
        "model": "ScanWatch 2",
        "firmware": "1234",
        "nearby": True,
        "visits": 1,
        "error": None,
        "refusals": 0,
        "last_read_hours_ago": 1.0,
        "newest_record_hours_ago": {
            "movement": 2.0,
            "blood_oxygen": 7.0,
            "body_temperature": 7.0,
            "heart_rate_variability": 7.0,
        },
        "not_read": {"heart_rate": -2, "respiratory_rate": -3},
        "windows": 9,
        "readings_in_the_cuff": 0,
        "people": 0,
        "ignored": 1,
    }


async def test_no_name_in_the_diagnostics(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    enable_bluetooth: None,
    watch: SimulatedWatch,
    clock: Clock,
    hass_client: ClientSessionGenerator,
) -> None:
    """The Bluetooth stack says which proxy was in use, and that has a name."""
    await async_setup_component(hass, "diagnostics", {})
    entry = entry_of(watch)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    with closing(
        SimulatedAdapter(hass, name="Somebody's bedroom", monotonic=clock.monotonic)
    ) as adapter:
        for text in (
            f"{watch.address}: Failed to connect: Somebody's bedroom (connectable=True)",
            f"error=5 description=Insufficient authentication {watch.address}",
        ):
            with patch.object(SimulatedClient, "connect", side_effect=BleakError(text)):
                await hear(hass, adapter, watch)
            found: Any = await get_diagnostics_for_config_entry(
                hass, hass_client, entry
            )
            assert found["error"] in (
                "NotReachedError('BleakConnectionError')",
                "NeedsPairingError('BleakConnectionError')",
            )
            clock.forward(HOUR)


async def test_the_registry_does_not_give_the_key_away(
    hass: HomeAssistant, adapter: SimulatedAdapter, watch: SimulatedWatch, set_up: SetUp
) -> None:
    await set_up(watch)
    for entity in er.async_get(hass).entities.values():
        assert watch.key not in repr(entity)
    assert entry_of(watch).unique_id == watch.mac.lower()
