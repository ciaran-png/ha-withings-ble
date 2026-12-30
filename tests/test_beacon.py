"""Who a device says it is, before anybody connects to it."""

from typing import Any

import pytest

from custom_components.withings_ble.beacon import Beacon, parse_beacon
from custom_components.withings_ble.protocol import Key, Kind
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

from .simulated_devices import (
    FD77,
    KEY,
    MAKER,
    OTHER_KEY,
    SimulatedCuff,
    SimulatedWatch,
    tag,
)
from .test_protocol import frames, vectors

CUFF = "00000020-5749-5448-002d-"
OWN = CUFF + "020000000002"
NOBODY = CUFF + "0" * 12
SCALE = "00000020-5749-5448-0013-020000000003"
MAC = "02:00:00:00:00:02"


def heard(
    name: str = "",
    uuids: tuple[str, ...] = (),
    maker: bytes | None = None,
    service_data: bytes | None = None,
) -> BluetoothServiceInfo:
    """Return an advertisement."""
    return BluetoothServiceInfo(
        name=name or "42:00:00:00:00:01",
        address="42:00:00:00:00:01",
        rssi=-60,
        manufacturer_data={} if maker is None else {MAKER: maker},
        service_data={} if service_data is None else {FD77: service_data},
        service_uuids=list(uuids),
        source="local",
    )


def keys(key: str) -> Key:
    """Return a key that was entered."""
    parsed = Key.parse(key)
    assert parsed
    return parsed


@pytest.mark.parametrize("vector", vectors("beacon"))
def test_service_data(vector: dict[str, Any]) -> None:
    beacon = parse_beacon(heard(service_data=frames(vector)[0]))
    if vector["means"] is None:
        # A scale
        assert beacon is None
        return
    kind, ready, salt, rest, wants_sync = vector["means"]
    assert beacon == Beacon(
        Kind[kind],
        ready=ready,
        salt=bytes.fromhex(salt),
        tag=bytes.fromhex(rest),
        wants_sync=wants_sync,
    )
    assert beacon.fits(keys(KEY))
    assert not beacon.fits(keys(OTHER_KEY))


def test_the_key_that_counts_is_the_second_one() -> None:
    beacon = parse_beacon(heard(**_packet(SimulatedWatch(key=OTHER_KEY))))
    assert beacon
    assert beacon.fits(keys(f"{KEY}:{OTHER_KEY}"))
    assert not beacon.fits(keys(f"{OTHER_KEY}:{KEY}"))


def test_the_salt_changes_the_rest() -> None:
    # Made with the function of mitwit, for the same key and another salt
    assert tag(KEY, b"\x12\x34").hex() == "1d40"
    for salt in (b"\x12\x34", b"\0\0", b"\xff\xfe"):
        beacon = parse_beacon(heard(**_packet(SimulatedWatch(salt=salt))))
        assert beacon
        assert beacon.fits(keys(KEY))
        assert not beacon.fits(keys(OTHER_KEY))


def test_a_watch_that_waits_to_be_set_up() -> None:
    beacon = parse_beacon(heard(**_packet(SimulatedWatch(set_up=False))))
    assert beacon
    assert not beacon.ready
    assert not beacon.fits(keys(KEY))


@pytest.mark.parametrize(
    "data",
    [
        "",
        "10",
        # Another version, another model
        "205e110134a1b2bc42",
        "105d110134a1b2bc42",
        # A field that is longer than what is left of the packet
        "105e110134a1b2bc",
        "105e1f0134a1b2bc42",
    ],
)
def test_other_service_data(data: str) -> None:
    assert parse_beacon(heard(service_data=bytes.fromhex(data))) is None


@pytest.mark.parametrize(
    "data", ["105e", "105e1101", "105e110133a1b2bc", "105e1034a1b2bc42"]
)
def test_service_data_that_lacks_something(data: str) -> None:
    """It is a watch, but there is no telling which."""
    beacon = parse_beacon(heard(service_data=bytes.fromhex(data)))
    assert beacon
    assert (beacon.kind, beacon.ready) == (Kind.WATCH, False)


def test_a_cuff() -> None:
    cuff = parse_beacon(heard(**_packet(SimulatedCuff())))
    assert cuff == Beacon(Kind.CUFF, ready=True, mac=MAC)
    # The key says nothing here, the address does.
    assert cuff.fits(keys(OTHER_KEY))
    assert cuff.fits(keys(KEY), MAC)
    assert not cuff.fits(keys(KEY), "02:00:00:00:00:03")
    assert parse_beacon(heard("BPM Connect 02", (OWN.upper(),))) == cuff
    # Home Assistant may still have the packet from before that.
    assert parse_beacon(heard("BPM Connect", (NOBODY, OWN), b"\1\2\3\4")) == cuff
    assert parse_beacon(heard("BPM Connect", (NOBODY, OWN))) == cuff


@pytest.mark.parametrize(
    "info",
    [
        heard("BPM Connect"),
        heard("BPM Connect 02"),
        heard(uuids=(NOBODY,)),
        heard(uuids=(NOBODY,), maker=bytes(4)),
        heard(uuids=(NOBODY, OWN), maker=bytes(4)),
        heard(uuids=(OWN, CUFF + "020000000003")),
        heard(service_data=bytes.fromhex("102d110034a1b2bc42")),
    ],
)
def test_a_cuff_that_waits_to_be_set_up(info: BluetoothServiceInfo) -> None:
    beacon = parse_beacon(info)
    assert beacon
    assert (beacon.kind, beacon.ready, beacon.mac) == (Kind.CUFF, False, None)
    assert not beacon.fits(keys(KEY))


@pytest.mark.parametrize(
    "info",
    [
        heard(),
        heard("BPM Connection"),
        heard("BPM Core"),
        heard("My BPM Connect"),
        heard("Body Smart", (SCALE,), b"\1\2\3\4"),
        heard(maker=b"\1\2\3\4"),
        heard(uuids=("0000180d-0000-1000-8000-00805f9b34fb",)),
    ],
)
def test_other_devices(info: BluetoothServiceInfo) -> None:
    assert parse_beacon(info) is None


def _packet(device: SimulatedWatch | SimulatedCuff) -> dict[str, Any]:
    packet = device.packet()
    return {
        "uuids": tuple(packet.get("uuids", ())),
        "maker": packet.get("manufacturer_data", {}).get(MAKER),
        "service_data": packet.get("service_data", {}).get(FD77),
    }
