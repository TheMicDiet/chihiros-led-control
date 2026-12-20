import { html, nothing, type TemplateResult } from 'lit';
import type { Co2Layout, Co2Period } from '../ha';
import { icon, minutes, type View } from '../ui';

const MAX_PERIODS = 5;
type Periods = readonly Co2Period[];
type Save = (expected: Periods, periods: Periods) => Promise<string | undefined>;

function sameProgram(a: Periods, b: Periods): boolean {
  return a.length === b.length && a.every((p, i) => p.row_id === b[i].row_id && p.start === b[i].start
    && p.end === b[i].end && p.enabled === b[i].enabled);
}

function label(view: View, period: Co2Period, index: number): string {
  return period.row_id ? view.t.period(period.row_id) : view.t.co2New(index + 1);
}

// The switch carries both times in the same HA state update, even if a time entity is disabled.
function savedProgram(view: View, layout: Co2Layout) {
  const periods: Required<Co2Period>[] = [];
  let unavailable = false;
  let recovery: string | undefined;
  for (const [key, id] of Object.entries(layout.parts)) {
    const match = /^co2_schedule(?:_(\d+))?$/.exec(key);
    if (!match) continue;
    const state = view.state(id);
    const start = state?.attributes.on_time, end = state?.attributes.off_time;
    if (state?.state === 'unknown') recovery ??= id;
    else if (!start || !end || (state?.state !== 'off' && state?.state !== 'on')) unavailable = true;
    else periods.push({ row_id: Number(match[1] ?? 1), start, end, enabled: state.state === 'on' });
  }
  periods.sort((a, b) => a.row_id - b.row_id);
  return { periods, unavailable, recovery };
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

function summary(view: View, periods: Periods, preview = false) {
  const { t, minuteOfDay: now } = view;
  const enabled = periods.filter((p) => p.enabled).sort((a, b) => minutes(a.start) - minutes(b.start));
  if (!enabled.length) return html`<p class="hint">${t.co2None}</p>`;
  const active = enabled.find((p) => minutes(p.start) <= now && now < minutes(p.end));
  const next = enabled.find((p) => minutes(p.start) > now);
  const total = enabled.reduce((sum, p) => sum + minutes(p.end) - minutes(p.start), 0);
  return html`<div class="co2-summary">
    ${preview ? nothing : html`
      <div class="row"><strong>${t.co2Now(!!active)}</strong>${active ? t.co2Until(active.end) : nothing}</div>
      <div>${t.co2NextStart(next?.start ?? enabled[0].start, !next)}</div>`}
    <div class="hint">${t.co2Total(Math.floor(total / 60), total % 60)} · ${t.co2Count(enabled.length, periods.length)}</div>
  </div>
  ${preview ? nothing : view.timeline(enabled.map((p) => ({ start: minutes(p.start), end: minutes(p.end), title: `${p.start}–${p.end}` })), '#16a34a')}`;
}

/** A card-local draft never writes time entities or pauses a running period. */
export class Co2Editor {
  private draft?: { expected: Periods; periods: Periods };
  private pending = false;
  private error?: string;
  private saved?: Periods;
  private overrideMinutes = '30';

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
      <input type="text" inputmode="numeric" placeholder="HH:MM" maxlength="5" required .value=${p[key]}
        aria-label=${`${name} · ${title}`} aria-invalid=${!blank && !!error && (error !== t.co2Time || !validTime(p[key]))}
        aria-describedby=${error ? errorId : nothing}
        ?disabled=${this.pending} @input=${(event: Event) => {
          const value = (event.currentTarget as HTMLInputElement).value;
          change({ [key]: value.replace(/^(\d\d)(\d\d)$/, '$1:$2').replace(/^(\d):(\d\d)$/, '0$1:$2') });
        }}></label>`;
    return html`<article class="co2-period">
      <div class="switchrow">
        <div class="grow"><strong>${name}</strong></div>
        ${view.switchButton(`${name} · ${t.co2Enabled}`, p.enabled, this.pending, () => change({ enabled: !p.enabled }))}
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
    return html`<div><h3>${t.scheduleDraft}</h3><p class="hint">${t.co2EditHint}</p></div>
      ${periods.map((_, i) => this.editRow(view, expected, periods, i, errors[i]))}
      ${periods.length < MAX_PERIODS ? html`<div class="actions"><button ?disabled=${this.pending} @click=${add}>${t.co2Add}</button></div>`
        : html`<p class=${periods.length > MAX_PERIODS ? 'warn' : 'hint'}>${t.co2Limit}</p>`}
      ${!invalid && periods.length ? summary(view, periods, true) : nothing}
      ${stale ? html`<p class="warn" role="alert">${t.co2Stale}</p>` : nothing}
      ${this.draft && !periods.length ? html`<p class="warn">${t.co2Empty}</p>` : nothing}
      <div class="actions">
        ${this.draft ? html`<button ?disabled=${this.pending} @click=${() => this.stage(current, current)}>${t.co2Discard}</button>` : nothing}
        <button class="primary" ?disabled=${this.pending || stale || invalid || (!this.draft && !resend)}
          @click=${() => this.apply(view, expected, periods)}>${this.pending ? t.saving : resend ? t.co2Resend : t.saveSchedule}</button>
      </div>`;
  }

  private overview(view: View, periods: readonly Required<Co2Period>[]) {
    const { t } = view;
    if (!periods.length) return html`<div class="actions"><button data-settings-trigger="co2-add" @click=${() => {
      if (!this.draft) this.stage(periods, [{ start: '', end: '', enabled: false }]);
      view.open(undefined, 'co2-add');
    }}>${this.draft ? t.scheduleDraft : t.co2Add}</button></div>`;
    return html`${summary(view, periods)}
      <p class="hint">${t.co2Notice}</p>
      ${periods.map((p, i) => {
        const name = label(view, p, i);
        const updated = periods.map((row, j) => j === i ? { ...row, enabled: !row.enabled } : row);
        const conflict = !p.enabled && problem(view, updated, i);
        return html`<div class="switchrow">
          <div class="grow"><strong>${name} · ${p.start}–${p.end}</strong></div>
          ${view.switchButton(`${name} · ${t.co2Enabled}`, p.enabled,
            this.pending || (!p.enabled && (!!this.draft || !!conflict)) || periods.length > MAX_PERIODS,
            () => this.apply(view, periods, updated, p.enabled ? p.row_id : undefined))}
        </div>${conflict ? html`<p class="field-error">${conflict}</p>` : nothing}`;
      })}`;
  }

  render(view: View, layout: Co2Layout, settings: boolean): TemplateResult {
    const { t } = view;
    const { periods, unavailable, recovery } = savedProgram(view, layout);
    const head = settings ? view.settingsHead() : view.head(periods.length || recovery ? '' : t.noPeriods, !unavailable);
    if (recovery) return html`${head}<p class="warn" role="alert">${t.co2RecoverHint}</p>
      ${view.command(t.co2Recover, recovery, 'switch.turn_off', {}, { confirm: t.co2RecoverConfirm, disabled: this.pending })}`;
    if (unavailable) return html`${head}<p class="warn">${t.co2Unavailable}</p>`;
    return html`${head}
      ${!settings && this.draft ? html`<p class="warn">${t.co2Dirty}</p>` : nothing}
      ${settings ? this.editor(view, periods) : this.overview(view, periods)}
      ${layout.supports_override ? this.overrideSection(view, layout) : nothing}
      ${this.error ? html`<p class="warn" role="alert">${this.error}</p>` : nothing}
      ${this.pending || (settings && this.saved && this.saved.length === periods.length
        && this.saved.every((row, i) => row.start === periods[i].start && row.end === periods[i].end && row.enabled === periods[i].enabled))
        ? html`<p class="note" role="status">${this.pending ? t.updating : t.scheduleSaved}</p>` : nothing}`;
  }

  private overrideSection(view: View, layout: Co2Layout): TemplateResult | typeof nothing {
    const { t } = view;
    const targetId = Object.values(layout.parts).find(Boolean);
    if (!targetId) return nothing;
    const attrs = Object.values(layout.parts).map((id) => view.state(id)?.attributes)
      .find((item) => item?.override_until && typeof item.override_on === 'boolean');
    const deadlineMs = attrs?.override_until ? Date.parse(attrs.override_until) : 0;
    const remaining = deadlineMs ? Math.max(0, Math.ceil((deadlineMs - Date.now()) / 60_000)) : 0;
    const active = remaining > 0 && attrs ? { on: Boolean(attrs.override_on) } : undefined;
    const parsed = Number(this.overrideMinutes);
    const valid = this.overrideMinutes.trim() !== '' && Number.isInteger(parsed) && parsed >= 1 && parsed <= 180;
    const overridePending = view.actionState(targetId) === 'pending';
    const startOverride = (on: boolean) => {
      if (!valid) return;
      view.run(targetId, 'chihiros.co2_temporary_override', { minutes: parsed, on }, {
        success: t.co2OverrideStarted(parsed, on),
      });
    };
    const cancelOverride = () => {
      view.run(targetId, 'chihiros.co2_cancel_override', {}, {
        success: t.co2OverrideCancelled,
      });
    };
    return html`<section class="settings-section">
      <div><h3>${t.co2Override}</h3><p class="hint">${t.co2OverrideHint}</p></div>
      ${active ? html`<p class="note" role="status">${t.co2OverrideActive(remaining, active.on)}</p>` : nothing}
      <label>${t.co2OverrideMinutes}
        <input type="number" min="1" max="180" step="1" .value=${this.overrideMinutes}
          aria-invalid=${valid ? 'false' : 'true'}
          @input=${(ev: Event) => {
            this.overrideMinutes = (ev.currentTarget as HTMLInputElement).value;
            this.update();
          }}>
      </label>
      <div class="actions">
        <button ?disabled=${overridePending || !valid} @click=${() => startOverride(true)}>${t.co2OverrideOn}</button>
        <button ?disabled=${overridePending || !valid} @click=${() => startOverride(false)}>${t.co2OverrideOff}</button>
        <button ?disabled=${overridePending} @click=${cancelOverride}>${t.co2OverrideCancel}</button>
      </div>
      ${view.feedback(targetId)}
    </section>`;
  }
}
