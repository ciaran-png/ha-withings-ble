"""A watch and a cuff that exist in memory only, and an adapter that hears them.

They behave the way the public projects describe real ones:

- Whoever connects says hello and gets a challenge: the address of the device
  and a number. Both sides then prove that they have the key. A device that
  waits to be set up says who it is instead, and asks for nothing.
- Nothing but the sign-in is answered before that.
- A watch has a list for each kind of record. It sends what began at a given
  time or later, some records at a time, and an empty object after the last one.
- A cuff sends all the readings that it has. Reading them removes none.
- They talk to one visitor at a time, and are silent meanwhile.

A message that no visitor may send is an error here. Everything these devices say
is made up. The layouts are written down a second time in this file, so that a
mistake in the integration does not cancel itself out.
"""

import asyncio
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import partial, reduce
from hashlib import sha1
from itertools import batched, cycle
from operator import xor
import re
import time
from typing import Any, NamedTuple

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.service import BleakGATTService, BleakGATTServiceCollection
from bleak.exc import BleakError
from habluetooth import BaseHaRemoteScanner, HaBluetoothConnector

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

KEY = "0123456789abcdef" * 2
OTHER_KEY = "fedcba9876543210" * 2

FD77 = "0000fd77-0000-1000-8000-00805f9b34fb"
MAKER = 1023

WATCH_UUID = "00000003-0000-5749-5448-494e47530000"
WATCH_PHONE_UUID = "00000004-0000-5749-5448-494e47530000"
OLD_WATCH_UUID = "00000023-5749-5448-005e-000000000000"
CUFF_UUID = "00000024-5749-5448-002d-000000000000"

# The questions, by what they begin with
_QUESTIONS = {
    "0101": "hello",
    "0128": "proof",
    "0110": "goodbye",
    "0504": "battery",
    "0105": "battery",
    "0506": "movement",
    "0928": "heart_rate",
}
_VITALS = {
    8: "blood_oxygen",
    10: "body_temperature",
    11: "heart_rate_variability",
    12: "respiratory_rate",
}

type Objects = list[tuple[int, bytes]]
# When it began, and what is known about it
type Record = tuple[int, Objects]


class Taken(NamedTuple):
    """A blood pressure reading, as a cuff keeps it."""

    at: int
    user: int
    systolic: int
    diastolic: int
    pulse: int
    guest: bool = False


def frame(command: int, *objects: tuple[int, bytes]) -> bytes:
    """Return a message."""
    body = b"".join(
        kind.to_bytes(2) + len(data).to_bytes(2) + data for kind, data in objects
    )
    return b"\x01" + command.to_bytes(2) + len(body).to_bytes(2) + body


def text(words: str) -> bytes:
    """Return a text with its length in front."""
    return bytes((len(words),)) + words.encode()


def error(command: int, code: int) -> bytes:
    """Return a refusal."""
    return frame(0x0100, (0x0110, command.to_bytes(2) + code.to_bytes(4, signed=True)))


def proof(number: bytes, mac: str, key: str) -> bytes:
    """Return what shows that somebody has the key."""
    return sha1(number + mac.encode() + key.encode()).digest()


def tag(key: str, salt: bytes) -> bytes:
    """Return what a device sends next to its salt."""
    mixed = bytes(k ^ s for k, s in zip(key.encode(), cycle(salt), strict=False))
    digest = sha1(mixed).digest()
    return bytes((reduce(xor, digest[0::2]), reduce(xor, digest[1::2])))


