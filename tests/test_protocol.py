"""What is sent and what is understood, message by message."""

from collections.abc import Iterator
import json
from pathlib import Path
import re
from typing import Any

import pytest

from custom_components.withings_ble.protocol import (
    ERROR,
    HELLO,
    MOVEMENT,
    OLDEST,
    SENT,
    STREAMS,
    Item,
    Key,
    Kind,
    Message,
    MessageReader,
    Objects,
    ProtocolError,
    Window,
    allowed,
    is_proof,
    message,
    prove,
    read_battery,
    read_challenge,
    read_count,
    read_firmware,
    read_groups,
    read_readings,
    read_values,
    read_windows,
    without_last_group,
)

from .simulated_devices import KEY, OTHER_KEY, Taken, frame, group, text

VECTORS = json.loads((Path(__file__).parent / "vectors.json").read_text("utf-8"))
BY_ID = {each["id"]: each for each in VECTORS["vectors"] + VECTORS["not_read"]}
NOW = 1_700_000_000

# Everything that may be sent, a second time and by hand. A change in protocol.py
# has to be made here as well.
SIGN_IN = re.compile(
    "01012800400123001514[0-9a-f]{40}0122002311[0-9a-f]{34}10[0-9a-f]{32}"
)
WATCH = {
    "0101010010012a00060101007b23d5092800020023",
    "0105040000",
    "010506000f050600066553f10000000961000103",
    "010928000a050600066553f1000000",
    "0109780012050600066553f10000000515000400000008",
    "0109780012050600066553f1000000051500040000000a",
    "0109780012050600066553f1000000051500040000000b",
    "0109780012050600066553f1000000051500040000000c",
    "0101100000",
}
CUFF = {
    "0101010010012a000601010c139258092800020022",
    "01010f0006011400020000",
    "01010f0006011400020100",
    "0101050000",
    "0101100000",
}
FRAMES = {
    Kind.WATCH: {bytes.fromhex(each) for each in WATCH},
    Kind.CUFF: {bytes.fromhex(each) for each in CUFF},
}


def vectors(*kinds: str) -> Iterator[Any]:
    """Return the vectors that are read as one of these."""
    for each in BY_ID.values():
        if each["read_as"] in kinds:
            yield pytest.param(each, id=each["id"])


def frames(vector: dict[str, Any]) -> list[bytes]:
    """Return the bytes of a vector."""
    return [bytes.fromhex(each) for each in vector["hex"]]


def messages(*pieces: bytes) -> list[Message]:
    """Read everything that arrived."""
    reader = MessageReader()
    return [each for piece in pieces for each in reader.feed(piece)]


def objects(vector: dict[str, Any]) -> Objects:
    """Return the objects of all messages, as they are put together in a visit."""
    return [each for found in messages(*frames(vector)) for each in found.objects]


# What is sent


@pytest.mark.parametrize("vector", vectors("sent"))
def test_questions_are_as_published(vector: dict[str, Any]) -> None:
    kind, name, *start = vector["means"]
    contents = [each.to_bytes(4) for each in start]
    assert message(Kind[kind], name, *contents) == frames(vector)[0]


@pytest.mark.parametrize("vector", vectors("not_sent"))
@pytest.mark.parametrize("kind", Kind)
def test_what_is_never_sent(vector: dict[str, Any], kind: Kind) -> None:
    for each in frames(vector):
        assert not allowed(each, kind, NOW)


@pytest.mark.parametrize("kind", Kind)
def test_only_what_is_on_the_list_is_allowed(kind: Kind) -> None:
    proof = message(kind, "proof", b"\1" * 20, b"\2" * 17, b"\3" * 16)
    assert SIGN_IN.fullmatch(proof.hex())
    right = {
        message(kind, name, *([NOW.to_bytes(4)] if "........" in pattern else []))
        for name, pattern in SENT[kind].items()
        if name != "proof"
    }
    assert right == FRAMES[kind]
    for each in right | {proof}:
        assert allowed(each, kind, NOW)
        # Not with anything before, after or instead of it
        assert not allowed(each[:-1], kind, NOW)
        assert not allowed(each + b"\0", kind, NOW)
        assert not allowed(b"\1" + each, kind, NOW)
        assert not allowed(each * 2, kind, NOW)
        # Not as if the device had begun
        for bit in (0x40, 0x80):
            assert not allowed(each[:1] + bytes((each[1] | bit,)) + each[2:], kind, NOW)
    # A watch is not asked what a cuff is asked, and the other way round.
    other = Kind.CUFF if kind is Kind.WATCH else Kind.WATCH
    for each in FRAMES[other] - FRAMES[kind]:
        assert not allowed(each, kind, NOW)


