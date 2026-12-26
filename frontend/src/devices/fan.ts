import './fan-history';
import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { EntityId, FanLayout } from '../ha';
import { icon, minutes, num, type FanPeriodDraft, type Segment, type View } from '../ui';
import { daySegments, sceneConflicts, sceneEnd, weekdayGrid, withUnit } from './shared';

const MAX_FAN_PERIODS = 5;
const DEFAULT_FAN_TEMP_C = 25;
const MIN_FAN_TEMP_C = 0;
const MAX_FAN_TEMP_C = 100;

function toDisplayTemp(tempC: number, fahrenheit: boolean): string {
  const value = fahrenheit ? tempC * 9 / 5 + 32 : tempC;
  return String(Math.round(value));
}

function toCelsiusInt(value: number, fahrenheit: boolean): number {
  const celsius = fahrenheit ? (value - 32) * 5 / 9 : value;
  return Math.max(MIN_FAN_TEMP_C, Math.min(MAX_FAN_TEMP_C, Math.round(celsius)));
}

function tempBounds(fahrenheit: boolean): [number, number] {
  return fahrenheit ? [32, 212] : [MIN_FAN_TEMP_C, MAX_FAN_TEMP_C];
}

function validPeriod(p: FanPeriodDraft, fahrenheit: boolean): boolean {
  const speed = Number(p.speed);
  const temp = Number(p.temperature);
  const [minTemp, maxTemp] = tempBounds(fahrenheit);
  return /^\d{2}:\d{2}$/.test(p.start) && /^\d{2}:\d{2}$/.test(p.end) && p.start !== p.end
    && p.start !== sceneEnd(p.end)
    && p.speed.trim() !== '' && Number.isInteger(speed) && speed >= 0 && speed <= 100
    && p.temperature.trim() !== '' && Number.isInteger(temp) && temp >= minTemp && temp <= maxTemp
    && p.weekdays > 0;
}

