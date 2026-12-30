"""What Home Assistant keeps of a device from one visit to the next."""

from dataclasses import asdict, dataclass, field, fields
from datetime import date, tzinfo
from typing import Any, Self

from .digest import HOUR, Totals, day_of, days, midnight, nights, noon, totals
from .protocol import (
    GUEST,
    MOVEMENT,
    Item,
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
# Once in the afternoon it is more than a day. Nobody has shown when a watch
# writes down how the night was.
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

    # When it was read for the last time
    last_read: float | None = None
    firmware: str | None = None
    battery: int | None = None
    # How many records or readings of the last visit made no sense
    ignored: int = 0

    # Both: what is older is in the statistics for good, or was never known.
    since: float = 0

    # Of a watch: the start of the newest record of each stream
    marks: dict[str, int] = field(default_factory=dict)
    # When each stream was read to its end for the last time
    read: dict[str, float] = field(default_factory=dict)
    # Streams that were not, at the last visit. If the watch refused, its reason
    failed: dict[str, int | None] = field(default_factory=dict)
    # Streams that broke off the last time
    cut: list[str] = field(default_factory=list)
    # What was measured and is not in the statistics yet
    values: dict[str, dict[int, float]] = field(default_factory=dict)
    # Days and nights, without a gap
    windows: dict[int, Window] = field(default_factory=dict)
    # Time and value of the newest of each stream
    latest: dict[str, tuple[int, float]] = field(default_factory=dict)
    # The day of waking up, and values
    night: tuple[str, dict[str, float]] | None = None

    # Of a cuff: the latest readings, by their time
    readings: dict[int, Reading] = field(default_factory=dict)
    # The numbers that it has for people, in the order in which they appeared
    people: list[int] = field(default_factory=list)
    # How many had statistics before this cuff was added. None: not known yet
    people_before: int | None = None
    # How many readings it has. None: it did not say
    count: int | None = 0

    @classmethod
    def load(cls, stored: dict[str, Any] | None) -> Self:
        """Return what was stored. JSON has neither tuples nor numbers as keys."""
        if stored is None:
            return cls()
        # Version 0.1.0 had some other fields.
        read = dict.fromkeys(stored["marks"], stored["last_read"] or 0)
        known = {each.name for each in fields(cls)}
        return cls(
            **{"read": read, "people_before": 0}
            | {key: value for key, value in stored.items() if key in known}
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

    @property
    def newest(self) -> int:
        """Return the time of the newest record. 0: there is none."""
        return max([self.until, *(at for at, _ in self.latest.values())])

    def start(self, stream: str, now: float, zone: tzinfo) -> int:
        """Return from when on to ask for records.

        This is a full hour, so an hour that comes again comes as a whole.
        """
        if (mark := self.marks.get(stream)) is None:
            start = now - FIRST
        else:
            start = mark - OVERLAP
            first = self.read.get(stream, 0) < noon(day_of(now, zone), zone) <= now
            # Not if it broke off the last time: it would get no further.
            if first and stream not in self.failed:
                start = min(start, now - LONG_OVERLAP)
        return int(max(min(max(start, now - FARTHEST), now), 0)) // HOUR * HOUR

    def add_records(
        self, stream: str, objects: Objects, start: int, now: float, *, ended: bool
    ) -> None:
        """Take what there is in a stream since ``start``.

        If it broke off before its end, its last hour is not taken, and the next
        visit asks for the same again. If that breaks off as well, the one after
        it goes on from here.
        """
        found: dict[int, Any]
        if stream == MOVEMENT:
            found, senseless = read_windows(objects), 0
        else:
            found, senseless = read_values(stream, objects)
        # A value from before would come without the rest of its hour. Sleep may be
        # written down after the night, and is put where it belongs.
        first = self.since if stream == MOVEMENT and self.windows else start
        good = {at: each for at, each in found.items() if first <= at <= now + AHEAD}
        self.ignored += senseless + len(found) - len(good)
        self.ignored += sum(item == Item.UNREADABLE for item, _ in objects)
        if ended:
            self.read[stream] = now
        elif good:
            last = max(good) // HOUR * HOUR
            good = {at: each for at, each in good.items() if at < last}
        newest = max(good, default=0)
        if stream == MOVEMENT and good:
            if not self.windows:
                self.since = start
            elif (oldest := min(good)) > self.until:
                # The watch no longer has what was in between.
                self.since = oldest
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
        until = max(self.until, self.read.get(MOVEMENT, 0) - PUT_DOWN)
        return nights(self.windows.values(), self.since, until, zone)

    def take_night(self, zone: tzinfo) -> None:
        """Keep the last night. Its records are dropped after a while."""
        for day, night in sorted(self.nights(zone).items()):
            if self.night is None or day.isoformat() >= self.night[0]:
                self.night = (day.isoformat(), night)

    # A cuff

    def add_readings(self, objects: Objects, now: float, *, ended: bool) -> bool:
        """Take readings, and tell whether one is new.

        A cuff sends all that it has each time. If it has dropped one since, the
        rest of that hour must not take the place of the whole.
        """
        found, unreadable = read_readings(objects)
        good = [each for each in found if EARLIEST <= each.at <= now + AHEAD]
        self.ignored += unreadable + len(found) - len(good)
        new = False
        for each in good:
            if each.at < self.since:
                continue
            new |= each.at not in self.readings
            self.readings[each.at] = each
            if each.user > 0 and each.user not in self.people:
                self.people.append(each.user)
        if ended:
            newest = max(self.readings, default=0)
            self.since = max(self.since, (newest - KEEP) // HOUR * HOUR)
        return new

    def person(self, reading: Reading) -> str | None:
        """Return whose reading it is, without the number that the maker uses.

        The first new person gets a number that has no statistics yet.
        """
        if reading.user == GUEST:
            return "guest"
        if reading.user not in self.people:
            return None
        return str((self.people_before or 0) + self.people.index(reading.user) + 1)

    # Both

    def drop_old(self) -> None:
        """Drop what is in the statistics and too old to be needed again."""
        self.values.clear()
        self.since = since = max(self.since, self.until - KEEP)
        self.windows = {at: each for at, each in self.windows.items() if at >= since}
        self.readings = {at: each for at, each in self.readings.items() if at >= since}
