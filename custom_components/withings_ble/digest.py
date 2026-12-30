"""What the records of a watch add up to: hours, days and nights."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from datetime import date, datetime, time, timedelta, tzinfo

from .protocol import Window

HOUR = 3600
# Seconds. Sleep that is interrupted for longer than this ends, as in withouthings.
GAP = 45 * 60
# Less sleep than this is not worth a mention.
SHORTEST = 30 * 60

_DEPTHS = {"light_sleep": 1, "deep_sleep": 2, "rem_sleep": 3}

type Totals = dict[str, float]


def day_of(at: float, zone: tzinfo) -> date:
    """Return the day in Home Assistant's time zone."""
    return datetime.fromtimestamp(at, zone).date()


def midnight(day: date, zone: tzinfo) -> float:
    """Return when a day begins."""
    return datetime.combine(day, time(), zone).timestamp()


def noon(day: date, zone: tzinfo) -> int:
    """Return the hour that stands for a whole day or night in the statistics."""
    return int(datetime.combine(day, time(12), zone).timestamp()) // HOUR * HOUR


def by_hour(values: Mapping[int, float]) -> dict[int, list[float]]:
    """Sort values by the hour in which they were measured."""
    hours: dict[int, list[float]] = {}
    for at, value in sorted(values.items()):
        hours.setdefault(at // HOUR * HOUR, []).append(value)
    return hours


def totals(windows: Iterable[Window]) -> Totals:
    """Add up what was counted. Steps in the sleep do not count on a watch."""
    awake = [window for window in windows if not window.level]
    return {
        "steps": sum(window.steps for window in awake),
        "distance": round(sum(window.distance for window in awake), 3),
        "active_calories": round(sum(window.calories for window in awake), 1),
    }


def days(
    windows: Iterable[Window], since: float, until: float, zone: tzinfo
) -> dict[date, Totals]:
    """Return the totals of the days that were read from beginning to end."""
    found: dict[date, list[Window]] = defaultdict(list)
    for window in windows:
        found[day_of(window.start, zone)].append(window)
    return {
        day: totals(of_day)
        for day, of_day in found.items()
        if since <= midnight(day, zone)
        and midnight(day + timedelta(days=1), zone) <= until
    }


def nights(
    windows: Iterable[Window], since: float, until: float, zone: tzinfo
) -> dict[date, Totals]:
    """Return the nights that are over, by the day of waking up.

    Start and end are times, everything else is in hours. If there is more than
    one sleep on a day, the longest counts.
    """
    found: dict[date, Totals] = {}
    unknown: date | None = None
    for sleep in _sleeps(windows):
        start, end = sleep[0].start, _end(sleep[-1])
        day = day_of(end, zone)
        if since > midnight(day, zone) or start - since < GAP:
            # The day may have had a longer sleep before, or this one began before.
            unknown = day
        depths: Counter[int | None] = Counter()
        for window in sleep:
            depths[window.level] += window.seconds
        asleep = depths.total()
        # Without the time after it, more may belong to it.
        if day == unknown or asleep < SHORTEST or until - end < GAP:
            continue
        seconds = {"time_asleep": asleep, "awake": max(end - start - asleep, 0)} | {
            key: depths[level] for key, level in _DEPTHS.items()
        }
        night: Totals = {"sleep_start": start, "sleep_end": end}
        night |= {key: round(each / HOUR, 2) for key, each in seconds.items()}
        if day not in found or night["time_asleep"] > found[day]["time_asleep"]:
            found[day] = night
    return found


def _end(window: Window) -> int:
    return window.start + window.seconds


def _sleeps(windows: Iterable[Window]) -> Iterator[list[Window]]:
    sleep: list[Window] = []
    for window in sorted(window for window in windows if window.level):
        if sleep and window.start - _end(sleep[-1]) > GAP:
            yield sleep
            sleep = []
        sleep.append(window)
    if sleep:
        yield sleep
