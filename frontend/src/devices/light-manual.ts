import { html, nothing } from 'lit';
import { live } from 'lit/directives/live.js';
import type { LightLayout } from '../ha';
import type { View } from '../ui';
import { channelName } from './light-schedule';

const RGB = ['red', 'green', 'blue'] as const;
const RGBW = [...RGB, 'white'] as const;
const TONES = ['#d94b49', '#219462', '#4285dc', '#8893a1'];

interface ManualLight {
  id: string;
  keys: readonly string[];
  levels?: readonly number[];
  shown?: readonly number[];
}

function manualLight(view: View, id: string): ManualLight {
  const state = view.state(id);
  const attrs = state?.attributes;
  const modes = attrs?.supported_color_modes;
  const keys = modes?.includes('rgbw') ? RGBW : modes?.includes('rgb') ? RGB : [attrs?.color ?? ''];
  const components = keys === RGBW ? attrs?.rgbw_color : keys === RGB ? attrs?.rgb_color : [255];
  const brightness = attrs?.brightness;
  const levels = state?.state === 'off' ? keys.map(() => 0)
    : state?.state === 'on' && brightness != null && components?.length === keys.length
      ? components.map((component) => component * brightness * 100 / 65025) : undefined;
  return { id, keys, levels, shown: view.lightValues(id) ?? levels };
}

function channelSliders(view: View, layout: LightLayout, light: ManualLight, enabled: boolean) {
  const { id, keys, shown } = light;
  const color = keys.length > 1;
  return keys.map((key, index) => {
    const attrs = view.state(id)?.attributes;
    const label = color ? channelName(view, key) : attrs?.friendly_name?.replace(layout.name ?? '', '').trim() || id;
    const value = shown && Math.round(shown[index]);
    return html`<div class="lightrow">
      <label for=${`${id}-${index}`}>${label}</label>
      ${shown ? html`<input id=${`${id}-${index}`} type="range" min="0" max="100"
        style=${`--level:${value}%;${color ? `--tone:${TONES[index]}` : ''}`} .value=${live(String(value))}
        ?disabled=${!enabled || !view.available(id)} aria-label=${`${view.heading} · ${view.t.brightness(label)}`}
        @input=${(event: Event) => {
          view.selectLightKelvin(undefined);
          view.previewLight(id, shown, index, readSlider(event));
        }}
        @change=${() => view.commitLight(id)}>` : html`<span></span>`}
      <output>${value == null ? '—' : `${value}%`}</output>
    </div>`;
  });
}

const readSlider = (event: Event) => (event.currentTarget as HTMLInputElement).valueAsNumber;

function peak(lights: readonly ManualLight[], shown: boolean): number {
  let value = 0;
  for (const light of lights) {
    for (const level of shown ? light.shown ?? [] : light.levels ?? []) value = Math.max(value, level);
  }
  return value;
}

function masterBrightness(view: View, lights: readonly ManualLight[], available: boolean, value: number) {
  if (lights.length === 1 && lights[0].keys.length === 1) return nothing;
  const label = view.t.lightMasterBrightness;
  const current = peak(lights, false);
  return html`<div class="lightrow master-lightrow">
    <label for="light-master-brightness" title=${label}>${view.t.lightMasterShort}</label>
    <input id="light-master-brightness" aria-label=${label} type="range" min="0" max="100" .value=${live(String(value))}
      style=${`--level:${value}%`} ?disabled=${!available || current === 0}
      @input=${(event: Event) => {
        const scale = readSlider(event) / current;
        for (const { id, levels } of lights) {
          if (levels?.some((level) => level !== 0)) view.previewLightLevels(id, levels.map((level) => level * scale));
        }
      }}
      @change=${() => { for (const { id } of lights) view.commitLight(id); }}>
    <output>${value}%</output>
  </div>`;
}

