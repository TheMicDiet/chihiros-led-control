import { html, nothing, svg } from 'lit';
import { live } from 'lit/directives/live.js';
import type { LightCurve, LightLayout } from '../ha';
import type { View } from '../ui';
import { draftPower, isBlendOverBudget, powerPreview, powerSliderState, type PowerProfile } from './light-power';
import { channelName } from './light-schedule';
import { clock } from './shared';

const DAY = 1440;
const MAX_MINUTE = DAY * 2;
const MAX_POINTS = 1440;
const LEFT = 40, RIGHT = 330, TOP = 12, BOTTOM = 152, WIDTH = 350, HEIGHT = 184;
type Points = LightCurve[string];

// Power-limited lamps repeat the curve daily, including the last-to-first fade.
function dailyLevel(points: Points, minute: number): number {
  if (!points.length) return 0;
  const time = minute % DAY;
  let start = -Infinity, end = Infinity, low = 0, high = 0;
  let exact: number | undefined;
  for (const [at, level] of points) {
    const current = at % DAY;
    if (current === time) exact = level;
    const before = current < time ? current : current - DAY;
    const after = before + DAY;
    if (before >= start) { start = before; low = level; }
    if (after <= end) { end = after; high = level; }
  }
  if (exact !== undefined) return exact;
  // Match the device's nearest rounding, with half levels rounded up.
  return Math.round((low * (end - time) + high * (time - start)) / (end - start));
}

// Interpolate the draft for the editor only, not the data sent to the lamp.
export function levelAt(points: Points, minute: number): number {
  const next = points.findIndex(([time]) => time > minute);
  if (next < 0) return points.length && points[points.length - 1][0] === minute ? points[points.length - 1][1] : 0;
  const [end, target] = points[next];
  if (next > 0 && points[next - 1][0] === minute) return points[next - 1][1];
  if (next === 0) return 0;
  const [start, level] = points[next - 1];
  return Math.round(level + (target - level) * (minute - start) / (end - start));
}

// Render the same repeating interpolation used for levels while retaining
// original timestamps separately for editable markers.
function dailyPoints(points: Points, end: number): [number, number][] {
  if (!points.length) return [];
  const unique = new Map<number, number>();
  for (const [time, level] of points) {
    const daily = time % DAY;
    unique.set(daily, level);
  }
  const stops = [...unique].sort(([a], [b]) => a - b);
  const midnight = dailyLevel(points, 0);
  const result: [number, number][] = [[0, midnight]];
  for (let day = 0; day < end; day += DAY) {
    for (const [time, level] of stops) {
      if (time > 0 && day + time < end) result.push([day + time, level]);
    }
    result.push([Math.min(day + DAY, end), dailyLevel(points, Math.min(day + DAY, end))]);
  }
  return result;
}

function curveScale(end: number, maximum: number, bottom = BOTTOM) {
  const x = (time: number) => LEFT + (RIGHT - LEFT) * time / end;
  const y = (level: number) => bottom - (bottom - TOP) * level / maximum;
  const ticks = Array.from({ length: 5 }, (_, i) => end * i / 4);
  return { x, y, ticks };
}

function renderCurveGrid(end: number, minute: number, maximum: number) {
  const { x, y, ticks } = curveScale(end, maximum);
  return {
    x,
    y,
    grid: svg`<g class="curve-grid">
      ${Array.from({ length: 5 }, (_, i) => maximum * i / 4).map((level) => svg`<line x1=${LEFT} x2=${RIGHT} y1=${y(level)} y2=${y(level)} />
        <text x="34" y=${y(level)} text-anchor="end" dominant-baseline="central">${level}%</text>`)}
      ${ticks.map((time) => svg`<line x1=${x(time)} x2=${x(time)} y1=${TOP} y2=${BOTTOM} />
        <text x=${x(time)} y=${BOTTOM + 21} text-anchor="middle">${clock(time)}</text>`)}
    </g>
    <line class="curve-cursor" x1=${x(minute)} x2=${x(minute)} y1=${TOP} y2=${BOTTOM} />`,
  };
}

