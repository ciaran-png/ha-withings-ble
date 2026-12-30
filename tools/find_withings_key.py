#!/usr/bin/env python3
"""Find the keys of your own Withings devices in a backup of your own iPhone.

    python3 find_withings_key.py
    python3 find_withings_key.py --backup /Volumes/Disk/Backup

It reads a backup that the Finder, the Apple Devices app or iTunes made on this
computer. It changes nothing in the backup, sends nothing anywhere, and shows
the keys only if you say so. If the backup is encrypted, it asks for the
password of the backup, and forgets it at the end.

It needs Python 3.9 or newer. Only for an encrypted backup, and only on a
computer that is not a Mac, it also needs the Python package "cryptography".
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import closing
import ctypes
from getpass import getpass
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import sys
import tempfile

# Where the Withings app keeps the list of its devices inside an iPhone backup.
APP_DOMAIN = "AppDomain-com.withings.wiScaleNG"
DATABASE = "associated_device.sqlite"
KEY_LENGTH = 32
MODELS = {
    44: "BPM Core",
    45: "BPM Connect",
    46: "BPM Connect Pro",
    47: "BPM Pro 2",
    48: "BPM Vision",
    93: "ScanWatch",
    94: "ScanWatch 2",
    95: "ScanWatch Light",
}

# Python has no AES, but macOS does.
ON_A_MAC = sys.platform == "darwin"

NO_BACKUP = """\
There is no iPhone backup here. Make one first, or say where it is with --backup."""
NO_KEY = """\
There is no key of a Withings device in this backup. Is it a backup of the iPhone
with the Withings app?"""
NOT_READ = """\
No backup was read, so it is not known whether there is a key. Make a new backup,
or start again and enter the password."""
NO_AES = f"""\
This backup is encrypted. To read it, the Python package "cryptography" is
needed. Install it, and start again:

    "{sys.executable}" -m pip install cryptography"""
NO_ACCESS = """\
This computer does not let the terminal read the backups. On a Mac, open System
Settings > Privacy & Security > Full Disk Access, turn on the app you run this
in, and start that app again. Turn it off again when you are done."""


class KeyNotFoundError(Exception):
    """There is no key to show. The message says what to do about it."""


def usual_folders() -> list[Path]:
    """Return the folders in which computers keep iPhone backups."""
    home = Path.home()
    folders = [
        home / "Library" / "Application Support" / "MobileSync" / "Backup",
        home / "Apple" / "MobileSync" / "Backup",
    ]
    if appdata := os.environ.get("APPDATA"):
        folders.append(Path(appdata) / "Apple Computer" / "MobileSync" / "Backup")
    return [folder for folder in folders if folder.is_dir()]


def find_backups(folders: list[Path]) -> list[Backup]:
    """Return the backups that are in these folders or are one, newest first."""
    found = [
        folder
        for parent in folders
        for folder in (parent, *parent.iterdir())
        if (folder / "Manifest.db").is_file()
    ]
    found.sort(key=lambda folder: -(folder / "Manifest.db").stat().st_mtime)
    return [Backup(folder) for folder in found]


class Backup:
    """The backup of one phone."""

    def __init__(self, folder: Path) -> None:
        """Only remember where it is: it may be damaged."""
        self.folder = folder
        # An encrypted backup has a key for each class of files.
        self._class_keys: dict[int, bytes] = {}

    @property
    def manifest(self) -> dict:
        """Return what the backup says about itself."""
        return _plist(self.folder / "Manifest.plist")

    @property
    def encrypted(self) -> bool:
        """Return whether the backup needs a password."""
        return bool(self.manifest.get("IsEncrypted"))

    def __str__(self) -> str:
        """Return the name of the phone and the day of the backup."""
        info = _plist(self.folder / "Info.plist")
        name, day = info.get("Device Name", "iPhone"), info.get("Last Backup Date")
        return f'"{name}" from {day:%Y-%m-%d}' if day else f'"{name}"'

    def unlock(self, password: str) -> None:
        """Work out the keys of the backup from its password."""
        bag, classes = _key_bag(self.manifest["BackupKeyBag"])
        rounds = _number(bag["DPIC"]), _number(bag["ITER"])
        key = password.encode()
        key = hashlib.pbkdf2_hmac("sha256", key, bag["DPSL"], rounds[0], 32)
        key = hashlib.pbkdf2_hmac("sha1", key, bag["SALT"], rounds[1], 32)
        self._class_keys = {
            _number(each["CLAS"]): unwrap(key, each["WPKY"])
            for each in classes
            # The others only open on the phone itself.
            if "WPKY" in each and _number(each["WRAP"]) & 2
        }

    def databases(self, folder: Path) -> Iterator[Path]:
        """Copy the app's databases into a folder, without their encryption."""
        index = self.folder / "Manifest.db"
        if self.encrypted:
            wrapped = self.manifest["ManifestKey"]
            in_class = int.from_bytes(wrapped[:4], "little")
            stored, index = index, folder / "index"
            self._decrypt(stored, index, in_class, wrapped[4:])
        # immutable: SQLite then leaves no file of its own next to the backup's.
        address = f"{index.resolve().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(address, uri=True)) as manifest:
            rows = manifest.execute(
                "SELECT relativePath, fileID, file FROM Files"
                " WHERE domain = ? AND relativePath LIKE ?",
                (APP_DOMAIN, f"%{DATABASE}%"),
            ).fetchall()
        files = {path: (file_id, about) for path, file_id, about in rows}
        for path in files:
            if not path.endswith(DATABASE):
                continue
            copy = Path(tempfile.mkdtemp(dir=folder)) / DATABASE
            # What the app stored last can still be in a file of its own.
            for suffix in ("", "-wal"):
                if path + suffix in files:
                    self._copy(*files[path + suffix], Path(f"{copy}{suffix}"))
            if not copy.is_file():
                raise OSError("A file is missing")
            yield copy

    def _copy(self, file_id: str, about: bytes, target: Path) -> None:
        stored = self.folder / file_id[:2] / file_id
        if not stored.is_file():
            return
        if not self.encrypted:
            shutil.copyfile(stored, target)
            return
        archive = plistlib.loads(about)
        objects = archive["$objects"]
        file = objects[archive["$top"]["root"]]
        wrapped = objects[file["EncryptionKey"]]["NS.data"]
        self._decrypt(stored, target, file["ProtectionClass"], wrapped[4:])
        # It was filled up to a whole block.
        os.truncate(target, file["Size"])

    def _decrypt(
        self, stored: Path, target: Path, in_class: int, wrapped: bytes
    ) -> None:
        if in_class not in self._class_keys:
            raise OSError("Only the iPhone itself can open it")
        key, chain = unwrap(self._class_keys[in_class], wrapped), bytes(16)
        with stored.open("rb") as source, target.open("wb") as out:
            while chunk := source.read(1 << 20):
                out.write(aes(key, chunk, chain))
                chain = chunk[-16:]


