import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { Co2Layout, Co2Period } from '../ha';
import { icon, minutes, type View } from '../ui';
import { clock, daySegments } from './shared';

const MAX_PERIODS = 5;
type Periods = readonly Co2Period[];
type Save = (expected: Periods, periods: Periods) => Promise<string | undefined>;

function sameProgram(a: Periods, b: Periods): boolean {
  return a.length === b.length && a.every((p, i) => p.row_id === b[i].row_id && p.start === b[i].start
    && p.end === b[i].end && p.enabled === b[i].enabled);
}

function label(view: View, period: Co2Period, index: number): string {
  return period.row_id ? view.t.period(index + 1) : view.t.co2New(index + 1);
}

function overrideAttributes(view: View, layout: Co2Layout) {
  const sensor = view.state(layout.parts.co2_override);
  if (sensor && sensor.state !== 'unavailable' && sensor.state !== 'unknown') return sensor.attributes;
  const attrs = view.state(layout.parts.co2_schedule)?.attributes;
  return attrs?.override_until ? attrs : undefined;
}

// The single schedule switch carries all saved periods and the recovery flag.
function savedProgram(view: View, layout: Co2Layout) {
  const id = layout.parts.co2_schedule;
  const state = view.state(id);
  if (!id || !state || !view.available(id)) {
    return { periods: [] as Required<Co2Period>[], unavailable: true, recovery: undefined };
  }
  if (state.state === 'unknown' || state.attributes.needs_recovery) {
    return { periods: [] as Required<Co2Period>[], unavailable: false, recovery: id };
  }
  const raw = state.attributes.periods;
  if (!Array.isArray(raw)) {
    return { periods: [] as Required<Co2Period>[], unavailable: true, recovery: undefined };
  }
  const periods = [...raw].sort((a, b) => a.row_id - b.row_id);
  return { periods, unavailable: false, recovery: undefined };
}

function linkedState(view: View, layout: Co2Layout) {
  const attrs = view.state(layout.parts.co2_master_light)?.attributes;
  const linkedMaster = attrs?.linked_master !== undefined ? attrs.linked_master : (layout.linked_master ?? null);
  const linkedMasterName = attrs?.linked_master_name !== undefined
    ? attrs.linked_master_name
    : (layout.linked_master_name ?? null);
  const delay = attrs?.linked_delay_minutes ?? layout.linked_delay_minutes ?? 0;
  const syncedScenes = attrs?.synced_scenes ?? layout.synced_scenes ?? [];
  const lights = attrs?.available_lights?.length ? attrs.available_lights : layout.available_lights ?? [];
  const availabilityEntity = layout.parts.co2_master_light ?? layout.parts.co2_sync_master ?? layout.parts.co2_manual;
  const available = availabilityEntity ? view.available(availabilityEntity) : true;
  return { linkedMaster, linkedMasterName, delay, syncedScenes, lights, available };
}

function validTime(value: string): boolean {
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value);
}

function problem(view: View, periods: Periods, index: number): string | undefined {
  const p = periods[index];
  if (!validTime(p.start) || !validTime(p.end)) return view.t.co2Time;
  if (p.start >= p.end) return view.t.co2Order;
  if (!p.enabled) return;
  const clash = periods.findIndex((other, i) => i !== index && other.enabled && validTime(other.start)
    && validTime(other.end) && other.start < other.end && p.start <= other.end && other.start <= p.end);
  if (clash >= 0) return view.t.co2Conflict(label(view, periods[clash], clash));
}

function transition(view: View, label: string, remaining: number): TemplateResult {
  return html`<p class="co2-summary-next next-event">${`${label} · ${view.t.co2Countdown(remaining)}`}</p>`;
}

/** A card-local draft never writes time entities or pauses a running period. */
export class Co2Editor {
  private draft?: { expected: Periods; periods: Periods };
  private pending = false;
  private error?: string;
  private saved?: Periods;
  private overrideMinutes = '30';
  private valveHelpOpen = false;
  private masterDraft?: { address: string; delay: string };

  constructor(private readonly update: () => void, private readonly save: Save) {}

  private stage(expected: Periods, periods: Periods) {
    this.draft = sameProgram(expected, periods) ? undefined : { expected, periods };
    this.error = undefined;
    this.saved = undefined;
    this.update();
  }

