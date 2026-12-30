"""What a device measured, as of the last time it was read.

These values are up to hours old when they arrive. None of them but the battery
has a state class: Home Assistant would take an old value for one of right now,
and write it into the statistics of the wrong hours. The right hours are filled
in by history.py.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DAY_UNITS, NIGHT_UNITS, READING_UNITS, STREAM_UNITS
from .coordinator import WithingsConfigEntry, WithingsCoordinator
from .entity import WithingsEntity
from .protocol import MOVEMENT, Kind, Reading

PARALLEL_UPDATES = 0

type Value = float | datetime | None


@dataclass(frozen=True, kw_only=True)
class WithingsSensorDescription(SensorEntityDescription):
    """A sensor and where its value comes from."""

    value: Callable[[WithingsCoordinator], Value]
    attributes: Callable[[WithingsCoordinator], dict[str, Any] | None] = lambda _: None
    # The list of a watch that it is from
    stream: str | None = None
    # What says when a watch was read stays when it is not read any more.
    always_available: bool = False
    # It only appears once there is a value.
    optional: bool = False


def _time(timestamp: float | None) -> datetime | None:
    return dt_util.utc_from_timestamp(timestamp) if timestamp else None


def _latest(
    key: str, device_class: SensorDeviceClass | None = None, precision: int = 0
) -> WithingsSensorDescription:
    """Describe the newest value of a stream."""

    def value(coordinator: WithingsCoordinator) -> Value:
        latest = coordinator.data.latest.get(key)
        return latest[1] if latest else None

    def attributes(coordinator: WithingsCoordinator) -> dict[str, Any] | None:
        latest = coordinator.data.latest.get(key)
        return {"measured_at": _time(latest[0])} if latest else None

    return WithingsSensorDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        native_unit_of_measurement=STREAM_UNITS[key],
        suggested_display_precision=precision,
        value=value,
        attributes=attributes,
        stream=key,
    )


def _today(
    key: str, device_class: SensorDeviceClass | None = None, precision: int = 0
) -> WithingsSensorDescription:
    """Describe what is counted from midnight on."""
    return WithingsSensorDescription(
        key=f"{key}_today",
        translation_key=f"{key}_today",
        device_class=device_class,
        native_unit_of_measurement=DAY_UNITS[key],
        suggested_display_precision=precision,
        value=lambda coordinator: coordinator.today.get(key),
        stream=MOVEMENT,
    )


def _night(
    key: str, device_class: SensorDeviceClass = SensorDeviceClass.DURATION
) -> WithingsSensorDescription:
    """Describe a figure of the last night."""
    timestamp = device_class is SensorDeviceClass.TIMESTAMP

    def value(coordinator: WithingsCoordinator) -> Value:
        night = coordinator.data.night
        found = night[1].get(key) if night else None
        return _time(found) if timestamp else found

    return WithingsSensorDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        native_unit_of_measurement=NIGHT_UNITS.get(key),
        suggested_display_precision=None if timestamp else 1,
        value=value,
        attributes=lambda coordinator: (
            {"night": coordinator.data.night[0]} if coordinator.data.night else None
        ),
        stream=MOVEMENT,
        optional=True,
    )


def _reading(
    key: str, device_class: SensorDeviceClass | None = None
) -> WithingsSensorDescription:
    """Describe a value of the last blood pressure reading."""

    def attributes(coordinator: WithingsCoordinator) -> dict[str, Any] | None:
        if (reading := _last_reading(coordinator)) is None:
            return None
        person = coordinator.data.person(reading)
        return {"measured_at": _time(reading.at), "person": person}

    return WithingsSensorDescription(
        key=key,
        translation_key=key,
        device_class=device_class,
        native_unit_of_measurement=READING_UNITS[key],
        # Otherwise this would be inches of mercury in the United States.
        suggested_unit_of_measurement=READING_UNITS[key] if device_class else None,
        suggested_display_precision=0,
        value=lambda coordinator: getattr(_last_reading(coordinator), key, None),
        attributes=attributes,
    )


def _last_reading(coordinator: WithingsCoordinator) -> Reading | None:
    readings = coordinator.data.readings
    return readings[max(readings)] if readings else None


WATCH = (
    _latest("heart_rate"),
    _latest("heart_rate_variability"),
    _latest("blood_oxygen"),
    _latest("respiratory_rate"),
    _latest("body_temperature", SensorDeviceClass.TEMPERATURE, 1),
    _today("steps"),
    _today("distance", SensorDeviceClass.DISTANCE, 1),
    _today("active_calories", SensorDeviceClass.ENERGY),
    _night("sleep_start", SensorDeviceClass.TIMESTAMP),
    _night("sleep_end", SensorDeviceClass.TIMESTAMP),
    *map(_night, NIGHT_UNITS),
    WithingsSensorDescription(
        key="newest_measurement",
        translation_key="newest_measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda coordinator: _time(coordinator.data.newest),
        always_available=True,
    ),
)
CUFF = (
    _reading("systolic_blood_pressure", SensorDeviceClass.PRESSURE),
    _reading("diastolic_blood_pressure", SensorDeviceClass.PRESSURE),
    _reading("pulse"),
    WithingsSensorDescription(
        key="last_measurement",
        translation_key="last_measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda coordinator: _time(
            getattr(_last_reading(coordinator), "at", None)
        ),
    ),
)
BOTH = (
    WithingsSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda coordinator: coordinator.data.battery,
    ),
    WithingsSensorDescription(
        key="last_read",
        translation_key="last_read",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda coordinator: _time(coordinator.data.last_read),
        always_available=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WithingsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors, and those of a night after the first one."""
    coordinator = entry.runtime_data
    missing = [*(WATCH if coordinator.kind is Kind.WATCH else CUFF), *BOTH]

    @callback
    def async_add() -> None:
        new = [
            description
            for description in missing
            if not description.optional or description.value(coordinator) is not None
        ]
        for description in new:
            missing.remove(description)
        async_add_entities(
            WithingsSensor(coordinator, description) for description in new
        )

    async_add()
    entry.async_on_unload(coordinator.async_add_listener(async_add))


class WithingsSensor(WithingsEntity, SensorEntity):
    """The latest value of its kind."""

    entity_description: WithingsSensorDescription

    @property
    def available(self) -> bool:
        """Return whether a watch has told this in the last days."""
        description = self.entity_description
        return description.always_available or not self.coordinator.overdue(
            description.stream
        )

    @property
    def native_value(self) -> Value:
        """Return the value."""
        return self.entity_description.value(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Say when it was measured, and whose it is."""
        return self.entity_description.attributes(self.coordinator)