def _plist(file: Path) -> dict:
    return plistlib.loads(file.read_bytes()) if file.is_file() else {}


def _number(value: bytes) -> int:
    return int.from_bytes(value, "big")


def _key_bag(data: bytes) -> tuple[dict[str, bytes], list[dict[str, bytes]]]:
    """Return what a key bag says about itself, and its classes.

    Every field has a name of four letters, a length and a value. The first
    UUID begins the bag, each further one a class.
    """
    parts: list[dict[str, bytes]] = [{}]
    while data:
        name, end = data[:4].decode(), 8 + _number(data[4:8])
        if name == "UUID":
            parts.append({})
        parts[-1][name] = data[8:end]
        data = data[end:]
    return parts[1], parts[2:]


def unwrap(key: bytes, wrapped: bytes) -> bytes:
    """Return a key that was wrapped with another key, see RFC 3394."""
    first = wrapped[:8]
    rest = [wrapped[i : i + 8] for i in range(8, len(wrapped), 8)]
    for step in range(6 * len(rest), 0, -1):
        i = (step - 1) % len(rest)
        first = (_number(first) ^ step).to_bytes(8, "big")
        block = aes(key, first + rest[i])
        first, rest[i] = block[:8], block[8:]
    if first != b"\xa6" * 8:
        raise KeyNotFoundError("This password does not open the backup.")
    return b"".join(rest)


