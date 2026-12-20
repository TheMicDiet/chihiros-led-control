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
    const firstSwitch = channels.find((ch) => ch.entities.switch)?.entities.switch;
    const scheduleRoot = (event: Event) => (event.currentTarget as HTMLElement).closest('section')!;
    const sendSchedule = (event: Event) => {
      const root = scheduleRoot(event);
      const ch = Number(root.querySelector<HTMLSelectElement>('[data-stir-channel]')?.value ?? 1);
      const start = root.querySelector<HTMLInputElement>('[data-stir-start]')?.value || '08:00';
      const mins = Math.max(1, Math.min(999, Number(root.querySelector<HTMLInputElement>('[data-stir-minutes]')?.value ?? 10)));
      view.run(firstSwitch, 'chihiros.set_stir_schedule', {
        channel: ch, points: [{ start, minutes: mins }],
      }, { success: t.stirScheduleSaved, schedule: true });
    };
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
      </section>
      ${channels.length && firstSwitch ? html`<section class="settings-section">
        <div><h3>${t.stirSchedule}</h3><p class="hint">${t.stirScheduleHint}</p></div>
        <div class="grid3">
          <label>${t.stirScheduleChannel}
            <select data-stir-channel>
              ${channels.map((ch) => html`<option value=${ch.channel}>${t.channel(ch.channel)}</option>`)}
            </select>
          </label>
          <label>${t.stirScheduleStart}
            <input type="time" data-stir-start value="08:00">
          </label>
          <label>${t.stirScheduleMinutes}
            <input type="number" data-stir-minutes min="1" max="999" step="1" value="10">
          </label>
        </div>
        <div class="actions">
          <button class="primary" ?disabled=${!view.available(firstSwitch)} @click=${sendSchedule}>${t.stirScheduleSave}</button>
        </div>
        ${view.feedback(firstSwitch)}
      </section>` : nothing}
      <div class="links">
        <a href="/config/integrations/integration/chihiros">${t.configure}</a>
        <a href="https://github.com/TheMicDiet/chihiros-led-control/blob/main/docs/stirrers.md#timer-schedules"
          target="_blank" rel="noopener noreferrer">${t.stirTimers}</a>
      </div>`;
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
      const min = speedObj?.attributes.min ?? 0;
      const max = speedObj?.attributes.max ?? 20;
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
