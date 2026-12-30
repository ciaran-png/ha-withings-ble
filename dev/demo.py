#!/usr/bin/env python3
"""A throwaway Home Assistant with a watch and a cuff that do not exist.

    python dev/demo.py 8765

It runs in a temporary folder, only answers on this computer, and is gone when
you press Ctrl-C. A watch and a cuff are set up and have two weeks of
measurements, all of them made up. A second watch is waiting to be set up. No
Bluetooth adapter and no other device of this computer is used.

It needs what requirements_test.txt installs, and Home Assistant's frontend.
"""

import argparse
import asyncio
from datetime import timedelta
from importlib.util import find_spec
import json
from pathlib import Path
import random
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

from bluetooth_adapters import BluetoothAdapters

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from custom_components.withings_ble.const import DOMAIN
from custom_components.withings_ble.coordinator import device_id
from homeassistant import bootstrap
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.components import frontend, onboarding
from homeassistant.components.http.config import async_get_and_load_store
from homeassistant.components.onboarding.const import STEPS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.runner import RuntimeConfig, create_event_loop
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from tests.invented import believable_cuff, believable_watch
from tests.simulated_devices import (
    OTHER_KEY,
    SimulatedAdapter,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
)

DAYS = 14
HERE = "127.0.0.1"
PAGE = "watch-and-cuff"


class NoAdapters(BluetoothAdapters):
    """The Bluetooth of this computer is left alone."""

    adapters = {}
    default_adapter = ""


def time_zone() -> str:
    """Return the time zone of this computer, which the browser goes by."""
    return str(Path("/etc/localtime").resolve()).partition("zoneinfo/")[2] or "UTC"


def dashboard(watch: SimulatedWatch, cuff: SimulatedCuff) -> dict[str, Any]:
    """Return a dashboard with the latest values, and what the statistics have."""

    def tiles(device: str, names: dict[str, str]) -> list[dict[str, Any]]:
        return [
            {"type": "tile", "entity": f"sensor.{device}_{key}", "name": name}
            for key, name in names.items()
        ]

    def graph(
        title: str, device: SimulatedDevice, shown: dict[str, str], **more: Any
    ) -> dict[str, Any]:
        prefix = f"{DOMAIN}:{device_id(device.mac.lower())}"
        return {
            "type": "statistics-graph",
            "title": title,
            "entities": [
                {"entity": f"{prefix}_{key}", "name": name}
                for key, name in shown.items()
            ],
            "days_to_show": DAYS,
            "period": "day",
            "stat_types": ["mean"],
            "grid_options": {"columns": "full"},
        } | more

    def section(title: str, *cards: dict[str, Any]) -> dict[str, Any]:
        heading = {"type": "heading", "heading": title}
        return {"type": "grid", "cards": [heading, *cards]}

    pressure = {
        "systolic_blood_pressure": "Systolic",
        "diastolic_blood_pressure": "Diastolic",
    }
    return {
        "views": [
            {
                "title": "Watch and cuff",
                "type": "sections",
                "max_columns": 3,
                "sections": [
                    section(
                        "Last night",
                        *tiles(
                            "scanwatch_2",
                            {
                                "time_asleep": "Asleep",
                                "awake": "Awake",
                                "deep_sleep": "Deep sleep",
                                "rem_sleep": "REM sleep",
                                "sleep_start": "Fell asleep",
                                "sleep_end": "Woke up",
                            },
                        ),
                        graph(
                            "Sleep",
                            watch,
                            {
                                "deep_sleep": "Deep",
                                "rem_sleep": "REM",
                                "light_sleep": "Light",
                            },
                            chart_type="bar-stack",
                        ),
                        graph(
                            "Heart rate variability",
                            watch,
                            {"heart_rate_variability": "RMSSD"},
                        ),
                    ),
                    section(
                        "Today",
                        *tiles(
                            "scanwatch_2",
                            {
                                "steps_today": "Steps",
                                "distance_today": "Distance",
                                "heart_rate": "Heart rate",
                                "body_temperature": "Temperature",
                                "blood_oxygen": "Blood oxygen",
                                "respiratory_rate": "Breathing",
                            },
                        ),
                        graph("Steps", watch, {"steps": "Steps"}, chart_type="bar"),
                        graph(
                            "Heart rate",
                            watch,
                            {"heart_rate": "Heart rate"},
                            days_to_show=3,
                            period="hour",
                        ),
                    ),
                    section(
                        "Blood pressure",
                        *tiles(
                            "bpm_connect",
                            pressure
                            | {"pulse": "Pulse", "last_measurement": "Measured"},
                        ),
                        *(
                            graph(
                                f"Person {person}",
                                cuff,
                                {
                                    f"{key}_{person}": name
                                    for key, name in pressure.items()
                                },
                            )
                            for person in (1, 2)
                        ),
                    ),
                ],
            }
        ]
    }