function curveMaximum(layout: LightLayout, series: readonly { name: string; points: Points }[]): number {
  let maximum = 100;
  for (const { name, points } of series) {
    maximum = Math.max(maximum, layout.channel_maxima?.[name] ?? 100);
    for (const [, level] of points) maximum = Math.max(maximum, level);
  }
  return Math.ceil(maximum / 100) * 100;
}

type GraphSeries = {
  name: string;
  points: Points;
  displayPoints: Points;
  level: number;
  liveMinute: number;
  has: boolean;
  previewing: boolean;
};

const dragBoxes = new WeakMap<SVGSVGElement, DOMRect>();

function graph(view: View, layout: LightLayout, series: readonly GraphSeries[], minute: number, step: number,
  times: readonly number[], playing: boolean, showPending: boolean, previous?: number, nextPoint?: number,
  cachedMaximum?: number, cachedPolylines?: readonly string[]) {
  const last = times[times.length - 1];
  const end = minute > DAY || last > DAY ? MAX_MINUTE : DAY;
  const maximum = cachedMaximum ?? curveMaximum(layout, series.map(({ name, displayPoints }) => ({ name, points: displayPoints })));
  const { x, y, grid } = renderCurveGrid(end, minute, maximum);
  const readPointer = (ev: PointerEvent) => {
    const plot = ev.currentTarget as SVGSVGElement;
    if (ev.type === 'pointerdown') {
      if (ev.button !== 0 || !ev.isPrimary) return;
      plot.setPointerCapture(ev.pointerId);
      dragBoxes.set(plot, plot.getBoundingClientRect());
      // A vertical swipe cancels the pointer. Commit touch selection only on release.
      if (ev.pointerType === 'touch') return;
      const marker = (ev.target as Element).getAttribute('data-minute');
      if (marker !== null) {
        view.chooseCurveMinute(Number(marker));
        return;
      }
    } else {
      if (!plot.hasPointerCapture(ev.pointerId)) return;
      if (ev.type === 'pointerup' || ev.type === 'pointercancel') {
        const box = dragBoxes.get(plot) ?? plot.getBoundingClientRect();
        dragBoxes.delete(plot);
        if (ev.pointerType !== 'touch' || ev.type !== 'pointerup') return;
        const proportion = ((ev.clientX - box.left) * WIDTH / box.width - LEFT) / (RIGHT - LEFT);
        view.chooseCurveMinute(Math.max(0, Math.min(end, Math.round(proportion * end / step) * step)));
        return;
      }
      if (ev.pointerType === 'touch' || ev.type !== 'pointermove') return;
    }
    const box = dragBoxes.get(plot) ?? plot.getBoundingClientRect();
    const proportion = ((ev.clientX - box.left) * WIDTH / box.width - LEFT) / (RIGHT - LEFT);
    view.chooseCurveMinute(Math.max(0, Math.min(end, Math.round(proportion * end / step) * step)));
  };
  const onKeyDown = (ev: KeyboardEvent) => {
    let next: number | undefined;
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowDown') next = Math.max(0, minute - step);
    else if (ev.key === 'ArrowRight' || ev.key === 'ArrowUp') next = Math.min(end, minute + step);
    else if (ev.key === 'Home') next = times[0] ?? 0;
    else if (ev.key === 'End') next = last ?? end;
    else if (ev.key === 'PageUp') next = nextPoint;
    else if (ev.key === 'PageDown') next = previous;
    if (next === undefined) return;
    ev.preventDefault();
    view.chooseCurveMinute(next);
  };
  return html`<svg class="curve-chart" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="slider" tabindex="0"
    ?data-previewing=${playing}
    aria-label=${view.t.curveGraph} aria-describedby="curve-keyboard-help"
    aria-valuemin="0" aria-valuemax=${end} aria-valuenow=${minute} aria-valuetext=${clock(minute)}
    @pointerdown=${readPointer} @pointermove=${readPointer} @pointerup=${readPointer} @pointercancel=${readPointer} @keydown=${onKeyDown}>
    ${grid}
    ${series.map(({ name, points, displayPoints, level, liveMinute, has, previewing }, idx) => svg`<g class="curve-series" data-channel=${name}>
      <polyline points=${cachedPolylines?.[idx] ?? (layout.power_profile ? dailyPoints(displayPoints, end) : displayPoints).map(([time, value]) => `${x(time)},${y(value)}`).join(' ')} />
      ${points
        .filter(([time]) => !previewing || time !== liveMinute)
        .map(([time, value]) => svg`<circle data-minute=${time} cx=${x(time)} cy=${y(value)} r=${time === minute ? 5 : 3} />`)}
      ${previewing
        ? svg`<circle class="curve-live" cx=${x(liveMinute)} cy=${y(level)} r="4.5" />`
        : (playing || (showPending && !has)) && points.length
          ? svg`<circle class="curve-live" cx=${x(minute)} cy=${y(level)} r="3.5" />`
          : nothing}
    </g>`)}
  </svg>`;
}

