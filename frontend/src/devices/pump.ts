import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import type { DosingPoint, PumpLayout, SavedSchedule } from '../ha';
import {
  icon,
  isAdmin,
  minutes,
  num,
  type PumpMode,
  type PumpScheduleDraft,
  type PumpTimerRow,
  type PumpWindowRow,
  type View,
} from '../ui';
import './pump-calibration';
import { calculate, doseTimeline, nextDose, preview, type Plan } from './pump-plan';
import { clock, formatDays, weekdayGrid, withUnit } from './shared';

// My Chihiros 2.8.59 _ColorSelectWidget.getColors; the zero-based index is sent unchanged.
const CHANNEL_COLORS = ['#98ff98', '#ff007f', '#ddff00', '#ff7f50', '#e6e6fa', '#0000ff', '#89ffff', '#00ffff',
  '#ba55d3', '#ffa500', '#ffff00', '#00ff00', '#ffb6c1', '#ff0000', '#f5cffa'];
const LOW = 0.2;
const MAX_DOSE_ML = 999.9;
const MAX_TIMER_SLOTS = 4;
const MAX_FREE_WINDOWS = 2;
const MODES: readonly PumpMode[] = ['single', 'auto', 'timer', 'free'];
type Channel = PumpLayout['channels'][number];
type Point = SavedSchedule['points'][number];

function modeName(view: View, type: string): string {
  return view.t.doseModes[type as keyof typeof view.t.doseModes] ?? type;
}

function overviewScheduleSummary(view: View, saved: SavedSchedule, plan?: Plan): string {
  const { t } = view;
  const parts = [modeName(view, saved.type)];
  const days = formatDays(view, saved.frequency);
  if (days) parts.push(days);
  if (plan) parts.push(`${plan.estimated ? '≈ ' : ''}${t.perDay(view.fmt(plan.total, 2))}`);
  else if (saved.daily_ml !== null) parts.push(t.perDay(view.fmt(saved.daily_ml)));
  return parts.join(' · ');
}

function savedPlan(view: View, saved: SavedSchedule, legacy: boolean, editable: boolean): string {
  const { t } = view;
  const parts = [modeName(view, saved.type)];
  const days = formatDays(view, saved.frequency);
  if (days) parts.push(days);
  const plan = editable && calculate(view, saved, legacy);
  if (plan && typeof plan !== 'string') {
    parts.push(`${plan.estimated ? '≈ ' : ''}${t.perDay(view.fmt(plan.total, 2))}`);
  } else if (saved.daily_ml !== null) parts.push(t.perDay(view.fmt(saved.daily_ml)));
  for (const point of saved.points) {
    const start = point.start_hour * 60 + point.start_minute;
    if (saved.type === 'auto' && plan && typeof plan !== 'string') {
      parts.push(t.everyHour(view.fmt(plan.doses[0].ml, 2), point.start_minute));
    } else if (saved.type === 'free' && point.duration_minutes && point.number) {
      parts.push(point.number === 1 ? clock(start) : t.between(clock(start), clock(start + point.duration_minutes), point.number));
    } else {
      parts.push(saved.type === 'timer' ? `${clock(start)} · ${view.fmt(point.volume_ml)} mL` : clock(start));
    }
  }
  return parts.join(' · ');
}

function parseNumber(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : null;
}

const isTime = (value: string): boolean => /^\d{2}:\d{2}$/.test(value);
const isTenth = (value: number): boolean => Math.abs(value * 10 - Math.round(value * 10)) < 1e-6;

function pointAt(time: string) {
  const value = minutes(time);
  return { start_hour: Math.floor(value / 60), start_minute: value % 60 };
}

function draftFromSaved(expected: PumpScheduleDraft['expected']): PumpScheduleDraft {
  const saved = expected.schedule;
  const base: PumpScheduleDraft = {
    expected,
    type: 'single',
    frequency: 127,
    doseTime: '09:00',
    dailyMl: '1',
    hourlyMinute: '0',
    timer: [{ time: '08:00', ml: '0' }],
    windows: [{ start: '08:00', end: '12:00', count: '0' }],
  };
  if (!saved) return base;
  const type = MODES.includes(saved.type as PumpMode) ? saved.type as PumpMode : 'single';
  const frequency = saved.frequency && saved.frequency >= 1 && saved.frequency <= 127 ? saved.frequency : 127;
  const dailyMl = saved.daily_ml !== null ? String(saved.daily_ml) : base.dailyMl;
  if (type === 'single' && saved.points[0]) {
    const start = saved.points[0].start_hour * 60 + saved.points[0].start_minute;
    return { ...base, type, frequency, dailyMl, doseTime: clock(start) };
  }
  if (type === 'auto' && saved.points[0]) {
    return { ...base, type, frequency, dailyMl, hourlyMinute: String(saved.points[0].start_minute) };
  }
  if (type === 'timer' && saved.points.length) {
    const timer = saved.points.slice(0, MAX_TIMER_SLOTS).map((point) => ({
      time: clock(point.start_hour * 60 + point.start_minute),
      ml: String(point.volume_ml ?? 0),
    }));
    return { ...base, type, frequency, dailyMl, timer };
  }
  if (type === 'free' && saved.points.length) {
    const windows = saved.points.slice(0, MAX_FREE_WINDOWS).map((point) => {
      const start = point.start_hour * 60 + point.start_minute;
      return {
        start: clock(start),
        end: clock(Math.min(1439, start + (point.duration_minutes ?? 0))),
        count: String(point.number ?? 0),
      };
    });
    return { ...base, type, frequency, dailyMl, windows };
  }
  return { ...base, type, frequency, dailyMl };
}

