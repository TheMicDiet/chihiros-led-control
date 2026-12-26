import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { EntityId, HeaterLayout } from '../ha';
import { icon, minutes, num, type HeaterPeriodDraft, type View } from '../ui';
import { withUnit } from './shared';

const MAX_HEATER_PERIODS = 5;
const MIN_TEMP_C = 10;
const MAX_TEMP_C = 35;

function toDisplayTemp(tempC: number, fahrenheit: boolean): string {
  const value = fahrenheit ? tempC * 9 / 5 + 32 : tempC;
  return String(Math.round(value * 10) / 10);
}

function toCelsius(value: number, fahrenheit: boolean): number {
  const celsius = fahrenheit ? (value - 32) * 5 / 9 : value;
  return Math.round(celsius * 10) / 10;
}

function sameHeaterSchedule(
  draft: readonly HeaterPeriodDraft[],
  saved: readonly { start: string; end: string; temperature_c: number }[],
  fahrenheit: boolean,
): boolean {
  if (draft.length !== saved.length) return false;
  return draft.every((period, index) => {
    const target = saved[index];
    const temp = Number(period.temperature);
    return period.start === target.start
      && period.end === target.end
      && period.temperature.trim() !== ''
      && Number.isFinite(temp)
      && toCelsius(temp, fahrenheit) === Math.round(target.temperature_c * 10) / 10;
  });
}

function validHeaterPeriod(period: HeaterPeriodDraft, fahrenheit: boolean): boolean {
  const min = fahrenheit ? toDisplayTemp(MIN_TEMP_C, true) : String(MIN_TEMP_C);
  const max = fahrenheit ? toDisplayTemp(MAX_TEMP_C, true) : String(MAX_TEMP_C);
  const temp = Number(period.temperature);
  return /^\d{2}:\d{2}$/.test(period.start)
    && /^\d{2}:\d{2}$/.test(period.end)
    && period.start !== period.end
    && period.temperature.trim() !== ''
    && Number.isFinite(temp)
    && temp >= Number(min)
    && temp <= Number(max);
}

function savedSchedule(view: View, p: HeaterLayout['parts'], showTimeline = true) {
  const { t } = view;
  const scenes = view.state(p.heater_mode)?.attributes.saved_heater_schedule;
  if (!scenes) return html`<p class="note">${t.heaterNoRecord}</p>`;
  if (!scenes.length) return html`<p class="note">${t.heaterEmpty}</p>`;

  // Stored targets are native Celsius, unlike HA's converted number states.
  const fahrenheit = view.unit(p.heater_temperature) === '°F';
  const temps = scenes.map(({ temperature_c }) => temperature_c);
  const minTemp = Math.min(...temps);
  const maxTemp = Math.max(...temps);
  const segments = scenes.map(({ start, end, temperature_c }) => {
    const target = fahrenheit ? temperature_c * 9 / 5 + 32 : temperature_c;
    const until = end === '00:00' ? '23:59' : end;
    const title = `${start}–${until} · ${view.fmt(target)} ${fahrenheit ? '°F' : '°C'}`;
    const opacity = maxTemp > minTemp ? 0.45 + 0.55 * (temperature_c - minTemp) / (maxTemp - minTemp) : 1;
    return { start: minutes(start), end: minutes(until), title, opacity };
  });
  return html`<div class="heater-saved">
    ${segments.map((s) => html`<p>${s.title}</p>`)}
    ${showTimeline ? view.timeline(segments, '#ea580c') : nothing}
  </div>`;
}