function renderScheduleSection(
  view: View,
  id: EntityId,
  fahrenheit: boolean,
  unit: string,
  available: boolean,
): TemplateResult | typeof nothing {
  if (!id) return nothing;
  const { t } = view;
  const [minTemp, maxTemp] = tempBounds(fahrenheit);
  const defaultTemp = toDisplayTemp(DEFAULT_FAN_TEMP_C, fahrenheit);
  const pending = view.actionState('fan_schedule') === 'pending';
  const saved = view.state(id)?.attributes.saved_fan_schedule ?? [];
  const draft: readonly FanPeriodDraft[] = view.fanScheduleDraft ?? (saved.length
    ? saved.map((p) => ({
      start: p.start,
      end: p.end,
      speed: String(p.speed),
      temperature: toDisplayTemp(p.temperature_c ?? DEFAULT_FAN_TEMP_C, fahrenheit),
      weekdays: p.weekdays || 127,
    }))
    : [{ start: '09:00', end: '21:00', speed: '60', temperature: defaultTemp, weekdays: 127 }]);
  const allValid = draft.length > 0 && draft.every((p) => validPeriod(p, fahrenheit));
  const conflicts = sceneConflicts(draft);
  const savedText = saved.length
    ? saved.map((p) => {
      const displayTemp = toDisplayTemp(p.temperature_c ?? DEFAULT_FAN_TEMP_C, fahrenheit);
      return `${p.start}–${p.end} · ${p.speed}% · ${displayTemp} ${unit}`;
    }).join(' · ')
    : null;
  const updatePeriod = (index: number, patch: Partial<FanPeriodDraft>) => {
    view.setFanScheduleDraft(draft.map((p, i) => (i === index ? { ...p, ...patch } : p)));
  };
  const save = () => {
    if (!allValid) return;
    view.run(id, 'chihiros.set_fan_schedule', {
      periods: draft.map((p) => ({
        start: p.start,
        end: p.end,
        speed: Number(p.speed),
        temperature_c: toCelsiusInt(Number(p.temperature), fahrenheit),
        weekdays: p.weekdays,
      })),
    }, {
      success: t.fanScheduleSaved,
      schedule: true,
      feedbackKey: 'fan_schedule',
      onSuccess: () => view.setFanScheduleDraft(undefined),
    });
  };
  const clear = () => {
    view.run(id, 'chihiros.set_fan_schedule', { periods: [] }, {
      confirm: t.fanScheduleClearConfirm,
      confirmLabel: t.fanScheduleClear,
      destructive: true,
      success: t.fanScheduleCleared,
      schedule: true,
      feedbackKey: 'fan_schedule',
      onSuccess: () => view.setFanScheduleDraft(undefined),
    });
  };
  return html`<section class="stack">
    <p class="hint">${t.fanScheduleHint}</p>
    ${savedText ? html`<p class="hint">${savedText}</p>` : nothing}
    <fieldset class="stack" ?disabled=${pending}>
    ${draft.map((period, index) => {
      const context = t.period(index + 1);
      const startOk = /^\d{2}:\d{2}$/.test(period.start);
      const endOk = /^\d{2}:\d{2}$/.test(period.end) && period.end !== period.start && sceneEnd(period.end) !== period.start;
      const speed = Number(period.speed);
      const speedOk = period.speed.trim() !== '' && Number.isInteger(speed) && speed >= 0 && speed <= 100;
      const temp = Number(period.temperature);
      const tempOk = period.temperature.trim() !== '' && Number.isInteger(temp) && temp >= minTemp && temp <= maxTemp;
      return html`<article class="stack">
        <div class="period-head"><strong>${context}</strong>
          ${draft.length < MAX_FAN_PERIODS ? html`<button type="button" class="icon"
            aria-label=${`${t.duplicatePeriod} · ${context}`} title=${t.duplicatePeriod}
            @click=${() => view.setFanScheduleDraft([...draft, { ...period }])}>${icon('copy')}</button>` : nothing}
          ${draft.length > 1 ? html`<button class="icon" aria-label=${t.fanScheduleRemove(index + 1)}
            @click=${() => view.setFanScheduleDraft(draft.filter((_, i) => i !== index))}>${icon('minus')}</button>` : nothing}
        </div>
        ${conflicts[index] ? html`<p class="field-error period-conflict">${t.periodConflict}</p>` : nothing}
        <div class="grid2">
          <label>${t.start}<input type="time" aria-label=${`${context} · ${t.start}`} .value=${live(period.start)}
            aria-invalid=${startOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { start: (ev.currentTarget as HTMLInputElement).value })}></label>
          <label>${t.end}<input type="time" aria-label=${`${context} · ${t.end}`} .value=${live(period.end)}
            aria-invalid=${endOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { end: (ev.currentTarget as HTMLInputElement).value })}></label>
        </div>
        <div class="grid2">
          <label>${t.fanScheduleSpeed} (%)
            <input type="number" min="0" max="100" step="1" aria-label=${`${context} · ${t.fanScheduleSpeed}`}
              .value=${live(period.speed)} aria-invalid=${speedOk ? 'false' : 'true'}
              @input=${(ev: Event) => updatePeriod(index, { speed: (ev.currentTarget as HTMLInputElement).value })}>
          </label>
          <label>${t.temp} (${unit})
            <input type="number" min=${minTemp} max=${maxTemp} step="1" aria-label=${`${context} · ${t.temp}`}
              .value=${live(period.temperature)} aria-invalid=${tempOk ? 'false' : 'true'}
              @input=${(ev: Event) => updatePeriod(index, { temperature: (ev.currentTarget as HTMLInputElement).value })}>
          </label>
        </div>
        ${weekdayGrid(view, period.weekdays, (weekdays) => updatePeriod(index, { weekdays }))}
      </article>`;
    })}
    ${!allValid ? html`<p class="field-error" role="alert">${t.fixFields}</p>` : nothing}
    ${draft.length < MAX_FAN_PERIODS ? html`<div class="actions">
      <button @click=${() => view.setFanScheduleDraft([...draft, { start: '12:00', end: '18:00', speed: '60', temperature: defaultTemp, weekdays: 127 }])}>${t.fanScheduleAdd}</button>
    </div>` : nothing}
    <div class="actions">
      <button class="primary" ?disabled=${!available || !allValid} @click=${save}>${t.fanScheduleSave}</button>
      ${saved.length ? html`<button ?disabled=${!available} @click=${clear}>${t.fanScheduleClear}</button>` : nothing}
    </div>
    </fieldset>
    ${pending ? html`<p class="note" role="status">${t.updating}</p>` : view.feedback('fan_schedule')}
  </section>`;
}

