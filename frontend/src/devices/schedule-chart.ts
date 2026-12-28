import { html, nothing, svg } from 'lit';
import type { View } from '../ui';
import { clock, daySegments } from './shared';

interface TargetPeriod {
  start: number;
  end: number;
  target: number;
  title: string;
  weekdays?: number;
  threshold?: number;
}

// Only real boundaries count: midnight splits an overnight line, not its setting.
function changesOn(periods: TargetPeriod[], day: number): number[] {
  const today = 0x40 >> day;
  const yesterday = 0x40 >> ((day + 6) % 7);
  const starts = (p: TargetPeriod) => (p.weekdays ?? 127) & today;
  const ends = (p: TargetPeriod) => (p.weekdays ?? 127) & (p.start > p.end ? yesterday : today);
  const changes = new Set<number>();
  for (const p of periods) {
    if (starts(p) && !periods.some((q) => ends(q) && q.end === p.start && q.target === p.target && q.threshold === p.threshold)) {
      changes.add(p.start);
    }
    if (ends(p) && !periods.some((q) => starts(q) && q.start === p.end)) changes.add(p.end);
  }
  return [...changes].sort((a, b) => a - b);
}

function nextChange(view: View, periods: TargetPeriod[], changes: number[], now: number, day: number) {
  const next = changes.find((time) => time > now);
  if (next !== undefined) return view.t.nextChange(clock(next));
  if (periods.every((p) => (p.weekdays ?? 127) === 127)) {
    return changes.length ? view.t.nextChange(clock(changes[0])) : undefined;
  }
  for (let offset = 1; offset <= 7; offset++) {
    const weekday = (day + offset) % 7;
    const first = changesOn(periods, weekday)[0];
    if (first !== undefined) return view.t.nextChangeDay(view.t.weekdays[weekday][0], clock(first));
  }
  return undefined;
}

export function dailySchedule(periods: TargetPeriod[], day: number, now: number) {
  const spans = periods.flatMap((p) => daySegments(p.start, p.end, p.weekdays ?? 127, day, p.title)
    .map(({ start, end }) => ({ start, end, period: p }))).sort((a, b) => a.start - b.start);
  const active = spans.filter((s) => s.start <= now && now < s.end).map((s) => s.period);
  // An overnight period can occupy both ends of today, but needs just one label.
  const today = periods.filter((p) => spans.some((s) => s.period === p));
  return { periods, day, now, spans, active, today };
}

export function scheduleChart(view: View, schedule: ReturnType<typeof dailySchedule>, unit: string) {
  const { periods, day, now, spans, active } = schedule;
  const { t } = view;
  const fan = unit === '%';
  const changes = changesOn(periods, day);
  const next = nextChange(view, periods, changes, now, day);
  const title = spans.length ? t.scheduleTitle : t.fanEmptyToday;
  const heading = html`<div class="schedule-chart-head"><h3>${title}</h3>
    ${next !== undefined ? html`<span class="hint">${next}</span>` : nothing}
  </div>`;
  if (!spans.length || view.compact) return heading;

  const levels = fan ? [0, 50, 100] : [...new Set(periods.map((p) => p.target))].sort((a, b) => a - b);
  const low = levels[0], high = levels[levels.length - 1];
  const y = fan
    ? (speed: number) => 80 - 70 * speed / 100
    : (target: number) => high === low ? 40 : 10 + 56 * (high - target) / (high - low);
  const paths: { start: number; end: number; line: string }[] = [];
  for (const { start, end, period } of spans) {
    const last = paths[paths.length - 1];
    if (last && last.end === start) {
      last.line += ` V${y(period.target)} H${end}`;
      last.end = end;
    } else {
      paths.push({ start, end, line: `M${start} ${y(period.target)} H${end}` });
    }
  }
  const ticks = [0, ...changes.filter((time) => time > 0)];
  // Sparse axes avoid collisions. Fan period labels already include precise times and thresholds.
  const denseTimes = ticks.some((time, i) => i > 0 && time - ticks[i - 1] < (i === 1 ? 420 : 300));
  const denseLevels = levels.some((target, i) => i > 0 && y(levels[i - 1]) - y(target) < 17);
  const times = denseTimes || ticks.length === 1 ? [0, 720, 1440] : ticks;
  const labels = denseLevels ? [low, high] : levels;
  const titles = schedule.today.map((p) => p.title);
  const summary = `${fan ? t.scheduledSpeed : t.heaterSaved}: ${titles.join(', ')}, ${t.now}: ${clock(now)}`;
  return html`<section class="schedule-plot">
    ${heading}
    <div class="schedule-chart" role="img" aria-label=${summary}>
      ${labels.map((target) => html`<span class="schedule-level" style="top:${y(target)}px">${view.fmt(target)}${fan ? '%' : ` ${unit}`}</span>`)}
      <svg viewBox="0 0 1440 80" preserveAspectRatio="none" aria-hidden="true">
        ${labels.map((target) => svg`<line x1="0" x2="1440" y1=${y(target)} y2=${y(target)} />`)}
        ${paths.map(({ start, line }) => svg`<path class="area" d="${line} V80 H${start} Z" />
          <path class="setpoint" d=${line} />`)}
      </svg>
      <span class="schedule-now" style="left:${now / 14.4}%">
        ${active.length === 1 ? html`<i style="top:${y(active[0].target)}px"></i>` : nothing}
      </span>
      ${times.map((time) => html`<span class="schedule-tick"
        style="left:clamp(0px, calc(${time / 14.4}% - 2.5ch), 100% - 5ch)">${clock(time)}</span>`)}
    </div>
    ${!fan && (denseTimes || denseLevels) ? titles.map((title) => html`<p class="hint">${title}</p>`) : nothing}
  </section>`;
}
