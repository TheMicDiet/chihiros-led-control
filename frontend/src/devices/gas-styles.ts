import { css } from 'lit';

export const gasStyles = css`
  .co2-summary {
    display: grid;
    gap: var(--space-tight);
  }
  .co2-summary-state[data-on] { color: var(--instrument); }
  .co2-summary-state {
    font-size: var(--type-target);
    text-wrap: balance;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  .co2-override { gap: var(--space-control); }
  .co2-override > p[role=status] { margin: 0; font-size: var(--type-section); font-weight: var(--weight-emphasis); }
  .override-duration { display: grid; grid-template-columns: 1fr 5rem; align-items: center; gap: 8px; }
  .override-duration input { margin: 0; text-align: center; }
  .override-presets { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: var(--space-tight); }
  .override-presets .opt { padding: 0; font-variant-numeric: tabular-nums; }
`;
