"""What the files around the code say has to be true."""

import json
from pathlib import Path
import re
import runpy
import struct
import subprocess
import sys

import pytest

from custom_components.withings_ble.beacon import SERVICE_DATA_UUID
from custom_components.withings_ble.binary_sensor import NEARBY
from custom_components.withings_ble.button import READ_NOW
from custom_components.withings_ble.const import (
    DAY_UNITS,
    DOMAIN,
    KEY_URL,
    NIGHT_UNITS,
    PROJECT_URL,
    READING_UNITS,
    STREAM_UNITS,
)
from custom_components.withings_ble.coordinator import ISSUES
from custom_components.withings_ble.protocol import SENT, STREAMS, Kind
from custom_components.withings_ble.sensor import BOTH, CUFF, WATCH

ROOT = Path(__file__).parent.parent
FOLDER = ROOT / "custom_components" / DOMAIN
README = (ROOT / "README.md").read_text("utf-8")
STRINGS = json.loads((FOLDER / "strings.json").read_text("utf-8"))
MANIFEST = json.loads((FOLDER / "manifest.json").read_text("utf-8"))
AUDIT = ROOT / "scripts" / "audit_private_data.py"


def tables(heading: str) -> list[dict[str, str]]:
    """Return the tables below a heading of the README, by their first column."""
    part = README.split(f"{heading}\n", 1)[1]
    part = re.split(r"\n#", part, maxsplit=1)[0]
    found = []
    for table in re.findall(r"(?:^\|.*\n)+", part, re.MULTILINE):
        rows = [line.strip("| ").split(" | ") for line in table.splitlines()]
        found.append(dict(rows[2:]))
    return found


def test_the_english_texts_are_the_same() -> None:
    english = (FOLDER / "translations" / "en.json").read_text("utf-8")
    assert json.loads(english) == STRINGS


def test_every_entity_has_a_name_and_an_icon() -> None:
    icons = json.loads((FOLDER / "icons.json").read_text())["entity"]
    names = STRINGS["entity"]
    sensors = [*WATCH, *CUFF, *BOTH]
    assert set(names["sensor"]) == {
        each.translation_key for each in sensors if each.translation_key
    }
    assert set(names["binary_sensor"]) == {NEARBY.translation_key}
    assert set(names["button"]) == {READ_NOW.translation_key}
    # The others have the icon of their kind.
    assert set(names["sensor"]) - set(icons["sensor"]) == {"body_temperature"}
    for platform in ("binary_sensor", "button"):
        assert set(names[platform]) == set(icons[platform])


def test_every_text_is_used() -> None:
    code = "\n".join(file.read_text("utf-8") for file in FOLDER.glob("*.py"))
    config = STRINGS["config"]
    # Home Assistant itself uses the last two.
    ended = set(config["abort"]) - {"reauth_successful", "reconfigure_successful"}
    for key in {*ended, *config["error"], *STRINGS["exceptions"]}:
        assert f'"{key}"' in code, key
    assert set(STRINGS["issues"]) == set(ISSUES)
    for step in config["step"]:
        assert f"def async_step_{step}(" in code


def test_everything_that_is_read_has_a_unit() -> None:
    """The statistics take their units from the same lists as the sensors."""
    assert set(STREAMS) == {"movement", *STREAM_UNITS}
    for each in (*WATCH, *CUFF):
        key = each.key.removesuffix("_today")
        for units in (STREAM_UNITS, READING_UNITS, NIGHT_UNITS, DAY_UNITS):
            if key in units:
                assert each.native_unit_of_measurement == units[key]


@pytest.mark.parametrize(
    ("heading", "sensors"), [("### Watch", WATCH), ("### Cuff", CUFF)]
)
def test_the_readme_names_every_entity(heading: str, sensors: tuple) -> None:
    (table,) = tables(heading)
    named = [name for row in table for name in row.split(", ")]
    names = STRINGS["entity"]
    expected = {
        names["sensor"][each.translation_key]["name"]
        if each.translation_key
        else "Battery"
        for each in (*sensors, *BOTH)
    }
    if sensors is WATCH:
        expected.add(names["binary_sensor"]["nearby"]["name"])
        assert f"**{names['button']['read_now']['name']}**" in README
    assert set(named) == expected
    assert len(named) == len(expected)


def test_the_readme_shows_everything_that_is_sent() -> None:
    def shown(pattern: str) -> str:
        parts = re.split(r"(\.+)", " ".join(pattern.split()))
        return ", ".join(
            f"{len(part) // 2} bytes" if part.startswith(".") else f"`{part.strip()}`"
            for part in parts
            if part.strip()
        )

    watch, cuff = tables("## What is sent to the device")
    assert list(watch.values()) == [shown(each) for each in SENT[Kind.WATCH].values()]
    assert list(cuff.values()) == [shown(each) for each in SENT[Kind.CUFF].values()]


