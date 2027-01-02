import { html, nothing, svg, type TemplateResult } from 'lit';
import { guard } from 'lit/directives/guard.js';
import type { LightLayout, LightLevels, LightPeriod } from '../ha';
import { curveStopCount, daylightGraph, levelAt, savedCurveGraph } from './light-curve';
import { draftPower, powerPreview, powerSliderState, type DraftPower } from './light-power';
import { icon, minutes, type View } from '../ui';
import { live } from 'lit/directives/live.js';
import { clock } from './shared';

const DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
const daysOf = (p: LightPeriod) => p.weekdays.includes('everyday') ? DAYS : p.weekdays;
const endOf = (p: LightPeriod) => p.end === '00:00' ? '23:59' : p.end;

export function channelName(view: View, key: string): string {
  return view.t.channelNames[key] ?? key;
}

function levelsFor(layout: LightLayout, period: LightPeriod): LightLevels {
  const level = period.brightness;
  return typeof level === 'number' ? { [layout.scene_channel!]: level } : level;
}

export function levelSummary(view: View, levels: LightLevels): string {
  return Object.entries(levels).map(([key, value]) => `${channelName(view, key)} ${view.fmt(value)}%`).join(' · ');
}

function daySummary(view: View, period: LightPeriod): string {
  const days = daysOf(period);
  if (days.length === 7) return view.t.lightDaily;
  const indices = DAYS.map((day, i) => days.includes(day) ? i : -1).filter((i) => i >= 0);
  const parts: string[] = [];
  for (let i = 0; i < indices.length; ) {
    let end = i;
    while (end + 1 < indices.length && indices[end + 1] === indices[end] + 1) end += 1;
    if (end - i >= 2) {
      parts.push(`${view.t.weekdays[indices[i]][0]}–${view.t.weekdays[indices[end]][0]}`);
    } else {
      for (let j = i; j <= end; j += 1) parts.push(view.t.weekdays[indices[j]][0]);
    }
    i = end + 1;
  }
  return parts.join(', ');
}

function preview(view: View, layout: LightLayout, period: LightPeriod) {
  const start = minutes(period.start);
  const end = minutes(endOf(period));
  const ramp = period.ramp_up_minutes;
  const levels = levelsFor(layout, period);
  const series = Object.entries(levels).map(([name, level]) => ({
    name,
    points: [[0, 0], [start, 0], [start + ramp, level], [end - ramp, level], [end, 0], [1440, 0]] as const,
  }));
  const description = `${daySummary(view, period)} · ${period.start}–${endOf(period)} · ${levelSummary(view, levels)}`;
  const nowLevels = Object.fromEntries(
    series.map(({ name, points }) => [name, levelAt(points, view.minuteOfDay)]),
  );
  return html`${daylightGraph(view, layout, series, description, levels, nowLevels)}
    ${ramp ? html`<p class="hint">${view.t.lightFades(period.start, clock(start + ramp), clock(end - ramp), endOf(period))}</p>` : nothing}`;
}

export function storedLight(view: View, layout: LightLayout, editor = false): TemplateResult {
  const { t } = view;
  const attrs = view.state(layout.parts.auto_mode)?.attributes;
  const history = view.state(layout.parts.last_schedule_sent)?.attributes;
  const kind = attrs?.saved_kind ?? (history?.operation === 'set_auto_curve' ? 'curve' : 'unknown');
  const periods = attrs?.saved_periods;
  if (kind !== 'scene' || !periods?.length) {
    const stopCount = curveStopCount(attrs?.saved_curve, attrs?.saved_point_count);
    if (kind === 'curve' && !editor && !view.compact) {
      const preview = savedCurveGraph(view, layout);
      if (preview !== nothing) {
        return html`<section class="light-plan">${preview}
          ${stopCount != null
            ? html`<p class="hint">${t.curvePointCount(view.fmt(stopCount, 0), stopCount)}</p>`
            : nothing}
        </section>`;
      }
    }
    if (kind === 'curve' && view.compact) {
      return html`<p class="note">${stopCount != null
        ? `${t.customLightCurve} · ${t.curvePointCount(view.fmt(stopCount, 0), stopCount)}`
        : t.lightCurve}</p>`;
    }
    const note = kind === 'curve' ? t.lightCurve
      : kind === 'cleared' ? history?.operation === 'reset_auto_curve' ? t.lightCurveCleared : t.lightCleared
      : kind === 'partial' ? t.lightPartial : t.lightUnknown;
    return html`<p class=${editor ? 'hint' : 'note'}>${note}${kind === 'curve' && stopCount != null
      ? ` ${t.curvePointCount(view.fmt(stopCount, 0), stopCount)}` : nothing}</p>`;
  }
  if (view.compact) {
    for (let offset = 0; offset <= 7; offset += 1) {
      const day = DAYS[(view.weekdayIndex + offset) % 7];
      const period = periods.find((p) => daysOf(p).includes(day)
        && (offset > 0 || minutes(endOf(p)) > view.minuteOfDay));
      if (period) return html`<p class="note">${daySummary(view, period)} · ${period.start}–${endOf(period)}</p>`;
    }
    return html`<p class="note">${t.lightUnknown}</p>`;
  }
  const today = DAYS[view.weekdayIndex];
  const todayPeriod = editor ? undefined : periods.find((p) => daysOf(p).includes(today));
  return html`<section class="light-plan">
    ${todayPeriod ? html`<div class="schedule-active"><strong>${daySummary(view, todayPeriod)} · ${todayPeriod.start}–${endOf(todayPeriod)}</strong>
      ${preview(view, layout, todayPeriod)}</div>` : nothing}
    ${periods.map((p) => {
      if (p === todayPeriod) return nothing;
      const hours = `${daySummary(view, p)} · ${p.start}–${endOf(p)}`;
      const levels = html`<p class="hint">${levelSummary(view, levelsFor(layout, p))}</p>`;
      return html`<details class="disclosure"><summary>${hours}</summary>${levels}</details>`;
    })}
  </section>`;
}

