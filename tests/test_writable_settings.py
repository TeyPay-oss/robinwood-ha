"""Tests for the writable settings added to robinwood (boiler setpoint, power parameter, write service).

Runs against a fake 4Heat module (asyncio TCP server) that answers like the Medvedja boiler
(SEL list incl. B20180/B20005/B20006/B20810/B20211). Nothing here talks to a real stove.

Run from the repository root:
  pip install pytest-homeassistant-custom-component
  PYTHONPATH=. pytest -q -o asyncio_mode=auto tests/
"""

from __future__ import annotations

import asyncio
import json

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.robinwood.api as api
from custom_components.robinwood.const import DOMAIN

MEDVEDJA = {
    "30001": ("J", 0),
    "30002": ("J", 0),
    "30005": ("J", 18),
    "20810": ("B", 6),
    "30012": ("J", 11),
    "30015": ("J", 0),
    "30017": ("J", 11),
    "20180": ("B", 75),
    "20211": ("B", 5),
    "20005": ("B", 50),
    "20006": ("B", 85),
}
INFO = {"30025": 0, "30008": 0, "50010": 0, "30011": 110}

NUMBER = "number.pelletofen_kesselsolltemperatur"
SELECT = "select.pelletofen_verbrennungsleistung"


class FakeModule:
    """One request per connection, like the real module."""

    def __init__(self, values: dict) -> None:
        self.values = dict(values)
        self.writes: list[tuple[str, int]] = []
        self.port = 0

    def value(self, pid: str) -> int:
        return self.values[pid][1]

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        req = json.loads((await reader.read(4096)).decode())
        if req[0] == "SEL":
            codes = [f"{m}{pid}{v:012d}" for pid, (m, v) in self.values.items()]
            resp = ["SEL", str(len(codes)), *codes]
        else:
            out = []
            for code in req[2:]:
                marker, pid, raw = code[0], code[1:6], code[6:]
                known = self.values.get(pid)
                if marker == "I":
                    if pid in INFO:
                        out.append(f"J{pid}{INFO[pid]:012d}")
                    elif known:
                        out.append(f"J{pid}{known[1]:012d}")
                elif marker == "A" and known and known[0] == "B":
                    out.append(f"B{pid}{known[1]:012d}")
                elif marker == "B" and known and known[0] == "B":
                    self.values[pid] = ("B", int(raw))
                    self.writes.append((pid, int(raw)))
                    out.append(f"A{pid}{int(raw):012d}")
                elif marker == "J" and pid in ("30253", "30254", "30255"):
                    self.writes.append((pid, int(raw)))
            resp = ["SEC", str(len(out)), *out]
        writer.write(json.dumps(resp, separators=(",", ":")).encode())
        await writer.drain()
        writer.close()


@pytest.fixture(autouse=True)
def fast(monkeypatch, enable_custom_integrations):
    monkeypatch.setattr(api, "SEND_DELAY", 0)
    monkeypatch.setattr(api, "PAUSE_BETWEEN", 0)


async def start(values: dict) -> tuple[FakeModule, asyncio.Server]:
    fake = FakeModule(values)
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
    fake.port = server.sockets[0].getsockname()[1]
    return fake, server