  private async apply(view: View, expected: Periods, periods: Periods, pausedRow?: number) {
    if (this.pending) return;
    if (!periods.length && expected.length && !(await view.confirm(view.t.co2Clear, view.t.saveSchedule, true))) return;
    this.pending = true;
    this.saved = undefined;
    this.error = undefined;
    this.update();
    this.error = await this.save(expected, periods);
    this.pending = false;
    if (!this.error) {
      const draft = this.draft;
      if (pausedRow !== undefined && draft) {
        // Incorporate our own pause without accepting unrelated changes to the saved program.
        if (sameProgram(draft.expected, expected)) {
          const edits = draft.periods.map((p) => p.row_id === pausedRow ? { ...p, enabled: false } : p);
          this.draft = sameProgram(edits, periods) ? undefined : { expected: periods, periods: edits };
        }
      } else {
        this.draft = undefined;
        this.saved = periods;
      }
    }
    this.update();
  }

  private editRow(view: View, expected: Periods, periods: Periods, index: number, error?: string) {
    const { t } = view;
    const p = periods[index];
    const name = label(view, p, index);
    const blank = !p.row_id && !p.start && !p.end;
    const change = (patch: Partial<Co2Period>) => this.stage(expected, periods.map((item, i) => i === index ? { ...p, ...patch } : item));
    const remove = t.co2Remove(name);
    const errorId = `period-${index}-error`;
    const time = (key: 'start' | 'end', title: string) => html`<label>${title}
      <input type="time" required .value=${live(p[key])}
        aria-label=${`${name} · ${title}`} aria-invalid=${!blank && !!error && (error !== t.co2Time || !validTime(p[key]))}
        aria-describedby=${error ? errorId : nothing}
        ?disabled=${this.pending} @input=${(event: Event) => {
          change({ [key]: (event.currentTarget as HTMLInputElement).value });
        }}></label>`;
    return html`<article class="co2-period">
      <div class="switchrow">
        <div class="grow"><strong>${name}</strong></div>
        ${view.switchButton(`${name} · ${t.co2Enabled}`, p.enabled, this.pending, () => change({ enabled: !p.enabled }))}
        <button type="button" class="icon" aria-label=${`${t.duplicatePeriod} · ${name}`} title=${t.duplicatePeriod}
          ?disabled=${this.pending || periods.length >= MAX_PERIODS}
          @click=${() => this.stage(expected, [...periods, { start: p.start, end: p.end, enabled: false }])}>${icon('copy')}</button>
        <button class="icon" aria-label=${remove} title=${remove} ?disabled=${this.pending}
          @click=${() => this.stage(expected, periods.filter((_, i) => i !== index))}>${icon('minus')}</button>
      </div>
      <div class="grid2">${time('start', t.start)}${time('end', t.end)}</div>
      ${blank ? html`<p class="hint" id=${errorId}>${t.co2Time}</p>`
        : error ? html`<p class="field-error" role="alert" id=${errorId}>${error}</p>` : nothing}
    </article>`;
  }

  private editor(view: View, current: Periods) {
    const { t } = view;
    const { expected, periods } = this.draft ?? { expected: current, periods: current };
    const stale = !this.pending && !sameProgram(expected, current);
    const errors = periods.map((_, i) => problem(view, periods, i));
    const invalid = errors.some(Boolean) || periods.length > MAX_PERIODS;
    const resend = !this.draft && periods.some((p) => p.enabled);
    const add = () => this.stage(expected, [...periods, { start: '', end: '', enabled: false }]);
    return html`<div><h3>${t.scheduleDraft}</h3><p class="hint">${t.scheduleHint}</p><p class="hint">${t.co2EditHint}</p></div>
      ${periods.map((_, i) => this.editRow(view, expected, periods, i, errors[i]))}
      ${periods.length < MAX_PERIODS ? html`<div class="actions"><button ?disabled=${this.pending} @click=${add}>${t.co2Add}</button></div>`
        : html`<p class=${periods.length > MAX_PERIODS ? 'warn' : 'hint'}>${t.co2Limit}</p>`}
      ${!invalid && periods.length ? this.summary(view, periods, true) : nothing}
      ${stale ? html`<p class="warn" role="alert">${t.co2Stale}</p>` : nothing}
      ${this.draft && !periods.length ? html`<p class="warn">${t.co2Empty}</p>` : nothing}
      <footer class="draft-actions">
        <p class="hint" role="status">${this.draft ? t.draftPending : t.draftClean}</p>
        <div class="actions">
          ${this.draft ? html`<button ?disabled=${this.pending} @click=${() => this.stage(current, current)}>${t.co2Discard}</button>` : nothing}
          <button class="primary" ?disabled=${this.pending || stale || invalid || (!this.draft && !resend)}
            @click=${() => this.apply(view, expected, periods)}>${this.pending ? t.saving : resend ? t.co2Resend : t.saveSchedule}</button>
        </div>
      </footer>`;
  }

