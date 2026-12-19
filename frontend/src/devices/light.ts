import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { live } from 'lit/directives/live.js';
import type { EntityId, LightLayout } from '../ha';
import { hhmm, minutes, num, type View } from '../ui';

export function renderLight(view: View, layout: LightLayout, settings: boolean): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  const lights = layout.lights;
  const autoState = view.state(p.auto_mode)?.state;
  const temporary = view.state(p.light_temporary_light);
  const acclim = view.state(p.light_acclimatization);
  const temporaryOn = temporary?.state === 'on';
  const acclimOn = acclim?.state === 'on';
  const override = autoState === 'on' || temporaryOn || acclimOn;
  const on = hhmm(view.value(p.light_on_time));
  const off = hhmm(view.value(p.light_off_time));
  const invalidTime = !!on && !!off && on >= (off === '00:00' ? '23:59' : off);
  const primary = layout.scene_channel;
  const channel = primary && ({ white: t.colors.W, red: t.colors.R, green: t.colors.G, blue: t.colors.B } as Record<string, string>)[primary] || primary;
  const scheduleFields = [p.light_on_time, p.light_off_time, p.light_ramp_minutes, p.light_brightness];
  const scheduleDisabled = !on || !off || invalidTime || layout.scene_supported === false ||
    scheduleFields.some((id) => !view.available(id));
  const temporaryOptions = { depends: [p.light_temporary_brightness, p.light_temporary_minutes] };
  const autoOptions = temporaryOn || acclimOn
    ? { confirm: autoState === 'off' ? t.autoReplace : t.manualOverride }
    : undefined;
  const deadline = temporaryOn && temporary?.attributes.deadline;
  const programStatus = html`
    ${deadline ? html`<p class="hint">${t.temporaryDeadline(Math.max(0, Math.ceil((Date.parse(deadline) - Date.now()) / 60_000)))}</p>` : nothing}
    ${temporary?.attributes.error ? html`<p class="hint" role="alert">${t.programError(temporary.attributes.error)}</p>
      ${p.light_temporary_light ? view.command(t.retryTemporary, p.light_temporary_light, 'switch.turn_off') : nothing}` : nothing}
    ${acclimOn && acclim?.attributes.percent != null ? html`<p class="hint">${t.acclimProgress(view.fmt(acclim.attributes.percent, 0))}</p>` : nothing}
    ${acclim?.attributes.error ? html`<p class="hint" role="alert">${t.programError(acclim.attributes.error)}</p>
      ${p.light_acclimatization ? view.command(t.retryAcclim, p.light_acclimatization, 'switch.turn_on') : nothing}` : nothing}`;

  if (settings) {
    const apply = p.light_schedule_apply;
    return html`
      ${view.settingsHead()}
      ${view.switchControl(t.lampAuto, p.auto_mode, t.lampAutoHint, autoOptions)}
      ${layout.scene_supported === false ? html`<p class="hint">${t.sceneUnsupported}</p>` : nothing}
      ${apply ? html`<section class="settings-section">
        <div><h3>${t.scheduleDraft}</h3><p class="hint">${t.scheduleHint}</p>
          ${channel ? html`<p class="hint">${t.sceneChannel(channel)}</p>` : nothing}</div>
        <div class="grid2">
          ${view.field(t.start, p.light_on_time, 'time')}
          ${view.field(t.end, p.light_off_time, 'time')}
          ${view.field(t.ramp, p.light_ramp_minutes, 'number')}
          ${view.field(t.level, p.light_brightness, 'number')}
        </div>
        ${invalidTime ? html`<p class="hint" role="alert">${t.invalidLightTime}</p>` : nothing}
        ${view.pressButton(t.applyLightSchedule, apply, undefined, { depends: scheduleFields, disabled: scheduleDisabled, confirm: t.replaceConfirm, success: t.scheduleSaved })}
      </section>` : nothing}
      <section class="settings-section">
        ${view.switchControl(t.acclimatization, p.light_acclimatization, t.acclimRequirements, {
          depends: [p.light_acclim_weeks, p.light_acclim_start], disabled: temporaryOn || (!acclimOn && autoState !== 'on'),
        })}
        <p class="hint">${t.stagedSettings}</p>
        <div class="grid2">
          ${p.light_acclim_weeks ? view.field(t.acclimWeeks, p.light_acclim_weeks, 'number') : nothing}
          ${p.light_acclim_start ? view.field(t.acclimStart, p.light_acclim_start, 'number') : nothing}
          ${view.field(t.temporaryDuration, p.light_temporary_minutes, 'number')}
          ${view.field(t.temporaryBrightness, p.light_temporary_brightness, 'number')}
        </div>
        ${programStatus}
      </section>
      ${fanSettings(view, layout)}`;
  }

  const anyOn = lights.some((id) => view.state(id)?.state === 'on');
  const allOff = lights.length > 0 && lights.every((id) => view.state(id)?.state === 'off');
  const powerKnown = anyOn || allOff;
  const anyAvailable = lights.some((id) => view.available(id));
  const subtitle = [powerKnown && !override ? (anyOn ? t.lampOn : t.lampOff) : '',
    temporaryOn ? t.temporaryActive : autoState === 'on' ? t.lampAuto : autoState === 'off' ? t.manualMode : '',
    acclimOn ? t.acclimatization : ''].filter(Boolean).join(' · ');
  const level = view.value(p.light_brightness);
  const ramp = num(view.value(p.light_ramp_minutes)) ?? 0;
  const plan = on && off ? (level !== null ? t.lightPlan(on, off, view.fmt(level, 0)) : `${on}–${off}`) : '';
  const a = minutes(on);
  const b = off === '00:00' ? 1439 : minutes(off);
  const r = Math.min(ramp, (b - a) / 2);
  const segments = [
    { start: a, end: (a + r) % 1440, opacity: 0.45, title: plan },
    { start: (a + r) % 1440, end: (b - r + 1440) % 1440, title: plan },
    { start: (b - r + 1440) % 1440, end: b, opacity: 0.45, title: plan },
  ].filter((segment) => segment.start !== segment.end);
  const fan = p.fan;
  const fanState = view.state(fan);
  const rpm = view.value(p.fan_rpm);
  const fanTemp = view.value(p.fan_temperature_celsius);
  const fanBits = [fanState?.attributes.preset_mode === 'Auto' ? t.fanAuto : fanState?.attributes.preset_mode === 'Manual' ? t.fanManual : '',
    fanState?.attributes.preset_mode !== 'Auto' && fanState?.attributes.percentage != null ? `${fanState.attributes.percentage}%` : '',
    rpm !== null ? `${view.fmt(rpm, 0)} ${view.unit(p.fan_rpm)}` : '',
    fanTemp !== null ? `${view.fmt(fanTemp)} ${view.unit(p.fan_temperature_celsius)}` : ''].filter(Boolean);

  return html`
    ${view.head(subtitle, anyAvailable, powerKnown && !override
      ? view.switchButton(t.lamp, anyOn, !anyAvailable, () => view.lampPower(lights, anyOn, override ? t.manualOverride : undefined))
      : undefined)}
    ${override ? html`<p class="hint">${t.lastManual}</p>` : nothing}
    ${repeat(lights, (id) => id, (id) => html`${lightSliders(view, layout, id, anyOn, override ? t.manualOverride : undefined)}${view.feedback(id)}`)}
    ${fan ? view.switchControl(t.fan, fan, fanBits.join(' · '), fanState?.attributes.preset_mode === 'Auto' ? { confirm: t.fanManualConfirm } : undefined) : nothing}
    ${view.switchControl(t.lampAuto, p.auto_mode, undefined, autoOptions)}
    ${layout.scene_supported === false ? html`<p class="hint">${t.sceneUnsupported}</p>` : nothing}
    ${on && off && !invalidTime && layout.scene_supported !== false ? html`<div><p class="hint">${t.scheduleDraft} · ${plan}${channel ? ` · ${channel}` : ''}</p>${view.timeline(segments, '#eab308')}</div>` : nothing}
    ${p.light_temporary_light ? html`<div class="actions">
      <button class=${temporaryOn ? 'active' : ''} aria-pressed=${temporaryOn}
        ?disabled=${!view.available(p.light_temporary_light) || (!temporaryOn && view.blocked(temporaryOptions.depends))}
        @click=${() => view.toggle(p.light_temporary_light, temporaryOptions)}>
        ${temporaryOn ? t.stopTemporary : t.temporary(view.fmt(view.value(p.light_temporary_minutes), 0))}</button>
    </div>${view.feedback(p.light_temporary_light)}` : nothing}
    ${programStatus}`;
}

