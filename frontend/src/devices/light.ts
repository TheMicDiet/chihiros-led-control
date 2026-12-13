import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { LightLayout } from '../ha';
import { fmt, hhmm, minutes, num, type View } from '../ui';

export function renderLight(view: View, layout: LightLayout, settings: boolean): TemplateResult {
  const t = view.t;
  const p = layout.parts;
  if (settings) {
    const apply = p.light_schedule_apply;
    return html`
      ${view.settingsHead()}
      ${view.switchControl(t.autoMode, p.auto_mode)}
      ${apply ? html`<p class="hint">${t.scheduleDraft}</p>
        <div class="grid2">
          ${view.field(t.lightOn, p.light_on_time, 'time')}
          ${view.field(t.lightOff, p.light_off_time, 'time')}
          ${view.field(t.ramp, p.light_ramp_minutes, 'number', { min: 0 })}
          ${view.field(t.level, p.light_brightness, 'number', { min: 0, max: 100 })}
        </div>
        ${view.pressButton(t.applyLightSchedule, apply)}` : nothing}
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
  const anyAvailable = lights.some((id) => view.available(id));
  const on = hhmm(view.value(p.light_on_time));
  const off = hhmm(view.value(p.light_off_time));
  const level = view.value(p.light_brightness) ?? '100';
  const ramp = num(view.value(p.light_ramp_minutes)) ?? 0;
  const plan = on && off ? t.lightPlan(on, off, fmt(level, 0)) : '';
  const a = minutes(on);
  const b = minutes(off);
  const r = Math.min(ramp, ((b - a + 1440) % 1440) / 2);
  const segments = [
    { start: a, end: (a + r) % 1440, opacity: 0.45 },
    { start: (a + r) % 1440, end: (b - r + 1440) % 1440, label: `${fmt(level, 0)}%`, title: plan },
    { start: (b - r + 1440) % 1440, end: b, opacity: 0.45 },
  ].filter((segment) => segment.start !== segment.end);
  const temporaryId = p.light_temporary_light;
  const temporaryOn = view.state(temporaryId)?.state === 'on';
  const fan = p.fan;
  const fanState = view.state(fan);
  const rpm = view.value(p.fan_rpm);
  const fanTemp = view.value(p.fan_temperature_celsius);
  const fanBits = [
    fanState?.attributes.preset_mode === 'Auto' ? 'Auto' : `${fanState?.attributes.percentage ?? 0}%`,
    rpm !== null ? `${fmt(rpm, 0)} rpm` : '',
    fanTemp !== null ? `${fmt(fanTemp)} °C` : '',
  ].filter(Boolean);

  return html`
    ${view.head(view.state(p.light_acclimatization)?.state === 'on' ? t.acclimatization : '', anyAvailable)}
    ${lights.length ? html`<div class="switchrow">
      <div class="grow"><strong>${t.lamp}</strong><span>${anyOn ? t.lampOn : t.lampOff}</span></div>
      <button class="switch ${anyOn ? 'on' : ''}" role="switch" aria-checked=${anyOn} aria-label=${t.lamp}
        ?disabled=${!anyAvailable} @click=${() => view.lampPower(lights, anyOn)}><i></i></button>
    </div>` : nothing}
    ${repeat(lights, (id) => id, (id) => lightSliders(view, layout, id, anyOn))}
    ${fan ? view.switchControl(t.fan, fan, fanBits.join(' · ')) : nothing}
    ${view.switchControl(t.autoMode, p.auto_mode)}
    ${on && off && on !== off ? html`<p class="hint">${t.scheduleDraft} · ${plan}</p>${view.timeline(segments, '#eab308')}` : nothing}
    <div class="actions">
      ${temporaryId ? html`<button class=${temporaryOn ? 'active' : ''} aria-pressed=${temporaryOn}
        ?disabled=${!view.available(temporaryId)} @click=${() => view.toggle(temporaryId)}>${t.temporary(fmt(view.value(p.light_temporary_minutes), 0))}</button>` : nothing}
      ${view.settingsButton()}
    </div>`;
}

function lightSliders(view: View, layout: LightLayout, id: string, enabled: boolean): TemplateResult | typeof nothing {
  const state = view.state(id);
  if (!state) return nothing;
  const modes = state.attributes.supported_color_modes || [];
  const on = state.state === 'on';
  const pending = view.lightValues(id);
  const white = modes.includes('rgbw');
  const rgb = white || modes.includes('rgb');
  const components = (white ? state.attributes.rgbw_color : state.attributes.rgb_color) || [255, 255, 255, 255];
  const brightness = (state.attributes.brightness ?? 255) / 255;
  const pcts = pending ?? (rgb
    ? components.slice(0, white ? 4 : 3).map((component) => on ? Math.round(component / 255 * brightness * 100) : 0)
    : [on ? Math.round(brightness * 100) : 0]);
  const labels = rgb
    ? (white ? ['R', 'G', 'B', 'W'] as const : ['R', 'G', 'B'] as const).map((color) => view.t.colors[color])
    : [state.attributes.friendly_name?.replace(layout.name ?? '', '').trim() || id];
  return html`${labels.map((label, index) => html`<div class="lightrow">
    <div class="grow"><strong>${label}</strong><span>${pcts[index]}%</span></div>
    <input type="range" min="0" max="100" .value=${String(pcts[index])} ?disabled=${!enabled || !view.available(id)}
      aria-label=${view.t.brightness(label)}
      @input=${(event: Event) => view.previewLight(id, pcts, index, Number((event.target as HTMLInputElement).value))}
      @change=${() => view.commitLight(id)}>
  </div>`)}`;
}
