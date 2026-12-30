"""Fixtures for the tests of Withings BLE."""

from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from datetime import timedelta
from itertools import count
from unittest.mock import patch

import pytest

# Imported before the ``hass`` fixture runs. With the helper package for the
# oldest supported release, Home Assistant's loader puts that package's own
# ``testing_config`` first on ``sys.path`` and imports ``custom_components``:
# unless ours is already in ``sys.modules``, the package's empty one wins and
# the integration is "not found".
import custom_components  # noqa: F401
from custom_components.withings_ble.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .helpers import Clock, MockConfigEntry, async_fire_time_changed, entry_of
from .simulated_devices import (
    SimulatedAdapter,
    SimulatedCuff,
    SimulatedDevice,
    SimulatedWatch,
)

HERE = "custom_components.withings_ble"
# The logger Home Assistant reports an integration's use of its API with.
USAGE_REPORT_LOGGER = "homeassistant.helpers.frame"


@pytest.fixture(autouse=True)
def fail_on_usage_report(caplog: pytest.LogCaptureFixture) -> Generator[None]:
    """Fail a test in which Home Assistant reports how the integration uses it.

    Home Assistant logs such a report when an integration uses something that
    is deprecated, some releases before that stops working.
    """
    yield
    reports = [
        record.getMessage()
        for when in ("setup", "call")
        for record in caplog.get_records(when)
        if record.name == USAGE_REPORT_LOGGER and DOMAIN in record.getMessage()
    ]
    assert not reports


@pytest.fixture(autouse=True)
def no_real_bluetooth() -> Generator[None]:
    """Fail a test that reaches for the adapter of this machine."""
    with patch(
        "bleak.get_platform_client_backend_type", side_effect=AssertionError
    ) as adapter:
        yield
    adapter.assert_not_called()


@pytest.fixture(autouse=True)
def patient() -> Generator[None]:
    """Wait for seconds at most. If a device answers, nothing takes that long."""
    with (
        patch(f"{HERE}.session.ANSWER", 5),
        patch(f"{HERE}.session.GREETING", 5),
        patch(f"{HERE}.session.PATIENCE", 0.01),
        patch(f"{HERE}.config_flow.PATIENCE", 5),
    ):
        yield


@pytest.fixture
def impatient(patient: None) -> Generator[None]:
    """Give up after a moment. This is for a device that says nothing."""
    with (
        patch(f"{HERE}.session.ANSWER", 0.2),
        patch(f"{HERE}.session.GREETING", 0.1),
        patch(f"{HERE}.config_flow.PATIENCE", 0.3),
    ):
        yield


@pytest.fixture
def clock() -> Generator[Clock]:
    """Let the test decide how much time passes."""
    clock = Clock()
    with (
        patch(f"{HERE}.config_flow.time", clock),
        patch(f"{HERE}.coordinator.time", clock),
        patch(f"{HERE}.diagnostics.time", clock),
        patch(f"{HERE}.session.time", clock),
        patch(f"{HERE}.visit.time", clock),
    ):
        yield clock


@pytest.fixture
async def adapter(
    hass: HomeAssistant,
    # In this order: Bluetooth learns what to look for when it starts.
    enable_custom_integrations: None,
    enable_bluetooth: None,
    clock: Clock,
) -> AsyncGenerator[SimulatedAdapter]:
    """Return a Bluetooth proxy that hears what the test wants it to hear."""
    adapter = SimulatedAdapter(hass, monotonic=clock.monotonic)
    yield adapter
    adapter.close()


@pytest.fixture
def tick(hass: HomeAssistant, clock: Clock) -> Callable[[float], Awaitable[None]]:
    """Return a way to let time pass until the integration looks at the clock."""
    minutes = count(6, 6)

    async def tick(seconds: float = 0) -> None:
        clock.forward(seconds)
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(minutes=next(minutes))
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    return tick


@pytest.fixture
def watch() -> SimulatedWatch:
    """Return a watch without any records."""
    return SimulatedWatch()


@pytest.fixture
def cuff() -> SimulatedCuff:
    """Return a cuff without any readings."""
    return SimulatedCuff()


@pytest.fixture
def set_up(
    hass: HomeAssistant, adapter: SimulatedAdapter
) -> Callable[[SimulatedDevice], Awaitable[MockConfigEntry]]:
    """Return a way to set up a device as if that was done before."""

    async def set_up(device: SimulatedDevice) -> MockConfigEntry:
        entry = entry_of(device)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return set_up
