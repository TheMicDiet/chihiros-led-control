import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { EntityId, PumpLayout } from '../ha';
import { hhmm, icon, num, type View } from '../ui';

const COLORS = ['#0d9488', '#7c3aed', '#2563eb', '#db2777', '#ca8a04', '#ea580c', '#0891b2', '#65a30d'];
const LOW = 0.2;
const RING = 2 * Math.PI * 26;
type Channel = PumpLayout['channels'][number];

function plan(view: View, e: Channel['entities']): string {
  const { t } = view;
  const type = view.value(e.schedule_type);
  const parts = [view.label(e.schedule_type, type), view.label(e.days, view.value(e.days)).toLowerCase()];
  const daily = num(view.value(e.daily_dose));
  if (type === 'single') parts.push(hhmm(view.value(e.dose_time)), `${view.fmt(daily)} mL`);
  if (type === 'auto' && daily !== null) {
    parts.push(t.perDay(view.fmt(daily)), t.everyHour(view.fmt(daily / 24, 2), view.value(e.hourly_minute) ?? '–'));
  }
  if (type === 'timer') {
    for (let slot = 1; slot <= 4; slot++) {
      const ml = num(view.value(e[`timer_${slot}_ml`]));
      if (ml) parts.push(`${hhmm(view.value(e[`timer_${slot}_time`]))} ${view.fmt(ml)} mL`);
    }
  }
  if (type === 'free') {
    for (const w of [1, 2]) {
      const count = num(view.value(e[`window_${w}_count`]));
      if (count) parts.push(t.between(hhmm(view.value(e[`window_${w}_start`])), hhmm(view.value(e[`window_${w}_end`])), count));
    }
    parts.push(t.perDay(view.fmt(daily)));
  }
  return parts.filter(Boolean).join(' · ');
}

function savedPlan(view: View, e: Channel['entities']): string {
  const saved = view.state(e.schedule)?.attributes.saved_schedule;
  if (!saved) return '';
  const time = (minutes: number) => [Math.floor(minutes / 60), minutes % 60].map((n) => String(n).padStart(2, '0')).join(':');
  const parts = [view.label(e.schedule_type, saved.type)];
  if (saved.days) parts.push(view.label(e.days, saved.days));
  if (saved.daily_ml !== null) parts.push(view.t.perDay(view.fmt(saved.daily_ml)));
  for (const point of saved.points) {
    const start = point.start_hour * 60 + point.start_minute;
    if (saved.type === 'auto' && saved.daily_ml !== null) {
      parts.push(view.t.everyHour(view.fmt(saved.daily_ml / 24, 2), point.start_minute));
    } else if (saved.type === 'free' && point.duration_minutes && point.number) {
      parts.push(view.t.between(time(start), time(start + point.duration_minutes), point.number));
    } else {
      parts.push(saved.type === 'timer' ? `${time(start)} · ${view.fmt(point.volume_ml)} mL` : time(start));
    }
  }
  return parts.join(' · ');
}

function weekdays(view: View, id: EntityId, options: PumpLayout['day_options']): TemplateResult {
  const { t } = view;
  const selected = options?.indexOf(view.value(id)) ?? -1;
  const disabled = selected <= 0 || !view.available(id);
  return html`<fieldset>
    <legend>${t.days}</legend>
    <div class="weekdays">${t.weekdays.map(([label, name], index) => {
      const bit = 1 << index;
      return html`<button type="button" aria-label=${name}
        aria-pressed=${selected > 0 && (selected & bit) !== 0}
        aria-disabled=${selected === bit} ?disabled=${disabled}
        @click=${() => {
          // A second click can arrive before Home Assistant acknowledges the first.
          const current = options?.indexOf(view.value(id)) ?? -1;
          const next = current > 0 ? options?.[current ^ bit] : null;
          if (next) view.selectOption(id, next);
        }}>${label}</button>`;
    })}</div>
    ${selected > 0 ? html`<p class="hint">${t.atLeastOneDay}</p>` : nothing}
    ${view.feedback(id)}
  </fieldset>`;
}

