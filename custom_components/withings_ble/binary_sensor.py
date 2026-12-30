"""Whether a watch is nearby."""

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import WithingsConfigEntry
from .entity import WithingsEntity
from .protocol import Kind

PARALLEL_UPDATES = 0

NEARBY = BinarySensorEntityDescription(
    key="nearby",
    translation_key="nearby",
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WithingsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add it. A cuff only has something to say after a reading."""
    if entry.runtime_data.kind is Kind.WATCH:
        async_add_entities([NearbySensor(entry.runtime_data, NEARBY)])


class NearbySensor(WithingsEntity, BinarySensorEntity):
    """Whether a watch was heard in the last minutes."""

    @property
    def is_on(self) -> bool:
        """Return whether it was heard."""
        return self.coordinator.nearby