@dataclass(eq=False)
class SimulatedDevice:
    """What a watch and a cuff have in common.

    The second half of the fields makes it misbehave.
    """

    mac: str = "02:00:00:00:00:01"
    # The address that others hear it under
    address: str = "42:00:00:00:00:01"
    key: str = KEY
    battery: int = 62
    firmware: int = 1234
    set_up: bool = True
    uuids: tuple[str, ...] = ()

    # How many seconds it takes to answer a hello
    slow: float = 0
    # Answers nothing at all, or not these questions, or does not take a message
    silent: bool = False
    mute: tuple[str, ...] = ()
    hangs: bool = False
    # Accepts every key, but cannot prove that it has one itself
    pretends: bool = False
    # What it says to a question instead of an answer, and how often. It says
    # that it is busy with -2, and that it does not know the question with -3.
    refuses: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Asks for things itself, in the middle of everything
    asks: bool = False
    # The link breaks after so many messages, or the rest never comes
    breaks_after: int | None = None
    stops_after: int | None = None
    # Encrypts the link before it lets anybody in
    needs_pairing: bool = False
    unreachable: bool = False

    # Every message that was ever sent to it
    received: list[bytes] = field(default_factory=list)
    # Somebody has asked for something. Somebody has left.
    asked: asyncio.Event = field(default_factory=asyncio.Event)
    left: asyncio.Event = field(default_factory=asyncio.Event)
    visits: int = 0
    client: SimulatedClient | None = None

    def __post_init__(self) -> None:
        """Wait for somebody."""
        self.hang_up()

    @property
    def questions(self) -> list[str]:
        """Return what it was asked, without the sign-in, in all visits."""
        return [
            name
            for name in map(self._name, self.received)
            if name not in ("hello", "proof", "goodbye")
        ]

    def hang_up(self) -> None:
        """Forget the last visitor."""
        for answer in getattr(self, "_answers", []):
            if answer is not asyncio.current_task():
                answer.cancel()
        self._waiting = b""
        self._number = bytes(16)
        self._signed_in = False
        self._sent = 0
        self._answers: list[asyncio.Task[None]] = []

    async def write(self, piece: bytes) -> None:
        """Take a piece of a message. Answer in a moment if that was the last one."""
        if self.hangs:
            await asyncio.sleep(3600)
        self._waiting += piece
        while len(self._waiting) >= 5:
            end = 5 + int.from_bytes(self._waiting[3:5])
            if len(self._waiting) < end:
                return
            message, self._waiting = self._waiting[:end], self._waiting[end:]
            self.received.append(message)
            self.asked.set()
            self._answers.append(asyncio.create_task(self._answer(message)))

    async def _answer(self, message: bytes) -> None:
        name = self._name(message)
        answers = self._refusal(name, message)
        if answers is None:
            answers = getattr(self, f"_say_{name}", self._say_list)(message)
        if name == "hello" and self.slow:
            # Its number is made up when it hears the hello.
            answers = list(answers)
            await asyncio.sleep(self.slow)
        for answer in answers:
            await asyncio.sleep(0)
            if self.stops_after is not None and self._sent >= self.stops_after:
                return
            self._send(answer)
            if self._sent == self.breaks_after and self.client:
                self.client.drop()
                return

    def _send(self, message: bytes) -> None:
        self._sent += 1
        if self.client is None:
            return
        # No packet carries more than this.
        for piece in batched(message, self.client.size, strict=False):
            self.client.notify(bytes(piece))

    def _name(self, message: bytes) -> str:
        raise NotImplementedError

    def _say_list(self, message: bytes) -> Iterable[bytes]:
        raise NotImplementedError

    def _refusal(self, name: str, message: bytes) -> list[bytes] | None:
        """Return what it says instead of an answer. None: it answers."""
        command = int.from_bytes(message[1:3])
        if self.silent or name in self.mute:
            return []
        if name in self.refuses:
            code, often = self.refuses[name]
            if often > 1:
                self.refuses[name] = (code, often - 1)
            else:
                del self.refuses[name]
            return [error(command, code)]
        if name not in ("hello", "proof") and not self._signed_in:
            return [error(command, -5)]
        return None

    def _say_hello(self, _message: bytes) -> Iterator[bytes]:
        if self.asks:
            yield frame(0x4141)
        if not self.set_up:
            yield frame(0x0101, (0x0101, self._identity()), (0x012C, b"\0"))
            return
        self._number = len(self.received).to_bytes(16)
        yield frame(0x0128, (0x0122, text(self.mac) + b"\x10" + self._number))

    def _say_proof(self, message: bytes) -> Iterator[bytes]:
        right = message[9:30] == b"\x14" + proof(self._number, self.mac, self.key)
        if not right and not self.pretends:
            yield error(0x0128, -6)
            return
        self._signed_in = True
        mine = proof(message[-16:], self.mac, OTHER_KEY if self.pretends else self.key)
        yield frame(0x0101, (0x0101, self._identity()), (0x0123, b"\x14" + mine))

    def _say_goodbye(self, _message: bytes) -> Iterator[bytes]:
        yield frame(0x0110)
        if self.client:
            self.client.drop()

    def _identity(self) -> bytes:
        """Return who it is. The third text is a secret of the maker."""
        return b"".join(
            (
                bytes((0, 1, 0, 0)),
                text("Simulated"),
                text(self.mac),
                text("not-to-be-stored"),
                (7).to_bytes(4),
                text("MFG"),
                (10).to_bytes(4),
                self.firmware.to_bytes(4),
                (30).to_bytes(4),
            )
        )


