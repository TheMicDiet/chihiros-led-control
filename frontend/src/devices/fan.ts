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
    }, { success: t.fanScheduleSaved, schedule: true, feedbackKey: 'fan_schedule' });
  };
  const clear = () => {
    view.run(id, 'chihiros.set_fan_schedule', { periods: [] },
      { success: t.fanScheduleCleared, schedule: true, feedbackKey: 'fan_schedule' });
  };
  return html`<section class="settings-section">
    <div><h3>${t.fanSchedule}</h3><p class="hint">${t.fanScheduleHint}</p></div>
    ${savedText ? html`<p class="hint"><strong>${t.savedProgram}</strong> · ${savedText}</p>` : nothing}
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
        <label>${t.fanSpeed} (%)
          <input type="number" min="0" max="100" step="1" .value=${live(period.speed)}
            aria-invalid=${speedOk ? 'false' : 'true'}
            @input=${(ev: Event) => updatePeriod(index, { speed: (ev.currentTarget as HTMLInputElement).value })}>
        </label>
        <div class="weekdays">${t.weekdays.map(([label, name], dayIdx) => {
          const bit = 1 << dayIdx;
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
    ${view.switchControl(t.fanEco, ecoId)}
    <div class="actions">
      <button class="primary" ?disabled=${!available || !allValid || view.actionState('fan_schedule') === 'pending'} @click=${save}>${t.fanScheduleSave}</button>
      ${saved.length ? html`<button ?disabled=${!available || view.actionState('fan_schedule') === 'pending'} @click=${clear}>${t.fanScheduleClear}</button>` : nothing}
    </div>
    ${view.feedback('fan_schedule')}
  </section>`;
}