  private valveHelp(view: View) {
    return html`<button type="button" class="icon co2-help" aria-label=${view.t.co2ValveHelp}
      aria-expanded=${this.valveHelpOpen} aria-controls="co2-valve-help" aria-describedby="co2-valve-help"
      @click=${() => { this.valveHelpOpen = !this.valveHelpOpen; this.update(); }}>
      <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle>
        <path d="M12 11v5m0-8h.01"></path></svg>
    </button>`;
  }

  private valveNotice(view: View) {
    return html`<p class="hint" id="co2-valve-help" ?hidden=${!this.valveHelpOpen}>${view.t.co2Notice}</p>`;
  }

  private scheduledStatus(view: View, on: boolean) {
    return html`<div class="co2-status-row">
      <strong class="co2-summary-state" ?data-on=${on}>${view.t.co2Now(on)}</strong>
      ${this.valveHelp(view)}
    </div>${this.valveNotice(view)}`;
  }

  private summary(view: View, periods: Periods, preview = false) {
    const { t, minuteOfDay: now } = view;
    const enabled = periods.filter((p) => p.enabled).sort((a, b) => minutes(a.start) - minutes(b.start));
    if (!enabled.length) return preview ? html`<p class="hint">${t.co2None}</p>` : html`<div class="co2-summary">
      ${this.scheduledStatus(view, false)}
      <div class="hint">${t.co2None}</div>
    </div>`;
    const active = enabled.find((p) => minutes(p.start) <= now && now < minutes(p.end));
    const next = enabled.find((p) => minutes(p.start) > now);
    const total = enabled.reduce((sum, p) => sum + minutes(p.end) - minutes(p.start), 0);
    return html`<div class="co2-summary">
      ${preview ? nothing : html`
        ${this.scheduledStatus(view, !!active)}
        ${active ? transition(view, t.co2Until(active.end), minutes(active.end) - now)
          : transition(view, t.co2NextStart(next?.start ?? enabled[0].start, !next),
            (minutes(next?.start ?? enabled[0].start) - now + 1440) % 1440)}`}
      <div class="hint">${t.co2Total(Math.floor(total / 60), total % 60, preview)}${preview || enabled.length !== periods.length
        ? ` · ${t.co2Count(enabled.length, periods.length)}` : nothing}</div>
    </div>
    ${preview ? nothing : view.timeline(enabled.map((p) => ({ start: minutes(p.start), end: minutes(p.end), title: `${p.start}–${p.end}` })))}`;
  }

  private overview(view: View, layout: Co2Layout, periods: readonly Required<Co2Period>[]) {
    const { t } = view;
    const override = layout.supports_override ? this.overrideSection(view, layout, false) : nothing;
    if (!periods.length) return html`${this.summary(view, periods)}${override}<div class="actions"><button data-settings-trigger="schedule" @click=${() => {
      if (!this.draft) this.stage(periods, [{ start: '', end: '', enabled: false }]);
      view.open(undefined, 'schedule');
    }}>${this.draft ? t.scheduleDraft : t.co2Add}</button></div>`;
    return html`${this.summary(view, periods)}
      ${override}
      ${periods.map((p, i) => {
        const name = label(view, p, i);
        const updated = periods.map((row, j) => j === i ? { ...row, enabled: !row.enabled } : row);
        const conflict = !p.enabled && problem(view, updated, i);
        return html`<div class="switchrow">
          <div class="grow"><strong>${p.start}–${p.end}</strong></div>
          ${view.switchButton(`${name} · ${t.co2Enabled}`, p.enabled,
            this.pending || (!p.enabled && (!!this.draft || !!conflict)) || periods.length > MAX_PERIODS,
            () => this.apply(view, periods, updated, p.enabled ? p.row_id : undefined))}
        </div>${conflict ? html`<p class="field-error">${conflict}</p>` : nothing}`;
      })}
      <div class="actions"><button data-settings-trigger="schedule"
        @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>`;
  }

