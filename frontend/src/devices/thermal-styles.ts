import { css } from 'lit';

export const thermalStyles = css`
  .schedule-chart-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 12px; }
  .schedule-chart { position: relative; direction: ltr; height: 80px; margin: 8px 4px 22px 62px;
    font-size: var(--type-axis); color: var(--muted); }
  .schedule-chart svg { display: block; width: 100%; height: 100%; overflow: visible; }
  .schedule-chart line, .schedule-chart .setpoint { vector-effect: non-scaling-stroke; }
  .schedule-chart line { stroke: var(--divider-color); stroke-dasharray: 3 4; }
  .schedule-chart .area { fill: var(--instrument); opacity: .09; }
  .schedule-chart .setpoint { fill: none; stroke: var(--instrument); stroke-width: 2.5; stroke-linejoin: round; }
  .schedule-level, .schedule-tick { position: absolute; white-space: nowrap; }
  .schedule-level { right: calc(100% + 10px); transform: translateY(-50%); }
  .schedule-tick { top: calc(100% + 4px); }
  .schedule-now { inset-block: 0; }
  .schedule-now i { position: absolute; width: 8px; height: 8px; border-radius: 50%; transform: translate(-55%, -50%);
    background: var(--instrument); border: 2px solid var(--card-background-color); }
  .draft-actions.actions > .primary { margin-inline-start: auto; }
  .fan-plan { display: grid; gap: var(--space-tight); }
  .fan-plan .schedule-chart { margin-left: 44px; }
  .fan-speed-reading { text-align: end; }
  .fan-speed-reading:only-child { text-align: start; }
  .fan-secondary { display: flex; flex-wrap: wrap; gap: 0 var(--space-section); }
  .fan-secondary .metric { min-height: 44px; margin-block: 0; }
  .fan-secondary .value { font-weight: var(--weight-emphasis); }
  .fan-secondary .unit { font-size: var(--type-meta); margin-inline-start: 2px; }
`;
