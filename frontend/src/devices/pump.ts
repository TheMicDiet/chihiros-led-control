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
  </fieldset>`;
}

function settings(view: View, ch: Channel, dayOptions: PumpLayout['day_options']): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const type = view.value(e.schedule_type);
  const liquid = view.value(e.liquid) || t.unnamed;
  let fields: TemplateResult | typeof nothing = nothing;
  if (type === 'single') {
    fields = html`<div class="grid2">${view.field(t.doseTime, e.dose_time, 'time')}${view.field(t.dailyDose, e.daily_dose, 'number', { step: 0.1 })}</div>`;
  } else if (type === 'auto') {
    fields = html`<div class="grid2">${view.field(t.dailyDose, e.daily_dose, 'number', { step: 0.1 })}${view.field(t.hourlyMinute, e.hourly_minute, 'number', { min: 0, max: 59 })}</div>`;
  } else if (type === 'timer') {
    const slots = [1, 2, 3, 4];
    const total = slots.reduce((sum, s) => sum + (num(view.value(e[`timer_${s}_ml`])) ?? 0), 0);
    fields = html`${slots.map((s) => html`<div class="slot"><b>${s}</b>${view.field(t.time, e[`timer_${s}_time`], 'time')}${view.field(t.amount, e[`timer_${s}_ml`], 'number', { step: 0.1, min: 0 })}</div>`)}
      <p class="hint">${t.unusedSlot} ${t.total(view.fmt(total))}</p>`;
  } else if (type === 'free') {
    fields = html`${view.field(t.dailyDose, e.daily_dose, 'number', { step: 0.1 })}
      ${[1, 2].map((w) => html`<div class="grid3">${view.field(t.start, e[`window_${w}_start`], 'time')}${view.field(t.end, e[`window_${w}_end`], 'time')}${view.field(t.count, e[`window_${w}_count`], 'number', { min: 0, max: 24 })}</div>`)}`;
  }
  const summary = fields === nothing ? '' : plan(view, e);
  return html`${view.settingsHead(`${liquid} · ${t.pump(ch.channel)}`, t.scheduleDraft)}
    <p class="hint">${t.scheduleHint}</p>
    <fieldset><legend>${t.type}</legend>${view.options(e.schedule_type, 'seg')}</fieldset>
    ${weekdays(view, e.days, dayOptions)}
    ${fields}
    ${summary ? html`<p class="hint">${summary}</p>` : nothing}
    ${view.pressButton(t.saveSchedule, e.schedule_save, e.schedule)}
    <section class="settings-section">
      <div><h3>${t.container}</h3><p class="hint">${t.immediateHint}</p></div>
      ${view.field(t.liquid, e.liquid, 'text')}
      <div class="grid2">${view.field(t.containerSize, e.container_size, 'number', { min: 0 })}
        ${view.field(t.remaining, e.container_remaining, 'number', { min: 0, step: 0.1 })}</div>
    </section>
    <section class="settings-section">
      <h3>${t.manualDosing}</h3>
      ${view.field(t.manualDose, e.dose_volume, 'number', { step: 0.1 })}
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
  const written = view.state(e.schedule)?.attributes.schedule_type;
  const chosen = view.value(e.schedule_type);
  const draft = chosen && chosen !== written ? t.draft(view.label(e.schedule_type, chosen)) : '';
  const ring = share === null ? '#e8ebef' : share < LOW ? '#dc6803' : view.colors?.[index] || COLORS[index % COLORS.length];
  const liquid = view.value(e.liquid);
  const name = liquid || t.pump(ch.channel);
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
      ${view.switchButton(t.switchLabel(ch.channel, on), on, !view.available(e.schedule), () => view.toggle(e.schedule))}</div>
    ${draft ? html`<p class="warn">${draft}</p>` : nothing}
    <div class="actions">${view.doseButton(e.dose, e.dose_volume, name)}
      <button ?disabled=${!view.available(e.container_refilled)}
        @click=${() => { if (window.confirm(t.refillConfirm(name))) view.press(e.container_refilled); }}>${t.refilled}</button>
      <button class="icon tune" aria-label=${t.settings(ch.channel)} title=${t.settings(ch.channel)}
        @click=${() => view.open(ch.channel)}>${icon('tune')}</button></div>
    ${view.feedback(e.dose)}</article>`;
}

export function renderPump(view: View, layout: PumpLayout, channel: number | null): TemplateResult {
  const selected = channel === null ? undefined : layout.channels.find((ch) => ch.channel === channel);
  if (selected) return settings(view, selected, layout.day_options);
  const { t } = view;
  const channels = layout.channels;
  const available = channels.some((ch) => view.available(ch.entities.dose));
  let today: number | null = 0;
  for (const ch of channels) {
    const dose = num(view.value(ch.entities.dosed_today));
    if (dose === null) {
      today = null;
      break;
    }
    today += dose;
  }
  const total = today === null ? t.waitingReadings : t.dosedToday(view.fmt(today));
  return html`${view.head(`${t.channels(channels.length)} · ${total}`, available)}
    ${available ? nothing : html`<p class="note">${t.unavailableNote}</p>`}
    ${repeat(channels, (ch) => ch.channel, (ch, index) => channelView(view, ch, index))}`;
}