@pytest.mark.parametrize("kind", Kind)
def test_every_other_command_is_refused(kind: Kind) -> None:
    empty = {each[1:3] for each in FRAMES[kind] if len(each) == 5}
    for command in range(0x10000):
        each = command.to_bytes(2)
        assert allowed(b"\1" + each + b"\0\0", kind, NOW) == (each in empty)
    # The question for the readings, but with every other thing to do. The third
    # one deletes them.
    for action in range(2, 0x100):
        assert not allowed(frame(0x010F, (0x0114, bytes((action, 0)))), kind, NOW)
    for number in range(0x100):
        question = (0x0506, NOW.to_bytes(4) + b"\0\0"), (0x0515, number.to_bytes(4))
        right = kind is Kind.WATCH and number in (8, 10, 11, 12)
        assert allowed(frame(0x0978, *question), kind, NOW) == right


def test_the_past_that_may_be_asked_for() -> None:
    def ask(start: int) -> bool:
        question = message(Kind.WATCH, "heart_rate", start.to_bytes(4))
        return allowed(question, Kind.WATCH, NOW)

    assert ask(NOW)
    assert ask(NOW - OLDEST)
    assert not ask(NOW + 1)
    assert not ask(NOW - OLDEST - 1)
    assert not ask(0)


def test_a_question_needs_all_of_its_contents() -> None:
    with pytest.raises(ValueError, match="hexadecimal"):
        message(Kind.WATCH, "heart_rate")


# Messages


@pytest.mark.parametrize("vector", vectors("message"))
def test_messages(vector: dict[str, Any]) -> None:
    means = vector["means"]
    if means == "refused":
        with pytest.raises(ProtocolError):
            messages(*frames(vector))
        return
    whole = b"".join(frames(vector))
    expected = [
        Message(command, [(int(k), bytes.fromhex(v)) for k, v in found.items()])
        for command, found in means
    ]
    assert messages(whole) == expected
    assert messages(*(bytes((byte,)) for byte in whole)) == expected
    assert messages(whole[:3], whole[3:7], whole[7:]) == expected


def test_a_long_message_in_pieces() -> None:
    """The recipe of a test in withings-local."""
    long = frame(257, (1, bytes(300))) + frame(277)
    pieces = [long[i : i + 182] for i in range(0, len(long), 182)]
    assert [each.command for each in messages(*pieces)] == [257, 277]


def test_what_comes_after_the_last_object() -> None:
    """Up to three bytes have been seen there. They say nothing."""
    whole = b"\1\x01\x05\0\x09" + bytes.fromhex("010700020032") + b"abc"
    assert messages(whole) == [Message(0x0105, [(0x0107, b"\0\x32")])]


@pytest.mark.parametrize("vector", vectors("error"))
def test_refusals(vector: dict[str, Any]) -> None:
    (found,) = messages(*frames(vector))
    assert found.command == ERROR
    reason = found.get(Item.ERROR)
    assert [
        int.from_bytes(reason[:2]),
        int.from_bytes(reason[2:], signed=True),
    ] == vector["means"]


@pytest.mark.parametrize("vector", vectors("battery"))
def test_battery(vector: dict[str, Any]) -> None:
    (found,) = messages(*frames(vector))
    assert read_battery(found) == vector["means"]


@pytest.mark.parametrize(
    "objects",
    [[], [(0x0504, b"")], [(0x0504, b"\x65" + bytes(9))], [(0x0107, b"\1\0")]],
)
def test_no_battery(objects: Objects) -> None:
    assert read_battery(Message(0x0504, objects)) is None