function settings(view: View, ch: Channel, layout: PumpLayout): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const type = view.value(e.schedule_type);
  const liquid = view.value(e.liquid) || t.unnamed;
  const depends: EntityId[] = [e.schedule_type, e.days];
  const saved = view.state(e.schedule)?.attributes;
  if (type !== 'timer') depends.push(e.daily_dose);
  let fields: TemplateResult | typeof nothing = nothing;
  if (type === 'single') {
    depends.push(e.dose_time);
    fields = html`<div class="grid2">${view.field(t.doseTime, e.dose_time, 'time')}${view.field(t.dailyDose, e.daily_dose, 'number')}</div>`;
  } else if (type === 'auto') {
    depends.push(e.hourly_minute);
    fields = html`<div class="grid2">${view.field(t.dailyDose, e.daily_dose, 'number')}${view.field(t.hourlyMinute, e.hourly_minute, 'number')}</div>`;
  } else if (type === 'timer') {
    const slots = [1, 2, 3, 4];
    const total = slots.reduce((sum, s) => sum + (num(view.value(e[`timer_${s}_ml`])) ?? 0), 0);
    for (const s of slots) depends.push(e[`timer_${s}_time`], e[`timer_${s}_ml`]);
    fields = html`${slots.map((s) => html`<div class="slot"><b>${s}</b>
      ${view.field(t.time, e[`timer_${s}_time`], 'time', { context: t.period(s) })}
      ${view.field(t.amount, e[`timer_${s}_ml`], 'number', { context: t.period(s) })}</div>`)}
      <p class="hint">${t.unusedSlot} ${t.total(view.fmt(total))}</p>`;
  } else if (type === 'free') {
    for (const w of [1, 2]) depends.push(e[`window_${w}_start`], e[`window_${w}_end`], e[`window_${w}_count`]);
    fields = html`${view.field(t.dailyDose, e.daily_dose, 'number')}
      ${[1, 2].map((w) => html`<div class="grid3">
        ${view.field(t.start, e[`window_${w}_start`], 'time', { context: t.period(w) })}
        ${view.field(t.end, e[`window_${w}_end`], 'time', { context: t.period(w) })}
        ${view.field(t.count, e[`window_${w}_count`], 'number', { context: t.period(w) })}</div>`)}`;
  }
  const summary = fields === nothing ? '' : plan(view, e);
  return html`${view.settingsHead(`${liquid} · ${t.pump(ch.channel)}`, t.scheduleDraft)}
    ${saved?.saved_schedule ? html`<p class="hint"><strong>${t.savedProgram}</strong> · ${savedPlan(view, e)}</p>` : nothing}
    ${saved?.schedule_editable === false ? html`<p class="warn">${t.externalProgram}</p>` : html`
      <p class="hint">${t.scheduleHint} ${view.value(e.schedule) === 'off' ? t.staysPaused : ''}</p>
      <fieldset><legend>${t.type}</legend>${view.options(e.schedule_type, 'seg')}</fieldset>
      ${weekdays(view, e.days, layout.day_options)}
      ${fields}
      <p class="hint">${t.doseLimits} ${type === 'free' ? t.windowLimits : type === 'auto' ? t.hourlyLimit : ''}</p>
      ${summary ? html`<p class="hint">${summary}</p>` : nothing}
      ${view.pressButton(t.saveSchedule, e.schedule_save, e.schedule, { depends,
        disabled: !type || depends.some((id) => !view.available(id)) })}`}
    <section class="settings-section">
      <div><h3>${t.container}</h3><p class="hint">${t.immediateHint}</p></div>
      ${view.field(t.liquid, e.liquid, 'text')}
      <div class="grid2">${view.field(t.containerSize, e.container_size, 'number')}
        ${view.field(t.remaining, e.container_remaining, 'number')}</div>
    </section>
    <section class="settings-section">
      <h3>${t.manualDosing}</h3>
      <p class="hint">${t.manualHint}</p>
      ${view.field(t.manualDose, e.dose_volume, 'number')}
      ${layout.parts.dosing_pump_calibrate ? view.command(t.calibrate, layout.parts.dosing_pump_calibrate,
        'button.press', {}, { confirm: t.calibrateConfirm, success: t.calibrateNext }) : nothing}
    </section>`;
}

