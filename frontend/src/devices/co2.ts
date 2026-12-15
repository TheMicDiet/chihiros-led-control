import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { Co2Layout } from '../ha';
import { hhmm, minutes, type View } from '../ui';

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
  const complete = rows.every((row) => {
    const state = view.value(row.schedule);
    return state === 'off' || (state === 'on' && !!hhmm(view.value(row.start)) && !!hhmm(view.value(row.end)));
  });
  let status = !rows.length ? t.noPeriods : complete ? t.co2Now(false) : t.waitingReadings;
  if (complete && periods.length) {
    const now = view.minuteOfDay;
    const scheduledAt = (minute: number): boolean => periods.some((p) => {
      const a = minutes(p.start), b = minutes(p.end);
      return a < b ? minute >= a && minute < b : minute >= a || minute < b;
    });
    const active = scheduledAt(now);
    const next = periods.flatMap((p) => [p.start, p.end])
      .map((time) => ({ time, minute: minutes(time), wait: (minutes(time) - now + 1440) % 1440 }))
      .filter(({ minute, wait }) => wait > 0 && scheduledAt(minute) !== active)
      .sort((a, b) => a.wait - b.wait)[0];
    status = next ? `${t.co2Now(active)} · ${t.co2Next(active, next.time)}` : t.co2Now(active);
  }
  return html`${view.head(status, available)}
    ${repeat(rows, (row) => row.n, (row) => {
      const start = hhmm(view.value(row.start)), end = hhmm(view.value(row.end));
      return view.switchControl(t.period(row.n), row.schedule, start && end ? `${start}–${end}` : '');
    })}
    ${periods.length ? view.timeline(periods.map((p) => ({ start: minutes(p.start), end: minutes(p.end), title: `${p.start}–${p.end}` })), '#16a34a') : nothing}`;
}
