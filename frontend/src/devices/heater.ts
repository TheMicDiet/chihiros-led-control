import { html, nothing, type TemplateResult } from 'lit';
import type { HeaterLayout } from '../ha';
import { hhmm, icon, minutes, num, type View } from '../ui';

export function renderHeater(view: View, layout: HeaterLayout, settings: boolean): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  if (settings) {
    return html`
      ${view.settingsHead()}
      <p class="hint">${t.scheduleHint}</p>
      <p class="hint">${t.unused}</p>
      ${[1, 2, 3, 4, 5].map((n) => html`<div class="grid3"><b class="rowlabel">${t.period(n)}</b>
        ${view.field(t.lightOn, p[`heater_scene_${n}_start`], 'time')}
        ${view.field(t.lightOff, p[`heater_scene_${n}_end`], 'time')}
        ${view.field(t.temp, p[`heater_scene_${n}_temperature`], 'number', { step: 0.5 })}</div>`)}
      ${view.pressButton(t.saveSchedule, p.heater_schedule_save)}
      <div class="settings-section">
        <div class="grid2">
          ${view.field(t.power, p.heater_power, 'number')}
          ${view.field(t.protection, p.heater_protector_temperature, 'number', { step: 0.5 })}
          ${view.field(t.calibration, p.heater_calibration_temperature, 'number', { step: 0.1 })}
        </div>
        ${view.switchControl(t.autoPower, p.heater_auto_heating)}
        ${view.switchControl(t.backlight, p.heater_backlight)}
        ${p.heater_temperature_unit ? html`<fieldset><legend>${t.unit}</legend>${view.options(p.heater_temperature_unit, 'chips')}</fieldset>` : nothing}
      </div>`;
  }

  const tempId = p.heater_current_temperature_celsius || p.heater_current_temperature_fahrenheit;
  const unit = view.state(tempId)?.attributes.unit_of_measurement || '°C';
  const targetId = p.heater_temperature;
  const target = view.numberValue(targetId);
  const temperature = num(view.value(tempId));
  const power = num(view.value(p.heater_measured_power_watts));
  const max = num(view.value(p.heater_power_watts)) ?? num(view.value(p.heater_power));
  const share = power !== null && max !== null && max > 0 ? Math.max(0, Math.min(1, power / max)) : null;
  const alarm = view.value(p.heater_alarms);
  const scenes = [1, 2, 3, 4, 5].flatMap((n) => {
    const start = hhmm(view.value(p[`heater_scene_${n}_start`]));
    const end = hhmm(view.value(p[`heater_scene_${n}_end`]));
    const temp = view.value(p[`heater_scene_${n}_temperature`]);
    return start && end && start !== end ? [{ start, end, temp }] : [];
  });
  const status = power === null ? (temperature === null ? t.waitingReadings : t.waitingPower)
    : power > 0 ? t.heating(view.fmt(power, 0)) : t.idle;
  return html`
    ${view.head(status, view.available(tempId))}
    <div class="big">
      ${temperature !== null ? html`<div><span class="value">${view.fmt(temperature)}</span><span class="unit">${unit}</span></div>`
        : power !== null ? html`<span class="hint">${t.waitingTemperature}</span>` : nothing}
      <div class="stepper">
        <button class="icon" aria-label=${t.lower} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, -1)}>${icon('minus')}</button>
        <div><small>${t.target}</small><strong>${view.fmt(target)} ${unit}</strong></div>
        <button class="icon" aria-label=${t.raise} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, 1)}>${icon('plus')}</button>
      </div>
    </div>
    ${power === null ? nothing : html`<div class="meter">
      <div class="meterhead"><span>${t.currentPower}</span><strong>${view.fmt(power, 0)} W${max !== null ? ` / ${view.fmt(max, 0)} W` : ''}</strong></div>
      ${share === null ? nothing : html`<div class="track"><i style=${`width:${(share * 100).toFixed(1)}%`}></i></div>`}
    </div>`}
    ${alarm && alarm !== 'ok' ? html`<p class="warn">${t.alarm(view.label(p.heater_alarms, alarm))}</p>` : nothing}
    ${p.heater_mode ? html`<fieldset><legend>${t.mode}</legend>${view.options(p.heater_mode, 'chips')}</fieldset>` : nothing}
    ${scenes.length ? html`<div>
      <p class="hint">${t.scheduleDraft}</p>
      ${scenes.map((s) => html`<p class="hint">${s.start}–${s.end} · ${view.fmt(s.temp)} ${unit}</p>`)}
      ${view.timeline(scenes.map((s) => ({ start: minutes(s.start), end: minutes(s.end), title: `${s.start}–${s.end} · ${view.fmt(s.temp)} ${unit}` })), '#ea580c')}
    </div>` : nothing}`;
}
