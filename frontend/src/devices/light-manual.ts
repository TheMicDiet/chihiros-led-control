import { html, nothing } from 'lit';
import { live } from 'lit/directives/live.js';
import type { LightLayout } from '../ha';
import type { View } from '../ui';
import { channelName } from './light-schedule';
import { draftPower, isBlendOverBudget, powerSliderState, type DraftPower } from './light-power';

const RGB = ['red', 'green', 'blue'] as const;
const RGBW = [...RGB, 'white'] as const;

export interface ManualLight {
  id: string;
  keys: readonly string[];
  levels?: readonly number[];
  raw?: readonly number[];
  shown?: readonly number[];
  channels?: readonly number[];
  pending?: readonly number[];
}

function manualLight(view: View, id: string): ManualLight {
  const state = view.state(id);
  const attrs = state?.attributes;
  const modes = attrs?.supported_color_modes;
  const keys = modes?.includes('rgbw') ? RGBW : modes?.includes('rgb') ? RGB : [attrs?.color ?? ''];
  const components = keys === RGBW ? attrs?.rgbw_color : keys === RGB ? attrs?.rgb_color : [255];
  const brightness = attrs?.brightness;
  const confirmed = state?.state === 'on' ? attrs?.raw_levels : undefined;
  const raw = confirmed && keys.every((key) => Number.isInteger(confirmed[key]))
    ? keys.map((key) => confirmed[key]) : undefined;
  // Retain HA's full component precision for ordinary master and preset edits.
  const levels = state?.state === 'off' ? keys.map(() => 0)
    : raw?.some((level) => level > 100) ? raw
    : state?.state === 'on' && brightness != null && components?.length === keys.length
      ? components.map((component) => component * brightness * 100 / 65025) : raw;
  const pending = view.lightValues(id);
  return { id, keys, levels, raw, shown: pending ?? levels, channels: view.lightValues(id, true) ?? raw ?? levels, pending };
}

// Mirror commitLight's 8-bit color normalization and HA's ceil conversion.
// Keep the master's requested position separate from the resulting raw levels.
export function nativePreviewLevels(_view: View, layout: LightLayout, components: number[]): number[] {
  const brightness = Math.max(...components);
  if (!brightness) return components;
  const levels = components.map((value) =>
    Math.ceil(Math.round(value * 255 / brightness) * brightness * 100 / 65025));
  const profile = layout.power_profile;
  if (!profile) return levels;
  const keys = components.length === 4 ? RGBW : RGB;
  if (!isBlendOverBudget(profile, keys, levels)) return levels;
  // Native turn_on proportionally fits the entire blend before sending it.
  const scratch = new Array<number>(levels.length);
  let low = 0, high = 1;
  for (let i = 0; i < 24; i++) {
    const mid = (low + high) / 2;
    for (let j = 0; j < levels.length; j++) scratch[j] = Math.floor(levels[j] * mid);
    if (isBlendOverBudget(profile, keys, scratch)) high = mid;
    else low = mid;
  }
  return levels.map((value) => Math.floor(value * low));
}

export function resolveManualLights(view: View, ids: readonly string[]): readonly ManualLight[] {
  return ids.map((id) => manualLight(view, id));
}

export function manualPreviewPower(
  view: View,
  layout: LightLayout,
  ids: readonly string[],
  precomputed?: readonly ManualLight[],
): DraftPower | undefined {
  if (!layout.power_profile) return undefined;
  const lights = precomputed ?? resolveManualLights(view, ids);
  if (!lights.some((light) => light.pending !== undefined)) return undefined;
  const levels: Record<string, number> = {};
  for (const light of lights) {
    if (!light.channels) return undefined;
    for (let i = 0; i < light.keys.length; i++) {
      levels[light.keys[i]] = Math.max(0, Math.round(light.channels[i] ?? 0));
    }
  }
  return draftPower(view, layout, levels);
}

