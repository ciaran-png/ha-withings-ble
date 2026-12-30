"""The key finder, on made-up backups."""

import ast
from collections.abc import Callable
from datetime import datetime
import hashlib
import importlib.util
import os
from pathlib import Path
import plistlib
import sqlite3
import sys
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.keywrap import aes_key_wrap
import pytest

from custom_components.withings_ble.protocol import Key

TOOL = Path(__file__).resolve().parent.parent / "tools" / "find_withings_key.py"
spec = importlib.util.spec_from_file_location("find_withings_key", TOOL)
assert spec
assert spec.loader
find_withings_key = importlib.util.module_from_spec(spec)
spec.loader.exec_module(find_withings_key)

KEY = "0123456789abcdef" * 2
SECOND_KEY = "ABCDEFGH01234567" * 2
CUFF_KEY = "fedcba9876543210" * 2
WATCH_MAC, CUFF_MAC = "02:00:00:00:00:0a", "02:00:00:00:00:0b"
PASSWORD = "a made-up pässword"
DOMAIN = "AppDomain-com.withings.wiScaleNG"
PATH = "Library/Application Support/coredata/associated_device.sqlite"
COLUMNS = "ZMODEL INTEGER, ZMACADDRESS TEXT, ZSECRETKEY TEXT, ZADVERTISEKEY TEXT"
WATCH = (94, WATCH_MAC, KEY, KEY)
CUFF = (45, CUFF_MAC, CUFF_KEY, None)

type Rows = list[tuple[Any, ...]]


class Vault:
    """Encrypts a backup the way a phone does it."""

    # Protection classes. The first one only opens on the phone.
    CLASSES = (11, 3, 4)

    def __init__(self, password: str) -> None:
        """Make up the keys."""
        self.keys = {number: bytes([number]) * 32 for number in self.CLASSES}
        key = hashlib.pbkdf2_hmac("sha256", password.encode(), b"pepper", 20, 32)
        key = hashlib.pbkdf2_hmac("sha1", key, b"salt", 10, 32)

        def field(name: str, value: bytes | int) -> bytes:
            if isinstance(value, int):
                value = value.to_bytes(4, "big")
            return name.encode() + len(value).to_bytes(4, "big") + value

        self.bag = b"".join(
            (
                *(field("VERS", 5), field("TYPE", 1), field("UUID", bytes(16))),
                *(field("HMCK", bytes(40)), field("WRAP", 0), field("SALT", b"salt")),
                *(field("ITER", 10), field("DPWT", 1), field("DPIC", 20)),
                field("DPSL", b"pepper"),
                *(
                    field("UUID", bytes([number]) * 16)
                    + field("CLAS", number)
                    + field("WRAP", 1 if number == 11 else 2)
                    + field("KTYP", 0)
                    + field("WPKY", aes_key_wrap(key, self.keys[number]))
                    for number in self.CLASSES
                ),
            )
        )

    def close(self, data: bytes, in_class: int, key: bytes) -> tuple[bytes, bytes]:
        """Return data encrypted with a key, and that key wrapped for its class."""
        encryptor = Cipher(algorithms.AES(key), modes.CBC(bytes(16))).encryptor()
        data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
        wrapped = aes_key_wrap(self.keys[in_class], key)
        return encryptor.update(data), in_class.to_bytes(4, "little") + wrapped


def database(folder: Path, rows: Rows, columns: str, later: Rows) -> dict[str, bytes]:
    """Return the files of a database. What was written later is in the second."""
    file = folder / "work.sqlite"
    app = sqlite3.connect(file)
    app.execute("PRAGMA journal_mode=WAL")
    app.execute("CREATE TABLE ZOTHER (Z_PK INTEGER)")
    app.execute(f"CREATE TABLE ZWTDEVICE ({columns})")
    marks = ",".join("?" * len(columns.split(",")))
    insert = f"INSERT INTO ZWTDEVICE VALUES ({marks})"
    app.executemany(insert, rows)
    app.commit()
    app.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    app.execute("PRAGMA wal_autocheckpoint=0")
    if later:
        app.executemany(insert, later)
        app.commit()
    files = {
        suffix: Path(f"{file}{suffix}").read_bytes() for suffix in ("", "-wal", "-shm")
    }
    app.close()
    file.unlink()
    return files


