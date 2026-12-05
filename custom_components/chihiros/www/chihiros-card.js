/*
 * Chihiros device card, served by the Chihiros integration.
 *
 *   type: custom:chihiros-card        (custom:chihiros-pump-card is the same card)
 *   device: <device id of a Chihiros dosing pump, lamp, heater or CO2 controller>
 *   title: optional heading (default: the device name)
 *   colors: optional list of channel colors of a pump, e.g. ["#0d9488", "#7c3aed"]
 *
 * The integration tells the card what kind of device it shows and which entity
 * plays which part (websocket command chihiros/device_entities); the card reads
 * their states and calls their services, so it works with any channel count,
 * schedule type and lamp model.
 */

const COLORS = ["#0d9488", "#7c3aed", "#2563eb", "#db2777", "#ca8a04", "#ea580c", "#0891b2", "#65a30d"];
const LOW = 0.2;
const STEP_DELAY = 1200;
const RING = 2 * Math.PI * 26;

const TEXT = {
  hu: {
    channels: (n) => `${n} csatorna`,
    dosedToday: (ml) => `ma ${ml} mL adagolva`,
    unavailable: "Nem elérhető",
    available: "Elérhető",
    unavailableNote: "A pumpa most nem érhető el Bluetooth-on. Az ütemezés a pumpán fut tovább; a gombok újra működnek, amint visszajön.",
    pump: (n) => `${n}. pumpa`,
    unnamed: "Nincs megnevezve",
    noSize: "Tartályméret nincs megadva",
    lasts: (d) => `elég még ${d} napig`,
    lastsLow: (d) => `elég még ${d} napig – hamarosan tölteni kell`,
    off: "Ütemezés kikapcsolva",
    everyHour: (ml, m) => `óránként ${ml} mL, minden óra ${m}. percében`,
    perDay: (ml) => `${ml} mL/nap`,
    doses: (n) => `${n} adag`,
    between: (a, b, n) => `${a}–${b} között ${n} adag`,
    draft: (type) => `A(z) „${type}” típus még nincs a pumpára írva. Mentsd az ütemezést a beállításokban.`,
    doseNow: (ml) => `Adagolás most · ${ml} mL`,
    refilled: "Feltöltöttem",
    refillConfirm: (name) => `Feltöltötted a(z) ${name} tartályát? A szint a tartály méretére áll vissza.`,
    settings: (n) => `${n}. pumpa beállításai`,
    back: "Vissza",
    liquid: "Folyadék neve",
    type: "Ütemezés típusa",
    days: "Napok",
    doseTime: "Adagolás ideje",
    dailyDose: "Napi mennyiség (mL)",
    hourlyMinute: "Perc minden órában",
    time: "Időpont",
    amount: "Mennyiség (mL)",
    unusedSlot: "0 mL = nem használt időpont.",
    total: (ml) => `Napi összesen: ${ml} mL`,
    start: "Kezdete",
    end: "Vége",
    count: "Adag",
    containerSize: "Tartály mérete (mL)",
    manualDose: "Kézi adag (mL)",
    saveSchedule: "Ütemezés mentése",
    applyLightSchedule: "Fényütemezés cseréje",
    scheduleDraft: "Ütemezéstervezet",
    mode: "Mód",
    autoMode: "Automatikus mód",
    co2Manage: "Az időszakokat az integráció beállításaiban adhatod hozzá vagy törölheted.",
    switchLabel: (n, on) => `${n}. pumpa ütemezése ${on ? "be" : "ki"}`,
    noDevice: "Válassz egy Chihiros eszközt a kártya beállításaiban.",
    notFound: "Ez az eszköz nem Chihiros eszköz, vagy még nem töltődött be.",
    unsupported: "Ehhez az eszköztípushoz még nincs kártyanézet.",
    settingsOf: "Beállítások",
    now: "most",
    unused: "Azonos kezdés és vég = nem használt időszak.",
    period: (n) => `${n}. időszak`,
    heating: (w) => `Fűt · ${w} W`,
    idle: "Nem fűt",
    target: "Cél",
    lower: "Célhőmérséklet le",
    raise: "Célhőmérséklet fel",
    alarm: (text) => `Riasztás: ${text}`,
    power: "Teljesítmény (W)",
    protection: "Védelmi hőmérséklet",
    calibration: "Hőmérséklet-kalibráció",
    autoPower: "Automatikus teljesítménynövelés",
    backlight: "Háttérvilágítás",
    unit: "Mértékegység",
    temp: "Hőmérséklet",
    lightOn: "Bekapcsolás",
    lightOff: "Kikapcsolás",
    ramp: "Felfutás (perc)",
    level: "Fényerő (%)",
    temporary: (min) => `Ideiglenes fény · ${min} perc`,
    temporaryDuration: "Ideiglenes fény időtartama (perc)",
    temporaryBrightness: "Ideiglenes fény fényereje (%)",
    acclimatization: "Szoktatás",
    acclimWeeks: "Szoktatás hetei",
    acclimStart: "Szoktatás kezdő fényereje (%)",
    lightPlan: (on, off, level) => `${on}–${off} · ${level}%`,
    brightness: (name) => `${name} fényereje`,
    co2Now: (on) => (on ? "CO2 ütemezés szerint: be" : "CO2 ütemezés szerint: ki"),
    co2Next: (on, at) => (on ? `kikapcsol ${at}-kor` : `bekapcsol ${at}-kor`),
    noPeriods: "Nincs időszak",
    remaining: "Tartályban most (mL)",
    currentPower: "Jelenlegi teljesítmény",
    lamp: "Lámpa",
    lampOn: "Bekapcsolva",
    lampOff: "Kikapcsolva",
    colors: { R: "Piros", G: "Zöld", B: "Kék", W: "Fehér" },
    fan: "Ventilátor",
    channel: (n) => `${n}. csatorna`,
    speed: "Sebesség",
    preRun: "Előfutás (mp)",
    stirChannels: (n) => `${n} keverőcsatorna`,
  },
  en: {
    channels: (n) => `${n} channels`,
    dosedToday: (ml) => `${ml} mL dosed today`,
    unavailable: "Unavailable",
    available: "Available",
    unavailableNote: "The pump can't be reached over Bluetooth right now. Its schedule keeps running on the pump; the buttons work again once it is back.",
    pump: (n) => `Pump ${n}`,
    unnamed: "Unnamed",
    noSize: "Container size not set",
    lasts: (d) => `lasts ${d} more days`,
    lastsLow: (d) => `lasts ${d} more days – refill soon`,
    off: "Schedule off",
    everyHour: (ml, m) => `${ml} mL every hour at minute ${m}`,
    perDay: (ml) => `${ml} mL/day`,
    doses: (n) => `${n} doses`,
    between: (a, b, n) => `${n} doses between ${a} and ${b}`,
    draft: (type) => `The "${type}" type is not on the pump yet. Save the schedule in settings.`,
    doseNow: (ml) => `Dose now · ${ml} mL`,
    refilled: "Refilled",
    refillConfirm: (name) => `Did you refill ${name}? The level resets to the container size.`,
    settings: (n) => `Pump ${n} settings`,
    back: "Back",
    liquid: "Liquid name",
    type: "Schedule type",
    days: "Days",
    doseTime: "Dose time",
    dailyDose: "Daily dose (mL)",
    hourlyMinute: "Minute of each hour",
    time: "Time",
    amount: "Dose (mL)",
    unusedSlot: "0 mL = unused time.",
    total: (ml) => `Daily total: ${ml} mL`,
    start: "Start",
    end: "End",
    count: "Doses",
    containerSize: "Container size (mL)",
    manualDose: "Manual dose (mL)",
    saveSchedule: "Save schedule",
    applyLightSchedule: "Replace light schedule",
    scheduleDraft: "Schedule draft",
    mode: "Mode",
    autoMode: "Auto Mode",
    co2Manage: "Add or remove windows in the integration’s Configure dialog.",
    switchLabel: (n, on) => `Pump ${n} schedule ${on ? "on" : "off"}`,
    noDevice: "Choose a Chihiros device in the card settings.",
    notFound: "This device is not a Chihiros device, or it has not loaded yet.",
    unsupported: "This kind of device has no card view yet.",
    settingsOf: "Settings",
    now: "now",
    unused: "Same start and end = unused period.",
    period: (n) => `Period ${n}`,
    heating: (w) => `Heating · ${w} W`,
    idle: "Not heating",
    target: "Target",
    lower: "Lower target temperature",
    raise: "Raise target temperature",
    alarm: (text) => `Alarm: ${text}`,
    power: "Power (W)",
    protection: "Protection temperature",
    calibration: "Temperature calibration",
    autoPower: "Automatic power increase",
    backlight: "Backlight",
    unit: "Unit",
    temp: "Temperature",
    lightOn: "On",
    lightOff: "Off",
    ramp: "Ramp (min)",
    level: "Brightness (%)",
    temporary: (min) => `Temporary light · ${min} min`,
    temporaryDuration: "Temporary light duration (min)",
    temporaryBrightness: "Temporary light brightness (%)",
    acclimatization: "Acclimatization",
    acclimWeeks: "Acclimatization weeks",
    acclimStart: "Acclimatization start brightness (%)",
    lightPlan: (on, off, level) => `${on}–${off} · ${level}%`,
    brightness: (name) => `${name} brightness`,
    co2Now: (on) => (on ? "CO2 scheduled on" : "CO2 scheduled off"),
    co2Next: (on, at) => (on ? `turns off at ${at}` : `turns on at ${at}`),
    noPeriods: "No periods",
    remaining: "In the container now (mL)",
    currentPower: "Current power",
    lamp: "Lamp",
    lampOn: "On",
    lampOff: "Off",
    colors: { R: "Red", G: "Green", B: "Blue", W: "White" },
    fan: "Fan",
    channel: (n) => `Channel ${n}`,
    speed: "Speed",
    preRun: "Pre-run (s)",
    stirChannels: (n) => `${n} stirring channels`,
  },
};

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const num = (value) => {
  const n = parseFloat(value);
  return Number.isFinite(n) ? n : null;
};
const fmt = (value, digits = 1) => {
  const n = num(value);
  return n === null ? "–" : String(Math.round(n * 10 ** digits) / 10 ** digits).replace(".", ",");
};
const hhmm = (value) => (value && value.length >= 5 ? value.slice(0, 5) : "");
const minutes = (value) => (value ? Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5)) : null);
const ICON = {
  back: '<path d="M15 18l-6-6 6-6"></path>',
  tune:
    '<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12"></path><circle cx="16" cy="6" r="2"></circle><circle cx="10" cy="12" r="2"></circle><circle cx="18" cy="18" r="2"></circle>',
  minus: '<path d="M5 12h14"></path>',
  plus: '<path d="M12 5v14M5 12h14"></path>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[name]}</svg>`;

class ChihirosCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        { name: "device", required: true, selector: { device: { integration: "chihiros" } } },
        { name: "title", selector: { text: {} } },
      ],
    };
  }

  static getStubConfig() {
    return { device: "" };
  }

  setConfig(config) {
    this._config = { ...config };
    this._layout = undefined;
    this._view = 0;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._config?.device && this._layout === undefined && !this._loading) this._load();
    this._render();
  }

  getCardSize() {
    return 2 + 3 * (this._layout?.channels?.length ?? 2);
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  get _t() {
    const lang = (this._hass?.locale?.language || this._hass?.language || "en").slice(0, 2);
    return TEXT[lang] || TEXT.en;
  }

  async _load() {
    this._loading = true;
    try {
      this._layout = await this._hass.callWS({ type: "chihiros/device_entities", device_id: this._config.device });
    } catch (err) {
      this._layout = null;
    }
    this._loading = false;
    this._render();
  }

  _state(entityId) {
    return entityId ? this._hass.states[entityId] : undefined;
  }

  _value(entityId) {
    const stateObj = this._state(entityId);
    return stateObj && !["unknown", "unavailable"].includes(stateObj.state) ? stateObj.state : null;
  }

  _label(entityId, option) {
    const stateObj = this._state(entityId);
    if (!stateObj) return option ?? "";
    return this._hass.formatEntityState ? this._hass.formatEntityState(stateObj, option) : option ?? stateObj.state;
  }

  async _call(domain, service, entityId, data = {}) {
    if (!entityId) return;
    try {
      await this._hass.callService(domain, service, { entity_id: entityId, ...data });
    } catch (err) {
      this.dispatchEvent(
        new CustomEvent("hass-notification", { detail: { message: err.message || String(err) }, bubbles: true, composed: true })
      );
      this._render(true);
    }
  }

  _render(force = false) {
    if (!this._hass || !this._config) return;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    // Don't redraw under the cursor while a setting is being typed.
    if (!force && (this._dragging || this.shadowRoot.activeElement?.tagName === "INPUT")) return;
    const t = this._t;
    let body;
    if (!this._config.device) body = `<p class="note">${esc(t.noDevice)}</p>`;
    else if (this._layout === null) body = `<p class="note">${esc(t.notFound)}</p>`;
    else if (this._layout === undefined) body = "";
    else body = this._body();
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>${body}</ha-card>`;
    this._bind();
  }

  _body() {
    const kind = this._layout.kind;
    if (kind === "pump") return this._view ? this._settings(this._layout.channels[this._view - 1]) : this._overview();
    const views = {
      heater: [this._heater, this._heaterSettings],
      light: [this._light, this._lightSettings],
      co2: [this._co2, this._co2Settings],
      stirrer: [this._stirrer, this._stirrerSettings],
    }[kind];
    if (!views) return `<p class="note">${esc(this._t.unsupported)}</p>`;
    return (this._view ? views[1] : views[0]).call(this);
  }

  _p(key) {
    return this._layout.parts[key];
  }

  _head(sub, available) {
    const t = this._t;
    return `
      <header class="head">
        <div>
          <h2>${esc(this._config.title || this._layout.name)}</h2>
          <p class="sub">${esc(sub)}</p>
        </div>
        <span class="chip ${available ? "ok" : "off"}"><i></i>${esc(available ? t.available : t.unavailable)}</span>
      </header>`;
  }

  _settingsHead(title) {
    const t = this._t;
    return `
      <header class="head">
        <button class="icon" data-act="back" aria-label="${esc(t.back)}">${icon("back")}</button>
        <div class="grow"><h2>${esc(title)}</h2><p class="sub">${esc(t.settingsOf)}</p></div>
      </header>`;
  }

  _field(label, entityId, kind, extra = "") {
    const value = this._value(entityId);
    return `<label>${esc(label)}<input type="${kind}" data-entity="${esc(entityId || "")}"
      value="${esc(kind === "time" ? hhmm(value) : value ?? "")}" ${this._missing(entityId) ? "disabled" : ""} ${extra}></label>`;
  }

  // Not loaded (yet) or unreachable; an entity without a value can still be set.
  _missing(entityId) {
    const stateObj = this._state(entityId);
    return !stateObj || stateObj.state === "unavailable";
  }

  _switch(label, entityId, sub = "") {
    if (!entityId) return "";
    const on = this._state(entityId)?.state === "on";
    return `
      <div class="switchrow">
        <div class="grow"><strong>${esc(label)}</strong>${sub ? `<span>${esc(sub)}</span>` : ""}</div>
        <button class="switch ${on ? "on" : ""}" role="switch" aria-checked="${on}" aria-label="${esc(label)}"
          data-act="toggle-entity" data-entity="${esc(entityId)}"><i></i></button>
      </div>`;
  }

  _pressButton(label, entityId) {
    if (!entityId) return "";
    return `<div class="actions"><button data-act="press" data-entity="${esc(entityId)}"
      ${this._missing(entityId) ? "disabled" : ""}>${esc(label)}</button></div>`;
  }

  _modeOptions(entityId) {
    if (!entityId) return "";
    return `<fieldset><legend>${esc(this._t.mode)}</legend>${this._options(entityId, "chips")}</fieldset>`;
  }

  _options(entityId, cls) {
    const stateObj = this._state(entityId);
    const buttons = (stateObj?.attributes?.options || [])
      .map((option) => `<button class="opt ${stateObj.state === option ? "sel" : ""}" aria-pressed="${stateObj.state === option}"
        data-act="option" data-entity="${esc(entityId)}" data-option="${esc(option)}">${esc(this._label(entityId, option))}</button>`)
      .join("");
    return `<div class="${cls}">${buttons}</div>`;
  }

  // A day from 0 to 24 h with segments {start, end, label, opacity} in minutes and a "now" mark.
  _timeline(segments, color) {
    const now = new Date();
    const nowMin = now.getHours() * 60 + now.getMinutes();
    const parts = [];
    for (const seg of segments) {
      const pieces = seg.end > seg.start ? [[seg.start, seg.end]] : [[seg.start, 1440], [0, seg.end]];
      for (const [a, b] of pieces) {
        if (b <= a) continue;
        parts.push(`<span class="seg-on" style="left:${(a / 14.4).toFixed(2)}%;width:${((b - a) / 14.4).toFixed(2)}%;
          background:${color};opacity:${seg.opacity ?? 1}">${b - a >= 150 ? esc(seg.label || "") : ""}</span>`);
      }
    }
    return `
      <div class="timeline" role="img" aria-label="${esc(segments.map((s) => s.title || s.label).join(", "))}">
        <div class="bar">${parts.join("")}<i class="now" style="left:${(nowMin / 14.4).toFixed(2)}%"></i></div>
        <div class="hours"><span>0</span><span>6</span><span>12</span><span>18</span><span>24</span></div>
      </div>`;
  }

  _available(entityId) {
    return this._state(entityId)?.state !== "unavailable";
  }

  // Heater ------------------------------------------------------------------

  _scenes() {
    const scenes = [];
    for (let n = 1; n <= 5; n++) {
      const start = hhmm(this._value(this._p(`heater_scene_${n}_start`)));
      const end = hhmm(this._value(this._p(`heater_scene_${n}_end`)));
      const temp = this._value(this._p(`heater_scene_${n}_temperature`));
      if (start && end && start !== end) scenes.push({ n, start, end, temp });
    }
    return scenes;
  }

  _heater() {
    const t = this._t;
    const tempId = this._p("heater_current_temperature_celsius") || this._p("heater_current_temperature_fahrenheit");
    const unit = this._state(tempId)?.attributes?.unit_of_measurement || "°C";
    const targetId = this._p("heater_temperature");
    const target = this._pending?.[targetId] ?? this._value(targetId);
    const power = num(this._value(this._p("heater_measured_power_watts")));
    const alarm = this._value(this._p("heater_alarms"));
    const modeId = this._p("heater_mode");
    const scenes = this._scenes();
    return `
      ${this._head(power ? t.heating(fmt(power, 0)) : t.idle, this._available(tempId))}
      <div class="big">
        <div><span class="value">${fmt(this._value(tempId))}</span><span class="unit">${esc(unit)}</span></div>
        <div class="stepper">
          <button class="icon" data-act="step" data-entity="${esc(targetId || "")}" data-dir="-1" aria-label="${esc(t.lower)}">${icon("minus")}</button>
          <div><small>${esc(t.target)}</small><strong>${fmt(target)} ${esc(unit)}</strong></div>
          <button class="icon" data-act="step" data-entity="${esc(targetId || "")}" data-dir="1" aria-label="${esc(t.raise)}">${icon("plus")}</button>
        </div>
      </div>
      ${this._powerMeter(power)}
      ${alarm && alarm !== "ok" ? `<p class="warn">${esc(t.alarm(this._label(this._p("heater_alarms"), alarm)))}</p>` : ""}
      ${this._modeOptions(modeId)}
      ${scenes.length ? `<p class="hint">${esc(t.scheduleDraft)}</p>` + this._timeline(
        scenes.map((s) => ({ start: minutes(s.start), end: minutes(s.end), label: `${fmt(s.temp)}°`, title: `${s.start}–${s.end} ${fmt(s.temp)}°` })),
        "#ea580c"
      ) : ""}
      <div class="actions"><button data-act="open">${icon("tune")} ${esc(t.settingsOf)}</button></div>`;
  }

  _powerMeter(power) {
    const t = this._t;
    const max = num(this._value(this._p("heater_power_watts"))) ?? num(this._value(this._p("heater_power")));
    const share = max ? Math.max(0, Math.min(1, (power ?? 0) / max)) : 0;
    return `
      <div class="meter">
        <div class="meterhead"><span>${esc(t.currentPower)}</span>
          <strong>${fmt(power, 0)} W${max ? ` / ${fmt(max, 0)} W` : ""}</strong></div>
        <div class="track"><i style="width:${(share * 100).toFixed(1)}%"></i></div>
      </div>`;
  }

  _heaterSettings() {
    const t = this._t;
    const rows = [1, 2, 3, 4, 5]
      .map((n) => `<div class="grid3"><b class="rowlabel">${esc(t.period(n))}</b>
        ${this._field(t.lightOn, this._p(`heater_scene_${n}_start`), "time")}
        ${this._field(t.lightOff, this._p(`heater_scene_${n}_end`), "time")}
        ${this._field(t.temp, this._p(`heater_scene_${n}_temperature`), "number", 'step="0.5"')}</div>`)
      .join("");
    return `
      ${this._settingsHead(this._config.title || this._layout.name)}
      <p class="hint">${esc(t.scheduleDraft)} · ${esc(t.unused)}</p>${rows}
      ${this._pressButton(t.saveSchedule, this._p("heater_schedule_save"))}
      <div class="grid2">
        ${this._field(t.power, this._p("heater_power"), "number")}
        ${this._field(t.protection, this._p("heater_protector_temperature"), "number", 'step="0.5"')}
        ${this._field(t.calibration, this._p("heater_calibration_temperature"), "number", 'step="0.1"')}
      </div>
      ${this._switch(t.autoPower, this._p("heater_auto_heating"))}
      ${this._switch(t.backlight, this._p("heater_backlight"))}
      ${this._p("heater_temperature_unit") ? `<fieldset><legend>${esc(t.unit)}</legend>${this._options(this._p("heater_temperature_unit"), "chips")}</fieldset>` : ""}`;
  }

  // Lamp --------------------------------------------------------------------

  _light() {
    const t = this._t;
    const lights = this._layout.lights;
    const on = hhmm(this._value(this._p("light_on_time")));
    const off = hhmm(this._value(this._p("light_off_time")));
    const level = this._value(this._p("light_brightness")) ?? "100";
    const ramp = num(this._value(this._p("light_ramp_minutes"))) ?? 0;
    const scheduleId = this._p("auto_mode");
    const plan = on && off ? t.lightPlan(on, off, fmt(level, 0)) : "";
    const anyOn = lights.some((id) => this._state(id)?.state === "on");
    const rows = this._lampPower(lights, anyOn) + lights.map((id) => this._lightSliders(id, anyOn)).join("");
    let timeline = "";
    if (on && off && on !== off) {
      const a = minutes(on);
      const b = minutes(off);
      const span = (b - a + 1440) % 1440;
      const r = Math.min(ramp, span / 2);
      timeline = `<p class="hint">${esc(t.scheduleDraft)} · ${esc(plan)}</p>` + this._timeline(
        [
          { start: a, end: (a + r) % 1440, opacity: 0.45 },
          { start: (a + r) % 1440, end: (b - r + 1440) % 1440, label: `${fmt(level, 0)}%`, title: plan },
          { start: (b - r + 1440) % 1440, end: b, opacity: 0.45 },
        ].filter((s) => s.start !== s.end),
        "#eab308"
      );
    }
    const temporaryId = this._p("light_temporary_light");
    const acclimating = this._state(this._p("light_acclimatization"))?.state === "on";
    return `
      ${this._head(acclimating ? t.acclimatization : "", lights.some((id) => this._available(id)))}
      ${rows}
      ${this._fanRow()}
      ${this._switch(t.autoMode, scheduleId)}
      ${timeline}
      <div class="actions">
        ${temporaryId ? `<button class="${this._state(temporaryId)?.state === "on" ? "active" : ""}" data-act="toggle-entity"
          data-entity="${esc(temporaryId)}" aria-pressed="${this._state(temporaryId)?.state === "on"}">${esc(t.temporary(fmt(this._value(this._p("light_temporary_minutes")), 0)))}</button>` : ""}
        <button data-act="open">${icon("tune")} ${esc(t.settingsOf)}</button>
      </div>`;
  }

  _lampPower(lights, anyOn) {
    const t = this._t;
    if (!lights.length) return "";
    return `
      <div class="switchrow">
        <div class="grow"><strong>${esc(t.lamp)}</strong><span>${esc(anyOn ? t.lampOn : t.lampOff)}</span></div>
        <button class="switch ${anyOn ? "on" : ""}" role="switch" aria-checked="${anyOn}" aria-label="${esc(t.lamp)}"
          data-act="lamp-power" data-on="${anyOn}"><i></i></button>
      </div>`;
  }

  // One slider per colour channel: a white-only lamp's light entities, or the channels of an RGB(W) light.
  _lightSliders(id, enabled) {
    const t = this._t;
    const stateObj = this._state(id);
    if (!stateObj) return "";
    const on = stateObj.state === "on";
    const modes = stateObj.attributes.supported_color_modes || [];
    const pending = this._pendingLight?.[id];
    const slider = (label, pct, index) => `
      <div class="lightrow">
        <div class="grow"><strong>${esc(label)}</strong><span data-pct="${esc(id)}:${index}">${pct}%</span></div>
        <input type="range" min="0" max="100" value="${pct}" data-light="${esc(id)}" data-index="${index}"
          ${enabled ? "" : "disabled"} aria-label="${esc(t.brightness(label))}">
      </div>`;
    if (modes.includes("rgb") || modes.includes("rgbw")) {
      const white = modes.includes("rgbw");
      const comps = (white ? stateObj.attributes.rgbw_color : stateObj.attributes.rgb_color) || [255, 255, 255, 255];
      const bright = (stateObj.attributes.brightness ?? 255) / 255;
      const pcts = pending || comps.slice(0, white ? 4 : 3).map((c) => (on ? Math.round((c / 255) * bright * 100) : 0));
      return (white ? ["R", "G", "B", "W"] : ["R", "G", "B"]).map((c, i) => slider(t.colors[c], pcts[i], i)).join("");
    }
    const pct = pending ? pending[0] : on ? Math.round(((stateObj.attributes.brightness ?? 255) / 255) * 100) : 0;
    const name = stateObj.attributes.friendly_name?.replace(this._layout.name, "").trim() || id;
    return slider(name, pct, 0);
  }

  _fanRow() {
    const t = this._t;
    const id = this._p("fan");
    if (!id) return "";
    const stateObj = this._state(id);
    const bits = [
      stateObj?.attributes?.preset_mode === "Auto" ? "Auto" : `${stateObj?.attributes?.percentage ?? 0}%`,
      this._value(this._p("fan_rpm")) !== null ? `${fmt(this._value(this._p("fan_rpm")), 0)} rpm` : "",
      this._value(this._p("fan_temperature_celsius")) !== null ? `${fmt(this._value(this._p("fan_temperature_celsius")))} °C` : "",
    ].filter(Boolean);
    return this._switch(t.fan, id, bits.join(" · "));
  }

  // Magnetic stirrer --------------------------------------------------------

  _stirrer() {
    const t = this._t;
    const channels = this._layout.channels || [];
    const rows = channels
      .map((ch) => {
        const e = ch.entities;
        const speedObj = this._state(e.speed);
        const speed = this._pending?.[e.speed] ?? num(this._value(e.speed));
        return `
          ${this._switch(t.channel(ch.channel), e.switch, speed === null ? "" : `${t.speed}: ${fmt(speed, 0)}`)}
          ${speedObj ? `<div class="lightrow"><div class="grow"><span>${esc(t.speed)}</span></div>
            <input type="range" min="${speedObj.attributes.min ?? 1}" max="${speedObj.attributes.max ?? 100}"
              step="${speedObj.attributes.step ?? 1}" value="${speed ?? 0}" data-number="${esc(e.speed)}"
              aria-label="${esc(`${t.channel(ch.channel)} ${t.speed}`)}"></div>` : ""}`;
      })
      .join("");
    return `
      ${this._head(t.stirChannels(channels.length), channels.some((ch) => this._available(ch.entities.switch)))}
      ${rows}
      <div class="actions"><button data-act="open">${icon("tune")} ${esc(t.settingsOf)}</button></div>`;
  }

  _stirrerSettings() {
    const t = this._t;
    const rows = (this._layout.channels || [])
      .map((ch) => `<div class="grid2"><b class="rowlabel">${esc(t.channel(ch.channel))}</b>
        ${this._field(t.speed, ch.entities.speed, "number")}
        ${ch.entities.pre_run ? this._field(t.preRun, ch.entities.pre_run, "number", 'min="0"') : "<span></span>"}</div>`)
      .join("");
    return `${this._settingsHead(this._config.title || this._layout.name)}${rows}`;
  }

  _lightSettings() {
    const t = this._t;
    const apply = this._p("light_schedule_apply");
    return `
      ${this._settingsHead(this._config.title || this._layout.name)}
      ${this._switch(t.autoMode, this._p("auto_mode"))}
      ${apply ? `<p class="hint">${esc(t.scheduleDraft)}</p>
        <div class="grid2">
          ${this._field(t.lightOn, this._p("light_on_time"), "time")}
          ${this._field(t.lightOff, this._p("light_off_time"), "time")}
          ${this._field(t.ramp, this._p("light_ramp_minutes"), "number", 'min="0"')}
          ${this._field(t.level, this._p("light_brightness"), "number", 'min="0" max="100"')}
        </div>
        ${this._pressButton(t.applyLightSchedule, apply)}` : ""}
      ${this._switch(t.acclimatization, this._p("light_acclimatization"))}
      <div class="grid2">
        ${this._p("light_acclim_weeks") ? this._field(t.acclimWeeks, this._p("light_acclim_weeks"), "number", 'min="1"') : ""}
        ${this._p("light_acclim_start") ? this._field(t.acclimStart, this._p("light_acclim_start"), "number", 'min="10" max="99"') : ""}
        ${this._field(t.temporaryDuration, this._p("light_temporary_minutes"), "number", 'min="1" max="120"')}
        ${this._field(t.temporaryBrightness, this._p("light_temporary_brightness"), "number", 'min="1" max="100"')}
      </div>`;
  }

  // CO2 ---------------------------------------------------------------------

  _co2Rows() {
    return Object.entries(this._layout.parts)
      .flatMap(([key, schedule]) => {
        const match = /^co2_schedule(_(\d+))?$/.exec(key);
        if (!match) return [];
        const suffix = match[1] ?? "";
        return [{ n: Number(match[2] ?? 1), schedule, start: this._p(`co2_start${suffix}`), end: this._p(`co2_end${suffix}`) }];
      })
      .sort((a, b) => a.n - b.n);
  }

  _co2() {
    const t = this._t;
    const rows = this._co2Rows();
    const periods = rows
      .filter((row) => this._value(row.schedule) === "on")
      .map((row) => ({ start: hhmm(this._value(row.start)), end: hhmm(this._value(row.end)) }))
      .filter((p) => p.start && p.end && p.start !== p.end);
    const available = rows.some((row) => this._available(row.schedule));
    let status = available ? t.off : rows.length ? "" : t.noPeriods;
    if (periods.length) {
      const now = new Date();
      const nowMin = now.getHours() * 60 + now.getMinutes();
      const inside = (p) => {
        const a = minutes(p.start);
        const b = minutes(p.end);
        return a < b ? nowMin >= a && nowMin < b : nowMin >= a || nowMin < b;
      };
      const active = periods.find(inside);
      const upcoming = periods
        .map((p) => ({ p, wait: (minutes(p.start) - nowMin + 1440) % 1440 }))
        .sort((x, y) => x.wait - y.wait)[0];
      status = active ? `${t.co2Now(true)} · ${t.co2Next(true, active.end)}` : upcoming ? `${t.co2Now(false)} · ${t.co2Next(false, upcoming.p.start)}` : t.co2Now(false);
    }
    return `
      ${this._head(status, available)}
      ${rows.map((row) => {
        const start = hhmm(this._value(row.start));
        const end = hhmm(this._value(row.end));
        return this._switch(t.period(row.n), row.schedule, start && end ? `${start}–${end}` : "");
      }).join("")}
      ${periods.length ? this._timeline(
        periods.map((p) => ({ start: minutes(p.start), end: minutes(p.end), label: `${p.start}–${p.end}` })),
        "#16a34a"
      ) : ""}
      <div class="actions"><button data-act="open">${icon("tune")} ${esc(t.settingsOf)}</button></div>`;
  }

  _co2Settings() {
    const t = this._t;
    const rows = this._co2Rows()
      .map((row) => {
        const disabled = this._value(row.schedule) === "on" ? "disabled" : "";
        return `${this._switch(t.period(row.n), row.schedule)}
          <div class="grid2">${this._field(t.lightOn, row.start, "time", disabled)}${this._field(t.lightOff, row.end, "time", disabled)}</div>`;
      })
      .join("");
    return `
      ${this._settingsHead(this._config.title || this._layout.name)}
      ${rows}<p class="hint">${esc(t.co2Manage)}</p>`;
  }

  _color(index) {
    return this._config.colors?.[index] || COLORS[index % COLORS.length];
  }

  _overview() {
    const t = this._t;
    const channels = this._layout.channels;
    const available = channels.some((ch) => this._state(ch.entities.dose)?.state !== "unavailable");
    const today = channels.reduce((sum, ch) => sum + (num(this._value(ch.entities.dosed_today)) ?? 0), 0);
    return `
      <header class="head">
        <div>
          <h2>${esc(this._config.title || this._layout.name)}</h2>
          <p class="sub">${esc(t.channels(channels.length))} · ${esc(t.dosedToday(fmt(today)))}</p>
        </div>
        <span class="chip ${available ? "ok" : "off"}"><i></i>${esc(available ? t.available : t.unavailable)}</span>
      </header>
      ${available ? "" : `<p class="note">${esc(t.unavailableNote)}</p>`}
      ${channels.map((ch, i) => this._channel(ch, i)).join("")}`;
  }

  _channel(ch, index) {
    const t = this._t;
    const e = ch.entities;
    const n = ch.channel;
    const size = num(this._value(e.container_size));
    const remaining = num(this._value(e.container_remaining));
    const share = size && remaining !== null ? Math.max(0, Math.min(1, remaining / size)) : null;
    const days = num(this._value(e.days_left));
    let level = t.noSize;
    if (share !== null) {
      const lasts = days === null ? "" : ` · ${(share < LOW ? t.lastsLow : t.lasts)(Math.round(days))}`;
      level = `${fmt(remaining, 0)} / ${fmt(size, 0)} mL${lasts}`;
    }
    const on = this._state(e.schedule)?.state === "on";
    const written = this._state(e.schedule)?.attributes?.schedule_type;
    const chosen = this._value(e.schedule_type);
    const draft = chosen && chosen !== written ? t.draft(this._label(e.schedule_type, chosen)) : "";
    const ring = share === null ? "#e8ebef" : share < LOW ? "#dc6803" : this._color(index);
    const liquid = this._value(e.liquid) || t.unnamed;
    const doseMl = fmt(this._value(e.dose_volume));
    return `
      <article>
        <div class="row">
          <div class="ring">
            <svg viewBox="0 0 64 64" role="img" aria-label="${esc(level)}">
              <circle cx="32" cy="32" r="26" class="track"></circle>
              <circle cx="32" cy="32" r="26" class="fill" stroke="${ring}"
                stroke-dasharray="${(RING * (share ?? 0)).toFixed(1)} ${RING.toFixed(1)}" transform="rotate(-90 32 32)"></circle>
            </svg>
            <span>${share === null ? "–" : `${Math.round(share * 100)}%`}</span>
          </div>
          <div class="info">
            <div><strong>${esc(liquid)}</strong><small>${esc(t.pump(n))}</small></div>
            <span>${esc(level)}</span>
            <span>${esc(on ? this._label(e.schedule_type, written) : t.off)}</span>
          </div>
          <button class="switch ${on ? "on" : ""}" role="switch" aria-checked="${on}" aria-label="${esc(t.switchLabel(n, on))}"
            data-act="toggle" data-ch="${index}"><i></i></button>
        </div>
        ${draft ? `<p class="warn">${esc(draft)}</p>` : ""}
        <div class="actions">
          <button data-act="dose" data-ch="${index}">${esc(t.doseNow(doseMl))}</button>
          <button data-act="refill" data-ch="${index}">${esc(t.refilled)}</button>
          <button class="icon" data-act="open" data-ch="${index}" aria-label="${esc(t.settings(n))}">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12"></path>
            <circle cx="16" cy="6" r="2"></circle><circle cx="10" cy="12" r="2"></circle><circle cx="18" cy="18" r="2"></circle></svg>
          </button>
        </div>
      </article>`;
  }

  _plan(e) {
    const t = this._t;
    const type = this._value(e.schedule_type);
    const parts = [this._label(e.schedule_type, type), this._label(e.days, this._value(e.days)).toLowerCase()];
    const daily = num(this._value(e.daily_dose));
    if (type === "single") parts.push(hhmm(this._value(e.dose_time)), `${fmt(daily)} mL`);
    if (type === "auto") parts.push(t.perDay(fmt(daily)), t.everyHour(fmt((daily ?? 0) / 24, 2), this._value(e.hourly_minute) ?? 0));
    if (type === "timer") {
      for (let slot = 1; slot <= 4; slot++) {
        const ml = num(this._value(e[`timer_${slot}_ml`]));
        if (ml) parts.push(`${hhmm(this._value(e[`timer_${slot}_time`]))} ${fmt(ml)} mL`);
      }
    }
    if (type === "free") {
      for (const w of [1, 2]) {
        const count = num(this._value(e[`window_${w}_count`]));
        if (count) parts.push(t.between(hhmm(this._value(e[`window_${w}_start`])), hhmm(this._value(e[`window_${w}_end`])), count));
      }
      parts.push(t.perDay(fmt(daily)));
    }
    return parts.filter(Boolean).join(" · ");
  }

  _settings(ch) {
    const t = this._t;
    const e = ch.entities;
    const type = this._value(e.schedule_type);
    const typeObj = this._state(e.schedule_type);
    const daysObj = this._state(e.days);
    const liquid = this._value(e.liquid) || t.unnamed;
    const field = (label, part, kind, extra = "") => {
      const value = this._value(e[part]);
      return `<label>${esc(label)}<input type="${kind}" data-entity="${esc(e[part] || "")}"
        value="${esc(kind === "time" ? hhmm(value) : value ?? "")}" ${this._missing(e[part]) ? "disabled" : ""} ${extra}></label>`;
    };
    const fields = {
      single: () => `<div class="grid2">${field(t.doseTime, "dose_time", "time")}${field(t.dailyDose, "daily_dose", "number", 'step="0.1"')}</div>`,
      auto: () => `<div class="grid2">${field(t.dailyDose, "daily_dose", "number", 'step="0.1"')}${field(t.hourlyMinute, "hourly_minute", "number", 'min="0" max="59"')}</div>`,
      timer: () => {
        const total = [1, 2, 3, 4].reduce((sum, s) => sum + (num(this._value(e[`timer_${s}_ml`])) ?? 0), 0);
        const rows = [1, 2, 3, 4]
          .map((s) => `<div class="slot"><b>${s}</b>${field(t.time, `timer_${s}_time`, "time")}${field(t.amount, `timer_${s}_ml`, "number", 'step="0.1" min="0"')}</div>`)
          .join("");
        return `${rows}<p class="hint">${esc(t.unusedSlot)} ${esc(t.total(fmt(total)))}</p>`;
      },
      free: () =>
        field(t.dailyDose, "daily_dose", "number", 'step="0.1"') +
        [1, 2]
          .map((w) => `<div class="grid3">${field(t.start, `window_${w}_start`, "time")}${field(t.end, `window_${w}_end`, "time")}${field(t.count, `window_${w}_count`, "number", 'min="0" max="24"')}</div>`)
          .join(""),
    };
    const typeFields = fields[type] ? fields[type]() : "";
    const plan = typeFields ? this._plan(e) : "";
    const options = (stateObj, part) =>
      (stateObj?.attributes?.options || [])
        .map((option) => `<button class="opt ${stateObj.state === option ? "sel" : ""}" aria-pressed="${stateObj.state === option}"
          data-act="option" data-entity="${esc(e[part] || "")}" data-option="${esc(option)}">${esc(this._label(e[part], option))}</button>`)
        .join("");
    return `
      <header class="head">
        <button class="icon" data-act="back" aria-label="${esc(t.back)}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 18l-6-6 6-6"></path></svg></button>
        <div class="grow"><h2>${esc(liquid)} · ${esc(t.pump(ch.channel))}</h2><p class="sub">${esc(t.scheduleDraft)}</p></div>
      </header>
      ${field(t.liquid, "liquid", "text")}
      <fieldset><legend>${esc(t.type)}</legend><div class="seg">${options(typeObj, "schedule_type")}</div></fieldset>
      <fieldset><legend>${esc(t.days)}</legend><div class="chips">${options(daysObj, "days")}</div></fieldset>
      ${typeFields}
      ${plan ? `<p class="hint">${esc(plan)}</p>` : ""}
      ${this._pressButton(t.saveSchedule, e.schedule_save)}
      <div class="grid2">${field(t.containerSize, "container_size", "number", 'min="0"')}${field(t.remaining, "container_remaining", "number", 'min="0" step="0.1"')}
        ${field(t.manualDose, "dose_volume", "number", 'step="0.1"')}</div>`;
  }

  _bind() {
    const root = this.shadowRoot;
    root.querySelectorAll("button[data-act]").forEach((button) => button.addEventListener("click", () => this._act(button)));
    root.querySelectorAll("input[data-entity]").forEach((input) =>
      // A phone's time picker reports every wheel turn as a change; send the time once it closes.
      input.addEventListener(input.type === "time" ? "blur" : "change", () => this._set(input))
    );
    root.querySelectorAll("input[type=range]").forEach((input) => {
      const hold = () => (this._dragging = true);
      const release = () => {
        this._dragging = false;
        this._slide(input);
      };
      input.addEventListener("pointerdown", hold);
      input.addEventListener("touchstart", hold, { passive: true });
      input.addEventListener("input", () => this._slide(input, true));
      input.addEventListener("change", release);
    });
  }

  _act(button) {
    const ch = this._layout?.channels?.[Number(button.dataset.ch)];
    const e = ch?.entities;
    switch (button.dataset.act) {
      case "toggle":
        this._call("switch", this._state(e.schedule)?.state === "on" ? "turn_off" : "turn_on", e.schedule);
        break;
      case "press":
        this._call("button", "press", button.dataset.entity);
        break;
      case "dose":
        this._call("button", "press", e.dose);
        break;
      case "refill":
        if (window.confirm(this._t.refillConfirm(this._value(e.liquid) || this._t.pump(ch.channel)))) {
          this._call("button", "press", e.container_refilled);
        }
        break;
      case "open":
        this._view = ch ? ch.channel : 1;
        this._render(true);
        break;
      case "toggle-entity": {
        const id = button.dataset.entity;
        this._call(id.split(".")[0], this._state(id)?.state === "on" ? "turn_off" : "turn_on", id);
        break;
      }
      case "lamp-power": {
        const service = button.dataset.on === "true" ? "turn_off" : "turn_on";
        for (const id of this._layout.lights) this._call("light", service, id);
        break;
      }
      case "step": {
        const id = button.dataset.entity;
        const stateObj = this._state(id);
        const value = this._pending?.[id] ?? num(this._value(id));
        if (value === null) break;
        const step = num(stateObj.attributes.step) ?? 0.5;
        const next = Math.min(num(stateObj.attributes.max) ?? 99, Math.max(num(stateObj.attributes.min) ?? 0, value + step * Number(button.dataset.dir)));
        // Collect the taps and send the value once they stop, not one write per tap.
        this._pending = { ...this._pending, [id]: Math.round(next * 100) / 100 };
        clearTimeout(this._stepTimer);
        this._stepTimer = setTimeout(() => this._sendPending(), STEP_DELAY);
        this._render(true);
        break;
      }
      case "back":
        this._view = 0;
        this._render(true);
        break;
      case "option":
        this._call("select", "select_option", button.dataset.entity, { option: button.dataset.option });
        break;
    }
  }

  async _sendPending() {
    if (this._dragging) {
      this._stepTimer = setTimeout(() => this._sendPending(), STEP_DELAY);
      return;
    }
    const pending = this._pending || {};
    const lights = this._pendingLight || {};
    this._pending = undefined;
    this._pendingLight = undefined;
    for (const [id, value] of Object.entries(pending)) await this._call("number", "set_value", id, { value });
    for (const [id, pcts] of Object.entries(lights)) await this._sendLight(id, pcts);
    this._render(true);
  }

  // Sliders collect their moves and send the last value once they rest, not one write per step.
  _slide(input, moving = false) {
    const value = Number(input.value);
    if (input.dataset.number) {
      this._pending = { ...this._pending, [input.dataset.number]: value };
    } else {
      const id = input.dataset.light;
      const current = this._pendingLight?.[id] || [...this.shadowRoot.querySelectorAll(`input[data-light="${CSS.escape(id)}"]`)].map((el) => Number(el.value));
      current[Number(input.dataset.index)] = value;
      this._pendingLight = { ...this._pendingLight, [id]: current };
      const label = this.shadowRoot.querySelector(`[data-pct="${CSS.escape(`${id}:${input.dataset.index}`)}"]`);
      if (label) label.textContent = `${value}%`;
    }
    clearTimeout(this._stepTimer);
    this._stepTimer = setTimeout(() => this._sendPending(), moving ? STEP_DELAY + 400 : STEP_DELAY);
  }

  _sendLight(id, pcts) {
    const stateObj = this._state(id);
    const modes = stateObj?.attributes?.supported_color_modes || [];
    if (pcts.every((p) => p === 0)) return this._call("light", "turn_off", id);
    if (modes.includes("rgbw")) return this._call("light", "turn_on", id, { rgbw_color: pcts.map((p) => Math.round(p * 2.55)), brightness: 255 });
    if (modes.includes("rgb")) return this._call("light", "turn_on", id, { rgb_color: pcts.map((p) => Math.round(p * 2.55)), brightness: 255 });
    return this._call("light", "turn_on", id, { brightness_pct: pcts[0] });
  }

  _set(input) {
    const entityId = input.dataset.entity;
    if (!input.value || input.value === input.defaultValue) {
      this._render(true);
      return;
    }
    if (input.type === "time") this._call("time", "set_value", entityId, { time: `${input.value}:00` });
    else if (input.type === "number") this._call("number", "set_value", entityId, { value: Number(input.value) });
    else this._call("text", "set_value", entityId, { value: input.value });
    input.blur();
  }
}

const STYLE = `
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

if (!customElements.get("chihiros-card")) {
  customElements.define("chihiros-card", ChihirosCard);
  customElements.define("chihiros-pump-card", class extends ChihirosCard {});
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "chihiros-card",
    name: "Chihiros",
    description: "Dosing pump, lamp, heater or CO2 controller: levels, schedules and settings in one card.",
    documentationURL: "https://github.com/TheMicDiet/chihiros-led-control",
  });
}