function presetLabel(view: View, preset: string): string {
  if (preset === 'Auto') return view.t.fanModeAuto;
  if (preset === 'Timed') return view.t.fanTimed;
  return view.t.fanModeManual;
}

export function renderFan(view: View, layout: FanLayout, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  const { t } = view;
  const p = layout.parts;
  const id = p.fan;
  const state = view.state(id);
  const available = view.available(id);
  const presetMode = state?.attributes.preset_mode;
  const auto = presetMode === 'Auto';
  const timed = presetMode === 'Timed';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  const temp = view.value(p.fan_temperature_celsius);
  const unit = view.unit(p.fan_temperature_celsius) || view.hass?.config?.unit_system?.temperature || '°C';
  const ambientTemp = view.value(p.fan_ambient_temperature_celsius);
  const ambientUnit = view.unit(p.fan_ambient_temperature_celsius) || unit;
  const humidity = view.value(p.fan_humidity_percent);
  const humidityUnit = view.unit(p.fan_humidity_percent) || '%';
  const saved = state?.attributes.saved_fan_schedule ?? [];
  const lowTemp = num(view.value(p.fan_low_temp));
  const highTemp = num(view.value(p.fan_high_temp));
  const hysteresisBad = lowTemp !== null && highTemp !== null && lowTemp >= highTemp;
  const unitLabel = (label: string, entity: EntityId) => withUnit(view, label, entity);
  const fahrenheit = unit === '°F';
  if (page === 'schedule') {
    return html`${view.settingsHead(view.heading, t.fanSchedule)}
      ${renderScheduleSection(view, id, fahrenheit, unit, available)}`;
  }
  if (page === 'settings') {
    return html`${view.settingsHead()}
      <section class="settings-section">
        <div><h3>${t.fan}</h3><p class="hint">${t.fanTempImmediate}</p></div>
        ${p.fan_alert_temp ? view.field(unitLabel(t.fanAlertTemp, p.fan_alert_temp), p.fan_alert_temp, 'number') : nothing}
        ${p.fan_calibrate_temp ? view.field(unitLabel(t.calibration, p.fan_calibrate_temp), p.fan_calibrate_temp, 'number', {
          confirm: (value) => t.fanCalibrationConfirm(`${value}${view.unit(p.fan_calibrate_temp) ? ` ${view.unit(p.fan_calibrate_temp)}` : ''}`),
        }) : nothing}
      </section>`;
  }
  const timelineSegments: Segment[] = [];
  // HA's percentage is the remembered manual setting, not a sensor.
  let scheduledSpeed: number | undefined;
  let activeCount = 0;
  const schedule = timed ? saved.map((period) => {
    const target = toDisplayTemp(period.temperature_c ?? DEFAULT_FAN_TEMP_C, fahrenheit);
    const end = sceneEnd(period.end);
    const label = `${period.start}–${end} · ${period.speed}% · ${target} ${unit}`;
    const segments = daySegments(minutes(period.start), minutes(end), period.weekdays || 127, view.weekdayIndex, label);
    const now = view.minuteOfDay;
    const active = segments.some((segment) => now >= segment.start && now < segment.end);
    if (active) {
      activeCount++;
      scheduledSpeed = period.speed;
    }
    for (const segment of segments) {
      if (segment !== segments[0]) segment.title = undefined;
      segment.opacity = active ? 1 : 0.65;
      timelineSegments.push(segment);
    }
    return active ? html`<p class="schedule-active" aria-current="true">${t.now}: <strong>${label}</strong></p>`
      : html`<p class="hint">${label}</p>`;
  }) : nothing;
  return html`
    ${view.head('', available)}
    ${presets.length ? html`<div class="mode-picker" role="group" aria-label=${t.fan}>
      <span class="hint">${t.modeImmediate}</span>
      <div class="chips">
        ${presets.map((preset) => {
          const current = presetMode === preset;
          const setup = preset === 'Timed' && !saved.length && !timed;
          return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
            data-settings-trigger=${setup ? 'schedule' : nothing}
            ?disabled=${!setup && (!available || view.actionState(id) === 'pending')} @click=${() => {
              if (setup) view.open(undefined, 'schedule');
              else if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
            }}>${presetLabel(view, preset)}</button>`;
        })}
      </div>
    </div>` : nothing}
    ${temp !== null || ambientTemp !== null || humidity !== null || auto || timed ? html`<div class="big fan-readings">
      ${temp !== null ? html`<div><button type="button" class="metric" @click=${() => view.moreInfo(p.fan_temperature_celsius)}>
        <span class="hint">${t.heaterWater}</span>
        <span class="value">${view.fmt(temp)}</span><span class="unit">${unit}</span>
      </button></div>` : nothing}
      ${ambientTemp !== null ? html`<div><button type="button" class="metric" @click=${() => view.moreInfo(p.fan_ambient_temperature_celsius)}>
        <span class="hint">${t.fanAmbientTemp}</span>
        <span class="value">${view.fmt(ambientTemp)}</span><span class="unit">${ambientUnit}</span>
      </button></div>` : nothing}
      ${humidity !== null ? html`<div><button type="button" class="metric" @click=${() => view.moreInfo(p.fan_humidity_percent)}>
        <span class="hint">${t.fanHumidity}</span>
        <span class="value">${view.fmt(humidity)}</span><span class="unit">${humidityUnit}</span>
      </button></div>` : nothing}
      ${auto || timed ? html`<div class="fan-speed-reading">
        <span class="hint">${timed ? t.scheduledSpeed : t.fanScheduleSpeed}</span>
        ${auto ? html`<strong>${t.fanModeAuto}</strong>` : activeCount === 1
          ? html`<span><span class="value">${view.fmt(scheduledSpeed, 0)}</span><span class="unit">%</span></span>`
          : html`<span class="value">–</span>`}
      </div>` : nothing}
    </div>` : nothing}
    ${auto ? html`<section class="settings-section">
      <div class="grid2">
        ${p.fan_low_temp ? view.field(unitLabel(t.fanStop, p.fan_low_temp), p.fan_low_temp, 'number') : nothing}
        ${p.fan_high_temp ? view.field(unitLabel(t.fanStart, p.fan_high_temp), p.fan_high_temp, 'number') : nothing}
      </div>
      ${hysteresisBad ? html`<p class="warn" role="alert">${t.fanHysteresisWarn}</p>` : nothing}
      ${view.switchControl(t.fanEco, p.fan_eco_mode)}
    </section>` : nothing}
    ${!auto && !timed ? html`
      ${view.switchControl(t.fan, id)}
      ${percentage != null ? html`<div class="lightrow">
        <label for=${`${id}-speed`}>${t.fanScheduleSpeed}</label>
        <input id=${`${id}-speed`} type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
          style=${`--level:${percentage}%`} .value=${live(String(percentage))}
          ?disabled=${!available}
          @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
          @change=${() => view.commitNumber(id)}>
        <output>${view.fmt(percentage, 0)}%</output>
      </div>` : nothing}` : nothing}
    ${timed ? html`<section class="light-plan">
      ${schedule}
      ${timelineSegments.length ? view.timeline(timelineSegments, '#0284c7') : nothing}
    </section>` : nothing}
    ${timed ? html`<div class="actions"><button data-settings-trigger="schedule"
      @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>` : nothing}
    ${view.feedback(id)}
    ${p.fan_temperature_celsius && !view.compact ? html`<chihiros-fan-temperature-history
      .hass=${view.hass} .view=${view} .entity=${p.fan_temperature_celsius} .unit=${unit} .labels=${t}>
    </chihiros-fan-temperature-history>` : nothing}`;
}
