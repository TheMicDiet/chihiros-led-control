"""Translated entity names.

Every entity is named from a short English suffix (the name it has always had,
such as ``Pump 1 dose``). :func:`set_entity_name` maps that suffix to a
translation key, so Home Assistant shows the name in the user's language and
groups a device's entities sensibly: channel entities start with the channel
(``1. pumpa: adagolás``) and the settings of one feature share a prefix
(``Ütemezés: bekapcsolás``). An unknown suffix is used as it is.

``translations/*.json`` are generated from :data:`ENTITY_NAMES` with
``scripts/sync_translations.py``; a test keeps them in step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

LANGUAGES = ("en", "hu")


@dataclass(frozen=True)
class EntityName:
    """One translated entity name: the suffix it replaces, and its names per language."""

    domain: str
    key: str
    suffix: str
    names: tuple[str, str]
    states: dict[str, tuple[str, str]] = field(default_factory=dict)


def _n(
    domain: str, key: str, suffix: str, en: str, hu: str, states: dict[str, tuple[str, str]] | None = None
) -> EntityName:
    return EntityName(domain, key, suffix, (en, hu), states or {})


ENTITY_NAMES: tuple[EntityName, ...] = (
    # Lights: one entity per colour channel, or one RGB(W) entity.
    _n("light", "white", "white", "White", "Fehér"),
    _n("light", "red", "red", "Red", "Piros"),
    _n("light", "green", "green", "Green", "Zöld"),
    _n("light", "blue", "blue", "Blue", "Kék"),
    _n("light", "warm", "warm", "Warm white", "Meleg fehér"),
    _n("light", "rgb", "RGB", "RGB", "RGB"),
    _n("light", "rgbw", "RGBW", "RGBW", "RGBW"),
    # Lamp: mode, feeding light and the schedule written by Home Assistant.
    _n("switch", "schedule", "Schedule", "Schedule", "Ütemezés"),
    _n("switch", "feeding_light", "Feeding light", "Feeding light", "Etetőfény"),
    _n("number", "feeding_light_duration", "Feeding light duration", "Feeding light duration", "Etetőfény: időtartam"),
    _n("time", "schedule_on_time", "Schedule on time", "Schedule on time", "Ütemezés: bekapcsolás"),
    _n("time", "schedule_off_time", "Schedule off time", "Schedule off time", "Ütemezés: kikapcsolás"),
    _n("number", "schedule_brightness", "Schedule brightness", "Schedule brightness", "Ütemezés: fényerő"),
    _n("number", "schedule_ramp", "Schedule ramp", "Schedule ramp", "Ütemezés: felfutás"),
    _n("switch", "schedule_sun", "Schedule follows sun", "Schedule follows sun", "Ütemezés: napkövetés"),
    _n("switch", "acclimatization", "Acclimatization", "Acclimatization", "Szoktatás"),
    _n("number", "acclimatization_start", "Acclimatization start", "Acclimatization start", "Szoktatás: kezdő fényerő"),
    _n("number", "acclimatization_weeks", "Acclimatization weeks", "Acclimatization weeks", "Szoktatás: hetek"),
    _n("switch", "temperature_protection", "Temperature Protection", "Temperature protection", "Hővédelem"),
    _n("switch", "indicator_led", "Indicator LED", "Indicator LED", "Jelző LED"),
    # Shared diagnostics.
    _n("sensor", "firmware_version", "Firmware Version", "Firmware version", "Firmware verzió"),
    _n("sensor", "schedule", "Schedule", "Schedule", "Ütemezés"),
    _n("sensor", "last_notification", "Last Notification", "Last notification", "Utolsó üzenet"),
    # Fan.
    _n("fan", "fan", "Fan", "Fan", "Ventilátor"),
    _n("sensor", "fan_speed", "Fan Speed", "Fan speed", "Ventilátor fordulatszám"),
    _n("sensor", "fan_temperature", "Temperature", "Temperature", "Hőmérséklet"),
    _n(
        "number", "fan_start_temperature", "Fan start temp", "Fan start temperature", "Ventilátor: indulási hőmérséklet"
    ),
    _n("number", "fan_stop_temperature", "Fan stop temp", "Fan stop temperature", "Ventilátor: leállási hőmérséklet"),
    # CO2 controller: independent, numbered schedules after the original row.
    _n("switch", "co2_schedule", "CO2 schedule", "CO2 schedule", "CO2-ütemezés"),
    _n("switch", "co2_schedule_row", "Schedule {period}", "Schedule {period}", "Ütemezés {period}"),
    _n("time", "co2_start", "Start Time", "Start time", "Kezdés"),
    _n("time", "co2_end", "End Time", "End time", "Befejezés"),
    _n(
        "time", "co2_start_row", "Schedule {period} Start Time", "Schedule {period}: start", "Ütemezés {period}: kezdés"
    ),
    _n("time", "co2_end_row", "Schedule {period} End Time", "Schedule {period}: end", "Ütemezés {period}: befejezés"),
    # Heater.
    _n("number", "heater_temperature", "Temperature", "Target temperature", "Célhőmérséklet"),
    _n("number", "heater_power", "Power", "Power", "Teljesítmény"),
    _n(
        "number",
        "heater_protection_temperature",
        "Protection temperature",
        "Protection temperature",
        "Védelmi hőmérséklet",
    ),
    _n(
        "number",
        "heater_calibration_temperature",
        "Calibration temperature",
        "Calibration temperature",
        "Hőmérséklet-kalibráció",
    ),
    _n(
        "switch",
        "heater_automatic_power",
        "Automatic power increase",
        "Automatic power increase",
        "Automatikus teljesítménynövelés",
    ),
    _n("switch", "heater_backlight", "Backlight", "Backlight", "Háttérvilágítás"),
    _n(
        "time",
        "heater_scene_on",
        "Heater scene {scene} on time",
        "Schedule {scene}: on",
        "Ütemezés {scene}: bekapcsolás",
    ),
    _n(
        "time",
        "heater_scene_off",
        "Heater scene {scene} off time",
        "Schedule {scene}: off",
        "Ütemezés {scene}: kikapcsolás",
    ),
    _n(
        "number",
        "heater_scene_temperature",
        "Heater scene {scene} temperature",
        "Schedule {scene}: temperature",
        "Ütemezés {scene}: hőmérséklet",
    ),
    _n("select", "heater_temperature_unit", "Temperature unit", "Temperature unit", "Mértékegység"),
    _n("button", "heater_reset_runtime", "Reset runtime", "Reset runtime", "Üzemidő nullázása"),
    _n("sensor", "heater_alarms", "Alarms", "Alarms", "Riasztások"),
    _n("sensor", "heater_current_temperature", "Current temperature", "Water temperature", "Vízhőmérséklet"),
    _n("sensor", "heater_measured_power", "Measured power", "Measured power", "Mért teljesítmény"),
    _n("sensor", "heater_configured_power", "Configured power", "Configured power", "Beállított teljesítmény"),
    _n("sensor", "heater_runtime", "Heating runtime", "Heating runtime", "Fűtési üzemidő"),
    # Dosing pump: device-wide entities.
    _n("button", "calibrate_pump", "Calibrate pump", "Calibrate pump", "Pumpa kalibrálása"),
    # Dosing pump: per channel. ``{pump}`` is the channel number.
    _n("text", "pump_liquid", "Pump {pump}", "Pump {pump}", "{pump}. pumpa"),
    _n("button", "pump_dose", "Pump {pump} dose", "Pump {pump} dose now", "{pump}. pumpa: adagolás most"),
    _n("number", "pump_dose_volume", "Pump {pump} dose volume", "Pump {pump} dose volume", "{pump}. pumpa: kézi adag"),
    _n("switch", "pump_schedule", "Pump {pump} schedule", "Pump {pump} schedule", "{pump}. pumpa: ütemezés"),
    _n(
        "select",
        "pump_schedule_type",
        "Pump {pump} schedule type",
        "Pump {pump} schedule type",
        "{pump}. pumpa: ütemezés típusa",
        {
            "single": ("Single", "Egyszeri"),
            "auto": ("24 hours", "24 órás"),
            "timer": ("Timer", "Időzítő"),
            "free": ("Custom", "Egyedi"),
        },
    ),
    _n(
        "select",
        "pump_schedule_days",
        "Pump {pump} days",
        "Pump {pump} days",
        "{pump}. pumpa: napok",
        {
            "everyday": ("Every day", "Minden nap"),
            "weekdays": ("Weekdays", "Hétköznap"),
            "weekend": ("Weekend", "Hétvége"),
            "mon_wed_fri": ("Mon, Wed, Fri", "H, Sze, P"),
            "tue_thu_sat": ("Tue, Thu, Sat", "K, Cs, Szo"),
        },
    ),
    _n(
        "number",
        "pump_hourly_minute",
        "Pump {pump} hourly minute",
        "Pump {pump} 24-hour minute",
        "{pump}. pumpa: 24 órás perc",
    ),
    _n(
        "time", "pump_timer_time", "Pump {pump} time {slot}", "Pump {pump} time {slot}", "{pump}. pumpa: időpont {slot}"
    ),
    _n(
        "number",
        "pump_timer_volume",
        "Pump {pump} time {slot} dose",
        "Pump {pump} time {slot} dose",
        "{pump}. pumpa: időpont {slot} mennyiség",
    ),
    _n(
        "time",
        "pump_window_start",
        "Pump {pump} window {window} start",
        "Pump {pump} window {window} start",
        "{pump}. pumpa: ablak {window} kezdete",
    ),
    _n(
        "time",
        "pump_window_end",
        "Pump {pump} window {window} end",
        "Pump {pump} window {window} end",
        "{pump}. pumpa: ablak {window} vége",
    ),
    _n(
        "number",
        "pump_window_count",
        "Pump {pump} window {window} doses",
        "Pump {pump} window {window} doses",
        "{pump}. pumpa: ablak {window} adagszám",
    ),
    _n("time", "pump_dose_time", "Pump {pump} dose time", "Pump {pump} dose time", "{pump}. pumpa: adagolás ideje"),
    _n(
        "number",
        "pump_daily_dose",
        "Pump {pump} daily dose",
        "Pump {pump} daily dose",
        "{pump}. pumpa: napi mennyiség",
    ),
    _n(
        "number",
        "pump_container_size",
        "Pump {pump} container size",
        "Pump {pump} container size",
        "{pump}. pumpa: tartály mérete",
    ),
    _n(
        "number",
        "pump_container_remaining",
        "Pump {pump} container remaining",
        "Pump {pump} container remaining",
        "{pump}. pumpa: tartály maradék",
    ),
    _n(
        "button",
        "pump_container_refilled",
        "Pump {pump} container refilled",
        "Pump {pump} container refilled",
        "{pump}. pumpa: feltöltöttem",
    ),
    _n(
        "sensor",
        "pump_container_lasts",
        "Pump {pump} container lasts",
        "Pump {pump} container lasts",
        "{pump}. pumpa: tartály elég még",
    ),
    _n(
        "sensor", "pump_dosed_today", "Pump {pump} dosed today", "Pump {pump} dosed today", "{pump}. pumpa: ma adagolva"
    ),
    _n(
        "sensor", "pump_total", "Pump {pump} total ml", "Pump {pump} dosed in total", "{pump}. pumpa: összesen adagolva"
    ),
    _n(
        "sensor",
        "pump_schedule_mode",
        "Pump {pump} schedule mode",
        "Pump {pump} schedule mode",
        "{pump}. pumpa: ütemezés módja",
        {
            "single": ("Single", "Egyszeri"),
            "auto": ("Auto", "Automatikus"),
            "timer": ("Timer", "Időzítő"),
            "free": ("Free", "Szabad"),
            "inactive": ("Inactive", "Kikapcsolva"),
        },
    ),
    _n(
        "sensor",
        "pump_ha_doses_today",
        "Pump {pump} HA manual doses today",
        "Pump {pump} HA manual doses today",
        "{pump}. pumpa: HA kézi adag ma",
    ),
    _n(
        "sensor",
        "pump_ha_dose_total",
        "Pump {pump} HA manual dose total",
        "Pump {pump} HA manual dose total",
        "{pump}. pumpa: HA kézi adag összesen",
    ),
    _n(
        "sensor",
        "pump_ha_dose_cycles",
        "Pump {pump} HA manual dose cycles",
        "Pump {pump} HA manual dose cycles",
        "{pump}. pumpa: HA kézi adagolások",
    ),
    _n(
        "sensor",
        "pump_last_calibration",
        "Pump {pump} last calibration",
        "Pump {pump} last calibration",
        "{pump}. pumpa: utolsó kalibrálás",
    ),
    # Magnetic stirrer: per channel.
    _n("switch", "stir_channel", "Stir channel {channel}", "Stir channel {channel}", "{channel}. keverő"),
    _n(
        "number",
        "stir_speed",
        "Stir channel {channel} speed",
        "Stir channel {channel} speed",
        "{channel}. keverő: sebesség",
    ),
    _n(
        "number",
        "stir_pre_run",
        "Stir channel {channel} pre-run",
        "Stir channel {channel} pre-run",
        "{channel}. keverő: előfutás",
    ),
)


def _pattern(suffix: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", suffix)
    regex = "".join(re.escape(part) if index % 2 == 0 else f"(?P<{part}>\\d+)" for index, part in enumerate(parts))
    return re.compile(regex, re.IGNORECASE)


_LOOKUP: dict[str, list[tuple[re.Pattern[str], EntityName]]] = {}
for _name in ENTITY_NAMES:
    _LOOKUP.setdefault(_name.domain, []).append((_pattern(_name.suffix), _name))


def entity_domain(entity: object) -> str | None:
    """Return the entity platform an entity object belongs to."""
    # Imported here so the translation sync script can load this module without Home Assistant.
    from homeassistant.components.button import ButtonEntity  # noqa: PLC0415
    from homeassistant.components.fan import FanEntity  # noqa: PLC0415
    from homeassistant.components.light import LightEntity  # noqa: PLC0415
    from homeassistant.components.number import NumberEntity  # noqa: PLC0415
    from homeassistant.components.select import SelectEntity  # noqa: PLC0415
    from homeassistant.components.sensor import SensorEntity  # noqa: PLC0415
    from homeassistant.components.switch import SwitchEntity  # noqa: PLC0415
    from homeassistant.components.text import TextEntity  # noqa: PLC0415
    from homeassistant.components.time import TimeEntity  # noqa: PLC0415

    domains: tuple[tuple[type, str], ...] = (
        (LightEntity, "light"),
        (FanEntity, "fan"),
        (SelectEntity, "select"),
        (SwitchEntity, "switch"),
        (NumberEntity, "number"),
        (TimeEntity, "time"),
        (TextEntity, "text"),
        (ButtonEntity, "button"),
        (SensorEntity, "sensor"),
    )
    return next((domain for base, domain in domains if isinstance(entity, base)), None)


def find_entity_name(domain: str | None, suffix: str) -> tuple[EntityName, dict[str, str]] | None:
    """Return the translated name for a suffix on a platform, with its placeholders."""
    for pattern, name in _LOOKUP.get(domain or "", ()):
        if match := pattern.fullmatch(suffix):
            return name, match.groupdict()
    return None


def set_entity_name(entity: Any, suffix: str) -> None:
    """Name an entity from its English suffix through a translation key when one exists."""
    entity._attr_has_entity_name = True
    entity.chihiros_label = suffix
    if (found := find_entity_name(entity_domain(entity), suffix)) is None:
        entity._attr_name = suffix
        return
    name, placeholders = found
    entity._attr_translation_key = name.key
    if placeholders:
        entity._attr_translation_placeholders = placeholders


def translation_entities(language: str) -> dict[str, dict[str, Any]]:
    """Return the ``entity`` section of a translation file."""
    index = LANGUAGES.index(language)
    section: dict[str, dict[str, Any]] = {}
    for name in ENTITY_NAMES:
        entry: dict[str, Any] = {"name": name.names[index]}
        if name.states:
            entry["state"] = {state: labels[index] for state, labels in name.states.items()}
        existing = section.setdefault(name.domain, {}).setdefault(name.key, entry)
        if existing != entry:
            raise ValueError(f"Conflicting translations for {name.domain}.{name.key}")
    return section
