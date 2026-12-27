import { css } from 'lit';

export const thermalStyles = css`
  .schedule-chart-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 12px; }
  .schedule-chart-head h3 { font-size: 14px; }
  .schedule-chart { position: relative; direction: ltr; height: 80px; margin: 8px 4px 22px 62px;
    font-size: 12px; color: var(--muted); }
  .schedule-chart svg { display: block; width: 100%; height: 100%; overflow: visible; }
  .schedule-chart line, .schedule-chart .setpoint { vector-effect: non-scaling-stroke; }
  .schedule-chart line { stroke: var(--divider-color); stroke-dasharray: 3 4; }
  .schedule-chart .area { fill: var(--instrument); opacity: .09; }
  .schedule-chart .setpoint { fill: none; stroke: var(--instrument); stroke-width: 2.5; stroke-linejoin: round; }
  .schedule-level, .schedule-tick { position: absolute; white-space: nowrap; }
  .schedule-level { right: calc(100% + 10px); transform: translateY(-50%); }
  .schedule-tick { top: calc(100% + 4px); }
  .schedule-now { position: absolute; inset-block: 0; border-left: 1px dashed var(--primary-text-color); }
  .schedule-now i { position: absolute; width: 8px; height: 8px; border-radius: 50%; transform: translate(-55%, -50%);
    background: var(--instrument); border: 2px solid var(--card-background-color); }
  .fan-plan { display: grid; gap: 4px; font-size: 14px; }
  .fan-plan .schedule-chart { margin-left: 44px; }
  .fan-readings { align-items: end; }
  .fan-speed-reading { text-align: end; }
  .fan-speed-reading:only-child { text-align: start; }
  .fan-speed-reading .hint, .fan-speed-reading strong { display: block; }
  .fan-readings .fan-speed-reading .value { font-size: 26px; }
  .fan-secondary { display: flex; flex-wrap: wrap; gap: 8px 20px; }
  .fan-secondary .metric { font-size: 13px; min-height: 24px; }
  .fan-secondary .metric .hint { display: inline; }
  .fan-secondary .value { font-weight: 600; }
  .fan-secondary .unit { margin-inline-start: 2px; }
`;
