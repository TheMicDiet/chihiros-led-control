import { html, nothing, svg, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import type { EntityId, PumpEntities, PumpLayout, SavedSchedule } from '../ha';
import { hhmm, icon, minutes, num, type View } from '../ui';
import { calculate, clock, preview } from './pump-plan';

const COLORS = ['#0d9488', '#7c3aed', '#2563eb', '#db2777', '#ca8a04', '#ea580c', '#0891b2', '#65a30d'];
// My Chihiros 2.8.59 _ColorSelectWidget.getColors; the zero-based index is sent unchanged.
const CHANNEL_COLORS = ['#98ff98', '#ff007f', '#ddff00', '#ff7f50', '#e6e6fa', '#0000ff', '#89ffff', '#00ffff',
  '#ba55d3', '#ffa500', '#ffff00', '#00ff00', '#ffb6c1', '#ff0000', '#f5cffa'];
const LOW = 0.2;
const RING = 2 * Math.PI * 26;
type Channel = PumpLayout['channels'][number];

function modeName(view: View, type: string): string {
  return view.t.doseModes[type as keyof typeof view.t.doseModes] ?? type;
}

function savedPlan(view: View, saved: SavedSchedule, e: PumpEntities, legacy: boolean, editable: boolean): string {
  const { t } = view;
  const parts = [modeName(view, saved.type)];
  if (saved.days) parts.push(view.label(e.days, saved.days));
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

type Point = SavedSchedule['points'][number];

function at(time: string | null) {
  const value = minutes(hhmm(time));
  return { start_hour: Math.floor(value / 60), start_minute: value % 60 };
}

function rows(view: View, e: PumpEntities, windows: boolean, depends: EntityId[], points: Point[]) {
  const { t } = view;
  const slots = (windows ? [1, 2] : [1, 2, 3, 4]).map((n) => {
    const amount = windows ? e[`window_${n}_count`] : e[`timer_${n}_ml`];
    const start = windows ? e[`window_${n}_start`] : e[`timer_${n}_time`];
    const end = windows ? e[`window_${n}_end`] : undefined;
    const ids = windows ? [amount, start, end] : [amount, start];
    depends.push(...ids);
    const value = num(view.value(amount));
    const visible = value !== 0 || view.blocked(ids) || (amount && view.openRows.has(amount));
    return { n, amount, start, end, value, visible };
  });
  const active = slots.filter((slot) => slot.visible);
  if (!active.length) active.push(slots[0]);
  const next = slots.find((slot) => !active.includes(slot))?.amount;
  for (const { start, end, value } of active) {
    const time = view.value(start);
    const point = at(time);
    points.push(windows ? { ...point, duration_minutes: minutes(hhmm(view.value(end))) - minutes(hhmm(time)), number: value ?? 0 }
      : { ...point, volume_ml: value ?? 0 });
  }
  const fields = repeat(active, (slot) => slot.n, ({ amount, start, end }, i) => {
    const context = windows ? t.windowRow(i + 1) : t.doseRow(i + 1);
    return html`<div class=${windows ? 'dose-window' : 'slot'}
      @focusin=${() => { if (amount && !view.openRows.has(amount)) view.setRow(amount, true); }}>
      ${view.field(windows ? t.start : t.time, start, 'time', { context })}
      ${windows ? view.field(t.end, end, 'time', { context }) : nothing}
      ${view.field(windows ? t.count : t.amount, amount, 'number', { context })}
      ${active.length > 1 ? html`<button class="icon" aria-label=${windows ? t.removeWindow(i + 1) : t.removeDose(i + 1)}
        ?disabled=${!view.available(amount)} @click=${() => amount && view.setRow(amount, false, [start, end])}>${icon('minus')}</button>` : nothing}
    </div>`;
  });
  return html`${fields}${next ? html`<div class="actions"><button ?disabled=${!view.available(next)}
    @click=${() => {
      for (const slot of active) if (slot.amount) view.setRow(slot.amount, true);
      view.setRow(next, true);
    }}>${windows ? t.addWindow : t.addDose}</button></div>` : nothing}`;
}

function editor(view: View, e: PumpEntities, layout: PumpLayout): TemplateResult {
  const { t } = view;
  const type = view.value(e.schedule_type);
  const depends: EntityId[] = [e.schedule_type, e.days];
  const points: Point[] = [];
  if (type !== 'timer') depends.push(e.daily_dose);
  const daily = () => view.field(t.dailyDose, e.daily_dose, 'number');
  let fields: TemplateResult | typeof nothing = nothing;
  if (type === 'single') {
    depends.push(e.dose_time);
    points.push(at(view.value(e.dose_time)));
    fields = html`<div class="grid2">${view.field(t.doseTime, e.dose_time, 'time')}${daily()}</div>`;
  } else if (type === 'auto') {
    depends.push(e.hourly_minute);
    points.push({ start_hour: 0, start_minute: Number(view.value(e.hourly_minute)) });
    fields = html`<div class="grid2">${daily()}${view.field(t.hourlyMinute, e.hourly_minute, 'number')}</div>`;
  } else if (type === 'timer' || type === 'free') {
    fields = html`${type === 'free' ? daily() : nothing}${rows(view, e, type === 'free', depends, points)}`;
  }
  const schedule = { type: type ?? '', points, days: view.value(e.days), daily_ml: num(view.value(e.daily_dose)) };
  const missing = fields === nothing || depends.some((id) => view.value(id) === null);
  const plan = !missing && !view.blocked(depends) ? calculate(view, schedule, layout.legacy_pump) : null;
  const incomplete = points.some((point) => point.volume_ml === 0 || point.number === 0);
  return html`<h3>${t.scheduleDraft}</h3>
    <p class="hint">${t.scheduleHint} ${view.value(e.schedule) === 'off' ? t.staysPaused : ''}</p>
    <fieldset><legend>${t.type}</legend>${view.options(e.schedule_type, 'seg', t.doseModes)}
      <p class="hint">${t.modeHelp[type as keyof typeof t.modeHelp]}</p>
    </fieldset>
    ${weekdays(view, e.days, layout.day_options)}
    ${fields}
    ${typeof plan === 'string' ? html`<p class=${incomplete ? 'hint' : 'field-error'} role="status">${plan}</p>` :
      plan ? preview(view, schedule, plan) : nothing}
    ${view.pressButton(t.saveSchedule, e.schedule_save, e.schedule, {
      depends,
      disabled: !plan || typeof plan === 'string',
      confirm: view.value(e.schedule) === 'on' ? t.catchUpConfirm : undefined,
    })}`;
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
    ${selected > 0 && (selected & (selected - 1)) === 0 ? html`<p class="hint">${t.atLeastOneDay}</p>` : nothing}
    ${view.feedback(id)}
  </fieldset>`;
}

function withUnit(view: View, label: string, id: EntityId): string {
  const unit = view.unit(id);
  return unit ? `${label} (${unit})` : label;
}

function settings(view: View, ch: Channel, layout: PumpLayout): TemplateResult {
  const { t } = view;
  const e = ch.entities;
  const liquid = view.value(e.liquid) || t.unnamed;
  const size = num(view.value(e.container_size));
  const saved = view.state(e.schedule)?.attributes;
  const editable = saved?.schedule_editable !== false;
  return html`${view.settingsHead(`${liquid} · ${t.pump(ch.channel)}`)}
    ${saved?.saved_schedule ? html`<p class="hint">${savedPlan(view, saved.saved_schedule, e, layout.legacy_pump, editable)}</p>` : nothing}
    ${editable ? editor(view, e, layout) : html`<p class="warn">${t.externalProgram}</p>`}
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
      <h3>${t.manualDosing}</h3>
      <p class="hint">${t.manualHint}</p>
      ${view.field(t.manualDose, e.dose_volume, 'number')}
      ${layout.parts.dosing_pump_calibrate ? view.command(t.calibrate, layout.parts.dosing_pump_calibrate,
        'button.press', {}, { confirm: t.calibrateConfirm, success: t.calibrateNext }) : nothing}
    </section>
    <section class="settings-section">
      <div><h3>${t.pumpMaintenance}</h3><p class="hint">${t.immediateHint}</p></div>
      <div class="switchrow">
        <div class="grow"><strong>${t.interruptCompensation}</strong><span>${t.interruptCompensationHint}</span></div>
        ${view.switchButton(`${t.pump(ch.channel)} · ${t.interruptCompensation}`, !!saved?.compensate,
          !view.available(e.schedule) || view.actionState(`compensate_${ch.channel}`) === 'pending',
          () => view.run(e.schedule, 'chihiros.set_channel_active', {
            channel: ch.channel, enable: view.value(e.schedule) === 'on', compensate: !saved?.compensate,
          }, { feedbackKey: `compensate_${ch.channel}` }))}
      </div>
      ${view.feedback(`compensate_${ch.channel}`)}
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
      ${view.command(t.resetChannel, e.schedule, 'chihiros.reset_dosing_channel', { channel: ch.channel }, {
        confirm: t.resetChannelConfirm(ch.channel), confirmLabel: t.resetChannel, destructive: true,
        success: t.resetChannelDone, feedbackKey: `reset_${ch.channel}`,
      })}
      ${view.command(t.resetTotalDosed, e.dosed_today, 'chihiros.reset_total_dosed', { channel: ch.channel }, {
        confirm: t.resetTotalDosedConfirm(ch.channel), confirmLabel: t.resetTotalDosed, destructive: true,
        success: t.resetTotalDosedDone,
      })}
    </section>`;
}

function channelView(view: View, ch: Channel, index: number): TemplateResult {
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
  let level = t.noSize;
  if (share !== null && size !== null && remaining !== null) {
    const lasts = days === null ? '' : ` · ${(alertEnabled && share < LOW ? t.lastsLow : t.lasts)(Math.round(days))}`;
    level = remUnit === sizeUnit
      ? `${view.fmt(remaining, 0)} / ${view.fmt(size, 0)} ${remUnit}${lasts}`
      : `${view.fmt(remaining, 1)} ${remUnit} / ${view.fmt(size, 1)} ${sizeUnit}${lasts}`;
  }
  const schedule = view.value(e.schedule);
  const on = schedule === 'on';
  const attributes = view.state(e.schedule)?.attributes;
  const written = attributes?.schedule_type;
  const draft = attributes?.schedule_dirty;
  const configuredColor = view.colors?.[index] || CHANNEL_COLORS[attributes?.last_sent_color ?? -1];
  const ring = alertEnabled && share !== null && share < LOW ? '#dc6803' : configuredColor || COLORS[index % COLORS.length];
  const liquid = view.value(e.liquid);
  const name = liquid || t.pump(ch.channel);
  const status = on ? [t.scheduleOn, written && modeName(view, written)].filter(Boolean).join(' · ')
    : schedule === 'off' ? t.off : t.unavailable;
  const infoId = `channel-info-${ch.channel}`;
  const percentageId = `channel-percentage-${ch.channel}`;
  return html`<article><div class="row">
      <button class="channel-settings" data-settings-trigger=${ch.channel}
        aria-label=${t.settings(ch.channel)} aria-describedby=${share === null ? infoId : `${percentageId} ${infoId}`}
        @click=${() => view.open(ch.channel)}>
        <span class="ring">
          <svg viewBox="0 0 64 64" aria-hidden="true">
            <circle cx="32" cy="32" r="26" class="track"></circle>
            ${share !== null && share > 0 ? svg`<circle cx="32" cy="32" r="26" class="fill" stroke=${ring}
              stroke-dasharray=${`${(RING * share).toFixed(1)} ${RING.toFixed(1)}`} transform="rotate(-90 32 32)"></circle>` : nothing}
          </svg><span id=${percentageId}>${share === null ? '–' : `${view.fmt(share * 100, 0)}%`}</span>
        </span>
        <span class="info" id=${infoId}>
          <span><strong>${name}</strong>${liquid ? html`<small>${t.pump(ch.channel)}</small>` : nothing}</span>
          <span>${level}</span><span>${status}</span>
        </span>
        <span class="channel-settings-icon">${icon('tune')}</span>
      </button>
      ${view.switchButton(t.switchLabel(ch.channel), on, schedule === null || (!written && !on),
        () => view.toggle(e.schedule, on ? { confirm: t.deactivateClearConfirm } : undefined))}</div>
    ${view.feedback(e.schedule)}
    ${schedule === 'off' && !written ? html`<p class="hint">${t.saveFirst}</p>` : nothing}
    ${draft && written ? html`<p class="warn">${t.unsavedDraft}</p>` : nothing}
    <div class="actions">${view.doseButton(e.dose, e.dose_volume, name, ch.channel)}</div>
    ${view.feedback(e.dose)}</article>`;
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
  const doseDelayTarget = channels.find((ch) => view.available(ch.entities.schedule))?.entities.schedule
    ?? channels[0]?.entities.schedule;
  const doseDelayOn = !!view.state(doseDelayTarget)?.attributes.dose_delay;
  const doseDelayPending = view.actionState('dose_delay') === 'pending';
  return html`${view.head(`${t.channels(channels.length)} · ${total}`, available)}
    ${available ? nothing : html`<p class="note">${t.unavailableNote}</p>`}
    ${repeat(channels, (ch) => ch.channel, (ch, index) => channelView(view, ch, index))}
    ${doseDelayTarget ? html`<section class="settings-section">
      <div class="switchrow">
        <div class="grow"><strong>${t.doseDelay}</strong><span>${t.doseDelayHint}</span></div>
        ${view.switchButton(t.doseDelay, doseDelayOn, doseDelayPending || !view.available(doseDelayTarget),
          () => view.run(doseDelayTarget, 'chihiros.set_dose_delay', { enabled: !doseDelayOn },
            { success: doseDelayOn ? t.doseDelayDisabled : t.doseDelayEnabled, feedbackKey: 'dose_delay' }))}
      </div>
      ${view.feedback('dose_delay')}
    </section>` : nothing}`;
}