function sameSchedule(a: SavedSchedule | null | undefined, b: SavedSchedule | null | undefined): boolean {
  if (!a || !b) return !a && !b;
  return a.type === b.type && a.frequency === b.frequency && a.daily_ml === b.daily_ml
    && a.points.length === b.points.length && a.points.every((point, index) => {
      const other = b.points[index];
      return point.start_hour === other.start_hour && point.start_minute === other.start_minute
        && point.volume_ml === other.volume_ml && point.duration_minutes === other.duration_minutes
        && point.number === other.number;
    });
}

function isDraftDirty(draft: PumpScheduleDraft): boolean {
  const base = draftFromSaved(draft.expected);
  if (draft.active !== undefined || draft.compensate !== undefined || draft.type !== base.type || draft.frequency !== base.frequency) return true;
  if (draft.type === 'single') return draft.doseTime !== base.doseTime || parseNumber(draft.dailyMl) !== parseNumber(base.dailyMl);
  if (draft.type === 'auto') {
    return parseNumber(draft.hourlyMinute) !== parseNumber(base.hourlyMinute) || parseNumber(draft.dailyMl) !== parseNumber(base.dailyMl);
  }
  if (draft.type === 'timer') {
    if (draft.timer.length !== base.timer.length) return true;
    return draft.timer.some((row, index) => row.time !== base.timer[index].time || parseNumber(row.ml) !== parseNumber(base.timer[index].ml));
  }
  if (parseNumber(draft.dailyMl) !== parseNumber(base.dailyMl) || draft.windows.length !== base.windows.length) return true;
  return draft.windows.some((row, index) => row.start !== base.windows[index].start
    || row.end !== base.windows[index].end
    || parseNumber(row.count) !== parseNumber(base.windows[index].count));
}

function evaluateDraft(draft: PumpScheduleDraft) {
  const points: Point[] = [];
  const payloadPoints: DosingPoint[] = [];
  let validFields = draft.frequency >= 1 && draft.frequency <= 127;
  let dailyMl = parseNumber(draft.dailyMl);
  let incomplete = false;

  if (draft.type !== 'timer') {
    if (dailyMl === null || dailyMl < 0 || dailyMl > MAX_DOSE_ML || !isTenth(dailyMl)) validFields = false;
  }

  if (draft.type === 'single') {
    if (!isTime(draft.doseTime) || dailyMl === null) validFields = false;
    else {
      points.push(pointAt(draft.doseTime));
      payloadPoints.push({ start: draft.doseTime, ml: dailyMl });
    }
  } else if (draft.type === 'auto') {
    const minute = parseNumber(draft.hourlyMinute);
    if (minute === null || !Number.isInteger(minute) || minute < 0 || minute > 59 || dailyMl === null) validFields = false;
    else {
      const ml = Math.floor(Math.round(dailyMl * 10) / 24) / 10;
      points.push({ start_hour: 0, start_minute: minute, volume_ml: ml });
      payloadPoints.push({ start: `00:${String(minute).padStart(2, '0')}`, ml });
    }
  } else if (draft.type === 'timer') {
    let sumTenths = 0;
    for (const row of draft.timer) {
      const ml = parseNumber(row.ml);
      if (!isTime(row.time) || ml === null || ml < 0 || ml > MAX_DOSE_ML || !isTenth(ml)) {
        validFields = false;
        continue;
      }
      const tenths = Math.round(ml * 10);
      const rounded = tenths / 10;
      if (tenths === 0) incomplete = true;
      points.push({ ...pointAt(row.time), volume_ml: rounded });
      if (tenths > 0) {
        sumTenths += tenths;
        payloadPoints.push({ start: row.time, ml: rounded });
      }
    }
    dailyMl = sumTenths / 10;
    payloadPoints.sort((a, b) => minutes(a.start) - minutes(b.start));
  } else {
    for (const row of draft.windows) {
      const count = parseNumber(row.count);
      if (!isTime(row.start) || !isTime(row.end) || count === null || !Number.isInteger(count) || count < 0 || count > 24) {
        validFields = false;
        continue;
      }
      if (count === 0) incomplete = true;
      points.push({ ...pointAt(row.start), duration_minutes: minutes(row.end) - minutes(row.start), number: count });
      if (count > 0) payloadPoints.push({ start: row.start, end: row.end, count });
    }
  }

  const schedule: SavedSchedule = { type: draft.type, frequency: draft.frequency, daily_ml: dailyMl, points };
  return { schedule, payloadPoints, dailyMl, validFields, incomplete };
}

