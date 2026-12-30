"""What is kept between visits, and what it adds up to."""

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.withings_ble.digest import days, nights, noon, totals
from custom_components.withings_ble.memory import (
    FARTHEST,
    FIRST,
    KEEP,
    LONG_OVERLAP,
    OVERLAP,
    Memory,
)
from custom_components.withings_ble.protocol import MOVEMENT, Item, Objects, Window
from homeassistant.helpers.json import json_bytes
from homeassistant.util.json import json_loads

from .helpers import DAY, HOUR, MINUTE, ZONE
from .simulated_devices import Record, Taken, group, heart_rate, moved, slept
from .test_protocol import BY_ID, objects

LIGHT, DEEP, REM = 1, 2, 3
NEVER = 10**10
T0 = 1_700_000_000
# In the afternoon, on the hour
NOW = int(datetime(2026, 3, 5, 15, tzinfo=ZONE).timestamp())


def at(day: int, hour: float, month: int = 3) -> int:
    """Return a time of 2026 in California."""
    return int(datetime(2026, month, day, tzinfo=ZONE).timestamp() + hour * HOUR)


def flat(*records: Record) -> Objects:
    """Return what a watch sends for these records."""
    return [each for _, found in records for each in found]


def readings(*taken: Taken) -> Objects:
    """Return what a cuff sends for these readings."""
    return [each for reading in taken for each in group(reading)]


# Days and nights


def test_a_night() -> None:
    night = [Window(*each) for each in BY_ID["night-invented"]["means"]]
    found = nights(night, 0, NEVER, ZoneInfo("UTC"))
    assert found == {
        date(2023, 11, 15): {
            "sleep_start": 1700000600,
            "sleep_end": 1700008160,
            "time_asleep": round((4560 + 780 + 1980) / HOUR, 2),
            "awake": round(240 / HOUR, 2),
            "light_sleep": round(4560 / HOUR, 2),
            "deep_sleep": round(780 / HOUR, 2),
            "rem_sleep": round(1980 / HOUR, 2),
        }
    }


def test_a_night_has_to_be_known_as_a_whole() -> None:
    start, end = at(4, 23), at(5, 5)
    night = [Window(start, 6 * HOUR, level=LIGHT)]
    known = 45 * MINUTE
    assert nights(night, start - known, end + known, ZONE)
    assert not nights(night, start - known + 1, end + known, ZONE)
    assert not nights(night, start - known, end + known - 1, ZONE)


def test_what_is_left_of_a_day_is_not_taken_for_its_night() -> None:
    nap = Window(at(5, 15), HOUR, level=LIGHT)
    assert nights([nap], at(5, 0), NEVER, ZONE)
    assert not nights([nap], at(5, 0) + 1, NEVER, ZONE)
    # The night has begun before anything is known, and may have been longer.
    night = Window(at(4, 23.5), 6 * HOUR, level=LIGHT)
    assert not nights([night, nap], night.start, NEVER, ZONE)


def test_a_sleep_with_breaks() -> None:
    first = Window(at(5, 0), 2 * HOUR, level=LIGHT)
    second = Window(at(5, 2.75), 2 * HOUR, level=REM)
    found = nights([second, first], 0, NEVER, ZONE)[date(2026, 3, 5)]
    assert (found["time_asleep"], found["awake"]) == (4, 0.75)
    # A minute longer, and these are two. The longer one counts.
    third = Window(at(5, 5.5), 3 * HOUR, level=DEEP)
    found = nights([first, second, third], 0, NEVER, ZONE)[date(2026, 3, 5)]
    assert found["sleep_start"] == first.start
    found = nights([first, third], 0, NEVER, ZONE)[date(2026, 3, 5)]
    assert (found["time_asleep"], found["sleep_start"]) == (3, third.start)


def test_a_nap_counts_only_if_it_was_long_enough() -> None:
    def nap(minutes: int) -> dict[date, dict[str, float]]:
        return nights([Window(at(5, 14), minutes * MINUTE, level=1)], 0, NEVER, ZONE)

    assert nap(30)
    assert not nap(29)
    assert not nights([], 0, NEVER, ZONE)


def test_a_night_belongs_to_the_day_of_waking_up() -> None:
    night = [Window(at(4, 22), 3 * HOUR, level=LIGHT)]
    assert list(nights(night, 0, NEVER, ZONE)) == [date(2026, 3, 5)]