@pytest.mark.parametrize("vector", vectors("count"))
def test_count(vector: dict[str, Any]) -> None:
    (found,) = messages(*frames(vector))
    assert read_count(found) == vector["means"]


def test_other_counts() -> None:
    assert read_count(Message(0x010F, [(0x0115, b"\0\x07" + bytes(5))])) == 7
    assert read_count(Message(0x010F, [(0x0115, b"\xff\xff" + bytes(5))])) == 0
    assert read_count(Message(0x010F, [])) == 0


# Signing in


def test_keys() -> None:
    assert Key.parse(KEY) == (KEY, KEY)
    assert Key.parse(f"{KEY}:{OTHER_KEY}") == (KEY, OTHER_KEY)
    assert Key.parse("!" * 31 + "~") is not None
    for wrong in (
        "",
        KEY[:-1],
        KEY + "0",
        KEY.replace("0", " "),
        KEY.replace("0", "é"),
        f"{KEY}:",
        f"{KEY}:{OTHER_KEY}0",
        f"{KEY}\n",
    ):
        assert Key.parse(wrong) is None, wrong


def test_the_proof() -> None:
    """The numbers of a test in withings-local, in both directions."""
    ours = b"\xaa" * 16
    means = BY_ID["challenge-answer"]["means"]
    key = Key.parse(means["key"])
    assert key
    (challenge,) = messages(*frames(BY_ID["challenge-answer"]))
    address, number = read_challenge(challenge)
    assert (address.decode(), number.hex()) == (means["address"], means["challenge"])
    answer = prove(number, address, key)
    assert answer.hex() == means["answer"]
    for kind in Kind:
        reply = message(kind, "proof", answer, address, ours)
        assert [reply] == frames(BY_ID["challenge-reply-layout"])

    (identity,) = messages(*frames(BY_ID["device-proves-itself"]))
    assert identity.command == HELLO
    assert is_proof(identity, prove(ours, address, key))
    assert not is_proof(identity, prove(ours[1:] + b"\0", address, key))
    assert not is_proof(Message(HELLO, []), prove(ours, address, key))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        text("02:00:00:00:00:01"),
        text("02:00:00:00:00:01") + b"\x10" + bytes(15),
        text("02:00:00:00:00:01") + b"\x10" + bytes(17),
        text("02:00:00:00:00:01") + b"\x11" + bytes(16),
        text("02-00-00-00-00-01") + b"\x10" + bytes(16),
        text("02:00:00:00:00:0") + b"\x10" + bytes(17),
        b"\x10" + b"02:00:00:00:00:01" + b"\x10" + bytes(16),
    ],
)
def test_another_challenge(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        read_challenge(Message(0x0128, [(Item.CHALLENGE, data)]))


@pytest.mark.parametrize("vector", vectors("firmware"))
def test_firmware(vector: dict[str, Any]) -> None:
    (found,) = messages(*frames(vector))
    assert read_firmware(found) == vector["means"]
    data = found.get(Item.IDENTITY)
    # The last number, four bytes, comes after the version.
    assert read_firmware(Message(HELLO, [(Item.IDENTITY, data[:-4])])) == "20"
    for end in range(len(data) - 4):
        assert read_firmware(Message(HELLO, [(Item.IDENTITY, data[:end])])) is None


# The records of a watch


@pytest.mark.parametrize("vector", vectors(MOVEMENT))
def test_days_and_nights(vector: dict[str, Any]) -> None:
    # Whatever came twice counts once: a window is known by its start.
    windows = {each.start: each for each in read_windows(objects(vector))}
    assert [windows[start] for start in sorted(windows)] == [
        Window(*each) for each in vector["means"]
    ]


@pytest.mark.parametrize("vector", vectors(*(set(STREAMS) - {MOVEMENT})))
def test_what_was_measured(vector: dict[str, Any]) -> None:
    expected = {int(at): value for at, value in vector["means"].items()}
    assert read_values(vector["read_as"], objects(vector)) == expected


@pytest.mark.parametrize(
    ("stream", "item", "data"),
    [
        ("heart_rate", 0x0929, "00040000"),
        ("heart_rate", 0x0929, ""),
        ("blood_oxygen", 0x0995, "0000005a0000"),
        ("blood_oxygen", 0x0995, "03e9005a0000"),
        ("blood_oxygen", 0x0995, "03c1005a0001"),
        ("body_temperature", 0x09C6, "000200000000"),
        ("body_temperature", 0x09C6, "00020000"),
        ("heart_rate_variability", 0x09D8, "3a0029000048"),
        ("heart_rate_variability", 0x09D8, "3a00290023"),
        ("respiratory_rate", 0x09D9, "0000"),
        ("respiratory_rate", 0x09D9, "00c8"),
    ],
)
def test_no_measurement(stream: str, item: int, data: str) -> None:
    found = [(0x0601, NOW.to_bytes(4)), (item, bytes.fromhex(data))]
    assert read_values(stream, found) == {}


def test_records_without_a_start_are_dropped() -> None:
    rate = (0x0929, b"\x3e\4\0\0")
    assert read_values("heart_rate", [rate]) == {}
    assert read_values("heart_rate", [(0x0601, bytes(4)), rate]) == {}
    # A depth of sleep that nobody has described
    asleep = [(0x0601, NOW.to_bytes(4)), (0x0607, b"\0\x04")]
    assert read_windows(asleep) == [Window(NOW)]


# The readings of a cuff


@pytest.mark.parametrize("vector", vectors("groups"))
def test_groups(vector: dict[str, Any]) -> None:
    expected, unreadable = vector["means"]
    groups, wrong = read_groups(objects(vector))
    assert wrong == unreadable
    assert list(groups) == [(at, user) for at, user, _ in expected]
    for at, user, values in expected:
        found = groups[at, user]
        assert {str(kind) for kind in found} == set(values)
        for kind, value in found.items():
            assert value == pytest.approx(values[str(kind)], abs=0.0051)


def test_a_long_list_of_groups() -> None:
    groups, wrong = read_groups(objects(BY_ID["stored-eleven-groups"]))
    assert (len(groups), wrong) == (11, 0)
    start = min(groups)[0]
    assert sorted(groups) == [(start + i, 7001) for i in range(11)]
    assert {round(found[1], 1) for found in groups.values()} == {87.7}


@pytest.mark.parametrize("vector", vectors("readings"))
def test_readings(vector: dict[str, Any]) -> None:
    expected, wrong = vector["means"]
    readings, unreadable = read_readings(objects(vector))
    assert [list(each) for each in readings] == expected
    assert unreadable == wrong
    # Nobody wants to read 121.0 in a message.
    assert all(isinstance(value, int) for each in readings for value in each)


def test_readings_without_a_pulse_and_with_odd_numbers() -> None:
    head, *_ = group(Taken(NOW, 7001, 1, 1, 1))
    values = [
        (0x0117, (12345).to_bytes(4) + b"\0\x0a\xff\xfe"),
        (0x0117, (8).to_bytes(4) + b"\0\x09\0\1"),
        # The pulse with an exponent that makes no sense, and one that is short
        (0x0117, (64).to_bytes(4) + b"\0\x0b\0\x40"),
        (0x0117, (64).to_bytes(4) + b"\0\x0b"),
    ]
    ((reading,), unreadable) = read_readings([head, *values])
    assert reading == (NOW, 7001, 123.45, 80, None)
    assert unreadable == 0


def test_a_list_that_broke_off() -> None:
    """What came of the last reading may not be all of it."""
    both = objects(BY_ID["cuff-two-people"])
    one, two = BY_ID["cuff-two-people"]["means"][0]
    assert [list(each) for each in read_readings(without_last_group(both))[0]] == [one]
    cut = both[: next(i for i, (_, v) in enumerate(both) if v[:4] == b"\0\0\0\x4b")]
    assert [list(each) for each in read_readings(cut)[0]] == [one, [*two[:4], None]]
    assert [list(each) for each in read_readings(without_last_group(cut))[0]] == [one]
    assert without_last_group([]) == []
