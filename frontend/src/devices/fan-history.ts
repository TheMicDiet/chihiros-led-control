import { LitElement, css, html, nothing, svg, type PropertyValues } from 'lit';
import type { HomeAssistant } from '../ha';
import type { Messages } from '../strings';
import type { View } from '../ui';

const HOUR = 60 * 60 * 1000;
const DAY = 24 * HOUR;

interface Statistic {
  start: number;
  mean: number | null;
  min: number | null;
  max: number | null;
}

interface Snapshot {
  start: number;
  end: number;
  points: Statistic[];
}

class FanTemperatureHistory extends LitElement {
  static properties = {
    view: { attribute: false }, entity: { type: String }, unit: { type: String }, labels: { attribute: false },
    result: { state: true }, failed: { state: true },
  };

  static styles = css`
    :host { display: block; border-top: 1px solid var(--divider-color); padding-top: 12px; }
    h3 { margin: 0; font-size: 16px; font-weight: 600; }
    p { margin: 8px 0 0; font-size: 13px; color: var(--muted); }
    .plot { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 6px 10px; margin-top: 12px; }
    .scale, .axis { display: flex; justify-content: space-between; color: var(--muted); font-size: 12px; }
    .scale { flex-direction: column; text-align: end; justify-content: space-between; }
    .scale:has(:only-child) { justify-content: center; }
    .axis { grid-column: 2; }
    svg { display: block; width: 100%; height: 100px; overflow: visible; }
    line { stroke: var(--divider-color); }
    polyline { fill: none; stroke: var(--accent-ink); stroke-width: 2; vector-effect: non-scaling-stroke; }
    circle { fill: var(--accent-ink); }
    dl { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 8px 0 0; }
    dl div { min-width: 0; }
    dt { color: var(--muted); font-size: 12px; }
    dd { margin: 0; font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; }
    button { min-height: 44px; color: var(--accent-ink); background: transparent; border: 0; padding: 4px 0;
      font: inherit; font-size: 13px; font-weight: 600; cursor: pointer; }
    button:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
    button:hover { text-decoration: underline; }
  `;

  private home?: HomeAssistant;
  get hass(): HomeAssistant | undefined { return this.home; }
  set hass(value: HomeAssistant | undefined) {
    const previous = this.home;
    const reconnected = previous?.connected === false && value?.connected === true;
    const formattingChanged = (previous?.locale?.language || previous?.language) !== (value?.locale?.language || value?.language)
      || previous?.locale?.number_format !== value?.locale?.number_format
      || previous?.locale?.time_format !== value?.locale?.time_format
      || previous?.locale?.time_zone !== value?.locale?.time_zone
      || previous?.config?.time_zone !== value?.config?.time_zone;
    this.home = value;
    if (formattingChanged) this.requestUpdate();
    if (reconnected && this.isConnected) {
      this.result = undefined;
      this.failed = false;
      void this.load();
    }
  }
  declare view: View;
  declare entity: string;
  declare unit: string;
  declare labels: Messages;
  private declare result?: Snapshot;
  private declare failed: boolean;
  private timer?: number;
  private generation = 0;