def aes(key: bytes, data: bytes, chain: bytes | None = None) -> bytes:
    """Decrypt AES: every block for itself, or in a chain that begins with ``chain``."""
    if ON_A_MAC:
        text, size = ctypes.c_char_p, ctypes.c_size_t
        length, out = size(len(data)), ctypes.create_string_buffer(len(data))
        failed = ctypes.CDLL("/usr/lib/libSystem.B.dylib").CCCrypt(
            *(1, 0, 0 if chain else 2),  # Decrypt, AES, 2 for every block for itself
            *(text(key), size(len(key)), text(chain)),
            *(text(data), length, out, length, ctypes.byref(size())),
        )
        if failed:
            raise OSError("It is damaged")
        return out.raw
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: PLC0415

    mode = modes.CBC(chain) if chain else modes.ECB()
    decryptor = Cipher(algorithms.AES(key), mode).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def as_key(value: object) -> str | None:
    """Return a stored value if it can be a key: 32 characters without a space."""
    if not isinstance(value, str) or len(value) != KEY_LENGTH:
        return None
    return value if all("!" <= character <= "~" for character in value) else None


def read_keys(database: Path) -> list[tuple[str, str]]:
    """Return the devices in the app's list, and what to enter for each."""
    found = []
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        tables = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        for (table,) in tables.fetchall():
            for row in db.execute(f'SELECT * FROM "{table}"'):
                columns = dict(row)
                key = as_key(columns.get("ZSECRETKEY"))
                if key is None:
                    continue
                # A watch is recognized by a second key. The app usually makes
                # both the same. If not, Home Assistant needs the two of them.
                second = as_key(columns.get("ZADVERTISEKEY"))
                if second and second != key:
                    key = f"{key}:{second}"
                name = MODELS.get(columns.get("ZMODEL"), "Withings device")
                if address := str(
                    columns.get("ZMACADDRESS") or columns.get("ZMAC") or ""
                ):
                    name += f", address ending in {address[-2:].upper()}"
                found.append((name, key))
    return found


def opened(backup: Backup) -> bool:
    """Ask for the password of a backup if it has one. Without it, leave it out."""
    if not backup.encrypted:
        return True
    if not ON_A_MAC and not find_spec("cryptography"):
        raise KeyNotFoundError(NO_AES)
    password = getpass("Password of this backup (press Enter to skip it): ")
    if password:
        print("This takes a moment.")
        backup.unlock(password)
    return bool(password)


def keys_in(backup: Backup) -> list[tuple[str, str]]:
    """Return the devices in a backup, and their keys."""
    # SQLite writes next to a database while it reads it, so it gets copies.
    with tempfile.TemporaryDirectory() as folder:
        found = [
            each
            for database in backup.databases(Path(folder))
            for each in read_keys(database)
        ]
    return list(dict.fromkeys(found))


def find_keys(folders: list[Path]) -> tuple[Backup, list[tuple[str, str]]]:
    """Return the newest backup that has a key, and what it has."""
    if not (backups := find_backups(folders)):
        raise KeyNotFoundError(NO_BACKUP)
    nothing_there = NOT_READ
    for backup in backups:
        try:
            print(f"Reading the backup of {backup}.")
            if not opened(backup):
                continue
            keys = keys_in(backup)
        except (KeyNotFoundError, PermissionError, EOFError):
            raise
        except Exception as err:  # noqa: BLE001
            # A damaged file can lead to any error. An older backup may be fine.
            reason = getattr(err, "strerror", None) or err
            print(f"This backup cannot be read: {type(err).__name__}, {reason}.")
            continue
        if keys:
            return backup, keys
        print("There is no key of a Withings device in it.")
        nothing_there = NO_KEY
    raise KeyNotFoundError(nothing_there)


def main() -> int:
    """Find the key, and show it if that is wanted."""
    parser = argparse.ArgumentParser(
        description="Find the keys of your own Withings devices in a backup of your"
        " own iPhone."
    )
    parser.add_argument(
        "--backup", type=Path, help="folder of the backup, if it is not the usual one"
    )
    options = parser.parse_args()
    try:
        backup, keys = find_keys(
            [options.backup] if options.backup else usual_folders()
        )
        print("Found: " + "; ".join(name for name, _ in keys) + ".")
        answer = input("Show the keys on this screen? [y/N] ")
    except PermissionError:
        print(NO_ACCESS, file=sys.stderr)
        return 1
    except (KeyNotFoundError, OSError) as err:
        print(err, file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    if answer.strip().lower() not in ("y", "yes"):
        return 0
    print("\n" + "\n".join(f"{name}:\n    {key}\n" for name, key in keys))
    print("Whoever has a key and is near the device can read it: treat it like a")
    print("password.")
    if not backup.encrypted:
        print("The backup is not encrypted. Delete it if you do not need it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