def make_backup(
    folder: Path,
    rows: Rows,
    *,
    columns: str = COLUMNS,
    later: Rows = [],  # noqa: B006
    password: str | None = None,
    day: int = 1,
) -> Path:
    """Write what the tool reads of a backup."""
    folder.mkdir(parents=True)
    vault = Vault(password) if password else None
    about: dict[str, Any] = {"IsEncrypted": bool(vault)}
    index = sqlite3.connect(folder / "Manifest.db")
    index.execute(
        "CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)"
    )
    for suffix, data in database(folder, rows, columns, later).items():
        file_id = hashlib.sha1(f"{DOMAIN}-{PATH}{suffix}".encode()).hexdigest()
        file: dict[str, Any] = {"Size": len(data), "ProtectionClass": 3}
        objects: list[Any] = ["$null", file]
        if vault:
            data, wrapped = vault.close(data, 3, os.urandom(32))
            file["EncryptionKey"] = plistlib.UID(2)
            objects.append({"NS.data": wrapped})
        record = plistlib.dumps(
            {"$top": {"root": plistlib.UID(1)}, "$objects": objects},
            fmt=plistlib.FMT_BINARY,
        )
        (folder / file_id[:2]).mkdir(exist_ok=True)
        (folder / file_id[:2] / file_id).write_bytes(data)
        index.execute(
            "INSERT INTO Files VALUES (?, ?, ?, 1, ?)",
            (file_id, DOMAIN, PATH + suffix, record),
        )
    index.execute(
        "INSERT INTO Files VALUES"
        " ('ff', 'AppDomain-com.example.other', 'associated_device.sqlite', 1, NULL)"
    )
    index.commit()
    index.close()
    if vault:
        data = (folder / "Manifest.db").read_bytes()
        data, about["ManifestKey"] = vault.close(
            data, 4, b"made up, 32 bytes long, for this"
        )
        (folder / "Manifest.db").write_bytes(data)
        about["BackupKeyBag"] = vault.bag
    (folder / "Manifest.plist").write_bytes(plistlib.dumps(about))
    (folder / "Info.plist").write_bytes(
        plistlib.dumps(
            {"Device Name": folder.name, "Last Backup Date": datetime(2026, 12, day)}
        )
    )
    os.utime(folder / "Manifest.db", (day, day))
    return folder


class Terminal:
    """Runs the tool, and types what it asks for."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Say no to everything."""
        self.show = "n"
        self.passwords: list[str] = []
        self._monkeypatch = monkeypatch
        self._capsys = capsys

    def run(self, *arguments: object) -> tuple[int, str, str]:
        """Return the exit code, and what was printed."""
        with self._monkeypatch.context() as patch:
            patch.setattr(sys, "argv", ["find_withings_key.py", *map(str, arguments)])
            patch.setattr("builtins.input", lambda _: self.show)
            patch.setattr(
                find_withings_key,
                "getpass",
                lambda _: self.passwords.pop(0),
                raising=True,
            )
            code = find_withings_key.main()
        shown = self._capsys.readouterr()
        return code, shown.out, shown.err


@pytest.fixture
def terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Terminal:
    """Return a terminal."""
    return Terminal(monkeypatch, capsys)


def snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Return what would change if somebody wrote to the backup."""
    return {
        str(path.relative_to(folder)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in folder.rglob("*")
    }


def test_the_keys_are_only_shown_when_that_is_wanted(
    tmp_path: Path, terminal: Terminal
) -> None:
    """And nothing in the backup changes."""
    backup = make_backup(tmp_path / "all" / "My phone", [WATCH, CUFF])
    before = snapshot(backup)
    code, out, err = terminal.run("--backup", tmp_path / "all")
    assert (code, err) == (0, "")
    assert 'Reading the backup of "My phone" from 2026-12-01.' in out
    assert "ScanWatch 2, address ending in 0A; BPM Connect, address ending in 0B" in out
    assert KEY not in out
    terminal.show = " Yes "
    code, out, err = terminal.run("--backup", tmp_path / "all")
    assert (code, err) == (0, "")
    assert f"ScanWatch 2, address ending in 0A:\n    {KEY}\n" in out
    assert f"BPM Connect, address ending in 0B:\n    {CUFF_KEY}\n" in out
    assert "not encrypted" in out
    assert WATCH_MAC not in out
    assert snapshot(backup) == before


@pytest.mark.parametrize("password", [None, PASSWORD])
def test_the_newest_changes(
    tmp_path: Path, terminal: Terminal, password: str | None
) -> None:
    """What the app stored last can still be in a second file."""
    two_keys = (94, WATCH_MAC, KEY, SECOND_KEY)
    backup = make_backup(
        tmp_path / "phone", [CUFF], later=[two_keys], password=password
    )
    terminal.show, terminal.passwords = "y", [PASSWORD]
    code, out, err = terminal.run("--backup", backup)
    assert (code, err) == (0, "")
    assert f"    {KEY}:{SECOND_KEY}\n" in out
    # This is what the setup takes.
    assert Key.parse(f"{KEY}:{SECOND_KEY}") == (KEY, SECOND_KEY)
    assert CUFF_KEY in out


@pytest.mark.parametrize(
    "on_a_mac",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS"),
        ),
    ],
)
def test_an_encrypted_backup(
    tmp_path: Path,
    terminal: Terminal,
    monkeypatch: pytest.MonkeyPatch,
    on_a_mac: bool,
) -> None:
    """The password is asked for, and appears nowhere."""
    monkeypatch.setattr(find_withings_key, "ON_A_MAC", on_a_mac)
    backup = make_backup(tmp_path / "phone", [WATCH], password=PASSWORD)
    before = snapshot(backup)
    terminal.show, terminal.passwords = "y", ["wrong", PASSWORD]
    code, out, err = terminal.run("--backup", backup)
    assert (code, err) == (1, "This password does not open the backup.\n")
    code, out, err = terminal.run("--backup", backup)
    assert (code, err) == (0, "")
    assert KEY in out
    assert "not encrypted" not in out
    assert PASSWORD not in out
    assert snapshot(backup) == before


def test_without_the_package_for_encrypted_backups(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It says so before it asks for a password."""
    monkeypatch.setattr(find_withings_key, "ON_A_MAC", False)
    monkeypatch.setattr(find_withings_key, "find_spec", lambda _: None)
    make_backup(tmp_path / "phone", [WATCH], password=PASSWORD)
    code, _, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "-m pip install cryptography" in err


def test_the_newest_backup_with_a_key_is_used(
    tmp_path: Path, terminal: Terminal
) -> None:
    """No password: that backup is left out."""
    make_backup(tmp_path / "old", [CUFF], day=1)
    make_backup(tmp_path / "new", [WATCH], day=2)
    make_backup(tmp_path / "newer, without the app", [], day=3)
    make_backup(tmp_path / "newest", [CUFF], day=4, password=PASSWORD)
    (tmp_path / "something else").mkdir()
    terminal.show, terminal.passwords = "y", [""]
    code, out, _ = terminal.run("--backup", tmp_path)
    assert code == 0
    assert KEY in out
    assert CUFF_KEY not in out


def without_the_key_bag(backup: Path) -> None:
    """Take out what opens an encrypted backup."""
    about = plistlib.loads((backup / "Manifest.plist").read_bytes())
    del about["BackupKeyBag"]
    (backup / "Manifest.plist").write_bytes(plistlib.dumps(about))


def without_its_files(backup: Path) -> None:
    """Take out everything that the index lists."""
    for file in backup.glob("??/*"):
        file.unlink()


def with_junk(name: str, junk: bytes) -> Callable[[Path], None]:
    """Return what writes junk over files of a backup."""

    def write(backup: Path) -> None:
        for file in backup.glob(name):
            seconds = file.stat().st_mtime
            file.write_bytes(junk)
            os.utime(file, (seconds, seconds))

    return write


