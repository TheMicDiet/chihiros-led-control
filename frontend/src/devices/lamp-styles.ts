import { css } from 'lit';

export const lampStyles = css`
  .daylight { min-width: 0; margin: 6px 0; }
  .master-lightrow { --tone: var(--instrument); }
  .master-lightrow output { color: var(--instrument); }
  .daylight-chart { display: block; width: 100%; overflow: visible; }
  .daylight-grid line { stroke: var(--rail, var(--divider-color)); stroke-width: 1; }
  .daylight-grid text { fill: var(--muted, var(--secondary-text-color)); font-size: 11px; font-variant-numeric: tabular-nums; }
  .daylight-series circle { fill: var(--channel-color, var(--instrument)); }
  .daylight-series polyline { fill: none; stroke: var(--channel-color, var(--instrument)); stroke-width: 2.5; stroke-linejoin: round; }
  .daylight-now { stroke: var(--primary-text-color); stroke-width: 1; stroke-dasharray: 3 3; }
  .daylight-meta { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px 16px;
    color: var(--muted, var(--secondary-text-color)); font-size: 13px; font-variant-numeric: tabular-nums; }
  .daylight-key { display: flex; flex-wrap: wrap; gap: 6px 12px; color: var(--primary-text-color); }
  .daylight-key span { display: inline-flex; align-items: center; gap: 5px; }
  .daylight-key i { width: 14px; height: 3px; background: var(--channel-color, var(--instrument)); border-radius: 2px; }
`;
