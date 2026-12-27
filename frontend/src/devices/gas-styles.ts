import { css } from 'lit';

export const gasStyles = css`
  .co2-summary {
    display: grid;
    gap: 6px;
  }
  .co2-status-row {
    display: flex;
    align-items: center;
    min-width: 0;
  }
  .co2-help {
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: transparent;
    color: var(--muted);
  }
  .co2-help > svg { width: 18px; height: 18px; }
  .co2-summary-state[data-on] { color: var(--instrument); }
  .co2-summary-state {
    font-size: 22px;
    text-wrap: balance;
    font-weight: 600;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  .co2-summary-next {
    font-size: 16px;
    font-weight: 600;
  }
  .co2-override { gap: 8px; }
  .co2-override > p[role=status] { margin: 0; font-size: 16px;
    font-weight: 600; font-variant-numeric: tabular-nums; }
  .override-duration { display: grid; grid-template-columns: 1fr 5rem; align-items: center; gap: 8px; }
  .override-duration input { margin: 0; text-align: center; }
  .override-presets { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px; }
  .override-presets .opt { padding: 0; font-variant-numeric: tabular-nums; }
`;
