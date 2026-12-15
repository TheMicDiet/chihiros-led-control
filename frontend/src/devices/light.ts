import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { LightLayout } from '../ha';
import { hhmm, minutes, num, type View } from '../ui';

export function renderLight(view: View, layout: LightLayout, settings: boolean): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  if (settings) {
    const apply = p.light_schedule_apply;
    return html`
      ${view.settingsHead()}
      ${view.switchControl(t.autoMode, p.auto_mode)}
      ${apply ? html`<section class="settings-section">
        <div><h3>${t.scheduleDraft}</h3><p class="hint">${t.scheduleHint}</p></div>
        <div class="grid2">
          ${view.field(t.lightOn, p.light_on_time, 'time')}
          ${view.field(t.lightOff, p.light_off_time, 'time')}
          ${view.field(t.ramp, p.light_ramp_minutes, 'number', { min: 0 })}
          ${view.field(t.level, p.light_brightness, 'number', { min: 0, max: 100 })}
        </div>
        ${view.pressButton(t.applyLightSchedule, apply)}
      </section>` : nothing}
      ${view.switchControl(t.acclimatization, p.light_acclimatization)}
      <div class="grid2">
        ${p.light_acclim_weeks ? view.field(t.acclimWeeks, p.light_acclim_weeks, 'number', { min: 1 }) : nothing}
        ${p.light_acclim_start ? view.field(t.acclimStart, p.light_acclim_start, 'number', { min: 10, max: 99 }) : nothing}
        ${view.field(t.temporaryDuration, p.light_temporary_minutes, 'number', { min: 1, max: 120 })}
        ${view.field(t.temporaryBrightness, p.light_temporary_brightness, 'number', { min: 1, max: 100 })}
      </div>`;
  }

  const lights = layout.lights;
  const anyOn = lights.some((id) => view.state(id)?.state === 'on');
  const allOff = lights.length > 0 && lights.every((id) => view.state(id)?.state === 'off');
  const powerKnown = anyOn || allOff;
  const anyAvailable = lights.some((id) => view.available(id));
  const autoState = view.state(p.auto_mode)?.state;
  const subtitle = [
    powerKnown ? (anyOn ? t.lampOn : t.lampOff) : '',
    autoState === 'on' ? t.autoMode : autoState === 'off' ? t.manualMode : '',
    view.state(p.light_acclimatization)?.state === 'on' ? t.acclimatization : '',
  ].filter(Boolean).join(' · ');
  const on = hhmm(view.value(p.light_on_time));
  const off = hhmm(view.value(p.light_off_time));
  const level = view.value(p.light_brightness);
  const ramp = num(view.value(p.light_ramp_minutes)) ?? 0;
  const plan = on && off ? (level !== null ? t.lightPlan(on, off, view.fmt(level, 0)) : `${on}–${off}`) : '';
  const a = minutes(on);
  const b = minutes(off);
  const r = Math.min(ramp, ((b - a + 1440) % 1440) / 2);
  const segments = [
    { start: a, end: (a + r) % 1440, opacity: 0.45, title: plan },
    { start: (a + r) % 1440, end: (b - r + 1440) % 1440, title: plan },
    { start: (b - r + 1440) % 1440, end: b, opacity: 0.45, title: plan },
  ].filter((segment) => segment.start !== segment.end);
  const temporaryId = p.light_temporary_light;
  const temporaryOn = view.state(temporaryId)?.state === 'on';
  const fan = p.fan;
  const fanState = view.state(fan);
  const rpm = view.value(p.fan_rpm);
  const fanTemp = view.value(p.fan_temperature_celsius);
  const fanBits = [
    fanState?.attributes.preset_mode === 'Auto' ? t.autoMode : fanState?.attributes.percentage != null ? `${fanState.attributes.percentage}%` : '',
    rpm !== null ? `${view.fmt(rpm, 0)} rpm` : '',
    fanTemp !== null ? `${view.fmt(fanTemp)} °C` : '',
  ].filter(Boolean);

  return html`
    ${view.head(subtitle, anyAvailable, powerKnown
      ? view.switchButton(t.lamp, anyOn, !anyAvailable, () => view.lampPower(lights, anyOn))
      : undefined)}
    ${repeat(lights, (id) => id, (id) => lightSliders(view, layout, id, anyOn))}
    ${fan ? view.switchControl(t.fan, fan, fanBits.join(' · ')) : nothing}
    ${view.switchControl(t.autoMode, p.auto_mode)}
    ${on && off && on !== off ? html`<div><p class="hint">${t.scheduleDraft} · ${plan}</p>${view.timeline(segments, '#eab308')}</div>` : nothing}
    ${temporaryId ? html`<div class="actions">
      <button class=${temporaryOn ? 'active' : ''} aria-pressed=${temporaryOn}
        ?disabled=${!view.available(temporaryId)} @click=${() => view.toggle(temporaryId)}>${t.temporary(view.fmt(view.value(p.light_temporary_minutes), 0))}</button>
    </div>` : nothing}`;
}

function lightSliders(view: View, layout: LightLayout, id: string, enabled: boolean): TemplateResult | typeof nothing {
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
      aria-label=${view.t.brightness(label)}
      @input=${(event: Event) => view.previewLight(id, pcts, index, Number((event.currentTarget as HTMLInputElement).value))}
      @change=${() => view.commitLight(id)}>` : html`<span></span>`}
    <output>${pcts?.[index] != null ? `${pcts[index]}%` : '—'}</output>
  </div>`)}`;
}