@pytest.mark.parametrize("newest", [False, True])
@pytest.mark.parametrize(
    ("damage", "password"),
    [
        (with_junk("Manifest.plist", b""), None),
        (with_junk("Manifest.plist", b"bplist00junk"), None),
        (with_junk("Manifest.plist", b"<?xml version='1.0'?><plist>"), None),
        (with_junk("Info.plist", b"junk"), None),
        (with_junk("Manifest.db", b"junk" * 100), None),
        (with_junk("Manifest.db", b"junk" * 100), PASSWORD),
        (with_junk("??/*", b"junk" * 100), None),
        (with_junk("??/*", b"junk" * 100), PASSWORD),
        (with_junk("??/*", b"junk" + bytes(9)), PASSWORD),
        (without_the_key_bag, PASSWORD),
        (without_its_files, None),
        (without_its_files, PASSWORD),
    ],
)
def test_a_damaged_backup_is_left_out(
    tmp_path: Path,
    terminal: Terminal,
    damage: Callable[[Path], None],
    password: str | None,
    newest: bool,
) -> None:
    """Another one on the same computer can be all right."""
    damaged = make_backup(tmp_path / "damaged", [CUFF], day=2, password=password)
    damage(damaged)
    terminal.passwords = [PASSWORD] * 2
    code, out, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert out.count("This backup cannot be read: ") == 1
    # It does not claim to know what is in there.
    assert "no key" not in out + err
    assert err.startswith("No backup was read")

    make_backup(tmp_path / "good", [WATCH], day=1 if newest else 3)
    terminal.show = "y"
    code, out, err = terminal.run("--backup", tmp_path)
    assert (code, err) == (0, "")
    assert KEY in out
    assert out.count("This backup cannot be read: ") == newest


def test_a_backup_that_was_skipped(tmp_path: Path, terminal: Terminal) -> None:
    """Nobody knows whether it has a key."""
    make_backup(tmp_path / "phone", [WATCH], password=PASSWORD)
    terminal.passwords = [""]
    code, out, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "no key" not in out + err
    assert err.startswith("No backup was read")


def test_what_to_do_when_there_is_no_key(tmp_path: Path, terminal: Terminal) -> None:
    """Every message says what helps."""
    code, _, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert "no iPhone backup" in err
    make_backup(tmp_path / "1", [(94, WATCH_MAC, None, None), (0, None, "short", "")])
    make_backup(tmp_path / "2", [("x",)], columns="ZNAME TEXT")
    code, out, err = terminal.run("--backup", tmp_path)
    assert code == 1
    assert out.count("There is no key of a Withings device in it.") == 2
    assert "no key" in err
    code, _, err = terminal.run("--backup", tmp_path / "nowhere")
    assert code == 1
    assert "nowhere" in err


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs a folder that is locked"
)
def test_a_folder_that_may_not_be_read(tmp_path: Path, terminal: Terminal) -> None:
    """A Mac protects the backups."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        code, _, err = terminal.run("--backup", locked)
    finally:
        locked.chmod(0o700)
    assert code == 1
    assert "Full Disk Access" in err


def test_the_usual_folders(
    tmp_path: Path, terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a Mac, and the two places on Windows."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert find_withings_key.usual_folders() == []
    folders = [
        tmp_path / "Library/Application Support/MobileSync/Backup",
        tmp_path / "Apple/MobileSync/Backup",
        tmp_path / "Roaming/Apple Computer/MobileSync/Backup",
    ]
    for folder in folders:
        folder.mkdir(parents=True)
    assert find_withings_key.usual_folders() == folders
    make_backup(folders[1] / "phone", [WATCH])
    terminal.show = "y"
    code, out, _ = terminal.run()
    assert code == 0
    assert KEY in out


def test_it_cannot_send_anything() -> None:
    """And it runs with the Python of a Mac."""
    tree = ast.parse(TOOL.read_text(), feature_version=(3, 9))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert imported == {
        "__future__",
        "argparse",
        "collections.abc",
        "contextlib",
        "cryptography.hazmat.primitives.ciphers",
        "ctypes",
        "getpass",
        "hashlib",
        "importlib.util",
        "os",
        "pathlib",
        "plistlib",
        "shutil",
        "sqlite3",
        "sys",
        "tempfile",
    }