const CURVE_TIME_PATTERN = /^(?:[0-3]\d:[0-5]\d|4[0-7]:[0-5]\d|48:00)$/;

function clockField(view: View, minute: number) {
  const invalid = view.curveTimeDraft !== undefined;
  const errorId = 'curve-time-error';
  return html`<label class="curve-time">${view.t.curveTime}
    <input required inputmode="text" type="text"
      aria-invalid=${invalid} aria-describedby=${invalid ? errorId : nothing}
      .value=${live(view.curveTimeDraft ?? clock(minute))}
      @focus=${() => { if (view.lightCurveDemo) view.chooseCurveMinute(minute); }}
      @input=${(ev: Event) => {
        const value = (ev.currentTarget as HTMLInputElement).value;
        if (CURVE_TIME_PATTERN.test(value)) {
          const [hour, min] = value.split(':').map(Number);
          view.chooseCurveMinute(hour * 60 + min);
        } else {
          view.setCurveTimeDraft(value);
        }
      }}
      @change=${(ev: Event) => {
        const value = (ev.currentTarget as HTMLInputElement).value.trim();
        if (!CURVE_TIME_PATTERN.test(value)) {
          view.setCurveTimeDraft(value);
          return;
        }
        const [hour, min] = value.split(':').map(Number);
        view.chooseCurveMinute(hour * 60 + min);
      }}>
  </label>`;
}

function addLevel(curve: LightCurve, id: number, minute: number, level: number): LightCurve {
  const points = curve[id] ?? [];
  return { ...curve, [id]: [...points.filter(([time]) => time !== minute), [minute, level]].sort(([a], [b]) => a - b) };
}

export function curveStopCount(saved?: LightCurve | null, fallback?: number | null): number | null {
  if (saved) {
    const times = new Set<number>();
    for (const points of Object.values(saved)) {
      for (const [time] of points) times.add(time);
    }
    if (times.size > 0) return times.size;
  }
  return fallback ?? null;
}

function transmittedPoints(points: Points, step: number): Points {
  if (step === 1) return [...points].sort(([a], [b]) => a - b);
  // Slot controllers round half up. Later writes replace earlier points in the same slot.
  const slots = new Map<number, number>();
  for (const [minute, level] of points) slots.set(Math.round(minute / step) * step, level);
  return [...slots].sort(([a], [b]) => a - b);
}

