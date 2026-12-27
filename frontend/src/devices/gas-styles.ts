import { css } from 'lit';

export const gasStyles = css`
  .co2-summary {
    display: grid;
    gap: 6px;
  }
  .co2-summary-state {
    color: var(--instrument);
    font-size: 22px;
    text-wrap: balance;
    font-weight: 600;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  .co2-summary-next {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 12px;
    justify-content: space-between;
    font-size: 16px;
    font-weight: 600;
  }
  .co2-countdown {
    color: var(--instrument);
    font-variant-numeric: tabular-nums;
  }
  .co2-summary .hint, .co2-safety {
    font-size: 13px;
  }
  .co2-override { gap: 8px; }
  .co2-override > p[role=status] { margin: 0; color: var(--instrument); font-size: 16px;
    font-weight: 600; font-variant-numeric: tabular-nums; }
  .override-duration { display: grid; grid-template-columns: 1fr 5rem; align-items: center; gap: 8px; }
  .override-duration input { margin: 0; text-align: center; }
  .override-presets { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px; }
  .override-presets .opt { padding: 0; font-variant-numeric: tabular-nums; }
  .co2-safety {
    color: var(--muted);
  }
`;
