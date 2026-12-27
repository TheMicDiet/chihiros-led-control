import { css } from 'lit';

export const thermalStyles = css`
  .fan-readings { align-items: end; flex-wrap: wrap; column-gap: 20px; row-gap: 10px; }
  .fan-readings > :not(.fan-secondary) { order: -2; flex: 1 1 45%; }
  .fan-readings .fan-speed-reading { order: -1; text-align: end; flex: 0 1 42%; }
  .fan-readings .fan-speed-reading .value { font-size: 26px; }
  .fan-secondary { flex: 1 1 72px; min-width: 0; }
  .fan-secondary .hint { display: block; text-wrap: balance; margin-bottom: 4px; }
  .fan-secondary .value, .fan-speed-reading strong { font-size: 16px; font-weight: 600; line-height: 1.2; }
  .fan-secondary .unit { font-size: 13px; margin-inline-start: 2px; }
  .fan-secondary .metric { text-align: start; max-width: calc(100% + 12px); }
  .fan-speed-reading strong { display: block; }
  .thermal-comparison { padding: 2px 3px 0; }
  .thermal-comparison-rail { position: relative; height: 3px; margin: 8px 4px; background: var(--rail); }
  .thermal-actual, .thermal-target { position: absolute; top: 50%; transform: translate(-50%, -50%); }
  .thermal-actual { width: 10px; height: 10px; border-radius: 50%; background: var(--instrument, var(--accent-ink)); }
  .thermal-target { width: 3px; height: 16px; background: var(--primary-text-color); }
  .thermal-comparison-labels { display: flex; justify-content: space-between; gap: 8px; color: var(--muted); font-size: 13px; }
`;
