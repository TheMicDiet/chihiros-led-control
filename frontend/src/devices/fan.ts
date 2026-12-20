import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { EntityId, FanLayout } from '../ha';
import type { View } from '../ui';

export function renderFan(view: View, layout: FanLayout, settings: boolean): TemplateResult {
  const { t } = view;
  const p = layout.parts;
  const id = p.fan;
  const state = view.state(id);
  const available = view.available(id);
  const auto = state?.attributes.preset_mode === 'Auto';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  const temp = view.value(p.fan_temperature_celsius);
  const unit = view.unit(p.fan_temperature_celsius) || '°C';
  const withUnit = (label: string, entity: EntityId): string => {
    const u = view.unit(entity);
    return u ? `${label} (${u})` : label;
  };
  if (settings) {
    return html`${view.settingsHead()}
      <section class="settings-section">
        <div><h3>${t.fan}</h3><p class="hint">${t.fanImmediate}</p>
          ${presets.length ? html`<p class="hint">${t.fanAutoHint}</p>` : nothing}</div>
        ${presets.length ? html`<div class="chips">${presets.map((preset) => {
          const current = state?.attributes.preset_mode === preset;
          return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
            ?disabled=${!available} @click=${() => {
              if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
            }}>${preset === 'Auto' ? t.fanAuto : t.fanManual}</button>`;
        })}</div>` : nothing}
        <div class="grid2">
          ${p.fan_low_temp ? view.field(withUnit(t.fanStop, p.fan_low_temp), p.fan_low_temp, 'number') : nothing}
          ${p.fan_high_temp ? view.field(withUnit(t.fanStart, p.fan_high_temp), p.fan_high_temp, 'number') : nothing}
        </div>
        ${p.fan_alert_temp ? view.field(withUnit(t.fanAlertTemp, p.fan_alert_temp), p.fan_alert_temp, 'number') : nothing}
        ${view.switchControl(t.fanEco, p.fan_eco_mode)}
      </section>`;
  }
  const bits = [
    auto ? t.fanAuto : state?.attributes.preset_mode === 'Manual' ? t.fanManual : '',
    !auto && percentage != null ? `${view.fmt(percentage, 0)}%` : '',
    temp !== null ? `${view.fmt(temp)} ${unit}` : '',
  ].filter(Boolean);
  return html`
    ${view.head(bits.join(' · '), available)}
    ${view.switchControl(t.fan, id, undefined, auto ? { confirm: t.fanOffAutoConfirm } : undefined)}
    ${percentage != null && !auto ? html`<div class="lightrow">
      <label for=${`${id}-speed`}>${t.fanSpeed}</label>
      <input id=${`${id}-speed`} type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
        style=${`--level:${percentage}%`} .value=${live(String(percentage))}
        ?disabled=${!available}
        @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
        @change=${() => view.commitNumber(id)}>
      <output>${view.fmt(percentage, 0)}%</output>
    </div>` : nothing}
    ${view.feedback(id)}`;
}