  render(view: View, layout: Co2Layout, settings: boolean): TemplateResult {
    if (layout.supports_linked_co2) return this.renderLinked(view, layout, settings);
    const { t } = view;
    const { periods, unavailable, recovery } = savedProgram(view, layout);
    const head = settings ? view.settingsHead(view.heading, t.editLightSchedule)
      : view.head(periods.length || recovery ? '' : t.noPeriods, !unavailable);
    if (recovery) return html`${head}<p class="warn" role="alert">${t.co2RecoverHint}</p>
      ${view.command(t.co2Recover, recovery, 'switch.turn_off', {}, { confirm: t.co2RecoverConfirm, disabled: this.pending })}`;
    if (unavailable) return html`${head}<p class="warn">${t.co2Unavailable}</p>`;
    return html`${head}
      ${!settings && this.draft ? html`<p class="warn">${t.co2Dirty}</p>` : nothing}
      ${settings ? this.editor(view, periods) : this.overview(view, layout, periods)}
      ${this.error ? html`<p class="warn" role="alert">${this.error}</p>` : nothing}
      ${this.pending || (settings && this.saved && this.saved.length === periods.length
        && this.saved.every((row, i) => row.start === periods[i].start && row.end === periods[i].end && row.enabled === periods[i].enabled))
        ? html`<p class="note" role="status">${this.pending ? t.updating : t.scheduleSaved}</p>` : nothing}`;
  }

  private renderLinked(view: View, layout: Co2Layout, settings: boolean): TemplateResult {
    const { linkedMaster, linkedMasterName, delay, syncedScenes, available } = linkedState(view, layout);
    const linkedName = linkedMasterName || linkedMaster;
    const subtitle = linkedName
      ? view.t.co2LinkedStatus(linkedName, delay)
      : view.t.co2LinkedUnlinkedHint;
    if (settings) {
      return html`${view.settingsHead()}${this.masterLightSection(view, layout, !available)}`;
    }
    const hasSchedule = available && !!linkedName;
    return html`${view.head(subtitle, available, hasSchedule ? undefined : this.valveHelp(view))}
      ${hasSchedule ? this.linkedSummary(view, syncedScenes, delay) : this.valveNotice(view)}
      ${layout.parts.co2_manual ? view.switchControl(view.t.co2Manual, layout.parts.co2_manual, view.t.co2ManualHint) : nothing}`;
  }

