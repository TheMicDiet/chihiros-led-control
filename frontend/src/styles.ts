import { css } from "lit";

export const styles = css`
  ha-card { padding: 16px; display: flex; flex-direction: column; gap: 14px; }
  h2 { margin: 0; font-size: 18px; font-weight: 600; }
  .head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .grow { flex: 1; min-width: 0; }
  .sub, .hint { margin: 2px 0 0; font-size: 13px; color: var(--secondary-text-color); }
  .note { margin: 0; font-size: 13px; line-height: 1.4; padding: 8px 10px; border-radius: 10px;
    background: var(--secondary-background-color); }
  .warn { margin: 0; font-size: 13px; line-height: 1.4; padding: 8px 10px; border-radius: 10px;
    background: rgba(245, 158, 11, 0.18); color: var(--primary-text-color); border-left: 0; }
  .chip { display: flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 600; padding: 4px 10px;
    border-radius: 999px; white-space: nowrap; }
  .chip i { width: 8px; height: 8px; border-radius: 50%; }
  .chip.ok { background: rgba(22, 163, 74, 0.15); } .chip.ok i { background: #16a34a; }
  .chip.off { background: var(--secondary-background-color); } .chip.off i { background: #64748b; }
  article { border: 1px solid var(--divider-color); border-radius: 14px; padding: 12px; display: flex;
    flex-direction: column; gap: 10px; }
  .row { display: flex; align-items: center; gap: 14px; }
  .ring { position: relative; width: 64px; height: 64px; flex: none; }
  .ring svg { width: 64px; height: 64px; }
  .ring circle { fill: none; stroke-width: 7; }
  .ring .track { stroke: var(--divider-color); }
  .ring .fill { stroke-linecap: round; }
  .ring span { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
    font-size: 14px; font-weight: 700; }
  .info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; font-size: 13px;
    color: var(--secondary-text-color); }
  .info strong { font-size: 16px; color: var(--primary-text-color); margin-right: 8px; }
  .info small { font-size: 12px; }
  button { font: inherit; color: var(--primary-text-color); cursor: pointer; }
  :is(button, input):focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  button:disabled { opacity: .5; cursor: default; }
  .switch { flex: none; width: 46px; height: 28px; border: none; border-radius: 999px; padding: 3px;
    background: var(--disabled-color, #c3cad3); display: flex; justify-content: flex-start; }
  .switch.on { background: var(--primary-color); justify-content: flex-end; }
  .switch i { width: 22px; height: 22px; border-radius: 50%; background: #fff; box-shadow: 0 1px 2px rgba(0,0,0,.25); }
  .actions { display: flex; gap: 8px; }
  .actions button, .icon { min-height: 44px; border: 1px solid var(--divider-color); border-radius: 10px;
    background: var(--card-background-color); font-size: 13px; font-weight: 600; }
  .actions button { flex: 1; padding: 0 6px; white-space: nowrap; font-size: 12.5px; }
  .actions button:first-child { flex: 1.5; }
  .icon { flex: none; width: 44px; display: flex; align-items: center; justify-content: center; }
  .icon svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round;
    stroke-linejoin: round; }
  fieldset { border: none; margin: 0; padding: 0; }
  legend, label { font-size: 13px; font-weight: 600; color: var(--secondary-text-color); }
  legend { padding: 0; margin-bottom: 8px; }
  label { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  input { min-height: 44px; box-sizing: border-box; width: 100%; border: 1px solid var(--divider-color);
    border-radius: 10px; padding: 0 10px; font: inherit; font-size: 15px; color: var(--primary-text-color);
    background: var(--card-background-color); }
  input:disabled { opacity: .5; }
  .seg { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; padding: 4px;
    border-radius: 12px; background: var(--secondary-background-color); }
  .seg .opt { min-height: 40px; border: none; border-radius: 9px; background: transparent; font-size: 13px;
    font-weight: 600; }
  .seg .opt.sel { background: var(--card-background-color); color: var(--primary-color);
    box-shadow: 0 1px 2px rgba(0,0,0,.15); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .chips .opt { min-height: 36px; padding: 0 12px; border-radius: 999px; border: 1px solid var(--divider-color);
    background: var(--card-background-color); font-size: 13px; }
  .chips .opt.sel { border-color: var(--primary-color); color: var(--primary-color); font-weight: 600; }
  .weekdays { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 4px; }
  .weekdays button { min-height: 44px; padding: 0; border: 1px solid var(--divider-color);
    border-radius: 9px; background: var(--card-background-color); font-size: 13px; }
  .weekdays button[aria-pressed="true"] { border-color: var(--primary-color);
    background: var(--secondary-background-color); font-weight: 650; }
  .weekdays button[aria-disabled="true"] { cursor: default; }
  .grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .grid3 { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 80px; gap: 8px; }
  .slot { display: grid; grid-template-columns: 20px minmax(0, 1fr) minmax(0, 1fr); gap: 8px; align-items: end; }
  .slot b { padding-bottom: 12px; }
  .switchrow, .lightrow { display: flex; align-items: center; gap: 12px; }
  .switchrow strong, .lightrow strong { display: block; font-size: 14px; }
  .switchrow span, .lightrow span { display: block; font-size: 13px; color: var(--secondary-text-color); }
  .lightrow input[type="range"] { flex: 1.4; min-height: 44px; border: none; padding: 0; background: transparent;
    accent-color: #eab308; }
  .actions button.active { border-color: var(--primary-color); color: var(--primary-color); }
  .actions svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round;
    vertical-align: -3px; }
  .big { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .big .value { font-size: 44px; font-weight: 600; line-height: 1; }
  .big .unit { font-size: 18px; margin-left: 4px; color: var(--secondary-text-color); }
  .stepper { display: flex; align-items: center; gap: 8px; text-align: center; }
  .stepper small { display: block; font-size: 12px; color: var(--secondary-text-color); }
  .stepper strong { font-size: 16px; }
  .timeline .bar { position: relative; height: 28px; border-radius: 8px; background: var(--secondary-background-color);
    overflow: hidden; }
  .timeline .seg-on { position: absolute; top: 0; bottom: 0; display: flex; align-items: center; justify-content: center;
    font-size: 12px; font-weight: 600; color: #fff; white-space: nowrap; overflow: hidden; }
  .timeline .now { position: absolute; top: -2px; bottom: -2px; width: 2px; background: var(--primary-text-color); }
  .timeline .hours { display: flex; justify-content: space-between; font-size: 11px; margin-top: 4px;
    color: var(--secondary-text-color); }
  .grid3 .rowlabel, .grid2 .rowlabel { grid-column: 1 / -1; font-size: 13px; margin-top: 4px; }
  .lightrow input[type="range"]:disabled { opacity: .35; }
  .meter .meterhead { display: flex; justify-content: space-between; font-size: 13px; color: var(--secondary-text-color); }
  .meter .meterhead strong { color: var(--primary-text-color); }
  .meter .track { height: 8px; border-radius: 4px; margin-top: 6px; background: var(--secondary-background-color); overflow: hidden; }
  .meter .track i { display: block; height: 100%; background: #ea580c; border-radius: 4px; }
`;
