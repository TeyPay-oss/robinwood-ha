"""Robin Wood Pelletofen über das 4Heat-WLAN-Modul (lokal)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
import voluptuous as vol

from .api import FourHeatClient
from .api import FourHeatError
from .const import DEFAULT_PORT, DOMAIN, P_THERMOSTAT, P_THERMOSTAT_MAX, P_THERMOSTAT_MIN
from .coordinator import RobinWoodCoordinator

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

type RobinWoodConfigEntry = ConfigEntry[RobinWoodCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: RobinWoodConfigEntry) -> bool:
    client = FourHeatClient(entry.data[CONF_HOST], entry.data.get(CONF_PORT, DEFAULT_PORT))
    coordinator = RobinWoodCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    _register_services(hass)
    return True


READ_SCHEMA = vol.Schema(
    {
        vol.Required("start"): vol.All(vol.Coerce(int), vol.Range(min=10000, max=69999)),
        vol.Optional("ende"): vol.All(vol.Coerce(int), vol.Range(min=10000, max=69999)),
        vol.Optional("nur_treffer", default=True): bool,
    }
)

WRITE_SCHEMA = vol.Schema(
    {
        vol.Required("parameter"): vol.All(vol.Coerce(int), vol.Range(min=10000, max=69999)),
        vol.Required("wert"): vol.All(vol.Coerce(int), vol.Range(min=0, max=999_999_999_999)),
    }
)


def check_write(coord: RobinWoodCoordinator, pid: str, value: int) -> None:
    """Schreiben nur auf Einstellwerte, die das Modul selbst meldet, und nur in sich stimmig.

    Die Solltemperatur bleibt in den Grenzen des Ofens, die Grenzen behalten min < Sollwert-Bereich < max.
    """
    if not coord.is_writable(pid):
        raise HomeAssistantError(
            f"Parameter {pid} wird vom Modul nicht als Einstellwert (B) gemeldet – Schreiben abgelehnt."
        )
    if pid.startswith("5"):
        # 5xxxx sind Dezimalwerte (x100); das Rücklesen in async_write vergleicht ganze Zahlen
        raise HomeAssistantError(f"Parameter {pid} ist ein Dezimalwert – Schreiben nicht unterstützt.")
    data = coord.data
    lo, hi = data.get(P_THERMOSTAT_MIN), data.get(P_THERMOSTAT_MAX)
    if pid == P_THERMOSTAT and lo is not None and hi is not None and not lo <= value <= hi:
        raise HomeAssistantError(f"Solltemperatur {value} liegt außerhalb {lo}–{hi}.")
    if pid == P_THERMOSTAT_MIN and hi is not None and value >= hi:
        raise HomeAssistantError(f"Untere Grenze {value} muss kleiner als die obere Grenze {hi} sein.")
    if pid == P_THERMOSTAT_MAX and lo is not None and value <= lo:
        raise HomeAssistantError(f"Obere Grenze {value} muss größer als die untere Grenze {lo} sein.")


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "parameter_lesen"):
        return

    async def _read(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("Kein Pelletofen eingerichtet")
        client: FourHeatClient = entries[0].runtime_data.client
        start = call.data["start"]
        end = call.data.get("ende", start)
        if end < start or end - start > 200:
            raise HomeAssistantError("Bereich ungültig (max. 200 Parameter pro Aufruf)")
        pids = [f"{n:05d}" for n in range(start, end + 1)]
        found: dict[str, float | int | None] = {}
        for i in range(0, len(pids), 8):
            chunk = pids[i : i + 8]
            try:
                found.update(await client.read_codes(chunk))
            except FourHeatError:
                # Einzeln nachfassen, falls ein Parameter den Block stört
                for pid in chunk:
                    try:
                        found.update(await client.read_codes([pid]))
                    except FourHeatError:
                        found[pid] = None
        if call.data["nur_treffer"]:
            found = {k: v for k, v in found.items() if v is not None}
        return {"werte": found}

    hass.services.async_register(
        DOMAIN,
        "parameter_lesen",
        _read,
        schema=READ_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def _write(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("Kein Pelletofen eingerichtet")
        coord: RobinWoodCoordinator = entries[0].runtime_data
        pid = f"{call.data['parameter']:05d}"
        value = call.data["wert"]
        check_write(coord, pid, value)
        old = coord.data.get(pid)
        # schreibt und prüft per Rücklesen, ob der Ofen den Wert übernommen hat
        await coord.async_write(pid, value)
        return {"parameter": pid, "alt": old, "neu": value}

    hass.services.async_register(
        DOMAIN,
        "parameter_schreiben",
        _write,
        schema=WRITE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


async def _async_reload(hass: HomeAssistant, entry: RobinWoodConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RobinWoodConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
