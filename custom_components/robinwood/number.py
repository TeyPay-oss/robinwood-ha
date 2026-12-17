"""Kesselsolltemperatur (Thermostat des Kessels) einstellen."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import RobinWoodConfigEntry
from .const import P_THERMOSTAT, P_THERMOSTAT_MAX, P_THERMOSTAT_MIN
from .entity import RobinWoodEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: RobinWoodConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coord = entry.runtime_data
    # Nur anlegen, wenn der Ofen die Solltemperatur als Einstellwert meldet (nicht jeder Ofen hat einen Kessel)
    if coord.is_writable(P_THERMOSTAT):
        async_add_entities([RWBoilerSetpoint(coord)])


def setpoint_range(lo, hi) -> tuple[int, int] | None:
    """Grenzen der Solltemperatur, so wie der Ofen sie meldet; None, wenn sie fehlen oder unsinnig sind."""
    try:
        lo, hi = int(lo), int(hi)
    except (TypeError, ValueError):
        return None
    if lo >= hi:
        return None
    return lo, hi


class RWBoilerSetpoint(RobinWoodEntity, NumberEntity):
    """Solltemperatur des Kessels (Parameter 20180).

    Der Bereich kommt vom Ofen selbst (20005/20006, wie im Menü am Ofen); ohne diese Grenzen
    bleibt die Entität nicht verfügbar, statt einen Bereich zu raten.
    """

    _attr_name = "Kesselsolltemperatur"
    _attr_icon = "mdi:thermometer-water"
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "kesselsolltemperatur")

    @property
    def value(self) -> float | None:
        # RobinWoodEntity.value() (Methode) würde NumberEntity.value überdecken, aus dem HA den Zustand liest
        return NumberEntity.value.fget(self)

    def _get(self, pid: str):
        # Werte direkt aus den Daten, weil "value" hier die Zustands-Eigenschaft von NumberEntity ist
        data = self.coordinator.data
        return None if data is None else data.get(pid)

    def _range(self) -> tuple[int, int] | None:
        return setpoint_range(self._get(P_THERMOSTAT_MIN), self._get(P_THERMOSTAT_MAX))

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.is_writable(P_THERMOSTAT)
            and self._range() is not None
        )

    @property
    def native_value(self):
        return self._get(P_THERMOSTAT)

    @property
    def native_min_value(self) -> float:
        r = self._range()
        return r[0] if r else 0

    @property
    def native_max_value(self) -> float:
        r = self._range()
        return r[1] if r else 100

    async def async_set_native_value(self, value: float) -> None:
        r = self._range()
        if r is None:
            raise HomeAssistantError("Der Ofen meldet keine Grenzen für die Solltemperatur.")
        target = int(round(value))
        if not r[0] <= target <= r[1]:
            raise HomeAssistantError(f"Solltemperatur {target} °C liegt außerhalb {r[0]}–{r[1]} °C.")
        await self.coordinator.async_write(P_THERMOSTAT, target)