export function daylightGraph(view: View, layout: LightLayout, series: readonly { name: string; points: Points }[], label: string,
  levels?: Readonly<Record<string, number>>, nowLevels?: Readonly<Record<string, number>>) {
  if (!series.length) return nothing;
  const end = series.some(({ points }) => points.some(([time]) => time > DAY)) ? MAX_MINUTE : DAY;
  const bottom = 112;
  const maximum = curveMaximum(layout, series);
  const { x, y, ticks } = curveScale(end, maximum, bottom);
  const now = view.minuteOfDay;
  // Alternate colors along identical paths so no channel hides another.
  const paths = series.map(({ name, points }) => ({
    name, points, path: points.map(([time, level]) => `${x(time)},${y(level)}`).join(' '),
  }));
  return html`<div class="daylight">
    <svg class="daylight-chart" viewBox="0 0 ${WIDTH} ${bottom + 32}" role="img"
      aria-label=${`${label} · ${view.t.now}: ${clock(now)}`}>
      <g class="daylight-grid">
        ${[0, maximum / 2, maximum].map((level) => svg`<line x1=${LEFT} x2=${RIGHT} y1=${y(level)} y2=${y(level)} />
          <text x="34" y=${y(level)} text-anchor="end" dominant-baseline="central">${level}%</text>`)}
        ${ticks.map((time) => svg`<text x=${x(time)} y=${bottom + 21} text-anchor="middle">${clock(time)}</text>`)}
      </g>
      <line class="daylight-now" x1=${x(now)} x2=${x(now)} y1=${TOP} y2=${bottom} />
      ${paths.map((series) => {
        const { name, points, path } = series;
        const matching = paths.filter((other) => other.path === path);
        const shared = matching.length > 1;
        const nowLevel = nowLevels?.[name];
        return svg`<g class="daylight-series" data-channel=${name}>
          <polyline points=${path} stroke-dasharray=${shared ? `6 ${6 * (matching.length - 1)}` : nothing}
            stroke-dashoffset=${shared ? -6 * matching.indexOf(series) : nothing} />
          ${points.length === 1 ? svg`<circle cx=${x(points[0][0])} cy=${y(points[0][1])} r="3" />` : nothing}
          ${nowLevel !== undefined ? svg`<circle class="daylight-now-dot" cx=${x(now)} cy=${y(nowLevel)} r="3.5" />` : nothing}
        </g>`;
      })}
    </svg>
    <div class="daylight-key">${series.map(({ name }) => html`<span data-channel=${name}><i aria-hidden="true"></i>${channelName(view, name)}${levels && levels[name] !== undefined ? ` ${view.fmt(levels[name])}%` : nothing}</span>`)}</div>
  </div>`;
}

export function savedCurveGraph(view: View, layout: LightLayout) {
  const saved = view.state(layout.parts.auto_mode)?.attributes.saved_curve;
  const channels = layout.curve_channels;
  if (!saved || !channels) return nothing;
  const rawSeries = Object.entries(channels)
    .sort((a, b) => a[1] - b[1])
    .map(([name, id]) => ({ name, points: transmittedPoints(saved[id] ?? [], layout.curve_time_step ?? 1) }))
    .filter(({ points }) => points.length > 0);
  if (!rawSeries.length) return nothing;
  const end = rawSeries.some(({ points }) => points.some(([time]) => time > DAY)) ? MAX_MINUTE : DAY;
  const series = layout.power_profile
    ? rawSeries.map(({ name, points }) => ({ name, points: dailyPoints(points, end) }))
    : rawSeries;
  const nowLevels: Record<string, number> = {};
  for (const { name, points } of rawSeries) {
    nowLevels[name] = layout.power_profile ? dailyLevel(points, view.minuteOfDay) : levelAt(points, view.minuteOfDay);
  }
  return daylightGraph(view, layout, series, view.t.lightCurve, nowLevels, nowLevels);
}

function normalizeCurve(curve?: LightCurve | null): [string, [number, number][]][] {
  if (!curve) return [];
  return Object.entries(curve)
    .filter(([, points]) => points.length > 0)
    .map(([id, points]): [string, [number, number][]] => [
      String(id),
      [...points].map(([time, level]): [number, number] => [time, level]).sort(([a], [b]) => a - b),
    ])
    .sort(([a], [b]) => a.localeCompare(b));
}

export function sameLightCurve(a?: LightCurve | null, b?: LightCurve | null): boolean {
  const left = normalizeCurve(a);
  const right = normalizeCurve(b);
  if (left.length !== right.length) return false;
  return left.every(([id, points], i) => {
    const [otherId, otherPoints] = right[i];
    if (id !== otherId || points.length !== otherPoints.length) return false;
    return points.every(([time, level], j) => time === otherPoints[j][0] && level === otherPoints[j][1]);
  });
}

