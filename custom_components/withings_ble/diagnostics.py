"""Diagnostics: how the reading goes. Nothing of the device, its key or its owner."""

import time
from typing import Any

from homeassistant.core import HomeAssistant

from .const import NAMES
from .coordinator import WithingsConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WithingsConfigEntry
) -> dict[str, Any]:
    """Return the state of the reading. Each field is chosen, none is dumped."""
    coordinator = entry.runtime_data
    memory = coordinator.data

    def hours_ago(timestamp: float | None) -> float | None:
        return round((time.time() - timestamp) / 3600, 1) if timestamp else None

    return {
        "model": NAMES[coordinator.kind],
        "firmware": memory.firmware,
        "nearby": coordinator.nearby,
        "visits": coordinator.visits,
        "error": repr(coordinator.error) if coordinator.error else None,
        "refusals": memory.refusals,
        "last_read_hours_ago": hours_ago(memory.last_read),
        "newest_record_hours_ago": {
            stream: hours_ago(mark) for stream, mark in memory.marks.items()
        },
        "broke_off": memory.cut,
        "not_known_to_the_watch": memory.unknown,
        "windows": len(memory.windows),
        "readings_in_the_cuff": memory.count,
        "people": len(memory.people),
        "ignored": memory.ignored,
    }