  private linkedSummary(
    view: View,
    scenes: readonly { readonly start: string; readonly end: string; readonly weekdays: number }[],
    delay: number,
  ): TemplateResult {
    const { t, minuteOfDay: now } = view;
    const shifted = scenes.map((s) => {
      const rawStart = minutes(s.start) + delay;
      const dayShift = Math.floor(rawStart / 1440);
      const start = ((rawStart % 1440) + 1440) % 1440;
      const end = ((minutes(s.end) + delay) % 1440 + 1440) % 1440;
      const mask = ((s.weekdays >> ((dayShift % 7 + 7) % 7)) |
        (s.weekdays << (7 - (dayShift % 7 + 7) % 7))) & 127;
      return { start, end, mask, startStr: clock(start), endStr: clock(end) };
    }).sort((a, b) => a.start - b.start);
    const todayBit = 0x40 >> view.weekdayIndex;
    const segments = shifted.flatMap((w) => daySegments(w.start, w.end, w.mask, view.weekdayIndex,
      `${w.startStr}–${w.endStr}`).map((segment) => ({ ...segment, until: w.endStr })));
    const today = shifted.filter((w) => (w.mask & todayBit) !== 0);
    const active = segments.find((seg) => seg.start <= now && now < seg.end);
    const next = today.find((w) => w.start > now);
    const tomorrowBit = 0x40 >> ((view.weekdayIndex + 1) % 7);
    const tomorrow = shifted.find((w) => (w.mask & tomorrowBit) !== 0);
    let later: { day: number; start: string; offset: number } | undefined;
    if (!active && !next && !tomorrow) {
      for (let offset = 2; offset <= 7; offset++) {
        const day = (view.weekdayIndex + offset) % 7;
        const window = shifted.find((w) => (w.mask & (0x40 >> day)) !== 0);
        if (window) {
          later = { day, start: window.startStr, offset };
          break;
        }
      }
    }
    return html`<div class="co2-summary">
      ${this.scheduledStatus(view, !!active)}
      ${active ? transition(view, t.co2Until(active.until), (minutes(active.until) - now + 1440) % 1440)
        : next ? transition(view, t.co2NextStart(next.startStr, false), next.start - now)
          : tomorrow ? transition(view, t.co2NextStart(tomorrow.startStr, true), tomorrow.start - now + 1440)
            : later ? transition(view, t.co2NextDay(t.weekdays[later.day][1], later.start),
              later.offset * 1440 + minutes(later.start) - now) : nothing}
      ${!shifted.length ? html`<div class="hint">${t.co2None}</div>` : nothing}
      <div class="hint">${[...new Set(segments.map((segment) => segment.title))].join(' · ')}</div>
    </div>
    ${view.timeline(segments)}`;
  }

  private overrideSection(view: View, layout: Co2Layout, unavailable: boolean): TemplateResult {
    const { t } = view;
    const attrs = overrideAttributes(view, layout);
    const deadlineMs = attrs?.override_until ? Date.parse(attrs.override_until) : 0;
    const remaining = deadlineMs ? Math.max(0, Math.ceil((deadlineMs - Date.now()) / 60_000)) : 0;
    const active = remaining > 0 && attrs ? { on: Boolean(attrs.override_on) } : undefined;
    const parsed = Number(this.overrideMinutes);
    const valid = this.overrideMinutes.trim() !== '' && Number.isInteger(parsed) && parsed >= 1 && parsed <= 180;
    const overridePending = view.actionState('co2_override') === 'pending';
    const disabled = unavailable || overridePending;
    const startOverride = (on: boolean) => {
      if (!valid || disabled) return;
      view.runDevice('co2_override', 'chihiros.co2_override', { mode: on ? 'on' : 'off', minutes: parsed });
    };
    const cancelOverride = () => {
      if (disabled) return;
      view.runDevice('co2_override', 'chihiros.co2_override', { mode: 'cancel' }, {
        success: t.co2OverrideCancelled,
      });
    };
    return html`<section class="settings-section co2-override" aria-label=${t.co2Override}>
      ${active ? html`<p role="status">${t.co2OverrideActive(remaining, active.on)}</p>
        <div class="actions"><button class="primary" ?disabled=${disabled} @click=${cancelOverride}>${t.co2OverrideCancel}</button></div>`
        : html`<h3>${t.co2Override}</h3>`}
      <label class="override-duration">${t.co2OverrideMinutes}
        <input type="number" min="1" max="180" step="1" .value=${live(this.overrideMinutes)}
          aria-label=${t.co2OverrideMinutes} aria-invalid=${!valid}
          aria-describedby=${valid ? nothing : 'co2-override-duration-error'} ?disabled=${disabled}
          @input=${(ev: Event) => {
            this.overrideMinutes = (ev.currentTarget as HTMLInputElement).value;
            this.update();
          }}>
      </label>
      ${valid ? nothing : html`<span id="co2-override-duration-error" class="field-error" role="alert">${t.co2OverrideMinutesError}</span>`}
      <div class="seg override-presets" role="group" aria-label=${t.co2OverrideMinutes}>
        ${[15, 30, 60, 120, 180].map((preset) => html`<button type="button"
          class=${`opt ${valid && parsed === preset ? 'sel' : ''}`}
          aria-label=${t.minutesShort(preset)} aria-pressed=${valid && parsed === preset} ?disabled=${disabled}
          @click=${() => {
            this.overrideMinutes = String(preset);
            this.update();
          }}>${preset}</button>`)}
      </div>
      <div class="actions">
        <button ?disabled=${disabled || !valid} @click=${() => startOverride(true)}>${t.co2OverrideOn}</button>
        <button ?disabled=${disabled || !valid} @click=${() => startOverride(false)}>${t.co2OverrideOff}</button>
      </div>
      ${view.feedback('co2_override')}
    </section>`;
  }