function renderSchedulePage(view: View, p: HeaterLayout['parts']): TemplateResult {
  const { t } = view;
  const id = p.heater_mode;
  const available = view.available(id);
  const pending = view.actionState('heater_schedule') === 'pending';
  const fahrenheit = view.unit(p.heater_temperature) === '°F';
  const tempUnit = fahrenheit ? '°F' : '°C';
  const minTemp = fahrenheit ? 50 : MIN_TEMP_C;
  const maxTemp = fahrenheit ? 95 : MAX_TEMP_C;
  const saved = view.state(id)?.attributes.saved_heater_schedule ?? [];
  const draft: readonly HeaterPeriodDraft[] = view.heaterScheduleDraft
    ?? saved.map((s) => ({
      start: s.start,
      end: s.end,
      temperature: toDisplayTemp(s.temperature_c, fahrenheit),
    }));
  const draftChanged = view.heaterScheduleDraft !== undefined && !sameHeaterSchedule(draft, saved, fahrenheit);
  const allValid = draft.length > 0 && draft.every((period) => validHeaterPeriod(period, fahrenheit));
  const update = (index: number, patch: Partial<HeaterPeriodDraft>) => {
    view.setHeaterScheduleDraft(draft.map((period, i) => (i === index ? { ...period, ...patch } : period)));
  };
  const save = () => {
    if (!allValid) return;
    const periods = draft.map((period) => ({
      start: period.start,
      end: period.end,
      temperature_c: toCelsius(Number(period.temperature), fahrenheit),
    }));
    view.run(id, 'chihiros.set_heater_schedule', { periods }, {
      success: t.scheduleSaved,
      schedule: true,
      feedbackKey: 'heater_schedule',
      onSuccess: () => view.setHeaterScheduleDraft(undefined),
    });
  };
  const clear = () => {
    view.run(id, 'chihiros.set_heater_schedule', { periods: [] }, {
      confirm: t.clearHeaterConfirm,
      confirmLabel: t.clearHeater,
      destructive: true,
      success: t.heaterCleared,
      schedule: true,
      feedbackKey: 'heater_schedule',
      onSuccess: () => view.setHeaterScheduleDraft(undefined),
    });
  };
  return html`
    ${view.settingsHead(view.heading, t.editLightSchedule)}
    ${savedSchedule(view, p, false)}
    <div><h3>${t.scheduleDraft}</h3>
      <p class="hint">${t.scheduleHint}</p>
    </div>
    ${draftChanged ? html`<p class="warn">${t.heaterDraftChanged}</p>` : nothing}
    <fieldset class="stack" ?disabled=${pending}>
      ${draft.length ? draft.map((period, index) => {
        const context = t.period(index + 1);
        const startOk = /^\d{2}:\d{2}$/.test(period.start);
        const endOk = /^\d{2}:\d{2}$/.test(period.end) && period.end !== period.start;
        const temp = Number(period.temperature);
        const tempOk = period.temperature.trim() !== '' && Number.isFinite(temp) && temp >= minTemp && temp <= maxTemp;
        return html`<div class="grid3">
          <div class="period-head"><b class="rowlabel">${context}</b>
            <button class="icon" aria-label=${t.removePeriod(index + 1)} title=${t.removePeriod(index + 1)}
              @click=${() => view.setHeaterScheduleDraft(draft.filter((_, i) => i !== index))}>${icon('minus')}</button></div>
          <label>${t.start}<input type="time" aria-label=${`${context} · ${t.start}`} .value=${live(period.start)}
            aria-invalid=${startOk ? 'false' : 'true'}
            @input=${(ev: Event) => update(index, { start: (ev.currentTarget as HTMLInputElement).value })}></label>
          <label>${t.end}<input type="time" aria-label=${`${context} · ${t.end}`} .value=${live(period.end)}
            aria-invalid=${endOk ? 'false' : 'true'}
            @input=${(ev: Event) => update(index, { end: (ev.currentTarget as HTMLInputElement).value })}></label>
          <label>${t.temp} (${tempUnit})<input type="number" min=${minTemp} max=${maxTemp} step="0.1"
            aria-label=${`${context} · ${t.temp}`} .value=${live(period.temperature)}
            aria-invalid=${tempOk ? 'false' : 'true'}
            @input=${(ev: Event) => update(index, { temperature: (ev.currentTarget as HTMLInputElement).value })}></label>
        </div>`;
      }) : html`<p class="hint">${t.noPeriods}</p>`}
      ${draft.length < MAX_HEATER_PERIODS ? html`<div class="actions">
        <button class=${draft.length ? nothing : 'primary'}
          @click=${() => view.setHeaterScheduleDraft([...draft, { start: '08:00', end: '22:00', temperature: fahrenheit ? '77' : '25' }])}>${t.addPeriod}</button>
      </div>` : nothing}
      ${draft.length || draftChanged ? html`<div class="actions">
        ${draft.length ? html`<button class="primary" ?disabled=${!available || !allValid} @click=${save}>${pending ? t.saving : t.heaterSaveReplace}</button>` : nothing}
        ${draftChanged ? html`<button type="button" ?disabled=${pending} @click=${() => view.setHeaterScheduleDraft(undefined)}>${t.discardDraft}</button>` : nothing}
      </div>` : nothing}
    </fieldset>
    ${!draft.length ? html`<details class="heater-more-actions">
      <summary>${t.heaterMoreActions}</summary>
      <div class="actions">
        <button ?disabled=${!available || pending} @click=${clear}>${t.clearHeater}</button>
      </div>
    </details>` : nothing}
    ${pending ? html`<p class="note" role="status">${t.updating}</p>` : view.feedback('heater_schedule')}`;
}

