import { html, nothing, type TemplateResult } from 'lit';
import type { EntityId, HeaterLayout } from '../ha';
import { hhmm, icon, minutes, num, type View } from '../ui';

function savedSchedule(view: View, p: HeaterLayout['parts'], showTimeline = true) {
  const { t } = view;
  const scenes = view.state(p.heater_schedule_save)?.attributes.saved_heater_schedule;
  if (!scenes) return html`<p class="note">${t.heaterNoRecord}</p>`;
  if (!scenes.length) return html`<p class="note">${t.heaterEmpty}</p>`;

  // Stored targets are native Celsius, unlike HA's converted number states.
  const fahrenheit = (view.unit(p.heater_scene_1_temperature) || view.unit(p.heater_temperature)) === '°F';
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

export function renderHeater(view: View, layout: HeaterLayout, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  const mode = view.value(p.heater_mode);
  const runtimeHours = num(view.value(p.heater_work_time_hours));
  const savedScenes = view.state(p.heater_schedule_save)?.attributes.saved_heater_schedule;
  const draftChanged = view.state(p.heater_schedule_save)?.attributes.schedule_dirty;
  const hasDraft = [1, 2, 3, 4, 5].some((n) => {
    const startVal = view.value(p[`heater_scene_${n}_start`]);
    const endVal = view.value(p[`heater_scene_${n}_end`]);
    return startVal !== null && endVal !== null && hhmm(startVal) !== hhmm(endVal);
  });
  const draftNotice = draftChanged && (savedScenes != null || hasDraft)
    ? html`<p class="warn">${t.heaterDraftChanged}</p>` : nothing;
  const withUnit = (label: string, id: EntityId): string => {
    const unit = view.unit(id);
    return unit ? `${label} (${unit})` : label;
  };
  if (page === 'schedule') {
    const slots = [1, 2, 3, 4, 5].map((n) => {
      const key = `heater_${n}`;
      const start = p[`heater_scene_${n}_start`];
      const end = p[`heater_scene_${n}_end`];
      const temperature = p[`heater_scene_${n}_temperature`];
      const ids = [start, end, temperature];
      const startVal = view.value(start);
      const endVal = view.value(end);
      const used = startVal !== null && endVal !== null && hhmm(startVal) !== hhmm(endVal);
      const available = ids.every((id) => Boolean(id) && view.available(id));
      const visible = used || view.blocked(ids) || view.openRows.has(key);
      return { n, key, start, end, temperature, ids, used, available, visible };
    });
    const active = slots.filter((slot) => slot.visible);
    const next = slots.find((slot) => !slot.visible && slot.available);
    const activeIds = active.flatMap((slot) => slot.ids);
    const empty = slots.every((slot) => !slot.used);
    return html`
      ${view.settingsHead(view.heading, t.editLightSchedule)}
      ${savedSchedule(view, p, false)}
      <div><h3>${t.scheduleDraft}</h3>
        <p class="hint">${t.scheduleHint}</p>
      </div>
      ${draftNotice}
      ${active.length ? active.map(({ key, start, end, temperature }, index) => {
        const context = t.period(index + 1);
        return html`<div class="grid3" @focusin=${() => { if (!view.openRows.has(key)) view.setRow(key, true); }}>
          <div class="period-head"><b class="rowlabel">${context}</b>
            <button class="icon" aria-label=${t.removePeriod(index + 1)} title=${t.removePeriod(index + 1)}
              @click=${() => view.clearHeaterRow(key, start, end, temperature)}>${icon('minus')}</button></div>
          ${view.field(t.start, start, 'time', { context })}
          ${view.field(t.end, end, 'time', { context })}
          ${view.field(withUnit(t.temp, temperature), temperature, 'number', { context })}</div>`;
      }) : html`<p class="hint">${t.noPeriods}</p>`}
      ${next ? html`<div class="actions"><button class=${active.length ? nothing : 'primary'} ?disabled=${!next.available}
        @click=${() => {
          for (const slot of active) if (!view.openRows.has(slot.key)) view.setRow(slot.key, true);
          view.setRow(next.key, true);
        }}>${t.addPeriod}</button></div>` : nothing}
      ${active.length ? html`${view.pressButton(t.heaterSaveReplace, p.heater_schedule_save, undefined, {
        depends: activeIds, disabled: empty || activeIds.some((id) => view.value(id) === null),
      })}` : nothing}
      ${empty ? html`<details class="heater-more-actions">
        <summary>${t.heaterMoreActions}</summary>
        ${view.command(t.clearHeater, p.heater_schedule_save, 'button.press', {}, {
          depends: activeIds, disabled: activeIds.some((id) => view.value(id) === null),
          confirm: t.clearHeaterConfirm, success: t.heaterCleared, schedule: true,
        })}
      </details>` : nothing}`;
  }
  if (page === 'settings') {
    return html`
      ${view.settingsHead()}
      ${p.heater_schedule_save ? html`<section class="settings-section">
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
          ${view.field(withUnit(t.heaterConfiguredPower, p.heater_power), p.heater_power, 'number')}
          ${view.field(withUnit(t.protection, p.heater_protector_temperature), p.heater_protector_temperature, 'number')}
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
    ${mode === 'manual' || mode === 'auto' ? nothing : html`<p class="hint">${t.heaterUnknownMode}</p>`}
    ${power !== null && power > 0 ? html`<div class="meter">
      <div class="meterhead"><span>${t.currentPower}</span><strong>${view.fmt(power, 0)} W${max !== null ? ` / ${view.fmt(max, 0)} W` : ''}</strong></div>
      ${share === null ? nothing : html`<div class="track"><i style=${`width:${(share * 100).toFixed(1)}%`}></i></div>`}
    </div>` : nothing}
    ${mode === 'auto' ? savedSchedule(view, p) : nothing}
    ${draftNotice}
    ${p.heater_schedule_save && (mode === 'auto' || draftNotice !== nothing) ? html`<div class="actions">
      <button data-settings-trigger="schedule" @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button>
    </div>` : nothing}`;
}