interface CurveDirtyCache {
  draft: LightCurve | undefined;
  saved: LightCurve | null | undefined;
  dirty: boolean;
}
const dirtyCaches = new WeakMap<LightLayout, CurveDirtyCache>();

export function curveDraftDirty(view: View, layout: LightLayout): boolean {
  const draft = view.lightCurveDraft;
  if (draft === undefined) return false;
  const saved = view.state(layout.parts.auto_mode)?.attributes.saved_curve;
  const cached = dirtyCaches.get(layout);
  if (cached && cached.draft === draft && cached.saved === saved) return cached.dirty;
  const dirty = !sameLightCurve(draft, saved);
  dirtyCaches.set(layout, { draft, saved, dirty });
  return dirty;
}

function dailyStops(points: Points): [number, number][] {
  if (!points.length) return [];
  const unique = new Map<number, number>();
  for (let i = 0; i < points.length; i++) {
    unique.set(points[i][0] % DAY, points[i][1]);
  }
  const stops = [...unique];
  stops.sort((a, b) => a[0] - b[0]);
  return stops;
}

function overBudgetMinute(
  profile: PowerProfile | null | undefined,
  series: readonly { name: string; displayPoints: Points }[],
): number | undefined {
  if (!profile) return undefined;
  const count = series.length;
  const keys = new Array<string>(count);
  const stopsByChannel = new Array<[number, number][]>(count);
  const peaks = new Array<number>(count);
  let hasAny = false;
  for (let c = 0; c < count; c++) {
    keys[c] = series[c].name;
    const stops = dailyStops(series[c].displayPoints);
    stopsByChannel[c] = stops;
    let peak = 0;
    for (let i = 0; i < stops.length; i++) {
      if (stops[i][1] > peak) peak = stops[i][1];
    }
    peaks[c] = peak;
    if (stops.length > 0) hasAny = true;
  }
  if (!hasAny || !isBlendOverBudget(profile, keys, peaks)) return undefined;

  const wattsTables = keys.map((key) => profile.watts[key]);
  const minTables = profile.minimum_watts ? keys.map((key) => profile.minimum_watts![key]) : undefined;
  const rawBudget = profile.raw_budget;
  const segIndex = new Int32Array(count);
  const levels = new Int32Array(count);

  for (let m = 0; m < DAY; m++) {
    let raw = 0;
    let valid = true;
    for (let c = 0; c < count; c++) {
      const stops = stopsByChannel[c];
      const n = stops.length;
      let level = 0;
      if (n === 1) {
        level = stops[0][1];
      } else if (n > 1) {
        let idx = segIndex[c];
        while (idx < n && stops[idx][0] <= m) idx++;
        segIndex[c] = idx;
        const prev = stops[idx === 0 ? n - 1 : idx - 1];
        if (prev[0] === m) {
          level = prev[1];
        } else {
          const next = stops[idx === n ? 0 : idx];
          const start = idx === 0 ? prev[0] - DAY : prev[0];
          const end = idx === n ? next[0] + DAY : next[0];
          const low = prev[1];
          const high = next[1];
          level = low === high ? low : Math.round((low * (end - m) + high * (m - start)) / (end - start));
        }
      }
      levels[c] = level;
      const w = wattsTables[c]?.[level];
      if (w === undefined || (minTables && minTables[c]?.[level] === undefined)) {
        valid = false;
        break;
      }
      raw += w;
    }
    if (!valid) continue;
    const remaining = rawBudget - raw;
    if (remaining < 0) {
      let over = true;
      if (minTables) {
        for (let c = 0; c < count; c++) {
          const level = levels[c];
          if (level > 0 && minTables[c][level] <= remaining + wattsTables[c][level]) {
            over = false;
            break;
          }
        }
      }
      if (over) return m;
    }
  }
  return undefined;
}