function renderTimerRows(
  view: View,
  draft: PumpScheduleDraft,
  disabled: boolean,
  update: (patch: Partial<PumpScheduleDraft>) => void,
): TemplateResult {
  const { t } = view;
  const setRow = (index: number, patch: Partial<PumpTimerRow>) => {
    update({ timer: draft.timer.map((row, i) => (i === index ? { ...row, ...patch } : row)) });
  };
  return html`${draft.timer.map((row, index) => {
    const context = t.doseRow(index + 1);
    const ml = parseNumber(row.ml);
    const mlBad = ml === null || ml < 0 || ml > MAX_DOSE_ML || !isTenth(ml);
    return html`<div class="slot">
      <label>${t.time}<input type="time" aria-label=${`${context} · ${t.time}`} .value=${live(row.time)}
        ?disabled=${disabled} aria-invalid=${isTime(row.time) ? 'false' : 'true'}
        @input=${(ev: Event) => setRow(index, { time: (ev.currentTarget as HTMLInputElement).value })}></label>
      <label>${t.amount}<input type="number" min="0" max=${MAX_DOSE_ML} step="0.1"
        aria-label=${`${context} · ${t.amount}`} .value=${live(row.ml)}
        ?disabled=${disabled} aria-invalid=${mlBad ? 'true' : 'false'}
        @input=${(ev: Event) => setRow(index, { ml: (ev.currentTarget as HTMLInputElement).value })}></label>
      ${draft.timer.length > 1 ? html`<button type="button" class="icon" aria-label=${t.removeDose(index + 1)}
        ?disabled=${disabled} @click=${() => update({ timer: draft.timer.filter((_, i) => i !== index) })}>${icon('minus')}</button>` : nothing}
    </div>`;
  })}${draft.timer.length < MAX_TIMER_SLOTS ? html`<div class="actions"><button type="button" ?disabled=${disabled}
    @click=${() => update({ timer: [...draft.timer, { time: clock(Math.min(23, 8 + 4 * draft.timer.length) * 60), ml: '0' }] })}>${t.addDose}</button></div>` : nothing}`;
}

function renderWindowRows(
  view: View,
  draft: PumpScheduleDraft,
  disabled: boolean,
  update: (patch: Partial<PumpScheduleDraft>) => void,
): TemplateResult {
  const { t } = view;
  const setRow = (index: number, patch: Partial<PumpWindowRow>) => {
    update({ windows: draft.windows.map((row, i) => (i === index ? { ...row, ...patch } : row)) });
  };
  return html`${draft.windows.map((row, index) => {
    const context = t.windowRow(index + 1);
    const count = parseNumber(row.count);
    const countBad = count === null || !Number.isInteger(count) || count < 0 || count > 24;
    return html`<div class="dose-window">
      <label>${t.start}<input type="time" aria-label=${`${context} · ${t.start}`} .value=${live(row.start)}
        ?disabled=${disabled} aria-invalid=${isTime(row.start) ? 'false' : 'true'}
        @input=${(ev: Event) => setRow(index, { start: (ev.currentTarget as HTMLInputElement).value })}></label>
      <label>${t.end}<input type="time" aria-label=${`${context} · ${t.end}`} .value=${live(row.end)}
        ?disabled=${disabled} aria-invalid=${isTime(row.end) ? 'false' : 'true'}
        @input=${(ev: Event) => setRow(index, { end: (ev.currentTarget as HTMLInputElement).value })}></label>
      <label>${t.count}<input type="number" min="0" max="24" step="1"
        aria-label=${`${context} · ${t.count}`} .value=${live(row.count)}
        ?disabled=${disabled} aria-invalid=${countBad ? 'true' : 'false'}
        @input=${(ev: Event) => setRow(index, { count: (ev.currentTarget as HTMLInputElement).value })}></label>
      ${draft.windows.length > 1 ? html`<button type="button" class="icon" aria-label=${t.removeWindow(index + 1)}
        ?disabled=${disabled} @click=${() => update({ windows: draft.windows.filter((_, i) => i !== index) })}>${icon('minus')}</button>` : nothing}
    </div>`;
  })}${draft.windows.length < MAX_FREE_WINDOWS ? html`<div class="actions"><button type="button" ?disabled=${disabled}
    @click=${() => update({ windows: [...draft.windows, { start: '14:00', end: '20:00', count: '0' }] })}>${t.addWindow}</button></div>` : nothing}`;
}

