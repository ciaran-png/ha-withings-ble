"""Reading a watch at once."""

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WithingsConfigEntry
from .entity import WithingsEntity
from .protocol import Kind

PARALLEL_UPDATES = 0

READ_NOW = ButtonEntityDescription(
    key="read_now",
    translation_key="read_now",
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WithingsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button. A cuff sleeps until the next reading, and is read then."""
    if entry.runtime_data.kind is Kind.WATCH:
        async_add_entities([ReadNowButton(entry.runtime_data, READ_NOW)])


class ReadNowButton(WithingsEntity, ButtonEntity):
    """Reads a watch without waiting for the next time."""

    async def async_press(self) -> None:
        """Read it. Fails if the watch cannot be read."""
        await self.coordinator.async_read_now()
