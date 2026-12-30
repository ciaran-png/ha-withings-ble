"""What the entities of a device have in common."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WithingsCoordinator


class WithingsEntity(CoordinatorEntity[WithingsCoordinator]):
    """An entity of a watch or a cuff."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: WithingsCoordinator, description: EntityDescription
    ) -> None:
        """Belong to the device."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.mac}_{description.key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, coordinator.mac)})
