import { css } from 'lit';

export const lampStyles = css`
  .light-draft-actions { flex-wrap: wrap; }
  .light-draft-actions > .actions:has(button.primary) { margin-inline-start: auto; }
  .daylight { min-width: 0; margin: 4px 0; }
  .lightrow[data-channel] { --tone: var(--channel-color); }
  .daylight-chart { display: block; width: 100%; overflow: visible; }
  .daylight-grid line { stroke: var(--rail, var(--divider-color)); stroke-width: 1; }
  .daylight-grid text { fill: var(--muted, var(--secondary-text-color)); font-size: var(--type-axis); }
  .daylight-series circle { fill: var(--channel-color, var(--instrument)); }
  .daylight-series polyline { fill: none; stroke: var(--channel-color, var(--instrument)); stroke-width: 2.5; stroke-linejoin: round; }
  .daylight-now { stroke: var(--primary-text-color); stroke-width: 1; stroke-dasharray: 3 3; }
  .daylight-key { display: flex; flex-wrap: wrap; gap: var(--space-tight) var(--space-group); font-size: var(--type-meta); }
  .daylight-key span { display: inline-flex; align-items: center; gap: 5px; }
  .daylight-key i { width: 14px; height: 3px; background: var(--channel-color, var(--instrument)); border-radius: 2px; }
`;
