import { html, nothing } from 'lit';
import type { SavedSchedule } from '../ha';
import type { View } from '../ui';
import { clock, timelineHours } from './shared';

type Dose = { at: number; ml: number };
export type Plan = { doses: Dose[]; total: number; rounded: boolean; estimated: boolean };

const planCache = new WeakMap<SavedSchedule, { legacy: boolean; t: View['t']; result: Plan | string }>();

// Match dose_estimate.py. Only DYDOSE is known to divide integer tenths and
// use a fixed, truncated interval with the last slot at or before the end.
export function calculate(view: View, schedule: SavedSchedule, legacy: boolean): Plan | string {
  const cached = planCache.get(schedule);
  if (cached && cached.legacy === legacy && cached.t === view.t) return cached.result;
  const result = computePlan(view, schedule, legacy);
  planCache.set(schedule, { legacy, t: view.t, result });
  return result;
}

function computePlan(view: View, schedule: SavedSchedule, legacy: boolean): Plan | string {
  const { type, daily_ml: daily, points } = schedule;
  const { t } = view;
  const windows = type === 'free';
  const hourly = type === 'auto';
  const split = windows || hourly;
  const count = hourly ? 24 : windows ? points.reduce((sum, p) => sum + (p.number ?? 0), 0) : points.length;
  if (windows && (!count || count > 24 || points.some((p) => !p.number))) return t.windowCount;
  if (type !== 'timer' && (daily === null || Math.round(daily * 10) < 2 * count)) {
    return t.minimumDaily(view.fmt(count * 0.2));
  }
  const tenths = Math.round((daily ?? 0) * 10);
  const each = legacy ? Math.floor(tenths / count) / 10 : (daily ?? 0) / count;
  const doses: Dose[] = [];
  for (const point of points) {
    const start = point.start_hour * 60 + point.start_minute;
    if (hourly) {
      const ml = legacy ? each : Math.floor(Math.round((point.volume_ml ?? each) * 1000) / 100) / 10;
      for (let h = 0; h < 24; h++) doses.push({ at: h * 60 + point.start_minute, ml });
    } else if (windows) {
      const duration = point.duration_minutes ?? 0;
      const n = point.number ?? 0;
      if (duration < 30 || start + duration >= 1440) return t.windowDuration;
      const step = n > 1 ? Math.floor(duration / (n - 1)) : 0;
      for (let i = 0; i < n; i++) {
        doses.push({ at: start + (legacy ? i * step : Math.floor(i * duration / n)), ml: each });
      }
    } else {
      const ml = type === 'timer' ? point.volume_ml : daily;
      if (!ml || ml < 0.2) return t.doseLimits;
      doses.push({ at: start, ml });
    }
  }
  doses.sort((a, b) => a.at - b.at);
  for (let i = 1; i < doses.length; i++) {
    if (doses[i].at === doses[i - 1].at) return t.doseConflict(clock(doses[i].at));
  }
  return {
    doses, total: doses.reduce((sum, dose) => sum + dose.ml, 0),
    rounded: (hourly || (legacy && windows)) && tenths % count !== 0, estimated: !legacy && split,
  };
}

export function nextDose(view: View, frequency: number, plan: Plan): string | undefined {
  const today = view.weekdayIndex;
  const minute = view.minuteOfDay;
  for (let offset = 0; offset <= 7; offset++) {
    const day = (today + offset) % 7;
    if (!(frequency & (0x40 >> day))) continue;
    const dose = offset ? plan.doses[0] : plan.doses.find(({ at }) => at > minute);
    if (dose) {
      const amount = `${view.fmt(dose.ml, 3)} mL`;
      return (plan.estimated ? view.t.nextDoseEstimated : view.t.nextDose)(
        view.t.weekdays[day][0], clock(dose.at), amount,
      );
    }
  }
  return undefined;
}

function doseRail(view: View, plan: Plan, showNow: boolean) {
  const minute = view.minuteOfDay;
  const dense = plan.doses.length > 8;
  const prefix = plan.estimated ? '≈ ' : '';
  let lastMl = Number.NaN;
  let lastFormatted = '';
  const labels = plan.doses.map(({ at, ml }) => {
    if (ml !== lastMl) {
      lastMl = ml;
      lastFormatted = `${prefix}${view.fmt(ml, 3)} mL`;
    }
    return `${clock(at)} · ${lastFormatted}`;
  });
  const aria = showNow
    ? `${labels.join(', ')}, ${view.t.now}: ${clock(minute)}`
    : labels.join(', ');
  return html`<div class="pump-timeline" ?data-dense=${dense} role="img" aria-label=${aria}>
    <div class="pump-timeline-rail">
      ${plan.doses.map((dose, index) => html`<span class="pump-dose-tick" title=${labels[index]}
        ?data-past=${showNow && dose.at <= minute} style=${`left:${dose.at / 14.4}%`}></span>`)}
      ${showNow ? html`<span class="pump-now" style=${`left:${minute / 14.4}%`}></span>` : nothing}
    </div>
    ${timelineHours}
  </div>`;
}

export function doseTimeline(view: View, frequency: number, plan: Plan) {
  if (view.compact || !(frequency & (0x40 >> view.weekdayIndex)) || !plan.doses.length) return nothing;
  return doseRail(view, plan, true);
}

export function preview(view: View, schedule: SavedSchedule, plan: Plan, color?: string) {
  const { doses } = plan;
  const { t } = view;
  const fixed = schedule.type === 'timer';
  const times = html`<div class="dose-times">${doses.map(({ at, ml }) => html`<span>${clock(at)}${fixed ? ` · ${view.fmt(ml)} mL` : ''}</span>`)}</div>`;
  return html`<div class="dose-preview" style=${color ? `--liquid:${color}` : nothing}>
    ${doseRail(view, plan, false)}
    ${doses.length > 8 ? html`<details><summary>${t.allTimes} · ${clock(doses[0].at)}–${clock(doses[doses.length - 1].at)}</summary>${times}</details>` : times}
  </div>`;
}
