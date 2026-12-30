"""Names and units shared by the parts of the integration."""

from homeassistant.const import (
    PERCENTAGE,
    Platform,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)

from .protocol import Kind

DOMAIN = "withings_ble"
PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]
NAMES = {Kind.WATCH: "ScanWatch 2", Kind.CUFF: "BPM Connect"}

CONF_KEY = "key"
# The maker's number for the model, see Kind
CONF_MODEL = "model"

BPM = "bpm"
STEPS = "steps"

# What a watch measures now and then
STREAM_UNITS = {
    "heart_rate": BPM,
    "heart_rate_variability": UnitOfTime.MILLISECONDS,
    "blood_oxygen": PERCENTAGE,
    "respiratory_rate": "breaths/min",
    "body_temperature": UnitOfTemperature.CELSIUS,
}
# What a reading of a cuff has
READING_UNITS = {
    "systolic_blood_pressure": UnitOfPressure.MMHG,
    "diastolic_blood_pressure": UnitOfPressure.MMHG,
    "pulse": BPM,
}
# What there is for each night
NIGHT_UNITS = {
    "time_asleep": UnitOfTime.HOURS,
    "deep_sleep": UnitOfTime.HOURS,
    "light_sleep": UnitOfTime.HOURS,
    "rem_sleep": UnitOfTime.HOURS,
    "awake": UnitOfTime.HOURS,
}
# What a watch counts from midnight on
DAY_UNITS = {
    "steps": STEPS,
    "distance": UnitOfLength.KILOMETERS,
    "active_calories": UnitOfEnergy.KILO_CALORIE,
}

PROJECT_URL = "https://github.com/ciaran-png/ha-withings-ble"
KEY_URL = f"{PROJECT_URL}/blob/main/docs/key.md"