function editor(view: View, ch: Channel, layout: PumpLayout): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const attrs = view.state(e.schedule)?.attributes;
  const saved = attrs?.saved_schedule;
  const compensate = typeof attrs?.compensate === 'boolean' ? attrs.compensate : null;
  const compensateKnown = compensate !== null;
  const localDraft = view.pumpScheduleDrafts.get(ch.channel);
  const active = typeof attrs?.active === 'boolean' ? attrs.active : null;
  const snapshot = { schedule: saved ?? null, active, compensate, interruption_count: attrs?.interruption_count ?? 0 };
  const draft = localDraft ?? draftFromSaved(snapshot);
  const selectedActive = active ?? draft.active;
  const dirty = Boolean(localDraft && isDraftDirty(localDraft));
  const available = view.available(e.schedule);
  const feedbackKey = `pump_schedule_${ch.channel}`;
  const pending = view.actionState(feedbackKey) === 'pending';
  const stale = available && !pending && (draft.expected.active !== active || !sameSchedule(draft.expected.schedule, saved)
    || draft.expected.compensate !== compensate || draft.expected.interruption_count !== snapshot.interruption_count);
  const disabled = pending || !available;
  const update = (patch: Partial<PumpScheduleDraft>) => view.setPumpScheduleDraft(ch.channel, { ...draft, ...patch });
  const dailyVal = parseNumber(draft.dailyMl);
  const dailyBad = dailyVal === null || dailyVal < 0 || dailyVal > MAX_DOSE_ML || !isTenth(dailyVal);
  const minuteVal = parseNumber(draft.hourlyMinute);
  const minuteBad = minuteVal === null || !Number.isInteger(minuteVal) || minuteVal < 0 || minuteVal > 59;
  const dailyField = () => html`<label>${t.dailyDose}<input type="number" min="0.1" max=${MAX_DOSE_ML} step="0.1"
    aria-label=${t.dailyDose} .value=${live(draft.dailyMl)} ?disabled=${disabled} aria-invalid=${dailyBad ? 'true' : 'false'}
    @input=${(ev: Event) => update({ dailyMl: (ev.currentTarget as HTMLInputElement).value })}></label>`;

  let fields: TemplateResult;
  if (draft.type === 'single') {
    fields = html`<fieldset><legend>${t.doseTiming}</legend>
      <label>${t.doseTime}<input type="time" aria-label=${t.doseTime} .value=${live(draft.doseTime)}
        ?disabled=${disabled} aria-invalid=${isTime(draft.doseTime) ? 'false' : 'true'}
        @input=${(ev: Event) => update({ doseTime: (ev.currentTarget as HTMLInputElement).value })}></label>
    </fieldset>
    <fieldset><legend>${t.doseDelivery}</legend>${dailyField()}</fieldset>`;
  } else if (draft.type === 'auto') {
    fields = html`<fieldset><legend>${t.doseTiming}</legend>
      <label>${t.hourlyMinute}<input type="number" min="0" max="59" step="1" aria-label=${t.hourlyMinute}
        .value=${live(draft.hourlyMinute)} ?disabled=${disabled} aria-invalid=${minuteBad ? 'true' : 'false'}
        @input=${(ev: Event) => update({ hourlyMinute: (ev.currentTarget as HTMLInputElement).value })}></label>
    </fieldset>
    <fieldset><legend>${t.doseDelivery}</legend>${dailyField()}</fieldset>`;
  } else if (draft.type === 'timer') {
    fields = html`<fieldset><legend>${t.doseTimingDelivery}</legend>${renderTimerRows(view, draft, disabled, update)}</fieldset>`;
  } else {
    fields = html`<fieldset><legend>${t.doseTiming}</legend>${renderWindowRows(view, draft, disabled, update)}</fieldset>
      <fieldset><legend>${t.doseDelivery}</legend>${dailyField()}</fieldset>`;
  }

  const { schedule, payloadPoints, dailyMl, validFields, incomplete } = evaluateDraft(draft);
  const channelIndex = layout.channels.indexOf(ch);
  const color = view.colors?.[channelIndex] || CHANNEL_COLORS[attrs?.last_sent_color ?? -1] || 'var(--primary-color)';
  const plan = validFields ? calculate(view, schedule, layout.legacy_pump) : null;
  const canSave = !disabled && !stale && selectedActive !== undefined && (compensateKnown || draft.compensate !== undefined)
    && validFields && plan !== null && typeof plan !== 'string' && payloadPoints.length > 0 && dailyMl !== null;
  const total = plan && typeof plan !== 'string' ? view.fmt(plan.total, 2) : '';
  const estimate = plan && typeof plan !== 'string' && plan.estimated ? '≈ ' : '';
  const delivered = total ? `${estimate}${t.perDay(total)}` : '';
  const summary = plan && typeof plan !== 'string' && plan.doses.length > 1
    && plan.doses.every(({ ml }) => ml === plan.doses[0].ml)
    ? `${delivered} · ${plan.doses.length} × ${view.fmt(plan.doses[0].ml, 3)} mL` : delivered;
  const save = () => {
    if (!canSave || dailyMl === null) return;
    // Keep even an unchanged resend available if an interrupted write clears the snapshot.
    view.setPumpScheduleDraft(ch.channel, draft);
    view.run(e.schedule, 'chihiros.set_dosing_schedule', {
      channel: ch.channel,
      mode: draft.type,
      points: payloadPoints,
      daily_ml: dailyMl,
      frequency: draft.frequency,
      active: selectedActive!,
      ...(draft.compensate === undefined ? {} : { compensate: draft.compensate }),
      expected: draft.expected,
    }, {
      schedule: true,
      feedbackKey,
      confirm: selectedActive ? `${view.value(e.liquid) || t.pump(ch.channel)} · ${estimate}${t.total(total)}\n\n${t.catchUpConfirm}` : undefined,
      success: selectedActive ? t.scheduleSaved : t.savedPaused,
      onSuccess: () => view.setPumpScheduleDraft(ch.channel, undefined),
    });
  };
  return html`<div><p class="hint">${t.scheduleHint}</p>
      ${selectedActive === false ? html`<p class="hint">${t.staysPaused}</p>` : nothing}</div>
    ${active === null ? html`<div><label>${t.activationChoice}
      <select aria-label=${t.activationChoice} ?data-placeholder=${draft.active === undefined} ?disabled=${disabled}
        @change=${(event: Event) => {
          const value = (event.currentTarget as HTMLSelectElement).value;
          update({ active: value === '' ? undefined : value === 'true' });
        }}>
        <option value="" .selected=${live(draft.active === undefined)}>${t.activationChoose}</option>
        <option value="true" .selected=${live(draft.active === true)}>${t.activationEnabled}</option>
        <option value="false" .selected=${live(draft.active === false)}>${t.activationPaused}</option>
      </select>
    </label></div>` : nothing}
    <div>
      <label>${t.type}
        <select ?disabled=${disabled} aria-describedby="dose-mode-help"
          @change=${(event: Event) => update({ type: (event.currentTarget as HTMLSelectElement).value as PumpMode })}>
          ${MODES.map((mode) => html`<option value=${mode} .selected=${live(draft.type === mode)}>${modeName(view, mode)}</option>`)}
        </select>
      </label>
      <p id="dose-mode-help" class="hint">${t.modeHelp[draft.type]}</p>
    </div>
    <fieldset ?disabled=${disabled}>
      <legend>${t.days}</legend>
      ${weekdayGrid(view, draft.frequency, (frequency) => update({ frequency }))}
    </fieldset>
    <div class=${draft.type === 'single' || draft.type === 'auto' ? 'grid2' : 'stack'}>${fields}</div>
    ${compensateKnown ? nothing : html`<div>
      <label>${t.interruptCompensation}
        <select aria-label=${t.interruptCompensation} aria-describedby="pump-compensation-help"
          ?data-placeholder=${draft.compensate === undefined} ?disabled=${disabled}
          @change=${(event: Event) => {
            const value = (event.currentTarget as HTMLSelectElement).value;
            update({ compensate: value === '' ? undefined : value === 'true' });
          }}>
          <option value="" .selected=${live(draft.compensate === undefined)}>${t.compensationChoose}</option>
          <option value="true" .selected=${live(draft.compensate === true)}>${t.compensationEnabled}</option>
          <option value="false" .selected=${live(draft.compensate === false)}>${t.compensationDisabled}</option>
        </select>
      </label>
      <p id="pump-compensation-help" class="hint">${t.interruptCompensationHint}</p>
    </div>`}
    ${!validFields ? html`<p class="field-error" role="alert">${t.fixFields}</p>`
      : typeof plan === 'string' ? html`<p class=${incomplete ? 'hint' : 'field-error'} role="status">${plan}</p>`
      : plan ? preview(view, schedule, plan, color) : nothing}
    ${plan && typeof plan !== 'string' && plan.estimated ? html`<p class="hint">${t.estimate}</p>` : nothing}
    ${plan && typeof plan !== 'string' && plan.rounded ? html`<p class="warn">${t.roundedDose(view.fmt(schedule.daily_ml))}</p>` : nothing}
    <footer class="draft-actions">
      ${summary ? html`<strong role="status">${summary}</strong>` : nothing}
      ${stale ? html`<p class="alert" role="alert">${t.pumpScheduleStale}</p>`
        : dirty ? html`<p class="hint" role="status">${t.draftPending}</p>` : nothing}
      <div class="actions">
        ${stale && attrs?.programming_uncertain === true ? html`<button type="button"
          @click=${() => update({
            expected: snapshot,
            active: undefined,
            compensate: undefined,
          })}>${t.pumpRecoverDraft}</button>` : nothing}
        <button type="button" ?disabled=${(!dirty && !stale) || pending}
          @click=${() => view.setPumpScheduleDraft(ch.channel, undefined)}>${t.discardDraft}</button>
        <button type="button" class="primary" ?disabled=${!canSave} @click=${save}>
          ${pending ? t.saving : saved && !dirty ? t.co2Resend : t.saveSchedule}</button>
      </div>
      ${view.feedback(feedbackKey)}
    </footer>`;
}

