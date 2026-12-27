import { css } from "lit";

// Paint over the existing fill, without replacing selection borders or shadows.
export const controlStates = css`
  @media (hover: hover) {
    :is(button, summary, input[type=range]):not(:disabled, [aria-disabled=true]):hover {
      --interaction: color-mix(in srgb, currentColor 9%, transparent);
    }
    :is(input:not([type=range]), select):enabled:not(:focus, [aria-invalid=true]):hover {
      border-color: var(--muted);
    }
  }
  :is(button, summary, input[type=range]):not(:disabled, [aria-disabled=true]):active {
    --interaction: color-mix(in srgb, currentColor 16%, transparent);
  }
  :is(button, summary):not(.switch, :disabled, [aria-disabled=true]):is(:hover, :active) {
    background-image: linear-gradient(var(--interaction), var(--interaction));
  }
  summary { border-radius: 8px; padding-inline: 6px; margin-inline: -6px; }
  .switch i { box-shadow: 0 0 0 5px var(--interaction, transparent); }
  input[type=range]::-webkit-slider-thumb { box-shadow: 0 0 0 7px var(--interaction, transparent); }
  input[type=range]::-moz-range-thumb { box-shadow: 0 0 0 7px var(--interaction, transparent); }
`;

export const styles = css`
  ha-card {
    container-type: inline-size;
    padding: 14px 18px 16px;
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
    --rail: color-mix(in srgb, var(--primary-text-color) 12%, var(--card-background-color));
    --instrument: color-mix(in srgb, var(--family, var(--primary-color)) 62%, var(--primary-text-color));
  }
  ha-card[data-kind=light] { --family: #da8600; }
  ha-card[data-kind=pump] { --family: #008f84; }
  ha-card[data-kind=heater] { --family: #ed6026; }
  ha-card[data-kind=fan] { --family: #008cc4; }
  ha-card[data-kind=co2] { --family: #009557; }
  ha-card[data-kind=stirrer] { --family: #8864d8; }
  .device-mark { display: flex; flex: none; color: var(--instrument); }
  .device-mark svg { width: 25px; height: 25px; fill: none; stroke: currentColor;
    stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .head { min-height: 44px; }
  ha-card[compact] .device-mark svg { width: 20px; height: 20px; }
  h2, h3 { margin: 0; font-size: 19px; line-height: 1.25; font-weight: 600; text-wrap: balance; }
  h3 { font-size: 16px; }
  .head, .row, .switchrow, .stepper, .big { display: flex; align-items: center; gap: 10px; }
  .metric { border: 0; background: transparent; padding: 4px 6px; margin: -4px -6px; border-radius: 10px;
    text-align: start; }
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
  ha-card[compact] h2 { font-size: 16px; }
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
  .info { min-width: 0; display: flex; flex-direction: column; gap: 3px; font-size: 13px;
    color: var(--muted); text-wrap: pretty; }
  .info .warn { color: var(--primary-text-color); font-weight: 600; padding: 4px 8px; }
  .next-event { margin: 0; color: var(--primary-text-color); font-size: 14px; font-weight: 600; }
  .dose-status { display: flex; flex-wrap: wrap; column-gap: 12px; }
  .info strong { font-size: 16px; color: var(--primary-text-color); }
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
  .switch i { display: block; padding: 3px; border-radius: 18px;
    background: color-mix(in srgb, var(--primary-text-color) 56%, var(--card-background-color)); }
  .switch i::after { content: ''; display: block; width: 22px; height: 22px; border-radius: 50%;
    background: var(--card-background-color); box-shadow: 0 1px 2px rgb(0 0 0 / 25%); }
  .switch[aria-checked=true] i { background: var(--primary-color); }
  .switch[aria-checked=true] i::after { background: #fff; transform: translateX(18px); }
  @media (prefers-reduced-motion: no-preference) {
    .switch i::after { transition: transform 160ms ease-out; }
  }
  .actions { display: flex; gap: 8px; }
  .actions button, .icon { min-height: 44px; border: 1px solid var(--divider-color); border-radius: 10px;
    background: var(--card-background-color); font-size: 13px; font-weight: 600; }
  .actions button:not(.icon) { flex: 1; padding: 6px 8px; }
  .actions button.primary { flex-grow: 1.5; }
  .actions:has(> button[data-settings-trigger]:only-child) {
    border-top: 1px solid var(--divider-color); padding-top: 6px;
  }
  .actions button[data-settings-trigger] {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    text-align: start; font-size: 14px; color: var(--accent-ink); border-color: transparent; background: transparent;
  }
  .actions button[data-settings-trigger]::after {
    content: ''; flex: none; width: 6px; height: 6px; border: solid currentColor;
    border-width: 2px 2px 0 0; transform: rotate(45deg);
  }
  .icon { flex: none; width: 44px; display: grid; place-items: center; }
  .channel-settings { display: grid; flex: 1; grid-template-columns: auto minmax(0, 1fr);
    align-items: center; column-gap: 10px; text-align: start; padding: 0; border: 0; border-radius: 10px;
    background: transparent; }
  :is(.icon, .channel-title) > svg { flex: none; width: 20px; height: 20px; fill: none;
    stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .nav { border: 0; border-radius: 50%; background: transparent; color: var(--muted); }
  .nav:last-child { margin-inline-end: -8px; }
  .nav[data-settings-back] { margin-inline-start: -8px; color: var(--primary-text-color); }
  .nav[data-settings-back] svg { width: 24px; height: 24px; }
  .channel-title { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 6px; }
  .channel-title svg { width: 16px; height: 16px; }
  .head:has([data-settings-back]) { border-bottom: 1px solid var(--divider-color); padding-bottom: 10px; }
  @container (max-width: 315px) {
    .head { gap: 6px; }
    .head:has(.expand):has(.switch) { flex-wrap: wrap; justify-content: flex-end; }
    .head:has(.expand):has(.switch) .grow { flex-basis: calc(100% - 26px); }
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
  .mode-picker .chips { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 3px;
    background: color-mix(in srgb, var(--primary-text-color) 7%, var(--card-background-color));
    border-radius: 12px; padding: 3px; }
  .power-presets .opt:not(.sel) {
    background: var(--secondary-background-color); border-color: transparent; font-weight: 500;
  }
  .mode-picker .chips:has(.opt:nth-child(3):last-child) { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .mode-picker .opt { padding: 5px 6px; background: transparent; border-color: transparent;
    color: var(--muted); font-weight: 500; text-wrap: balance; }
  .mode-picker .chips .opt.sel { background-color: var(--card-background-color); color: var(--accent-ink);
    border-color: color-mix(in srgb, var(--accent-ink) 70%, var(--card-background-color)); font-weight: 700; }
  .tab-dot { display: inline-block; width: 7px; height: 7px; margin-inline-start: 6px; border-radius: 50%;
    background: var(--warning-color, #d97706); vertical-align: middle; }
  .power-presets { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
  .power-presets .opt { padding: 6px 8px; text-align: center; }
  .light-plan { display: grid; gap: 10px; font-size: 14px; }
  .scene-levels { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 8px; align-items: end; }
  @container (max-width: 355px) {
    .scene-levels:has(:nth-child(4)) { grid-auto-flow: row; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  .light-plan .disclosure summary { font-weight: 500; }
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
  .day-owner { display: block; font-size: 12px; color: var(--secondary-text-color); }
  .day-notice:empty { margin: 0; }
  .seg .opt { background: transparent; border-color: transparent; overflow-wrap: anywhere; }
  .opt.sel, .weekdays button[aria-pressed=true] { border-color: var(--accent-ink); background: var(--selection); font-weight: 650; }
  @media (forced-colors: active) {
    .opt.sel, .weekdays button[aria-pressed=true] { outline: 2px solid Highlight; outline-offset: -4px; }
    .switch i { border: 1px solid ButtonText; }
    .switch i::after { background: ButtonText; }
  }
  .seg .opt.sel { background-color: var(--card-background-color); }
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
  .stir-channel { gap: 4px; }
  .stir-channel .switchrow strong { font-size: 16px; }
  .stir-speed { display: grid; align-items: center; gap: 0 10px;
    grid-template-columns: minmax(0, 1fr) auto; }
  .stir-speed label { font-weight: 500; }
  .stir-speed output { grid-area: 1 / 2 / span 2; font-size: 30px; line-height: 1; font-weight: 600;
    color: var(--instrument); text-align: end; min-width: 2ch; }
  .stir-speed small { font-size: 13px; font-weight: 400; color: var(--muted); }
  .stir-speed input[type=range] { --tone: var(--instrument);
    --track: repeating-linear-gradient(to right, transparent 0 calc(var(--tick) - 2px),
      var(--card-background-color) calc(var(--tick) - 2px) var(--tick)),
      linear-gradient(to right, var(--fill) var(--level), var(--rail) var(--level)); }
  .stir-speed input[type=range]::-webkit-slider-runnable-track { height: 12px; }
  .stir-speed input[type=range]::-webkit-slider-thumb { margin-top: -3px; }
  .stir-speed input[type=range]::-moz-range-track { height: 12px; }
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
  .big .value { font-size: clamp(36px, 13cqi, 46px); font-weight: 600; line-height: 1.1; letter-spacing: -.03em; }
  ha-card[compact] .big .metric .value { font-size: 28px; }
  .big .unit { font-size: 18px; margin-inline-start: 4px; color: var(--secondary-text-color); }
  .big:not(.fan-readings) > div + div .value { font-size: 26px; }
  .big .hint, .big .unit, .stepper small { color: var(--muted); }
  .stepper { gap: 8px; text-align: center; }
  .stepper:only-child { flex: 1; justify-content: space-between; }
  .stepper small { display: block; font-size: 12px; color: var(--secondary-text-color); }
  .stepper strong { font-size: 16px; }
  .timeline { direction: ltr; position: relative; margin-block: 4px; }
  .timeline-time { display: block; position: relative; width: fit-content; left: var(--now);
    transform: translateX(calc(-1 * var(--now))); font-size: 12px; font-weight: 600; margin-bottom: 7px; }
  .timeline::after { content: ''; position: absolute; left: var(--now); top: 20px; height: 24px;
    width: 2px; margin-left: -1px; border-radius: 2px; background: currentColor;
    box-shadow: 0 0 0 1px var(--card-background-color); }
  .bar, .meter .track { position: relative; height: 7px; border-radius: 4px;
    background: var(--rail); overflow: hidden; }
  .timeline .bar { height: 16px; }
  .timeline .bar::after { content: ''; position: absolute; inset: 0;
    background: linear-gradient(to right, var(--card-background-color) 1px, transparent 1px) 0 0 / calc(100% / 24) 100%;
    opacity: .6; }
  .seg-on { position: absolute; inset-block: 0; min-width: 3px; background: var(--instrument);
    box-shadow: -2px 0 var(--card-background-color); }
  .hours { display: grid; grid-template-columns: 1fr 2fr 2fr 2fr 1fr; text-align: center;
    font-size: 12px; margin-top: 6px; color: var(--muted); }
  .hours :first-child { text-align: left; }
  .hours :last-child { text-align: right; }
  .meterhead { display: flex; justify-content: space-between; font-size: 13px; color: var(--secondary-text-color); }
  .meterhead strong { color: var(--primary-text-color); }
  .meter .track { margin-top: 6px; }
  .meter .track i { display: block; height: 100%; background: var(--instrument); }
  ${controlStates}
  @container (max-width: 335px) {
    .grid3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .grid3 label:last-child { grid-column: 1 / -1; }
    .row { gap: 7px; }
    .device-mark svg { width: 20px; height: 20px; }
    input { padding: 0 6px; }
    .stepper { flex: 1; justify-content: space-between; min-width: 160px; }
  }
`;
