import { html, nothing } from 'lit';
import type { LightLayout, LightLevels } from '../ha';
import type { View } from '../ui';

export interface DraftPower {
  readonly watts: number;
  readonly budget: number;
  readonly over: boolean;
}

// The device supplies its calibrated watts at every integer level. Draft edits
// stay local; the driver still checks the complete program before writing it.
export function draftPower(view: View, layout: LightLayout, levels: LightLevels): DraftPower | undefined {
  const profile = layout.power_profile;
  const limits = view.state(layout.parts.estimated_power)?.attributes;
  if (!profile || !limits?.max_power || !limits.max_show_power) return undefined;
  let raw = 0;
  const channels: { level: number; watts: number; minimum?: number }[] = [];
  for (const name of layout.scene_channels) {
    const level = levels[name] ?? 0;
    const watts = profile.watts[name]?.[level];
    const minimum = profile.minimum_watts?.[name]?.[level];
    if (watts === undefined || (profile.minimum_watts && minimum === undefined)) return undefined;
    raw += watts;
    channels.push({ level, watts, minimum });
  }
  const factor = 1 + profile.power_constant;
  const used = raw > 0 ? Math.ceil((raw + profile.power_loss) * factor) : 0;
  const basis = limits.display_basis ?? limits.max_power;
  const rawBudget = limits.max_power / factor - profile.power_loss;
  return {
    watts: Math.ceil(Math.ceil(used * basis / limits.max_power) / basis * limits.max_show_power),
    budget: limits.max_show_power,
    over: raw > rawBudget && !channels.some(({ level, watts, minimum }) =>
      level > 0 && minimum !== undefined && minimum <= (rawBudget - raw) + watts),
  };
}

export function powerPreview(view: View, power: DraftPower | undefined, label: string) {
  if (!power) return nothing;
  return html`<div class="big" aria-live="polite" aria-atomic="true">
    <span>${label}</span><strong>${view.fmt(power.watts, 0)} / ${view.fmt(power.budget, 0)} W</strong>
  </div>${power.over ? html`<p class="field-error">${view.t.overPowerBudget}</p>` : nothing}`;
}