function colorPresets(view: View, light: ManualLight, presets: LightLayout['color_presets'], enabled: boolean) {
  const { id, keys, levels } = light;
  const colorMode = keys === RGBW ? 'rgbw_color' : keys === RGB ? 'rgb_color' : undefined;
  if (!presets || !colorMode) return nothing;
  const level = levels && Math.max(...levels);
  const brightness = level ? Math.max(1, Math.round(level * 255 / 100)) : 0;
  return html`<section class="settings-section">
    <h3>${view.t.lightColorPresets}</h3>
    <div class="chips">${Object.entries(presets).map(([name, mix]) => html`<button class="opt"
      ?disabled=${!enabled || !brightness}
      @click=${() => {
        view.selectLightKelvin(undefined);
        view.run(id, 'light.turn_on', { brightness, [colorMode]: keys.map((key) => Math.round(mix[key] * 255 / 100)) });
      }}>${view.t.lightPresetNames[name] ?? name}</button>`)}</div>
  </section>`;
}

function colorTemperature(view: View, lights: readonly ManualLight[], layout: LightLayout, enabled: boolean, value: number) {
  const anchors = layout.cct_anchors;
  if (!anchors || anchors.length < 2) return nothing;
  const { t } = view;
  const scale = value / 100;
  let match = -1;
  let best = Infinity;
  if (value > 0) for (const [index, { kelvin, levels }] of anchors.entries()) {
    let error = 0;
    for (const { keys, shown } of lights) {
      if (!shown) { error = Infinity; break; }
      for (let i = 0; i < keys.length; i++) error += (shown[i] - (levels[keys[i]] ?? 0) * scale) ** 2;
    }
    if (error <= 1 && (kelvin === view.lightKelvin || error < best)) {
      match = index;
      best = error;
      if (kelvin === view.lightKelvin) break;
    }
  }
  const index = match < 0 ? Math.floor(anchors.length / 2) : match;
  const display = match < 0 ? t.lightCustomMix : `${anchors[match].kelvin} K`;
  return html`<div class="settings-section">
    <label for="light-color-temperature">${t.lightColorTemperature} · ${display}</label>
    <input id="light-color-temperature" type="range" min="0" max=${anchors.length - 1} .value=${live(String(index))}
      style=${`--level:${100 * index / (anchors.length - 1)}%`} aria-label=${t.lightColorTemperature} aria-valuetext=${display}
      ?disabled=${!enabled || value === 0}
      @input=${(event: Event) => {
        const { kelvin, levels } = anchors[readSlider(event)];
        view.selectLightKelvin(kelvin);
        for (const { id, keys } of lights) view.previewLightLevels(id, keys.map((key) => (levels[key] ?? 0) * scale));
      }}
      @change=${() => { for (const { id } of lights) view.commitLight(id); }}>
  </div>`;
}

function estimatedPower(view: View, lights: readonly ManualLight[], profile: LightLayout['power_profile']) {
  if (!profile) return nothing;
  let watts = 0;
  for (const { keys, levels } of lights) {
    if (!levels) return nothing;
    for (let i = 0; i < keys.length; i++) {
      const calibration = profile.channels[keys[i]];
      if (!calibration) return nothing;
      const level = Math.ceil(levels[i]);
      if (level === 0) continue;
      const [voltsAt1, voltsAt100, ampsAt100] = calibration;
      const volts = voltsAt1 + (voltsAt100 - voltsAt1) * (level - 1) / 99;
      watts += volts * ampsAt100 * level / 100;
    }
  }
  const estimate = watts > 0 ? (watts + profile.overhead) * profile.multiplier : 0;
  return html`<p class="note">${view.t.lightEstimatedPower} · ${view.fmt(estimate, 1)} W</p>`;
}

export function renderManualLight(view: View, layout: LightLayout, ids: readonly string[], anyOn: boolean) {
  if (!ids.length) return nothing;
  const lights = ids.map((id) => manualLight(view, id));
  const canAdjust = lights.every(({ id, levels }) => view.available(id) && levels !== undefined && view.actionState(id) !== 'pending');
  const value = Math.round(peak(lights, true));
  return html`
    <section class="settings-section">
      ${masterBrightness(view, lights, canAdjust, value)}
      ${lights.map((light) => channelSliders(view, layout, light, anyOn))}
      ${estimatedPower(view, lights, layout.power_profile)}
    </section>
    ${colorTemperature(view, lights, layout, canAdjust, value)}
    ${colorPresets(view, lights[0], layout.color_presets, canAdjust)}`;
}
