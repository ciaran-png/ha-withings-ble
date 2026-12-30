"""One visit: connect once, sign in, read what is new, and leave."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
import logging
import re
import time

from bleak.backends.device import BLEDevice
import bleak_retry_connector
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS, establish_connection

from homeassistant.util import dt as dt_util

from .const import NAMES
from .digest import day_of
from .memory import Memory
from .protocol import STREAMS, Key, Kind, Objects, without_last_group
from .session import (
    DeviceError,
    NeedsPairingError,
    NotReachedError,
    RefusedError,
    Session,
)

_LOGGER = logging.getLogger(__name__)

# Seconds from the end of a good visit to the next one
BETWEEN_VISITS = {Kind.WATCH: 60 * 60, Kind.CUFF: 5 * 60}
# The same after a visit that ended early
PAUSE = {Kind.WATCH: 15 * 60, Kind.CUFF: 5 * 60}
# Seconds for a whole visit
WATCH_LIMIT = 60
# The first one brings a day.
FIRST_LIMIT = 120
CUFF_LIMIT = 20
SUBSCRIBE_LIMIT = 5
DISCONNECT_LIMIT = 5

# Where messages go in and out. A watch has one more place like this for a phone
# that is paired with it. That one is left alone.
_CHARACTERISTICS = {
    Kind.WATCH: (
        "00000003-0000-5749-5448-494e47530000",
        # Older firmware
        "00000023-5749-5448-005e-000000000000",
    ),
    Kind.CUFF: ("00000024-5749-5448-002d-000000000000",),
}

# What the Bluetooth stacks raise when a link fails or ends
_ERRORS = (*BLEAK_RETRY_EXCEPTIONS, OSError)
_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}([:_-][0-9A-Fa-f]{2}){5}")


@dataclass
class Visit:
    """What came of a visit, besides the records."""

    # The own address of a device that accepted the key
    mac: str | None = None
    # Whether at least one list was read to its end, and whether all were
    progress: bool = False
    complete: bool = False
    error: DeviceError | None = None


async def async_visit(
    device: BLEDevice, kind: Kind, key: Key, memory: Memory, mac: str | None = None
) -> Visit:
    """Visit a device once, and put what is new into the memory.

    With an address, any other device is left before it gets a proof of the key.
    What came before an error counts.
    """
    visit = Visit()
    memory.address = device.address
    memory.next_visit = time.time() + PAUSE[kind]
    memory.ignored = 0
    limit = WATCH_LIMIT if memory.last_read else FIRST_LIMIT
    try:
        async with (
            asyncio.timeout(CUFF_LIMIT if kind is Kind.CUFF else limit),
            _connected(device, kind, key, mac) as session,
        ):
            visit.mac = await session.sign_in()
            memory.refusals = 0
            if kind is Kind.CUFF:
                await _read_cuff(session, memory, visit)
            else:
                await _read_watch(session, memory, visit)
            await session.say_goodbye()
    except DeviceError as err:
        visit.error = err
    except TimeoutError:
        visit.error = NotReachedError("the visit took too long")
    if visit.error:
        _LOGGER.debug("The visit ended early: %r", visit.error)
    if visit.complete:
        memory.last_read = time.time()
        memory.next_visit = memory.last_read + BETWEEN_VISITS[kind]
    return visit


async def _read_watch(session: Session, memory: Memory, visit: Visit) -> None:
    """Read each stream from its own place on, the one that is behind first."""
    if session.firmware != memory.firmware:
        memory.firmware = session.firmware
        memory.unknown.clear()
    with suppress(RefusedError):
        memory.battery = await session.battery()
    now = time.time()
    zone = dt_util.get_default_time_zone()
    look_back = memory.looks_back(now, zone)
    streams = [stream for stream in STREAMS if stream not in memory.unknown]
    for stream in sorted(streams, key=lambda stream: memory.marks.get(stream, 0)):
        start = memory.start(stream, now, look_back=look_back)
        found: Objects = []
        ended = False
        try:
            await session.read(stream, found, start.to_bytes(4))
            ended = visit.progress = True
        except RefusedError as err:
            if err.code in RefusedError.UNKNOWN:
                memory.unknown.append(stream)
            else:
                visit.error = err
        finally:
            if found or ended:
                memory.add_records(stream, found, start, now, ended=ended)
    if len(memory.unknown) == len(STREAMS):
        visit.error = DeviceError("this firmware knows none of the questions")
    visit.complete = visit.error is None
    if visit.complete and look_back:
        memory.looked_back = day_of(now, zone).isoformat()


async def _read_cuff(session: Session, memory: Memory, visit: Visit) -> None:
    """Read all readings. A cuff does not say which ones are new."""
    count = await session.count()
    memory.growing = memory.growing + 1 if count > memory.count else 0
    memory.count = count
    if count:
        found: Objects = []
        ended = False
        try:
            await session.read("readings", found)
            ended = True
        finally:
            memory.add_readings(
                found if ended else without_last_group(found), time.time()
            )
    visit.progress = visit.complete = True
    memory.firmware = session.firmware
    with suppress(RefusedError):
        memory.battery = await session.battery()


@asynccontextmanager
async def _connected(
    device: BLEDevice, kind: Kind, key: Key, mac: str | None
) -> AsyncIterator[Session]:
    """Connect once, and end the link in any case."""

    async def write(frame: bytes) -> None:
        size = characteristic.max_write_without_response_size
        for start in range(0, len(frame), size):
            with _explained():
                await client.write_gatt_char(
                    characteristic, frame[start : start + size]
                )

    session = Session(write, kind, key, mac)
    with _explained():
        client = await establish_connection(
            # Looked up here, because Home Assistant puts its own in this place when
            # its Bluetooth starts. That one knows the proxies.
            bleak_retry_connector.BleakClientWithServiceCache,
            device,
            NAMES[kind],
            disconnected_callback=lambda _: session.ended(),
            max_attempts=1,
        )
    try:
        with _explained():
            characteristic = next(
                filter(
                    None,
                    map(client.services.get_characteristic, _CHARACTERISTICS[kind]),
                ),
                None,
            )
            if characteristic is None:
                # What is remembered may be from before an update of the device.
                await client.clear_cache()
                raise NeedsPairingError("there is no place for others than the phone")
            async with asyncio.timeout(SUBSCRIBE_LIMIT):
                await client.start_notify(
                    characteristic, lambda _, data: session.received(bytes(data))
                )
        yield session
    finally:
        with suppress(*_ERRORS):
            async with asyncio.timeout(DISCONNECT_LIMIT):
                await client.disconnect()


@contextmanager
def _explained() -> Iterator[None]:
    """Turn what a Bluetooth stack raises into what it means."""
    try:
        yield
    except _ERRORS as err:
        # Some of these texts contain the address of the device.
        text = _ADDRESS.sub("(address)", str(err)) or type(err).__name__
        lower = text.lower()
        if "insufficient" in lower and ("auth" in lower or "encr" in lower):
            raise NeedsPairingError(text) from err
        raise NotReachedError(text) from err
