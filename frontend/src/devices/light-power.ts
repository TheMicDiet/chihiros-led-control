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

export function powerPreview(view: View, power: DraftPower | undefined, label: string) {
  if (!power) return nothing;
  return html`<div class="big" aria-live="polite" aria-atomic="true">
    <span>${label}</span><strong>${view.fmt(power.watts, 0)} / ${view.fmt(power.budget, 0)} W</strong>
  </div>${power.over ? html`<p class="field-error">${view.t.overPowerBudget}</p>` : nothing}`;
}