function fanSettings(view: View, layout: LightLayout): TemplateResult | typeof nothing {
  const t = view.t;
  const p = layout.parts;
  const id = p.fan;
  if (!id) return nothing;
  const state = view.state(id);
  const auto = state?.attributes.preset_mode === 'Auto';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  const unitLabel = (label: string, entity: EntityId): string => {
    const unit = view.unit(entity);
    return unit ? `${label} (${unit})` : label;
  };
  return html`<section class="settings-section">
    <h3>${t.fan}</h3><p class="hint">${t.fanAutoHint} ${t.immediateHint}</p>
    <div class="chips">${presets.map((preset) => {
      const current = state?.attributes.preset_mode === preset;
      return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
        ?disabled=${!view.available(id)} @click=${() => {
          if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
        }}>${preset === 'Auto' ? t.fanAuto : t.fanManual}</button>`;
    })}</div>
    ${percentage != null && !auto ? html`<div class="lightrow">
      <label for="fan-speed">${t.fanSpeed}</label>
      <input id="fan-speed" type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
        style=${`--level:${percentage}%`} .value=${live(String(percentage))}
        ?disabled=${!view.available(id)}
        @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
        @change=${() => view.commitNumber(id)}>
      <output>${percentage}%</output></div>` : nothing}
    ${view.feedback(id)}
    ${layout.min_fan_speed ? html`<p class="hint">${t.fanMinimum(layout.min_fan_speed)}</p>` : nothing}
    <div class="grid2">
      ${p.fan_start_temp ? view.field(unitLabel(t.fanStart, p.fan_start_temp), p.fan_start_temp, 'number') : nothing}
      ${p.fan_stop_temp ? view.field(unitLabel(t.fanStop, p.fan_stop_temp), p.fan_stop_temp, 'number') : nothing}
    </div>
    ${view.switchControl(t.temperatureProtection, p.temp_protect)}
    ${view.switchControl(t.indicatorLed, p.bluetooth_led)}
  </section>`;
}

function lightSliders(view: View, layout: LightLayout, id: string, enabled: boolean, confirm?: string): TemplateResult | typeof nothing {
  const state = view.state(id);
  if (!state) return nothing;
  const modes = state.attributes.supported_color_modes || [];
  const on = state.state === 'on';
  const pending = view.lightValues(id);
  const white = modes.includes('rgbw');
  const rgb = white || modes.includes('rgb');
  const components = white ? state.attributes.rgbw_color : state.attributes.rgb_color;
  const brightness = state.attributes.brightness;
  const labels = rgb
    ? (white ? ['R', 'G', 'B', 'W'] as const : ['R', 'G', 'B'] as const).map((color) => view.t.colors[color])
    : [state.attributes.friendly_name?.replace(layout.name ?? '', '').trim() || id];
  const pcts = pending ?? (on && brightness != null && (!rgb || (components && components.length >= labels.length))
    ? rgb
      ? components!.slice(0, labels.length).map((component) => Math.round(component / 255 * brightness / 255 * 100))
      : [Math.round(brightness / 255 * 100)]
    : state.state === 'off' ? labels.map(() => 0) : undefined);
  const tones = ['#d94b49', '#219462', '#4285dc', '#8893a1'];
  return html`${labels.map((label, index) => html`<div class="lightrow">
    <label for=${`${id}-${index}`}>${label}</label>
    ${pcts && pcts[index] != null ? html`<input id=${`${id}-${index}`} type="range" min="0" max="100"
      style=${`--level:${pcts[index]}%;${rgb ? `--tone:${tones[index]}` : ''}`} .value=${String(pcts[index])} ?disabled=${!enabled || !view.available(id)}
      aria-label=${`${view.heading} · ${view.t.brightness(label)}`}
      @input=${(event: Event) => view.previewLight(id, pcts, index, Number((event.currentTarget as HTMLInputElement).value))}
      @change=${() => view.commitLight(id, confirm)}>` : html`<span></span>`}
    <output>${pcts?.[index] != null ? `${pcts[index]}%` : '—'}</output>
  </div>`)}`;
}
