"""One conversation at a time, with devices that behave and with others."""

from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.withings_ble.protocol import Item, Key, Kind, Objects
from custom_components.withings_ble.session import (
    GREETING,
    DeviceError,
    KeyRefusedError,
    NoAnswerError,
    NotReachedError,
    OtherDeviceError,
    RefusedError,
    Session,
    SetupModeError,
    UnprovenError,
)

from .simulated_devices import (
    KEY,
    OTHER_KEY,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
    Taken,
    breathing,
    frame,
    heart_rate,
)

NOW = 1_700_000_000
START = NOW.to_bytes(4)


@pytest.fixture(autouse=True)
def now() -> Generator[None]:
    """Stop the clock."""
    with patch("custom_components.withings_ble.session.time") as time:
        time.time.return_value = NOW
        yield


def connect(
    device: SimulatedDevice, key: str = KEY, mac: str | None = None, size: int = 20
) -> Session:
    """Return a session with a device, without any Bluetooth in between."""
    parsed = Key.parse(key)
    assert parsed
    kind = Kind.CUFF if isinstance(device, SimulatedCuff) else Kind.WATCH
    session = Session(device.write, kind, parsed, mac)

    def drop() -> None:
        device.client = None
        session.ended()

    link: Any = SimpleNamespace(size=size, notify=session.received, drop=drop)
    device.client = link
    return session


def asked(device: SimulatedDevice) -> list[str]:
    """Return the names of everything that was sent."""
    return [device._name(each) for each in device.received]


@pytest.mark.parametrize("device", [SimulatedWatch(), SimulatedCuff()])
@pytest.mark.parametrize("size", [1, 20, 244])
async def test_signing_in(device: SimulatedDevice, size: int) -> None:
    device.received.clear()
    session = connect(device, size=size)
    assert await session.sign_in() == device.mac.lower()
    assert session.firmware == "1234"
    assert asked(device) == ["hello", "proof"]
    assert await session.battery() == 62
    await session.say_goodbye()
    assert asked(device)[2:] == ["battery", "goodbye"]
    assert device.client is None


async def test_the_right_device_is_expected() -> None:
    device = SimulatedWatch(mac="02:00:00:00:00:AB")
    assert await connect(device, mac="02:00:00:00:00:ab").sign_in()


async def test_another_device_gets_no_proof() -> None:
    device = SimulatedWatch()
    with pytest.raises(OtherDeviceError) as error:
        await connect(device, mac="02:00:00:00:00:09").sign_in()
    assert error.value.reason == "other_device"
    assert asked(device) == ["hello"]


async def test_a_device_that_waits_to_be_set_up() -> None:
    device = SimulatedCuff(set_up=False)
    with pytest.raises(SetupModeError):
        await connect(device).sign_in()
    assert asked(device) == ["hello"]


async def test_another_key() -> None:
    device = SimulatedWatch()
    with pytest.raises(KeyRefusedError) as error:
        await connect(device, OTHER_KEY).sign_in()
    assert error.value.reason == "wrong_key"
    assert asked(device) == ["hello", "proof"]


async def test_the_device_has_to_prove_itself() -> None:
    device = SimulatedWatch(pretends=True)
    session = connect(device)
    with pytest.raises(UnprovenError):
        await session.sign_in()
    assert session.firmware is None
    assert asked(device) == ["hello", "proof"]


async def test_a_challenge_without_an_address() -> None:
    device = SimulatedWatch(mac="somebody else's id")
    with pytest.raises(NotReachedError, match="form"):
        await connect(device).sign_in()
    assert asked(device) == ["hello"]


async def test_a_refusal_that_is_not_about_the_key() -> None:
    device = SimulatedWatch(refuses={"proof": (-1, 1)})
    with pytest.raises(RefusedError) as error:
        await connect(device).sign_in()
    assert not isinstance(error.value, KeyRefusedError)
    assert error.value.code == -1


