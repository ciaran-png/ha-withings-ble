# SPDX-License-Identifier: MIT
#
# The messages, the way to sign in and the meaning of the records follow these
# projects, which worked them out:
# https://github.com/sixhobbits/mitwit (commit f673dc6)
# https://github.com/DavidVentura/withouthings (commit 05688e6)
# https://github.com/pierosavi/withings-local (commit 320a719)
# All three are under the MIT license:
#
# Copyright (c) 2026 Gareth Dwyer
# Copyright 2026 (withouthings)
# Copyright (c) 2026 pierosavi
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The messages of a Withings watch or cuff, and what they mean.

A message is the byte 1, a command, a length, and objects. An object is a type,
a length and data. All numbers are big-endian. If the device begins, one of the
upper two bits of the command is set.

Nothing here connects to anything or needs Home Assistant. The maker has not
published any of this: the README names the projects that worked it out.
"""

from collections.abc import Callable, Iterator
from enum import IntEnum
from hashlib import sha1
from hmac import compare_digest
import re
from typing import NamedTuple, Self


class Kind(IntEnum):
    """The devices that can be read, by the number of their model."""

    CUFF = 45
    WATCH = 94


_PROOF = f"01 0128 0040  0123 0015 14 {'.' * 40}  0122 0023 11 {'.' * 34} 10 {'.' * 32}"
_RECORDS = "0506 0006 ........ 0000"

# Everything that is ever sent, in hexadecimal. The dots are filled in: with the
# time from which on records are asked for, or with what proves the key. None of
# it changes a setting, deletes anything, or tells the device that its records
# were taken over.
SENT = {
    Kind.WATCH: {
        "hello": "01 0101 0010  012a 0006 01 01 007b23d5  0928 0002 0023",
        "proof": _PROOF,
        "battery": "01 0504 0000",
        "movement": f"01 0506 000f  {_RECORDS}  0961 0001 03",
        "heart_rate": f"01 0928 000a  {_RECORDS}",
        "blood_oxygen": f"01 0978 0012  {_RECORDS}  0515 0004 00000008",
        "body_temperature": f"01 0978 0012  {_RECORDS}  0515 0004 0000000a",
        "heart_rate_variability": f"01 0978 0012  {_RECORDS}  0515 0004 0000000b",
        "respiratory_rate": f"01 0978 0012  {_RECORDS}  0515 0004 0000000c",
        "goodbye": "01 0110 0000",
    },
    Kind.CUFF: {
        "hello": "01 0101 0010  012a 0006 01 01 0c139258  0928 0002 0022",
        "proof": _PROOF,
        "count": "01 010f 0006  0114 0002 0000",
        "readings": "01 010f 0006  0114 0002 0100",
        "battery": "01 0105 0000",
        "goodbye": "01 0110 0000",
    },
}
# Seconds. Older records are never asked for.
OLDEST = 31 * 24 * 3600

# Two of the answers have a command of their own.
HELLO = 0x0101
CHALLENGE = 0x0128
ERROR = 0x0100


class Item(IntEnum):
    """The types of object that are read."""

    # This is no type. It stands for the rest of a message that cannot be read.
    UNREADABLE = -1
    END = 0x0100
    IDENTITY = 0x0101
    CUFF_BATTERY = 0x0107
    ERROR = 0x0110
    COUNT = 0x0115
    GROUP = 0x0116
    VALUE = 0x0117
    CHALLENGE = 0x0122
    PROOF = 0x0123
    WATCH_BATTERY = 0x0504
    STREAM = 0x0515
    START = 0x0601
    SECONDS = 0x0602
    MOVEMENT = 0x0603
    SLEEP = 0x0607
    # The same number comes as one or the other.
    CALORIES = 0x060A
    OTHER_CALORIES = 0x0608
    HEART_RATE = 0x0929
    BLOOD_OXYGEN = 0x0995
    TEMPERATURE = 0x09C6
    VARIABILITY = 0x09D8
    BREATHING = 0x09D9


type Objects = list[tuple[int, bytes]]


class ProtocolError(Exception):
    """The device sent something that makes no sense."""


class Message(NamedTuple):
    """A command and what comes with it."""

    command: int
    objects: Objects

    def get(self, item: int) -> bytes:
        """Return the data of the first object of a type. Empty: there is none."""
        return next((data for found, data in self.objects if found == item), b"")

    def has(self, item: int) -> bool:
        """Tell whether there is an object of a type."""
        return any(found == item for found, _ in self.objects)


# Sending


def message(kind: Kind, name: str, *contents: bytes) -> bytes:
    """Return what is sent, with its dots filled in."""
    digits = SENT[kind][name].replace(" ", "")
    for content in contents:
        digits = digits.replace("." * 2 * len(content), content.hex(), 1)
    return bytes.fromhex(digits)


def allowed(frame: bytes, kind: Kind, now: float) -> bool:
    """Tell whether this is on the list. Everything that is sent has to be."""
    digits = frame.hex()
    if not any(
        re.fullmatch(pattern.replace(" ", ""), digits)
        for pattern in SENT[kind].values()
    ):
        return False
    if frame[5:7] == b"\x05\x06":
        return now - OLDEST <= int.from_bytes(frame[9:13]) <= now
    return True


# Receiving


class MessageReader:
    """Puts messages together from the pieces in which they arrive."""

    def __init__(self) -> None:
        """Wait for a first piece."""
        self._waiting = b""

    def feed(self, piece: bytes) -> Iterator[Message]:
        """Return the messages that are complete with this piece."""
        self._waiting += piece
        while self._waiting:
            if self._waiting[0] != 1:
                raise ProtocolError("a piece of a message is missing")
            end = 5 + int.from_bytes(self._waiting[3:5])
            if len(self._waiting) < end:
                return
            frame, self._waiting = self._waiting[:end], self._waiting[end:]
            yield Message(int.from_bytes(frame[1:3]), _objects(frame[5:]))


def _objects(payload: bytes) -> Objects:
    found = []
    # Up to three bytes after the last object have been seen.
    while len(payload) >= 4:
        end = 4 + int.from_bytes(payload[2:4])
        if len(payload) < end:
            # The next message still begins where it should.
            found.append((Item.UNREADABLE, b""))
            break
        found.append((int.from_bytes(payload[:2]), payload[4:end]))
        payload = payload[end:]
    return found


# Signing in: each side proves to the other that it has the key.

_ADDRESS = re.compile(rb"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
_KEY = re.compile(r"([!-~]{32})(?:\s*:\s*([!-~]{32}))?")


class Key(NamedTuple):
    """What the Withings app and the device agreed on.

    There are two keys. The app usually makes both the same. If it did not, they
    are entered with a colon between them.
    """

    sign_in: str
    # The one from which a device makes what tells it from others in the air
    recognize: str

    @classmethod
    def parse(cls, text: str) -> Self | None:
        """Return the key that was entered. None: this cannot be one."""
        if not (match := _KEY.fullmatch(text)):
            return None
        return cls(match[1], match[2] or match[1])


def prove(number: bytes, address: bytes, key: Key) -> bytes:
    """Return what only somebody with the key can say about a number."""
    text = number + address + key.sign_in.encode()
    return sha1(text, usedforsecurity=False).digest()


def read_challenge(answer: Message) -> tuple[bytes, bytes]:
    """Return the address of the device, and the number to say something about."""
    data = answer.get(Item.CHALLENGE)
    address, number = data[1:18], data[19:]
    if data != b"\x11" + address + b"\x10" + number or len(number) != 16:
        raise ProtocolError("the challenge has another form")
    if not _ADDRESS.fullmatch(address):
        raise ProtocolError("the challenge has no address")
    return address, number


def is_proof(answer: Message, expected: bytes) -> bool:
    """Tell whether the device has the key."""
    return compare_digest(answer.get(Item.PROOF), b"\x14" + expected)


def read_firmware(answer: Message) -> str | None:
    """Return the version of the firmware from what the device says of itself.

    The rest of that is private: a name, the address, and one more key.
    """
    data = answer.get(Item.IDENTITY)
    at = 4
    # First come three texts, the hardware, one more text and the boot loader.
    for number in (0, 0, 4, 4):
        if at >= len(data):
            return None
        at += 1 + data[at] + number
    version = data[at : at + 4]
    return str(int.from_bytes(version)) if len(version) == 4 else None


def read_battery(answer: Message) -> int | None:
    """Return the charge in percent."""
    data = answer.get(Item.WATCH_BATTERY)[:1] or answer.get(Item.CUFF_BATTERY)[:2]
    percent = int.from_bytes(data)
    return percent if data and percent <= 100 else None


# The records of a watch


class Window(NamedTuple):
    """Some minutes, as a watch wrote them down."""

    start: int
    seconds: int = 0
    steps: int = 0
    # Kilometers
    distance: float = 0
    # Kilocalories, only those of moving
    calories: float = 0
    # How deep the sleep was: 0 awake, 1 light, 2 deep, 3 REM. None: no sleep.
    level: int | None = None


def _records(objects: Objects) -> Iterator[tuple[int, dict[int, bytes]]]:
    """Return the start of each record, and what comes after it."""
    start, found = 0, {}
    for item, data in [*objects, (Item.START, b"")]:
        if item not in (Item.START, Item.UNREADABLE):
            found[item] = data
            continue
        # If a part cannot be read, the whole record is left out, and so is what
        # comes after that part.
        if start and item == Item.START:
            yield start, found
        start, found = int.from_bytes(data), {}


def read_windows(objects: Objects) -> dict[int, Window]:
    """Return how the day and the night went, by the start of each record."""
    records: dict[int, dict[int, bytes]] = {}
    counted = {Item.MOVEMENT, Item.SLEEP}
    for start, found in _records(objects):
        known = records.setdefault(start, {})
        # Workouts are in the same list. One that begins together with some
        # minutes says nothing about these.
        if counted & found.keys() or not counted & known.keys():
            known |= found
    windows = {}
    for start, found in records.items():
        moved = found.get(Item.MOVEMENT, b"")
        calories = found.get(Item.CALORIES) or found.get(Item.OTHER_CALORIES, b"")
        sleep = found.get(Item.SLEEP)
        level = int.from_bytes(sleep) if sleep else None
        windows[start] = Window(
            start,
            int.from_bytes(found.get(Item.SECONDS, b"")),
            int.from_bytes(moved[:2]),
            int.from_bytes(moved[2:6]) / 100_000,
            int.from_bytes(calories[:2]) / 100,
            level if level in (0, 1, 2, 3) else None,
        )
    return windows


def _heart_rate(data: bytes) -> float:
    return int.from_bytes(data[:1])


def _blood_oxygen(data: bytes) -> float:
    """Return percents. Three numbers: tenths of them, a quality, an error."""
    return int.from_bytes(data[:2]) / 10 if len(data) == 6 and not any(data[4:]) else 0


def _body_temperature(data: bytes) -> float:
    """Return degrees Celsius. In front are how it was made, and what it is."""
    # 5 is a base line, not a measurement.
    if len(data) != 6 or data[1] == 5:
        return 0
    return int.from_bytes(data[2:], signed=True) / 1000


def _variability(data: bytes) -> float:
    """Return the RMSSD in milliseconds. In front are a heart rate and the SDNN."""
    return int.from_bytes(data[3:5]) if len(data) == 6 else 0


def _breathing(data: bytes) -> float:
    return int.from_bytes(data) if len(data) == 2 else 0


# With the lowest and the highest value that a body can have
_VALUES: dict[str, tuple[Item, Callable[[bytes], float], float, float]] = {
    "heart_rate": (Item.HEART_RATE, _heart_rate, 20, 250),
    "blood_oxygen": (Item.BLOOD_OXYGEN, _blood_oxygen, 50, 100),
    "body_temperature": (Item.TEMPERATURE, _body_temperature, 30, 45),
    "heart_rate_variability": (Item.VARIABILITY, _variability, 1, 500),
    "respiratory_rate": (Item.BREATHING, _breathing, 4, 60),
}
MOVEMENT = "movement"
# What a watch keeps records of. Each has a question of the same name.
STREAMS = (MOVEMENT, *_VALUES)


def read_values(stream: str, objects: Objects) -> tuple[dict[int, float], int]:
    """Return what was measured by its time, and how many values made no sense."""
    item, value, lowest, highest = _VALUES[stream]
    values = {at: value(found.get(item, b"")) for at, found in _records(objects)}
    # 0 stands for a measurement that did not work.
    measured = {at: each for at, each in values.items() if each}
    good = {at: each for at, each in measured.items() if lowest <= each <= highest}
    return good, len(measured) - len(good)


# The readings of a cuff. How they are laid out is known from scales of the same
# maker. Nobody has shown the answer of a cuff yet.

_DIASTOLIC, _SYSTOLIC, _PULSE = 9, 10, 11
# Instead of the number of a person: the cuff was told that it is a guest, or it
# does not say whose reading it is.
GUEST, NOBODY = -1, 0


class Reading(NamedTuple):
    """One blood pressure reading. Its values belong to one moment."""

    at: int
    # The number that the cuff has for a person, GUEST or NOBODY
    user: int
    systolic_blood_pressure: float
    diastolic_blood_pressure: float
    pulse: float | None = None


def read_count(answer: Message) -> int | None:
    """Return how many readings a cuff has. None: it does not say."""
    data = answer.get(Item.COUNT)[:2]
    return max(int.from_bytes(data, signed=True), 0) if data else None


def read_groups(
    objects: Objects,
) -> tuple[dict[tuple[int, int], dict[int, float]], int]:
    """Return the values of each moment and person, and how many made no sense."""
    groups: dict[tuple[int, int], dict[int, float]] = {}
    values: dict[int, float] = {}
    unreadable = 0
    for item, data in objects:
        if item in (Item.GROUP, Item.UNREADABLE):
            head = _group_head(data)
            unreadable += head is None
            # What comes after a head that cannot be read belongs to nobody.
            values = {} if head is None else groups.setdefault(head, {})
        elif item == Item.VALUE and len(data) == 8:
            exponent = int.from_bytes(data[6:], signed=True)
            if -9 <= exponent <= 9:
                number = int.from_bytes(data[:4], signed=True) * 10.0**exponent
                values[int.from_bytes(data[4:6])] = _plain(number)
    return groups, unreadable


def _group_head(data: bytes) -> tuple[int, int] | None:
    """Return the time of a reading, and whose it is.

    A number, how many of the people in the list are meant, the length of the
    list, the list, whether it is a guest, and the time.
    """
    if len(data) < 11 or len(data) != 11 + 4 * data[5] or data[4] > data[5]:
        return None
    if data[4] == 1:
        user = int.from_bytes(data[6:10])
    else:
        user = GUEST if data[4] == 0 and data[-5] == 1 else NOBODY
    return int.from_bytes(data[-4:]), user


def read_readings(objects: Objects) -> tuple[list[Reading], int]:
    """Return the readings, oldest first, and how many made no sense."""
    groups, unreadable = read_groups(objects)
    readings = []
    for (at, user), found in sorted(groups.items()):
        systolic, diastolic = found.get(_SYSTOLIC, 0), found.get(_DIASTOLIC, 0)
        pulse = found.get(_PULSE, 0)
        if 20 <= diastolic < systolic <= 300:
            known = pulse if 20 <= pulse <= 250 else None
            readings.append(Reading(at, user, systolic, diastolic, known))
    return readings, unreadable + len(groups) - len(readings)


def without_last_group(objects: Objects) -> Objects:
    """Leave out the last reading of an answer that broke off.

    The rest of it may not have come.
    """
    heads = [i for i, (item, _) in enumerate(objects) if item == Item.GROUP]
    return objects[: heads[-1]] if heads else []


def _plain(number: float) -> float:
    """Return 120 and not 120.0: people read these numbers in messages."""
    number = round(number, 2)
    return int(number) if number == int(number) else number
