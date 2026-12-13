import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { Co2Layout } from '../ha';
import { hhmm, icon, minutes, type View } from '../ui';

export function renderCo2(view: View, layout: Co2Layout, settings: boolean): TemplateResult {
  const { t } = view;
  const rows = Object.entries(layout.parts).flatMap(([key, schedule]) => {
    const match = /^co2_schedule(_(\d+))?$/.exec(key);
    if (!match) return [];
    const suffix = match[1] ?? '';
    return [{ n: Number(match[2] ?? 1), schedule, start: layout.parts[`co2_start${suffix}`], end: layout.parts[`co2_end${suffix}`] }];
  }).sort((a, b) => a.n - b.n);
  if (settings) {
    return html`${view.settingsHead()}
      ${repeat(rows, (row) => row.n, (row) => {
        const disabled = view.value(row.schedule) === 'on';
        return html`${view.switchControl(t.period(row.n), row.schedule)}
          <div class="grid2">${view.field(t.lightOn, row.start, 'time', { disabled })}${view.field(t.lightOff, row.end, 'time', { disabled })}</div>`;
      })}<p class="hint">${t.co2Manage}</p>`;
  }
  const periods = rows.filter((row) => view.value(row.schedule) === 'on')
    .map((row) => ({ start: hhmm(view.value(row.start)), end: hhmm(view.value(row.end)) }))
    .filter((p) => p.start && p.end && p.start !== p.end);
  const available = rows.some((row) => view.available(row.schedule));
  let status = available ? t.off : rows.length ? '' : t.noPeriods;
  if (periods.length) {
    const now = view.minuteOfDay;
    const active = periods.find((p) => {
      const a = minutes(p.start), b = minutes(p.end);
      return a < b ? now >= a && now < b : now >= a || now < b;
    });
    const upcoming = periods.map((p) => ({ p, wait: (minutes(p.start) - now + 1440) % 1440 }))
      .sort((a, b) => a.wait - b.wait)[0];
    status = active ? `${t.co2Now(true)} · ${t.co2Next(true, active.end)}` : upcoming ? `${t.co2Now(false)} · ${t.co2Next(false, upcoming.p.start)}` : t.co2Now(false);
  }
  return html`${view.head(status, available)}
    ${repeat(rows, (row) => row.n, (row) => {
      const start = hhmm(view.value(row.start)), end = hhmm(view.value(row.end));
      return view.switchControl(t.period(row.n), row.schedule, start && end ? `${start}–${end}` : '');
    })}
    ${periods.length ? view.timeline(periods.map((p) => ({ start: minutes(p.start), end: minutes(p.end), label: `${p.start}–${p.end}` })), '#16a34a') : nothing}
    <div class="actions"><button @click=${() => view.open()}>${icon('tune')} ${t.settingsOf}</button></div>`;
}
