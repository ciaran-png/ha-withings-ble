"""The measurements in Home Assistant's long-term statistics.

A device is read hours or days after it measured, and nothing can be added to
the history of a sensor afterward. The statistics take a value for an hour that
has passed, and replace what they have for it. So reading the same records again
changes nothing.
"""

from collections import defaultdict
from collections.abc import Iterator
from datetime import tzinfo
from statistics import fmean
from typing import NamedTuple

from homeassistant.components.recorder import DOMAIN as RECORDER_DOMAIN
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_list_statistic_ids,
)
from homeassistant.const import (
    UnitOfEnergy,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import (
    DistanceConverter,
    DurationConverter,
    EnergyConverter,
    PressureConverter,
    TemperatureConverter,
)

from .const import DAY_UNITS, DOMAIN, NIGHT_UNITS, READING_UNITS, STREAM_UNITS
from .digest import by_hour, noon
from .memory import Memory

_CONVERTERS = {
    UnitOfEnergy.KILO_CALORIE: EnergyConverter.UNIT_CLASS,
    UnitOfLength.KILOMETERS: DistanceConverter.UNIT_CLASS,
    UnitOfPressure.MMHG: PressureConverter.UNIT_CLASS,
    UnitOfTemperature.CELSIUS: TemperatureConverter.UNIT_CLASS,
    UnitOfTime.HOURS: DurationConverter.UNIT_CLASS,
}


class _Series(NamedTuple):
    """What becomes one statistic."""

    key: str
    unit: str
    # The values that belong to each full hour
    hours: dict[int, list[float]]
    # Of what they are, and whose
    of: str = ""
    person: str | None = None


async def async_count_people(hass: HomeAssistant, device: str) -> int:
    """Return how many people have statistics of a cuff.

    They stay when it is removed. If it is added again, nobody can tell who was
    who, so new people must not go on with the statistics of others.
    """
    if RECORDER_DOMAIN not in hass.config.components:
        return 0
    front = f"{DOMAIN}:{device}_systolic_blood_pressure_"
    people = [
        each["statistic_id"].removeprefix(front)
        for each in await async_list_statistic_ids(hass)
    ]
    return max((int(person) for person in people if person.isdecimal()), default=0)


@callback
def async_write(
    hass: HomeAssistant, device: str, title: str, memory: Memory, zone: tzinfo
) -> None:
    """Write what the memory has. The name is the one that the owner sees."""
    if RECORDER_DOMAIN not in hass.config.components:
        return
    for key, unit, hours, of, person in _series(memory, zone):
        if not hours:
            continue
        whose = "" if person is None else f", {'person ' * person.isdigit()}{person}"
        words = key.replace("_", " ").replace("rem ", "REM ")
        async_add_external_statistics(
            hass,
            StatisticMetaData(
                source=DOMAIN,
                statistic_id=f"{DOMAIN}:{device}_{key}{f'_{person}' if person else ''}",
                name=f"{title} {words}{of}{whose}",
                unit_of_measurement=unit,
                unit_class=_CONVERTERS.get(unit),
                mean_type=StatisticMeanType.ARITHMETIC,
                has_sum=False,
            ),
            [
                StatisticData(
                    start=dt_util.utc_from_timestamp(hour),
                    mean=round(fmean(values), 2),
                    min=min(values),
                    max=max(values),
                )
                for hour, values in hours.items()
            ],
        )


def _series(memory: Memory, zone: tzinfo) -> Iterator[_Series]:
    for key, values in memory.values.items():
        yield _Series(key, STREAM_UNITS[key], by_hour(values))
    for units, of, found in (
        (NIGHT_UNITS, " per night", memory.nights(zone)),
        (DAY_UNITS, " per day", memory.days(zone)),
    ):
        for key, unit in units.items():
            hours = {noon(day, zone): [each[key]] for day, each in found.items()}
            yield _Series(key, unit, hours, of)
    people = defaultdict(list)
    for reading in memory.readings.values():
        people[memory.person(reading)].append(reading)
    for person, readings in people.items():
        for key, unit in READING_UNITS.items():
            values = {each.at: getattr(each, key) for each in readings}
            known = {at: value for at, value in values.items() if value is not None}
            yield _Series(key, unit, by_hour(known), person=person)