function settings(view: View, ch: Channel, layout: PumpLayout, schedule: boolean): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const liquid = view.value(e.liquid) || t.unnamed;
  const saved = view.state(e.schedule)?.attributes;
  const editable = saved?.schedule_editable !== false;
  const heading = `${liquid} · ${t.pump(ch.channel)}`;
  const summary = saved?.saved_schedule
    ? html`<p class="hint">${savedPlan(view, saved.saved_schedule, layout.legacy_pump, editable)}</p>`
    : nothing;
  const external = html`<p class="warn">${t.externalProgram}</p>`;
  const draft = view.pumpScheduleDrafts.get(ch.channel);
  if (schedule) return html`${view.settingsHead(heading, t.editLightSchedule)}
    ${editable || draft ? editor(view, ch, layout) : external}`;

  const size = num(view.value(e.container_size));
  const compensateKnown = saved?.compensate === true || saved?.compensate === false;
  const doseDelayTarget = layout.channels.find((channel) => view.available(channel.entities.schedule))?.entities.schedule
    ?? layout.channels[0]?.entities.schedule;
  const doseDelayOn = !!view.state(doseDelayTarget)?.attributes.dose_delay;
  const doseDelayPending = view.actionState('dose_delay') === 'pending';
  const admin = isAdmin(view);
  return html`${view.settingsHead(heading)}
    ${summary}
    ${editable && draft && isDraftDirty(draft) ? html`<p class="hint">${t.draftPending}</p>` : nothing}
    ${editable ? nothing : external}
    <section class="settings-section">
      <div><h3>${t.container}</h3><p class="hint">${t.immediateHint}</p></div>
      ${view.field(t.liquid, e.liquid, 'text')}
      <div class="grid2">${view.field(withUnit(view, t.containerSize, e.container_size), e.container_size, 'number')}
        ${view.field(withUnit(view, t.remaining, e.container_remaining), e.container_remaining, 'number')}</div>
      ${view.command(t.refilled, e.container_refilled, 'button.press', {}, {
        disabled: !size,
        confirm: t.refillConfirm(view.value(e.liquid) || t.pump(ch.channel)),
        success: t.refillDone,
      })}
      <div class="switchrow">
        <div class="grow"><strong>${t.volumeAlert}</strong><span>${t.volumeAlertHint}</span></div>
        ${view.switchButton(`${t.pump(ch.channel)} · ${t.volumeAlert}`, saved?.volume_alert !== false,
          !view.available(e.schedule) || view.actionState(`volume_alert_${ch.channel}`) === 'pending',
          () => view.run(e.schedule, 'chihiros.set_volume_alert',
            { channel: ch.channel, enabled: saved?.volume_alert === false },
            { feedbackKey: `volume_alert_${ch.channel}` }))}
      </div>
      ${view.feedback(`volume_alert_${ch.channel}`)}
    </section>
    <section class="settings-section">
      ${doseDelayTarget ? html`<div class="switchrow">
        <div class="grow"><strong>${t.doseDelay}</strong><span>${admin ? t.doseDelayHint : t.doseDelayAdminOnly}</span></div>
        ${view.switchButton(t.doseDelay, doseDelayOn, !admin || doseDelayPending || !view.available(doseDelayTarget),
          () => view.run(doseDelayTarget, 'chihiros.set_dose_delay', { enabled: !doseDelayOn },
            { success: doseDelayOn ? t.doseDelayDisabled : t.doseDelayEnabled, feedbackKey: 'dose_delay' }))}
      </div>
      ${view.feedback('dose_delay')}` : nothing}
      <div class="switchrow">
        <div class="grow">
          <strong>${t.interruptCompensation}</strong>
          <span>${t.interruptCompensationHint}${compensateKnown ? '' : ` ${t.interruptCompensationUnknown}`}</span>
        </div>
        ${view.switchButton(`${t.pump(ch.channel)} · ${t.interruptCompensation}`, saved?.compensate === true,
          !compensateKnown || typeof saved?.active !== 'boolean' || !view.available(e.schedule) || view.actionState(`compensate_${ch.channel}`) === 'pending',
          () => {
            const confirmLegacy = layout.legacy_pump && saved?.active === true;
            view.run(e.schedule, 'chihiros.set_channel_active', {
              channel: ch.channel, compensate: !saved?.compensate,
              ...(confirmLegacy ? { confirm_legacy_reprogram: true } : {}),
            }, { feedbackKey: `compensate_${ch.channel}`, confirm: confirmLegacy ? t.legacyReprogramConfirm : undefined });
          })}
      </div>
      ${view.feedback(`compensate_${ch.channel}`)}
    </section>
    <section class="settings-section">
      <h3>${t.manualDosing}</h3>
      <p class="hint">${t.manualHint}</p>
      ${view.field(t.manualDose, e.dose_volume, 'number')}
    </section>
    ${maintenance(view, ch, layout)}`;
}