function channelView(view: View, ch: Channel, index: number): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const size = num(view.value(e.container_size));
  const remaining = num(view.value(e.container_remaining));
  const share = size && remaining !== null ? Math.max(0, Math.min(1, remaining / size)) : null;
  const days = num(view.value(e.days_left));
  let level = t.noSize;
  if (share !== null) {
    const lasts = days === null ? '' : ` · ${(share < LOW ? t.lastsLow : t.lasts)(Math.round(days))}`;
    level = `${view.fmt(remaining, 0)} / ${view.fmt(size, 0)} mL${lasts}`;
  }
  const schedule = view.value(e.schedule);
  const on = schedule === 'on';
  const attributes = view.state(e.schedule)?.attributes;
  const written = attributes?.schedule_type;
  const draft = attributes?.schedule_dirty;
  const ring = share === null ? '#e8ebef' : share < LOW ? '#dc6803' : view.colors?.[index] || COLORS[index % COLORS.length];
  const liquid = view.state(e.liquid)?.state;
  const name = !liquid || liquid === 'unknown' || liquid === 'unavailable' ? t.pump(ch.channel) : liquid;
  const status = on ? [t.scheduleOn, written && view.label(e.schedule_type, written)].filter(Boolean).join(' · ')
    : schedule === 'off' ? t.off : t.unavailable;
  return html`<article><div class="row"><div class="ring">
      <svg viewBox="0 0 64 64" role="img" aria-label=${level}>
        <circle cx="32" cy="32" r="26" class="track"></circle>
        <circle cx="32" cy="32" r="26" class="fill" stroke=${ring}
          stroke-dasharray=${`${(RING * (share ?? 0)).toFixed(1)} ${RING.toFixed(1)}`} transform="rotate(-90 32 32)"></circle>
      </svg><span>${share === null ? '–' : `${Math.round(share * 100)}%`}</span></div>
      <div class="info"><div><strong>${name}</strong>${liquid ? html`<small>${t.pump(ch.channel)}</small>` : nothing}</div>
        <span>${level}</span><span>${status}</span></div>
      ${view.switchButton(t.switchLabel(ch.channel), on, schedule === null || (!written && !on),
        () => view.toggle(e.schedule))}</div>
    ${view.feedback(e.schedule)}
    ${schedule === 'off' && !written ? html`<p class="hint">${t.saveFirst}</p>` : nothing}
    ${draft && written ? html`<p class="warn">${t.unsavedDraft}</p>` : nothing}
    <div class="actions">${view.doseButton(e.dose, e.dose_volume, name, ch.channel)}
      <button ?disabled=${!size || !view.available(e.container_refilled)} aria-label=${`${t.refilled} · ${t.pump(ch.channel)} · ${name}`}
        @click=${() => view.run(e.container_refilled, 'button.press', {}, { confirm: t.refillConfirm(name), success: t.refillDone })}>${t.refilled}</button>
      <button class="icon tune" aria-label=${t.settings(ch.channel)} title=${t.settings(ch.channel)}
        @click=${() => view.open(ch.channel)}>${icon('tune')}</button></div>
    ${view.feedback(e.dose)}${view.feedback(e.container_refilled)}</article>`;
}

export function renderPump(view: View, layout: PumpLayout, channel: number | null): TemplateResult {
  const selected = channel === null ? undefined : layout.channels.find((ch) => ch.channel === channel);
  if (selected) return settings(view, selected, layout);
  const { t } = view;
  const channels = layout.channels;
  const available = channels.some((ch) => view.available(ch.entities.dose));
  // HA can convert volume sensors independently of the pump's mL controls.
  const totals = new Map<string, number>();
  let estimated = false;
  for (const ch of channels) {
    const id = ch.entities.dosed_today;
    const dose = num(view.value(id));
    const unit = view.unit(id);
    if (dose === null || !unit) {
      totals.clear();
      break;
    }
    totals.set(unit, (totals.get(unit) ?? 0) + dose);
    if (view.state(id)?.attributes.source !== 'pump') estimated = true;
  }
  const amount = Array.from(totals, ([unit, value]) => `${view.fmt(value, unit === 'mL' ? 1 : 4)} ${unit}`).join(' + ');
  const total = !amount ? t.waitingReadings : estimated ? t.estimatedToday(amount) : t.dosedToday(amount);
  return html`${view.head(`${t.channels(channels.length)} · ${total}`, available)}
    ${available ? nothing : html`<p class="note">${t.unavailableNote}</p>`}
    ${repeat(channels, (ch) => ch.channel, (ch, index) => channelView(view, ch, index))}`;
}
