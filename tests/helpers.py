"""The Home Assistant test helpers, from whichever package provides them.

Since 2026.11 Home Assistant publishes its test helpers as pytest-homeassistant.
For older releases pytest-homeassistant-custom-component provides the same
helpers under the same names. The test modules import them from here, so this
is the only place that knows about the two packages.
"""

from datetime import datetime, timedelta
from importlib.util import find_spec
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

from custom_components.withings_ble.const import DOMAIN
from homeassistant.util.yaml import parse_yaml

from .simulated_devices import SimulatedCuff, SimulatedDevice

if find_spec("pytest_homeassistant") is not None:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        async_fire_time_changed,
        async_mock_service,
    )
    from pytest_homeassistant.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
    )
    from pytest_homeassistant.typing import ClientSessionGenerator
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
        async_mock_service,
    )
    from pytest_homeassistant_custom_component.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

__all__ = [
    "ZONE",
    "ClientSessionGenerator",
    "Clock",
    "MockConfigEntry",
    "async_fire_time_changed",
    "async_mock_service",
    "async_wait_recording_done",
    "entry_of",
    "example",
    "get_diagnostics_for_config_entry",
]

# The test Home Assistant is in California.
ZONE = ZoneInfo("US/Pacific")
MINUTE, HOUR, DAY = 60, 3600, 24 * 3600


class Clock:
    """The time as the integration sees it. It stands still until a test moves it."""

    def __init__(self) -> None:
        """Start at ten in the morning, today or yesterday."""
        now = datetime.now(ZONE) - timedelta(hours=10)
        self._time = now.replace(hour=10, minute=0, second=0, microsecond=0).timestamp()
        # With whole seconds, sums are exact.
        self._monotonic = float(int(time.monotonic()))

    def time(self) -> float:
        """Return the seconds since 1970."""
        return self._time

    def monotonic(self) -> float:
        """Return the seconds that waiting times are counted in."""
        return self._monotonic

    def forward(self, seconds: float) -> None:
        """Let time pass."""
        self._time += seconds
        self._monotonic += seconds

    def at(self, hour: float, day: int = 0) -> int:
        """Return a time of today, or of another day."""
        today = datetime.fromtimestamp(self._time, ZONE).date() + timedelta(days=day)
        start = datetime.combine(today, datetime.min.time(), ZONE).timestamp()
        return int(start + hour * HOUR)


def example(number: int) -> Any:
    """Return what the README tells people to paste into Home Assistant."""
    readme = (Path(__file__).parent.parent / "README.md").read_text("utf-8")
    return parse_yaml(readme.split("```yaml\n")[number + 1].split("```")[0])


def entry_of(device: SimulatedDevice, **data: object) -> MockConfigEntry:
    """Return what the config flow saves about a device."""
    cuff = isinstance(device, SimulatedCuff)
    return MockConfigEntry(
        domain=DOMAIN,
        title="BPM Connect" if cuff else "ScanWatch 2",
        unique_id=device.mac.lower(),
        data={"key": device.key, "model": 45 if cuff else 94} | data,
    )