function maintenance(view: View, ch: Channel, layout: PumpLayout) {
  const { t } = view;
  const e = ch.entities;
  const saved = view.state(e.schedule)?.attributes;
  const rawCalibration = view.value(e.last_calibration);
  const lastCalibration = rawCalibration ? view.formatDateTime(rawCalibration) : null;
  return html`
    <section class="settings-section" aria-labelledby="pump-maintenance">
      <div>
        <h3 id="pump-maintenance">${t.pumpMaintenance}</h3>
        <p class="hint">${lastCalibration ? t.lastCalibrated(lastCalibration) : t.neverCalibrated}</p>
      </div>
      ${layout.parts.dosing_pump_calibrate && layout.calibration_issue ? keyed(ch.channel, html`
        <chihiros-pump-calibration .hass=${view.hass} .labels=${t} .issue=${layout.calibration_issue}
          .button=${layout.parts.dosing_pump_calibrate} .channel=${ch.channel}
          .available=${view.available(layout.parts.dosing_pump_calibrate)}></chihiros-pump-calibration>`) : nothing}
      ${!layout.legacy_pump ? html`
        <div class="settings-section">
          <strong>${t.channelColor}</strong>
          <div class="channel-colors" role="group" aria-label=${t.channelColor}>
            ${CHANNEL_COLORS.map((hex, index) => html`<button type="button" class="opt"
              aria-label=${t.channelColorNames[index]} title=${t.channelColorNames[index]}
              aria-pressed=${saved?.last_sent_color === index} style=${`--swatch:${hex}`}
              ?disabled=${!view.available(e.schedule) || view.actionState(`color_${ch.channel}`) === 'pending'}
              @click=${() => view.run(e.schedule, 'chihiros.set_dosing_channel_color', { channel: ch.channel, color: index },
                { success: t.channelColorSaved, feedbackKey: `color_${ch.channel}` })}></button>`)}
          </div>
          <p class="hint">${t.channelColorHint}</p>
          ${view.feedback(`color_${ch.channel}`)}
        </div>
      ` : nothing}
      ${(() => {
        const lifetimeVal = num(view.value(e.total_dosed));
        const lifetimeUnit = view.unit(e.total_dosed);
        return lifetimeVal !== null && lifetimeUnit
          ? html`<p class="hint">${t.lifetimeDosed(`${view.fmt(lifetimeVal, lifetimeUnit === 'mL' ? 1 : 4)} ${lifetimeUnit}`)}</p>`
          : nothing;
      })()}
      <div class="grid2">
        <div>${view.command(t.resetChannel, e.schedule, 'chihiros.reset_dosing_channel', { channel: ch.channel }, {
          confirm: t.resetChannelConfirm(ch.channel), confirmLabel: t.resetChannel, destructive: true,
          success: t.resetChannelDone, feedbackKey: `reset_${ch.channel}`,
          onSuccess: () => view.setPumpScheduleDraft(ch.channel, undefined),
        })}</div>
        <div>${view.command(t.resetTotalDosed, e.dosed_today, 'chihiros.reset_total_dosed', { channel: ch.channel }, {
          confirm: t.resetTotalDosedConfirm(ch.channel), confirmLabel: t.resetTotalDosed, destructive: true,
          success: t.resetTotalDosedDone,
        })}</div>
      </div>
    </section>`;
}

