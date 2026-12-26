import { html, LitElement, nothing } from 'lit';
import type { HomeAssistant } from '../ha';
import type { Messages } from '../strings';

const ENDPOINT = 'repairs/issues/fix';
type Step = 'calibrate_pump' | 'calibrate_run' | 'calibrate_measure' | 'calibrate_test' | 'calibrate_accuracy' | 'calibrate_dose_unclear';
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

  private close(): void {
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

  protected render() {
    const t = this.labels;
    const flow = this.flow;
    const admin = this.hass?.user?.is_admin;
    if (this.failed) return html`<p class="warn" role="alert" tabindex="-1" data-calibration-focus>
      ${flow ? t.pumpCalibration.interrupted : t.pumpCalibration.startFailed}</p>
      <div class="actions"><button type="button" @click=${() => this.close()}>${t.cancel}</button></div>`;
    if (flow?.type !== 'form') return html`
      ${flow?.reason === 'calibration_complete' ? html`<p class="note" role="status" tabindex="-1" data-calibration-focus>${t.pumpCalibration.complete}</p>`
        : flow ? html`<p class="warn" role="alert" tabindex="-1" data-calibration-focus>${t.pumpCalibration.startFailed}</p>` : nothing}
      <div class="actions"><button type="button" data-calibration-start ?disabled=${this.pending || !this.available || !admin}
        @click=${() => void this.advance()}>${this.pending ? t.updating : t.calibrate}</button></div>
      ${!admin ? html`<p class="hint">${t.pumpCalibration.adminOnly}</p>` : nothing}`;
    const labels = t.pumpCalibration;
    let body;
    switch (flow.step_id) {
      case 'calibrate_pump':
        body = this.pending ? nothing : html`<p class="warn" role="alert">${labels.startFailed}</p>`;
        break;
      case 'calibrate_run':
        body = html`<p class="hint">${labels.prepare}</p><div class="actions">${this.action(labels.run, {}, true)}</div>`;
        break;
      case 'calibrate_measure':
        body = html`<p class="hint">${labels.measureHelp}</p>
          ${flow.errors?.base ? html`<p class="warn" role="alert">${labels.measureFailed}</p>` : nothing}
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
        break;
      case 'calibrate_test':
        body = html`<p class="hint">${labels.testHelp}</p><div class="actions">${this.action(labels.doseTest, {}, true)}</div>`;
        break;
      case 'calibrate_accuracy':
        body = html`<p>${labels.verify}</p><div class="actions">
          ${this.action(labels.accurate, { accurate: 'yes' }, true)}
          ${this.action(labels.recalibrate, { accurate: 'no' })}
        </div>`;
        break;
      case 'calibrate_dose_unclear':
        body = html`<p class="warn" role="alert">${labels.unclear}</p><div class="actions">
          ${this.action(labels.skipDose, { dose_choice: 'continue' })}
          ${this.action(labels.repeatDose, { dose_choice: 'retry' })}
        </div>`;
        break;
    }
    return html`<div class="stack" aria-busy=${this.pending}>
      <strong tabindex="-1" data-calibration-focus>${t.calibrate} · ${t.pump(this.channel)}</strong>
      ${body}
      ${this.pending ? html`<p role="status">${t.updating}</p>` : nothing}
      <div class="actions"><button type="button" ?disabled=${this.pending} @click=${() => this.close()}>${t.cancel}</button></div>
    </div>`;
  }
}

if (!customElements.get('chihiros-pump-calibration')) {
  customElements.define('chihiros-pump-calibration', PumpCalibration);
}