  connectedCallback(): void {
    super.connectedCallback();
    this.timer = window.setInterval(() => void this.load(), HOUR / 12);
    if (this.hasUpdated) void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearInterval(this.timer);
    this.generation++;
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('entity') || changed.has('unit')) {
      this.generation++;
      this.result = undefined;
      this.failed = false;
      void this.load();
    }
  }

  private async load(): Promise<void> {
    if (!this.hass || !this.entity) return;
    const end = new Date(Math.floor(Date.now() / HOUR) * HOUR);
    const points = this.result?.points;
    if (points?.[points.length - 1]?.start === end.getTime() - HOUR) return;
    const generation = ++this.generation;
    const start = new Date(end.getTime() - DAY);
    const temperature = this.unit;
    const units = temperature === '°C' || temperature === '°F' || temperature === 'K'
      ? { temperature } as const : undefined;
    try {
      const response = await this.hass.callWS<Record<string, Statistic[]>>({
        type: 'recorder/statistics_during_period', start_time: start.toISOString(), end_time: end.toISOString(),
        statistic_ids: [this.entity], period: 'hour', units, types: ['mean', 'min', 'max'],
      });
      if (generation !== this.generation) return;
      this.result = {
        start: start.getTime(),
        end: end.getTime(),
        points: (response[this.entity] ?? [])
          .filter((point) => Number.isFinite(point.start) && point.start >= start.getTime() && point.start < end.getTime())
          .sort((a, b) => a.start - b.start),
      };
      this.failed = false;
    } catch {
      if (generation !== this.generation) return;
      this.result = undefined;
      this.failed = true;
    }
  }

  protected render() {
    if (!this.labels) return nothing;
    const points = (this.result?.points ?? []).filter((point): point is Statistic & { mean: number } =>
      typeof point.mean === 'number' && Number.isFinite(point.mean));
    const minimums = points.map((point) => point.min).filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    const maximums = points.map((point) => point.max).filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    const low = minimums.length ? Math.min(...minimums) : undefined;
    const high = maximums.length ? Math.max(...maximums) : undefined;
    const average = points.length ? points.reduce((sum, point) => sum + point.mean, 0) / points.length : undefined;
    const format = (value: number) => `${this.view.fmt(value, 1)} ${this.unit}`;
    const floor = Math.min(...points.map((point) => point.mean));
    const ceiling = Math.max(...points.map((point) => point.mean));
    const end = this.result?.end ?? 0;
    const start = this.result?.start ?? 0;
    const groups: { x: number; y: number; time: number }[][] = [];
    for (const point of points) {
      const current = { x: Math.max(0, Math.min(300, (point.start + HOUR / 2 - start) / DAY * 300)),
        y: ceiling === floor ? 50 : 95 - (point.mean - floor) / (ceiling - floor) * 90, time: point.start };
      const group = groups[groups.length - 1];
      if (!group || current.time - group[group.length - 1].time > HOUR) groups.push([current]);
      else group.push(current);
    }
    return html`<section aria-label=${this.labels.fanHistory}>
      <h3>${this.labels.fanHistory}</h3>
      ${this.failed ? html`<p role="status">${this.labels.fanHistoryUnavailable}</p>` : this.result && !points.length
        ? html`<p>${this.labels.fanHistoryEmpty} ${this.labels.fanHistoryHint}</p>
          <button type="button" @click=${() => this.view.moreInfo(this.entity)}>${this.labels.fanHistoryOpenSensor}</button>` : points.length ? html`
          <div class="plot">
          <div class="scale" aria-hidden="true">
            <span>${format(ceiling)}</span>${floor === ceiling ? nothing : html`<span>${format(floor)}</span>`}
          </div>
          <svg viewBox="0 0 300 100" preserveAspectRatio="none" role="img"
            aria-label=${`${this.labels.fanHistory}. ${points.map((point) => `${this.view.formatTime(point.start)}: ${format(point.mean)}`).join('; ')}`}>
            ${[5, 50, 95].map((y) => svg`<line x1="0" y1=${y} x2="300" y2=${y}></line>`)}
            ${groups.map((group) => group.length === 1
              ? svg`<circle cx=${group[0].x} cy=${group[0].y} r="2"></circle>`
              : svg`<polyline points=${group.map((point) => `${point.x},${point.y}`).join(' ')}></polyline>`)}
          </svg>
          <div class="axis" aria-hidden="true"><span>${this.view.formatTime(start)}</span>
            <span>${this.view.formatTime(start + DAY / 2)}</span><span>${this.view.formatTime(end)}</span></div>
          </div>
          <dl>
            ${low !== undefined ? html`<div><dt>${this.labels.fanHistoryMin}</dt><dd>${format(low)}</dd></div>` : nothing}
            ${high !== undefined ? html`<div><dt>${this.labels.fanHistoryMax}</dt><dd>${format(high)}</dd></div>` : nothing}
            ${average !== undefined ? html`<div><dt>${this.labels.fanHistoryAverage}</dt><dd>${format(average)}</dd></div>` : nothing}
          </dl>` : html`<p role="status">${this.labels.updating}</p>`}
    </section>`;
  }
}

if (!customElements.get('chihiros-fan-temperature-history')) {
  customElements.define('chihiros-fan-temperature-history', FanTemperatureHistory);
}