function channelView(view: View, ch: Channel, index: number, legacy: boolean): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const size = num(view.value(e.container_size));
  const remaining = num(view.value(e.container_remaining));
  const remUnit = view.unit(e.container_remaining) || 'mL';
  const sizeUnit = view.unit(e.container_size) || 'mL';
  const pct = num(view.state(e.container_remaining)?.attributes.percent);
  const share = pct !== null ? Math.max(0, Math.min(1, pct / 100))
    : size && remaining !== null && remUnit === sizeUnit ? Math.max(0, Math.min(1, remaining / size)) : null;
  const days = num(view.value(e.days_left));
  const alertEnabled = view.state(e.schedule)?.attributes.volume_alert !== false;
  let level = remaining === null ? t.noSize : t.remainingSupply(`${view.fmt(remaining, 2)} ${remUnit}`);
  if (size !== null && remaining !== null) {
    level = remUnit === sizeUnit
      ? `${view.fmt(remaining, 2)} / ${view.fmt(size, 2)} ${remUnit}`
      : `${view.fmt(remaining, 2)} ${remUnit} / ${view.fmt(size, 2)} ${sizeUnit}`;
  }
  if (days !== null) level += ` · ${t.lasts(Math.round(days))}`;
  const scheduleAvailable = view.available(e.schedule);
  const schedule = scheduleAvailable ? view.value(e.schedule) : null;
  const on = schedule === 'on';
  const attributes = view.state(e.schedule)?.attributes;
  const written = attributes?.schedule_type;
  const uncertain = attributes?.programming_uncertain === true;
  const unknown = scheduleAvailable && schedule === null;
  const saved = attributes?.schedule_editable !== false ? attributes?.saved_schedule : undefined;
  const frequency = saved?.frequency ?? 0;
  const result = saved && frequency > 0 && frequency <= 127 ? calculate(view, saved, legacy) : undefined;
  const plan = typeof result === 'string' ? undefined : result;
  const next = on && plan && nextDose(view, frequency, plan);
  const low = alertEnabled && share !== null && share < LOW;
  const localDraft = view.pumpScheduleDrafts.get(ch.channel);
  const dirty = Boolean(localDraft && isDraftDirty(localDraft));
  const color = view.colors?.[index] || CHANNEL_COLORS[attributes?.last_sent_color ?? -1] || 'var(--primary-color)';
  const liquid = view.value(e.liquid);
  const name = liquid || t.pump(ch.channel);
  const status = on ? (next ? '' : t.scheduleOn)
    : schedule === 'off' ? t.off
    : unknown ? t.pumpScheduleUnknown
    : t.unavailable;
  const todayVal = num(view.value(e.dosed_today));
  const todayUnit = view.unit(e.dosed_today);
  const todayText = todayVal !== null && todayUnit
    ? (view.state(e.dosed_today)?.attributes.source === 'pump' ? t.channelDosedToday : t.channelEstimatedToday)(
      `${view.fmt(todayVal, todayUnit === 'mL' ? 1 : 4)} ${todayUnit}`,
    )
    : '';
  const infoId = `channel-info-${ch.channel}`;
  return html`<article class="pump-channel" style=${`--liquid:${color}`}><div class="row">
      <button class="channel-settings" data-settings-trigger=${ch.channel}
        aria-label=${t.settings(ch.channel)} title=${t.settings(ch.channel)} aria-describedby=${infoId}
        @click=${() => view.open(ch.channel)}>
        <span class="supply">
          <span class="reservoir" ?data-low=${low} aria-hidden="true">
            <span class="reservoir-fill" style=${`height:${(share ?? 0) * 100}%`}></span>
            <span class="reservoir-scale"></span>
          </span>
        </span>
        <span class="info" id=${infoId}>
          <span class="channel-title"><strong>${name}</strong>
            ${liquid ? html`<small>${t.pump(ch.channel)}</small>` : nothing}</span>
          <span>${level}</span>
          ${low ? html`<span class="warn">${t.lowVolume}</span>` : nothing}
          ${next ? html`<span class="next-event">${next}</span>` : nothing}
          ${saved ? html`<span class="pump-schedule-summary">${overviewScheduleSummary(view, saved, plan)}</span>` : nothing}
          ${status || todayText ? html`<span class="dose-status">
            ${status ? html`<span>${status}</span>` : nothing}
            ${todayText ? html`<span>${todayText}</span>` : nothing}
          </span>` : nothing}
        </span>
      </button>
      ${view.switchButton(t.switchLabel(ch.channel), on,
        schedule === null || (!written && !on) || view.actionState(e.schedule) === 'pending',
        () => view.toggle(e.schedule, on ? { confirm: t.deactivateClearConfirm } : undefined))}</div>
    ${view.feedback(e.schedule)}
    ${on && plan ? doseTimeline(view, frequency, plan) : nothing}
    ${schedule === 'off' && !written ? html`<p class="hint">${t.saveFirst}</p>` : nothing}
    ${unknown && (uncertain || !written) ? html`<p class="hint">${uncertain ? t.pumpScheduleUncertain : t.saveFirst}</p>` : nothing}
    ${dirty ? html`<p class="warn">${written ? t.unsavedDraft : t.draftPending}</p>` : nothing}
    <div class="actions">${view.doseButton(e.dose, e.dose_volume, name, ch.channel)}
      ${attributes?.schedule_editable !== false || localDraft ? html`<button data-settings-trigger=${`schedule-${ch.channel}`}
        aria-label=${`${t.editLightSchedule} · ${t.pump(ch.channel)}`}
        @click=${() => view.open(ch.channel, `schedule-${ch.channel}`)}>${t.editLightSchedule}</button>` : nothing}</div>
    ${view.feedback(e.dose)}</article>`;
}

export function renderPump(view: View, layout: PumpLayout, channel: number | null, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  const selected = channel === null ? undefined : layout.channels.find((ch) => ch.channel === channel);
  if (selected) return settings(view, selected, layout, page === 'schedule');
  const { t } = view;
  const channels = layout.channels;
  const available = channels.some((ch) => view.available(ch.entities.dose));
  return html`${view.head('', available)}
    ${available ? nothing : html`<p class="note">${t.unavailableNote}</p>`}
    ${repeat(channels, (ch) => ch.channel, (ch, index) => channelView(view, ch, index, layout.legacy_pump))}`;
}