function integer(value: number, max: number): boolean {
  return Number.isInteger(value) && value >= 0 && value <= max;
}

// Keep invalid numeric input local until valid.
function complete(layout: LightLayout, p: LightPeriod): boolean {
  return !!p.start && !!p.end && integer(p.ramp_up_minutes, 255)
    && Object.entries(levelsFor(layout, p)).every(([key, level]) => integer(level, layout.channel_maxima?.[key] ?? 100));
}

function problem(view: View, layout: LightLayout, p: LightPeriod): string | undefined {
  if (!complete(layout, p)) return view.t.invalidLightField;
  if (!p.weekdays.length) return view.t.atLeastOneDay;
  const duration = minutes(endOf(p)) - minutes(p.start);
  if (duration <= 0 || p.start === p.end) return view.t.invalidLightTime;
  if (p.ramp_up_minutes * 2 > duration) return view.t.lightRampLimit(Math.floor(duration / 2));
  return undefined;
}

function baselinePeriods(view: View, layout: LightLayout): readonly LightPeriod[] {
  const saved = view.state(layout.parts.auto_mode)?.attributes.saved_periods;
  return saved?.length ? saved : [DEFAULT_PERIOD];
}

const DAY_BITS: Readonly<Record<string, number>> = {
  monday: 1, tuesday: 2, wednesday: 4, thursday: 8, friday: 16, saturday: 32, sunday: 64,
};

function dayMask(p: LightPeriod): number {
  let mask = 0;
  for (const day of p.weekdays) {
    if (day === 'everyday') return 127;
    mask |= DAY_BITS[day] ?? 0;
  }
  return mask;
}

function samePeriod(layout: LightLayout, a: LightPeriod, b: LightPeriod): boolean {
  if (a.start !== b.start || a.end !== b.end || a.ramp_up_minutes !== b.ramp_up_minutes) return false;
  if (dayMask(a) !== dayMask(b)) return false;
  const levelsA = levelsFor(layout, a);
  const levelsB = levelsFor(layout, b);
  return layout.scene_channels.every((key) => {
    const left = levelsA[key] ?? 0;
    const right = levelsB[key] ?? 0;
    return Number.isFinite(left) && Number.isFinite(right) && left === right;
  });
}

function sameLightPeriods(layout: LightLayout, a: readonly LightPeriod[], b: readonly LightPeriod[]): boolean {
  return a.length === b.length && a.every((period, i) => samePeriod(layout, period, b[i]));
}

function stage(view: View, layout: LightLayout, periods: readonly LightPeriod[], notice?: string) {
  const next = sameLightPeriods(layout, periods, baselinePeriods(view, layout)) ? undefined : periods;
  view.setLightSceneDraft(next, notice);
}

function moveDay(view: View, layout: LightLayout, periods: readonly LightPeriod[], index: number, day: string, name: string, owner: number) {
  const selected = owner === index;
  const { t } = view;
  const notice = owner >= 0 && !selected ? t.lightDayMoved(name, t.period(owner + 1), t.period(index + 1)) : undefined;
  stage(view, layout, periods.map((p, i) => {
    const current = daysOf(p);
    const days = DAYS.filter((d) => d === day ? i === index && !selected : current.includes(d));
    return { ...p, weekdays: days.length === 7 ? ['everyday'] : days };
  }), notice);
}

