# SPDX-License-Identifier: MIT
#
# This follows other projects. Their names and notices are at the top of protocol.py.

"""What a device says about itself before anybody connects to it.

A watch changes its Bluetooth address now and then, so the address does not tell
which watch it is. Its service data does: a salt, and two bytes made from that
salt and the key. One in 65536 other watches fits by chance, so this only says
which watch is worth a visit. Signing in shows whether it is the right one.

A scale puts its own address into a service UUID after it was used. While it
waits to be set up, that part is zero, and it does not ask for a key. A cuff is
taken to do the same.
"""

from collections.abc import Iterable
from hashlib import sha1
import re
from typing import NamedTuple

from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

from .protocol import Key, Kind

SERVICE_DATA_UUID = "0000fd77-0000-1000-8000-00805f9b34fb"

_CUFF_UUID = re.compile(rf"00000020-5749-5448-{Kind.CUFF:04x}-([0-9a-f]{{12}})")
_CUFF_NAME = re.compile(r"BPM Connect( [0-9A-F]{2})?")
_NO_MAC = "0" * 12
# The number of the company in the manufacturer data
_MAKER = 1023

_VERSION = 1
_FLAGS, _TAG = 1, 3
_SET_UP, _WANTS_SYNC = 0b01, 0b10


class Beacon(NamedTuple):
    """A watch or a cuff, as it was heard."""

    kind: Kind
    # Whether it asks for a key. If not, it is left alone.
    ready: bool = False
    # Its own address, if it says so
    mac: str | None = None
    salt: bytes = b""
    tag: bytes = b""
    # It has something new for the phone.
    wants_sync: bool = False

    def fits(self, key: Key, mac: str | None = None) -> bool:
        """Tell whether this may be the device with this key and address."""
        if not self.ready:
            return False
        if self.tag:
            return self.tag == key_tag(key, self.salt)
        return self.mac is not None and mac in (None, self.mac)


def key_tag(key: Key, salt: bytes) -> bytes:
    """Return the two bytes that a device with this key sends next to a salt."""
    letters = key.recognize.encode()
    mixed = bytes(byte ^ salt[i % len(salt)] for i, byte in enumerate(letters))
    digest = sha1(mixed, usedforsecurity=False).digest()
    tag = [0, 0]
    for i, byte in enumerate(digest):
        tag[i % 2] ^= byte
    return bytes(tag)


def parse_beacon(info: BluetoothServiceInfo) -> Beacon | None:
    """Return what a watch or a cuff says. None: this is something else."""
    if data := info.service_data.get(SERVICE_DATA_UUID):
        return _parse_service_data(data)
    tails = {
        match[1]
        for uuid in info.service_uuids
        if (match := _CUFF_UUID.fullmatch(uuid.lower()))
    }
    # Home Assistant may add what it heard before, so both forms can be there.
    # In the set-up mode the bytes next to the maker's number are zero, too.
    macs = tails - {_NO_MAC}
    setting_up = macs != tails and not any(info.manufacturer_data.get(_MAKER, b"?"))
    if len(macs) == 1 and not setting_up:
        return Beacon(Kind.CUFF, ready=True, mac=format_mac(macs.pop()))
    if tails or _CUFF_NAME.fullmatch(info.name):
        return Beacon(Kind.CUFF)
    return None


def describe(infos: Iterable[BluetoothServiceInfo]) -> list[str]:
    """Say for the log which devices of this maker are in the air.

    The first two bytes are a version and the model. The others would tell which
    device it is.
    """
    return [
        f"{data[:2].hex() if data else 'no service data'}, {info.rssi} dBm"
        for info in infos
        if (data := info.service_data.get(SERVICE_DATA_UUID))
        or _MAKER in info.manufacturer_data
    ]


def _parse_service_data(data: bytes) -> Beacon | None:
    """Read a version, a model, and fields with their type and length in front."""
    head, rest = int.from_bytes(data[:2]), data[2:]
    if len(data) < 2 or head >> 12 != _VERSION or head & 0xFFF not in Kind:
        return None
    fields: dict[int, bytes] = {}
    while rest:
        kind, end = rest[0] >> 4, 1 + (rest[0] & 0xF)
        if len(rest) < end:
            return None
        fields[kind], rest = rest[1:end], rest[end:]
    flags = int.from_bytes(fields.get(_FLAGS, b"")[:1])
    tag = fields.get(_TAG, b"")
    return Beacon(
        Kind(head & 0xFFF),
        ready=bool(flags & _SET_UP) and len(tag) == 4,
        salt=tag[:2],
        tag=tag[2:],
        wants_sync=bool(flags & _WANTS_SYNC),
    )