def test_totals() -> None:
    assert totals(
        [
            Window(at(5, 9), 60, 94, 0.0718, 2.45),
            Window(at(5, 10), 60, 6, 0.0042, 0.15, level=0),
            # A watch does not count the steps in the sleep either.
            Window(at(5, 3), 60, 50, 1, 1, level=LIGHT),
        ]
    ) == {"steps": 100, "distance": 0.076, "active_calories": 2.6}
    assert totals([]) == {"steps": 0, "distance": 0, "active_calories": 0}


@pytest.mark.parametrize(
    ("month", "day", "hours"),
    [(3, 5, 24), (3, 8, 23), (11, 1, 25)],
    ids=["ordinary", "spring", "fall"],
)
def test_a_day_is_known_from_midnight_to_midnight(
    month: int, day: int, hours: int
) -> None:
    start = at(day, 0, month)
    end = start + hours * HOUR
    windows = [Window(start, 60, 10), Window(end - 60, 60, 5), Window(end, 60, 1)]
    this = date(2026, month, day)
    assert days(windows, start, end, ZONE)[this]["steps"] == 15
    assert this not in days(windows, start + 1, end, ZONE)
    assert this not in days(windows, start, end - 1, ZONE)
    assert datetime.fromtimestamp(noon(this, ZONE), ZONE).hour == 12


def test_noon_is_a_full_hour_everywhere() -> None:
    """The statistics only take full hours."""
    for name in ("Asia/Kolkata", "Asia/Kathmandu", "Pacific/Chatham", "UTC"):
        zone = ZoneInfo(name)
        hour = noon(date(2026, 3, 5), zone)
        assert hour % HOUR == 0
        assert datetime.fromtimestamp(hour, zone).date() == date(2026, 3, 5)


# From when on to ask


def test_where_a_question_starts() -> None:
    memory = Memory(read={"heart_rate": NOW})

    def start(mark: float | None, now: int = NOW) -> int:
        memory.marks = {} if mark is None else {"heart_rate": int(mark)}
        return memory.start("heart_rate", now, ZONE)

    assert start(None) == NOW - FIRST
    assert start(None, NOW + 59 * MINUTE) == NOW - FIRST
    assert start(NOW) == NOW - OVERLAP
    assert start(NOW - 1) == NOW - OVERLAP - HOUR
    assert start(NOW - 10 * DAY) == NOW - 10 * DAY - OVERLAP
    assert start(NOW - 40 * DAY) == NOW - FARTHEST
    # The clock of Home Assistant was ahead the last time.
    assert start(NOW + 30 * DAY) == NOW
    # It starts in 1970. No message has room for a time before that.
    assert start(None, 1000) == 0


