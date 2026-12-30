"""One visit: connect once, sign in, read what is new, and leave."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
import logging
import time

from bleak.backends.device import BLEDevice
import bleak_retry_connector
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS, establish_connection

from homeassistant.util import dt as dt_util

from .const import NAMES
from .memory import Memory
from .protocol import STREAMS, Key, Kind, Objects, without_last_group
from .session import (
    DeviceError,
    NeedsPairingError,
    NoAnswerError,
    NotReachedError,
    RefusedError,
    Session,
    UnexpectedError,
)

_LOGGER = logging.getLogger(__name__)

# Seconds from the end of a good visit to the next one. Somebody may take a second
# blood pressure reading right after the first.
BETWEEN_VISITS = {Kind.WATCH: 60 * 60, Kind.CUFF: 60}
# The same after a visit that was not
PAUSE = {Kind.WATCH: 15 * 60, Kind.CUFF: 60}
# Seconds for a whole visit
WATCH_LIMIT = 60
# The first one brings a day.
FIRST_LIMIT = 120
CUFF_LIMIT = 30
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


@dataclass
class Visit:
    """What came of a visit, besides the records."""

    # The own address of a device that accepted the key
    mac: str | None = None
    # Whether at least one list was read to its end
    progress: bool = False
    # Whether it brought what it was for: all lists of a watch, or a new reading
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
    except Exception as err:
        _LOGGER.exception("Unexpected error while reading a %s", NAMES[kind])
        visit.error = UnexpectedError(type(err).__name__)
    if visit.progress:
        memory.last_read = time.time()
    if visit.complete:
        memory.next_visit = time.time() + BETWEEN_VISITS[kind]
    _LOGGER.debug(
        "Visited a %s. Key accepted: %s, complete: %s, not read: %s, error: %r",
        NAMES[kind],
        visit.mac is not None,
        visit.complete,
        memory.failed,
        visit.error,
    )
    return visit


async def _read_watch(session: Session, memory: Memory, visit: Visit) -> None:
    """Read each stream from its own place on, the one that is behind first.

    What failed the last time comes last, where it is in nobody's way.
    """
    memory.firmware = session.firmware
    memory.battery = await session.battery()
    now = time.time()
    zone = dt_util.get_default_time_zone()
    for stream in sorted(
        STREAMS, key=lambda each: (each in memory.failed, memory.marks.get(each, 0))
    ):
        start = memory.start(stream, now, zone)
        found: Objects = []
        ended = False
        memory.failed[stream] = None
        try:
            await session.read(stream, found, start.to_bytes(4))
            ended = visit.progress = True
            del memory.failed[stream]
        except RefusedError as err:
            memory.failed[stream] = err.code
        except NoAnswerError:
            # The answer may still come, and be taken for that to the next question.
            break
        finally:
            if found or ended:
                memory.add_records(stream, found, start, now, ended=ended)
    if not visit.progress:
        raise DeviceError("the watch answered none of the questions")
    visit.complete = not memory.failed


async def _read_cuff(session: Session, memory: Memory, visit: Visit) -> None:
    """Read all readings. A cuff does not say which ones are new."""
    memory.firmware = session.firmware
    memory.count = await session.count()
    new = False
    # Without a count, they are asked for all the same.
    if memory.count != 0:
        found: Objects = []
        ended = False
        try:
            await session.read("readings", found)
            ended = True
        finally:
            if not ended:
                found = without_last_group(found)
            new = memory.add_readings(found, time.time(), ended=ended)
    visit.progress = True
    visit.complete = new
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
    """Turn what a Bluetooth stack raises into what it means.

    Its texts stay in here: they have addresses, and names of rooms and people.
    """
    try:
        yield
    except _ERRORS as err:
        text = str(err).lower()
        if "insufficient" in text and ("auth" in text or "encr" in text):
            raise NeedsPairingError(type(err).__name__) from err
        raise NotReachedError(type(err).__name__) from err