@pytest.mark.usefixtures("impatient")
async def test_hello_is_said_once() -> None:
    device = SimulatedWatch(silent=True)
    with pytest.raises(NoAnswerError):
        await connect(device).sign_in()
    assert asked(device) == ["hello"]


@pytest.mark.parametrize("seconds", [6, 15])
async def test_a_device_that_takes_its_time(seconds: int) -> None:
    """The proof is for the number that came, so the right key is not refused.

    A hundredth of the time is enough here.
    """
    device = SimulatedWatch(slow=seconds / 100)
    with patch("custom_components.withings_ble.session.GREETING", GREETING / 100):
        await connect(device).sign_in()
    assert asked(device) == ["hello", "proof"]


async def test_a_proof_that_cannot_be_read() -> None:
    """This says nothing about the key."""
    device = SimulatedWatch()
    session = connect(device)
    device._say_proof = lambda _: iter(  # type: ignore[method-assign]
        [b"\1\1\1\0\7" + bytes.fromhex("0101 0009 000100")]
    )
    with pytest.raises(NotReachedError, match="cannot be read"):
        await session.sign_in()


@pytest.mark.usefixtures("impatient")
async def test_a_device_that_takes_no_message() -> None:
    device = SimulatedWatch(hangs=True)
    with pytest.raises(NotReachedError, match="did not take"):
        await connect(device).sign_in()


async def read(session: Session, name: str = "heart_rate") -> Objects:
    """Read a list to its end."""
    found: Objects = []
    await session.read(name, found, START)
    return found


def starts(found: Objects) -> list[int]:
    """Return when the records began."""
    return [int.from_bytes(data) - NOW for item, data in found if item == Item.START]


def watch(**more: Any) -> SimulatedWatch:
    """Return a watch with 30 heart rates and two breathing rates."""
    return SimulatedWatch(
        records={
            "heart_rate": [heart_rate(NOW + i * 60, 60) for i in range(-5, 30)],
            "respiratory_rate": [breathing(NOW, 14), breathing(NOW + 60, 15)],
        },
        **more,
    )


@pytest.mark.parametrize("more", [{}, {"asks": True}, {"batch": 1}, {"labels": True}])
async def test_a_list(more: dict[str, Any]) -> None:
    device = watch(**more)
    session = connect(device)
    await session.sign_in()
    assert starts(await read(session)) == list(range(0, 1800, 60))
    assert starts(await read(session, "respiratory_rate")) == [0, 60]
    # What the device asked for itself was not answered.
    assert asked(device) == ["hello", "proof", "heart_rate", "respiratory_rate"]


async def test_records_of_another_list_are_left_out() -> None:
    session = connect(watch(mixes=True, labels=True))
    await session.sign_in()
    found = await read(session, "respiratory_rate")
    assert starts(found) == [0, 60]
    assert [data for item, data in found if item == Item.BREATHING] == [
        b"\0\x0e",
        b"\0\x0f",
    ]


async def test_a_busy_device_is_asked_once_more() -> None:
    device = watch(refuses={"heart_rate": (-2, 1)})
    session = connect(device)
    await session.sign_in()
    assert len(starts(await read(session))) == 30
    device.refuses["heart_rate"] = (-2, 2)
    with pytest.raises(RefusedError) as error:
        await read(session)
    assert error.value.code == RefusedError.BUSY
    assert asked(device).count("heart_rate") == 4


@pytest.mark.usefixtures("impatient")
async def test_what_is_nice_to_know_does_not_end_a_visit() -> None:
    session = connect(SimulatedCuff(mute=("battery",), refuses={"count": (-3, 1)}))
    await session.sign_in()
    assert await session.count() is None
    assert await session.battery() is None
    assert await session.count() == 0


