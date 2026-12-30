"""The measurements in the long-term statistics, in the hours they belong to."""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime
from statistics import fmean
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.withings_ble.const import DOMAIN
from custom_components.withings_ble.coordinator import device_id
from homeassistant.components.recorder import Recorder, get_instance
from homeassistant.components.recorder.statistics import (
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from .helpers import (
    DAY,
    HOUR,
    MINUTE,
    ZONE,
    Clock,
    MockConfigEntry,
    async_wait_recording_done,
)
from .invented import believable_cuff, believable_watch
from .simulated_devices import (
    SimulatedAdapter,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
    Taken,
    heart_rate,
    moved,
    slept,
    temperature,
)

type SetUp = Callable[[SimulatedDevice], Awaitable[MockConfigEntry]]
type Rows = dict[str, dict[int, tuple[float, float, float]]]


@pytest.fixture
async def mock_recorder_before_hass(async_test_recorder: Any) -> None:
    """Have a recorder ready before Home Assistant is."""


async def visit(
    hass: HomeAssistant, adapter: SimulatedAdapter, device: SimulatedDevice
) -> None:
    """Hear a device, and read it."""
    before = device.visits
    adapter.hear(device)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    assert device.visits == before + 1


async def written(hass: HomeAssistant, device: SimulatedDevice) -> Rows:
    """Return mean, lowest and highest of everything that is there, by the hour."""
    prefix = f"{DOMAIN}:{device_id(device.mac.lower())}_"
    found = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        None,
        "hour",
        None,
        {"mean", "min", "max"},
    )
    rows = {}
    for key, values in found.items():
        if key.startswith(prefix):
            hours = {
                int(row["start"]): (row["mean"], row["min"], row["max"])
                for row in values
            }
            assert len(hours) == len(values), "an hour is there twice"
            rows[key.removeprefix(prefix)] = hours
    return rows


