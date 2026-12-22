import { html, nothing, type TemplateResult } from 'lit';
import { guard } from 'lit/directives/guard.js';
import type { LightLayout, LightLevels, LightPeriod } from '../ha';
import { savedCurveGraph } from './light-curve';
import { icon, minutes, type View } from '../ui';
import { live } from 'lit/directives/live.js';
import { clock } from './shared';

const DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
const daysOf = (p: LightPeriod) => p.weekdays.includes('everyday') ? DAYS : p.weekdays;
const endOf = (p: LightPeriod) => p.end === '00:00' ? '23:59' : p.end;

function channelName(view: View, key: string): string {
  const { colors, warmWhite } = view.t;
  const names: Record<string, string> = { red: colors.R, green: colors.G, blue: colors.B, white: colors.W, warm: warmWhite };
  return names[key] ?? key;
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

function preview(view: View, period: LightPeriod) {
  const start = minutes(period.start);
  const end = minutes(endOf(period));
  const ramp = period.ramp_up_minutes;
  const text = ramp ? view.t.lightFades(period.start, clock(start + ramp), clock(end - ramp), endOf(period))
    : `${period.start}–${endOf(period)}`;
  const pieces = [
    { start, end: start + ramp, opacity: 0.45 },
    { start: start + ramp, end: end - ramp },
    { start: end - ramp, end, opacity: 0.45 },
  ].filter((piece) => piece.end > piece.start);
  return html`<div>${ramp || period.end === '00:00' ? html`<p class="hint">${text}</p>` : nothing}
    ${view.timeline(pieces.map((piece, i) => ({ ...piece, title: i === 0 ? text : undefined })), '#eab308')}</div>`;
}

export function storedLight(view: View, layout: LightLayout, compact = false): TemplateResult {
  const { t } = view;
  const attrs = view.state(layout.parts.light_schedule_apply)?.attributes;
  const curve = view.state(layout.parts.light_curve_apply)?.attributes;
  const history = view.state(layout.parts.last_schedule_sent)?.attributes;
  const kind = attrs?.saved_kind ?? curve?.saved_kind ?? (history?.operation === 'set_auto_curve' ? 'curve' : 'unknown');
  const periods = attrs?.saved_periods;
  if (kind !== 'scene' || !periods?.length) {
    if (kind === 'curve' && !compact) {
      const preview = savedCurveGraph(view, layout);
      if (preview !== nothing) {
        return html`<section class="light-plan">${preview}
          ${curve?.saved_point_count != null
            ? html`<p class="hint">${t.curvePointCount(view.fmt(curve.saved_point_count, 0), curve.saved_point_count)}</p>`
            : nothing}
        </section>`;
      }
    }
    const note = kind === 'curve' ? t.lightCurve : kind === 'cleared' ? t.lightCleared
      : kind === 'partial' ? t.lightPartial : t.lightUnknown;
    return html`<p class="note">${note}${kind === 'curve' && curve?.saved_point_count != null
      ? ` ${t.curvePointCount(view.fmt(curve.saved_point_count, 0), curve.saved_point_count)}` : nothing}</p>`;
  }
  const today = compact ? undefined : DAYS[view.weekdayIndex];
  const todayPeriod = today && periods.find((p) => daysOf(p).includes(today));
  return html`<section class="light-plan">
    ${periods.map((p) => html`<div><strong>${daySummary(view, p)} · ${p.start}–${endOf(p)}</strong>
      <p class="hint">${levelSummary(view, levelsFor(layout, p))}</p>
      ${p === todayPeriod ? preview(view, p) : nothing}</div>`)}
  </section>`;
}

function integer(value: number, max: number): boolean {
  return Number.isInteger(value) && value >= 0 && value <= max;
}

// Keep invalid numeric input local. HA can persist intermediate times and day assignments.
function complete(p: LightPeriod): boolean {
  return !!p.start && !!p.end && integer(p.ramp_up_minutes, 255) && (typeof p.brightness === 'number'
    ? integer(p.brightness, 100) : Object.values(p.brightness).every((level) => integer(level, 100)));
}

function problem(view: View, p: LightPeriod): string | undefined {
  if (!complete(p)) return view.t.invalidLightField;
  if (!p.weekdays.length) return view.t.atLeastOneDay;
  const duration = minutes(endOf(p)) - minutes(p.start);
  if (duration <= 0 || p.start === p.end) return view.t.invalidLightTime;
  if (p.ramp_up_minutes * 2 > duration) return view.t.lightRampLimit(Math.floor(duration / 2));
  return undefined;
}

function stage(view: View, periods: readonly LightPeriod[], notice?: string) {
  view.stageLight(periods, periods.every(complete), notice);
}

function moveDay(view: View, periods: readonly LightPeriod[], index: number, day: string, name: string, owner: number) {
  const selected = owner === index;
  const { t } = view;
  const notice = owner >= 0 && !selected ? t.lightDayMoved(name, t.period(owner + 1), t.period(index + 1)) : undefined;
  stage(view, periods.map((p, i) => {
    const current = daysOf(p);
    const days = DAYS.filter((d) => d === day ? i === index && !selected : current.includes(d));
    return { ...p, weekdays: days.length === 7 ? ['everyday'] : days };
  }), notice);
}

function periodEditor(view: View, layout: LightLayout, periods: readonly LightPeriod[], index: number, owners: readonly number[]) {
  const { t } = view;
  const p = periods[index];
  const title = t.period(index + 1);
  const levels = levelsFor(layout, p);
  const error = problem(view, p);
  const change = (patch: Partial<LightPeriod>) => stage(view, periods.map((item, i) => i === index ? { ...p, ...patch } : item));
  // Repair reused DOM after a row removal without overwriting an edit on unrelated renders.
  const timeField = (key: 'start' | 'end', label: string) => html`<label>${label}
    <input type="time" required aria-label=${`${title} · ${label}`}
      .value=${guard([periods.length, p[key]], () => live(p[key]))}
      @change=${(event: Event) => change({ [key]: (event.currentTarget as HTMLInputElement).value })}></label>`;
  const numberField = (label: string, value: number, max: number, update: (value: number) => void) => html`<label>${label}
    <input type="number" min="0" max=${max} step="1" required aria-label=${`${title} · ${label}`}
      aria-invalid=${!integer(value, max)}
      .value=${guard([periods.length, value], () => live(Number.isNaN(value) ? '' : String(value)))}
      @change=${(event: Event) => update((event.currentTarget as HTMLInputElement).valueAsNumber)}></label>`;
  const start = minutes(p.start);
  const end = minutes(endOf(p));
  const ramp = p.ramp_up_minutes;
  const fade = ramp || p.end === '00:00'
    ? html`<p class="hint">${ramp ? t.lightFades(p.start, clock(start + ramp), clock(end - ramp), endOf(p)) : `${p.start}–${endOf(p)}`}</p>`
    : nothing;
  const remove = periods.length > 1
    ? html`<button class="icon" aria-label=${t.removeLightPeriod(index + 1)} title=${t.removeLightPeriod(index + 1)}
        @click=${() => stage(view, periods.filter((_, i) => i !== index))}>${icon('minus')}</button>`
    : nothing;
  return html`<article>
    ${layout.supports_weekdays ? html`<div class="period-head"><strong id=${`light-period-${index}`}>${title} · ${t.days}</strong>${remove}</div>
      <div class="weekdays" role="group" aria-labelledby=${`light-period-${index}`}>
        ${t.weekdays.map(([short, name], i) => {
          const day = DAYS[i];
          const owner = owners[i];
          const elsewhere = owner >= 0 && owner !== index;
          return html`<button aria-label=${`${title} · ${name}`} aria-pressed=${owner === index}
            aria-description=${elsewhere ? t.lightDayOwner(t.period(owner + 1)) : nothing}
            @click=${() => moveDay(view, periods, index, day, name, owner)}>${short}
            ${elsewhere ? html`<span class="day-owner" aria-hidden="true">${view.fmt(owner + 1, 0)}</span>` : nothing}</button>`;
        })}
      </div>` : html`<div class="period-head"><strong>${t.lightDaily}</strong>${remove}</div>`}
    <div class="grid3">${timeField('start', t.start)}${timeField('end', t.end)}
      ${numberField(t.ramp, p.ramp_up_minutes, 255, (ramp_up_minutes) => change({ ramp_up_minutes }))}</div>
    <div class="scene-levels">${layout.scene_channels.map((key) =>
      numberField(`${channelName(view, key)} (%)`, levels[key] ?? 0, 100, (value) => {
        const brightness = Object.fromEntries(layout.scene_channels.map((k) => [k, k === key ? value : levels[k] ?? 0]));
        change({ brightness });
      }))}</div>
    ${error ? html`<p class="field-error" role="alert">${error}</p>` : fade}
  </article>`;
}

export function sceneDraftDirty(view: View, layout: LightLayout): boolean {
  const attrs = view.state(layout.parts.light_schedule_apply)?.attributes;
  // Local edits, including a queued revert, remain unsaved until the write succeeds.
  return !!view.lightEdit || !!attrs?.schedule_dirty;
}

export function lightEditor(view: View, layout: LightLayout) {
  const { t } = view;
  const apply = layout.parts.light_schedule_apply;
  if (!layout.scene_supported) return html`<p class="hint">${t.sceneUnsupported}</p>`;
  const attrs = view.state(apply)?.attributes;
  const periods = view.lightEdit?.periods ?? attrs?.draft_periods;
  const saved = attrs?.draft_baseline_periods;
  const dirty = sceneDraftDirty(view, layout);
  if (!apply || !periods?.length) return html`<p class="hint">${t.unavailable}</p>`;
  const add = () => {
    const weekdays = DAYS.filter((day) => !periods.some((p) => daysOf(p).includes(day)));
    stage(view, [...periods, { ...periods[periods.length - 1], weekdays }]);
  };
  const invalid = periods.some((p) => problem(view, p));
  const owners = layout.supports_weekdays ? DAYS.map((day) => periods.findIndex((p) => daysOf(p).includes(day))) : [];
  const needsConfirm = attrs?.saved_kind === 'curve'
    || view.state(layout.parts.light_temporary_light)?.state === 'on'
    || view.state(layout.parts.light_acclimatization)?.state === 'on';
  return html`<section class="settings-section"><div><h3>${t.scheduleDraft}</h3>
    <p class="hint">${layout.supports_weekdays ? t.lightDays : t.lightDailyOnly}</p>
    ${layout.supports_weekdays ? html`<p class="hint day-notice" role="status">${view.lightDayNotice}</p>` : nothing}</div>
    ${periods.map((_, i) => periodEditor(view, layout, periods, i, owners))}
    ${layout.supports_weekdays && periods.length < 7 ? html`<div class="actions"><button
      ?disabled=${periods.some((p) => !p.weekdays.length)} @click=${add}>${t.addLightPeriod}</button></div>` : nothing}
    ${dirty ? html`<p class="warn">${t.lightDraftChanged}</p>` : nothing}
    ${dirty && saved?.length ? html`<div class="actions"><button @click=${() => {
      void view.confirm(t.discardLightDraft, t.useSavedLight, true).then((ok) => {
        if (ok) stage(view, saved);
      });
    }}>${t.useSavedLight}</button></div>` : dirty ? html`<div class="actions"><button @click=${() => {
      void view.confirm(t.discardUnsavedLightDraft, t.discardDraft, true).then((ok) => {
        if (ok) stage(view, [{ start: '00:00', end: '00:00', ramp_up_minutes: 0, weekdays: ['everyday'], brightness: 100 }]);
      });
    }}>${t.discardDraft}</button></div>` : nothing}
    ${view.lightEdit?.error ? html`<p class="warn" role="alert">${view.lightEdit.error}</p>
      <div class="actions"><button @click=${() => stage(view, periods)}>${t.retryDraft}</button></div>` : nothing}
    ${view.command(t.applyLightSchedule, apply, 'chihiros.set_schedule', { periods }, {
      disabled: invalid || !!view.lightEdit?.pending || !!view.lightEdit?.error, primary: true,
      confirm: needsConfirm ? t.replaceConfirm : undefined, success: t.scheduleSaved, schedule: true,
    })}
  </section>`;
}