function channelSliders(view: View, layout: LightLayout, light: ManualLight, enabled: boolean) {
  const { id, keys, channels: shown, pending } = light;
  const color = keys.length > 1;
  const hasPowerBudget = Boolean(layout.power_profile);
  return keys.map((key, index) => {
    const attrs = view.state(id)?.attributes;
    const label = color ? channelName(view, key) : attrs?.friendly_name?.replace(layout.name ?? '', '').trim() || id;
    const value = shown && Math.round(shown[index]);
    const availableOverride = hasPowerBudget && pending === undefined
      ? view.state(layout.parts.estimated_power)?.attributes.available_levels?.[key]
      : undefined;
    const { trackMax, ceiling, overdrive, style } = powerSliderState(
      layout,
      keys,
      shown ?? [],
      index,
      value ?? 0,
      availableOverride,
    );
    return html`<div class="lightrow" data-channel=${color || (layout.lights.length > 1 && key) ? key : nothing}>
      <label for=${`${id}-${index}`}>${label}</label>
      ${shown ? html`<input id=${`${id}-${index}`} type="range" min="0" max=${trackMax}
        class=${hasPowerBudget ? 'power-slider' : nothing}
        data-available=${hasPowerBudget ? ceiling : nothing}
        ?data-overdrive=${overdrive}
        style=${style} .value=${live(String(value))}
        ?disabled=${!enabled || !view.available(id)} aria-label=${`${view.heading} · ${view.t.brightness(label)}`}
        @input=${(event: Event) => {
          const input = event.currentTarget as HTMLInputElement;
          const clamped = Math.min(input.valueAsNumber, ceiling);
          if (input.valueAsNumber !== clamped) input.value = String(clamped);
          if (clamped === value) return;
          view.selectLightKelvin(undefined);
          view.previewLight(id, shown, index, clamped);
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
  // Overdrive is selected per channel. Dimming an existing overdriven mix is safe.
  const maximum = Math.max(100, current);
  return html`<div class="lightrow master-lightrow">
    <label for="light-master-brightness" title=${label}>${view.t.lightMasterShort}</label>
    <input id="light-master-brightness" aria-label=${label} type="range" min="0" max=${maximum} .value=${live(String(value))}
      style=${`--level:${100 * value / Math.max(1, maximum)}%`} ?disabled=${!available || current === 0 || maximum === 0}
      @input=${(event: Event) => {
        const target = readSlider(event);
        for (const { id, levels, raw } of lights) {
          if (!levels?.some((level) => level !== 0)) continue;
          // Dimming a known blend must never round a channel up via HA's 8-bit color scale.
          const exact = raw !== undefined && target <= current;
          const source = exact ? raw : levels;
          const scale = target / (exact ? Math.max(...raw) : current);
          view.previewLightLevels(id, source.map((level) => level * scale), exact);
        }
      }}
      @change=${() => { for (const { id } of lights) view.commitLight(id); }}>
    <output>${value}%</output>
  </div>`;
}

function colorPresets(view: View, layout: LightLayout, light: ManualLight, presets: LightLayout['color_presets'], enabled: boolean) {
  const { id, keys, levels } = light;
  const colorMode = keys === RGBW ? 'rgbw_color' : keys === RGB ? 'rgb_color' : undefined;
  if (!presets || !colorMode) return nothing;
  const level = levels && Math.max(...levels);
  const brightness = level ? Math.max(1, Math.round(level * 255 / 100)) : 0;
  const apply = (mix: Readonly<Record<string, number>>) => {
    view.selectLightKelvin(undefined);
    if (!level || level <= 100 || !layout.channel_maxima) {
      view.run(id, 'light.turn_on', { brightness, [colorMode]: keys.map((key) => Math.round(mix[key] * 255 / 100)) });
      return;
    }
    // A new mix changes every channel's headroom. Fit the whole preset, not each slider independently.
    const blend = (peak: number) => keys.map((key) => Math.round(mix[key] * peak / 100));
    let low = 0, high = level;
    while (low < high) {
      const mid = Math.ceil((low + high) / 2);
      const values = blend(mid);
      const power = draftPower(view, layout, Object.fromEntries(keys.map((key, i) => [key, values[i]])));
      if (!power || power.over) high = mid - 1;
      else low = mid;
    }
    if (low) {
      view.previewLightLevels(id, blend(low), true);
      view.commitLight(id);
    }
  };
  return html`<details class="disclosure settings-section">
    <summary>${view.t.lightColorPresets}</summary>
    <div class="chips">${Object.entries(presets).map(([name, mix]) => html`<button class="opt"
      ?disabled=${!enabled || !brightness}
      @click=${() => apply(mix)}>${view.t.lightPresetNames[name] ?? name}</button>`)}</div>
  </details>`;
}

function colorTemperature(view: View, lights: readonly ManualLight[], layout: LightLayout, enabled: boolean, value: number) {
  const anchors = layout.cct_anchors;
  if (!anchors || anchors.length < 2) return nothing;
  const { t } = view;
  const scale = Math.min(1, value / 100);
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

export function renderManualLight(
  view: View,
  layout: LightLayout,
  ids: readonly string[],
  anyOn: boolean,
  precomputed?: readonly ManualLight[],
) {
  if (!ids.length) return nothing;
  const lights = precomputed ?? resolveManualLights(view, ids);
  const canAdjust = lights.every(({ id, levels }) => view.available(id) && levels !== undefined && view.actionState(id) !== 'pending');
  const value = Math.round(peak(lights, true));
  const unknownMix = layout.power_profile && anyOn && lights.some((light) => !light.raw);
  return html`
    <section class="settings-section">
      ${unknownMix ? html`<p class="hint" role="status">${view.t.lightMixUnknown}</p>` : nothing}
      ${masterBrightness(view, lights, canAdjust && !unknownMix, value)}
      ${lights.map((light) => channelSliders(view, layout, light, anyOn && !unknownMix))}
    </section>
    ${colorTemperature(view, lights, layout, canAdjust, value)}
    ${colorPresets(view, layout, lights[0], layout.color_presets, canAdjust)}`;
}