interface CurveStaticCache {
  channels: Readonly<Record<string, number>>;
  draft: LightCurve;
  profile: PowerProfile | null | undefined;
  ordered: readonly { id: number; name: string; points: [number, number][] }[];
  times: readonly number[];
  totalPoints: number;
  overMinute: number | undefined;
  maximum: number;
  polylinesDay?: readonly string[];
  polylinesTwoDay?: readonly string[];
}
const staticCaches = new WeakMap<LightLayout, CurveStaticCache>();

function buildPolylines(
  ordered: readonly { points: [number, number][] }[],
  hasPowerBudget: boolean,
  end: number,
  maximum: number,
): readonly string[] {
  const { x, y } = curveScale(end, maximum);
  return ordered.map(({ points }) =>
    (hasPowerBudget ? dailyPoints(points, end) : points).map(([time, value]) => `${x(time)},${y(value)}`).join(' '),
  );
}

function getStaticCurveState(
  layout: LightLayout,
  channels: Readonly<Record<string, number>>,
  draft: LightCurve,
  profile: PowerProfile | null | undefined,
): CurveStaticCache {
  const cached = staticCaches.get(layout);
  if (
    cached &&
    cached.channels === channels &&
    cached.draft === draft &&
    cached.profile === profile
  ) {
    return cached;
  }
  const ordered = Object.entries(channels)
    .sort((a, b) => a[1] - b[1])
    .map(([name, id]) => ({
      id,
      name,
      points: [...(draft[id] ?? [])].map(([t, l]): [number, number] => [t, l]).sort(([a], [b]) => a - b),
    }));
  const timeSet = new Set<number>();
  let totalPoints = 0;
  for (const item of ordered) {
    totalPoints += item.points.length;
    for (const [time] of item.points) timeSet.add(time);
  }
  const times = [...timeSet].sort((a, b) => a - b);
  const overMinute = overBudgetMinute(profile, ordered.map(({ name, points }) => ({ name, displayPoints: points })));
  const maximum = curveMaximum(layout, ordered);
  const entry: CurveStaticCache = { channels, draft, profile, ordered, times, totalPoints, overMinute, maximum };
  staticCaches.set(layout, entry);
  return entry;
}

