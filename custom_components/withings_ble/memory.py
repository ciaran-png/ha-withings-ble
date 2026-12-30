"""What Home Assistant keeps of a device from one visit to the next."""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, tzinfo
from typing import Any, Self

from .digest import HOUR, Totals, day_of, days, midnight, nights, totals
from .protocol import (
    GUEST,
    MOVEMENT,
    Objects,
    Reading,
    Window,
    read_readings,
    read_values,
    read_windows,
)

# How far back the first visit to a watch goes
FIRST = 24 * HOUR
# Each visit asks for the last hours again, in case something was added late.
OVERLAP = 2 * HOUR
# Once a day it is more than a day. Nobody has shown when a watch writes down
# how the night was.
LONG_OVERLAP = 36 * HOUR
FARTHEST = 30 * 24 * HOUR
# Long enough to see a day and a night as a whole
KEEP = 48 * HOUR
# A watch that is put down after the night may write nothing more. If there is
# nothing new for this long, the night is over.
PUT_DOWN = 3 * HOUR
# A time before this year or this far ahead comes from a clock that is wrong.
EARLIEST = 1577836800
AHEAD = 10 * 60


@dataclass
class Memory:
    """The place in each stream, the latest records, and what is shown."""

    # The address under which the device was last visited
    address: str | None = None
    # When it may be visited again, at the earliest
    next_visit: float = 0
    # How often in a row it refused the key
    refusals: int = 0

    # When everything was read for the last time
    last_read: float | None = None
    firmware: str | None = None
    battery: int | None = None
    # How many records or readings of the last visit made no sense
    ignored: int = 0

    # Of a watch: the start of the newest record of each stream
    marks: dict[str, int] = field(default_factory=dict)
    # Streams that broke off the last time
    cut: list[str] = field(default_factory=list)
    # Streams that this firmware does not know
    unknown: list[str] = field(default_factory=list)
    # The day of the last long overlap
    looked_back: str | None = None
    # What was measured and is not in the statistics yet
    values: dict[str, dict[int, float]] = field(default_factory=dict)
    # Days and nights, without a gap since then
    windows: dict[int, Window] = field(default_factory=dict)
    since: float = 0
    # Time and value of the newest of each stream
    latest: dict[str, tuple[int, float]] = field(default_factory=dict)
    # The day of waking up, and values
    night: tuple[str, dict[str, float]] | None = None

    # Of a cuff: the latest readings, by their time
    readings: dict[int, Reading] = field(default_factory=dict)
    # The numbers that it has for people, in the order in which they appeared
    people: list[int] = field(default_factory=list)
    count: int = 0
    # How often in a row there were more readings than before
    growing: int = 0

    @classmethod
    def load(cls, stored: dict[str, Any] | None) -> Self:
        """Return what was stored. JSON has neither tuples nor numbers as keys."""
        if stored is None:
            return cls()
        return cls(
            **stored
            | {
                "values": {
                    stream: {int(at): value for at, value in values.items()}
                    for stream, values in stored["values"].items()
                },
                "windows": {each[0]: Window(*each) for each in stored["windows"]},
                "latest": {k: tuple(each) for k, each in stored["latest"].items()},
                "night": stored["night"] and tuple(stored["night"]),
                "readings": {each[0]: Reading(*each) for each in stored["readings"]},
            }
        )

    def dump(self) -> dict[str, Any]:
        """Return a copy of everything, to be stored."""
        return asdict(self) | {
            "values": {
                stream: {str(at): value for at, value in values.items()}
                for stream, values in self.values.items()
            },
            "windows": list(self.windows.values()),
            "readings": list(self.readings.values()),
        }

    # A watch

    @property
    def until(self) -> int:
        """Return up to when the days and nights are known."""
        return max(
            (each.start + each.seconds for each in self.windows.values()), default=0
        )

    def start(self, stream: str, now: float, *, look_back: bool) -> int:
        """Return from when on to ask for records.

        This is a full hour, so an hour that comes again comes as a whole.
        """
        if (mark := self.marks.get(stream)) is None:
            start = now - FIRST
        else:
            start = min(mark - OVERLAP, now - LONG_OVERLAP if look_back else mark)
        return int(min(max(start, now - FARTHEST), now)) // HOUR * HOUR

    def add_records(
        self, stream: str, objects: Objects, start: int, now: float, *, ended: bool
    ) -> None:
        """Take what there is in a stream since ``start``.

        If it broke off before its end, its last hour is not taken, and the next
        visit asks for the same again. If that breaks off as well, the one after
        it goes on from here.
        """
        found: dict[int, Any] = (
            {each.start: each for each in read_windows(objects)}
            if stream == MOVEMENT
            else read_values(stream, objects)
        )
        good = {at: each for at, each in found.items() if _makes_sense(at, now)}
        self.ignored += len(found) - len(good)
        if good and not ended:
            last = max(good) // HOUR * HOUR
            good = {at: each for at, each in good.items() if at < last}
        newest = max(good, default=0)
        if stream == MOVEMENT:
            if start > self.until:
                self.since = start
            self.windows |= good
        elif good:
            self.values.setdefault(stream, {}).update(good)
            if newest >= self.latest.get(stream, (0, 0))[0]:
                self.latest[stream] = (newest, good[newest])
        was_cut = stream in self.cut
        if was_cut:
            self.cut.remove(stream)
        elif not ended:
            self.cut.append(stream)
        if newest and (ended or was_cut):
            self.marks[stream] = max(newest, self.marks.get(stream, 0))

    def looks_back(self, now: float, zone: tzinfo) -> bool:
        """Return whether this is the first visit of an afternoon."""
        local = datetime.fromtimestamp(now, zone)
        return local.hour >= 12 and self.looked_back != day_of(now, zone).isoformat()

    def today(self, now: float, zone: tzinfo) -> Totals:
        """Return what was counted since midnight. Empty: that was not read yet."""
        start = midnight(day_of(now, zone), zone)
        if self.until <= start:
            return {}
        return totals(each for each in self.windows.values() if each.start >= start)

    def days(self, zone: tzinfo) -> dict[date, Totals]:
        """Return the days that are known from midnight to midnight."""
        return days(self.windows.values(), self.since, self.until, zone)

    def nights(self, zone: tzinfo) -> dict[date, Totals]:
        """Return the nights that are known as a whole."""
        until = max(self.until, (self.last_read or 0) - PUT_DOWN)
        return nights(self.windows.values(), self.since, until, zone)

    def take_night(self, zone: tzinfo) -> None:
        """Keep the last night. Its records are dropped after a while."""
        for day, night in sorted(self.nights(zone).items()):
            if self.night is None or day.isoformat() >= self.night[0]:
                self.night = (day.isoformat(), night)

    # A cuff

    def add_readings(self, objects: Objects, now: float) -> None:
        """Take readings. A cuff sends all that it has each time."""
        found, unreadable = read_readings(objects)
        good = [each for each in found if _makes_sense(each.at, now)]
        self.ignored += unreadable + len(found) - len(good)
        for each in good:
            self.readings[each.at] = each
            if each.user > 0 and each.user not in self.people:
                self.people.append(each.user)

    def person(self, reading: Reading) -> str | None:
        """Return whose reading it is, without the number that the maker uses."""
        if reading.user == GUEST:
            return "guest"
        return str(self.people.index(reading.user) + 1) if reading.user > 0 else None

    # Both

    def drop_old(self) -> None:
        """Drop what is in the statistics and too old to be needed again."""
        self.values.clear()
        oldest = self.until - KEEP
        if oldest > self.since:
            self.since = oldest
            self.windows = {
                at: each for at, each in self.windows.items() if at >= oldest
            }
        # Those of one hour stay together.
        oldest = (max(self.readings, default=0) - KEEP) // HOUR * HOUR
        self.readings = {at: each for at, each in self.readings.items() if at >= oldest}


def _makes_sense(at: int, now: float) -> bool:
    return EARLIEST <= at <= now + AHEAD