function periodEditor(view: View, layout: LightLayout, periods: readonly LightPeriod[], index: number,
  owners: readonly number[], power: DraftPower | undefined, error: string | undefined) {
  const { t } = view;
  const p = periods[index];
  const title = t.period(index + 1);
  const levels = levelsFor(layout, p);
  const change = (patch: Partial<LightPeriod>) => stage(view, layout, periods.map((item, i) => i === index ? { ...p, ...patch } : item));
  // Repair reused DOM after a row removal without overwriting an edit on unrelated renders.
  const timeField = (key: 'start' | 'end', label: string) => html`<label>${label}
    <input type="time" required aria-label=${`${title} · ${label}`}
      .value=${guard([periods.length, p[key]], () => live(p[key]))}
      @input=${(event: Event) => change({ [key]: (event.currentTarget as HTMLInputElement).value })}></label>`;
  const numberField = (label: string, value: number, max: number, update: (value: number) => void) =>
    html`<label><span>${label}</span>
    <input type="number" min="0" max=${max} step="1" required aria-label=${`${title} · ${label}`}
      aria-invalid=${!integer(value, max)}
      .value=${guard([periods.length, value], () => live(Number.isNaN(value) ? '' : String(value)))}
      @input=${(event: Event) => update((event.currentTarget as HTMLInputElement).valueAsNumber)}></label>`;
  const start = minutes(p.start);
  const end = minutes(endOf(p));
  const ramp = p.ramp_up_minutes;
  const fade = ramp || p.end === '00:00'
    ? html`<p class="hint">${ramp ? t.lightFades(p.start, clock(start + ramp), clock(end - ramp), endOf(p)) : `${p.start}–${endOf(p)}`}</p>`
    : nothing;
  const remove = periods.length > 1
    ? html`<button class="icon" aria-label=${t.removeLightPeriod(index + 1)} title=${t.removeLightPeriod(index + 1)}
        @click=${() => stage(view, layout, periods.filter((_, i) => i !== index))}>${icon('minus')}</button>`
    : nothing;
  const canDuplicate = layout.supports_weekdays && periods.length < 7 && periods.every((item) => item.weekdays.length);
  const duplicate = layout.supports_weekdays ? html`<button type="button" class="icon"
    aria-label=${`${t.duplicatePeriod} · ${title}`} title=${t.duplicatePeriod}
    ?disabled=${!canDuplicate} @click=${() => {
      const weekdays = DAYS.filter((day) => !periods.some((item) => daysOf(item).includes(day)));
      stage(view, layout, [...periods, { ...p, weekdays, brightness: typeof p.brightness === 'number' ? p.brightness : { ...p.brightness } }]);
    }}>${icon('copy')}</button>` : nothing;
  const duration = end - start;
  const validGraph = !!p.start && !!p.end && p.start !== p.end && duration > 0
    && integer(ramp, 255) && ramp * 2 <= duration
    && Object.entries(levels).every(([key, level]) => integer(level, layout.channel_maxima?.[key] ?? 100));
  const maxRamp = Math.min(255, Math.floor(duration / 2));
  const rampPosition = validGraph ? ramp / duration * 100 : 0;
  const channels = layout.scene_channels;
  const multi = channels.length > 1;
  const level = (key: string) => levels[key] ?? 0;
  const singleLevel = level(channels[0]);
  const maximum = Math.ceil(Math.max(100, ...channels.map((key) => Math.max(layout.channel_maxima?.[key] ?? 100, level(key)))) / 100) * 100;
  const handleY = multi ? 0 : 100 - singleLevel / maximum * 92;
  const points = (y: number) => `0,100 ${rampPosition},${y} ${100 - rampPosition},${y} 100,100`;
  const series = (key: string) => {
    const value = level(key);
    // Interleave coincident lines so the last channel doesn't hide the others.
    const shared = channels.filter((other) => level(other) === value);
    return svg`<g class="curve-series" data-channel=${key}>
      <polyline points=${points(100 - value / maximum * 100)}
        stroke-dasharray=${shared.length > 1 ? `8 ${8 * (shared.length - 1)}` : nothing}
        stroke-dashoffset=${shared.length > 1 ? -8 * shared.indexOf(key) : nothing} />
    </g>`;
  };
  const handle = (sunrise: boolean) => html`<input type="range" min="0" max=${maxRamp} step="1"
    class=${sunrise ? 'ramp-handle sunrise' : 'ramp-handle sunset'}
    style=${`width: calc(${maxRamp / duration * 100}% + 18px); top: ${handleY}%`}
    aria-label=${`${title} · ${sunrise ? t.sunriseEnd : t.sunsetStart}`}
    aria-valuetext=${`${clock(sunrise ? start + ramp : end - ramp)} · ${t.minutesShort(ramp)}`}
    .value=${String(ramp)}
    @input=${(event: Event) => change({ ramp_up_minutes: (event.currentTarget as HTMLInputElement).valueAsNumber })}>`;
  return html`<article>
    ${layout.supports_weekdays ? html`<div class="period-head"><strong id=${`light-period-${index}`}>${title} · ${t.days}</strong><div class="period-actions">${duplicate}${remove}</div></div>
      <div class="weekdays" role="group" aria-labelledby=${`light-period-${index}`}>
        ${t.weekdays.map(([short, name], i) => {
          const day = DAYS[i];
          const owner = owners[i];
          const elsewhere = owner >= 0 && owner !== index;
          const descriptionId = `light-day-owner-${index}-${i}`;
          return html`<button aria-label=${`${title} · ${name}`} aria-pressed=${owner === index}
            aria-describedby=${elsewhere ? descriptionId : nothing}
            @click=${() => moveDay(view, layout, periods, index, day, name, owner)}>${short}
            ${elsewhere ? html`<span class="day-owner" aria-hidden="true">${view.fmt(owner + 1, 0)}</span>
              <span id=${descriptionId} hidden>${t.lightDayOwner(t.period(owner + 1))}</span>` : nothing}</button>`;
        })}
      </div>` : html`<div class="period-head"><strong>${t.lightDaily}</strong>${remove}</div>`}
    <div class="grid3">${timeField('start', t.start)}${timeField('end', t.end)}
      ${numberField(t.ramp, p.ramp_up_minutes, 255, (ramp_up_minutes) => change({ ramp_up_minutes }))}</div>
    ${validGraph ? html`<div class="ramp-preview">
      <div class="ramp-preview-heading"><strong>${t.rampPreview}</strong>
        ${multi ? nothing : html`<span>${view.fmt(singleLevel, 0)}%</span>`}
      </div>
      <div class="ramp-graph" ?data-multi=${multi}>
        ${multi ? [maximum, maximum / 2, 0].map((tick) => html`<span class="ramp-tick" aria-hidden="true"
          style=${`top: ${100 - tick / maximum * 100}%`}>${view.fmt(tick, 0)}%</span>`) : nothing}
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          ${multi ? svg`
            <path class="ramp-grid" d="M0 0H100 M0 50H100 M0 100H100" />
            <path class="ramp-guides" d=${`M${rampPosition} 0V100 M${100 - rampPosition} 0V100`} />
            ${channels.map(series)}` : svg`
            <polygon points=${points(handleY)} />
            <polyline points=${points(handleY)} />`}
        </svg>
        ${handle(true)}${handle(false)}
      </div>
      <div class="ramp-times"><span>${p.start}</span><span>${endOf(p)}</span></div>
    </div>` : nothing}
    <div class="scene-levels">${(() => {
      const hasPowerBudget = Boolean(layout.power_profile);
      const currentLevels = channels.map((key) => level(key));
      return channels.map((key, channelIndex) => {
        const current = level(key);
        const name = channelName(view, key);
        const max = layout.channel_maxima?.[key] ?? 100;
        const sliderValue = Number.isFinite(current) ? Math.max(0, Math.min(max, Math.round(current))) : 0;
        const { trackMax, ceiling, overdrive, style } = powerSliderState(
          layout,
          channels,
          currentLevels,
          channelIndex,
          sliderValue,
        );
        const updateChannel = (value: number) => {
          const brightness = Object.fromEntries(channels.map((k) => [k, k === key ? value : level(k)]));
          change({ brightness });
        };
        return html`<div class="scene-level-row" data-channel=${multi ? key : nothing}>
          <span class="scene-level-label">${name}</span>
          <input type="range" min="0" max=${trackMax} step="1"
            class=${hasPowerBudget ? 'power-slider' : nothing}
            data-available=${hasPowerBudget ? ceiling : nothing}
            ?data-overdrive=${overdrive}
            style=${style} .value=${live(String(sliderValue))}
            aria-label=${`${title} · ${t.brightness(name)}`}
            @input=${(event: Event) => {
              const input = event.currentTarget as HTMLInputElement;
              const clamped = Math.min(input.valueAsNumber, ceiling);
              if (input.valueAsNumber !== clamped) input.value = String(clamped);
              if (clamped === sliderValue) return;
              updateChannel(clamped);
            }}>
          <input type="number" min="0" max=${trackMax} step="1" required
            aria-label=${`${title} · ${name} (%)`}
            aria-invalid=${!integer(current, trackMax)}
            .value=${guard([periods.length, current], () => live(Number.isNaN(current) ? '' : String(current)))}
            @input=${(event: Event) => updateChannel((event.currentTarget as HTMLInputElement).valueAsNumber)}>
        </div>`;
      });
    })()}</div>
    ${powerPreview(view, power, t.estimatedPeakPower)}
    ${error ? html`<p class="field-error" role="alert">${error}</p>` : fade}
  </article>`;
}

