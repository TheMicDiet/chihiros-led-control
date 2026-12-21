import './fan-history';
import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { EntityId, FanLayout } from '../ha';
import { icon, minutes, num, type FanPeriodDraft, type View } from '../ui';

const MAX_FAN_PERIODS = 5;

function validPeriod(p: FanPeriodDraft): boolean {
  const speed = Number(p.speed);
  return /^\d{2}:\d{2}$/.test(p.start) && /^\d{2}:\d{2}$/.test(p.end) && p.start !== p.end
    && p.speed.trim() !== '' && Number.isInteger(speed) && speed >= 0 && speed <= 100 && p.weekdays > 0;
}

function renderScheduleSection(
  view: View,
  id: EntityId,
  ecoId: EntityId,
  available: boolean,
): TemplateResult | typeof nothing {
  if (!id) return nothing;
  const { t } = view;
  const pending = view.actionState('fan_schedule') === 'pending';
  const saved = view.state(id)?.attributes.saved_fan_schedule ?? [];
  const draft: readonly FanPeriodDraft[] = view.fanScheduleDraft ?? (saved.length
    ? saved.map((p) => ({ start: p.start, end: p.end, speed: String(p.speed), weekdays: p.weekdays || 127 }))
    : [{ start: '09:00', end: '21:00', speed: '60', weekdays: 127 }]);
  const allValid = draft.length > 0 && draft.every(validPeriod);
  const savedText = saved.length
    ? saved.map((p) => `${p.start}–${p.end} · ${p.speed}%`).join(' · ')
    : null;
  const updatePeriod = (index: number, patch: Partial<FanPeriodDraft>) => {
    view.setFanScheduleDraft(draft.map((p, i) => (i === index ? { ...p, ...patch } : p)));
  };
  const save = () => {
    if (!allValid) return;
    view.run(id, 'chihiros.set_fan_schedule', {
      periods: draft.map((p) => ({ start: p.start, end: p.end, speed: Number(p.speed), weekdays: p.weekdays })),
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
      const startOk = /^\d{2}:\d{2}$/.test(period.start);
      const endOk = /^\d{2}:\d{2}$/.test(period.end) && period.end !== period.start;
      const speed = Number(period.speed);
      const speedOk = period.speed.trim() !== '' && Number.isInteger(speed) && speed >= 0 && speed <= 100;
      return html`<article class="stack">
        <div class="period-head"><strong>${t.period(index + 1)}</strong>
          ${draft.length > 1 ? html`<button class="icon" aria-label=${t.fanScheduleRemove(index + 1)}
            @click=${() => view.setFanScheduleDraft(draft.filter((_, i) => i !== index))}>${icon('minus')}</button>` : nothing}
        </div>
        <div class="grid2">
          <label>${t.start}<input type="time" .value=${live(period.start)} aria-invalid=${startOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { start: (ev.currentTarget as HTMLInputElement).value })}></label>
          <label>${t.end}<input type="time" .value=${live(period.end)} aria-invalid=${endOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { end: (ev.currentTarget as HTMLInputElement).value })}></label>
        </div>
        <label>${t.fanScheduleSpeed} (%)
          <input type="number" min="0" max="100" step="1" .value=${live(period.speed)}
            aria-invalid=${speedOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { speed: (ev.currentTarget as HTMLInputElement).value })}>
        </label>
        <div class="weekdays">${t.weekdays.map(([label, name], dayIdx) => {
          const bit = 0x40 >> dayIdx;
          const pressed = (period.weekdays & bit) !== 0;
          const last = period.weekdays === bit;
          return html`<button type="button" aria-label=${name}
            aria-pressed=${pressed} aria-disabled=${last}
            @click=${() => { if (!last) updatePeriod(index, { weekdays: period.weekdays ^ bit }); }}>${label}</button>`;
        })}</div>
      </article>`;
    })}
    ${!allValid ? html`<p class="field-error" role="alert">${t.fixFields}</p>` : nothing}
    ${draft.length < MAX_FAN_PERIODS ? html`<div class="actions">
      <button @click=${() => view.setFanScheduleDraft([...draft, { start: '12:00', end: '18:00', speed: '60', weekdays: 127 }])}>${t.fanScheduleAdd}</button>
    </div>` : nothing}
    <div class="actions">
      <button class="primary" ?disabled=${!available || !allValid} @click=${save}>${t.fanScheduleSave}</button>
      ${saved.length ? html`<button ?disabled=${!available} @click=${clear}>${t.fanScheduleClear}</button>` : nothing}
    </div>
    </fieldset>
    ${view.switchControl(t.fanEco, ecoId)}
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
  const withUnit = (label: string, entity: EntityId): string => {
    const u = view.unit(entity);
    return u ? `${label} (${u})` : label;
  };
  if (page === 'schedule') {
    return html`${view.settingsHead(view.heading, t.fanSchedule)}
      ${renderScheduleSection(view, id, p.fan_eco_mode, available)}`;
  }
  if (page === 'settings') {
    return html`${view.settingsHead()}
      <section class="settings-section">
        <div><h3>${t.fan}</h3><p class="hint">${t.fanTempImmediate}</p></div>
        ${p.fan_alert_temp ? view.field(withUnit(t.fanAlertTemp, p.fan_alert_temp), p.fan_alert_temp, 'number') : nothing}
        ${p.fan_calibrate_temp ? view.field(withUnit(t.calibration, p.fan_calibrate_temp), p.fan_calibrate_temp, 'number', {
          confirm: (value) => t.fanCalibrationConfirm(`${value}${view.unit(p.fan_calibrate_temp) ? ` ${view.unit(p.fan_calibrate_temp)}` : ''}`),
        }) : nothing}
      </section>`;
  }
  const bits = [
    auto ? t.fanModeAuto : timed ? t.fanTimed : presetMode === 'Manual' ? t.fanModeManual : '',
    !auto && !timed && percentage != null ? `${view.fmt(percentage, 0)}%` : '',
  ].filter(Boolean);
  const ecoOn = view.value(p.fan_eco_mode) === 'on';
  const todayBit = 0x40 >> view.weekdayIndex;
  const yesterdayBit = 0x40 >> ((view.weekdayIndex + 6) % 7);
  const nowMin = view.minuteOfDay;
  const timelineSegments = saved.flatMap((period) => {
    const mask = period.weekdays || 127;
    const start = minutes(period.start);
    const end = minutes(period.end);
    if (start === end) return [];
    const title = `${period.start}–${period.end} · ${period.speed}%`;
    const active = timed && (start < end
      ? ((mask & todayBit) !== 0 && nowMin >= start && nowMin < end)
      : (((mask & todayBit) !== 0 && nowMin >= start) || ((mask & yesterdayBit) !== 0 && nowMin < end)));
    const opacity = active ? 1 : 0.65;
    if (end > start) return (mask & todayBit) !== 0 ? [{ start, end, title, opacity }] : [];
    const parts: { start: number; end: number; title: string; opacity: number }[] = [];
    if ((mask & yesterdayBit) !== 0 && end > 0) parts.push({ start: 0, end, title, opacity });
    if ((mask & todayBit) !== 0 && start < 1440) parts.push({ start, end: 1440, title, opacity });
    return parts;
  });
  return html`
    ${view.head(bits.join(' · '), available)}
    ${presets.length ? html`<div class="mode-picker" role="group" aria-label=${t.fan}>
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
    ${temp !== null || ambientTemp !== null || humidity !== null ? html`<div class="big">
      ${temp !== null ? html`<div><div class="hint">${t.heaterWater}</div>
        <span class="value">${view.fmt(temp)}</span><span class="unit">${unit}</span></div>` : nothing}
      ${ambientTemp !== null ? html`<div><div class="hint">${t.fanAmbientTemp}</div>
        <span class="value">${view.fmt(ambientTemp)}</span><span class="unit">${ambientUnit}</span></div>` : nothing}
      ${humidity !== null ? html`<div><div class="hint">${t.fanHumidity}</div>
        <span class="value">${view.fmt(humidity)}</span><span class="unit">${humidityUnit}</span></div>` : nothing}
    </div>` : nothing}
    ${p.fan_temperature_celsius ? html`<chihiros-fan-temperature-history
      .hass=${view.hass} .view=${view} .entity=${p.fan_temperature_celsius} .unit=${unit} .labels=${t}>
    </chihiros-fan-temperature-history>` : nothing}
    ${auto ? html`<section class="settings-section">
      <div class="grid2">
        ${p.fan_low_temp ? view.field(withUnit(t.fanStop, p.fan_low_temp), p.fan_low_temp, 'number') : nothing}
        ${p.fan_high_temp ? view.field(withUnit(t.fanStart, p.fan_high_temp), p.fan_high_temp, 'number') : nothing}
      </div>
      ${hysteresisBad ? html`<p class="warn" role="alert">${t.fanHysteresisWarn}</p>` : nothing}
    </section>` : nothing}
    ${timed ? html`<section class="light-plan">
      ${ecoOn ? html`<p class="hint">${t.fanEco}</p>` : nothing}
      ${saved.map((period) => html`<p class="hint">${period.start}–${period.end} · ${period.speed}%</p>`)}
      ${timelineSegments.length ? view.timeline(timelineSegments, '#0284c7') : nothing}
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
    ${timed ? html`<div class="actions"><button data-settings-trigger="schedule"
      @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>` : nothing}
    ${view.feedback(id)}`;
}
