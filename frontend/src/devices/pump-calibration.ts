import { html, LitElement, nothing } from 'lit';
import type { HomeAssistant } from '../ha';
import type { Messages } from '../strings';

const ENDPOINT = 'repairs/issues/fix';
type Step = 'calibrate_pump' | 'calibrate_run' | 'calibrate_measure' | 'calibrate_test' | 'calibrate_accuracy' | 'calibrate_dose_unclear';
const STEP_NUMBER: Partial<Record<Step, number>> = {
  calibrate_run: 1, calibrate_measure: 2, calibrate_test: 3, calibrate_accuracy: 4,
};
type Flow =
  | { type: 'form'; flow_id: string; step_id: Step; errors?: Record<string, string> }
  | { type: 'abort'; reason: string };
type Input = Record<string, string | number>;

class PumpCalibration extends LitElement {
  static properties = {
    hass: { attribute: false }, labels: { attribute: false }, issue: { attribute: false },
    button: { attribute: false }, channel: { attribute: false }, available: { attribute: false },
  };

  declare hass?: HomeAssistant;
  declare labels: Messages;
  declare issue: string;
  declare button: string;
  declare channel: number;
  declare available: boolean;
  private flow?: Flow;
  private pending = false;
  private failed = false;

  protected createRenderRoot(): HTMLElement {
    return this;
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    queueMicrotask(() => { if (!this.isConnected && !this.pending) this.close(); });
  }

  private open(): void {
    const dialog = this.querySelector('dialog');
    if (!dialog || dialog.open || this.pending) return;
    dialog.showModal();
    void this.advance();
  }

  private close(): void {
    this.querySelector('dialog')?.close();
    const flow = this.flow;
    this.flow = undefined;
    this.failed = false;
    if (flow?.type === 'form') {
      // Closing the card never submits another step. A Repair remains available to start again.
      void this.hass?.callApi('DELETE', `${ENDPOINT}/${encodeURIComponent(flow.flow_id)}`).catch(() => undefined);
    }
    this.requestUpdate();
    if (this.isConnected) {
      void this.updateComplete.then(() => this.querySelector<HTMLButtonElement>('[data-calibration-start]')?.focus());
    }
  }

  private async advance(input?: Input): Promise<void> {
    const home = this.hass;
    if (this.pending || this.failed || !home?.user?.is_admin) return;
    this.pending = true;
    this.requestUpdate();
    try {
      if (input === undefined) {
        await home.callService('button', 'press', { entity_id: this.button });
        const flow = await home.callApi<Flow>('POST', ENDPOINT, { handler: 'chihiros', issue_id: this.issue });
        this.flow = flow;
        if (flow.type === 'form' && flow.step_id === 'calibrate_pump' && this.isConnected) {
          input = { pump: String(this.channel) };
        }
      }
      if (input !== undefined && this.flow?.type === 'form') {
        this.flow = await home.callApi<Flow>('POST', `${ENDPOINT}/${encodeURIComponent(this.flow.flow_id)}`, input);
      }
    } catch {
      // Never replay an HTTP request that may already have caused a physical dose.
      this.failed = true;
    } finally {
      this.pending = false;
      if (!this.isConnected) this.close();
      this.requestUpdate();
      void this.updateComplete.then(() => this.querySelector<HTMLElement>('[data-calibration-focus]')?.focus());
    }
  }

  private action(label: string, input: Input, primary = false) {
    return html`<button type="button" class=${primary ? 'primary' : nothing} ?disabled=${this.pending}
      @click=${() => void this.advance(input)}>${label}</button>`;
  }

  private renderStep() {
    const flow = this.flow;
    const labels = this.labels.pumpCalibration;
    if (this.failed) return html`<p class="alert" role="alert">${flow ? labels.interrupted : labels.startFailed}</p>`;
    if (!flow) return nothing;
    if (flow.type === 'abort') return flow.reason === 'calibration_complete'
      ? html`<p class="note" role="status">${labels.complete}</p>`
      : html`<p class="alert" role="alert">${labels.startFailed}</p>`;
    switch (flow.step_id) {
      case 'calibrate_pump':
        return this.pending ? nothing : html`<p class="alert" role="alert">${labels.startFailed}</p>`;
      case 'calibrate_run':
        return html`<p class="hint">${labels.prepare}</p><div class="actions">${this.action(labels.run, {}, true)}</div>`;
      case 'calibrate_measure':
        return html`<p class="hint">${labels.measureHelp}</p>
          ${flow.errors?.base ? html`<p class="alert" role="alert">${labels.measureFailed}</p>` : nothing}
          <form class="stack" @submit=${(event: SubmitEvent) => {
            event.preventDefault();
            const volume = Number(new FormData(event.currentTarget as HTMLFormElement).get('volume_ml'));
            void this.advance({ volume_ml: volume });
          }}>
            <label for="doser-measured-volume">${labels.measure}</label>
            <input id="doser-measured-volume" name="volume_ml" type="number" min="0.05" max="255.99"
              step="0.01" required ?disabled=${this.pending}>
            <div class="actions"><button class="primary" type="submit" ?disabled=${this.pending}>${labels.saveMeasure}</button></div>
          </form>`;
      case 'calibrate_test':
        return html`<p class="hint">${labels.testHelp}</p><div class="actions">${this.action(labels.doseTest, {}, true)}</div>`;
      case 'calibrate_accuracy':
        return html`<p>${labels.verify}</p><div class="actions">
          ${this.action(labels.accurate, { accurate: 'yes' }, true)}
          ${this.action(labels.recalibrate, { accurate: 'no' })}
        </div>`;
      case 'calibrate_dose_unclear':
        return html`<p class="warn" role="alert">${labels.unclear}</p><div class="actions">
          ${this.action(labels.skipDose, { dose_choice: 'continue' })}
          ${this.action(labels.repeatDose, { dose_choice: 'retry' })}
        </div>`;
    }
  }

  protected render() {
    const t = this.labels;
    const flow = this.flow;
    const admin = this.hass?.user?.is_admin;
    const step = !this.failed && flow?.type === 'form' ? STEP_NUMBER[flow.step_id] : undefined;
    const complete = flow?.type === 'abort' && flow.reason === 'calibration_complete';
    return html`
      <div class="actions"><button type="button" aria-haspopup="dialog" data-calibration-start
        ?disabled=${!this.available || !admin} @click=${() => this.open()}>${t.calibrate}</button></div>
      ${!admin ? html`<p class="hint">${t.pumpCalibration.adminOnly}</p>` : nothing}
      <dialog class="calibration-dialog" aria-labelledby="pump-calibration-title"
        @cancel=${(event: Event) => { event.preventDefault(); if (!this.pending) this.close(); }}>
        <div class="stack">
          <header>
            <h3 id="pump-calibration-title" tabindex="-1" autofocus data-calibration-focus>
              ${t.calibrate} · ${t.pump(this.channel)}
            </h3>
            ${step ? html`<p class="hint">${t.pumpCalibration.step(step)}</p>` : nothing}
          </header>
          ${this.renderStep()}
          ${this.pending ? html`<p class="hint" role="status">${t.updating}</p>` : nothing}
          <div class="actions"><button type="button" class=${complete ? 'primary' : nothing}
            ?disabled=${this.pending} @click=${() => this.close()}>
            ${complete ? t.pumpCalibration.done : t.cancel}
          </button></div>
        </div>
      </dialog>`;
  }
}

if (!customElements.get('chihiros-pump-calibration')) {
  customElements.define('chihiros-pump-calibration', PumpCalibration);
}
