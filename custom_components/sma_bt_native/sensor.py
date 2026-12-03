from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, UnitOfElectricCurrent, UnitOfElectricPotential, UnitOfEnergy, UnitOfPower, UnitOfTemperature, UnitOfTime, UnitOfFrequency
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    BINARY_SENSOR_CONNECTED,
    DOMAIN,
    SENSOR_AC_POWER,
    SENSOR_ENERGY_TODAY,
    SENSOR_ENERGY_TOTAL,
    SENSOR_FEED_IN_TIME,
    SENSOR_OPERATION_TIME,
    SENSOR_BLUETOOTH_SIGNAL,
    SENSOR_MPPT1_POWER,
    SENSOR_MPPT2_POWER,
    SENSOR_DC_TOTAL_POWER,
    SENSOR_STATUS,
    SENSOR_EFFICIENCY,
    SENSOR_TEMPERATURE,
    SENSOR_GRID_FREQUENCY,
    SENSOR_MPPT1_VOLTAGE,
    SENSOR_MPPT2_VOLTAGE,
    SENSOR_MPPT1_CURRENT,
    SENSOR_MPPT2_CURRENT,
    SENSOR_GRID_VOLTAGE,
    SENSOR_GRID_CURRENT,
    SENSOR_AC_POWER_L1,
    SENSOR_MAX_AC_POWER,
    SENSOR_DEVICE_STATUS,
    SENSOR_GRID_RELAY,
)
from .device import get_device_info
from .protocol import DEVICE_STATUS_TAGS, GRID_RELAY_TAGS

SENSORS = {
    SENSOR_AC_POWER: {
        "name": "SMA AC Power",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_ENERGY_TODAY: {
        "name": "SMA Energy Today",
        "unit": UnitOfEnergy.KILO_WATT_HOUR,
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": None,
    },
    SENSOR_ENERGY_TOTAL: {
        "name": "SMA Energy Total",
        "unit": UnitOfEnergy.KILO_WATT_HOUR,
        "device_class": SensorDeviceClass.ENERGY,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": None,
    },
    SENSOR_OPERATION_TIME: {
        "name": "SMA Operation Time",
        "unit": UnitOfTime.HOURS,
        "device_class": SensorDeviceClass.DURATION,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": "mdi:clock-outline",
    },
    SENSOR_FEED_IN_TIME: {
        "name": "SMA Feed-In Time",
        "unit": UnitOfTime.HOURS,
        "device_class": SensorDeviceClass.DURATION,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "icon": "mdi:transmission-tower-export",
    },
    SENSOR_BLUETOOTH_SIGNAL: {
        "name": "SMA Bluetooth Signal",
        "unit": PERCENTAGE,
        "device_class": None,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:bluetooth",
    },
    SENSOR_TEMPERATURE: {
        "name": "SMA Inverter Temperature",
        "unit": UnitOfTemperature.CELSIUS,
        "device_class": SensorDeviceClass.TEMPERATURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_MPPT1_POWER: {
        "name": "SMA MPPT1 Power",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:solar-power",
    },
    SENSOR_MPPT2_POWER: {
        "name": "SMA MPPT2 Power",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:solar-power",
    },
    SENSOR_DC_TOTAL_POWER: {
        "name": "SMA DC Total Power",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:solar-panel",
    },

    SENSOR_GRID_FREQUENCY: {
        "name": "SMA Grid Frequency",
        "unit": UnitOfFrequency.HERTZ,
        "device_class": SensorDeviceClass.FREQUENCY,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:sine-wave",
    },
    SENSOR_MPPT1_VOLTAGE: {
        "name": "SMA MPPT1 Voltage",
        "unit": UnitOfElectricPotential.VOLT,
        "device_class": SensorDeviceClass.VOLTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_MPPT2_VOLTAGE: {
        "name": "SMA MPPT2 Voltage",
        "unit": UnitOfElectricPotential.VOLT,
        "device_class": SensorDeviceClass.VOLTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_MPPT1_CURRENT: {
        "name": "SMA MPPT1 Current",
        "unit": UnitOfElectricCurrent.AMPERE,
        "device_class": SensorDeviceClass.CURRENT,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_MPPT2_CURRENT: {
        "name": "SMA MPPT2 Current",
        "unit": UnitOfElectricCurrent.AMPERE,
        "device_class": SensorDeviceClass.CURRENT,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_GRID_VOLTAGE: {
        "name": "SMA Grid Voltage",
        "unit": UnitOfElectricPotential.VOLT,
        "device_class": SensorDeviceClass.VOLTAGE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_GRID_CURRENT: {
        "name": "SMA Grid Current",
        "unit": UnitOfElectricCurrent.AMPERE,
        "device_class": SensorDeviceClass.CURRENT,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_AC_POWER_L1: {
        "name": "SMA AC Power L1",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_MAX_AC_POWER: {
        "name": "SMA Max AC Power",
        "unit": UnitOfPower.WATT,
        "device_class": SensorDeviceClass.POWER,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": None,
    },
    SENSOR_DEVICE_STATUS: {
        "name": "SMA Device Status",
        "unit": None,
        "device_class": SensorDeviceClass.ENUM,
        "state_class": None,
        "icon": "mdi:heart-pulse",
        "options": list(DEVICE_STATUS_TAGS.values()),
    },
    SENSOR_GRID_RELAY: {
        "name": "SMA Grid Relay",
        "unit": None,
        "device_class": SensorDeviceClass.ENUM,
        "state_class": None,
        "icon": "mdi:electric-switch",
        "options": list(GRID_RELAY_TAGS.values()),
    },
    SENSOR_STATUS: {
        "name": "SMA Status",
        "unit": None,
        "device_class": None,
        "state_class": None,
        "icon": "mdi:solar-power-variant",
    },
    SENSOR_EFFICIENCY: {
        "name": "SMA Efficiency",
        "unit": PERCENTAGE,
        "device_class": None,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:percent",
    },
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SMABluetoothSensor(coordinator, entry, key, desc) for key, desc in SENSORS.items()])


def _status_from_data(data):
    """Return a user-friendly inverter status derived from available data."""
    if not data or not data.get(BINARY_SENSOR_CONNECTED):
        return "Offline"

    ac_power = data.get(SENSOR_AC_POWER)
    if ac_power is not None and ac_power > 0:
        return "Producing"

    return "Sleeping"


class SMABluetoothSensor(CoordinatorEntity, SensorEntity):
    def __init__(self, coordinator, entry, key, desc):
        super().__init__(coordinator)
        self._entry = entry
        self._key = key
        self._attr_name = desc["name"]
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_native_unit_of_measurement = desc["unit"]
        self._attr_device_class = desc["device_class"]
        self._attr_state_class = desc["state_class"]
        self._attr_icon = desc["icon"]
        self._attr_options = desc.get("options")

    @property
    def native_value(self):
        if self._key == SENSOR_STATUS:
            return _status_from_data(self.coordinator.data)

        return None if not self.coordinator.data else self.coordinator.data.get(self._key)

    @property
    def device_info(self):
        return get_device_info(self._entry, self.coordinator)