def test_the_manifest() -> None:
    assert MANIFEST["documentation"] == PROJECT_URL
    assert MANIFEST["issue_tracker"] == f"{PROJECT_URL}/issues"
    assert list(MANIFEST) == [
        "domain",
        "name",
        *sorted(set(MANIFEST) - {"domain", "name"}),
    ]
    assert all(matcher["connectable"] for matcher in MANIFEST["bluetooth"])
    assert MANIFEST["bluetooth"][0]["service_data_uuid"] == SERVICE_DATA_UUID


def test_the_versions_agree() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text()
    version = re.search(r"^## ([\d.]+)", changelog, re.MULTILINE)
    assert version
    assert version[1] == MANIFEST["version"]
    assert f"**Version {version[1]} " in README
    # The releases that the README names are those that the tests run on.
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    current, oldest = re.findall(r'ha: "([\d.]+)', workflow)
    assert f"on Home Assistant {oldest} and {current}" in " ".join(README.split())
    assert f"=={current}\n" in (ROOT / "requirements_test.txt").read_text()
    needed = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
    assert needed == oldest.rpartition(".")[0] + ".0"


def test_the_setup_links_to_a_page_that_exists() -> None:
    assert (ROOT / KEY_URL.removeprefix(f"{PROJECT_URL}/blob/main/")).is_file()


@pytest.mark.parametrize("name", ["README.md", "docs/key.md", "THIRD_PARTY_NOTICES.md"])
def test_the_links_lead_somewhere(name: str) -> None:
    page = ROOT / name
    text = page.read_text("utf-8")
    links = re.findall(r'\]\(([^)\s]+)\)|src="([^"]+)"', text)
    for link in {one or other for one, other in links}:
        if link.startswith("https://"):
            continue
        path, _, heading = link.partition("#")
        target = page.parent / path if path else page
        assert target.is_file(), link
        if heading:
            headings = re.findall(r"^#+ (.+)$", target.read_text("utf-8"), re.MULTILINE)
            anchors = {
                re.sub(r"[^\w -]", "", each.lower()).replace(" ", "-")
                for each in headings
            }
            assert heading in anchors, link


def test_the_key_page_explains_what_the_key_finder_says() -> None:
    page = (ROOT / "docs" / "key.md").read_text("utf-8")
    tool = (ROOT / "tools" / "find_withings_key.py").read_text("utf-8")
    table = re.findall(r"^\| ([^|]+) \|", page, re.MULTILINE)
    assert table[:2] == ["It says", "---"]
    assert len(table) == 7
    for message in table[2:]:
        assert message in " ".join(tool.split()), message


def test_one_disclaimer_and_all_notices() -> None:
    assert README.count("not affiliated with") == 1
    assert README.count("not a medical device") == 1
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8")
    vectors = json.loads((ROOT / "tests" / "vectors.json").read_text())
    for source in vectors["sources"].values():
        assert f"\n{source['copyright']}" in notices
        assert source["commit"] in notices
        assert source["url"] in README
    # An installation only has the folder of the integration.
    code = (FOLDER / "protocol.py").read_text("utf-8")
    for holder in (
        "(c) 2026 Gareth Dwyer",
        "2026 (withouthings)",
        "(c) 2026 pierosavi",
    ):
        assert f"# Copyright {holder}\n" in code
        assert f"\nCopyright {holder}\n" in notices


@pytest.mark.parametrize(("name", "size"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_the_icon(name: str, size: int) -> None:
    picture = (FOLDER / "brand" / name).read_bytes()
    assert struct.unpack_from(">II", picture, 16) == (size, size)


def test_nothing_private_is_in_here() -> None:
    found = subprocess.run(
        [sys.executable, "-B", AUDIT], capture_output=True, text=True, check=False
    )
    assert found.returncode == 0, found.stdout


def test_private_data_would_be_found(tmp_path: Path) -> None:
    audit = runpy.run_path(str(AUDIT))
    # Taken apart here, so that this file does not contain them.
    for parts in (
        "/Us|ers/somebody/notes",
        "192.1|68.1.20",
        "my-proxy.lo|cal",
        "12:34:56:|78:9a:bc",
        "0024|e4123456",
        "12345678-1234-1234-|1234-123456789abc",
        "00000020-5749-5448-002d-|123456789abc",
        "105e1101|3412345678",
        "10 5e 11 01 |34 12 34 56 78",
        "9f9f9f9f9f9f9f9f|9f9f9f9f9f9f9f9f",
        "somebody|@example.org",
    ):
        text = parts.replace("|", "")
        assert audit["look_at_text"](f"found {text} here"), text
    assert not audit["look_at_text"]("02:00:00:00:00:01 in a room at 192.0.2.1")
    for name in (
        "watch.key",
        "withings-key.txt",
        ".local-notes",
        "associated_device.sqlite-wal",
        "a.jpg",
    ):
        assert audit["look_at"](tmp_path / name), name
    picture = (FOLDER / "brand" / "icon.png").read_bytes()
    note = struct.pack(">I4s", 4, b"tEXt") + b"note" + bytes(4)
    assert not audit["look_at_png"](picture)
    assert audit["look_at_png"](picture[:33] + note + picture[33:])