async def test_an_unknown_question_is_not_repeated() -> None:
    device = watch(refuses={"heart_rate": (-3, 1)})
    session = connect(device)
    await session.sign_in()
    with pytest.raises(RefusedError):
        await read(session)
    assert asked(device).count("heart_rate") == 1
    # The next question is answered.
    assert await session.battery() == 62


async def test_a_refusal_of_something_else_does_not_count() -> None:
    device = watch()
    session = connect(device)
    await session.sign_in()

    def answers(_message: bytes) -> list[bytes]:
        other = frame(0x0100, (0x0110, b"\x09\xc1\xff\xff\xff\xfd"))
        return [other, frame(0x0100), *device._say_list(_message)]

    device._say_heart_rate = answers  # type: ignore[attr-defined]
    assert len(starts(await read(session))) == 30


@pytest.mark.usefixtures("impatient")
@pytest.mark.parametrize(
    ("more", "error"),
    [
        # Hello, proof and two messages of the list
        ({"breaks_after": 4}, NotReachedError),
        ({"stops_after": 4}, NoAnswerError),
    ],
)
async def test_a_list_that_breaks_off(
    more: dict[str, Any], error: type[DeviceError]
) -> None:
    session = connect(watch(**more))
    await session.sign_in()
    found: Objects = []
    with pytest.raises(error):
        await session.read("heart_rate", found, START)
    assert len(starts(found)) == 24


async def test_a_message_that_cannot_be_read() -> None:
    """The ones before it and after it can."""
    device = watch(batch=10)
    session = connect(device)
    await session.sign_in()

    def answers(message: bytes) -> list[bytes]:
        first, second, *rest = device._say_list(message)
        return [first, second[:7] + b"\xff" + second[8:], *rest]

    device._say_heart_rate = answers  # type: ignore[attr-defined]
    found = await read(session)
    assert starts(found) == [i * 60 for i in range(30) if not 10 <= i < 20]
    assert sum(item == Item.UNREADABLE for item, _ in found) == 1
    assert await session.battery() == 62


async def test_a_leftover_is_not_taken_for_an_answer() -> None:
    device = watch()
    session = connect(device)
    await session.sign_in()
    assert await session.battery() == 62
    # The same comes once more, when nobody waits for it.
    for late in device._say_battery(b""):
        session.received(late)
    device.battery = 50
    assert await session.battery() == 50


async def test_nothing_is_sent_after_the_link_has_ended() -> None:
    device = watch()
    session = connect(device)
    await session.sign_in()
    session.received(b"\2")
    with pytest.raises(NotReachedError, match="missing"):
        await session.battery()
    # It goes without a word then.
    await session.say_goodbye()
    assert asked(device) == ["hello", "proof"]


async def test_a_device_that_does_not_say_goodbye() -> None:
    device = watch()
    session = connect(device)
    await session.sign_in()
    device.silent = True
    with patch("custom_components.withings_ble.session.GOODBYE", 0.01):
        await session.say_goodbye()
    assert asked(device)[-1] == "goodbye"


async def test_the_readings_of_a_cuff() -> None:
    device = SimulatedCuff(readings=[Taken(NOW + i, 1, 120, 80, 60) for i in range(9)])
    session = connect(device)
    await session.sign_in()
    assert await session.count() == 9
    found: Objects = []
    await session.read("readings", found)
    assert sum(item == Item.GROUP for item, _ in found) == 9
    assert asked(device) == ["hello", "proof", "count", "readings"]


async def test_everything_passes_the_list() -> None:
    """The only way out refuses what is not on it."""
    device = watch()
    session = connect(device)
    for wrong in (
        frame(0x0115),
        frame(0x0111),
        frame(0x0501, (0x0501, bytes(16))),
        frame(0x010F, (0x0114, b"\2\0")),
        # Something from the future
        bytes.fromhex("010928000a0506000600000000") + b"\0\0",
    ):
        with pytest.raises(ValueError, match="not on the list"):
            await session._send(wrong)
    assert device.received == []
