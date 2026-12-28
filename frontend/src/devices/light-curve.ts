import { html, nothing, svg } from 'lit';
import { live } from 'lit/directives/live.js';
import type { LightCurve, LightLayout } from '../ha';
import type { View } from '../ui';
import { draftPower, powerPreview } from './light-power';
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
  for (const [at, level] of points) {
    const current = at % DAY;
    if (current === time) return level;
    const before = current < time ? current : current - DAY;
    const after = before + DAY;
    if (before > start) { start = before; low = level; }
    if (after < end) { end = after; high = level; }
  }
  // Match Python's nearest-even rounding at half levels.
  const value = (low * (end - time) + high * (time - start)) / (end - start);
  return value % 2 === 0.5 ? Math.floor(value) : Math.round(value);
}

// Interpolate the draft for the editor only, not the data sent to the lamp.
function levelAt(points: Points, minute: number): number {
  const next = points.findIndex(([time]) => time >= minute);
  if (next < 0) return 0;
  const [end, target] = points[next];
  if (end === minute) return target;
  if (next === 0) return 0;
  const [start, level] = points[next - 1];
  return Math.round(level + (target - level) * (minute - start) / (end - start));
}

function renderCurveGrid(end: number, minute: number, maximum: number) {
  const x = (time: number) => LEFT + (RIGHT - LEFT) * time / end;
  const y = (level: number) => BOTTOM - (BOTTOM - TOP) * level / maximum;
  const ticks = Array.from({ length: 5 }, (_, i) => end * i / 4);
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

function graph(view: View, layout: LightLayout, series: readonly { name: string; points: Points }[], minute: number, step: number) {
  const end = minute > DAY || series.some(({ points }) => points.some(([time]) => time > DAY)) ? MAX_MINUTE : DAY;
  const { x, y, grid } = renderCurveGrid(end, minute, curveMaximum(layout, series));
  const readPointer = (ev: PointerEvent) => {
    const plot = ev.currentTarget as SVGSVGElement;
    if (ev.type === 'pointerdown') {
      if (ev.button !== 0 || !ev.isPrimary) return;
      plot.setPointerCapture(ev.pointerId);
      const marker = (ev.target as Element).getAttribute('data-minute');
      if (marker !== null) {
        view.chooseCurveMinute(Number(marker));
        return;
      }
    } else if (!plot.hasPointerCapture(ev.pointerId)) return;
    const box = plot.getBoundingClientRect();
    const proportion = ((ev.clientX - box.left) * WIDTH / box.width - LEFT) / (RIGHT - LEFT);
    view.chooseCurveMinute(Math.max(0, Math.min(end, Math.round(proportion * end / step) * step)));
  };
  const allTimes = [...new Set(series.flatMap(({ points }) => points.map(([time]) => time)))].sort((a, b) => a - b);
  const onKeyDown = (ev: KeyboardEvent) => {
    let next: number | undefined;
    if (ev.key === 'ArrowLeft') next = Math.max(0, minute - step);
    else if (ev.key === 'ArrowRight') next = Math.min(end, minute + step);
    else if (ev.key === 'Home') next = allTimes[0] ?? 0;
    else if (ev.key === 'End') next = allTimes[allTimes.length - 1] ?? end;
    else if (ev.key === 'PageUp') next = allTimes.find((time) => time > minute);
    else if (ev.key === 'PageDown') next = [...allTimes].reverse().find((time) => time < minute);
    if (next === undefined) return;
    ev.preventDefault();
    view.chooseCurveMinute(next);
  };
  return html`<svg class="curve-chart" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="img" tabindex="0"
    aria-label=${`${view.t.curveGraph} · ${clock(minute)} · ${allTimes.length}`}
    @pointerdown=${readPointer} @pointermove=${readPointer} @keydown=${onKeyDown}>
    ${grid}
    ${series.map(({ name, points }) => svg`<g class="curve-series" data-channel=${name}>
      <polyline points=${points.map(([time, level]) => `${x(time)},${y(level)}`).join(' ')} />
      ${points.map(([time, level]) => svg`<circle data-minute=${time} cx=${x(time)} cy=${y(level)} r=${time === minute ? 5 : 3} />`)}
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
      @input=${(ev: Event) => {
        const value = (ev.currentTarget as HTMLInputElement).value;
        if (CURVE_TIME_PATTERN.test(value)) {
          const [hour, min] = value.split(':').map(Number);
          view.chooseCurveMinute(hour * 60 + min);
        } else if (invalid) {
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

export function savedCurveGraph(view: View, layout: LightLayout) {
  const saved = view.state(layout.parts.auto_mode)?.attributes.saved_curve;
  const channels = layout.curve_channels;
  if (!saved || !channels) return nothing;
  const series = Object.entries(channels)
    .sort((a, b) => a[1] - b[1])
    .map(([name, id]) => ({ name, points: [...(saved[id] ?? [])].sort(([a], [b]) => a - b) }))
    .filter(({ points }) => points.length > 0);
  if (!series.length) return nothing;
  const end = series.some(({ points }) => points.some(([time]) => time > DAY)) ? MAX_MINUTE : DAY;
  const { x, y, grid } = renderCurveGrid(end, view.minuteOfDay, curveMaximum(layout, series));
  return html`<svg class="curve-chart" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="img"
    aria-label=${view.t.lightCurve}>
    ${grid}
    ${series.map(({ name, points }) => svg`<g class="curve-series" data-channel=${name}>
      <polyline points=${points.map(([time, level]) => `${x(time)},${y(level)}`).join(' ')} />
      ${points.map(([time, level]) => svg`<circle cx=${x(time)} cy=${y(level)} r="3" />`)}
    </g>`)}
  </svg>`;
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
  const dirty = view.lightCurveDraft !== undefined;
  const saving = view.actionState('light_curve') === 'pending';
  const step = layout.curve_time_step ?? 1;
  const minute = view.curveMinute;
  const series = Object.entries(channels).sort((a, b) => a[1] - b[1]).map(([name, id]) => {
    const points = [...(draft[id] ?? [])].sort(([a], [b]) => a - b);
    const has = points.some(([time]) => time === minute);
    const level = view.curvePreview.get(id) ?? (layout.power_profile ? dailyLevel(points, minute) : levelAt(points, minute));
    return { id, name, points, has, canAdd: points.length < MAX_POINTS, level };
  });
  const power = layout.power_profile && view.curveTimeDraft === undefined
    ? draftPower(view, layout, Object.fromEntries(series.map(({ name, level }) => [name, level])))
    : undefined;
  const missing = series.filter(({ has, canAdd }) => !has && canAdd);
  const stage = (curve: LightCurve) => view.setLightCurveDraft(curve);
  const remove = () => stage(Object.fromEntries(Object.entries(draft)
    .map(([id, points]) => [id, points.filter(([time]) => time !== minute)] as const).filter(([, points]) => points.length)));
  const pointCount = new Set(series.flatMap(({ points }) => points.map(([time]) => time))).size;
  const totalPoints = series.reduce((sum, item) => sum + item.points.length, 0);
  const confirm = attrs?.saved_kind !== 'curve' || view.state(p.light_temporary_light)?.state === 'on'
    || view.state(p.light_acclimatization)?.state === 'on';
  return html`<section class="stack">
    ${graph(view, layout, series, minute, step)}
    <div class="curve-selection">
      ${clockField(view, minute)}
      <p class="hint">${t.curveDraftHelp}</p>
    </div>
    ${view.curveTimeDraft !== undefined ? html`<p class="field-error" id="curve-time-error" role="alert">${t.curveTimeHelp}</p>` : nothing}
    ${step === 30 ? html`<p class="hint">${t.curveTimeRounded}</p>` : nothing}
    ${step === 30 && pointCount > 14 ? html`<p class="warn" role="alert">${t.curvePointLimit(pointCount)}</p>` : nothing}
    ${powerPreview(view, power, `${t.estimatedPower} · ${clock(minute)}`)}
    <div class="curve-sliders">
      ${series.map(({ id, name, level, has, canAdd }) => html`<label class="curve-slider" data-channel=${name}>
        <span>${channelName(view, name)}</span>
        <input type="range" min="0" max=${layout.channel_maxima?.[name] ?? 100} step="1" style=${live(`--level:${level / (layout.channel_maxima?.[name] ?? 100) * 100}%`)} .value=${live(String(level))}
          aria-label=${channelName(view, name)} ?disabled=${saving || (!has && !canAdd)}
          @input=${(ev: Event) => {
            const input = ev.currentTarget as HTMLInputElement;
            view.previewCurveLevel(id, input.valueAsNumber);
          }}
          @change=${(ev: Event) => {
            const level = (ev.currentTarget as HTMLInputElement).valueAsNumber;
            view.curvePreview.delete(id);
            stage(addLevel(draft, id, minute, level));
          }}>
        <output .value=${live(`${level}%`)}></output>
      </label>`)}
    </div>
    <div class="actions">
      <button ?disabled=${saving || !missing.length} @click=${() => {
        stage(missing.reduce((curve, { id, level }) => addLevel(curve, id, minute, level), draft));
      }}>${t.addCurvePoint}</button>
      <button ?disabled=${saving || !series.some(({ has }) => has)} @click=${remove}>${t.removeCurvePoint}</button>
    </div>
    ${dirty ? html`<p class="warn">${t.lightDraftChanged}</p>` : nothing}
    ${dirty ? html`<div class="actions"><button ?disabled=${saving} @click=${() => {
      const msg = saved ? t.discardCurveDraft : t.discardUnsavedCurveDraft;
      const label = saved ? t.restoreCurve : t.discardDraft;
      void view.confirm(msg, label, true).then((ok) => {
        if (ok) view.setLightCurveDraft(undefined);
      });
    }}>${saved ? t.restoreCurve : t.discardDraft}</button></div>` : nothing}
    ${view.command(t.applyCurve, apply, 'chihiros.set_auto_curve', { curve: draft }, {
      disabled: saving || !totalPoints || !!power?.over, primary: true,
      confirm: confirm ? t.replaceConfirm : undefined, success: t.scheduleSaved, schedule: true,
      feedbackKey: 'light_curve',
      onSuccess: () => view.setLightCurveDraft(undefined),
    })}
  </section>`;
}
