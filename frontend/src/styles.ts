import { css } from "lit";

// Paint over the existing fill, without replacing selection borders or shadows.
export const controlStates = css`
  @media (hover: hover) {
    :is(button, summary, input[type=range]):not(:disabled, [aria-disabled=true]):hover {
      --interaction: color-mix(in srgb, currentColor 9%, transparent);
    }
    :is(.actions .primary, .confirm-dialog .danger):not(:disabled, [aria-disabled=true]):hover {
      --interaction: rgb(0 0 0 / 14%);
    }
    :is(input:not([type=range]), select):enabled:not(:focus, [aria-invalid=true]):hover {
      border-color: var(--muted);
    }
  }
  :is(button, summary, input[type=range]):not(:disabled, [aria-disabled=true]):active {
    --interaction: color-mix(in srgb, currentColor 16%, transparent);
  }
  :is(.actions .primary, .confirm-dialog .danger):not(:disabled, [aria-disabled=true]):active {
    --interaction: rgb(0 0 0 / 22%);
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
  :host {
    --type-reading: 34px;
    --type-target: 24px;
    --type-title: 18px;
    --type-section: 16px;
    --type-body: 14px;
    --type-meta: 13px;
    --type-axis: 12px;
    --weight-normal: 400;
    --weight-emphasis: 600;
    --space-tight: 4px;
    --space-control: 8px;
    --space-group: 12px;
    --space-section: 16px;
  }
  ha-card, dialog {
    font-size: var(--type-body);
    font-weight: var(--weight-normal);
    line-height: 1.4;
    font-variant-numeric: tabular-nums;
    --selection: color-mix(in srgb, var(--primary-color) 18%, var(--card-background-color));
    --muted: var(--secondary-text-color);
    /* Use the theme accent directly on controls, with stronger contrast for text and thin marks. */
    --accent-ink: color-mix(in srgb, var(--primary-color) 55%, var(--primary-text-color));
    --error-ink: color-mix(in srgb, var(--error-color) 60%, var(--primary-text-color));
    --rail: color-mix(in srgb, var(--primary-text-color) 12%, var(--card-background-color));
    --instrument: var(--device-light, var(--primary-color));
    --device-ink: color-mix(in srgb, var(--instrument) 55%, var(--primary-text-color));
    --device-tint: color-mix(in srgb, var(--instrument) 13%, var(--card-background-color));
  }
  strong, h2, h3 { font-weight: var(--weight-emphasis); }
  ha-card {
    container-type: inline-size;
    padding: var(--space-section);
    display: flex;
    flex-direction: column;
    gap: var(--space-group);
    overflow-wrap: anywhere;
  }
  :is(ha-card, dialog)[data-dark] { --instrument: var(--device-dark, var(--primary-color)); }
  :is(ha-card, dialog)[data-kind=light]   { --device-light: #b7791f; --device-dark: #f2bf62; }
  :is(ha-card, dialog)[data-kind=pump]    { --device-light: #0d9488; --device-dark: #51d4c3; }
  :is(ha-card, dialog)[data-kind=stirrer] { --device-light: #805ad5; --device-dark: #bb9afa; }
  :is(ha-card, dialog)[data-kind=co2]     { --device-light: #27864a; --device-dark: #6bd793; }
  :is(ha-card, dialog)[data-kind=heater]  { --device-light: #d65c3a; --device-dark: #ff9778; }
  :is(ha-card, dialog)[data-kind=fan]     { --device-light: #2878c8; --device-dark: #78baff; }
  .device-mark { display: flex; flex: none; color: color-mix(in srgb, var(--instrument) 45%, var(--muted)); }
  .active-reading { color: var(--device-ink); }
  .device-mark svg { width: 25px; height: 25px; fill: none; stroke: currentColor;
    stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .head { min-height: 44px; }
  ha-card[compact] .device-mark svg { width: 20px; height: 20px; }
  h2, h3 { margin: 0; font-size: var(--type-title); line-height: 1.25; text-wrap: balance; }
  h3 { font-size: var(--type-section); }
  .head, .row, .switchrow, .stepper, .big { display: flex; align-items: center; gap: var(--space-control); }
  .metric { border: 0; background: transparent; padding: 4px 6px; margin: -4px -6px; border-radius: 10px;
    text-align: start; }
  .big .hint { display: block; }
  .grow { flex: 1; min-width: 0; }
  .sub, .hint, .offline { margin: 0; font-size: var(--type-meta); font-weight: var(--weight-normal); color: var(--muted); }
  :is(h2, h3, label, .daylight-key) + :is(.sub, .hint) { margin-top: var(--space-tight); }
  .expand[aria-expanded=true] svg { transform: rotate(180deg); }
  ha-card[overview] { --row-gap: var(--space-control); gap: var(--row-gap); }
  ha-card[compact] { --row-gap: var(--space-tight); padding: var(--space-group); }
  ha-card[compact] article + article { padding-top: var(--space-control); }
  ha-card[compact] .dose-status > :last-child:not(:only-child), ha-card[compact] .power-presets { display: none; }
  .offline { font-weight: var(--weight-emphasis); color: var(--primary-text-color); }
  .offline::before { content: ''; display: inline-block; width: 8px; height: 8px; margin-inline-end: 6px;
    border-radius: 50%; background: var(--warning-color); }
  .note, .warn, .alert { margin: 0; font-size: var(--type-body); padding: 9px 12px; border-radius: 9px;
    background: var(--secondary-background-color); }
  .warn { background: color-mix(in srgb, var(--warning-color) 18%, var(--card-background-color)); }
  .alert { color: var(--error-ink); background: color-mix(in srgb, var(--error-color) 14%, var(--card-background-color)); }
  article, .settings-section:not(details), .stack { display: flex; flex-direction: column; gap: var(--space-group); }
  article + article, .settings-section, .lightrow + .switchrow {
    border-top: 1px solid var(--divider-color); padding-top: var(--space-group);
  }
  ha-card:not([overview]) > .settings-section { padding-top: var(--space-section); }
  ha-card > .head:has([data-settings-back]) + .settings-section { border-top: 0; padding-top: 0; }
  .info { min-width: 0; display: flex; flex-direction: column; gap: var(--space-tight); font-size: var(--type-meta);
    color: var(--muted); text-wrap: pretty; }
  .info .warn { color: var(--primary-text-color); font-weight: var(--weight-emphasis); padding: 4px 8px; }
  .next-event { margin: 0; color: var(--primary-text-color); font-size: var(--type-body); font-weight: var(--weight-emphasis); }
  .dose-status { display: flex; flex-wrap: wrap; column-gap: 12px; }
  .info strong { font-size: var(--type-section); color: var(--primary-text-color); }
  .info small { font-size: inherit; white-space: nowrap; }

  button { font: inherit; color: var(--primary-text-color); cursor: pointer; min-width: 0; }
  input[aria-invalid=true] { border-color: var(--error-color); }
  .field-error { color: var(--error-ink); font-size: var(--type-body); font-weight: var(--weight-emphasis); }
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
    background: var(--ha-color-fill-neutral-loud-resting, var(--secondary-text-color)); }
  .switch i::after { content: ''; display: block; width: 22px; height: 22px; border-radius: 50%;
    background: var(--card-background-color); box-shadow: 0 1px 2px rgb(0 0 0 / 25%); }
  .switch[aria-checked=true] i { background: var(--primary-color); }
  .switch[aria-checked=true] i::after { background: var(--text-primary-color); transform: translateX(18px); }
  @media (prefers-reduced-motion: no-preference) {
    .switch i::after { transition: transform 160ms ease-out; }
  }
  .actions { display: flex; gap: var(--space-control); }
  .actions button, .icon { min-height: 44px; border: 1px solid var(--divider-color); border-radius: 10px;
    background: var(--card-background-color); font-size: var(--type-body); font-weight: var(--weight-emphasis); }
  .actions button:not(.icon) { flex: 1; padding: 6px 8px; }
  .actions button.primary { flex-grow: 1.5; }
  .actions:has(> button[data-settings-trigger]:only-child) {
    border-top: 1px solid var(--divider-color); padding-top: var(--space-tight);
  }
  .actions button[data-settings-trigger]:only-child { padding-inline-start: 0; }
  /* Adjacent 44px controls already include the space around their labels. */
  ha-card[overview] > .actions + details.disclosure { border-top: 0; padding-top: 0; }
  ha-card[overview] > .actions + details.disclosure,
  ha-card[overview] > :is(.actions, details.disclosure) + chihiros-temperature-history,
  ha-card[overview] > :is(.lightrow, .switchrow) + .lightrow,
  ha-card[overview] > .switchrow + .switchrow,
  .stir-channel .switchrow + .stir-speed { margin-top: calc(-1 * var(--row-gap)); }
  .actions button[data-settings-trigger] {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    text-align: start; color: var(--accent-ink); border-color: transparent; background: transparent;
  }
  .actions button[data-settings-trigger]::after, .channel-title > :last-child::after {
    content: ''; flex: none; width: 6px; height: 6px; border: solid currentColor;
    border-width: 2px 2px 0 0; transform: rotate(45deg);
  }
  .icon { flex: none; width: 44px; display: grid; place-items: center; }
  .channel-settings { display: grid; flex: 1; grid-template-columns: auto minmax(0, 1fr);
    align-items: center; column-gap: var(--space-group); text-align: start; padding: 0; border: 0; border-radius: 10px;
    background: transparent; }
  .icon > svg { flex: none; width: 20px; height: 20px; fill: none;
    stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .nav { border: 0; border-radius: 50%; background: transparent; color: var(--muted); }
  .nav:last-child { margin-inline-end: -8px; }
  .nav[data-settings-back] { margin-inline-start: -8px; color: var(--primary-text-color); }
  .nav[data-settings-back] svg { width: 24px; height: 24px; }
  .channel-title { display: flex; flex-wrap: wrap; align-items: center; gap: 0 var(--space-control); }
  .channel-title > :last-child { display: inline-flex; align-items: center; gap: 5px; }
  .channel-title > :last-child::after { width: 5px; height: 5px; color: var(--accent-ink); }
  .head:has([data-settings-back]) { border-bottom: 1px solid var(--divider-color); padding-bottom: var(--space-control); }
  @container (max-width: 315px) {
    .head { gap: var(--space-tight); }
    .head:has(.expand):has(.switch) { flex-wrap: wrap; justify-content: flex-end; }
    .head:has(.expand):has(.switch) .grow { flex-basis: calc(100% - 26px); }
  }
  /* The fallback keeps white text above 4.5:1 even with a white accent. */
  .actions .primary, .confirm-dialog .danger {
    --action-color: var(--primary-color);
    color: white; background: color-mix(in srgb, var(--action-color) 45%, black);
    border-color: transparent;
  }
  .confirm-dialog .danger { --action-color: var(--error-color); }
  @supports (color: oklch(from red min(l, 0.54) calc(c * min(1, 0.54 / max(l, 0.001))) h / 1)) {
    .actions .primary, .confirm-dialog .danger {
      background: oklch(from var(--action-color) min(l, 0.54) calc(c * min(1, 0.54 / max(l, 0.001))) h / 1);
    }
  }
  .text-action { align-self: flex-end; max-width: 100%; min-height: 44px; padding: 6px 8px;
    border: 0; border-radius: 9px; background: transparent; font-size: var(--type-body);
    text-decoration: underline; text-underline-offset: 3px; overflow-wrap: anywhere; }
  .disclosure summary { min-height: 44px; align-content: center; cursor: pointer; font-weight: var(--weight-emphasis); }
  .disclosure > .stack { padding-block: var(--space-control); }
  .device-tools { border-top: 1px solid var(--divider-color); padding-top: var(--space-tight); }
  .device-tools > summary .hint { display: block; margin-inline-start: 1.25em; }
  .draft-actions { position: sticky; bottom: 0; z-index: 1;
    display: flex; gap: var(--space-control); padding: var(--space-control) 0 max(var(--space-control), env(safe-area-inset-bottom));
    border-top: 1px solid var(--divider-color); background: var(--card-background-color); }
  ha-card[data-kind=light] .draft-actions { position: static; padding-bottom: 0; }
  .draft-actions:not(.actions) { flex-direction: column; }
  .draft-actions > strong { font-size: var(--type-section); }
  .draft-actions > .hint { margin: 0; }
  fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
  legend, label { font-size: var(--type-body); font-weight: var(--weight-emphasis); color: var(--muted); }
  fieldset:has(label) > legend { color: var(--primary-text-color); }
  legend { padding: 0; margin-bottom: var(--space-control); }
  label { display: flex; flex-direction: column; gap: var(--space-tight); min-width: 0; }
  input, select { box-sizing: border-box; min-height: 44px; min-width: 0; width: 100%; color: var(--primary-text-color);
    background: var(--card-background-color); border: 1px solid var(--divider-color); border-radius: 10px;
    padding: 0 10px; font: inherit; font-size: var(--type-section); font-weight: var(--weight-normal); }
  select[data-placeholder] { color: var(--muted); }
  select option { color: var(--primary-text-color); }
  .seg, .weekdays { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 4px; }
  .seg { padding: 4px; border-radius: 12px; background: var(--secondary-background-color); }
  .chips { display: flex; flex-wrap: wrap; gap: var(--space-control); }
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
    border-radius: 9px; background: var(--card-background-color); font-size: var(--type-body); }
  .chips .opt { padding: 0 16px; }
  .mode-picker .chips { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-tight);
    background: color-mix(in srgb, var(--primary-text-color) 7%, var(--card-background-color));
    border-radius: 12px; padding: var(--space-tight); }
  .power-presets .opt:not(.sel) {
    background: var(--secondary-background-color); border-color: transparent;
  }
  .mode-picker .chips:has(.opt:nth-child(3):last-child) { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .mode-picker .opt { padding: 5px 6px; background: transparent; border-color: transparent;
    color: var(--muted); text-wrap: balance; }
  .mode-picker .opt.sel { color: var(--accent-ink); }
  .tab-dot { display: inline-block; width: 7px; height: 7px; margin-inline-start: 6px; border-radius: 50%;
    background: var(--warning-color); vertical-align: middle; }
  .power-presets { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-control); }
  .power-presets .opt { padding: 6px 8px; text-align: center; }
  .light-plan { display: grid; gap: var(--space-tight); }
  .scene-levels { display: grid; gap: 6px; }
  .scene-level-row { display: grid; grid-template-columns: minmax(68px, 24%) minmax(0, 1fr) 68px;
    align-items: center; gap: 10px; min-height: 44px; }
  .scene-level-row[data-channel] { --tone: var(--channel-color); }
  .scene-level-label { font-size: var(--type-body); font-weight: var(--weight-emphasis); color: var(--muted); white-space: nowrap; }
  .scene-level-row[data-channel] .scene-level-label::before { content: ''; display: inline-block; width: 10px; height: 10px;
    margin-inline-end: 5px; border-radius: 50%; background: var(--channel-color, currentColor); }
  .scene-level-row input[type=number] { text-align: end; padding-inline: 8px; }
  @container (max-width: 280px) {
    .scene-level-row { grid-template-columns: minmax(0, 1fr) 68px; gap: 4px 8px; }
    .scene-level-label { grid-column: 1 / -1; }
  }
  .curve-chart { display: block; width: 100%; background: var(--secondary-background-color);
    border-radius: 10px; user-select: none; }
  .curve-chart[role=slider] { cursor: crosshair; touch-action: pan-y; }
  @media (pointer: coarse) {
    .curve-chart:not(:focus-visible) + #curve-keyboard-help { display: none; }
  }
  .curve-grid line { stroke: var(--divider-color); }
  .curve-grid text { fill: var(--secondary-text-color); font-size: var(--type-axis); }
  .curve-cursor { stroke: var(--primary-text-color); stroke-width: 1.5; stroke-dasharray: 4 3; }
  .curve-chart[data-previewing] .curve-cursor { stroke: var(--accent-ink); stroke-dasharray: none; stroke-width: 2; }
  .curve-live { fill: var(--channel-color); stroke: var(--card-background-color); stroke-width: 1.5; pointer-events: none; }
  .curve-series, .curve-slider { --channel-color: var(--primary-text-color); }
  [data-channel="red"] { --channel-color: #da4a57; }
  [data-channel="green"] { --channel-color: #32904f; }
  [data-channel="blue"] { --channel-color: #4987dc; }
  [data-channel="warm"], [data-channel="warm_white"] { --channel-color: #bd7d19; }
  [data-channel="white"] { --channel-color: #8893a1; }
  [data-channel="cool_white"] { --channel-color: #6ea8c9; }
  [data-channel="uv"] { --channel-color: #6b4ce6; }
  [data-channel="violet"] { --channel-color: #a155d6; }
  [data-channel="royal_blue"] { --channel-color: #2659b8; }
  .curve-series polyline { fill: none; stroke: var(--channel-color); stroke-width: 2; pointer-events: none; }
  .curve-series circle { fill: var(--card-background-color); stroke: var(--channel-color); stroke-width: 2; }
  .curve-selection { display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: 12px; align-items: end; }
  .curve-sliders { display: grid; gap: 4px; }
  .curve-slider { display: grid; grid-template-columns: minmax(3.2em, 1fr) minmax(0, 3fr) 5ch;
    align-items: center; gap: 8px; --tone: var(--channel-color); }
  .curve-slider output { text-align: end; color: var(--primary-text-color); white-space: nowrap; }
  article .field-error { margin: 0; }
  .co2-period .icon { width: 44px; }
  .co2-period .switchrow { gap: var(--space-group); }
  @container (max-width: 230px) {
    .co2-period .grid2 { grid-template-columns: minmax(0, 1fr); }
  }
  .heater-saved p { margin: 4px 0; }
  .schedule-active { margin: 0; color: var(--primary-text-color); }
  .schedule-active > strong { font-size: var(--type-section); }
  ha-card:not([data-kind=light]):has(.draft-actions) :is(input, select, button, summary, [tabindex]) { scroll-margin-block-end: 14rem; }
  @media (max-height: 480px) {
    .draft-actions { position: static; }
  }
  .day-owner { display: block; font-size: var(--type-meta); color: var(--secondary-text-color); }
  .day-notice:empty { margin: 0; }
  .seg .opt { background: transparent; border-color: transparent; overflow-wrap: anywhere; }
  .opt.sel, .weekdays button[aria-pressed=true] { border-color: var(--accent-ink); background: var(--selection); font-weight: var(--weight-emphasis); }
  @media (forced-colors: active) {
    .opt.sel, .weekdays button[aria-pressed=true] { outline: 2px solid Highlight; outline-offset: -4px; }
    .switch i { border: 1px solid ButtonText; }
    .switch i::after { background: ButtonText; }
  }
  .seg .opt.sel { background-color: var(--card-background-color); }
  .weekdays button[aria-disabled=true] { cursor: default; }
  .grid2, .grid3, .slot, .dose-window { display: grid; align-items: end; gap: var(--space-control); }
  .grid2, .slot, .dose-window { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid3 { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 80px; }
  .slot:has(button) { grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr) 44px; }
  .dose-window label:nth-child(3) { grid-column: 1 / -1; }
  .dose-window:has(button) label:nth-child(3) { grid-column: 1; }
  .dose-window button { justify-self: end; }
  :is(.slot, .dose-window) + :is(.actions, .slot, .dose-window) { margin-top: var(--space-control); }
  .dose-window + .dose-window { padding-top: var(--space-control); border-top: 1px solid var(--divider-color); }
  @container (min-width: 344px) {
    .dose-window:not(:has(button)) { grid-template-columns: repeat(2, minmax(0, 1fr)) 64px; }
    .dose-window:not(:has(button)) label:nth-child(3) { grid-column: auto; }
  }
  .dose-preview { display: grid; gap: var(--space-tight); }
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
  .rowlabel { grid-column: 1 / -1; margin-top: 4px; }
  .period-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; grid-column: 1 / -1; }
  fieldset .period-head { margin-bottom: 8px; }
  .period-head .rowlabel, .period-head legend { margin: 0; }
  .period-head > :first-child { margin-inline-end: auto; }
  .period-actions { display: flex; gap: 8px; }
  .period-conflict { grid-column: 1 / -1; margin: 0; }
  .ramp-preview-heading, .ramp-times { display: flex; justify-content: space-between; gap: 8px; }
  .ramp-times { font-size: var(--type-axis); color: var(--muted); }
  .ramp-graph { position: relative; height: 80px; margin: 18px 10px 14px; }
  .ramp-graph svg { display: block; width: 100%; height: 100%; overflow: visible; }
  .ramp-graph polygon { fill: var(--device-tint); }
  .ramp-graph svg > polyline { fill: none; stroke: var(--instrument); stroke-width: 2; }
  .ramp-graph :is(polyline, path) { vector-effect: non-scaling-stroke; }
  .ramp-graph[data-multi] { height: 110px; margin: 24px 10px 16px 46px; }
  .ramp-graph[data-multi] + .ramp-times { margin-inline-start: 30px; }
  .ramp-tick { position: absolute; right: calc(100% + 10px); transform: translateY(-50%); white-space: nowrap;
    font-size: var(--type-axis); color: var(--muted); }
  .ramp-grid { stroke: var(--divider-color); }
  .ramp-guides { stroke: var(--instrument); stroke-dasharray: 4 3; }
  .switchrow strong { display: block; font-size: var(--type-body); }
  .switchrow span { display: block; font-size: var(--type-meta); color: var(--muted); }
  .lightrow { display: grid; grid-template-columns: minmax(64px, 22%) minmax(0, 1fr) minmax(4ch, max-content);
    align-items: center; gap: 12px; min-height: 44px; }
  .lightrow label { color: inherit; font-weight: var(--weight-normal); }
  .lightrow output { text-align: end; font-weight: var(--weight-emphasis); white-space: nowrap; }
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
  .stir-channel { gap: var(--row-gap); }
  .stir-channel .switchrow strong { font-size: var(--type-section); }
  .stir-setup-note { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: var(--space-tight) var(--space-control); }
  .stir-setup-note p { margin: 0; flex: 1 1 200px; }
  .stir-setup-note .text-action { color: var(--accent-ink); font-weight: var(--weight-emphasis);
    margin: -6px -8px; }
  .stir-pairs { display: flex; flex-direction: column; gap: var(--space-group); }
  .stir-pair + .stir-pair { border-top: 1px solid var(--divider-color); padding-top: var(--space-group); }
  .stir-pair-fields { display: flex; flex-direction: column; gap: var(--space-control); }
  .stir-pair-fields > legend { margin-bottom: var(--space-tight); }
  .stir-pair-row { display: grid; grid-template-columns: minmax(76px, 1fr) minmax(92px, 1fr) auto;
    align-items: end; gap: var(--space-control); }
  .stir-pair-apply { min-height: 44px; padding: 6px 14px; white-space: nowrap;
    border: 1px solid var(--divider-color); border-radius: 10px; background: var(--card-background-color);
    color: var(--accent-ink); font-size: var(--type-body); font-weight: var(--weight-emphasis); }
  @container (max-width: 380px) {
    .stir-pair-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .stir-pair-apply { grid-column: 1 / -1; }
  }
  .stir-speed { display: grid; align-items: center; gap: 12px; grid-template-columns: minmax(0, 1fr) auto; }
  .stir-speed output { font-size: var(--type-section); font-weight: var(--weight-emphasis); min-width: 2ch; text-align: end; }
  .stir-speed small { font-size: var(--type-meta); font-weight: var(--weight-normal); color: var(--muted); }
  .ramp-graph .ramp-handle { position: absolute; transform: translateY(-50%); touch-action: none;
    cursor: ew-resize; --track: transparent; }
  .ramp-graph .sunrise { left: -9px; direction: ltr; }
  .ramp-graph .sunset { right: -9px; direction: rtl; }
  input[type=range]:disabled { cursor: default; }
  input[type=range]::-webkit-slider-runnable-track { height: 6px; border-radius: 4px; background: var(--track); }
  input[type=range]::-moz-range-track { height: 6px; border-radius: 4px; background: var(--track); }
  input[type=range].power-slider {
    --track: linear-gradient(to right,
      var(--fill) 0 var(--level, 0%),
      color-mix(in srgb, var(--fill) 32%, var(--card-background-color)) var(--level, 0%) var(--available, 100%),
      var(--rail) var(--available, 100%) 100%);
  }
  input[type=range].power-slider[data-overdrive] {
    --track:
      linear-gradient(to right,
        transparent calc(var(--nominal) - 1px),
        var(--card-background-color) calc(var(--nominal) - 1px) calc(var(--nominal) + 1px),
        transparent calc(var(--nominal) + 1px)),
      linear-gradient(to right,
        var(--fill) 0 var(--level, 0%),
        color-mix(in srgb, var(--fill) 32%, var(--card-background-color)) var(--level, 0%) var(--available, 100%),
        var(--rail) var(--available, 100%) 100%);
  }
  input[type=range].power-slider::-webkit-slider-runnable-track { height: 8px; }
  input[type=range].power-slider::-moz-range-track { height: 8px; }
  input[type=range]::-webkit-slider-thumb { appearance: none; width: 18px; height: 18px; margin-top: -6px;
    background: var(--fill); border: 2px solid var(--card-background-color); border-radius: 50%; outline: 1px solid var(--fill); }
  input[type=range].power-slider::-webkit-slider-thumb { margin-top: -5px; }
  input[type=range]::-moz-range-thumb { width: 14px; height: 14px; background: var(--fill);
    border: 2px solid var(--card-background-color); border-radius: 50%; outline: 1px solid var(--fill); }
  @media (forced-colors: active) {
    input[type=range] { --fill: Highlight; --track: CanvasText; forced-color-adjust: none; }
  }
  :is(.confirm-dialog, .calibration-dialog) { box-sizing: border-box; width: min(360px, calc(100vw - 32px));
    max-height: calc(100dvh - 32px); padding: 20px; border: 1px solid var(--divider-color);
    border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-dialog-surface-background, var(--card-background-color));
    color: var(--primary-text-color); overflow-wrap: anywhere;
    box-shadow: 0 8px 24px rgb(0 0 0 / 24%); }
  :is(.confirm-dialog, .calibration-dialog)::backdrop { background: rgb(0 0 0 / 50%); }
  .calibration-dialog { width: min(400px, calc(100vw - 32px)); line-height: 1.45; }
  @media (max-width: 360px) {
    .confirm-dialog .actions { flex-direction: column; }
  }
  .calibration-dialog p { margin: 0; }
  .confirm-dialog p { margin: 0 0 20px; font-size: var(--type-body); color: var(--primary-text-color);
    line-height: 1.45; text-wrap: pretty; white-space: pre-line; }
  .big { justify-content: space-between; flex-wrap: wrap; align-items: last baseline; }
  .big .value, .stepper strong { font-size: var(--type-target); font-weight: var(--weight-emphasis); line-height: 1.15; }
  .big .metric .value { font-size: var(--type-reading); }
  .big .unit { font-size: var(--type-section); font-weight: var(--weight-normal); margin-inline-start: 4px; color: var(--muted); }
  .stepper { text-align: center; }
  .stepper:only-child { flex: 1; justify-content: space-between; }
  .stepper small { display: block; font-size: var(--type-meta); color: var(--muted); }
  .timeline { direction: ltr; position: relative; margin-top: 4px; }
  .timeline::after, .pump-now, .schedule-now {
    position: absolute; border-left: 1px dashed var(--primary-text-color); pointer-events: none;
  }
  .timeline::after { content: ''; left: var(--now); top: -4px; height: 18px; }
  .timeline::after, .pump-now { filter: drop-shadow(1px 0 var(--card-background-color)); }
  .bar, .meter .track { position: relative; height: 7px; border-radius: 4px;
    background: var(--rail); overflow: hidden; }
  .timeline .bar { height: 10px; }
  .seg-on { position: absolute; inset-block: 0; min-width: 3px; background: var(--instrument);
    box-shadow: -2px 0 var(--card-background-color); }
  .hours { display: grid; grid-template-columns: 1fr 2fr 2fr 2fr 1fr; text-align: center;
    font-size: var(--type-axis); margin-top: 6px; color: var(--muted); }
  .hours :first-child { text-align: left; }
  .hours :last-child { text-align: right; }
  @container (max-width: 290px) {
    .hours { grid-template-columns: 1fr 2fr 1fr; }
    .hours :nth-child(even) { display: none; }
  }
  .meterhead { display: flex; justify-content: space-between; font-size: var(--type-meta); color: var(--secondary-text-color); }
  .meterhead strong { color: var(--primary-text-color); }
  .meter .track { margin-top: 6px; }
  .meter .track i { display: block; height: 100%; background: var(--instrument); }
  .power-meter[data-over] .track i { background: var(--error-color); }
  .power-meter[data-over] .meterhead strong { color: var(--error-ink); }
  ${controlStates}
  @container (max-width: 335px) {
    .grid3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .grid3 label:last-child { grid-column: 1 / -1; }
    .device-mark svg { width: 20px; height: 20px; }
    input { padding: 0 6px; }
    .stepper { flex: 1; justify-content: space-between; min-width: 160px; }
  }
`;