export function lightCurveEditor(view: View, layout: LightLayout) {
  const { t } = view;
  const p = layout.parts;
  const apply = p.auto_mode;
  const channels = layout.curve_channels;
  const attrs = view.state(apply)?.attributes;
  if (!apply || !channels) return html`<p class="hint">${t.unavailable}</p>`;
  const saved = attrs?.saved_curve;
  const draft = view.lightCurveDraft ?? saved ?? {};
  const dirty = curveDraftDirty(view, layout);
  const saving = view.actionState('light_curve') === 'pending' || view.actionState('light_curve_reset') === 'pending';
  const step = layout.curve_time_step ?? 1;
  const minute = view.curveMinute;
  const invalidTime = view.curveTimeDraft !== undefined;
  const hasPowerBudget = Boolean(layout.power_profile);
  const cached = getStaticCurveState(layout, channels, draft, layout.power_profile);
  const hasPreview = !invalidTime && view.curvePreview.size > 0;
  // Daily curves identify 01:30 and 25:30 as the same point. Keep the saved
  // timestamp when editing through its other day, including 00:00 and 48:00.
  const selected = (time: number) => hasPowerBudget ? time % DAY === minute % DAY : time === minute;
  const selectedAt = (points: Points) => points.find(([time]) => time === minute)?.[0]
    ?? points.find(([time]) => selected(time))?.[0];
  const series = cached.ordered.map(({ id, name, points }) => {
    const at = selectedAt(points);
    const has = at !== undefined;
    const liveMinute = view.lightCurveDemo ? minute : at ?? minute;
    const previewing = !invalidTime && view.curvePreview.has(id);
    const level = view.curvePreview.get(id) ?? (!view.lightCurveDemo && at !== undefined
      ? points.find(([time]) => time === at)![1]
      : hasPowerBudget ? dailyLevel(points, minute) : levelAt(points, minute));
    const displayPoints = previewing
      ? [...points.filter(([time]) => time !== liveMinute), [liveMinute, level] as [number, number]].sort(([a], [b]) => a - b)
      : points;
    return { id, name, points, displayPoints, at, liveMinute, has, canAdd: points.length < MAX_POINTS, level, previewing };
  });
  const keys = series.map((item) => item.name);
  const currentLevels = series.map((item) => item.level);
  const power = layout.power_profile && view.curveTimeDraft === undefined
    ? draftPower(view, layout, Object.fromEntries(series.map(({ name, level }) => [name, level])))
    : undefined;
  const overMinute = hasPowerBudget && !invalidTime
    ? (hasPreview ? overBudgetMinute(layout.power_profile, series) : cached.overMinute)
    : undefined;
  const missing = series.filter(({ has, canAdd }) => !has && canAdd);
  const stage = (curve: LightCurve) => view.setLightCurveDraft(sameLightCurve(curve, saved) ? undefined : curve);
  const remove = () => stage(Object.fromEntries(Object.entries(draft)
    .map(([id, points]) => {
      const at = selectedAt(points);
      return [id, points.filter(([time]) => time !== at)] as const;
    }).filter(([, points]) => points.length)));
  const { times, totalPoints } = cached;
  const index = times.findIndex((time) => time >= minute);
  const previous = times[(index < 0 ? times.length : index) - 1];
  const next = index < 0 ? undefined : times[times[index] === minute ? index + 1 : index];
  const playing = view.lightCurveDemo && totalPoints > 0;
  const last = times[times.length - 1];
  const curveEnd = last !== undefined && last > DAY ? MAX_MINUTE : DAY;
  const graphEnd = minute > DAY || last > DAY ? MAX_MINUTE : DAY;
  const cachedPolylines = hasPreview
    ? undefined
    : graphEnd === DAY
      ? (cached.polylinesDay ??= buildPolylines(cached.ordered, hasPowerBudget, DAY, cached.maximum))
      : (cached.polylinesTwoDay ??= buildPolylines(cached.ordered, hasPowerBudget, MAX_MINUTE, cached.maximum));
  const confirm = attrs?.saved_kind !== 'curve' || view.state(p.light_temporary_light)?.state === 'on'
    || view.state(p.light_acclimatization)?.state === 'on';
  return html`<section class="stack">
    ${graph(view, layout, series, minute, step, times, playing, !invalidTime, previous, next, hasPreview ? undefined : cached.maximum, cachedPolylines)}
    <p class="hint" id="curve-keyboard-help">${t.curveKeyboardHelp}</p>
    <div class="curve-selection">
      ${clockField(view, minute)}
      ${times.length ? html`<div class="actions">
        <button ?disabled=${previous === undefined} @click=${() => previous !== undefined && view.chooseCurveMinute(previous)}>${t.curvePrevious}</button>
        <button ?disabled=${next === undefined} @click=${() => next !== undefined && view.chooseCurveMinute(next)}>${t.curveNext}</button>
      </div>` : nothing}
    </div>
    <p class="hint" role=${playing ? 'status' : nothing}>${playing ? t.lightPreviewHelp : t.curveDraftHelp}</p>
    ${view.curveTimeDraft !== undefined ? html`<p class="field-error" id="curve-time-error" role="alert">${t.curveTimeHelp}</p>` : nothing}
    ${step === 30 ? html`<p class="hint">${t.curveTimeRounded}</p>` : nothing}
    ${step === 30 && times.length > 14 ? html`<p class="warn" role="alert">${t.curvePointLimit(times.length)}</p>` : nothing}
    ${powerPreview(view, power, `${t.estimatedPower} · ${clock(minute)}`)}
    ${!power?.over && overMinute !== undefined ? html`<p class="field-error" role="alert">${t.overPowerBudget} (${clock(overMinute)})</p>` : nothing}
    <div class="curve-sliders">
      ${series.map(({ id, name, level, at, has, canAdd }, channelIndex) => {
        const { trackMax, ceiling, overdrive, style } = powerSliderState(layout, keys, currentLevels, channelIndex, level);
        return html`<label class="curve-slider" data-channel=${name}>
        <span>${channelName(view, name)}</span>
        <input type="range" min="0" max=${trackMax} step="1"
          class=${hasPowerBudget ? 'power-slider' : nothing}
          data-available=${hasPowerBudget ? ceiling : nothing}
          ?data-overdrive=${overdrive}
          style=${live(style)} .value=${live(String(level))}
          aria-label=${channelName(view, name)} ?disabled=${saving || invalidTime || (!has && !canAdd)}
          @pointerdown=${() => { if (playing) view.chooseCurveMinute(minute); }}
          @keydown=${() => { if (playing) view.chooseCurveMinute(minute); }}
          @input=${(ev: Event) => {
            if (view.curveTimeDraft !== undefined) return;
            const input = ev.currentTarget as HTMLInputElement;
            const clamped = Math.min(input.valueAsNumber, ceiling);
            if (input.valueAsNumber !== clamped) input.value = String(clamped);
            view.previewCurveLevel(id, clamped);
          }}
          @change=${(ev: Event) => {
            if (view.curveTimeDraft !== undefined) return;
            const input = ev.currentTarget as HTMLInputElement;
            const clamped = Math.min(input.valueAsNumber, ceiling);
            if (input.valueAsNumber !== clamped) input.value = String(clamped);
            view.curvePreview.delete(id);
            const targetMinute = at ?? minute;
            stage(addLevel(draft, id, targetMinute, clamped));
          }}>
        <output .value=${live(`${level}%`)}></output>
      </label>`;
      })}
    </div>
    <div class="actions">
      <button ?disabled=${saving || invalidTime || playing || !missing.length} @click=${() => {
        if (view.curveTimeDraft === undefined) stage(missing.reduce((curve, { id, level }) => addLevel(curve, id, minute, level), draft));
      }}>${t.addCurvePoint}</button>
      <button ?disabled=${saving || invalidTime || playing || !series.some(({ has }) => has)} @click=${() => {
        if (view.curveTimeDraft === undefined) remove();
      }}>${t.removeCurvePoint}</button>
    </div>
    ${totalPoints ? html`<div class="actions">
      <button type="button" class=${playing ? 'opt sel' : nothing} aria-pressed=${playing}
        ?disabled=${saving}
        @click=${() => view.showLightCurveDemo(!playing, curveEnd)}>
        ${playing ? t.lightStopPreview : t.lightPreview}
      </button>
    </div>` : nothing}
    <footer class="draft-actions">
      ${attrs?.saved_kind === 'curve' ? view.command(t.lightResetAuto, apply, 'chihiros.reset_auto_curve', {}, {
        disabled: saving || view.state(p.light_temporary_light)?.state === 'on',
        confirm: t.lightResetAutoConfirm, destructive: true, schedule: true, feedbackKey: 'light_curve_reset',
        onSuccess: () => {
          view.showLightCurveDemo(false);
          view.setCurveTimeDraft(undefined);
          view.setLightCurveDraft(undefined);
        },
      }) : nothing}
      <div class="actions">
        ${dirty ? html`<button type="button" ?disabled=${saving}
          @click=${() => view.setLightCurveDraft(undefined)}>${t.discardDraft}</button>` : nothing}
        <button type="button" class="primary" ?disabled=${saving || invalidTime || !totalPoints || !!power?.over || overMinute !== undefined || !view.available(apply)}
          @click=${() => {
            if (playing) view.showLightCurveDemo(false);
            view.run(apply, 'chihiros.set_auto_curve', { curve: draft }, {
              confirm: confirm ? t.replaceConfirm : undefined,
              success: t.scheduleSaved,
              schedule: true,
              feedbackKey: 'light_curve',
              onSuccess: () => view.setLightCurveDraft(undefined),
            });
          }}>${view.actionState('light_curve') === 'pending' ? t.updating : t.applyCurve}</button>
      </div>
      ${view.feedback('light_curve')}
    </footer>
  </section>`;
}