@dataclass(eq=False)
class SimulatedWatch(SimulatedDevice):
    """A ScanWatch 2 that nobody has made."""

    uuids: tuple[str, ...] = (WATCH_UUID, WATCH_PHONE_UUID)
    wants_sync: bool = False
    salt: bytes = b"\xa1\xb2"
    # By the name of the question
    records: dict[str, list[Record]] = field(default_factory=dict)
    # How many records go into one message
    batch: int = 12
    # Says in each message what it is about. Nobody has shown that for the lists
    # that have a command of their own.
    labels: bool = False
    # Sends a message of another list first
    mixes: bool = False
    # What it was asked for, and from when on
    asked_from: list[tuple[str, int]] = field(default_factory=list)

    def _name(self, message: bytes) -> str:
        command = message[1:3].hex()
        if command == "0978":
            return _VITALS[int.from_bytes(message[-4:])]
        return _QUESTIONS[command]

    def _say_battery(self, _message: bytes) -> Iterator[bytes]:
        yield frame(0x0504, (0x0504, bytes((self.battery, 2, 0, 0)) + bytes(6)))

    def _say_list(self, message: bytes) -> Iterator[bytes]:
        name = self._name(message)
        command, start = int.from_bytes(message[1:3]), int.from_bytes(message[9:13])
        assert message[5:9] == bytes.fromhex("05060006")
        self.asked_from.append((name, start))
        if self.mixes and command == 0x0978:
            other = (0x0515, (99).to_bytes(4)), *measured(start, 0x09D9, b"\0\x63")[1]
            yield frame(command, *other, (0x0100, b""))
        number = message[-4:] if command == 0x0978 else (1).to_bytes(4)
        label = [(0x0515, number)] if self.labels else []
        records = sorted(self.records.get(name, []), key=lambda record: record[0])
        found = [objects for at, objects in records if at >= start]
        for some in batched(found, self.batch, strict=False):
            if self.asks:
                yield frame(0x4101, (0x0100, b""))
            yield frame(
                command, *label, *(each for objects in some for each in objects)
            )
        yield frame(command, *label, (0x0100, b""))

    def packet(self) -> dict[str, Any]:
        """Return what it advertises."""
        flags = self.set_up | self.wants_sync << 1
        head = b"\x10\x5e" + bytes((0x11, flags, 0x34))
        return {"service_data": {FD77: head + self.salt + tag(self.key, self.salt)}}


