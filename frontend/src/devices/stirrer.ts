import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { StirrerLayout } from '../ha';
import { fmt, icon, type View } from '../ui';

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
  return html`${view.head(t.stirChannels(channels.length), channels.some((ch) => view.available(ch.entities.switch)))}
    ${repeat(channels, (ch) => ch.channel, (ch) => {
      const id = ch.entities.speed;
      const speedObj = view.state(id);
      const speed = view.numberValue(id);
      return html`${view.switchControl(t.channel(ch.channel), ch.entities.switch, speed === null ? '' : `${t.speed}: ${fmt(speed, 0)}`)}
        ${speedObj ? html`<div class="lightrow"><div class="grow"><span>${t.speed}</span></div>
          <input type="range" min=${speedObj.attributes.min ?? 1} max=${speedObj.attributes.max ?? 100}
            step=${speedObj.attributes.step ?? 1} .value=${String(speed ?? 0)}
            aria-label=${`${t.channel(ch.channel)} ${t.speed}`}
            @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
            @change=${() => view.commitNumber(id)}></div>` : nothing}`;
    })}
    <div class="actions"><button @click=${() => view.open()}>${icon('tune')} ${t.settingsOf}</button></div>`;
}