def write_config(folder: Path, port: int, page: dict[str, Any]) -> None:
    """Write what Home Assistant finds when it starts."""
    config = {
        "homeassistant": {
            "name": "Demo",
            "country": "US",
            "time_zone": time_zone(),
            "unit_system": "us_customary",
            "auth_providers": [
                {
                    "type": "trusted_networks",
                    "trusted_networks": [HERE],
                    "allow_bypass_login": True,
                }
            ],
        },
        "http": {"server_host": HERE, "server_port": port},
        "history": {},
        "lovelace": {
            "dashboards": {
                PAGE: {
                    "mode": "yaml",
                    "title": "Watch and cuff",
                    "icon": "mdi:watch",
                    "filename": "dashboard.yaml",
                }
            }
        },
    }
    # JSON is YAML too.
    (folder / "configuration.yaml").write_text(json.dumps(config))
    (folder / "dashboard.yaml").write_text(json.dumps(page))
    (folder / ".storage").mkdir()
    (folder / ".storage" / onboarding.DOMAIN).write_text(
        json.dumps(
            {
                "version": onboarding.STORAGE_VERSION,
                "key": onboarding.DOMAIN,
                "data": {"done": STEPS},
            }
        )
    )


async def set_up(
    hass: HomeAssistant, adapter: SimulatedAdapter, device: SimulatedDevice, model: str
) -> None:
    """Set up a device the way its owner does."""
    answers: dict[str, dict[str, str]] = {
        "user": {"next_step_id": model},
        "key": {"key": device.key},
        "wait_cuff": {},
    }
    flow = hass.config_entries.flow
    step = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    while step["type"] is not FlowResultType.CREATE_ENTRY:
        adapter.hear(device)
        await asyncio.sleep(0.1)
        going_on = step["type"] is FlowResultType.SHOW_PROGRESS
        answer = None if going_on else answers.pop(step["step_id"])
        step = await flow.async_configure(step["flow_id"], answer)


async def run(folder: Path, port: int) -> int:
    """Run Home Assistant until somebody stops it."""
    zone = dt_util.get_time_zone(time_zone()) or dt_util.UTC
    now = time.time()
    watch = SimulatedWatch(records=believable_watch(now, DAYS, zone, seed=34))
    cuff = SimulatedCuff(readings=believable_cuff(now, DAYS, zone), battery=81)
    second = SimulatedWatch(
        mac="02:00:00:00:00:03",
        address="42:00:00:00:00:03",
        key=OTHER_KEY,
        records=believable_watch(now, DAYS, zone, seed=8),
    )
    write_config(folder, port, dashboard(watch, cuff))

    async def begin(hass: HomeAssistant) -> None:
        await async_setup_component(hass, "bluetooth", {})
        adapter = SimulatedAdapter(hass)

        @callback
        def hear(_now: object) -> None:
            for each in (watch, second):
                adapter.hear(each, random.randint(-68, -56))

        await set_up(hass, adapter, watch, "watch")
        await set_up(hass, adapter, cuff, "cuff")
        async_track_time_interval(
            hass, hear, timedelta(seconds=1), cancel_on_shutdown=True
        )
        # Two notes that are about the demo and not about the devices
        ir.async_delete_issue(hass, "http", "deprecated_yaml")
        ir.async_delete_issue(hass, "homeassistant", "deprecated_method")
        print(f"\nOpen http://{HERE}:{port}/{PAGE}")
        print(f"The key of the second watch is {second.key}")
        print("Press Ctrl-C to end it.\n", flush=True)

    hass = await bootstrap.async_setup_hass(
        RuntimeConfig(config_dir=str(folder), skip_pip=True)
    )
    if hass is None or hass.config.recovery_mode:
        return 1
    # Home Assistant takes a new port for a trial, and leaves it after a while.
    await (await async_get_and_load_store(hass)).async_promote_pending()
    await hass.auth.async_create_user("Demo", group_ids=[GROUP_ID_ADMIN])
    async_at_started(hass, begin)
    return await hass.async_run()


def main() -> int:
    """Start the demo."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("port", type=int, help="port on this computer, such as 8765")
    port = parser.parse_args().port
    if not find_spec("hass_frontend"):
        manifest = Path(frontend.__file__).with_name("manifest.json")
        needed = json.loads(manifest.read_text())["requirements"][0]
        print(f'Install the frontend first: pip install "{needed}"', file=sys.stderr)
        return 1
    with (
        tempfile.TemporaryDirectory(prefix="withings-demo-") as folder,
        patch.object(bootstrap, "DEFAULT_INTEGRATIONS", {"brands", "frontend"}),
        patch("homeassistant.components.bluetooth.get_adapters", NoAdapters),
        patch("homeassistant.components.usb.scan_serial_ports", list),
        # A new device is read one day back. This one brings all it has.
        patch("custom_components.withings_ble.memory.FIRST", DAYS * 24 * 3600),
    ):
        return asyncio.run(run(Path(folder), port), loop_factory=create_event_loop)


if __name__ == "__main__":
    sys.exit(main())
