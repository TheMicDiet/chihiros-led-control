import { css } from "lit";

export const styles = css`
  ha-card {
    container-type: inline-size;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    line-height: 1.4;
    overflow-wrap: anywhere;
    font-variant-numeric: tabular-nums;
    --selection: color-mix(in srgb, var(--primary-color) 18%, var(--card-background-color));
    --muted: color-mix(in srgb, var(--secondary-text-color) 70%, var(--primary-text-color));
    --accent-ink: color-mix(in srgb, var(--primary-color) 38%, var(--primary-text-color));
    --error-ink: color-mix(in srgb, var(--error-color) 60%, var(--primary-text-color));
    --rail: color-mix(in srgb, var(--primary-text-color) 14%, var(--card-background-color));
  }
  h2, h3 { margin: 0; font-size: 18px; font-weight: 600; }
  h3 { font-size: 16px; }
  .head, .row, .switchrow, .stepper, .big { display: flex; align-items: center; gap: 10px; }
  .metric { border: 0; background: transparent; padding: 4px 6px; margin: -4px -6px; border-radius: 10px;
    text-align: start; transition: background-color 120ms ease; }
  .metric:hover { background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
  .metric:active { background: color-mix(in srgb, var(--primary-text-color) 12%, transparent); }
  .metric .hint { display: block; }
  .grow { flex: 1; min-width: 0; }
  .sub, .hint, .offline { margin: 2px 0 0; font-size: 13px; color: var(--muted); }
  .receipt { position: sticky; bottom: 0; align-self: center; padding: 6px 12px; border-radius: 9px;
    background: var(--primary-text-color); color: var(--card-background-color); font-size: 13px;
    font-weight: 500; text-align: center; pointer-events: none; }
  .receipt:empty { position: absolute; padding: 0; }
  .expand[aria-expanded=true] svg { transform: rotate(180deg); }
  ha-card[compact] { padding: 8px 12px 12px; gap: 6px; }
  ha-card[compact] :is(article, .light-plan) { gap: 6px; }
  ha-card[compact] article + article { padding-top: 8px; }
  ha-card[compact] .lightrow { margin-top: 0; }
  ha-card[compact] .info { gap: 0; }
  ha-card[compact] .ring { width: 48px; }
  ha-card[compact] .ring span { font-size: 12px; }
  ha-card[compact] .dose-status > :last-child:not(:only-child), ha-card[compact] .power-presets { display: none; }
  .offline { font-weight: 600; color: var(--primary-text-color); }
  .offline::before { content: ''; display: inline-block; width: 8px; height: 8px; margin-inline-end: 6px;
    border-radius: 50%; background: var(--warning-color); }
  .note, .warn { margin: 0; font-size: 13px; padding: 9px 12px; border-radius: 9px;
    background: var(--secondary-background-color); }
  .warn { background: color-mix(in srgb, var(--warning-color, #e99a08) 18%, transparent); }
  article, .settings-section { display: flex; flex-direction: column; gap: 12px; }
  article + article, .settings-section, .lightrow + .switchrow {
    border-top: 1px solid var(--divider-color); padding-top: 12px; margin-top: 2px;
  }
  .ring { position: relative; width: 60px; flex: none; }
  .ring svg { display: block; width: 100%; }
  .ring circle { fill: none; stroke-width: 7; }
  .ring .track { stroke: var(--divider-color); }
  .ring .fill { stroke-linecap: round; }
  .ring span { position: absolute; inset: 0; display: grid; place-items: center; font-size: 14px; font-weight: 650; }
  .info { min-width: 0; display: flex; flex-direction: column; gap: 3px; font-size: 13px;
    color: var(--muted); text-wrap: pretty; }
  .info .warn { color: var(--primary-text-color); font-weight: 600; padding: 4px 8px; }
  .next-event { margin: 0; color: var(--primary-text-color); font-size: 14px; font-weight: 600; }
  .dose-status { display: flex; flex-wrap: wrap; column-gap: 12px; }
  .info strong { font-size: 16px; color: var(--primary-text-color); margin-inline-end: 8px; }
  .info small { font-size: 12px; white-space: nowrap; }

  button { font: inherit; color: var(--primary-text-color); cursor: pointer; min-width: 0; }
  input[aria-invalid=true] { border-color: var(--error-color); }
  .field-error { color: var(--error-ink); font-size: 13px; font-weight: 600; }
  :is(.grid2, .grid3, .slot, .dose-window):has(.field-error) { align-items: start; }
  input { caret-color: var(--accent-ink); }
  input::placeholder { color: var(--muted); opacity: 1; }
  ::selection { background: var(--selection); color: var(--primary-text-color); }
  :is(button, input, select, summary, [tabindex]) { scroll-margin-block-start: 72px; }
  :is(button, input, select, summary, [tabindex]):focus-visible {
    outline: 2px solid var(--accent-ink); outline-offset: 2px;
  }
  :is(button, input, select):disabled { opacity: .5; cursor: default; }
  .switch { flex: none; width: 46px; height: 44px; padding: 0; border: 0; background: none;
    display: grid; align-content: center; border-radius: 10px; }
  .switch i { display: block; padding: 3px; border-radius: 18px; background: var(--disabled-color, #98a1ac); }
  .switch i::after { content: ''; display: block; width: 22px; height: 22px; border-radius: 50%;
    background: #fff; box-shadow: 0 1px 2px rgb(0 0 0 / 25%); }
  .switch[aria-checked=true] i { background: var(--primary-color); }
  .switch[aria-checked=true] i::after { transform: translateX(18px); }
  @media (prefers-reduced-motion: no-preference) {
    .switch i::after { transition: transform 160ms ease-out; }
  }
  .actions { display: flex; gap: 8px; }
  .actions button, .icon { min-height: 44px; border: 1px solid var(--divider-color); border-radius: 10px;
    background: var(--card-background-color); font-size: 13px; font-weight: 600; }
  .actions button:not(.icon) { flex: 1; padding: 6px 8px; }
  .actions button.primary { flex-grow: 1.5; }
  .actions button[data-settings-trigger] {
    display: flex; align-items: center; justify-content: center; gap: 8px;
    color: var(--accent-ink); border-color: transparent; background: transparent;
  }
  .actions button[data-settings-trigger]::after {
    content: ''; flex: none; width: 6px; height: 6px; border: solid currentColor;
    border-width: 2px 2px 0 0; transform: rotate(45deg);
  }
  .actions button[data-settings-trigger]:only-child { justify-content: space-between; padding-inline: 0 8px; }
  .icon { flex: none; width: 44px; display: grid; place-items: center; }
  .channel-settings { display: grid; flex: 1; grid-template-columns: auto minmax(0, 1fr);
    align-items: center; column-gap: 10px; text-align: start; padding: 0; border: 0; border-radius: 10px;
    background: transparent; }
  :is(.icon, .channel-settings-cue, .sub) > svg { flex: none; width: 20px; height: 20px; fill: none;
    stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .tune { border: 0; background: transparent; }
  .nav-label, .channel-settings-cue, .sub:has(svg) { display: flex; align-items: center; gap: 5px; }
  .nav-label, .channel-settings-cue { color: var(--accent-ink); font-weight: 600; }
  .nav-label { width: auto; padding: 4px; max-width: 42%; justify-content: center; }
  .channel-settings-cue svg, .sub svg { width: 16px; height: 16px; }
  .head:has([data-settings-back]) { border-bottom: 1px solid var(--divider-color); padding-bottom: 10px; }
  @container (max-width: 315px) {
    .head { gap: 6px; }
    .head:has(.expand):has(.switch) { flex-wrap: wrap; }
    .head:has(.expand):has(.switch) .grow { flex-basis: 100%; }
    .nav-label { flex-direction: column; font-size: 12px; gap: 2px; min-width: 44px; }
  }
  /* The fallback keeps white text above 4.5:1 even with a white accent. */
  .actions .primary { color: #fff; background: #304757;
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, black);
    border-color: transparent; font-size: 14px; }
  @supports (color: contrast-color(black)) and (color: color(from red srgb r g b / 1)) {
    .actions .primary {
      --action-fill: color-mix(in srgb, color(from var(--primary-color, #03a9f4) srgb r g b / 1) 72%, black);
      background: var(--action-fill);
      color: contrast-color(var(--action-fill));
    }
  }
  .text-action { align-self: flex-end; max-width: 100%; min-height: 44px; padding: 6px 8px;
    border: 0; border-radius: 9px; background: transparent; font-size: 13px;
    text-decoration: underline; text-underline-offset: 3px; overflow-wrap: anywhere; }
  .stack { display: flex; flex-direction: column; gap: 12px; }
  .disclosure summary { min-height: 44px; align-content: center; cursor: pointer; font-weight: 600; }
  .disclosure .stack { padding-bottom: 4px; }
  .device-tools { border-top: 1px solid var(--divider-color); padding-top: 8px; }
  .device-tools > summary .hint { display: block; margin-inline-start: 1.25em; font-weight: 400; }
  .device-tools > .stack { padding-top: 12px; }
  .draft-actions { position: sticky; bottom: 0; z-index: 1;
    display: flex; gap: 8px; padding: 10px 0 max(8px, env(safe-area-inset-bottom));
    border-top: 1px solid var(--divider-color); background: var(--card-background-color); }
  .draft-actions:not(.actions) { flex-direction: column; }
  .draft-actions > strong { font-size: 16px; }
  .draft-actions > .hint { margin: 0; }
  @media (hover: hover) {
    button:not(.switch, .channel-settings, :disabled):hover {
      box-shadow: inset 0 0 0 24px color-mix(in srgb, currentColor 7%, transparent);
    }
    .channel-settings:hover .channel-settings-cue { text-decoration: underline; text-underline-offset: 3px; }
    .actions .primary:not(:disabled):hover { box-shadow: inset 0 0 0 2px color-mix(in srgb, currentColor 30%, transparent); }
  }
  fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
  legend, label { font-size: 13px; font-weight: 600; color: var(--muted); }
  fieldset:has(label) > legend { font-size: 14px; color: var(--primary-text-color); }
  legend { padding: 0; margin-bottom: 8px; }
  label { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
  input, select { box-sizing: border-box; min-height: 44px; min-width: 0; width: 100%; color: var(--primary-text-color);
    background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: 10px;
    padding: 0 10px; font: inherit; font-size: 16px; }
  .seg, .weekdays { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; }
  .seg { padding: 4px; border-radius: 12px; background: var(--secondary-background-color); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .channel-colors { display: grid; grid-template-columns: repeat(auto-fit, minmax(44px, 1fr)); gap: 4px; }
  .channel-colors button { display: grid; place-items: center; }
  .channel-colors button::before { content: ''; width: 23px; height: 23px; border-radius: 50%;
    background: var(--swatch); border: 1px solid var(--secondary-text-color); }
  .channel-colors button[aria-pressed=true] { border-color: var(--primary-text-color);
    box-shadow: inset 0 0 0 1px var(--primary-text-color); }
  .weekdays { grid-template-columns: repeat(7, minmax(0, 1fr)); }
  @container (width < 332px) {
    .weekdays { grid-template-columns: repeat(auto-fit, minmax(min(100%, max(44px, 22%)), 1fr)); }
  }
  .opt, .weekdays button { min-height: 44px; padding: 0; border: 1px solid var(--divider-color);
    border-radius: 9px; background: var(--card-background-color); font-size: 13px; }
  .chips .opt { padding: 0 16px; }
  .mode-picker > .hint { display: block; margin: 0 0 6px; font-size: 13px; }
  .mode-picker .chips { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  :is(.mode-picker, .power-presets) .opt:not(.sel) {
    background: var(--secondary-background-color); border-color: transparent; font-weight: 500;
  }
  .mode-picker .chips:has(.opt:nth-child(3):last-child) { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .mode-picker .opt { padding: 6px 8px; text-wrap: balance; }
  .tab-dot { display: inline-block; width: 7px; height: 7px; margin-inline-start: 6px; border-radius: 50%;
    background: var(--warning-color, #d97706); vertical-align: middle; }
  .power-presets { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
  .power-presets .opt { padding: 6px 8px; text-align: center; }
  .override-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .override-actions .primary { grid-column: 1 / -1; }
  .light-plan { display: grid; gap: 10px; font-size: 14px; }
  .scene-levels { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 8px; align-items: end; }
  @container (max-width: 355px) {
    .scene-levels:has(:nth-child(4)) { grid-auto-flow: row; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  .light-plan > div:has(.timeline) { order: -1; }
  .light-plan .disclosure summary { font-weight: 500; }
  .light-plan .timeline { margin-top: 6px; }
  .curve-chart { display: block; width: 100%; background: var(--secondary-background-color);
    border-radius: 10px; user-select: none; }
  .curve-chart[role=slider] { cursor: crosshair; touch-action: pan-y; }
  @media (pointer: coarse) {
    .curve-chart:not(:focus-visible) + #curve-keyboard-help { display: none; }
  }
  .curve-grid line { stroke: var(--divider-color); }
  .curve-grid text { fill: var(--secondary-text-color); font-size: 13px; }
  .curve-cursor { stroke: var(--primary-text-color); stroke-width: 1.5; stroke-dasharray: 4 3; }
  .curve-series, .curve-slider { --channel-color: var(--primary-text-color); }
  [data-channel="red"] { --channel-color: #da4a57; }
  [data-channel="green"] { --channel-color: #32904f; }
  [data-channel="blue"] { --channel-color: #4987dc; }
  [data-channel="warm"] { --channel-color: #bd7d19; }
  [data-channel="white"] { --channel-color: #8893a1; }
  .curve-series polyline { fill: none; stroke: var(--channel-color); stroke-width: 2; pointer-events: none; }
  .curve-series circle { fill: var(--card-background-color); stroke: var(--channel-color); stroke-width: 2; }
  .curve-selection { display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 12px; align-items: end; }
  .curve-sliders { display: grid; gap: 4px; }
  .curve-slider { display: grid; grid-template-columns: minmax(3.2em, 1fr) minmax(0, 3fr) 4ch;
    align-items: center; gap: 8px; --tone: var(--channel-color); }
  .curve-slider output { text-align: end; color: var(--primary-text-color); }
  article .field-error { margin: 0; }
  .co2-summary { display: grid; gap: 4px; font-size: 14px; }
  .co2-summary-state { font-size: 20px; line-height: 1.3; }
  .co2-summary-next { font-size: 16px; }
  .co2-period .icon { width: 44px; }
  .co2-period .switchrow { gap: 14px; }
  .co2-period .field-error { margin: 0; }
  @container (max-width: 230px) {
    .co2-period .grid2 { grid-template-columns: minmax(0, 1fr); }
  }
  .heater-saved { font-size: 14px; }
  .heater-saved p { margin: 4px 0; }
  .schedule-active { margin: 0; color: var(--primary-text-color); }
  .schedule-active > strong { font-size: 16px; }
  ha-card:has(.draft-actions) :is(input, select, button, summary, [tabindex]) { scroll-margin-block-end: 14rem; }
  @media (max-height: 480px) {
    .draft-actions { position: static; }
  }
  .heater-more-actions summary { cursor: pointer; min-block-size: 44px; align-content: center; }
  .heater-more-actions .actions { margin-block-start: 4px; }
  .day-owner { display: block; font-size: 12px; color: var(--secondary-text-color); }
  .day-notice:empty { margin: 0; }
  .seg .opt { background: transparent; border-color: transparent; overflow-wrap: anywhere; }
  .opt.sel, .weekdays button[aria-pressed=true] { border-color: var(--accent-ink); background: var(--selection); font-weight: 650; }
  @media (forced-colors: active) {
    .opt.sel, .weekdays button[aria-pressed=true] { outline: 2px solid Highlight; outline-offset: -4px; }
    .switch i { border: 1px solid ButtonText; }
    .switch i::after { background: ButtonText; }
  }
  .seg .opt.sel { background: var(--card-background-color); }
  .weekdays button[aria-disabled=true] { cursor: default; }
  .grid2, .grid3, .slot, .dose-window { display: grid; align-items: end; gap: 10px; }
  .grid2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid3 { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 80px; gap: 8px; }
  .slot, .dose-window { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 8px; }
  .slot:has(button) { grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr) 44px; }
  .dose-window label:nth-child(3) { grid-column: 1 / -1; }
  .dose-window:has(button) label:nth-child(3) { grid-column: 1; }
  .dose-window button { justify-self: end; }
  :is(.slot, .dose-window) + :is(.actions, .slot, .dose-window) { margin-top: 10px; }
  .dose-window + .dose-window { padding-top: 12px; border-top: 1px solid var(--divider-color); }
  @container (min-width: 344px) {
    .dose-window:not(:has(button)) { grid-template-columns: repeat(2, minmax(0, 1fr)) 64px; }
    .dose-window:not(:has(button)) label:nth-child(3) { grid-column: auto; }
  }
  .dose-preview { display: grid; gap: 6px; font-size: 14px; }
  .dose-times { display: flex; flex-wrap: wrap; gap: 4px 16px; }
  .dose-times span { white-space: nowrap; }
  .dose-preview summary { cursor: pointer; line-height: 44px; }
  .seg + .hint { margin-top: 8px; }
  @container (max-width: 430px) {
    .seg { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @container (min-width: 410px) {
    .dose-window { grid-template-columns: repeat(2, minmax(0, 1fr)) 80px auto; }
    .dose-window label:nth-child(3), .dose-window:has(button) label:nth-child(3) { grid-column: auto; }
  }
  .rowlabel { grid-column: 1 / -1; font-size: 14px; margin-top: 4px; }
  .period-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; grid-column: 1 / -1; }
  fieldset .period-head { margin-bottom: 8px; }
  .period-head .rowlabel, .period-head legend { margin: 0; }
  .period-head > :first-child { margin-inline-end: auto; }
  .period-actions { display: flex; gap: 8px; }
  .period-conflict { grid-column: 1 / -1; margin: 0; }
  .ramp-preview-heading, .ramp-times { display: flex; justify-content: space-between; gap: 8px; }
  .ramp-times { font-size: 12px; color: var(--muted); }
  .ramp-graph { position: relative; height: 80px; margin: 18px 10px 14px; }
  .ramp-graph svg { display: block; width: 100%; height: 100%; overflow: visible; }
  .ramp-graph polygon { fill: var(--selection); }
  .ramp-graph svg > polyline { fill: none; stroke: var(--primary-color); stroke-width: 2; }
  .ramp-graph :is(polyline, path) { vector-effect: non-scaling-stroke; }
  .ramp-graph[data-multi] { height: 110px; margin: 24px 10px 16px 46px; }
  .ramp-graph[data-multi] + .ramp-times { margin-inline-start: 30px; }
  .ramp-tick { position: absolute; right: calc(100% + 10px); transform: translateY(-50%); white-space: nowrap;
    font-size: 12px; color: var(--muted); }
  .ramp-grid { stroke: var(--divider-color); }
  .ramp-guides { stroke: var(--primary-color); stroke-dasharray: 4 3; }
  .scene-levels [data-channel]::before { content: ''; display: inline-block; width: 10px; height: 10px;
    margin-inline-end: 5px; border-radius: 50%; background: var(--channel-color, currentColor); }
  .switchrow strong { display: block; font-size: 14px; }
  .switchrow span { display: block; font-size: 13px; color: var(--muted); }
  .lightrow { display: grid; grid-template-columns: minmax(64px, 22%) minmax(0, 1fr) minmax(4ch, max-content);
    align-items: center; gap: 12px; min-height: 44px; font-size: 14px; }
  .lightrow + .lightrow, .switchrow + .lightrow { margin-top: -12px; }
  .master-lightrow { grid-template-columns: minmax(0, 1fr) 5ch; row-gap: 0; }
  .master-lightrow label { grid-column: 1; }
  .master-lightrow output { grid-area: 1 / 2; font-size: 16px; }
  .master-lightrow input { grid-column: 1 / -1; }
  .lightrow label { color: inherit; font-size: 14px; font-weight: 500; }
  .lightrow output { text-align: end; font-weight: 600; white-space: nowrap; }
  @container (max-width: 265px) {
    .grid2:has(input[type=time]), .grid3:has(input[type=time]), .dose-window, .slot:has(button) {
      grid-template-columns: minmax(0, 1fr);
    }
    .slot:has(button) button { justify-self: end; }
    .curve-selection { grid-template-columns: minmax(0, 1fr); }
  }
  input[type=range] {
    --fill: var(--tone, var(--primary-color));
    --track: linear-gradient(to right, var(--fill) var(--level, 0%), var(--rail) var(--level, 0%));
    appearance: none; margin: 0; padding: 0; border: 0; background: transparent; cursor: pointer;
  }
  .lightrow.muted input[type=range] { --tone: var(--secondary-text-color); }
  .ramp-graph .ramp-handle { position: absolute; transform: translateY(-50%); touch-action: none;
    cursor: ew-resize; --track: transparent; }
  .ramp-graph .sunrise { left: -9px; direction: ltr; }
  .ramp-graph .sunset { right: -9px; direction: rtl; }
  input[type=range]:disabled { cursor: default; }
  input[type=range]::-webkit-slider-runnable-track { height: 6px; border-radius: 4px; background: var(--track); }
  input[type=range]::-moz-range-track { height: 6px; border-radius: 4px; background: var(--track); }
  input[type=range]::-webkit-slider-thumb { appearance: none; width: 18px; height: 18px; margin-top: -6px;
    background: var(--fill); border: 2px solid var(--card-background-color); border-radius: 50%; outline: 1px solid var(--fill); }
  input[type=range]::-moz-range-thumb { width: 14px; height: 14px; background: var(--fill);
    border: 2px solid var(--card-background-color); border-radius: 50%; outline: 1px solid var(--fill); }
  @media (forced-colors: active) {
    input[type=range] { --fill: Highlight; --track: CanvasText; forced-color-adjust: none; }
  }
  :is(.confirm-dialog, .calibration-dialog) { box-sizing: border-box; width: min(360px, calc(100vw - 32px));
    max-height: calc(100dvh - 32px); padding: 20px; border: 1px solid var(--divider-color);
    border-radius: 14px; background: var(--card-background-color); color: var(--primary-text-color);
    overflow-wrap: anywhere; box-shadow: 0 12px 32px rgb(0 0 0 / 28%); }
  :is(.confirm-dialog, .calibration-dialog)::backdrop { background: rgb(0 0 0 / 45%); }
  .calibration-dialog { width: min(400px, calc(100vw - 32px)); line-height: 1.45; }
  @media (max-width: 360px) {
    .confirm-dialog .actions { flex-direction: column; }
  }
  .calibration-dialog p { margin: 0; }
  .confirm-dialog p { margin: 0 0 16px; font-size: 14px; line-height: 1.45; }
  .confirm-dialog .danger { color: #fff; background: color-mix(in srgb, var(--error-color, #b91c1c) 70%, black); border-color: transparent; }
  .big { justify-content: space-between; flex-wrap: wrap; }
  .big .value { font-size: 36px; font-weight: 600; line-height: 1.1; }
  .big .unit { font-size: 18px; margin-inline-start: 4px; color: var(--secondary-text-color); }
  .big:not(.fan-readings) > div + div .value { font-size: 26px; }
  .big .hint, .big .unit, .stepper small { color: var(--muted); }
  .fan-readings { align-items: end; gap: 12px 8px; }
  .fan-readings > :not(.fan-secondary) { flex-basis: 100%; }
  .fan-secondary { flex: 1 1 72px; min-width: 0; }
  .fan-secondary .hint { display: block; text-wrap: balance; margin-bottom: 4px; }
  .fan-secondary .value, .fan-speed-reading strong { font-size: clamp(16px, 5cqi, 21px); line-height: 1.2; }
  .fan-secondary .unit { font-size: 13px; margin-inline-start: 2px; }
  .fan-secondary .metric { text-align: start; max-width: calc(100% + 12px); }
  .stepper { gap: 8px; text-align: center; }
  .stepper:only-child { flex: 1; justify-content: space-between; }
  .stepper small { display: block; font-size: 12px; color: var(--secondary-text-color); }
  .stepper strong { font-size: 16px; }
  .timeline { direction: ltr; overflow: clip; overflow-clip-margin: 5px; }
  .timeline-time { display: block; position: relative; width: fit-content; left: var(--now);
    transform: translateX(calc(-1 * var(--now))); font-size: 12px; font-weight: 500; }
  .timeline-time::after { content: ''; display: block; position: relative; left: var(--now);
    transform: translateX(-50%); width: 0; border: 5px solid transparent;
    border-bottom: 0; border-top: 6px solid currentColor; margin: 2px 0; }
  .bar, .meter .track { position: relative; height: 9px; border-radius: 5px;
    background: var(--rail); overflow: hidden; }
  .seg-on { position: absolute; inset-block: 0; min-width: 2px; }
  .hours { display: grid; grid-template-columns: 1fr 2fr 2fr 2fr 1fr; text-align: center;
    font-size: 12px; margin-top: 5px; color: var(--secondary-text-color); }
  .hours :first-child { text-align: left; }
  .hours :last-child { text-align: right; }
  .meterhead { display: flex; justify-content: space-between; font-size: 13px; color: var(--secondary-text-color); }
  .meterhead strong { color: var(--primary-text-color); }
  .meter .track { margin-top: 6px; }
  .meter .track i { display: block; height: 100%; background: #ea580c; }
  @container (max-width: 335px) {
    .grid3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .grid3 label:last-child { grid-column: 1 / -1; }
    .row { gap: 7px; }
    .ring { width: 50px; }
    .ring span { font-size: 12px; }
    input { padding: 0 6px; }
    .stepper { flex: 1; justify-content: space-between; min-width: 160px; }
  }
`;
