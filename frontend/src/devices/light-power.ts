import { html, nothing } from 'lit';
import type { LightLayout, LightLevels } from '../ha';
import type { View } from '../ui';

export interface DraftPower {
  readonly watts: number;
  readonly budget: number;
  readonly over: boolean;
}

export interface PowerSliderState {
  readonly trackMax: number;
  readonly ceiling: number;
  readonly overdrive: boolean;
  readonly style: string;
}

export function channelCeiling(
  layout: LightLayout,
  keys: readonly string[],
  levels: readonly number[],
  index: number,
): number {
  const key = keys[index];
  const profile = layout.power_profile;
  if (!profile) return layout.channel_maxima?.[key] ?? 100;
  let otherWatts = 0;
  for (let i = 0; i < keys.length; i++) {
    if (i === index) continue;
    const wattsTable = profile.watts[keys[i]];
    if (!wattsTable?.length) return layout.channel_maxima?.[key] ?? 100;
    const raw = levels[i];
    const safe = Number.isFinite(raw) ? raw : 0;
    const level = Math.max(0, Math.min(wattsTable.length - 1, Math.round(safe)));
    otherWatts += wattsTable[level];
  }
  const budget = profile.raw_budget - otherWatts;
  const thresholds = profile.minimum_watts?.[key] ?? profile.watts[key];
  let low = 0, high = thresholds.length - 1;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (thresholds[mid] <= budget) low = mid;
    else high = mid - 1;
  }
  return low;
}

export function powerSliderState(
  layout: LightLayout,
  keys: readonly string[],
  levels: readonly number[],
  index: number,
  value: number,
  availableOverride?: number,
): PowerSliderState {
  const key = keys[index];
  const trackMax = layout.channel_maxima?.[key] ?? 100;
  const hasPowerBudget = Boolean(layout.power_profile);
  const available = hasPowerBudget
    ? (availableOverride ?? channelCeiling(layout, keys, levels, index))
    : trackMax;
  const ceiling = hasPowerBudget ? Math.max(value, available) : trackMax;
  const overdrive = hasPowerBudget && trackMax > 100;
  const levelPct = 100 * value / Math.max(1, trackMax);
  const availablePct = 100 * ceiling / Math.max(1, trackMax);
  const style = hasPowerBudget
    ? `--level:${levelPct}%;--available:${availablePct}%${overdrive ? `;--nominal:${100 * 100 / trackMax}%` : ''}`
    : `--level:${levelPct}%`;
  return { trackMax, ceiling, overdrive, style };
}

export type PowerProfile = NonNullable<LightLayout['power_profile']>;

export function isBlendOverBudget(
  profile: PowerProfile,
  keys: readonly string[],
  values: readonly number[],
): boolean {
  let raw = 0;
  for (let i = 0; i < keys.length; i++) {
    const key = keys[i];
    const level = values[i] ?? 0;
    const watts = profile.watts[key]?.[level];
    if (watts === undefined || (profile.minimum_watts && profile.minimum_watts[key]?.[level] === undefined)) {
      return false;
    }
    raw += watts;
  }
  const remaining = profile.raw_budget - raw;
  if (remaining >= 0) return false;
  if (profile.minimum_watts) {
    for (let i = 0; i < keys.length; i++) {
      const key = keys[i];
      const level = values[i] ?? 0;
      if (level > 0 && profile.minimum_watts[key][level] <= remaining + profile.watts[key][level]) {
        return false;
      }
    }
  }
  return true;
}

// The device supplies its calibrated watts at every integer level. Draft edits
// stay local; the driver still checks the complete program before writing it.
export function draftPower(view: View, layout: LightLayout, levels: LightLevels): DraftPower | undefined {
  const profile = layout.power_profile;
  if (!profile) return undefined;
  const limits = view.state(layout.parts.estimated_power)?.attributes;
  const maxPower = limits?.max_power ?? profile.max_power;
  const maxShowPower = limits?.max_show_power ?? profile.max_show_power;
  let raw = 0;
  for (const name of layout.scene_channels) {
    const level = levels[name] ?? 0;
    const watts = profile.watts[name]?.[level];
    if (watts === undefined || (profile.minimum_watts && profile.minimum_watts[name]?.[level] === undefined)) return undefined;
    raw += watts;
  }
  const remaining = profile.raw_budget - raw;
  let over = remaining < 0;
  if (over && profile.minimum_watts) {
    for (const name of layout.scene_channels) {
      const level = levels[name] ?? 0;
      if (level > 0 && profile.minimum_watts[name][level] <= remaining + profile.watts[name][level]) {
        over = false;
        break;
      }
    }
  }
  const used = raw > 0 ? Math.ceil((raw + profile.power_loss) * profile.factor) : 0;
  const basis = limits?.display_basis ?? profile.display_basis;
  const scaled = basis !== maxPower ? Math.ceil(used * (basis / maxPower)) : used;
  return {
    watts: Math.ceil(scaled / basis * maxShowPower),
    budget: maxShowPower,
    over,
  };
}

export function powerMeter(
  view: View,
  label: string,
  watts: number | null,
  budget: number | undefined,
  over = false,
) {
  const fill = watts !== null && budget && budget > 0 ? Math.max(0, Math.min(100, watts / budget * 100)) : 0;
  return html`<div class="meter power-meter" ?data-over=${over} aria-live="polite" aria-atomic="true">
    <div class="meterhead">
      <span>${label}</span>
      <strong>${watts === null ? '—' : view.fmt(watts, 0)} W</strong>
    </div>
    ${budget ? html`<div class="track" aria-hidden="true"><i style=${`width:${fill}%`}></i></div>` : nothing}
  </div>`;
}

export function powerPreview(view: View, power: DraftPower | undefined, label: string) {
  if (!power) return nothing;
  return html`${powerMeter(view, label, power.watts, power.budget, power.over)}${power.over ? html`<p class="field-error">${view.t.overPowerBudget}</p>` : nothing}`;
}
