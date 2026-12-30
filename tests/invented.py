"""Invented days and nights of people who do not exist.

All of it is made up. It only has to look like a person, so that the pictures of
the demo make sense and the sums in the tests can be checked.
"""

from datetime import datetime, timedelta, tzinfo
from itertools import pairwise
from math import cos, pi
import random

from .simulated_devices import (
    Record,
    Taken,
    blood_oxygen,
    breathing,
    heart_rate,
    moved,
    slept,
    temperature,
    variability,
)

MINUTE, HOUR = 60, 3600
AWAKE, LIGHT, DEEP, REM = range(4)
# How long it takes to fall asleep
IN_BED = 9 * MINUTE
# The numbers that the cuff has for two people
ONE, TWO = 1001, 1002


def believable_watch(
    now: float, days: int, zone: tzinfo, seed: int = 7
) -> dict[str, list[Record]]:
    """Return what a watch has written down in some days and the nights before."""
    chance = random.Random(seed)
    records: dict[str, list[Record]] = {
        "movement": [],
        "heart_rate": [],
        "blood_oxygen": [],
        "body_temperature": [],
        "heart_rate_variability": [],
        "respiratory_rate": [],
    }
    today = datetime.fromtimestamp(now, zone).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    nights = []
    # The last one is the next night. It says how long today will be.
    for ago in range(days, -2, -1):
        midnight = int((today - timedelta(days=ago)).timestamp())
        asleep = midnight + chance.randint(-55, 25) * MINUTE
        up = midnight + chance.randint(6 * 60 + 25, 7 * 60 + 40) * MINUTE
        nights.append((asleep, up))
    for (asleep, up), (asleep_again, _) in pairwise(nights):
        _night(records, asleep, up, chance)
        _day(records, up, asleep_again - IN_BED, chance)
    for name, found in records.items():
        # Nothing is written down before it is over.
        records[name] = [
            (at, objects)
            for at, objects in found
            if at + int.from_bytes(objects[1][1]) <= now
        ]
    return records


def _night(
    records: dict[str, list[Record]], asleep: int, up: int, chance: random.Random
) -> None:
    """Write down a night: cycles with less and less deep sleep."""
    movement = records["movement"]
    movement.append(slept(asleep - IN_BED, IN_BED, AWAKE))
    at, cycle = asleep, 0
    while at < up:
        for depth, minutes in (
            (LIGHT, chance.randint(16, 34)),
            (DEEP, max(chance.randint(24, 42) - 9 * cycle, 0)),
            (LIGHT, chance.randint(8, 22)),
            (REM, min(chance.randint(6, 12) + 7 * cycle, 38)),
            (AWAKE, chance.choice((0, 2, 3, 6))),
        ):
            seconds = min(minutes * MINUTE, up - at)
            if seconds > 0:
                movement.append(slept(at, seconds, depth))
                at += seconds
        cycle += 1
    # Some nights are better than others.
    calm, rested = chance.uniform(49, 54), chance.uniform(36, 54)
    for at in range(asleep, up, 10 * MINUTE):
        # The heart is slowest some hours into the night.
        share = (at - asleep) / (up - asleep)
        rate = calm + 6 * abs(share - 0.6) + chance.uniform(-1.6, 1.6)
        records["heart_rate"].append(heart_rate(at, round(rate)))
        rmssd = rested + 12 * share + chance.uniform(-9, 9)
        records["heart_rate_variability"].append(variability(at, round(rmssd)))
        records["respiratory_rate"].append(
            breathing(at, chance.choice((13, 14, 14, 15)))
        )
        if at % (30 * MINUTE) < 10 * MINUTE:
            percent = min(chance.gauss(96.2, 0.7), 99)
            records["blood_oxygen"].append(blood_oxygen(at, percent))
            degrees = 36.45 + chance.uniform(-0.08, 0.08)
            records["body_temperature"].append(temperature(at, degrees))


def _day(
    records: dict[str, list[Record]], up: int, end: int, chance: random.Random
) -> None:
    """Write down a day: walks, and long stretches without any."""
    walks = {up + chance.randint(20, 55) * MINUTE: chance.randint(9, 18)}
    for _ in range(chance.randint(4, 8)):
        walks[up + chance.randrange(90, 14 * 60) * MINUTE] = chance.randint(4, 21)
    at = up
    for start, minutes in sorted(walks.items()):
        if start < at:
            continue
        if start > at:
            records["movement"].append(moved(at, start - at))
        for minute in range(start, start + minutes * MINUTE, MINUTE):
            steps = chance.randint(84, 116)
            record = moved(minute, MINUTE, steps, steps * 0.71, steps * 0.041)
            records["movement"].append(record)
        at = start + minutes * MINUTE
    if at < end:
        records["movement"].append(moved(at, end - at))
    for at in range(up, end, 10 * MINUTE):
        walking = any(
            start <= at < start + minutes * MINUTE for start, minutes in walks.items()
        )
        rate = chance.gauss(104, 6) if walking else chance.gauss(71, 5)
        records["heart_rate"].append(heart_rate(at, max(round(rate), 56)))
        if at % (30 * MINUTE) < 10 * MINUTE:
            # Warmest in the late afternoon
            hour = (at - up) / HOUR
            degrees = 36.7 + 0.2 * cos((hour - 10) / 12 * pi)
            degrees += chance.uniform(-0.06, 0.06)
            records["body_temperature"].append(temperature(at, degrees))


def believable_cuff(now: float, days: int, zone: tzinfo, seed: int = 7) -> list[Taken]:
    """Return the readings of two people: one each morning, some in the evening."""
    chance = random.Random(seed)
    today = datetime.fromtimestamp(now, zone).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    readings = []
    for ago in range(days, -1, -1):
        midnight = int((today - timedelta(days=ago)).timestamp())
        times = [(7, ONE), (8, TWO)]
        if ago % 3 == 0:
            times += [(20, ONE), (21, TWO)]
        for hour, user in times:
            at = midnight + hour * HOUR + chance.randint(0, 50) * MINUTE
            top, low, pulse = (117, 75, 61) if user == ONE else (131, 83, 68)
            readings.append(
                Taken(
                    at,
                    user,
                    top + chance.randint(-5, 6),
                    low + chance.randint(-4, 4),
                    pulse + chance.randint(-5, 6),
                )
            )
    return [reading for reading in readings if reading.at <= now]
