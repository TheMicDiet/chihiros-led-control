"""Development fake devices backed by the real BLE drivers and ``FakeTransport``."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bleak.backends.device import BLEDevice
from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from ..dosing import normalize_pump_count
from ..lib.chihiros_led_control import create_device
from ..lib.chihiros_led_control.devices import (
    ChihirosCo2Controller,
    ChihirosDevice,
    ChihirosDosingPump,
    ChihirosFan,
    ChihirosHeater,
    ChihirosMagStirrer,
)
from ..lib.chihiros_led_control.models import DeviceKind, DeviceModel, DosingPumpSpec, LedSpec
from ..lib.chihiros_led_control.power_profiles import get_power_profile
from ..lib.chihiros_led_control.registry import detect_model
from .simulators import FakeHeaterSimulator, FakeLedSimulator
from .transport import DosingFakeResponder, FakeTransport, FanFakeResponder

if TYPE_CHECKING:
    from ..models import ChihirosData

FAKE_ADDRESS_PREFIX = "FA:CE:C0"
FAKE_DEVICES_ENV = "CHIHIROS_FAKE_DEVICES"

FakeDriver = (
    ChihirosDevice | ChihirosDosingPump | ChihirosMagStirrer | ChihirosHeater | ChihirosCo2Controller | ChihirosFan
)


@dataclass(frozen=True)
class FakeChihirosDeviceInfo:
    """Static fake device metadata resolved from the canonical model registry."""

    address: str
    name: str
    model: DeviceModel


_FAKE_SPECS: tuple[tuple[str, str], ...] = (
    ("01", "DYNW60-fake"),
    ("02", "DYWPRO60-fake"),
    ("03", "DYNA2-fake"),
    ("04", "DYDOSE-fake"),
    ("05", "DYVVD3-fake"),
    ("06", "DYA-fake"),
    ("07", "DYC-fake"),
    ("08", "DYARGB-fake"),
    ("09", "DYREE-fake"),
    ("0A", "DYRGBV-fake"),
    ("0B", "DYSEA-fake"),
    ("0C", "DYONE-fake"),
    ("0D", "DYTWO-fake"),
    ("0E", "DYNLED-fake"),
    ("0F", "DYMIXR-fake"),
    ("10", "DYHET-fake"),
    ("11", "DYPCO2-fake"),
    ("12", "DYAPRCO2-fake"),
    ("13", "DYCO2-fake"),
    ("14", "DYTDOS-fake"),
    ("15", "DYFAN-fake"),
    ("16", "DYNCO2-fake"),
    ("17", "DYNSCO2-fake"),
)

FAKE_DEVICES: tuple[FakeChihirosDeviceInfo, ...] = tuple(
    FakeChihirosDeviceInfo(f"{FAKE_ADDRESS_PREFIX}:00:00:{suffix}", name, detect_model(name))
    for suffix, name in _FAKE_SPECS
)
FAKE_DEVICES_BY_ADDRESS = {device.address: device for device in FAKE_DEVICES}


def fake_devices_enabled() -> bool:
    """Return whether fake devices are enabled for local development."""
    return os.environ.get(FAKE_DEVICES_ENV, "").lower() in {"1", "true", "yes", "on"}


def is_fake_address(address: str) -> bool:
    """Return whether an address belongs to a configured fake device."""
    return address in FAKE_DEVICES_BY_ADDRESS


def iter_enabled_fake_devices(current_addresses: Iterable[str]) -> tuple[FakeChihirosDeviceInfo, ...]:
    """Return fake devices that can be shown in discovery."""
    if not fake_devices_enabled():
        return ()
    configured_addresses = set(current_addresses)
    return tuple(device for device in FAKE_DEVICES if device.address not in configured_addresses)


def _build_fake_transport(info: FakeChihirosDeviceInfo, pump_count: int) -> FakeTransport:
    kind = info.model.device_kind
    if kind is DeviceKind.LED and isinstance(info.model.spec, LedSpec):
        transport = FakeTransport()
        sim = FakeLedSimulator(transport, info.model.spec, power_limited=get_power_profile(info.name) is not None)
        transport.on_frame = sim.on_frame
        transport.after_batch = sim.after_batch
        transport.simulator = sim
        return transport
    if kind is DeviceKind.HEATER:
        transport = FakeTransport()
        heater_sim = FakeHeaterSimulator(transport)
        transport.on_frame = heater_sim.on_frame
        transport.simulator = heater_sim
        return transport
    if kind is DeviceKind.DOSING_PUMP:
        legacy = isinstance(info.model.spec, DosingPumpSpec) and info.model.spec.dydose_8
        dosing = DosingFakeResponder(normalize_pump_count(pump_count), legacy=legacy)
        return FakeTransport(on_frame=dosing.on_frame)
    if kind is DeviceKind.FAN:
        fan = FanFakeResponder()
        return FakeTransport(on_frame=fan.on_frame, simulator=fan)
    return FakeTransport()


def create_fake_device(address: str, pump_count: int = 4) -> FakeDriver:
    """Create a real library driver bound to an in-memory ``FakeTransport``."""
    info = FAKE_DEVICES_BY_ADDRESS[address]
    ble_device = BLEDevice(info.address, info.name, None)
    transport = _build_fake_transport(info, pump_count)
    return create_device(ble_device, transport=transport, clock=dt_util.now)


def fake_simulator(device: object) -> FakeHeaterSimulator | FakeLedSimulator | None:
    """Return the clock-driven simulator attached to a fake driver, if any."""
    transport = getattr(device, "transport", None)
    sim = getattr(transport, "simulator", None) if isinstance(transport, FakeTransport) else None
    return sim if isinstance(sim, (FakeHeaterSimulator, FakeLedSimulator)) else None


def simulated_led_levels(device: object) -> dict[str, int] | None:
    """Return simulated LED channel percentages when backed by ``FakeLedSimulator``."""
    sim = fake_simulator(device)
    return sim.simulated_levels if isinstance(sim, FakeLedSimulator) else None


def async_start_fake_simulation(hass: HomeAssistant, data: ChihirosData) -> Callable[[], None] | None:
    """Restore fake state and start minute-tick simulation when applicable."""
    from ..models import HeaterChihirosData, LedChihirosData

    transport = getattr(data.device, "transport", None)
    if not isinstance(transport, FakeTransport):
        return None
    sim = transport.simulator
    if isinstance(data, HeaterChihirosData) and isinstance(sim, FakeHeaterSimulator):
        sim.async_start_simulation(
            data.coordinator.commanded_mode,
            data.heater_schedule.saved_scenes,
            setting_c=data.device.setting_temperature_celsius,
            power_watts=data.device.power_watts,
        )
        return async_track_time_change(hass, sim.async_advance_minute, second=0)
    if isinstance(data, LedChihirosData) and isinstance(sim, FakeLedSimulator):
        sim.async_start_simulation(data.coordinator.commanded_mode, data.light_schedule)
        return async_track_time_change(hass, sim.async_advance_minute, second=0)
    if isinstance(sim, FanFakeResponder):
        transport.push(sim.telemetry_frame())
    return None


__all__ = [
    "FAKE_ADDRESS_PREFIX",
    "FAKE_DEVICES",
    "FAKE_DEVICES_BY_ADDRESS",
    "FakeChihirosDeviceInfo",
    "FakeHeaterSimulator",
    "FakeLedSimulator",
    "FakeTransport",
    "async_start_fake_simulation",
    "create_fake_device",
    "fake_devices_enabled",
    "fake_simulator",
    "is_fake_address",
    "iter_enabled_fake_devices",
    "simulated_led_levels",
]
