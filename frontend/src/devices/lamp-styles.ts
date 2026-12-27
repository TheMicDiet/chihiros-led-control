import { css } from 'lit';

export const lampStyles = css`
  ha-card[data-kind=light] .light-plan:has(.disclosure) { gap: 2px; }
  .daylight { min-width: 0; margin: 4px 0; }
  .lightrow[data-channel] { --tone: var(--channel-color); }
  .daylight-chart { display: block; width: 100%; overflow: visible; }
  .daylight-grid line { stroke: var(--rail, var(--divider-color)); stroke-width: 1; }
  .daylight-grid text { fill: var(--muted, var(--secondary-text-color)); font-size: 11px; font-variant-numeric: tabular-nums; }
  .daylight-series circle { fill: var(--channel-color, var(--instrument)); }
  .daylight-series polyline { fill: none; stroke: var(--channel-color, var(--instrument)); stroke-width: 2.5; stroke-linejoin: round; }
  .daylight-now { stroke: var(--primary-text-color); stroke-width: 1; stroke-dasharray: 3 3; }
  .daylight-key { display: flex; flex-wrap: wrap; gap: 6px 12px; font-size: 13px; }
  .daylight-key span { display: inline-flex; align-items: center; gap: 5px; }
  .daylight-key i { width: 14px; height: 3px; background: var(--channel-color, var(--instrument)); border-radius: 2px; }
`;
