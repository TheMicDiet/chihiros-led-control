import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import type { StirrerLayout } from '../ha';
import type { View } from '../ui';

export function renderStirrer(view: View, layout: StirrerLayout, settings: boolean): TemplateResult {
  const { t } = view;
  const channels = layout.channels || [];
  if (settings) {
    const preRunChannels = layout.linked ? channels.filter((ch) => view.state(ch.entities.pre_run)) : [];
    return html`${view.settingsHead()}
      <section class="stack">
        <h3>${t.beforeDose}</h3>
        <p class="hint">${layout.linked ? t.master(layout.master ?? '') : t.linkPump}</p>
        <p class="hint">${t.preRunHint}</p>
        ${preRunChannels.length ? html`<p class="hint">${t.immediateHint}</p>
          <div class="grid2">${repeat(preRunChannels, (ch) => ch.channel, (ch) => {
            const context = t.channel(ch.channel);
            return view.field(`${context} · ${t.preRun}`, ch.entities.pre_run, 'number', { context });
          })}</div>` : nothing}
        ${layout.linked && channels.some((ch) => !view.state(ch.entities.pre_run))
          ? html`<p class="hint">${t.enablePreRun}</p>` : nothing}
        <div class="links">
          <a href="/config/integrations/integration/chihiros">${t.configure}</a>
          <a href="https://github.com/TheMicDiet/chihiros-led-control/blob/main/docs/stirrers.md#timer-schedules"
            target="_blank" rel="noopener noreferrer">${t.stirTimers}</a>
        </div>
      </section>`;
  }
  const states = channels.map((ch) => view.state(ch.entities.switch)?.state);
  const known = states.every((state) => state === 'on' || state === 'off');
  const subtitle = known && channels.length
    ? t.commandCount(states.filter((state) => state === 'on').length, channels.length)
    : t.stirChannels(channels.length);
  return html`${view.head(subtitle, channels.some((ch) => view.available(ch.entities.switch)))}
    <p class="hint">${t.commanded}</p>
    ${repeat(channels, (ch) => ch.channel, (ch) => {
      const id = ch.entities.speed;
      const speedObj = view.state(id);
      const speed = view.numberValue(id);
      const state = view.state(ch.entities.switch)?.state;
      const status = state === 'on' || state === 'off' ? t.lastCommand(state === 'on') : '';
      const label = state === 'off' ? t.setSpeed : t.speed;
      const min = speedObj?.attributes.min ?? 1;
      const max = speedObj?.attributes.max ?? 100;
      return html`${view.switchControl(t.channel(ch.channel), ch.entities.switch, status)}
        <div class=${state === 'off' ? 'lightrow muted' : 'lightrow'}>
          <label for=${`${id}-speed`}>${label}</label>
          ${speedObj && speed !== null ? html`<input id=${`${id}-speed`} type="range"
            min=${min} max=${max} style=${`--level:${max > min ? 100 * (speed - min) / (max - min) : 0}%`}
            step=${speedObj.attributes.step ?? 1} .value=${live(String(speed))}
            ?disabled=${!view.available(id) || !view.available(ch.entities.switch)}
            aria-label=${`${t.channel(ch.channel)} ${label}`}
            @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
            @change=${() => view.commitNumber(id)}>` : html`<span></span>`}
          <output>${speed === null ? '—' : view.fmt(speed, 0)}</output>
        </div>${view.feedback(id)}`;
    })}`;
}
