import deHa from "../../custom_components/chihiros/translations/de.json";
import enHa from "../../custom_components/chihiros/translations/en.json";
import huHa from "../../custom_components/chihiros/translations/hu.json";
import deCard from "../locales/de.json";
import enCard from "../locales/en.json";
import huCard from "../locales/hu.json";

type HaTranslations = typeof enHa;
type CardLocale = typeof enCard;

function fmt(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{([a-z0-9_]+)\}/g, (_, key: string) => String(values[key] ?? `{${key}}`));
}

function mergeLocale<T>(base: T, override: unknown): T {
  if (typeof base === "string") {
    return (typeof override === "string" && override.trim() ? override : base) as T;
  }
  if (Array.isArray(base)) {
    if (Array.isArray(override) && override.length === base.length) {
      return base.map((item, i) => mergeLocale(item, override[i])) as T;
    }
    return base;
  }
  if (base && typeof base === "object") {
    if (override && typeof override === "object" && !Array.isArray(override)) {
      const record = override as Record<string, unknown>;
      return Object.fromEntries(
        Object.entries(base).map(([key, value]) => [key, mergeLocale(value, record[key])]),
      ) as T;
    }
    return base;
  }
  return base;
}

export function buildMessages(card?: unknown, ha?: unknown) {
  const resolvedCard: CardLocale = card ? mergeLocale(enCard, card) : enCard;
  const resolvedHa: HaTranslations = ha ? mergeLocale(enHa, ha) : enHa;
  const {
    stirNext,
    secondsShort,
    timerNumber,
    nextDose,
    nextDoseEstimated,
    remainingSupply,
    co2NextDay,
    stirScheduleCountOne,
    stirScheduleCountMany,
    curvePointCountOne,
    curvePointCountMany,
    lastCommandOn,
    lastCommandOff,
    co2Left,
    co2NextStartToday,
    co2NextStartTomorrow,
    co2Total,
    co2Daily,
    co2Countdown,
    hoursShort,
    minutesShort,
    co2OverrideActiveOn,
    co2OverrideActiveOff,
    co2LinkedStatus,
    co2LinkedStatusOffset,
    weekdays,
    heaterAlarmTips,
    master,
    stirScheduleRemove,
    stirResetChannelConfirm,
    doseConfirm,
    doseSent,
    lasts,
    lastsOne,
    everyHour,
    perDay,
    between,
    doseNow,
    refillConfirm,
    settings,
    total,
    period,
    removePeriod,
    alarm,
    temporary,
    brightness,
    lightPresetNames,
    pumpCalibration,
    channel,
    channelDosedToday,
    channelEstimatedToday,
    lastCalibrated,
    lifetimeDosed,
    stirChannels,
    curvePointLimit,
    lightDraftChangedIn,
    lightDayMoved,
    lightDayOwner,
    lightFades,
    lightRampLimit,
    removeLightPeriod,
    temporaryDeadline,
    activeAcclim,
    acclimProgress,
    fanCalibrationConfirm,
    fanMinimum,
    fanScheduleRemove,
    removeDose,
    removeWindow,
    doseRow,
    windowRow,
    doseConflict,
    minimumDaily,
    roundedDose,
    resetChannelConfirm,
    resetTotalDosedConfirm,
    heaterCalibrationConfirm,
    heaterRuntime,
    nextChange,
    nextChangeDay,
    co2Until,
    co2Count,
    co2New,
    co2Remove,
    co2Conflict,
    ...plain
  } = resolvedCard;

  const entity = resolvedHa.entity;
  const manualLabel = entity.select.heater_mode.state.manual;
  const modeLabel = entity.select.heater_mode.name;
  const duration = (h: number, m: number) =>
    [h ? fmt(hoursShort, { h }) : "", m || !h ? fmt(minutesShort, { m }) : ""].filter(Boolean).join(" ");

  return {
    ...plain,
    weekdays: weekdays.map(([short, long]) => [short, long] as const),
    heaterAlarmTips: heaterAlarmTips as Record<string, string>,
    // Shared labels reused from custom_components/chihiros/translations/*.json at build time.
    calibrate: entity.button.calibrate_pump.name,
    channelColorNotSaved: resolvedHa.exceptions.pump_color_not_saved.message,
    fanScheduleStale: resolvedHa.exceptions.fan_schedule_stale.message,
    pumpScheduleStale: resolvedHa.exceptions.pump_schedule_stale.message,
    lampAuto: entity.switch.auto_mode.name,
    warmWhite: entity.light.warm.name,
    temperatureProtection: entity.switch.temperature_protection.name,
    indicatorLed: entity.switch.indicator_led.name,
    fanEco: entity.switch.fan_eco_mode.name,
    fanAlertTemp: entity.number.fan_alert_temperature.name,
    fanAmbientTemp: entity.sensor.fan_ambient_temperature.name,
    fanHumidity: entity.sensor.fan_humidity.name,
    fanStart: entity.number.fan_start_temperature.name,
    fanStop: entity.number.fan_stop_temperature.name,
    heaterMode: modeLabel,
    lightMode: modeLabel,
    heaterManualLabel: manualLabel,
    lampManual: manualLabel,
    fanModeManual: manualLabel,
    heaterWater: entity.sensor.heater_current_temperature.name,
    heaterConfiguredPower: entity.sensor.heater_configured_power.name,
    co2MasterLight: entity.select.co2_master_light.name,
    co2Manual: entity.switch.co2_manual.name,
    protection: entity.number.heater_protection_temperature.name,
    autoPower: entity.switch.heater_automatic_power.name,
    backlight: entity.switch.heater_backlight.name,
    temp: entity.sensor.fan_temperature.name,
    acclimatization: entity.switch.acclimatization.name,
    fan: entity.fan.fan.name,
    stirMasterPump: resolvedHa.options.step.init.data.master_address,
    colors: {
      R: entity.light.red.name,
      G: entity.light.green.name,
      B: entity.light.blue.name,
      W: entity.light.white.name,
    },
    channelNames: {
      red: entity.light.red.name,
      green: entity.light.green.name,
      blue: entity.light.blue.name,
      white: entity.light.white.name,
      warm: entity.light.warm.name,
      cool_white: entity.light.cool_white.name,
      uv: entity.light.uv.name,
      violet: entity.light.violet.name,
      warm_white: entity.light.warm_white.name,
      royal_blue: entity.light.royal_blue.name,
    } as Record<string, string>,
    pump: (n: number) => fmt(entity.text.pump_liquid.name, { pump: n }),
    switchLabel: (n: number) => fmt(entity.switch.pump_schedule.name, { pump: n }),
    // Template helpers backed by {placeholder} strings in frontend/locales/*.json.
    master: (name: string) => fmt(master, { name }),
    stirNext: (day: string, time: string, duration: string) => fmt(stirNext, { day, time, duration }),
    durationSeconds: (seconds: number) => {
      const m = Math.floor(seconds / 60);
      const s = seconds % 60;
      return [m ? fmt(minutesShort, { m }) : "", s || !m ? fmt(secondsShort, { s }) : ""].filter(Boolean).join(" ");
    },
    timerNumber: (n: number) => fmt(timerNumber, { n }),
    nextDose: (day: string, time: string, amount: string) => fmt(nextDose, { day, time, amount }),
    nextDoseEstimated: (day: string, time: string, amount: string) => fmt(nextDoseEstimated, { day, time, amount }),
    remainingSupply: (amount: string) => fmt(remainingSupply, { amount }),
    co2NextDay: (day: string, time: string) => fmt(co2NextDay, { day, time }),
    stirScheduleRemove: (n: number) => fmt(stirScheduleRemove, { n }),
    stirResetChannelConfirm: (n: number) => fmt(stirResetChannelConfirm, { n }),
    stirScheduleCount: (n: number) => (n === 1 ? stirScheduleCountOne : fmt(stirScheduleCountMany, { n })),
    channelDosedToday: (amount: string) => fmt(channelDosedToday, { amount }),
    channelEstimatedToday: (amount: string) => fmt(channelEstimatedToday, { amount }),
    lastCalibrated: (date: string) => fmt(lastCalibrated, { date }),
    lifetimeDosed: (amount: string) => fmt(lifetimeDosed, { amount }),
    lastCommand: (on: boolean) => (on ? lastCommandOn : lastCommandOff),
    doseConfirm: (name: string, ml: string) => fmt(doseConfirm, { name, ml }),
    doseSent: (ml: string) => fmt(doseSent, { ml }),
    lasts: (d: number) => d === 1 ? lastsOne : fmt(lasts, { d }),
    everyHour: (ml: string, m: string | number) => fmt(everyHour, { ml, m }),
    perDay: (ml: string) => fmt(perDay, { ml }),
    between: (a: string, b: string, n: number) => fmt(between, { a, b, n }),
    doseNow: (ml: string) => fmt(doseNow, { ml }),
    refillConfirm: (name: string) => fmt(refillConfirm, { name }),
    settings: (n: number) => fmt(settings, { n }),
    total: (ml: string) => fmt(total, { ml }),
    period: (n: number) => fmt(period, { n }),
    removePeriod: (n: number) => fmt(removePeriod, { n }),
    alarm: (text: string) => fmt(alarm, { text }),
    temporary: (min: string) => fmt(temporary, { min }),
    brightness: (name: string) => fmt(brightness, { name }),
    pumpCalibration: { ...pumpCalibration, step: (step: number) => fmt(pumpCalibration.step, { step }) },
    lightPresetNames: lightPresetNames as Readonly<Partial<Record<string, string>>>,
    channel: (n: number) => fmt(channel, { n }),
    stirChannels: (n: number) => fmt(stirChannels, { n }),
    curvePointLimit: (count: number) => fmt(curvePointLimit, { count }),
    curvePointCount: (count: string, n: number) => fmt(n === 1 ? curvePointCountOne : curvePointCountMany, { count }),
    lightDraftChangedIn: (section: string) => fmt(lightDraftChangedIn, { section }),
    lightDayMoved: (day: string, from: string, to: string) => fmt(lightDayMoved, { day, from, to }),
    lightDayOwner: (periodName: string) => fmt(lightDayOwner, { period: periodName }),
    lightFades: (a: string, b: string, c: string, d: string) => fmt(lightFades, { a, b, c, d }),
    lightRampLimit: (n: number) => fmt(lightRampLimit, { n }),
    removeLightPeriod: (n: number) => fmt(removeLightPeriod, { n }),
    temporaryDeadline: (minutes: number) => fmt(temporaryDeadline, { minutes }),
    activeAcclim: (start: string, days: string) => fmt(activeAcclim, { start, days }),
    acclimProgress: (percent: string) => fmt(acclimProgress, { percent }),
    fanCalibrationConfirm: (value: string) => fmt(fanCalibrationConfirm, { value }),
    fanMinimum: (value: string | number) => fmt(fanMinimum, { value }),
    fanScheduleRemove: (n: number) => fmt(fanScheduleRemove, { n }),
    removeDose: (n: number) => fmt(removeDose, { n }),
    removeWindow: (n: number) => fmt(removeWindow, { n }),
    doseRow: (n: number) => fmt(doseRow, { n }),
    windowRow: (n: number) => fmt(windowRow, { n }),
    doseConflict: (at: string) => fmt(doseConflict, { at }),
    minimumDaily: (ml: string) => fmt(minimumDaily, { ml }),
    roundedDose: (ml: string) => fmt(roundedDose, { ml }),
    resetChannelConfirm: (n: number) => fmt(resetChannelConfirm, { n }),
    resetTotalDosedConfirm: (n: number) => fmt(resetTotalDosedConfirm, { n }),
    heaterCalibrationConfirm: (value: string) => fmt(heaterCalibrationConfirm, { value }),
    heaterRuntime: (hours: string) => fmt(heaterRuntime, { hours }),
    nextChange: (time: string) => fmt(nextChange, { time }),
    nextChangeDay: (day: string, time: string) => fmt(nextChangeDay, { day, time }),
    co2Until: (end: string) => fmt(co2Until, { end }),
    co2NextStart: (time: string, tomorrow: boolean) => fmt(tomorrow ? co2NextStartTomorrow : co2NextStartToday, { time }),
    co2Total: (h: number, m: number, preview: boolean) => fmt(preview ? co2Total : co2Daily, { duration: duration(h, m) }),
    co2Countdown: (minutes: number, active: boolean) => fmt(active ? co2Left : co2Countdown, {
      duration: duration(Math.floor(minutes / 60), minutes % 60),
    }),
    co2Count: (on: number, totalCount: number) => fmt(co2Count, { on, total: totalCount }),
    minutesShort: (m: number) => fmt(minutesShort, { m }),
    co2New: (n: number) => fmt(co2New, { n }),
    co2Remove: (name: string) => fmt(co2Remove, { name }),
    co2Conflict: (name: string) => fmt(co2Conflict, { name }),
    co2OverrideActive: (minutes: number, on: boolean) => fmt(on ? co2OverrideActiveOn : co2OverrideActiveOff, { minutes }),
    co2LinkedStatus: (name: string, offset: number) =>
      offset ? fmt(co2LinkedStatusOffset, { name, offset: `${offset > 0 ? "+" : ""}${offset}` }) : fmt(co2LinkedStatus, { name }),
  };
}

export type Messages = ReturnType<typeof buildMessages>;

const LOCALES: Record<"en" | "de" | "hu", Messages> = {
  en: buildMessages(),
  de: buildMessages(deCard, deHa),
  hu: buildMessages(huCard, huHa),
};

export function messages(language = "en"): Messages {
  const code = language.toLowerCase().split("-")[0];
  return code === "hu" || code === "de" ? LOCALES[code] : LOCALES.en;
}