export function renderHeater(view: View, layout: HeaterLayout, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  const mode = view.value(p.heater_mode);
  const runtimeHours = num(view.value(p.heater_work_time_hours));
  const fahrenheit = view.unit(p.heater_temperature) === '°F';
  const saved = view.state(p.heater_mode)?.attributes.saved_heater_schedule ?? [];
  const draftNotice = view.heaterScheduleDraft !== undefined
    && !sameHeaterSchedule(view.heaterScheduleDraft, saved, fahrenheit)
    ? html`<p class="warn">${t.heaterDraftChanged}</p>` : nothing;
  const unitLabel = (label: string, id: EntityId) => withUnit(view, label, id);
  if (page === 'schedule') return renderSchedulePage(view, p);
  if (page === 'settings') {
    return html`
      ${view.settingsHead()}
      ${p.heater_mode ? html`<section class="settings-section">
        <div><h3>${t.heaterAutoLabel}</h3></div>
        ${draftNotice}
        <div class="actions"><button data-settings-trigger="schedule"
          @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>
      </section>` : nothing}
      ${p.heater_reset_work_time ? html`<details class="heater-more-actions">
        <summary>${t.heaterMoreActions}</summary>
        ${view.command(t.heaterResetRuntime, p.heater_reset_work_time, 'button.press', {}, {
          confirm: t.heaterResetRuntimeConfirm, confirmLabel: t.heaterResetRuntime, destructive: true,
          success: t.heaterRuntimeResetDone,
        })}
      </details>` : nothing}
      ${runtimeHours !== null ? html`<div class="meter">
        <div class="meterhead"><span>${t.heaterRuntime(view.fmt(runtimeHours, 0))}</span>
          <strong>${Math.round(Math.min(1, runtimeHours / 2160) * 100)}%</strong></div>
        <div class="track"><i style=${`width:${Math.min(100, runtimeHours / 2160 * 100).toFixed(1)}%`}></i></div>
        ${runtimeHours > 1944 ? html`<p class="warn">${t.heaterCleanWarning}</p>` : nothing}
      </div>` : nothing}
      <div class="settings-section">
        <p class="hint">${t.immediateHint} ${t.heaterManualWarning}</p>
        <div class="grid2">
          ${view.field(unitLabel(t.heaterConfiguredPower, p.heater_power), p.heater_power, 'number')}
          ${view.field(unitLabel(t.protection, p.heater_protector_temperature), p.heater_protector_temperature, 'number')}
        </div>
        ${p.heater_power ? html`<div class="power-presets" role="group" aria-label=${t.heaterConfiguredPower}>
          ${[200, 400, 800, 1200, 1600, 2000].map((watts) => {
            const current = num(view.value(p.heater_power)) === watts;
            return html`<button type="button" class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
              ?disabled=${!view.available(p.heater_power) || view.actionState('heater_power_preset') === 'pending'}
              @click=${() => {
                if (!current) view.run(p.heater_power, 'number.set_value', { value: watts }, { feedbackKey: 'heater_power_preset' });
              }}>${watts} W</button>`;
          })}
        </div>${view.feedback('heater_power_preset')}` : nothing}
        ${view.switchControl(t.autoPower, p.heater_auto_heating, t.heaterPowerHint)}
      </div>
      <div class="settings-section">
        ${view.field(unitLabel(t.calibration, p.heater_calibration_temperature), p.heater_calibration_temperature, 'number', {
          confirm: (value) => t.heaterCalibrationConfirm(`${value}${view.unit(p.heater_calibration_temperature) ? ` ${view.unit(p.heater_calibration_temperature)}` : ''}`),
        })}
        <p class="hint">${t.heaterCalibrationHint}</p>
        ${view.switchControl(t.backlight, p.heater_backlight)}
        ${p.heater_temperature_unit ? html`<fieldset><legend>${t.heaterDisplayUnit}</legend>${view.options(p.heater_temperature_unit, 'chips')}</fieldset>` : nothing}
      </div>`;
  }

  const tempId = p.heater_current_temperature_celsius || p.heater_current_temperature_fahrenheit;
  const unit = view.unit(tempId);
  const targetId = p.heater_temperature;
  const target = view.numberValue(targetId);
  const temperature = num(view.value(tempId));
  const power = num(view.value(p.heater_measured_power_watts));
  const max = num(view.value(p.heater_power_watts)) ?? num(view.value(p.heater_power));
  const share = power !== null && max !== null && max > 0 ? Math.max(0, Math.min(1, power / max)) : null;
  const alarm = view.value(p.heater_alarms);
  const alarmList = (view.state(p.heater_alarms)?.attributes.alarms as readonly string[] | undefined)
    ?? (alarm && alarm !== 'ok' ? alarm.split(',').map((item) => item.trim()).filter(Boolean) : []);
  const status = power === null ? (temperature === null ? t.waitingReadings : t.waitingPower)
    : power > 0 ? t.heating(view.fmt(power, 0)) : t.idle;
  return html`
    ${view.head(status, view.available(tempId))}
    ${alarmList.map((key) => {
      const tip = (t.heaterAlarmTips as Readonly<Record<string, string>>)[key];
      return html`<p class="warn" role="alert">${tip ?? t.alarm(view.label(p.heater_alarms, key))}</p>`;
    })}
    ${runtimeHours !== null && runtimeHours > 1944 ? html`<p class="warn">${t.heaterCleanWarning} (${t.heaterRuntime(view.fmt(runtimeHours, 0))})</p>` : nothing}
    ${p.heater_mode ? html`<div class="mode-picker" role="group" aria-label=${t.heaterMode}>
      ${view.options(p.heater_mode, 'chips', { manual: t.heaterManualLabel, auto: t.heaterAutoLabel })}
    </div>` : nothing}
    <div class="big">
      ${temperature !== null ? html`<div><button type="button" class="metric" @click=${() => view.moreInfo(tempId)}>
        <span class="hint">${t.heaterWater}</span>
        <span class="value">${view.fmt(temperature)}</span><span class="unit">${unit}</span>
      </button></div>`
        : power !== null ? html`<span class="hint">${t.waitingTemperature}</span>` : nothing}
      ${mode === 'manual' ? html`<div class="stepper">
        <button class="icon" aria-label=${t.lower} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, -1)}>${icon('minus')}</button>
        <div><small>${t.target}</small><strong>${view.fmt(target)} ${view.unit(targetId)}</strong></div>
        <button class="icon" aria-label=${t.raise} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, 1)}>${icon('plus')}</button>
      </div>` : nothing}
    </div>
    ${view.feedback(targetId)}
    ${mode === 'manual' || mode === 'auto' ? nothing : html`<p class="hint">${t.heaterUnknownMode}</p>`}
    ${power !== null && power > 0 ? html`<div class="meter">
      <div class="meterhead"><span>${t.currentPower}</span><strong>${view.fmt(power, 0)} W${max !== null ? ` / ${view.fmt(max, 0)} W` : ''}</strong></div>
      ${share === null ? nothing : html`<div class="track"><i style=${`width:${(share * 100).toFixed(1)}%`}></i></div>`}
    </div>` : nothing}
    ${mode === 'auto' ? savedSchedule(view, p) : nothing}
    ${draftNotice}
    ${p.heater_mode && (mode === 'auto' || draftNotice !== nothing) ? html`<div class="actions">
      <button data-settings-trigger="schedule" @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button>
    </div>` : nothing}`;
}