@dataclass(eq=False)
class SimulatedCuff(SimulatedDevice):
    """A BPM Connect the way it would be if it was like the scales."""

    mac: str = "02:00:00:00:00:02"
    address: str = "42:00:00:00:00:02"
    uuids: tuple[str, ...] = (CUFF_UUID,)
    readings: list[Taken] = field(default_factory=list)
    batch: int = 4

    def _name(self, message: bytes) -> str:
        if message[1:3].hex() == "010f":
            action = int.from_bytes(message[9:10])
            # The third would delete the readings.
            return ("count", "readings")[action]
        return _QUESTIONS[message[1:3].hex()]

    def _say_battery(self, _message: bytes) -> Iterator[bytes]:
        yield frame(0x0105, (0x0107, self.battery.to_bytes(2)))

    def _say_count(self, _message: bytes) -> Iterator[bytes]:
        oldest = min((each.at for each in self.readings), default=0)
        count = len(self.readings).to_bytes(2)
        yield frame(0x010F, (0x0115, count + oldest.to_bytes(4) + b"\1"))

    def _say_readings(self, _message: bytes) -> Iterator[bytes]:
        for some in batched(self.readings, self.batch, strict=False):
            objects = [each for reading in some for each in group(reading)]
            yield frame(0x010F, (0x0114, b"\1\0"), *objects)
        yield frame(0x010F, (0x0100, b""))

    def packet(self) -> dict[str, Any]:
        """Return what it advertises."""
        tail = self.mac.replace(":", "").lower() if self.set_up else "0" * 12
        return {
            "uuids": [f"00000020-5749-5448-002d-{tail}"],
            "manufacturer_data": {MAKER: bytes(4) if not self.set_up else b"\1\2\3\4"},
        }


def group(reading: Taken) -> Objects:
    """Return a reading, as the scales of this maker would send it."""
    certain = not reading.guest and reading.user > 0
    users = [reading.user if certain else 0, 0, 0]
    head = (1).to_bytes(4) + bytes((certain, len(users)))
    head += b"".join(user.to_bytes(4) for user in users)
    head += bytes((reading.guest,)) + reading.at.to_bytes(4)
    values = ((reading.systolic, 10), (reading.diastolic, 9), (reading.pulse, 11))
    return [
        (0x0116, head),
        *(
            (0x0117, value.to_bytes(4) + kind.to_bytes(2) + bytes(2))
            for value, kind in values
        ),
    ]


# What a watch writes down


def measured(at: int, item: int, data: bytes, seconds: int = 60) -> Record:
    """Return a record of something that was measured."""
    return at, [(0x0601, at.to_bytes(4)), (0x0602, seconds.to_bytes(2)), (item, data)]


def moved(
    at: int, seconds: int = 60, steps: int = 0, meters: float = 0, kcal: float = 0
) -> Record:
    """Return a record of some minutes of the day."""
    at, objects = measured(
        at,
        0x0603,
        steps.to_bytes(2) + round(meters * 100).to_bytes(4) + bytes(8),
        seconds,
    )
    return at, [*objects, (0x060A, round(kcal * 100).to_bytes(2) + b"\1\x22")]


def slept(at: int, seconds: int, level: int) -> Record:
    """Return a record of some minutes of the night. 0 is awake, 3 is REM sleep."""
    return measured(at, 0x0607, level.to_bytes(2), seconds)


def heart_rate(at: int, bpm: int) -> Record:
    """Return a heart rate."""
    return measured(at, 0x0929, bytes((bpm, 4, 0, 0)))


def blood_oxygen(at: int, percent: float, wrong: int = 0) -> Record:
    """Return an oxygen saturation, or what went wrong."""
    tenths = round(percent * 10).to_bytes(2)
    return measured(at, 0x0995, tenths + b"\0\x5a" + wrong.to_bytes(2))


def variability(at: int, rmssd: int) -> Record:
    """Return a heart rate variability."""
    return measured(at, 0x09D8, bytes((58, 0, 41)) + rmssd.to_bytes(2) + b"\x48")


def breathing(at: int, per_minute: int) -> Record:
    """Return a respiratory rate."""
    return measured(at, 0x09D9, per_minute.to_bytes(2))


def temperature(at: int, celsius: float, attribute: int = 2) -> Record:
    """Return a body temperature. Attribute 5 is a base line."""
    data = bytes((0, attribute)) + round(celsius * 1000).to_bytes(4)
    return measured(at, 0x09C6, data)


# The Bluetooth in between