  private masterLightSection(view: View, layout: Co2Layout, unavailable: boolean): TemplateResult {
    const { t } = view;
    const { linkedMaster, linkedMasterName, delay, lights } = linkedState(view, layout);
    const savedAddress = linkedMaster ?? '';
    const savedDelay = String(delay);
    const draft = this.masterDraft ?? { address: savedAddress, delay: savedDelay };
    const delayNum = Number(draft.delay);
    const validDelay = draft.delay.trim() !== '' && Number.isInteger(delayNum) && delayNum >= -720 && delayNum <= 720;
    const delayError = Boolean(draft.address) && !validDelay;
    const pending = view.actionState('co2_master') === 'pending';
    const disabled = unavailable || pending;
    const canSave = !disabled && (!draft.address || validDelay);
    const clearDraft = () => {
      this.masterDraft = undefined;
      this.update();
    };
    const patch = (next: Partial<{ address: string; delay: string }>) => {
      this.masterDraft = { ...draft, ...next };
      this.update();
    };
    const saveMaster = () => {
      if (!canSave) return;
      const payload: Record<string, string | number | boolean> = draft.address
        ? { master_address: draft.address, delay_minutes: delayNum, sync_now: true }
        : { delay_minutes: 0 };
      view.runDevice('co2_master', 'chihiros.set_co2_master', payload, {
        success: draft.address ? t.co2MasterSaved : t.co2MasterUnlinked,
        onSuccess: clearDraft,
      });
    };
    const syncNow = () => {
      if (disabled || !savedAddress) return;
      view.runDevice('co2_master', 'chihiros.sync_co2_from_master', {}, { success: t.co2MasterSynced });
    };
    const unlink = () => {
      if (disabled) return;
      view.runDevice('co2_master', 'chihiros.set_co2_master', { delay_minutes: 0 }, {
        success: t.co2MasterUnlinked,
        onSuccess: clearDraft,
      });
    };
    return html`<section class="settings-section">
      <div><h3>${t.co2Linked}</h3><p class="hint">${t.co2LinkedHint}</p></div>
      <label>${t.co2MasterLight}
        <select aria-label=${t.co2MasterLight} .value=${live(draft.address)} ?disabled=${disabled}
          @change=${(ev: Event) => patch({ address: (ev.currentTarget as HTMLSelectElement).value })}>
          <option value="">${t.co2LinkedNone}</option>
          ${draft.address && !lights.some((light) => light.address === draft.address)
            ? html`<option value=${draft.address}>${linkedMasterName || draft.address}</option>` : nothing}
          ${lights.map((light) => html`<option value=${light.address}>${light.name}</option>`)}
        </select>
      </label>
      <label>${t.co2SceneOffset}
        <input type="number" min="-720" max="720" step="1" .value=${live(draft.delay)}
          aria-invalid=${delayError ? 'true' : 'false'}
          aria-describedby=${delayError ? 'co2-offset-hint co2-offset-error' : 'co2-offset-hint'}
          ?disabled=${disabled || !draft.address}
          @input=${(ev: Event) => patch({ delay: (ev.currentTarget as HTMLInputElement).value })}>
      </label>
      <p class="hint" id="co2-offset-hint">${t.co2LinkedDelayHint}</p>
      ${delayError ? html`<p class="field-error" role="alert" id="co2-offset-error">${t.co2SceneOffsetRange}</p>` : nothing}
      <div class="actions">
        <button class="primary" ?disabled=${!canSave} @click=${saveMaster}>${t.co2MasterSave}</button>
        ${savedAddress ? html`<button ?disabled=${disabled} @click=${syncNow}>${t.co2MasterSyncNow}</button>
          <button ?disabled=${disabled} @click=${unlink}>${t.co2MasterUnlink}</button>` : nothing}
      </div>
      ${view.feedback('co2_master')}
    </section>`;
  }
}