async def setup(hass: HomeAssistant, fake: FakeModule, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Robin Wood Pelletofen",
        data={"host": "127.0.0.1", "port": fake.port},
        options=options or {},
        unique_id=f"127.0.0.1:{fake.port}",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def stop(hass: HomeAssistant, entry: MockConfigEntry, server: asyncio.Server) -> None:
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    server.close()
    await server.wait_closed()


async def test_setpoint_number_uses_stove_limits(hass: HomeAssistant, socket_enabled) -> None:
    fake, server = await start(MEDVEDJA)
    entry = await setup(hass, fake)
    st = hass.states.get(NUMBER)
    assert st is not None and float(st.state) == 75
    assert st.attributes["min"] == 50 and st.attributes["max"] == 85 and st.attributes["step"] == 1
    assert st.attributes["unit_of_measurement"] == "°C"

    await hass.services.async_call("number", "set_value", {"entity_id": NUMBER, "value": 70}, blocking=True)
    assert fake.value("20180") == 70
    assert float(hass.states.get(NUMBER).state) == 70

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("number", "set_value", {"entity_id": NUMBER, "value": 90}, blocking=True)
    assert fake.value("20180") == 70
    await stop(hass, entry, server)


async def test_no_setpoint_entity_without_20180(hass: HomeAssistant, socket_enabled) -> None:
    values = {k: v for k, v in MEDVEDJA.items() if k != "20180"}
    fake, server = await start(values)
    entry = await setup(hass, fake)
    assert hass.states.get(NUMBER) is None
    await stop(hass, entry, server)


async def test_setpoint_unavailable_without_limits(hass: HomeAssistant, socket_enabled) -> None:
    values = {k: v for k, v in MEDVEDJA.items() if k not in ("20005", "20006")}
    fake, server = await start(values)
    entry = await setup(hass, fake)
    assert hass.states.get(NUMBER).state == "unavailable"
    await stop(hass, entry, server)


async def test_write_service(hass: HomeAssistant, socket_enabled) -> None:
    fake, server = await start(MEDVEDJA)
    entry = await setup(hass, fake)
    resp = await hass.services.async_call(
        DOMAIN, "parameter_schreiben", {"parameter": 20180, "wert": 72}, blocking=True, return_response=True
    )
    assert resp == {"parameter": "20180", "alt": 75, "neu": 72}
    assert fake.value("20180") == 72
    # limits may move, but keep min < max
    await hass.services.async_call(DOMAIN, "parameter_schreiben", {"parameter": 20006, "wert": 80}, blocking=True)
    assert fake.value("20006") == 80
    await stop(hass, entry, server)


@pytest.mark.parametrize(
    ("parameter", "wert"),
    [
        (30017, 5),  # info value (J), not a setting
        (20212, 1),  # not reported in SEL at all
        (20180, 99),  # outside the stove's 50-85
        (20005, 90),  # lower limit above the upper limit
        (20006, 40),  # upper limit below the lower limit
    ],
)
async def test_write_service_refuses(hass: HomeAssistant, socket_enabled, parameter, wert) -> None:
    fake, server = await start(MEDVEDJA)
    entry = await setup(hass, fake)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "parameter_schreiben", {"parameter": parameter, "wert": wert}, blocking=True
        )
    assert fake.writes == []
    await stop(hass, entry, server)


async def test_power_select_default_unchanged(hass: HomeAssistant, socket_enabled) -> None:
    """Without the option the select keeps using 20813, which this boiler does not have."""
    fake, server = await start(MEDVEDJA)
    entry = await setup(hass, fake)
    assert hass.states.get(SELECT).state == "unavailable"
    await stop(hass, entry, server)


async def test_power_parameter_option(hass: HomeAssistant, socket_enabled) -> None:
    fake, server = await start(MEDVEDJA)
    entry = await setup(hass, fake)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "scan_interval": 30, "power_parameter": "30017"}
    )
    assert result["errors"] == {"power_parameter": "parameter_not_writable"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "scan_interval": 30, "power_parameter": "20x10"}
    )
    assert result["errors"] == {"power_parameter": "invalid_parameter"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"host": "127.0.0.1", "scan_interval": 30, "power_parameter": "20810"}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["power_parameter"] == "20810"

    st = hass.states.get(SELECT)
    assert st.state == "Auto"  # 6 with 5 levels
    assert st.attributes["options"] == ["P1", "P2", "P3", "P4", "P5", "Auto"]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": "P3"}, blocking=True
    )
    assert fake.value("20810") == 3
    assert hass.states.get(SELECT).state == "P3"
    assert hass.states.get("sensor.pelletofen_verbrennungsleistung_eingestellt").state == "P3"
    await stop(hass, entry, server)