async def test_every_hour_has_what_was_measured_in_it(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    watch.records = {
        "heart_rate": [
            heart_rate(clock.at(3), 50),
            heart_rate(clock.at(3) + 59 * MINUTE, 60),
            heart_rate(clock.at(4), 70),
        ],
        "body_temperature": [
            temperature(clock.at(3), 36.4),
            temperature(clock.at(3.5), 36.5),
        ],
        "movement": [
            moved(clock.at(20, -1), 60, 99),
            slept(clock.at(0.5), 6 * HOUR, 1),
            moved(clock.at(8), 60, 100, 70, 5),
        ],
    }
    await set_up(watch)
    await visit(hass, adapter, watch)
    rows = await written(hass, watch)
    noon = clock.at(12)
    assert rows == {
        "heart_rate": {
            clock.at(3): (55, 50, 60),
            clock.at(4): (70, 70, 70),
        },
        "body_temperature": {clock.at(3): (36.45, 36.4, 36.5)},
        # A night is at noon of the day of waking up. Today is not over yet, and
        # of yesterday the morning is not known.
        "time_asleep": {noon: (6, 6, 6)},
        "light_sleep": {noon: (6, 6, 6)},
        "deep_sleep": {noon: (0, 0, 0)},
        "rem_sleep": {noon: (0, 0, 0)},
        "awake": {noon: (0, 0, 0)},
    }

    clock.forward(clock.at(24) - clock.time())
    for hour in (0, 8):
        watch.records["movement"].append(moved(clock.at(hour), 60, 1, 1, 1))
    clock.forward(8.5 * HOUR)
    await visit(hass, adapter, watch)
    rows = await written(hass, watch)
    assert rows["steps"] == {noon: (100, 100, 100)}
    assert rows["distance"] == {noon: (0.07, 0.07, 0.07)}
    assert rows["active_calories"] == {noon: (5, 5, 5)}


async def test_a_fortnight(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Whatever was measured is there, and only that."""
    clock.forward(8 * HOUR)
    watch.records = believable_watch(clock.time(), 14, ZONE)
    await set_up(watch)
    with patch("custom_components.withings_ble.memory.FIRST", 14 * DAY):
        await visit(hass, adapter, watch)
    rows = await written(hass, watch)
    start = int(clock.time()) - 14 * DAY

    hours = defaultdict(list)
    for at, objects in watch.records["heart_rate"]:
        if at >= start:
            hours[at // HOUR * HOUR].append(objects[2][1][0])
    assert rows["heart_rate"] == {
        at: (pytest.approx(fmean(rates), abs=0.01), min(rates), max(rates))
        for at, rates in hours.items()
    }
    assert len(rows["heart_rate"]) > 14 * 23

    steps: dict[int, int] = defaultdict(int)
    for at, objects in watch.records["movement"]:
        day = datetime.fromtimestamp(at, ZONE).date()
        noon = datetime(day.year, day.month, day.day, 12, tzinfo=ZONE)
        if objects[2][0] == 0x0603:
            steps[int(noon.timestamp())] += int.from_bytes(objects[2][1][:2])
    # The first and the last day are not whole.
    whole = sorted(steps)[1:-1]
    assert len(whole) == 13
    assert {at: mean for at, (mean, *_) in rows["steps"].items()} == {
        at: steps[at] for at in whole
    }
    assert len(rows["time_asleep"]) == 14
    assert all(5 < mean < 9 for mean, *_ in rows["time_asleep"].values())


async def test_nothing_is_written_twice(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Visits that overlap, one that breaks off, a restart, and all once more."""
    until = clock.at(20, 1)
    everything = believable_watch(until, 3, ZONE)

    def write_down() -> None:
        watch.records = {
            name: [each for each in found if each[0] < clock.time() - 60]
            for name, found in everything.items()
        }

    entry = await set_up(watch)
    write_down()
    await visit(hass, adapter, watch)
    first = await written(hass, watch)
    visits = 0
    while clock.time() < until:
        clock.forward(HOUR + 7 * MINUTE)
        write_down()
        visits += 1
        if visits % 5 == 0:
            assert await hass.config_entries.async_reload(entry.entry_id)
        if 7 <= datetime.fromtimestamp(clock.time(), ZONE).hour < 23:
            watch.breaks_after = 9 if visits % 4 == 1 else None
            await visit(hass, adapter, watch)
    watch.breaks_after = None
    clock.forward(HOUR)
    write_down()
    await visit(hass, adapter, watch)
    rows = await written(hass, watch)
    for name, hours in first.items():
        # What was there has only been added to in the hour of the first visit.
        early = {at: row for at, row in hours.items() if at < clock.at(9, -1)}
        assert early.items() <= rows[name].items(), name

    # Read in one go by a Home Assistant that knows nothing, it is the same.
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    get_instance(hass).async_clear_statistics(
        [f"{DOMAIN}:{device_id(watch.mac.lower())}_{name}" for name in rows]
    )
    await async_wait_recording_done(hass)
    assert await written(hass, watch) == {}
    await set_up(watch)
    with patch("custom_components.withings_ble.memory.FIRST", 59 * HOUR):
        await visit(hass, adapter, watch)
    again = await written(hass, watch)
    begin = clock.at(10, -2)
    for name in ("heart_rate", "body_temperature", "blood_oxygen", "respiratory_rate"):
        assert {at: row for at, row in rows[name].items() if at >= begin} == {
            at: row for at, row in again[name].items() if at >= begin
        }
    for name in ("time_asleep", "deep_sleep", "steps", "distance"):
        assert again[name].items() <= rows[name].items(), name
        assert again[name]


async def test_after_some_days_away(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The watch has kept everything in the meantime."""
    everything = believable_watch(clock.at(20, 6), 6, ZONE)
    watch.records = {
        name: [each for each in found if each[0] < clock.time() - 60]
        for name, found in everything.items()
    }
    await set_up(watch)
    await visit(hass, adapter, watch)
    clock.forward(6 * DAY)
    watch.records = {
        name: [each for each in found if each[0] < clock.time() - 60]
        for name, found in everything.items()
    }
    await visit(hass, adapter, watch)
    rows = await written(hass, watch)
    assert sorted(rows["steps"]) == [clock.at(12, day) for day in range(-6, 0)]
    assert sorted(rows["time_asleep"]) == [clock.at(12, day) for day in range(-6, 1)]


async def test_the_readings_of_a_cuff(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Each person has a history, and so has a guest."""
    seven = clock.at(7)
    cuff.readings = [
        Taken(seven, 1001, 123, 45, 67),
        Taken(seven + 60, 1001, 125, 47, 69),
        Taken(seven + 120, 1002, 140, 90, 80),
        Taken(clock.at(8), 0, 110, 70, 60, guest=True),
        Taken(clock.at(9), 0, 111, 71, 61),
    ]
    await set_up(cuff)
    await visit(hass, adapter, cuff)
    expected = {
        "systolic_blood_pressure_1": {seven: (124, 123, 125)},
        "diastolic_blood_pressure_1": {seven: (46, 45, 47)},
        "pulse_1": {seven: (68, 67, 69)},
        "systolic_blood_pressure_2": {seven: (140, 140, 140)},
        "diastolic_blood_pressure_2": {seven: (90, 90, 90)},
        "pulse_2": {seven: (80, 80, 80)},
        "systolic_blood_pressure_guest": {clock.at(8): (110, 110, 110)},
        "diastolic_blood_pressure_guest": {clock.at(8): (70, 70, 70)},
        "pulse_guest": {clock.at(8): (60, 60, 60)},
        "systolic_blood_pressure": {clock.at(9): (111, 111, 111)},
        "diastolic_blood_pressure": {clock.at(9): (71, 71, 71)},
        "pulse": {clock.at(9): (61, 61, 61)},
    }
    assert await written(hass, cuff) == expected

    # The app took them away, and there is one more in the same hour.
    clock.forward(-2.5 * HOUR)
    cuff.readings = [Taken(int(clock.time()), 1001, 127, 49, 71)]
    clock.forward(2.6 * HOUR)
    await visit(hass, adapter, cuff)
    expected["systolic_blood_pressure_1"] = {seven: (125, 123, 127)}
    expected["diastolic_blood_pressure_1"] = {seven: (47, 45, 49)}
    expected["pulse_1"] = {seven: (69, 67, 71)}
    assert await written(hass, cuff) == expected


async def test_two_readings_in_a_row(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Both are there, although the app takes them away soon after."""
    first = clock.at(10)
    cuff.readings = [Taken(first, 1001, 150, 90, 60)]
    await set_up(cuff)
    clock.forward(30)
    await visit(hass, adapter, cuff)
    cuff.readings.append(Taken(first + 90, 1001, 131, 81, 61))
    clock.forward(70)
    await visit(hass, adapter, cuff)
    clock.forward(DAY)
    cuff.readings = [Taken(first + DAY, 1001, 125, 80, 62)]
    await visit(hass, adapter, cuff)
    rows = await written(hass, cuff)
    assert rows["systolic_blood_pressure_1"] == {
        first: (140.5, 131, 150),
        first + DAY: (125, 125, 125),
    }


async def test_a_cuff_that_is_added_again(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """Nobody goes on with the history of somebody else."""
    one, other = 1001, 1002
    first = clock.at(7)
    cuff.readings = [
        Taken(first, one, 110, 70, 60),
        Taken(first + 60, other, 160, 95, 80),
    ]
    entry = await set_up(cuff)
    await visit(hass, adapter, cuff)
    before = await written(hass, cuff)
    assert before["systolic_blood_pressure_2"] == {first: (160, 160, 160)}

    # The one who was the second is the first to use it now.
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    clock.forward(DAY)
    cuff.readings = [Taken(first + DAY, other, 162, 96, 81)]
    entry = await set_up(cuff)
    await visit(hass, adapter, cuff)
    state = hass.states.get("sensor.bpm_connect_systolic_blood_pressure")
    assert state
    assert state.attributes["person"] == "3"
    # It stays like this after a restart.
    assert await hass.config_entries.async_reload(entry.entry_id)
    clock.forward(DAY)
    cuff.readings = [Taken(first + 2 * DAY, one, 112, 71, 61)]
    await visit(hass, adapter, cuff)
    rows = await written(hass, cuff)
    assert {name: rows[name] for name in before} == before
    assert rows["systolic_blood_pressure_3"] == {first + DAY: (162, 162, 162)}
    assert rows["systolic_blood_pressure_4"] == {first + 2 * DAY: (112, 112, 112)}


async def test_a_fortnight_of_readings(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    cuff.readings = believable_cuff(clock.time(), 14, ZONE)
    entry = await set_up(cuff)
    await visit(hass, adapter, cuff)
    rows = await written(hass, cuff)
    assert len(rows["systolic_blood_pressure_1"]) == 15 + 5 - 1
    assert await hass.config_entries.async_reload(entry.entry_id)
    clock.forward(5 * MINUTE)
    await visit(hass, adapter, cuff)
    assert await written(hass, cuff) == rows


async def test_names_and_units(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    adapter: SimulatedAdapter,
    watch: SimulatedWatch,
    cuff: SimulatedCuff,
    set_up: SetUp,
    clock: Clock,
) -> None:
    """The owner's name for a watch tells two of them apart in a graph."""
    watch.records = believable_watch(clock.time(), 2, ZONE)
    cuff.readings = [
        Taken(clock.at(7), 1001, 123, 45, 67),
        Taken(clock.at(8), 0, 110, 70, 60, guest=True),
        Taken(clock.at(9), 0, 111, 71, 61),
    ]
    entry = await set_up(watch)
    await set_up(cuff)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    dr.async_get(hass).async_update_device(device.id, name_by_user="Blue watch")
    with patch("custom_components.withings_ble.memory.FIRST", 2 * DAY):
        await visit(hass, adapter, watch)
    await visit(hass, adapter, cuff)
    found = await get_instance(hass).async_add_executor_job(list_statistic_ids, hass)
    units = {
        each["name"]: (each["statistics_unit_of_measurement"], each["unit_class"])
        for each in found
        if each["source"] == DOMAIN
    }
    hours, pressure = ("h", "duration"), ("mmHg", "pressure")
    assert units == {
        "Blue watch active calories per day": ("kcal", "energy"),
        "Blue watch awake per night": hours,
        "Blue watch blood oxygen": ("%", None),
        "Blue watch body temperature": ("°C", "temperature"),
        "Blue watch deep sleep per night": hours,
        "Blue watch distance per day": ("km", "distance"),
        "Blue watch heart rate": ("bpm", None),
        "Blue watch heart rate variability": ("ms", None),
        "Blue watch light sleep per night": hours,
        "Blue watch REM sleep per night": hours,
        "Blue watch respiratory rate": ("breaths/min", None),
        "Blue watch steps per day": ("steps", None),
        "Blue watch time asleep per night": hours,
        "BPM Connect diastolic blood pressure": pressure,
        "BPM Connect diastolic blood pressure, guest": pressure,
        "BPM Connect diastolic blood pressure, person 1": pressure,
        "BPM Connect pulse": ("bpm", None),
        "BPM Connect pulse, guest": ("bpm", None),
        "BPM Connect pulse, person 1": ("bpm", None),
        "BPM Connect systolic blood pressure": pressure,
        "BPM Connect systolic blood pressure, guest": pressure,
        "BPM Connect systolic blood pressure, person 1": pressure,
    }
    # Of the sensors, only the batteries have statistics of their own.
    assert {each["statistic_id"] for each in found if each["name"] is None} <= {
        "sensor.scanwatch_2_battery",
        "sensor.bpm_connect_battery",
    }