class SimulatedAdapter:
    """A Bluetooth proxy with devices around it."""

    def __init__(
        self,
        hass: HomeAssistant,
        source: str = "02:00:00:00:00:FF",
        name: str = "Bedroom proxy",
        *,
        connects: bool = True,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Register with Home Assistant like a real one."""
        self.source = source
        self.devices: dict[str, SimulatedDevice] = {}
        self._monotonic = monotonic
        connector = HaBluetoothConnector(
            partial(SimulatedClient, self),  # type: ignore[arg-type]
            source,
            lambda: True,
        )
        self.scanner = BaseHaRemoteScanner(
            source, name, connector if connects else None, connects
        )
        slots = 3 if connects else None
        self._stop = [
            self.scanner.async_setup(),
            bluetooth.async_register_scanner(
                hass, self.scanner, connection_slots=slots
            ),
        ]

    def close(self) -> None:
        """Unplug the proxy."""
        for stop in reversed(self._stop):
            stop()

    def hear(self, device: Any, rssi: int = -60) -> None:
        """Hear one advertisement of a device, unless it is in use."""
        if device.client is None:
            self.devices[device.address] = device
            self.hear_packet(device.address, rssi=rssi, **device.packet())

    def hear_packet(
        self,
        address: str,
        name: str | None = None,
        uuids: Iterable[str] = (),
        service_data: dict[str, bytes] | None = None,
        manufacturer_data: dict[int, bytes] | None = None,
        rssi: int = -60,
    ) -> None:
        """Hear one advertisement of anything."""
        self.scanner._async_on_advertisement(
            address,
            rssi,
            name,
            list(uuids),
            service_data or {},
            manufacturer_data or {},
            None,
            {},
            self._monotonic(),
        )


class SimulatedClient:
    """Stands in for the Bluetooth client of a proxy."""

    def __init__(
        self,
        adapter: SimulatedAdapter,
        device: Any,
        disconnected_callback: Callable[[], None],
        **_kwargs: Any,
    ) -> None:
        """Know the device by the address that was reported."""
        self.address = device.address
        self.is_connected = False
        self.size = 20
        self.services = BleakGATTServiceCollection()
        self.notify: Callable[[bytes], None] = lambda _: None
        self._device = adapter.devices[device.address]
        self._disconnected = disconnected_callback

    async def connect(self, pair: bool, **_kwargs: Any) -> None:
        """Connect. Nobody may ask for a pairing."""
        device = self._device
        assert not pair
        await asyncio.sleep(0)
        if device.client or device.unreachable:
            raise BleakError("the device did not answer")
        service = BleakGATTService(None, 1, "00000020-5749-5448-0000-000000000000")
        self.services.add_service(service)
        for handle, uuid in enumerate(device.uuids, 2):
            self.services.add_characteristic(
                BleakGATTCharacteristic(
                    None,
                    handle,
                    uuid,
                    ["write", "write-without-response", "notify"],
                    lambda: self.size,
                    service,
                )
            )
        device.visits += 1
        device.client = self
        self.is_connected = True

    async def start_notify(
        self,
        characteristic: BleakGATTCharacteristic,
        callback: Callable[[bytearray], None],
        **_kwargs: Any,
    ) -> None:
        """Subscribe."""
        # This one is for a phone that is paired.
        assert characteristic.uuid != WATCH_PHONE_UUID
        if self._device.needs_pairing:
            address = self.address
            raise BleakError(
                f"Bluetooth GATT Error address={address} handle={characteristic.handle}"
                " error=5 description=Insufficient authentication"
            )
        self.notify = lambda data: callback(bytearray(data))

    async def write_gatt_char(
        self, characteristic: BleakGATTCharacteristic, data: bytes, response: bool
    ) -> None:
        """Write a piece of a message."""
        assert response
        assert re.fullmatch("0000002[34]-.*|00000003-.*", characteristic.uuid)
        assert len(data) <= self.size
        if not self.is_connected:
            raise BleakError("not connected")
        await self._device.write(bytes(data))

    async def disconnect(self) -> None:
        """End the link."""
        await asyncio.sleep(0)
        self.drop()

    async def clear_cache(self) -> bool:
        """Forget what the device offers."""
        return True

    def drop(self) -> None:
        """Lose the link."""
        if self.is_connected:
            self.is_connected = False
            self._device.client = None
            self._device.hang_up()
            self._device.left.set()
            self._disconnected()
