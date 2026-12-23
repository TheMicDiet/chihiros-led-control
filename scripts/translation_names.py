"""Entity translation catalog for ``scripts/sync_translations.py``.

Entities declare their Home Assistant translation keys and placeholders directly.
Only the generator imports this catalog.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LANGUAGES = ("en", "hu", "de")


@dataclass(frozen=True)
class EntityName:
    """Names and optional select or sensor states for a Home Assistant translation key."""

    domain: str
    key: str
    names: tuple[str, str, str]
    states: dict[str, tuple[str, str, str]] = field(default_factory=dict)


def _n(
    domain: str, key: str, en: str, hu: str, de: str, states: dict[str, tuple[str, str, str]] | None = None
) -> EntityName:
    return EntityName(domain, key, (en, hu, de), states or {})


ENTITY_NAMES: tuple[EntityName, ...] = (
    # Lights: one entity per colour channel, or one RGB(W) entity.
    _n("light", "white", "White", "Fehér", "Weiß"),
    _n("light", "red", "Red", "Piros", "Rot"),
    _n("light", "green", "Green", "Zöld", "Grün"),
    _n("light", "blue", "Blue", "Kék", "Blau"),
    _n("light", "warm", "Warm white", "Meleg fehér", "Warmweiß"),
    _n("light", "rgb", "RGB", "RGB", "RGB"),
    _n("light", "rgbw", "RGBW", "RGBW", "RGBW"),
    # Lamp: run the device's program or explicitly replace it with a new scene.
    _n("switch", "auto_mode", "Schedule", "Ütemezés", "Beleuchtungsplan"),
    _n("switch", "temporary_light", "Temporary light", "Ideiglenes világítás", "Temporäres Licht"),
    _n(
        "number",
        "temporary_brightness",
        "Brightness for temporary light",
        "Fényerő ideiglenes világításkor",
        "Helligkeit für temporäres Licht",
    ),
    _n(
        "number",
        "temporary_minutes",
        "Duration of temporary light",
        "Időtartam ideiglenes világításkor",
        "Dauer des temporären Lichts",
    ),
    _n("switch", "acclimatization", "Acclimatization", "Fényhez szoktatás", "Akklimatisierung"),
    _n(
        "number",
        "acclim_start",
        "Starting level for acclimatization",
        "Kezdő fényerő fényhez szoktatáskor",
        "Starthelligkeit für die Akklimatisierung",
    ),
    _n(
        "number",
        "acclim_weeks",
        "Weeks to full brightness",
        "Hetek a teljes fényerőig",
        "Wochen bis zur vollen Helligkeit",
    ),
    _n(
        "button",
        "replace_light_schedule",
        "Replace light schedule",
        "Világítás átütemezése",
        "Beleuchtungsplan ersetzen",
    ),
    _n(
        "select",
        "curve_channel",
        "Curve draft channel",
        "Görbetervezet csatornája",
        "Kanal des Kurvenentwurfs",
        {
            "white": ("White", "Fehér", "Weiß"),
            "red": ("Red", "Piros", "Rot"),
            "green": ("Green", "Zöld", "Grün"),
            "blue": ("Blue", "Kék", "Blau"),
            "warm": ("Warm white", "Meleg fehér", "Warmweiß"),
        },
    ),
    _n("select", "curve_point", "Curve draft point", "Görbetervezet pontja", "Punkt des Kurvenentwurfs"),
    _n(
        "number",
        "curve_minutes",
        "Curve point minutes from midnight",
        "Görbepont: éjfél óta eltelt perc",
        "Kurvenpunkt: Minuten seit Mitternacht",
    ),
    _n("number", "curve_level", "Curve point brightness", "Görbepont fényereje", "Helligkeit des Kurvenpunkts"),
    _n("button", "curve_add", "Add curve draft point", "Görbepont hozzáadása", "Punkt zum Kurvenentwurf hinzufügen"),
    _n(
        "button",
        "curve_remove",
        "Remove curve draft point",
        "Görbepont eltávolítása",
        "Punkt aus Kurvenentwurf entfernen",
    ),
    _n(
        "button",
        "curve_restore",
        "Use last sent curve",
        "Az utoljára küldött görbe használata",
        "Zuletzt gesendete Kurve verwenden",
    ),
    _n(
        "button",
        "curve_apply",
        "Replace and enable light curve",
        "Fénygörbe cseréje és bekapcsolása",
        "Lichtkurve ersetzen und aktivieren",
    ),
    _n("time", "schedule_on_time", "Schedule on time", "Ütemezés: bekapcsolás", "Einschaltzeit im Beleuchtungsplan"),
    _n("time", "schedule_off_time", "Schedule off time", "Ütemezés: kikapcsolás", "Ausschaltzeit im Beleuchtungsplan"),
    _n("number", "schedule_brightness", "Schedule brightness", "Ütemezés: fényerő", "Helligkeit im Beleuchtungsplan"),
    _n("number", "schedule_ramp", "Schedule ramp", "Ütemezés: felfutás", "Dimmzeit im Beleuchtungsplan"),
    _n("switch", "temperature_protection", "Temperature protection", "Hővédelem", "Überhitzungsschutz"),
    _n("switch", "indicator_led", "Indicator LED", "Jelző LED", "Status-LED"),
    # Shared diagnostics.
    _n("sensor", "firmware_version", "Firmware version", "Firmware verzió", "Firmware-Version"),
    _n("sensor", "schedule", "Reported schedule", "Jelentett ütemezés", "Gemeldeter Beleuchtungsplan"),
    _n("sensor", "last_schedule_sent", "Last sent by HA", "A HA utolsó ütemezési írása", "Zuletzt von HA gesendet"),
    _n("sensor", "last_notification", "Last notification", "Utolsó üzenet", "Letzte Meldung"),
    _n(
        "sensor",
        "co2_temporary_override",
        "CO2 temporary override",
        "CO2 ideiglenes felülbírálás",
        "Temporäre CO2-Übersteuerung",
    ),
    # Fan.
    _n("fan", "fan", "Fan", "Ventilátor", "Lüfter"),
    _n("sensor", "fan_speed", "Fan speed", "Ventilátor fordulatszám", "Lüfterdrehzahl"),
    _n("sensor", "fan_temperature", "Temperature", "Hőmérséklet", "Temperatur"),
    _n(
        "sensor",
        "fan_ambient_temperature",
        "Ambient temperature",
        "Környezeti hőmérséklet",
        "Umgebungstemperatur",
    ),
    _n("sensor", "fan_humidity", "Humidity", "Páratartalom", "Luftfeuchtigkeit"),
    _n(
        "number",
        "fan_start_temperature",
        "Fan start temperature",
        "Ventilátor: indulási hőmérséklet",
        "Einschalttemperatur des Lüfters",
    ),
    _n(
        "number",
        "fan_stop_temperature",
        "Fan stop temperature",
        "Ventilátor: leállási hőmérséklet",
        "Ausschalttemperatur des Lüfters",
    ),
    _n(
        "number",
        "fan_alert_temperature",
        "Alert temperature",
        "Riasztási hőmérséklet",
        "Alarmtemperatur",
    ),
    _n(
        "number",
        "fan_calibration_temperature",
        "Calibration temperature",
        "Hőmérséklet-kalibráció",
        "Kalibriertemperatur",
    ),
    _n(
        "switch",
        "fan_eco_mode",
        "Eco mode",
        "Eco mód",
        "Eco-Modus",
    ),
    # CO2 controller: independent, numbered schedules after the original row.
    _n("switch", "co2_schedule", "CO2 schedule", "CO2-ütemezés", "CO₂-Zeitplan"),
    _n("switch", "co2_schedule_row", "Schedule {period}", "Ütemezés {period}", "Zeitplan {period}"),
    _n("switch", "co2_manual", "CO2 manual", "CO2 kézi", "CO₂ manuell"),
    _n("select", "co2_master_light", "Master light", "Mester lámpa", "Master-Licht"),
    _n("number", "co2_delay_minutes", "Scene delay offset", "Jelenet eltolás", "Szenen-Versatz"),
    _n(
        "button",
        "co2_sync_master",
        "Sync from master light",
        "Szinkron a mester lámpáról",
        "Vom Master-Licht synchronisieren",
    ),
    _n("time", "co2_start", "Start time", "Kezdés", "Startzeit"),
    _n("time", "co2_end", "End time", "Befejezés", "Endzeit"),
    _n("time", "co2_start_row", "Schedule {period}: start", "Ütemezés {period}: kezdés", "Zeitplan {period}: Start"),
    _n("time", "co2_end_row", "Schedule {period}: end", "Ütemezés {period}: befejezés", "Zeitplan {period}: Ende"),
    # Heater.
    _n("number", "heater_temperature", "Target temperature", "Célhőmérséklet", "Solltemperatur"),
    _n("number", "heater_power", "Power", "Teljesítmény", "Leistung"),
    _n(
        "number",
        "heater_protection_temperature",
        "Protection temperature",
        "Védelmi hőmérséklet",
        "Schutztemperatur",
    ),
    _n(
        "number",
        "heater_calibration_temperature",
        "Calibration temperature",
        "Hőmérséklet-kalibráció",
        "Kalibriertemperatur",
    ),
    _n(
        "switch",
        "heater_automatic_power",
        "Automatic power increase",
        "Automatikus teljesítménynövelés",
        "Automatische Leistungserhöhung",
    ),
    _n("switch", "heater_backlight", "Backlight", "Háttérvilágítás", "Hintergrundbeleuchtung"),
    _n(
        "time",
        "heater_scene_on",
        "Schedule {scene}: on",
        "Ütemezés {scene}: bekapcsolás",
        "Zeitplan {scene}: Einschaltzeit",
    ),
    _n(
        "time",
        "heater_scene_off",
        "Schedule {scene}: off",
        "Ütemezés {scene}: kikapcsolás",
        "Zeitplan {scene}: Ausschaltzeit",
    ),
    _n(
        "number",
        "heater_scene_temperature",
        "Schedule {scene}: temperature",
        "Ütemezés {scene}: hőmérséklet",
        "Zeitplan {scene}: Temperatur",
    ),
    _n("select", "heater_temperature_unit", "Temperature unit", "Mértékegység", "Temperatureinheit"),
    _n(
        "select",
        "heater_mode",
        "Mode",
        "Mód",
        "Modus",
        {"auto": ("Auto", "Automatikus", "Automatisch"), "manual": ("Manual", "Kézi", "Manuell")},
    ),
    _n("button", "heater_schedule_save", "Save heater schedule", "Fűtési ütemezés mentése", "Heizzeitplan speichern"),
    _n("button", "heater_reset_runtime", "Reset runtime", "Üzemidő nullázása", "Betriebszeit zurücksetzen"),
    _n("sensor", "heater_alarms", "Alarms", "Riasztások", "Alarme"),
    _n("sensor", "heater_current_temperature", "Water temperature", "Vízhőmérséklet", "Wassertemperatur"),
    _n("sensor", "heater_measured_power", "Measured power", "Mért teljesítmény", "Gemessene Leistung"),
    _n("sensor", "heater_configured_power", "Configured power", "Beállított teljesítmény", "Eingestellte Leistung"),
    _n("sensor", "heater_runtime", "Heating runtime", "Fűtési üzemidő", "Heizdauer"),
    # Dosing pump: device-wide entities.
    _n("button", "calibrate_pump", "Calibrate pump", "Pumpa kalibrálása", "Pumpe kalibrieren"),
    # Dosing pump: per channel. ``{pump}`` is the channel number.
    _n("text", "pump_liquid", "Pump {pump}", "{pump}. pumpa", "Pumpe {pump}"),
    _n("button", "pump_dose", "Pump {pump} dose now", "{pump}. pumpa: adagolás most", "Pumpe {pump}: Jetzt dosieren"),
    _n(
        "number", "pump_dose_volume", "Pump {pump} dose volume", "{pump}. pumpa: kézi adag", "Pumpe {pump}: Dosiermenge"
    ),
    _n("switch", "pump_schedule", "Pump {pump} schedule", "{pump}. pumpa: ütemezés", "Pumpe {pump}: Zeitplan"),
    _n(
        "button",
        "pump_schedule_save",
        "Pump {pump} save schedule",
        "{pump}. pumpa: ütemezés mentése",
        "Pumpe {pump}: Zeitplan speichern",
    ),
    _n(
        "select",
        "pump_schedule_type",
        "Pump {pump} a) schedule type",
        "{pump}. pumpa: a) ütemezés típusa",
        "Pumpe {pump}: a) Zeitplantyp",
        {
            "single": ("Single", "Egyszeri", "Einmalig"),
            "auto": ("24 hours", "24 órás", "24 Stunden"),
            "timer": ("Timer", "Időzítő", "Zeitschaltuhr"),
            "free": ("Custom", "Egyedi", "Benutzerdefiniert"),
        },
    ),
    _n("select", "pump_schedule_days", "Pump {pump} b) days", "{pump}. pumpa: b) napok", "Pumpe {pump}: b) Wochentage"),
    _n(
        "number",
        "pump_hourly_minute",
        "Pump {pump} d) 24-hour minute",
        "{pump}. pumpa: d) 24 órás perc",
        "Pumpe {pump}: d) Minute im 24-Stunden-Modus",
    ),
    _n(
        "time",
        "pump_timer_time",
        "Pump {pump} d) time {slot}",
        "{pump}. pumpa: d) időpont {slot}",
        "Pumpe {pump}: d) Zeitpunkt {slot}",
    ),
    _n(
        "number",
        "pump_timer_volume",
        "Pump {pump} d) time {slot} dose",
        "{pump}. pumpa: d) időpont {slot} mennyiség",
        "Pumpe {pump}: d) Dosiermenge zum Zeitpunkt {slot}",
    ),
    _n(
        "time",
        "pump_window_start",
        "Pump {pump} d) window {window} start",
        "{pump}. pumpa: d) ablak {window} kezdete",
        "Pumpe {pump}: d) Zeitfenster {window} – Beginn",
    ),
    _n(
        "time",
        "pump_window_end",
        "Pump {pump} d) window {window} end",
        "{pump}. pumpa: d) ablak {window} vége",
        "Pumpe {pump}: d) Zeitfenster {window} – Ende",
    ),
    _n(
        "number",
        "pump_window_count",
        "Pump {pump} d) window {window} doses",
        "{pump}. pumpa: d) ablak {window} adagszám",
        "Pumpe {pump}: d) Zeitfenster {window} – Dosierungen",
    ),
    _n(
        "time",
        "pump_dose_time",
        "Pump {pump} d) dose time",
        "{pump}. pumpa: d) adagolás ideje",
        "Pumpe {pump}: d) Dosierzeit",
    ),
    _n(
        "number",
        "pump_daily_dose",
        "Pump {pump} c) daily dose",
        "{pump}. pumpa: c) napi mennyiség",
        "Pumpe {pump}: c) Tagesdosis",
    ),
    _n(
        "number",
        "pump_container_size",
        "Pump {pump} e) container size",
        "{pump}. pumpa: e) tartály mérete",
        "Pumpe {pump}: e) Behältervolumen",
    ),
    _n(
        "number",
        "pump_container_remaining",
        "Pump {pump} container remaining",
        "{pump}. pumpa: tartály maradék",
        "Pumpe {pump}: Restmenge im Behälter",
    ),
    _n(
        "button",
        "pump_container_refilled",
        "Pump {pump} container refilled",
        "{pump}. pumpa: feltöltöttem",
        "Pumpe {pump}: Behälter aufgefüllt",
    ),
    _n(
        "sensor",
        "pump_container_lasts",
        "Pump {pump} container lasts",
        "{pump}. pumpa: tartály elég még",
        "Pumpe {pump}: Vorrat reicht noch",
    ),
    _n(
        "sensor",
        "pump_dosed_today",
        "Pump {pump} dosed today",
        "{pump}. pumpa: ma adagolva",
        "Pumpe {pump}: Heute dosiert",
    ),
    _n(
        "sensor",
        "pump_total",
        "Pump {pump} dosed in total",
        "{pump}. pumpa: összesen adagolva",
        "Pumpe {pump}: Insgesamt dosiert",
    ),
    _n(
        "sensor",
        "pump_estimated_total",
        "Pump {pump} estimated dose total",
        "{pump}. pumpa: becsült adag összesen",
        "Pumpe {pump}: Geschätzte Gesamtdosiermenge",
    ),
    _n(
        "sensor",
        "pump_schedule_mode",
        "Pump {pump} schedule mode",
        "{pump}. pumpa: ütemezés módja",
        "Pumpe {pump}: Dosiermodus",
        {
            "single": ("Single", "Egyszeri", "Einmalig"),
            "auto": ("Auto", "Automatikus", "Automatisch"),
            "timer": ("Timer", "Időzítő", "Zeitschaltuhr"),
            "free": ("Free", "Szabad", "Frei"),
            "inactive": ("Inactive", "Kikapcsolva", "Inaktiv"),
        },
    ),
    _n(
        "sensor",
        "pump_ha_doses_today",
        "Pump {pump} HA manual doses today",
        "{pump}. pumpa: HA kézi adag ma",
        "Pumpe {pump}: Heute manuell über HA dosiert",
    ),
    _n(
        "sensor",
        "pump_ha_dose_total",
        "Pump {pump} HA manual dose total",
        "{pump}. pumpa: HA kézi adag összesen",
        "Pumpe {pump}: Insgesamt manuell über HA dosiert",
    ),
    _n(
        "sensor",
        "pump_ha_dose_cycles",
        "Pump {pump} HA manual dose cycles",
        "{pump}. pumpa: HA kézi adagolások",
        "Pumpe {pump}: Manuelle Dosiervorgänge über HA",
    ),
    _n(
        "sensor",
        "pump_last_calibration",
        "Pump {pump} last calibration",
        "{pump}. pumpa: utolsó kalibrálás",
        "Pumpe {pump}: Letzte Kalibrierung",
    ),
    # Magnetic stirrer: per channel.
    _n("switch", "stir_channel", "Stir channel {channel}", "{channel}. keverő", "Rührkanal {channel}"),
    _n(
        "number",
        "stir_speed",
        "Stir channel {channel} speed",
        "{channel}. keverő: sebesség",
        "Rührkanal {channel}: Drehzahl",
    ),
    _n(
        "number",
        "stir_pre_run",
        "Stir channel {channel} pre-run",
        "{channel}. keverő: előfutás",
        "Rührkanal {channel}: Vorlaufzeit",
    ),
)


def translation_entities(language: str, pump_day_labels: dict[str, tuple[str, str, str]]) -> dict[str, dict[str, Any]]:
    """Return the ``entity`` section of a translation file."""
    index = LANGUAGES.index(language)
    section: dict[str, dict[str, Any]] = {}
    for name in ENTITY_NAMES:
        entry: dict[str, Any] = {"name": name.names[index]}
        states = pump_day_labels if name.key == "pump_schedule_days" else name.states
        if states:
            entry["state"] = {state: labels[index] for state, labels in states.items()}
        existing = section.setdefault(name.domain, {}).setdefault(name.key, entry)
        if existing != entry:
            raise ValueError(f"Conflicting translations for {name.domain}.{name.key}")
    return section