def test_a_long_look_back_once_a_day() -> None:
    """Each list has its own: one that was not read yet has not had it."""
    memory = Memory(marks=dict.fromkeys(["heart_rate", MOVEMENT], at(5, 11)))

    def looks_back(day: int, hour: float, stream: str = "heart_rate") -> bool:
        now = at(day, hour)
        start = memory.start(stream, now, ZONE)
        assert start in (at(5, 9), at(day, hour // 1) - LONG_OVERLAP)
        return start != at(5, 9)

    assert not looks_back(5, 11.9)
    assert looks_back(5, 12)
    memory.read["heart_rate"] = at(5, 12)
    assert not looks_back(5, 12.5)
    assert looks_back(5, 12.5, MOVEMENT)
    # A list that broke off is not made longer.
    memory.failed[MOVEMENT] = None
    assert not looks_back(5, 13, MOVEMENT)
    # What was not read for a day is behind by more than that.
    memory.marks["heart_rate"] = at(3, 11)
    assert memory.start("heart_rate", at(6, 13), ZONE) == at(3, 9)


# Taking records


def test_a_list_that_ended() -> None:
    memory = Memory()
    records = flat(heart_rate(NOW - 90 * MINUTE, 60), heart_rate(NOW - MINUTE, 70))
    memory.add_records("heart_rate", records, NOW - FIRST, NOW, ended=True)
    assert memory.values == {"heart_rate": {NOW - 5400: 60, NOW - 60: 70}}
    assert memory.latest == {"heart_rate": (NOW - 60, 70)}
    assert memory.marks == {"heart_rate": NOW - 60}
    # An older one that comes late does not become the latest.
    memory.add_records(
        "heart_rate",
        flat(heart_rate(NOW - 2 * HOUR, 50)),
        NOW - FIRST,
        NOW,
        ended=True,
    )
    assert memory.latest == {"heart_rate": (NOW - 60, 70)}
    assert memory.marks == {"heart_rate": NOW - 60}


def test_a_list_that_broke_off_is_asked_for_again() -> None:
    memory = Memory()
    records = flat(*(heart_rate(NOW - i * 20 * MINUTE, 60) for i in range(12, 0, -1)))
    for visit in (1, 2):
        memory.add_records("heart_rate", records, NOW - FIRST, NOW, ended=False)
        # Its last hour may lack something, and is left out.
        assert max(memory.values["heart_rate"]) == NOW - HOUR - 20 * MINUTE
        if visit == 1:
            assert memory.cut == ["heart_rate"]
            assert memory.marks == {}
    # The second time in a row, the next visit goes on from there.
    assert memory.cut == []
    assert memory.marks == {"heart_rate": NOW - HOUR - 20 * MINUTE}
    memory.add_records("heart_rate", [], NOW - FIRST, NOW, ended=False)
    assert memory.cut == ["heart_rate"]
    memory.add_records("heart_rate", records, NOW - FIRST, NOW, ended=True)
    assert memory.cut == []
    assert memory.marks == {"heart_rate": NOW - 20 * MINUTE}


def test_nothing_new() -> None:
    memory = Memory(marks={"heart_rate": NOW - DAY})
    memory.add_records("heart_rate", [], NOW - DAY, NOW, ended=True)
    memory.add_records(MOVEMENT, [], NOW - DAY, NOW, ended=True)
    assert memory.values == {}
    assert memory.marks == {"heart_rate": NOW - DAY}
    assert memory.today(NOW, ZONE) == {}


def test_times_that_make_no_sense() -> None:
    memory = Memory()
    start = NOW - FIRST
    records = flat(
        *(heart_rate(time, 60) for time in (1, start - 1, start, NOW + 600, NOW + 601))
    )
    memory.add_records("heart_rate", records, start, NOW, ended=True)
    assert memory.values == {"heart_rate": {start: 60, NOW + 600: 60}}
    assert memory.ignored == 3


def test_an_hour_only_comes_as_a_whole() -> None:
    """One record of an hour must not take the place of all that it had."""
    memory = Memory(marks={"heart_rate": NOW})
    start = memory.start("heart_rate", NOW, ZONE)
    late = flat(heart_rate(start - 2 * MINUTE, 90), heart_rate(start, 60))
    memory.add_records("heart_rate", late, start, NOW, ended=True)
    assert memory.values == {"heart_rate": {start: 60}}
    assert memory.ignored == 1


def test_sleep_that_is_written_down_after_the_night() -> None:
    """It comes with the next answer, and starts before the time that was asked for."""
    memory = Memory()
    still = [moved(each, HOUR) for each in range(at(4, 12), at(5, 7), HOUR)]
    memory.add_records(MOVEMENT, flat(*still), at(4, 12), at(5, 7), ended=True)
    start = memory.start(MOVEMENT, at(5, 8), ZONE)
    assert start == at(5, 4)
    late = [slept(at(5, hour), HOUR, LIGHT) for hour in range(7)]
    found = flat(*late, moved(at(5, 7), HOUR, 50))
    memory.add_records(MOVEMENT, found, start, at(5, 8), ended=True)
    assert memory.nights(ZONE)[date(2026, 3, 5)]["time_asleep"] == 7
    assert memory.ignored == 0
    # What is older than all that is kept has no place any more.
    old = flat(moved(at(4, 12) - 60, 60, 9))
    memory.add_records(MOVEMENT, old, start, at(5, 8), ended=True)
    assert min(memory.windows) == at(4, 12)
    assert memory.ignored == 1


def test_what_makes_no_sense_is_counted() -> None:
    memory = Memory()
    odd = (int(Item.UNREADABLE), b"")
    records = flat(
        *(heart_rate(NOW + i, value) for i, value in enumerate((60, 251, 62)))
    )
    records[-1] = odd
    memory.add_records("heart_rate", records, NOW - FIRST, NOW, ended=True)
    assert memory.values == {"heart_rate": {NOW: 60}}
    assert memory.ignored == 2
    memory.add_records(MOVEMENT, [odd], NOW - FIRST, NOW, ended=True)
    assert memory.ignored == 3


def test_a_window_that_was_still_running_is_replaced() -> None:
    memory = Memory()
    found = objects(BY_ID["second-read-of-the-same-span"])
    cut = next(i for i, (item, _) in enumerate(found) if item == 0x0100) + 1
    for part in (found[:cut], found[cut:]):
        memory.add_records(MOVEMENT, part, T0 // HOUR * HOUR, T0 + 1020, ended=True)
    assert memory.today(T0 + 1020, ZONE)["steps"] == 65
    assert memory.until == T0 + 1020


def test_no_minute_is_lost_and_none_counts_twice() -> None:
    """A watch writes a minute down when it is over, and is read once an hour.

    Asking from the time of the last visit on would lose some minutes.
    """
    memory = Memory()
    begin = at(5, 0)
    minutes = {begin + i * MINUTE: 10 + i % 7 for i in range(24 * 60)}
    for now in range(begin + 30 * MINUTE + 30, begin + 25 * HOUR, HOUR):
        start = memory.start(MOVEMENT, now, ZONE)
        records = (
            moved(each, 60, steps)
            for each, steps in minutes.items()
            if start <= each <= now - MINUTE
        )
        memory.add_records(MOVEMENT, flat(*records), start, now, ended=True)
        memory.drop_old()
    assert len(memory.windows) == len(minutes)
    memory.add_records(MOVEMENT, flat(moved(at(6, 0))), at(5, 22), at(6, 1), ended=True)
    assert memory.days(ZONE)[date(2026, 3, 5)]["steps"] == sum(minutes.values())


def test_today() -> None:
    memory = Memory()
    records = flat(moved(at(4, 23), HOUR, 500), moved(at(5, 9), 60, 40, 30, 2))
    memory.add_records(MOVEMENT, records, at(4, 9), at(5, 10), ended=True)
    assert memory.today(at(5, 10), ZONE) == {
        "steps": 40,
        "distance": 0.03,
        "active_calories": 2,
    }
    # The next day has not been read.
    assert memory.today(at(6, 0.1), ZONE) == {}


def test_a_gap_is_not_taken_for_a_day_without_steps() -> None:
    """A watch that was away for long has dropped its oldest records.

    What it still has of the first day begins somewhere in the middle.
    """
    memory = Memory()
    records = flat(moved(at(1, 1), 60, 10), moved(at(2, 1), 60, 10))
    memory.add_records(MOVEMENT, records, at(1, 0) - HOUR, at(2, 2), ended=True)
    assert list(memory.days(ZONE)) == [date(2026, 3, 1)]
    sleeps = [slept(at(day, 1), 6 * HOUR, LIGHT) for day in (5, 6)]
    records = flat(*(moved(at(day, 9), 60, 10) for day in (5, 6, 7)), *sleeps)
    memory.add_records(MOVEMENT, records, at(1, 23), at(7, 10), ended=True)
    assert memory.since == at(5, 1)
    assert list(memory.days(ZONE)) == [date(2026, 3, 6)]
    assert list(memory.nights(ZONE)) == [date(2026, 3, 6)]


def test_a_clock_that_was_ahead_changes_nothing() -> None:
    """Home Assistant asked for what is in the future. There was nothing."""
    memory = Memory()
    watch = [
        record
        for day in range(1, 7)
        for record in (
            slept(at(day, 0), 7 * HOUR, LIGHT),
            moved(at(day, 9), HOUR, 100),
        )
    ]
    for day in range(2, 7):
        # On one day, it was read when the clock was wrong, and later once more.
        for ahead in (40 * DAY, 400 * DAY, 0) if day == 4 else (0,):
            now = at(day, 10) + ahead
            start = memory.start(MOVEMENT, now, ZONE)
            found = flat(*(each for each in watch if start <= each[0] < at(day, 10)))
            memory.add_records(MOVEMENT, found, start, now, ended=True)
            if not ahead:
                assert (date(2026, 3, day - 1) in memory.days(ZONE)) == (day > 2)
                assert date(2026, 3, day) in memory.nights(ZONE)
            memory.drop_old()


def test_the_last_night_stays() -> None:
    memory = Memory()
    records = flat(slept(at(5, 1), 5 * HOUR, LIGHT), moved(at(5, 8)))
    memory.add_records(MOVEMENT, records, at(4, 12), at(5, 9), ended=True)
    memory.take_night(ZONE)
    assert memory.night
    assert memory.night[0] == "2026-03-05"
    later = at(8, 9)
    memory.add_records(MOVEMENT, flat(moved(later - 60)), at(5, 6), later, ended=True)
    memory.take_night(ZONE)
    memory.drop_old()
    memory.take_night(ZONE)
    assert memory.nights(ZONE) == {}
    assert memory.night[0] == "2026-03-05"


@pytest.mark.parametrize(
    "sleeps",
    [
        # Seven hours, and one in the afternoon
        [(0, 7), (15, 1)],
        # Awake for an hour toward the morning
        [(0, 4.5), (5.5, 2)],
        [(0, 4.5), (5.5, 1), (15, 1)],
    ],
)
def test_a_nap_does_not_take_the_place_of_the_night(
    sleeps: list[tuple[float, float]],
) -> None:
    """Not even when the night has become too old to be kept."""
    memory = Memory()
    asleep = [(at(5, begin), int(hours * HOUR)) for begin, hours in sleeps]
    watch = [slept(begin, seconds, LIGHT) for begin, seconds in asleep] + [
        moved(each, HOUR // 2, 1)
        for each in range(at(4, 0), at(9, 0), HOUR // 2)
        if not any(begin <= each < begin + seconds for begin, seconds in asleep)
    ]
    shown = set()
    for now in range(at(5, 9), at(8, 23), HOUR):
        start = memory.start(MOVEMENT, now, ZONE)
        found = flat(*(each for each in watch if start <= each[0] <= now - HOUR))
        memory.add_records(MOVEMENT, found, start, now, ended=True)
        shown |= {night["sleep_start"] for night in memory.nights(ZONE).values()}
        memory.take_night(ZONE)
        assert memory.night
        memory.drop_old()
    assert shown == {at(5, 0)}
    assert memory.night[1]["sleep_start"] == at(5, 0)


def test_a_watch_that_is_put_down_after_the_night() -> None:
    memory = Memory()
    records = flat(slept(at(5, 1), 5 * HOUR, LIGHT))
    memory.add_records(MOVEMENT, records, at(4, 12), at(5, 9), ended=True)
    assert not memory.nights(ZONE)
    memory.read[MOVEMENT] = at(5, 9.7)
    # That something else was read says nothing about the night.
    memory.read["heart_rate"] = memory.last_read = at(5, 12)
    assert not memory.nights(ZONE)
    memory.read[MOVEMENT] = at(5, 9.75)
    assert memory.nights(ZONE)


def test_old_records_are_dropped() -> None:
    memory = Memory()
    start = NOW - 5 * DAY
    records = flat(*(moved(each, HOUR, 1) for each in range(start, NOW, HOUR)))
    memory.add_records(MOVEMENT, records, start, NOW, ended=True)
    memory.add_records(
        "heart_rate", flat(heart_rate(start, 60)), start, NOW, ended=True
    )
    memory.drop_old()
    assert min(memory.windows) == memory.since == NOW - KEEP
    assert memory.values == {}
    assert memory.latest == {"heart_rate": (start, 60)}
    assert memory.newest == NOW


# A cuff


def test_people() -> None:
    memory = Memory()
    taken = [
        Taken(NOW - 50, 7002, 139, 88, 75),
        Taken(NOW - 40, 7001, 121, 79, 64),
        Taken(NOW - 30, 7002, 135, 85, 70),
        Taken(NOW - 20, 0, 118, 76, 70, guest=True),
        Taken(NOW - 10, 0, 118, 76, 70),
        Taken(1, 7003, 118, 76, 70),
    ]
    assert memory.add_readings(readings(*taken), NOW, ended=True)
    expected = ["1", "2", "1", "guest", None]
    assert [memory.person(each) for each in memory.readings.values()] == expected
    # The one with a clock that was not set
    assert memory.ignored == 1
    assert memory.people == [7002, 7001]
    # The next ones, if there are statistics of three people already
    memory.people_before = 3
    expected = ["4", "5", "4", "guest", None]
    assert [memory.person(each) for each in memory.readings.values()] == expected


def test_a_reading_is_new_only_once() -> None:
    memory = Memory()
    first, second = Taken(NOW - 90, 1, 150, 90, 70), Taken(NOW - 9, 1, 131, 84, 66)
    assert memory.add_readings(readings(first), NOW, ended=True)
    assert not memory.add_readings(readings(first), NOW, ended=True)
    assert memory.add_readings(readings(first, second), NOW, ended=True)
    assert not memory.add_readings([], NOW, ended=True)


def test_a_cuff_that_has_dropped_its_oldest_reading() -> None:
    """The hour in which it was taken was written down as a whole."""
    memory = Memory()
    taken = [
        Taken(NOW - 4 * DAY, 1, 150, 90, 70),
        Taken(NOW - 4 * DAY + 60, 1, 120, 80, 70),
        Taken(NOW, 1, 118, 78, 70),
    ]
    memory.add_readings(readings(*taken[:2]), NOW - 3 * DAY, ended=True)
    # A list that broke off may have more of the old ones.
    memory.add_readings(readings(taken[2]), NOW, ended=False)
    memory.drop_old()
    assert len(memory.readings) == 3
    memory.add_readings(readings(*taken), NOW, ended=True)
    memory.drop_old()
    assert list(memory.readings) == [NOW]
    memory.add_readings(readings(*taken[1:]), NOW, ended=True)
    assert list(memory.readings) == [NOW]
    assert memory.people == [1]


# Storage


def test_it_survives_a_restart() -> None:
    memory = Memory(address="42:00:00:00:00:01", next_visit=1.5, people_before=2)
    memory.failed = {"heart_rate": -3, "blood_oxygen": None}
    records = flat(slept(at(5, 1), 5 * HOUR, LIGHT), moved(at(5, 8), 60, 1, 1.5, 0.25))
    memory.add_records(MOVEMENT, records, at(4, 12), at(5, 9), ended=True)
    memory.add_records(
        "body_temperature", flat(heart_rate(NOW, 60)), NOW - DAY, NOW, ended=False
    )
    memory.add_records("heart_rate", flat(heart_rate(NOW, 60)), NOW, NOW, ended=True)
    memory.add_readings(readings(Taken(NOW, 7001, 121, 79, 64)), NOW, ended=True)
    memory.take_night(ZONE)
    stored = json_loads(json_bytes(memory.dump()))
    assert isinstance(stored, dict)
    assert Memory.load(stored) == memory
    assert Memory.load(None) == Memory()


def test_what_version_0_1_0_has_stored() -> None:
    windows = [[at(5, 1), 5 * HOUR, 0, 0, 0, LIGHT], [at(5, 8), 60, 1, 1.5, 0.25, None]]
    stored: dict[str, Any] = {
        "address": "42:00:00:00:00:01",
        "next_visit": 1.5,
        "refusals": 0,
        "last_read": at(5, 9),
        "firmware": "1234",
        "battery": 62,
        "ignored": 0,
        "marks": {MOVEMENT: at(5, 8), "heart_rate": at(5, 7)},
        "cut": [],
        "unknown": ["respiratory_rate"],
        "looked_back": "2026-03-04",
        "values": {},
        "windows": windows,
        "since": at(4, 0),
        "latest": {"heart_rate": [at(5, 7), 60]},
        "night": None,
        "readings": [[NOW, 7002, 121, 79, 64], [NOW + 60, 7001, 131, 84, 66]],
        "people": [7001, 7002],
        "count": 2,
        "growing": 1,
    }
    memory = Memory.load(json_loads(json_bytes(stored)))  # type: ignore[arg-type]
    assert memory.read == {MOVEMENT: at(5, 9), "heart_rate": at(5, 9)}
    assert memory.start(MOVEMENT, at(5, 10), ZONE) == at(5, 6)
    assert memory.today(at(5, 10), ZONE)["steps"] == 1
    # The one that was not known is asked again, and people keep their numbers.
    assert memory.failed == {}
    assert [memory.person(each) for each in memory.readings.values()] == ["2", "1"]
    assert Memory.load(stored | {"last_read": None}).read == {
        MOVEMENT: 0,
        "heart_rate": 0,
    }
    assert Memory.load(json_loads(json_bytes(memory.dump()))) == memory  # type: ignore[arg-type]


def test_what_is_stored_does_not_change_afterward() -> None:
    """Home Assistant writes it a moment later, in another thread."""
    memory = Memory()
    memory.add_records("heart_rate", flat(heart_rate(NOW, 60)), NOW, NOW, ended=True)
    stored = memory.dump()
    before = json_bytes(stored)
    memory.drop_old()
    memory.marks["heart_rate"] = 0
    memory.latest.clear()
    memory.people.append(1)
    assert json_bytes(stored) == before
