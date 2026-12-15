import { html, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { StirrerLayout } from '../ha';
import type { View } from '../ui';

export function renderStirrer(view: View, layout: StirrerLayout, settings: boolean): TemplateResult {
  const { t } = view;
  const channels = layout.channels || [];
  if (settings) {
    return html`${view.settingsHead()}
      ${repeat(channels, (ch) => ch.channel, (ch) => html`
        <div class="grid2"><b class="rowlabel">${t.channel(ch.channel)}</b>
          ${view.field(t.speed, ch.entities.speed, 'number')}
          ${ch.entities.pre_run ? view.field(t.preRun, ch.entities.pre_run, 'number', { min: 0 }) : html`<span></span>`}
        </div>`)} `;
  }
  const states = channels.map((ch) => view.state(ch.entities.switch)?.state);
  const known = states.every((state) => state === 'on' || state === 'off');
  const subtitle = known && channels.length
    ? t.runningCount(states.filter((state) => state === 'on').length, channels.length)
    : t.stirChannels(channels.length);
  return html`${view.head(subtitle, channels.some((ch) => view.available(ch.entities.switch)))}
    ${repeat(channels, (ch) => ch.channel, (ch) => {
      const id = ch.entities.speed;
      const speedObj = view.state(id);
      const speed = view.numberValue(id);
      const state = view.state(ch.entities.switch)?.state;
      const status = state === 'on' ? t.running : state === 'off' ? t.stopped : '';
      const label = state === 'off' ? t.setSpeed : t.speed;
      const min = speedObj?.attributes.min ?? 1;
      const max = speedObj?.attributes.max ?? 100;
      return html`${view.switchControl(t.channel(ch.channel), ch.entities.switch, status)}
        <div class="lightrow">
          <label for=${`${id}-speed`}>${label}</label>
          ${speedObj && speed !== null ? html`<input id=${`${id}-speed`} type="range"
            min=${min} max=${max} style=${`--level:${100 * (speed - min) / (max - min)}%`}
            step=${speedObj.attributes.step ?? 1} .value=${String(speed)}
            ?disabled=${!view.available(id) || !view.available(ch.entities.switch)}
            aria-label=${`${t.channel(ch.channel)} ${label}`}
            @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
            @change=${() => view.commitNumber(id)}>` : html`<span></span>`}
          <output>${speed === null ? '—' : view.fmt(speed, 0)}</output>
        </div>`;
    })}`;
}