export function sceneDraftDirty(view: View, layout: LightLayout): boolean {
  if (view.lightSceneDraft === undefined) return false;
  return !sameLightPeriods(layout, view.lightSceneDraft, baselinePeriods(view, layout));
}

const DEFAULT_PERIOD: LightPeriod = {
  start: '09:00', end: '17:00', ramp_up_minutes: 0, weekdays: ['everyday'], brightness: 100,
};

export function lightEditor(view: View, layout: LightLayout) {
  const { t } = view;
  const apply = layout.parts.auto_mode;
  if (!layout.scene_supported) return html`<p class="hint">${t.sceneUnsupported}</p>`;
  const attrs = view.state(apply)?.attributes;
  const saved = attrs?.saved_periods;
  const periods = view.lightSceneDraft ?? baselinePeriods(view, layout);
  const dirty = sceneDraftDirty(view, layout);
  if (!apply) return html`<p class="hint">${t.unavailable}</p>`;
  const add = () => {
    const weekdays = DAYS.filter((day) => !periods.some((p) => daysOf(p).includes(day)));
    stage(view, layout, [...periods, { ...periods[periods.length - 1], weekdays }]);
  };
  const power = periods.map((p) => draftPower(view, layout, levelsFor(layout, p)));
  const problems = periods.map((p) => problem(view, layout, p));
  const invalid = periods.some((_, index) => power[index]?.over || problems[index]);
  const owners = layout.supports_weekdays ? DAYS.map((day) => periods.findIndex((p) => daysOf(p).includes(day))) : [];
  const needsConfirm = attrs?.saved_kind === 'curve'
    || view.state(layout.parts.light_temporary_light)?.state === 'on'
    || view.state(layout.parts.light_acclimatization)?.state === 'on';
  const pending = view.actionState('light_schedule') === 'pending';
  return html`<section class="settings-section"><div><h3>${t.scheduleDraft}</h3>
    <p class="hint">${layout.supports_weekdays ? t.lightDays : t.lightDailyOnly}</p>
    ${layout.supports_weekdays ? html`<p class="hint day-notice" role="status">${view.lightDayNotice}</p>` : nothing}</div>
    ${periods.map((period, i) => {
      const editor = periodEditor(view, layout, periods, i, owners, power[i], problems[i]);
      if (i === 0 || !saved?.[i]) return editor;
      const error = problems[i] ?? (power[i]?.over ? t.overPowerBudget : undefined);
      return html`<details class="disclosure">
        <summary>${t.period(i + 1)} · ${daySummary(view, period)} · ${period.start}–${endOf(period)}
          ${error ? html`<span class="field-error">${error}</span>` : nothing}
        </summary>
        ${editor}
      </details>`;
    })}
    ${layout.supports_weekdays && periods.length < 7 ? html`<div class="actions"><button
      ?disabled=${periods.some((p) => !p.weekdays.length)} @click=${add}>${t.addLightPeriod}</button></div>` : nothing}
    <footer class="draft-actions">
      <div class="actions">
        ${dirty ? html`<button type="button" ?disabled=${pending}
          @click=${() => view.setLightSceneDraft(undefined)}>${t.discardDraft}</button>` : nothing}
        <button type="button" class="primary" ?disabled=${invalid || pending || !view.available(apply)}
          @click=${() => view.run(apply, 'chihiros.set_schedule', { periods }, {
            confirm: needsConfirm ? t.replaceConfirm : undefined,
            success: t.scheduleSaved,
            schedule: true,
            feedbackKey: 'light_schedule',
            onSuccess: () => view.setLightSceneDraft(undefined),
          })}>${pending ? t.updating : t.applyLightSchedule}</button>
      </div>
      ${view.feedback('light_schedule')}
    </footer>
  </section>`;
}
