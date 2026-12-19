import { html, nothing, type TemplateResult } from 'lit';
import type { EntityId, HeaterLayout } from '../ha';
import { hhmm, icon, minutes, num, type View } from '../ui';

function savedSchedule(view: View, p: HeaterLayout['parts']) {
  const { t } = view;
  const scenes = view.state(p.heater_schedule_save)?.attributes.saved_heater_schedule;
  if (!scenes) return html`<p class="note">${t.heaterNoRecord}</p>`;
  if (!scenes.length) return html`<p class="note">${t.heaterEmpty}</p>`;

  // Stored targets are native Celsius, unlike HA's converted number states.
  const fahrenheit = (view.unit(p.heater_scene_1_temperature) || view.unit(p.heater_temperature)) === '°F';
  const segments = scenes.map(({ start, end, temperature_c }) => {
    const target = fahrenheit ? temperature_c * 9 / 5 + 32 : temperature_c;
    const until = end === '00:00' ? '23:59' : end;
    const title = `${start}–${until} · ${view.fmt(target)} ${fahrenheit ? '°F' : '°C'}`;
    return { start: minutes(start), end: minutes(until), title };
  });
  return html`<div class="heater-saved">
    <strong>${t.heaterSaved}</strong>
    ${segments.map((s) => html`<p>${s.title}</p>`)}
    ${view.timeline(segments, '#ea580c')}
  </div>`;
}

export function renderHeater(view: View, layout: HeaterLayout, settings: boolean): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  const mode = view.value(p.heater_mode);
  const draftChanged = view.state(p.heater_schedule_save)?.attributes.schedule_dirty;
  const draftNotice = draftChanged ? html`<p class="warn">${t.heaterDraftChanged}</p>` : nothing;
  const withUnit = (label: string, id: EntityId): string => {
    const unit = view.unit(id);
    return unit ? `${label} (${unit})` : label;
  };
  if (settings) {
    const sceneIds = [1, 2, 3, 4, 5].flatMap((n) => [
      p[`heater_scene_${n}_start`], p[`heater_scene_${n}_end`], p[`heater_scene_${n}_temperature`],
    ]);
    const empty = [1, 2, 3, 4, 5].every((n) =>
      hhmm(view.value(p[`heater_scene_${n}_start`])) === hhmm(view.value(p[`heater_scene_${n}_end`])));
    return html`
      ${view.settingsHead()}
      ${savedSchedule(view, p)}
      <div><h3>${t.scheduleDraft}</h3>
        <p class="hint">${t.scheduleHint} ${t.unused}</p>
      </div>
      ${draftNotice}
      ${[1, 2, 3, 4, 5].map((n) => {
        const context = t.period(n);
        const temperatureId = p[`heater_scene_${n}_temperature`];
        return html`<div class="grid3"><b class="rowlabel">${context}</b>
          ${view.field(t.start, p[`heater_scene_${n}_start`], 'time', { context })}
          ${view.field(t.end, p[`heater_scene_${n}_end`], 'time', { context })}
          ${view.field(withUnit(t.temp, temperatureId), temperatureId, 'number', { context })}</div>`;
      })}
      ${view.pressButton(empty ? t.clearHeater : t.heaterSaveReplace, p.heater_schedule_save, undefined, {
        depends: sceneIds, disabled: sceneIds.some((id) => view.value(id) === null),
        confirm: empty ? t.clearHeaterConfirm : t.heaterReplaceConfirm, success: empty ? t.heaterCleared : t.scheduleSaved,
      })}
      <div class="settings-section">
        <p class="hint">${t.immediateHint} ${t.heaterManualWarning}</p>
        <div class="grid2">
          ${view.field(withUnit(t.heaterConfiguredPower, p.heater_power), p.heater_power, 'number')}
          ${view.field(withUnit(t.protection, p.heater_protector_temperature), p.heater_protector_temperature, 'number')}
        </div>
        ${view.switchControl(t.autoPower, p.heater_auto_heating, t.heaterPowerHint)}
      </div>
      <div class="settings-section">
        ${view.field(withUnit(t.calibration, p.heater_calibration_temperature), p.heater_calibration_temperature, 'number', {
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
  const status = power === null ? (temperature === null ? t.waitingReadings : t.waitingPower)
    : power > 0 ? t.heating(view.fmt(power, 0)) : t.idle;
  return html`
    ${view.head(status, view.available(tempId))}
    ${alarm && alarm !== 'ok' ? html`<p class="warn">${t.alarm(view.label(p.heater_alarms, alarm))}</p>` : nothing}
    ${p.heater_mode ? html`<fieldset class="mode-picker"><legend>${t.heaterMode}</legend>
      ${view.options(p.heater_mode, 'chips', { manual: t.heaterManualLabel, auto: t.heaterAutoLabel })}
    </fieldset>` : nothing}
    <div class="big">
      ${temperature !== null ? html`<div><div class="hint">${t.heaterWater}</div>
        <span class="value">${view.fmt(temperature)}</span><span class="unit">${unit}</span></div>`
        : power !== null ? html`<span class="hint">${t.waitingTemperature}</span>` : nothing}
      ${mode === 'manual' ? html`<div class="stepper">
        <button class="icon" aria-label=${t.lower} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, -1)}>${icon('minus')}</button>
        <div><small>${t.target}</small><strong>${view.fmt(target)} ${view.unit(targetId)}</strong></div>
        <button class="icon" aria-label=${t.raise} ?disabled=${!view.available(targetId) || target === null} @click=${() => view.stepNumber(targetId, 1)}>${icon('plus')}</button>
      </div>` : nothing}
    </div>
    ${view.feedback(targetId)}
    <p class="hint">${mode === 'manual' ? t.heaterManualHint : mode === 'auto' ? t.heaterAutoHint : t.heaterUnknownMode}</p>
    ${power === null ? nothing : html`<div class="meter">
      <div class="meterhead"><span>${t.currentPower}</span><strong>${view.fmt(power, 0)} W${max !== null ? ` / ${view.fmt(max, 0)} W` : ''}</strong></div>
      ${share === null ? nothing : html`<div class="track"><i style=${`width:${(share * 100).toFixed(1)}%`}></i></div>`}
    </div>`}
    ${mode === 'auto' ? savedSchedule(view, p) : nothing}
    ${draftNotice}`;
}