export function renderFan(view: View, layout: FanLayout, settings: boolean): TemplateResult {
  const { t } = view;
  const p = layout.parts;
  const id = p.fan;
  const state = view.state(id);
  const available = view.available(id);
  const auto = state?.attributes.preset_mode === 'Auto';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  const temp = view.value(p.fan_temperature_celsius);
  const unit = view.unit(p.fan_temperature_celsius) || '°C';
  const saved = state?.attributes.saved_fan_schedule ?? [];
  const lowTemp = num(view.value(p.fan_low_temp));
  const highTemp = num(view.value(p.fan_high_temp));
  const hysteresisBad = lowTemp !== null && highTemp !== null && lowTemp >= highTemp;
  const withUnit = (label: string, entity: EntityId): string => {
    const u = view.unit(entity);
    return u ? `${label} (${u})` : label;
  };
  if (settings) {
    return html`${view.settingsHead()}
      <section class="settings-section">
        <div><h3>${t.fan}</h3><p class="hint">${t.fanImmediate}</p>
          ${presets.length ? html`<p class="hint">${t.fanAutoHint}</p>` : nothing}</div>
        ${presets.length ? html`<div class="chips">${presets.map((preset) => {
          const current = state?.attributes.preset_mode === preset;
          return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
            ?disabled=${!available} @click=${() => {
              if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
            }}>${preset === 'Auto' ? t.fanAuto : t.fanManual}</button>`;
        })}</div>${view.feedback(id)}` : nothing}
        <div class="grid2">
          ${p.fan_low_temp ? view.field(withUnit(t.fanStop, p.fan_low_temp), p.fan_low_temp, 'number') : nothing}
          ${p.fan_high_temp ? view.field(withUnit(t.fanStart, p.fan_high_temp), p.fan_high_temp, 'number') : nothing}
        </div>
        ${hysteresisBad ? html`<p class="warn" role="alert">${t.fanHysteresisWarn}</p>` : nothing}
        ${p.fan_alert_temp ? view.field(withUnit(t.fanAlertTemp, p.fan_alert_temp), p.fan_alert_temp, 'number') : nothing}
        ${p.fan_calibrate_temp ? view.field(withUnit(t.calibration, p.fan_calibrate_temp), p.fan_calibrate_temp, 'number', {
          confirm: (value) => t.heaterCalibrationConfirm(`${value}${view.unit(p.fan_calibrate_temp) ? ` ${view.unit(p.fan_calibrate_temp)}` : ''}`),
        }) : nothing}
      </section>
      ${renderScheduleSection(view, id, p.fan_eco_mode, available)}`;
  }
  const bits = [
    auto ? t.fanAuto : saved.length ? t.fanSchedule : state?.attributes.preset_mode === 'Manual' ? t.fanManual : '',
    !auto && percentage != null ? `${view.fmt(percentage, 0)}%` : '',
    temp !== null ? `${view.fmt(temp)} ${unit}` : '',
  ].filter(Boolean);
  const ecoOn = view.value(p.fan_eco_mode) === 'on';
  const todayBit = 1 << view.weekdayIndex;
  const yesterdayBit = 1 << ((view.weekdayIndex + 6) % 7);
  const nowMin = view.minuteOfDay;
  const timelineSegments = saved.flatMap((period) => {
    const mask = period.weekdays || 127;
    const start = minutes(period.start);
    const end = minutes(period.end);
    const title = `${period.start}–${period.end} · ${period.speed}%`;
    const active = !auto && (start < end
      ? ((mask & todayBit) !== 0 && nowMin >= start && nowMin < end)
      : (((mask & todayBit) !== 0 && nowMin >= start) || ((mask & yesterdayBit) !== 0 && nowMin < end)));
    const opacity = active ? 1 : 0.65;
    if (end > start) return (mask & todayBit) !== 0 ? [{ start, end, title, opacity }] : [];
    const parts: { start: number; end: number; title: string; opacity: number }[] = [];
    if ((mask & yesterdayBit) !== 0 && end > 0) parts.push({ start: 0, end, title, opacity });
    if ((mask & todayBit) !== 0 && start < 1440) parts.push({ start, end: 1440, title, opacity });
    return parts;
  });
  const activePeriod = !auto ? saved.find((period) => {
    const mask = period.weekdays || 127;
    const start = minutes(period.start);
    const end = minutes(period.end);
    return start < end
      ? ((mask & todayBit) !== 0 && nowMin >= start && nowMin < end)
      : (((mask & todayBit) !== 0 && nowMin >= start) || ((mask & yesterdayBit) !== 0 && nowMin < end));
  }) : undefined;
  return html`
    ${view.head(bits.join(' · '), available)}
    ${presets.length ? html`<div class="mode-picker" role="group" aria-label=${t.fan}>
      <div class="chips">
        ${presets.map((preset) => {
          const current = state?.attributes.preset_mode === preset;
          return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
            ?disabled=${!available} @click=${() => {
              if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
            }}>${preset === 'Auto' ? t.fanAuto : t.fanManual}</button>`;
        })}
      </div>
    </div>` : nothing}
    <button class="text-action" data-settings-trigger="fan-schedule"
      @click=${() => view.open(undefined, 'fan-schedule')}>${t.fanSchedule}</button>
    ${saved.length ? html`<section class="light-plan">
      <h3>${t.savedProgram}${ecoOn ? ` · ${t.fanEco}` : ''}</h3>
      ${activePeriod ? html`<p class="note">${activePeriod.start}–${activePeriod.end} · ${activePeriod.speed}%</p>` : nothing}
      ${saved.map((period) => html`<p class="hint">${period.start}–${period.end} · ${period.speed}%</p>`)}
      ${timelineSegments.length ? view.timeline(timelineSegments, '#0284c7') : nothing}
    </section>` : nothing}
    ${view.switchControl(t.fan, id, undefined, auto ? { confirm: t.fanOffAutoConfirm } : undefined)}
    ${percentage != null && !auto ? html`<div class="lightrow">
      <label for=${`${id}-speed`}>${t.fanSpeed}</label>
      <input id=${`${id}-speed`} type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
        style=${`--level:${percentage}%`} .value=${live(String(percentage))}
        ?disabled=${!available}
        @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
        @change=${() => view.commitNumber(id)}>
      <output>${view.fmt(percentage, 0)}%</output>
    </div>` : nothing}
    ${view.feedback(id)}`;
}
