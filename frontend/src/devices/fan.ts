import './temperature-history';
import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { EntityId, FanLayout, FanPeriod } from '../ha';
import { icon, minutes, type FanPeriodDraft, type View } from '../ui';
import { dailySchedule, scheduleChart } from './schedule-chart';
import { formatDays, sceneConflicts, sceneEnd, weekdayGrid, withUnit } from './shared';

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

function sameSchedule(expected: readonly FanPeriod[], saved: readonly FanPeriod[]): boolean {
  return expected === saved || (expected.length === saved.length && expected.every((p, i) => {
    const current = saved[i];
    return p.start === current.start && p.end === current.end && p.speed === current.speed
      && p.temperature_c === current.temperature_c && p.weekdays === current.weekdays;
  }));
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
  const attrs = view.state(id)?.attributes;
  const saved = attrs?.saved_fan_schedule ?? [];
  const local = view.fanScheduleDraft;
  const expected = local?.expected ?? saved;
  const stale = !pending && !sameSchedule(expected, saved);
  const draft: readonly FanPeriodDraft[] = local?.periods ?? (saved.length
    ? saved.map((p) => ({
      start: p.start,
      end: p.end,
      speed: String(p.speed),
      temperature: toDisplayTemp(p.temperature_c ?? DEFAULT_FAN_TEMP_C, fahrenheit),
      weekdays: p.weekdays || 127,
    }))
    : [{ start: '09:00', end: '21:00', speed: '60', temperature: defaultTemp, weekdays: 127 }]);
  const conflicts = sceneConflicts(draft);
  const allValid = draft.length > 0 && draft.every((p) => validPeriod(p, fahrenheit)) && !conflicts.some(Boolean);
  const savedText = saved.length
    ? saved.map((p) => {
      const displayTemp = toDisplayTemp(p.temperature_c ?? DEFAULT_FAN_TEMP_C, fahrenheit);
      return `${p.start}–${p.end} · ${p.speed}% · ${displayTemp} ${unit}`;
    }).join(' · ')
    : null;
  const stage = (periods: readonly FanPeriodDraft[]) => view.setFanScheduleDraft({ expected, periods });
  const updatePeriod = (index: number, patch: Partial<FanPeriodDraft>) => {
    stage(draft.map((p, i) => (i === index ? { ...p, ...patch } : p)));
  };
  const save = () => {
    if (!allValid) return;
    view.run(id, 'chihiros.set_fan_schedule', {
      expected,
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
    view.run(id, 'chihiros.set_fan_schedule', { expected: saved, periods: [] }, {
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
    ${attrs?.fan_schedule_uncertain ? html`<p class="warn" role="alert">${t.fanScheduleInterrupted}</p>` : nothing}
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
            @click=${() => stage([...draft, { ...period }])}>${icon('copy')}</button>` : nothing}
          ${draft.length > 1 ? html`<button class="icon" aria-label=${t.fanScheduleRemove(index + 1)}
            @click=${() => stage(draft.filter((_, i) => i !== index))}>${icon('minus')}</button>` : nothing}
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
      <button @click=${() => stage([...draft, { start: '12:00', end: '18:00', speed: '60', temperature: defaultTemp, weekdays: 127 }])}>${t.fanScheduleAdd}</button>
    </div>` : nothing}
    ${stale ? html`<p class="warn" role="alert">${t.fanScheduleStale}</p>` : nothing}
    <div class="actions draft-actions">
      ${local ? html`<button @click=${() => view.setFanScheduleDraft(undefined)}>${t.discardDraft}</button>` : nothing}
      <button class="primary" ?disabled=${!available || !allValid || stale} @click=${save}>${t.fanScheduleSave}</button>
    </div>
    ${saved.length || attrs?.fan_schedule_uncertain ? html`<button class="text-action" ?disabled=${!available || stale} @click=${clear}>${t.fanScheduleClear}</button>` : nothing}
    </fieldset>
    ${stale ? nothing : view.feedback('fan_schedule')}
  </section>`;
}

export function renderThresholds(
  view: View,
  id: EntityId,
  lamp?: { low: EntityId; high: EntityId },
  setupAuto = false,
): TemplateResult {
  const { t } = view;
  const fahrenheit = view.hass?.config?.unit_system?.temperature === '°F';
  const unit = fahrenheit ? '°F' : '°C';
  const display = (celsius: number) => fahrenheit ? Math.round((celsius * 9 / 5 + 32) * 10) / 10 : celsius;
  // Legacy number states may contain generated defaults. Only seed from an explicitly confirmed pair.
  const confirmed = lamp && (view.state(lamp.low)?.attributes.confirmed_thresholds
    ?? view.state(lamp.high)?.attributes.confirmed_thresholds);
  const saved = lamp ? { low: confirmed?.[1], high: confirmed?.[0] } : view.state(id)?.attributes.fan_thresholds;
  const draft = view.fanThresholdDraft;
  const pending = view.actionState('fan_thresholds') === 'pending';
  const unavailable = !view.available(id);
  const errorId = 'fan-threshold-error';
  const min = display(lamp ? 15 : MIN_FAN_TEMP_C), max = display(lamp ? 60 : MAX_FAN_TEMP_C);
  const field = (key: 'low' | 'high', label: string) => {
    const current = saved?.[key];
    const value = draft?.[key] ?? (current == null ? '' : String(display(current)));
    const n = Number(value);
    const valid = value !== '' && n >= min && n <= max && (fahrenheit || Number.isInteger(n));
    const celsius = toCelsiusInt(n, fahrenheit);
    const render = (conflict: boolean, error: string | undefined) => html`<label>${label} (${unit})
      <input type="number" min=${min} max=${max} step=${fahrenheit ? 'any' : 1} required .value=${live(value)}
        aria-invalid=${Boolean(error && (!valid || conflict))}
        aria-describedby=${error && (!valid || conflict) ? errorId : nothing}
        @input=${(e: Event) => view.setFanThresholdDraft({ ...draft, [key]: (e.currentTarget as HTMLInputElement).value })}>
    </label>`;
    return { valid, celsius, rounded: n !== display(celsius), render };
  };
  const low = field('low', t.fanStop);
  const high = field('high', t.fanStart);
  const valid = low.valid && high.valid;
  const conflict = valid && high.celsius - low.celsius < (lamp ? 2 : 1);
  const error = !draft || (valid && !conflict) ? undefined : lamp ? t.lampThresholdValues
    : !valid ? (fahrenheit ? t.fanThresholdValuesF : t.fanThresholdValues) : t.fanHysteresisWarn;
  const changed = low.celsius !== saved?.low || high.celsius !== saved?.high;
  const service = lamp ? 'chihiros.set_vivid_fan_thresholds' : 'chihiros.set_fan_thresholds';
  const apply = () => view.run(id, service, { stop_c: low.celsius, start_c: high.celsius }, {
    success: t.fanThresholdsSaved,
    feedbackKey: 'fan_thresholds',
    onSuccess: () => view.setFanThresholdDraft(undefined),
  });
  return html`<fieldset class="stack" ?disabled=${unavailable || pending}>
    <p class="hint">${setupAuto ? t.fanAutoApply : t.fanThresholdsHint}</p>
    <div class="grid2">${low.render(conflict, error)}${high.render(conflict, error)}</div>
    ${error ? html`<p class="field-error" id=${errorId} role="alert">${error}</p>` : nothing}
    ${fahrenheit && draft && valid && !conflict && (low.rounded || high.rounded)
      ? html`<p class="hint">${t.fanThresholdRounded} ${view.fmt(display(low.celsius))} ${unit} / ${view.fmt(display(high.celsius))} ${unit}.</p>`
      : nothing}
    <div class="actions draft-actions">
      ${draft ? html`<button @click=${() => view.setFanThresholdDraft(undefined)}>${t.discardDraft}</button>` : nothing}
      <button class="primary" ?disabled=${!valid || conflict || (!setupAuto && (!draft || !changed))}
        @click=${apply}>${pending ? t.updating : t.fanThresholdsApply}</button>
    </div>
    ${view.feedback('fan_thresholds')}
  </fieldset>`;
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
  const uncertain = state?.attributes.fan_schedule_uncertain;
  const setupTimed = (uncertain || !saved.length) && !timed && presets.includes('Timed');
  const thresholds = state?.attributes.fan_thresholds;
  const setupAuto = presets.includes('Auto') && (
    thresholds?.low == null || thresholds.high == null || state?.attributes.fan_thresholds_confirmed === false
  );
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
  const schedule = timed && saved.length ? dailySchedule(saved.map((period) => {
    const threshold = period.temperature_c ?? DEFAULT_FAN_TEMP_C;
    const target = toDisplayTemp(threshold, fahrenheit);
    const end = sceneEnd(period.end);
    const title = `${period.start}–${end} · ${period.speed}% · ${target} ${unit}`;
    return { start: minutes(period.start), end: minutes(end), target: period.speed,
      threshold, weekdays: period.weekdays || 127, title };
  }), view.weekdayIndex, view.minuteOfDay) : undefined;
  // HA's percentage is the remembered manual setting, not a sensor.
  const active = schedule?.active;
  return html`
    ${view.head('', available)}
    ${uncertain ? html`<p class="warn" role="alert">${t.fanScheduleInterrupted}</p>` : nothing}
    ${temp !== null || timed ? html`<div class="big">
      ${temp !== null ? html`<div><button type="button" class="metric"
        aria-label=${`${t.heaterWater}: ${view.fmt(temp)} ${unit}`} @click=${() => view.moreInfo(p.fan_temperature_celsius)}>
        <span class="hint">${t.thermalWater}</span>
        <span class="value">${view.fmt(temp)}</span><span class="unit">${unit}</span>
      </button></div>` : nothing}
      ${timed ? html`<div class="fan-speed-reading">
        <span class="hint">${t.scheduledSpeed}</span>
        ${active?.length === 1
          ? html`<span><span class="value">${view.fmt(active[0].target, 0)}</span><span class="unit">%</span></span>`
          : html`<span class="value">–</span>`}
      </div>` : nothing}
    </div>` : nothing}
    ${presets.length ? html`<div class="mode-picker" role="group" aria-label=${t.fan}
      aria-description=${setupAuto ? t.fanAutoApply : setupTimed ? t.fanSetupModeHint : t.modeImmediate}>
      <div class="chips">
        ${presets.map((preset) => {
          const current = presetMode === preset;
          const setup = preset === 'Timed' && setupTimed;
          return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
            data-settings-trigger=${setup ? 'schedule' : nothing}
            ?disabled=${(preset === 'Auto' && setupAuto) || (!setup && (!available || view.actionState(id) === 'pending'))} @click=${() => {
              if (setup) view.open(undefined, 'schedule');
              else if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
            }}>${setup ? t.fanSetupTimed : presetLabel(view, preset)}</button>`;
        })}
      </div>
    </div>` : nothing}
    ${ambientTemp !== null || humidity !== null ? html`<div class="fan-secondary">
      ${ambientTemp !== null ? html`<button type="button" class="metric"
        aria-label=${`${t.fanAmbientTemp}: ${view.fmt(ambientTemp)} ${ambientUnit}`}
        @click=${() => view.moreInfo(p.fan_ambient_temperature_celsius)}>
        <span class="hint">${t.fanAmbientShort}</span> <span class="value">${view.fmt(ambientTemp)}</span><span class="unit">${ambientUnit}</span>
      </button>` : nothing}
      ${humidity !== null ? html`<button type="button" class="metric" @click=${() => view.moreInfo(p.fan_humidity_percent)}>
        <span class="hint">${t.fanHumidity}</span> <span class="value">${view.fmt(humidity)}</span><span class="unit">${humidityUnit}</span>
      </button>` : nothing}
    </div>` : nothing}
    ${auto || setupAuto ? html`<section class="settings-section">
      ${renderThresholds(view, id, undefined, setupAuto)}
      ${auto ? view.switchControl(t.fanEco, p.fan_eco_mode) : nothing}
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
    ${schedule ? html`<section class="fan-plan">
      ${scheduleChart(view, schedule, '%')}
      ${!view.compact ? html`<details class="disclosure">
        <summary>${t.fanWeekly}</summary>
        ${schedule.periods.map((p) => html`<p class="hint">
          <strong>${formatDays(view, p.weekdays ?? 127)}</strong> · ${p.title}
        </p>`)}
      </details>` : nothing}
    </section>` : nothing}
    ${timed ? html`<div class="actions"><button data-settings-trigger="schedule"
      @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>` : nothing}
    ${view.feedback(id)}
    ${!view.compact && p.fan_temperature_celsius ? html`<chihiros-temperature-history
      .hass=${view.hass} .view=${view} .entity=${p.fan_temperature_celsius} .unit=${unit} .labels=${t}>
    </chihiros-temperature-history>` : nothing}`;
}
