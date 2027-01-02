import { LitElement, css, html, nothing, svg, type PropertyValues } from 'lit';
import type { HomeAssistant } from '../ha';
import type { Messages } from '../strings';
import { controlStates } from '../styles';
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

class TemperatureHistory extends LitElement {
  static properties = {
    view: { attribute: false }, entity: { type: String }, unit: { type: String }, labels: { attribute: false },
    result: { state: true }, failed: { state: true },
  };

  static styles = css`
    :host { display: block; }
    summary { min-height: 44px; align-content: center; cursor: pointer; font-weight: var(--weight-emphasis); }
    summary:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
    p { margin: 8px 0 0; font-size: var(--type-meta); color: var(--muted); }
    .plot { margin-top: var(--space-control); }
    .axis { display: flex; justify-content: space-between; gap: var(--space-control); margin-top: var(--space-tight);
      color: var(--muted); font-size: var(--type-axis); }
    svg { display: block; width: 100%; height: 82px; overflow: visible; }
    polygon { fill: var(--instrument); opacity: .09; }
    line { stroke: var(--divider-color); }
    polyline { fill: none; stroke: var(--instrument, var(--accent-ink)); stroke-width: 2.5;
      stroke-linecap: round; stroke-linejoin: round; vector-effect: non-scaling-stroke; }
    circle { fill: var(--instrument, var(--accent-ink)); }
    dl { display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--space-control); margin: var(--space-control) 0 0; }
    dl div { display: flex; align-items: baseline; flex-wrap: wrap; gap: var(--space-tight); }
    dt { color: var(--muted); font-size: var(--type-meta); }
    dd { margin: 0; font-weight: var(--weight-emphasis); }
    button { min-height: 44px; color: var(--accent-ink); background: transparent; border: 0;
      border-radius: 8px; padding: 4px 6px; margin-inline: -6px;
      font: inherit; font-weight: var(--weight-emphasis); cursor: pointer; }
    button:focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }
    ${controlStates}
  `;

  private home?: HomeAssistant;
  get hass(): HomeAssistant | undefined { return this.home; }
  set hass(value: HomeAssistant | undefined) {
    const previous = this.home;
    const reconnected = previous?.connected === false && value?.connected === true;
    const formattingChanged = (previous?.locale?.language || previous?.language) !== (value?.locale?.language || value?.language)
      || previous?.locale?.number_format !== value?.locale?.number_format
      || previous?.locale?.time_zone !== value?.locale?.time_zone
      || previous?.config?.time_zone !== value?.config?.time_zone;
    this.home = value;
    if (formattingChanged) this.requestUpdate();
    if (reconnected && this.isConnected && this.open) {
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
  private open = false;

  connectedCallback(): void {
    super.connectedCallback();
    if (this.open) {
      this.startTimer();
      if (this.hasUpdated) void this.load();
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.stopTimer();
    this.generation++;
  }

  private startTimer(): void {
    if (this.timer === undefined) {
      this.timer = window.setInterval(() => void this.load(), HOUR / 12);
    }
  }

  private stopTimer(): void {
    window.clearInterval(this.timer);
    this.timer = undefined;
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
    if (!this.open || !this.hass || !this.entity) return;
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
    if (!this.open) {
      return html`<details @toggle=${this.onToggle}>
        <summary>${this.labels.fanHistory}</summary>
      </details>`;
    }
    const points = (this.result?.points ?? []).filter((point): point is Statistic & { mean: number } =>
      typeof point.mean === 'number' && Number.isFinite(point.mean));
    const minimums = points.map((point) => point.min).filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    const maximums = points.map((point) => point.max).filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
    const low = minimums.length ? Math.min(...minimums) : undefined;
    const high = maximums.length ? Math.max(...maximums) : undefined;
    const average = points.length ? points.reduce((sum, point) => sum + point.mean, 0) / points.length : undefined;
    const format = (value: number) => `${this.view.fmt(value, 1)} ${this.unit}`;
    const minMean = Math.min(...points.map((point) => point.mean));
    const maxMean = Math.max(...points.map((point) => point.mean));
    // Keep small fluctuations legible without magnifying sensor noise into a dramatic swing.
    const padding = Math.max((maxMean - minMean) * 0.1, 0.5);
    const floor = minMean - padding;
    const ceiling = maxMean + padding;
    const end = this.result?.end ?? 0;
    const start = this.result?.start ?? 0;
    const groups: { x: number; y: number; time: number }[][] = [];
    for (const point of points) {
      const current = { x: Math.max(0, Math.min(300, (point.start + HOUR / 2 - start) / DAY * 300)),
        y: 95 - (point.mean - floor) / (ceiling - floor) * 90, time: point.start };
      const group = groups[groups.length - 1];
      if (!group || current.time - group[group.length - 1].time > HOUR) groups.push([current]);
      else group.push(current);
    }
    return html`<details ?open=${this.open} @toggle=${this.onToggle}>
      <summary>${this.labels.fanHistory}</summary>
      <section aria-label=${this.labels.fanHistory}>
      ${this.failed ? html`<p role="status">${this.labels.fanHistoryUnavailable}</p>` : this.result && !points.length
        ? html`<p>${this.labels.fanHistoryEmpty} ${this.labels.fanHistoryHint}</p>
          <button type="button" @click=${() => this.view.moreInfo(this.entity)}>${this.labels.fanHistoryOpenSensor}</button>` : points.length ? html`
          <div class="plot">
          <svg viewBox="0 0 300 100" preserveAspectRatio="none" role="img"
            aria-label=${`${this.labels.fanHistory}. ${points.map((point) => `${this.view.formatTime(point.start)}: ${format(point.mean)}`).join('; ')}`}>
            <line x1="0" y1="95" x2="300" y2="95"></line>
            ${groups.map((group) => {
              const first = group[0];
              const last = group[group.length - 1];
              const path = group.map((point) => `${point.x},${point.y}`).join(' ');
              return svg`${group.length > 1 ? svg`<polygon points=${`${first.x},95 ${path} ${last.x},95`} />
                <polyline points=${path} />` : nothing}
                <circle cx=${last.x} cy=${last.y} r="3" />`;
            })}
          </svg>
          <div class="axis" aria-hidden="true"><span>${this.view.formatTime(start)}</span>
            <span>${this.view.formatTime(start + DAY / 2)}</span><span>${this.view.formatTime(end)}</span></div>
          </div>
          <dl>
            ${low !== undefined ? html`<div><dt>${this.labels.fanHistoryMin}</dt><dd>${format(low)}</dd></div>` : nothing}
            ${high !== undefined ? html`<div><dt>${this.labels.fanHistoryMax}</dt><dd>${format(high)}</dd></div>` : nothing}
            ${average !== undefined ? html`<div><dt>${this.labels.fanHistoryAverage}</dt><dd>${format(average)}</dd></div>` : nothing}
          </dl>` : html`<p role="status">${this.labels.updating}</p>`}
      </section>
    </details>`;
  }

  private readonly onToggle = (event: Event) => {
    const nextOpen = (event.currentTarget as HTMLDetailsElement).open;
    if (nextOpen === this.open) return;
    this.open = nextOpen;
    if (this.open) {
      this.startTimer();
      void this.load();
    } else {
      this.stopTimer();
      this.generation++;
    }
    this.requestUpdate();
  };
}

if (!customElements.get('chihiros-temperature-history')) {
  customElements.define('chihiros-temperature-history', TemperatureHistory);
}
