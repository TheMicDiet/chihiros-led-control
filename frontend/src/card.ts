import { LitElement, html, noChange, nothing } from "lit";
import type { TemplateResult } from "lit";
import { live } from "lit/directives/live.js";
import { Co2Editor } from "./devices/co2";
import { renderFan } from "./devices/fan";
import { renderHeater } from "./devices/heater";
import { renderLight } from "./devices/light";
import { nativePreviewLevels } from "./devices/light-manual";
import { curveDraftDirty } from "./devices/light-curve";
import { sceneDraftDirty } from "./devices/light-schedule";
import { renderPump } from "./devices/pump";
import { renderStirrer } from "./devices/stirrer";
import { clock, timelineHours } from "./devices/shared";
import type { DeviceLayout, EntityId, EntityState, HomeAssistant, LightCurve, LightPeriod, ServiceData } from "./ha";
import {
  entitiesForDevice,
  syncRegistryHome,
  watchConfigEntries,
  watchRegistry,
  type RegistrySubscription,
} from "./registry";
import { messages } from "./strings";
import { styles } from "./styles";
import { gasStyles } from "./devices/gas-styles";
import { lampStyles } from "./devices/lamp-styles";
import { pumpStyles } from "./devices/pump-styles";
import { thermalStyles } from "./devices/thermal-styles";
import { hhmm, icon, num } from "./ui";
import type { ActionOptions, FanScheduleDraft, FanThresholdDraft, FieldOptions, HeaterAutoDefaultsDraft, HeaterBacklightDraft, HeaterPeriodDraft, PumpScheduleDraft, Segment, StirScheduleDraft, View } from "./ui";

interface CardConfig {
  readonly device?: string;
  readonly title?: string;
  readonly colors?: readonly string[];
  readonly compact?: boolean;
}

interface Edit<T> {
  value: T;
  submitted?: boolean;
}

interface SelectEdit {
  value: string;
  ackTimer?: number;
}

interface ActionStatus {
  pending: boolean;
  schedule?: boolean;
  message?: string;
  failed?: boolean;
}

interface CallOptions {
  depends?: readonly EntityId[];
  field?: boolean;
  failure?: string;
  status?: ActionStatus;
}

const STEP_DELAY = 1200;
const WEEKDAY_INDEX: Readonly<Record<string, number>> = {
  Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6,
};
const NUMBER_LOCALES: Readonly<Record<string, string>> = {
  comma_decimal: "en-US",
  decimal_comma: "de-DE",
  quote_decimal: "de-CH",
  space_comma: "fr-FR",
  none: "en-US",
};

class ChihirosCard extends LitElement implements View {
  static styles = [styles, lampStyles, pumpStyles, thermalStyles, gasStyles];

  static getConfigForm() {
    return {
      schema: [
        { name: "device", required: true, selector: { device: { integration: "chihiros" } } },
        { name: "title", selector: { text: {} } },
        { name: "compact", selector: { boolean: {} } },
      ],
      assertConfig(config: CardConfig): void {
        if (config.colors !== undefined) {
          throw new Error("Custom channel colors must be edited in YAML.");
        }
        if (config.device !== undefined && typeof config.device !== "string") {
          throw new Error("The device option must be a string.");
        }
        if (config.title !== undefined && typeof config.title !== "string") {
          throw new Error("The title option must be a string.");
        }
        if (config.compact !== undefined && typeof config.compact !== "boolean") {
          throw new Error("The compact option must be a boolean.");
        }
      },
      computeLabel(schema: { name: string }, localize: (key: string) => string): string | undefined {
        if (schema.name === "device") {
          return localize("ui.panel.lovelace.editor.card.generic.device")
            || localize("ui.components.device-picker.device")
            || undefined;
        }
        if (schema.name === "compact") return localize("ui.panel.lovelace.editor.card.generic.compact") || "Compact";
        if (schema.name === "title") {
          return localize("ui.panel.lovelace.editor.card.generic.title") || undefined;
        }
        return undefined;
      },
    };
  }

  static getStubConfig(hass?: HomeAssistant): CardConfig {
    const fromEntity = Object.values(hass?.entities ?? {}).find(
      (entity) => entity.platform === "chihiros" && entity.device_id,
    )?.device_id;
    const fromDevice = Object.entries(hass?.devices ?? {}).find(
      ([, device]) => device.manufacturer === "Chihiros",
    )?.[0];
    return { device: fromEntity || fromDevice || "" };
  }

  private config?: CardConfig;
  private home?: HomeAssistant;
  private strings = messages();
  // Home Assistant assigns the public layout property in Sections views.
  private deviceLayout?: DeviceLayout | null;
  private loading?: Promise<DeviceLayout>;
  private refreshAfterLoad = false;
  private refreshTimer?: number;
  private entrySubscription?: RegistrySubscription;
  private registrySubscription?: RegistrySubscription;
  private failedEntryConnection?: HomeAssistant["connection"];
  private failedRegistryConnection?: HomeAssistant["connection"];
  private registryReady = false;
  private readonly deviceEntities = new Set<string>();
  private tracked: readonly string[] = [];
  private settings = false;
  private expanded = false;
  private settingsTrigger = "device";
  private pumpChannel: number | null = null;
  private timeFormat?: Intl.DateTimeFormat;
  private displayTimeFormat?: Intl.DateTimeFormat;
  private displayDateTimeFormat?: Intl.DateTimeFormat;
  private weekdayFormat?: Intl.DateTimeFormat;
  private cachedClockBucket = -1;
  private cachedMinute = 0;
  private cachedWeekday = 0;
  private readonly numberFormats = new Map<number, Intl.NumberFormat>();
  private readonly actions = new Map<string, ActionStatus>();
  private clock?: number;
  private stepTimer?: number;
  private stepId?: string;
  private fieldFocus?: { input: HTMLInputElement; original: string };
  private readonly fieldEdits = new Map<string, string>();
  readonly pumpScheduleDrafts = new Map<number, PumpScheduleDraft>();
  private readonly errors = new Map<string, string>();
  private readonly rejectedWrites = new Set<string>();
  private readonly numberEdits = new Map<string, Edit<number>>();
  private co2?: Co2Editor;
  private readonly lightEdits = new Map<string, Edit<number[]> & { components?: number[]; channels?: number[] }>();
  lightSceneDraft?: readonly LightPeriod[];
  lightCurveDraft?: LightCurve;
  lightDayNotice = "";
  curveMinute = 480;
  curveTimeDraft?: string;
  curveTab?: boolean;
  readonly curvePreview = new Map<number, number>();
  lightCurveDemo = false;
  private curveDemoTimer?: number;
  private curveMinuteBeforeDemo?: number;
  lightKelvin?: number;
  stirScheduleChannel?: number;
  stirScheduleDraft?: StirScheduleDraft;
  fanScheduleDraft?: FanScheduleDraft;
  fanThresholdDraft?: FanThresholdDraft;
  heaterScheduleDraft?: readonly HeaterPeriodDraft[];
  heaterAutoDefaultsDraft?: HeaterAutoDefaultsDraft;
  heaterBacklightDraft?: HeaterBacklightDraft;
  private confirmState?: { message: string; confirmLabel?: string; destructive?: boolean; resolve: (ok: boolean) => void };
  private readonly selectEdits = new Map<string, SelectEdit>();
  private serviceQueue = Promise.resolve(true);

  connectedCallback(): void {
    super.connectedCallback();
    this.startClock();
    this.subscribeEntries();
    this.subscribeRegistry();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.clearTimeout(this.clock);
    this.clock = undefined;
    this.stopCurveDemo(false);
    this.flushStep();
    this.fieldFocus = undefined;
    this.resolveConfirm(false);
    window.clearTimeout(this.refreshTimer);
    this.refreshAfterLoad = false;
    this.clearTransientTimers();
    this.entrySubscription?.unsubscribe();
    this.entrySubscription = undefined;
    this.registrySubscription?.unsubscribe();
    this.registrySubscription = undefined;
    this.failedEntryConnection = undefined;
    this.failedRegistryConnection = undefined;
    this.registryReady = false;
  }

  notify(message: string): void {
    this.dispatchEvent(new CustomEvent("hass-notification", {
      bubbles: true,
      composed: true,
      detail: { id: this.config?.device ? `chihiros-${this.config.device}` : "chihiros", message },
    }));
  }

  private clearTransientTimers(): void {
    for (const edit of this.selectEdits.values()) window.clearTimeout(edit.ackTimer);
    this.selectEdits.clear();
  }

  setConfig(config: CardConfig): void {
    this.clearTransientTimers();
    const deviceChanged = this.config?.device !== config.device;
    if (deviceChanged || this.config?.compact !== config.compact) this.expanded = false;
    if (deviceChanged) {
      this.flushStep();
      this.deviceLayout = undefined;
      this.loading = undefined;
      this.refreshAfterLoad = false;
      this.tracked = [];
      this.settings = false;
      this.settingsTrigger = "device";
      this.pumpChannel = null;
      this.lightDayNotice = "";
      this.curveMinute = 480;
      this.curveTimeDraft = undefined;
      this.curveTab = undefined;
      this.curvePreview.clear();
      this.stopCurveDemo(false);
      this.lightKelvin = undefined;
      this.stirScheduleChannel = undefined;
      this.stirScheduleDraft = undefined;
      this.fanScheduleDraft = undefined;
      this.fanThresholdDraft = undefined;
      this.heaterScheduleDraft = undefined;
      this.heaterAutoDefaultsDraft = undefined;
      this.heaterBacklightDraft = undefined;
      this.resolveConfirm(false);
      this.fieldFocus = undefined;
      this.fieldEdits.clear();
      this.pumpScheduleDrafts.clear();
      this.errors.clear();
      this.rejectedWrites.clear();
      window.clearTimeout(this.refreshTimer);
      this.actions.clear();
      this.numberEdits.clear();
      this.lightEdits.clear();
      this.lightSceneDraft = undefined;
      this.lightCurveDraft = undefined;
      this.co2 = undefined;
      window.clearTimeout(this.clock);
      this.clock = undefined;
    }
    this.config = config;
    if (config.device) this.dataset.device = config.device;
    else delete this.dataset.device;
    if (deviceChanged) this.indexDeviceEntities();
    this.loadLayout();
    this.requestUpdate();
  }

  get hass(): HomeAssistant | undefined {
    return this.home;
  }

  set hass(home: HomeAssistant) {
    const previous = this.home;
    this.home = home;
    syncRegistryHome(home);
    if (previous?.connected === false && home.connected) {
      this.failedEntryConnection = undefined;
      this.failedRegistryConnection = undefined;
    }
    this.subscribeEntries();
    this.subscribeRegistry();
    if (previous?.connected === false && home.connected) this.indexDeviceEntities();
    const zoneChanged = previous?.config?.time_zone !== home.config?.time_zone;
    const language = home.locale?.language || home.language;
    const languageChanged = language !== (previous?.locale?.language || previous?.language);
    if (zoneChanged) {
      this.timeFormat = undefined;
      this.weekdayFormat = undefined;
      this.cachedClockBucket = -1;
    }
    const timePrefsChanged = zoneChanged || languageChanged || previous?.locale?.time_zone !== home.locale?.time_zone;
    if (timePrefsChanged) {
      this.displayTimeFormat = undefined;
      this.displayDateTimeFormat = undefined;
    }
    if (languageChanged) this.strings = messages(language);
    const statesChanged = !previous || previous.states !== home.states;
    if (statesChanged) {
      for (const [id, edit] of this.selectEdits) {
        if (edit.ackTimer !== undefined && home.states[id]?.state === edit.value) this.finishSelect(id, edit);
      }
      if (this.deviceLayout?.kind === "light" && this.deviceLayout.power_profile) {
        // A schedule or mode change can invalidate the blend during a drag.
        for (const [id, edit] of this.lightEdits) {
          if (!edit.submitted && !home.states[id]?.attributes.raw_levels) this.lightEdits.delete(id);
        }
      }
    }
    const device = this.config?.device;
    const firmware = this.deviceLayout?.parts.firmware_version;
    if (previous && device && (
      previous.connected === false && home.connected ||
      previous.devices?.[device] !== home.devices?.[device] ||
      !this.registryReady && previous.entities !== home.entities && this.registryChanged(previous, home, device) ||
      statesChanged && (
        firmware && previous.states[firmware]?.state !== home.states[firmware]?.state ||
        this.deviceLayout?.kind === "stirrer" && this.deviceLayout.channels.some(({ entities }) =>
          entities.pre_run && !!previous.states[entities.pre_run] !== !!home.states[entities.pre_run] ||
          entities.switch && previous.states[entities.switch]?.attributes.stirrer_master !==
            home.states[entities.switch]?.attributes.stirrer_master)
      )
    )) {
      // HA publishes multiple registry events when adding a period or reloading a device.
      this.scheduleLayoutRefresh();
    }
    this.loadLayout();
    const formatChanged = languageChanged || previous?.locale?.number_format !== home.locale?.number_format;
    if (formatChanged) this.numberFormats.clear();
    const temperatureUnitsChanged = (this.deviceLayout?.kind === "fan" || this.deviceLayout?.kind === "heater") &&
      previous?.config?.unit_system?.temperature !== home.config?.unit_system?.temperature;
    if (!previous || previous.connected !== home.connected || timePrefsChanged || formatChanged || temperatureUnitsChanged ||
        previous.themes?.darkMode !== home.themes?.darkMode ||
        (statesChanged && this.tracked.some((id) => previous.states[id] !== home.states[id]))) {
      this.requestUpdate();
    }
  }

  get compact(): boolean {
    return this.config?.compact === true && !this.settings && !this.expanded;
  }

  getCardSize(): number {
    const layout = this.deviceLayout;
    return 2 + (this.compact ? 2 : 3) * (layout?.kind === "pump" || layout?.kind === "stirrer" ? layout.channels.length : 2);
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  get t() {
    return this.strings;
  }

  get heading(): string {
    const device = this.config?.device;
    const deviceEntry = device ? this.home?.devices?.[device] : undefined;
    return this.config?.title || this.deviceLayout?.name || deviceEntry?.name_by_user || deviceEntry?.name || "Chihiros";
  }

  moreInfo(id: EntityId): void {
    if (!id) return;
    this.dispatchEvent(new CustomEvent("hass-more-info", {
      bubbles: true,
      composed: true,
      detail: { entityId: id },
    }));
  }

  get colors(): readonly string[] | undefined {
    return this.config?.colors;
  }

  private refreshClockCache(): void {
    const now = Date.now();
    const bucket = Math.floor(now / 60_000);
    if (bucket === this.cachedClockBucket) return;
    this.timeFormat ??= new Intl.DateTimeFormat("en-GB", {
      timeZone: this.home?.config?.time_zone,
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    });
    this.weekdayFormat ??= new Intl.DateTimeFormat("en-GB", {
      timeZone: this.home?.config?.time_zone,
      weekday: "short",
    });
    const time = this.timeFormat.format(now);
    this.cachedMinute = Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));
    this.cachedWeekday = WEEKDAY_INDEX[this.weekdayFormat.format(now)] ?? 0;
    this.cachedClockBucket = bucket;
  }

  get minuteOfDay(): number {
    this.refreshClockCache();
    return this.cachedMinute;
  }

  get weekdayIndex(): number {
    this.refreshClockCache();
    return this.cachedWeekday;
  }

  private registryChanged(previous: HomeAssistant, home: HomeAssistant, device: string): boolean {
    const before = previous.entities;
    const after = home.entities;
    if (!before || !after) return true;
    for (const id of this.tracked) {
      if (before[id] !== after[id]) return true;
    }
    const afterSet = entitiesForDevice(after, device);
    if (!afterSet) return false;
    for (const id of afterSet) {
      if (before[id]?.device_id !== device) return true;
    }
    return false;
  }

  private indexDeviceEntities(): void {
    this.deviceEntities.clear();
    const device = this.config?.device;
    if (!device || !this.home?.entities) return;
    const indexed = entitiesForDevice(this.home.entities, device);
    if (indexed) for (const id of indexed) this.deviceEntities.add(id);
  }

  private subscribeRegistry(): void {
    if (
      !this.isConnected ||
      !this.home ||
      this.home.connected === false ||
      this.registrySubscription?.connection === this.home.connection ||
      this.failedRegistryConnection === this.home.connection
    ) return;
    this.registrySubscription?.unsubscribe();
    this.registryReady = false;
    const connection = this.home.connection;
    const subscription = watchRegistry(this.home, ({ entity_id: id, old_entity_id: old, changes }, owner) => {
      const device = this.config?.device;
      if (!device) return;
      if (owner) {
        if (owner !== device) return;
        this.deviceEntities.add(id);
      } else {
        const renamed = old && (this.deviceEntities.delete(old) || this.tracked.includes(old));
        if (!this.deviceEntities.delete(id) && !renamed && changes?.device_id !== device && !this.tracked.includes(id)) return;
      }
      this.scheduleLayoutRefresh();
    });
    this.registrySubscription = subscription;
    void subscription.ready.then(() => {
      if (this.registrySubscription === subscription) {
        this.registryReady = true;
        this.indexDeviceEntities();
      }
    }, () => {
      subscription.unsubscribe();
      if (this.registrySubscription === subscription) {
        this.registrySubscription = undefined;
        this.failedRegistryConnection = connection;
      }
    });
  }

  private scheduleLayoutRefresh(): void {
    window.clearTimeout(this.refreshTimer);
    this.refreshTimer = window.setTimeout(() => this.loadLayout(true), 250);
  }

  private needsConfigEntries(): boolean {
    const kind = this.deviceLayout?.kind;
    return kind === undefined || kind === "stirrer" || kind === "co2";
  }

  private subscribeEntries(): void {
    if (!this.needsConfigEntries()) {
      this.entrySubscription?.unsubscribe();
      this.entrySubscription = undefined;
      return;
    }
    if (
      !this.isConnected ||
      !this.home ||
      this.home.connected === false ||
      this.entrySubscription?.connection === this.home.connection ||
      this.failedEntryConnection === this.home.connection
    ) return;
    this.entrySubscription?.unsubscribe();
    const connection = this.home.connection;
    const subscription = watchConfigEntries(connection, (events) => {
      // HA sends an initial snapshot (type: null), not a change to the requested layout.
      if (this.needsConfigEntries() &&
          events.some(({ type, entry }) => type !== null && entry.domain === "chihiros")) {
        this.scheduleLayoutRefresh();
      }
    });
    this.entrySubscription = subscription;
    void subscription.ready.catch(() => {
      subscription.unsubscribe();
      if (this.entrySubscription === subscription) {
        this.entrySubscription = undefined;
        this.failedEntryConnection = connection;
      }
    });
  }

  private loadLayout(refresh = false): void {
    const device = this.config?.device;
    if (!device || !this.home || (!refresh && this.deviceLayout !== undefined)) return;
    if (this.loading) {
      this.refreshAfterLoad ||= refresh;
      return;
    }
    const request = this.home.callWS<DeviceLayout>({ type: "chihiros/device_entities", device_id: device });
    this.loading = request;
    void request.then((layout) => {
      if (this.loading !== request) return;
      this.deviceLayout = layout;
      const tracked = new Set(layout.lights);
      for (const id of Object.values(layout.parts)) if (id) tracked.add(id);
      if (layout.kind === "stirrer") {
        for (const { entities } of layout.channels) if (entities.liquid) tracked.add(entities.liquid);
      }
      this.tracked = [...tracked];
      this.subscribeEntries();
      this.startClock();
    }, () => {
      if (this.loading === request && this.deviceLayout === undefined) this.deviceLayout = null;
    }).finally(() => {
      if (this.loading !== request) return;
      this.loading = undefined;
      if (this.refreshAfterLoad) {
        this.refreshAfterLoad = false;
        this.loadLayout(true);
      }
      this.requestUpdate();
    });
  }

  private startClock(): void {
    const kind = this.deviceLayout?.kind;
    if (!this.isConnected || this.clock !== undefined || !kind || kind === "other") return;
    this.clock = window.setTimeout(() => {
      this.clock = undefined;
      this.requestUpdate();
      this.startClock();
    }, 60_000 - (Date.now() % 60_000));
  }

  protected render(): TemplateResult {
    return html`<ha-card ?compact=${this.compact} ?overview=${!this.settings}
      data-kind=${this.deviceLayout?.kind ?? nothing} ?data-dark=${this.home?.themes?.darkMode}>
      ${this.home?.connected === false ? html`<p class="warn">${this.t.disconnected}</p>` : nothing}
      ${this.body()}
    </ha-card>${this.renderConfirm()}`;
  }

  confirm(message: string, confirmLabel?: string, destructive = false): Promise<boolean> {
    this.resolveConfirm(false);
    return new Promise((resolve) => {
      this.confirmState = { message, confirmLabel, destructive, resolve };
      this.requestUpdate();
      void this.updateComplete.then(() => {
        const dialog = this.renderRoot.querySelector<HTMLDialogElement>("dialog.confirm-dialog");
        if (dialog && !dialog.open) dialog.showModal();
      });
    });
  }

  private resolveConfirm(ok: boolean): void {
    const state = this.confirmState;
    if (!state) return;
    this.confirmState = undefined;
    const dialog = this.renderRoot?.querySelector<HTMLDialogElement>("dialog.confirm-dialog");
    if (dialog?.open) dialog.close();
    state.resolve(ok);
    this.requestUpdate();
  }

  private renderConfirm(): TemplateResult | typeof nothing {
    const state = this.confirmState;
    if (!state) return nothing;
    return html`<dialog class="confirm-dialog"
      data-kind=${this.deviceLayout?.kind ?? nothing}
      ?data-dark=${this.home?.themes?.darkMode}
      aria-label=${state.confirmLabel ?? this.t.confirm}
      aria-describedby="confirmation-message"
      @cancel=${(ev: Event) => { ev.preventDefault(); this.resolveConfirm(false); }}
      @click=${(ev: MouseEvent) => { if (ev.target === ev.currentTarget) this.resolveConfirm(false); }}>
      <p id="confirmation-message">${state.message}</p>
      <div class="actions">
        <button type="button" @click=${() => this.resolveConfirm(false)}>${this.t.cancel}</button>
        <button type="button" class=${state.destructive ? "danger" : "primary"}
          @click=${() => this.resolveConfirm(true)}>${state.confirmLabel ?? this.t.confirm}</button>
      </div>
    </dialog>`;
  }

  private body(): TemplateResult {
    const device = this.config?.device;
    if (!device) return html`<p class="note">${this.t.noDevice}</p>`;
    const layout = this.deviceLayout;
    if (layout === undefined) return html`<p class="note" role="status">${this.t.loading}</p>`;
    if (layout === null) return html`<p class="note" role="status">${this.t.notFound}</p>
      <div class="actions"><button @click=${() => this.loadLayout(true)}>${this.t.retryDiscovery}</button></div>`;
    const page = !this.settings ? "overview"
      : this.settingsTrigger === "schedule" || this.settingsTrigger.startsWith("schedule-") ? "schedule" : "settings";
    switch (layout.kind) {
      case "pump": return renderPump(this, layout, this.pumpChannel, page);
      case "heater": return renderHeater(this, layout, page);
      case "light": return renderLight(this, layout, page);
      case "co2":
        this.co2 ??= new Co2Editor(() => this.requestUpdate(), async (expected, periods) => {
          const status: ActionStatus = { pending: true };
          const ok = await this.call("chihiros", "set_co2_schedule", device, { expected, periods }, {
            status, failure: this.t.saveFailed,
          });
          if (!ok) return status.message ?? this.t.saveFailed;
        });
        return this.co2.render(this, layout, this.settings);
      case "stirrer": return renderStirrer(this, layout, page);
      case "fan": return renderFan(this, layout, page);
      case "other": return html`<p class="note">${this.t.unsupported}</p>`;
    }
  }

  state(id: EntityId): EntityState | undefined {
    return id ? this.home?.states[id] : undefined;
  }

  value(id: EntityId): string | null {
    const state = this.state(id)?.state;
    if (state === undefined || state === "unavailable") return null;
    const pending = id && !this.errors.has(id) ? this.fieldEdits.get(id) ?? this.selectEdits.get(id)?.value : undefined;
    return pending ?? (state === "unknown" ? null : state);
  }

  label(id: EntityId, option?: string | null): string {
    const state = this.state(id);
    return (state && this.home?.formatEntityState?.(state, option ?? undefined)) ?? option ?? state?.state ?? "";
  }

  available(id: EntityId): boolean {
    const state = this.state(id);
    return this.home?.connected !== false && state !== undefined && state.state !== "unavailable";
  }

  unit(id: EntityId): string {
    return this.state(id)?.attributes.unit_of_measurement ?? "";
  }

  blocked(ids: readonly EntityId[]): boolean {
    return ids.some((id) => id && (this.errors.has(id) || this.rejectedWrites.has(id)));
  }

  open(channel?: number, trigger = channel === undefined ? "device" : String(channel)): void {
    this.settings = true;
    this.settingsTrigger = trigger;
    this.pumpChannel = channel ?? null;
    if (trigger === "schedule" && this.deviceLayout?.kind === "light") {
      const curveDirty = curveDraftDirty(this, this.deviceLayout);
      const periodsDirty = sceneDraftDirty(this, this.deviceLayout);
      this.curveTab = curveDirty !== periodsDirty
        ? curveDirty
        : this.state(this.deviceLayout.parts.auto_mode)?.attributes.saved_kind === "curve";
    }
    if (this.deviceLayout?.kind === "stirrer" || this.deviceLayout?.kind === "co2") this.loadLayout(true);
    this.requestUpdate();
    void this.updateComplete.then(() => {
      if (this.settings) this.renderRoot.querySelector<HTMLButtonElement>("[data-settings-back]")?.focus();
    });
  }

  private back(): void {
    this.stopCurveDemo(true);
    const trigger = this.settingsTrigger;
    this.settings = false;
    this.pumpChannel = null;
    this.lightDayNotice = "";
    this.requestUpdate();
    void this.updateComplete.then(() => {
      if (this.settings) return;
      const button = this.renderRoot.querySelector<HTMLButtonElement>(`[data-settings-trigger="${trigger}"]`)
        ?? this.renderRoot.querySelector<HTMLButtonElement>('[data-settings-trigger="device"]');
      button?.focus();
    });
  }

  fmt(value: unknown, digits = 1): string {
    const n = num(value);
    if (n === null) return "–";
    let formatter = this.numberFormats.get(digits);
    if (!formatter) {
      const format = this.home?.locale?.number_format;
      const language = this.home?.locale?.language || this.home?.language;
      const locale = format === "system" ? undefined : NUMBER_LOCALES[format ?? "language"] ?? language;
      formatter = new Intl.NumberFormat(locale, { maximumFractionDigits: digits, useGrouping: format !== "none" });
      this.numberFormats.set(digits, formatter);
    }
    return formatter.format(n);
  }

  formatTime(timestamp: number): string {
    this.displayTimeFormat ??= new Intl.DateTimeFormat("en-GB", {
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
      timeZone: this.home?.locale?.time_zone === "local" ? undefined : this.home?.config?.time_zone,
    });
    return this.displayTimeFormat.format(timestamp);
  }

  formatDateTime(iso: string): string | null {
    const timestamp = Date.parse(iso);
    if (Number.isNaN(timestamp)) return null;
    if (!this.displayDateTimeFormat) {
      const language = this.home?.locale?.language || this.home?.language;
      this.displayDateTimeFormat = new Intl.DateTimeFormat(language, {
        dateStyle: "medium", timeStyle: "short",
        timeZone: this.home?.locale?.time_zone === "local" ? undefined : this.home?.config?.time_zone,
      });
    }
    return this.displayDateTimeFormat.format(timestamp);
  }

  private hasDeviceSettings(): boolean {
    const layout = this.deviceLayout;
    if (!layout || layout.kind === "pump") return false;
    if (layout.kind === "co2") return !!layout.supports_linked_co2;
    if (layout.kind === "light") {
      const p = layout.parts;
      return !!(p.fan || p.light_temporary_light || (p.light_acclimatization && layout.scene_supported));
    }
    return true;
  }

  head(sub: string | TemplateResult, available: boolean, control?: TemplateResult): TemplateResult {
    const kind = this.deviceLayout?.kind;
    return html`<header class="head">
      ${kind && kind !== "other" ? html`<span class="device-mark">${icon(kind)}</span>` : nothing}
      <div class="grow"><h2>${this.heading}</h2>
        ${available ? (sub ? html`<p class="sub">${sub}</p>` : nothing)
          : html`<p class="offline" role="status">${this.t.unavailable}</p>`}
      </div>
      ${this.config?.compact ? html`<button class="icon nav expand" aria-expanded=${this.expanded}
        aria-label=${this.expanded ? this.t.collapseCard : this.t.expandCard}
        title=${this.expanded ? this.t.collapseCard : this.t.expandCard}
        @click=${() => { this.expanded = !this.expanded; this.requestUpdate(); }}>${icon("expand")}</button>` : nothing}
      ${this.hasDeviceSettings() ? html`
        <button class="icon nav" data-settings-trigger="device" title=${this.t.settingsOf}
          aria-label=${`${this.t.settingsOf} · ${this.heading}`}
          @click=${() => this.open()}>${icon("settings")}</button>` : nothing}
      ${control}
    </header>`;
  }

  settingsHead(heading = this.heading, sub = this.t.settingsOf): TemplateResult {
    return html`<header class="head">
      <button class="icon nav" data-settings-back aria-label=${this.t.back} title=${this.t.back}
        @click=${this.back}>${icon("back")}</button>
      <div class="grow"><h2>${heading}</h2><p class="sub">${sub}</p></div>
    </header>`;
  }

  field(label: string, id: EntityId, kind: "text" | "time" | "number", options: FieldOptions = {}): TemplateResult {
    const state = this.value(id);
    const value = (id && this.fieldEdits.get(id)) ?? (kind === "time" ? hhmm(state) : state ?? "");
    const focused = this.fieldFocus && id === this.fieldFocus.input.dataset.entity;
    const attr = this.state(id)?.attributes;
    const numeric = kind === "number";
    const error = id && this.errors.get(id);
    const context = options.context ?? this.heading;
    return html`<label>${label}<input type=${kind} data-entity=${id ?? nothing}
      aria-label=${`${context} · ${label}`} aria-invalid=${!!error} aria-describedby=${error ? `${id}-error` : nothing}
      aria-description=${this.t.immediateHint}
      min=${numeric ? attr?.min ?? options.min ?? nothing : nothing}
      max=${numeric ? attr?.max ?? options.max ?? nothing : nothing}
      maxlength=${kind === "text" ? attr?.max ?? nothing : nothing}
      placeholder=${options.placeholder ?? nothing}
      step=${numeric ? attr?.step ?? options.step ?? "any" : nothing} ?required=${kind !== "text"}
      .value=${focused ? noChange : live(value)} ?disabled=${options.disabled || !this.available(id)}
      @focus=${this.focusField}
      @blur=${(event: FocusEvent) => this.blurField(event, options)}>
      ${error ? html`<span id="${id}-error" class="field-error" role="alert">${error}</span>` : nothing}
    </label>`;
  }

  private focusField(event: FocusEvent): void {
    if (event.currentTarget instanceof HTMLInputElement) {
      this.fieldFocus = { input: event.currentTarget, original: event.currentTarget.value };
    }
  }

  private blurField(event: FocusEvent, options: FieldOptions): void {
    const input = event.currentTarget;
    const focus = this.fieldFocus;
    this.fieldFocus = undefined;
    this.requestUpdate();
    if (!(input instanceof HTMLInputElement) || focus?.input !== input) return;
    const id = input.dataset.entity;
    const value = input.value;
    if (!id || (focus.original === value && !input.validity.badInput && !this.errors.has(id))) return;
    this.clearSaved();
    if (!input.validity.valid) {
      this.fieldEdits.set(id, value);
      this.errors.set(id, input.validationMessage);
      return;
    }
    const data: ServiceData = input.type === "time"
      ? { time: `${value}:00` } : { value: input.type === "number" ? input.valueAsNumber : value };
    const domain = input.type;
    if (options.confirm) {
      void this.confirm(options.confirm(value)).then((ok) => {
        if (!ok) {
          this.fieldEdits.delete(id);
          this.errors.delete(id);
          this.requestUpdate();
          return;
        }
        this.writeField(id, domain, value, data);
      });
      return;
    }
    this.writeField(id, domain, value, data);
  }

  private writeField(id: string, domain: string, value: string, data: ServiceData): void {
    this.errors.delete(id);
    this.fieldEdits.set(id, value);
    void this.call(domain, "set_value", id, data, { field: true }).then((ok) => {
      if (this.fieldEdits.get(id) !== value) return;
      if (ok) {
        this.fieldEdits.delete(id);
        this.errors.delete(id);
      }
      this.requestUpdate();
    });
  }

  switchButton(label: string, on: boolean, disabled: boolean, onClick: () => void): TemplateResult {
    return html`<button class="switch" role="switch" aria-checked=${on} aria-label=${`${this.heading} · ${label}`}
      ?disabled=${disabled} @click=${onClick}><i></i></button>`;
  }

  private assumedUnknown(id: EntityId): boolean {
    const entity = this.state(id);
    return entity?.state === "unknown" && Boolean(entity.attributes.assumed_state);
  }

  switchControl(label: string, id: EntityId, sub?: string, options: ActionOptions = {}): TemplateResult | typeof nothing {
    if (!id) return nothing;
    const state = this.value(id);
    const actionable = this.available(id) && (state !== null || this.assumedUnknown(id));
    const pending = this.actions.get(id)?.pending;
    const detail = pending ? this.t.updating : !actionable ? this.t.unavailable : sub;
    const disabled = !!pending || !!options.disabled || (state !== "on" && this.blocked(options.depends ?? []));
    return html`<div class="switchrow">
      <div class="grow"><strong>${label}</strong>${detail ? html`<span>${detail}</span>` : nothing}</div>
      ${!actionable ? nothing : this.switchButton(label, state === "on", disabled, () => this.toggle(id, options))}
    </div>${this.feedback(id)}`;
  }

  private clearSaved(): void {
    for (const [id, status] of this.actions) {
      if (!status.pending && (!status.failed || status.schedule)) {
        this.actions.delete(id);
      }
    }
  }

  feedback(id: EntityId): TemplateResult | typeof nothing {
    const status = id && this.actions.get(id);
    if (id && this.errors.has(id)) return html`<p class="field-error" role="alert">${this.errors.get(id)}</p>`;
    if (!status || !status.failed || !status.message) return nothing;
    return html`<p class="alert" role="alert">${status.message}</p>`;
  }

  private async sendAction(id: string, service: string, data: ServiceData, options: ActionOptions,
    success?: () => string): Promise<void> {
    const statusKey = options.feedbackKey ?? id;
    if (this.actions.get(statusKey)?.pending || options.disabled || this.blocked(options.depends ?? [])) return;
    if (options.confirm && !(await this.confirm(options.confirm, options.confirmLabel, options.destructive))) return;
    this.flushStep();
    const status: ActionStatus = { pending: true, schedule: options.schedule };
    this.actions.set(statusKey, status);
    this.requestUpdate();
    const [domain, action] = service.split(".");
    const ok = await this.call(domain, action, id, data, {
      status, depends: options.depends, failure: options.failure ?? (options.schedule ? this.t.saveFailed : undefined),
    });
    if (this.actions.get(statusKey) !== status) return;
    status.pending = false;
    status.failed = !ok;
    if (ok) {
      const message = success?.() ?? options.success;
      this.actions.delete(statusKey);
      options.onSuccess?.();
      if (message) this.notify(message);
    } else if (!status.message) {
      this.actions.delete(statusKey);
    }
    this.requestUpdate();
  }

  run(id: EntityId, service: string, data: ServiceData = {}, options: ActionOptions = {}): void {
    if (id && this.available(id)) void this.sendAction(id, service, data, options);
  }

  runDevice(feedbackKey: string, service: string, data: ServiceData = {}, options: ActionOptions = {}): void {
    if (this.config?.device && service.startsWith("chihiros.")) {
      void this.sendAction(feedbackKey, service, data, { ...options, feedbackKey });
    }
  }

  command(label: string, id: EntityId, service: string, data: ServiceData = {}, options: ActionOptions = {}): TemplateResult {
    const statusKey = options.feedbackKey ?? id;
    const pending = statusKey && this.actions.get(statusKey)?.pending;
    return html`<div class="actions"><button class=${options.primary ? "primary" : nothing}
      ?disabled=${pending || options.disabled || !this.available(id) || this.blocked(options.depends ?? [])}
      @click=${() => this.run(id, service, data, options)}>${pending ? this.t.updating : label}</button></div>
      ${this.feedback(statusKey)}`;
  }

  doseButton(id: EntityId, volumeId: EntityId, name: string, channel: number): TemplateResult {
    const amount = num(this.state(volumeId)?.state);
    const ml = this.fmt(amount, 2);
    const pump = this.t.pump(channel);
    const label = name === pump ? pump : `${pump} · ${name}`;
    const pending = id && this.actions.get(id)?.pending;
    const device = this.config?.device;
    return html`<button ?disabled=${pending || !this.available(id) || amount === null || amount <= 0 ||
      !volumeId || this.fieldEdits.has(volumeId)}
      aria-label=${`${this.t.doseNow(ml)} · ${this.heading} · ${label}`}
      @click=${() => {
        if (id && device && amount !== null) {
          void this.sendAction(id, "chihiros.dose_ml", { pump: channel, ml: amount },
            { confirm: this.t.doseConfirm(label, ml), confirmLabel: this.t.doseNow(ml),
              depends: [volumeId], failure: this.t.doseFailed },
            () => this.t.doseSent(ml));
        }
      }}>${pending ? this.t.sendingDose : this.t.doseNow(ml)}</button>`;
  }

  options(id: EntityId, cls: "seg" | "chips", labels?: Readonly<Record<string, string>>): TemplateResult {
    const state = this.state(id);
    const value = this.value(id);
    return html`<div class=${cls}>${state?.attributes.options?.map((option) => {
      const selected = value === option;
      return html`<button class="opt ${selected ? "sel" : ""}" aria-pressed=${selected} ?disabled=${!this.available(id)}
        @click=${() => this.selectOption(id, option)}>${labels?.[option] ?? this.label(id, option)}</button>`;
    })}</div>${this.feedback(id)}`;
  }

  selectOption(id: EntityId, option: string): void {
    if (!id || !this.available(id)) return;
    const manualWrite = this.stepId || this.numberEdits.size;
    this.flushStep();
    if (!manualWrite && !this.errors.has(id) && this.value(id) === option) return;
    this.errors.delete(id);
    this.clearSaved();
    window.clearTimeout(this.selectEdits.get(id)?.ackTimer);
    const edit: SelectEdit = { value: option };
    this.selectEdits.set(id, edit);
    this.requestUpdate();
    void this.call("select", "select_option", id, { option }, { field: true }).then((ok) => {
      if (this.selectEdits.get(id) !== edit) return;
      if (!ok || this.state(id)?.state === option) {
        this.finishSelect(id, edit);
      } else {
        // The service result can arrive before the dashboard's state update.
        edit.ackTimer = window.setTimeout(() => this.finishSelect(id, edit), 1500);
      }
    });
  }

  private finishSelect(id: string, edit: SelectEdit): void {
    if (this.selectEdits.get(id) !== edit) return;
    window.clearTimeout(edit.ackTimer);
    this.selectEdits.delete(id);
    this.requestUpdate();
  }

  timeline(segments: readonly Segment[]): TemplateResult | typeof nothing {
    if (this.compact) return nothing;
    const pieces: TemplateResult[] = [];
    for (const { start, end } of segments) {
      for (const [a, b] of end > start ? [[start, end]] : [[start, 1440], [0, end]]) {
        if (b <= a) continue;
        pieces.push(html`<span class="seg-on"
          style="left:${a / 14.4}%;width:${(b - a) / 14.4}%"></span>`);
      }
    }
    const minute = this.minuteOfDay;
    const now = `${this.t.now}: ${clock(minute)}`;
    const summary = [...segments.map((s) => s.title), now].filter(Boolean).join(", ");
    return html`<div class="timeline" role="img" aria-label=${summary} style="--now:${minute / 14.4}%">
      <div class="bar">${pieces}</div>
      ${timelineHours}
    </div>`;
  }

  toggle(id: EntityId, options: ActionOptions = {}): void {
    if (!id) return;
    const state = this.value(id);
    if (state === null && !this.assumedUnknown(id)) return;
    this.clearSaved();
    const on = state === "on";
    this.run(id, `${id.split(".", 1)[0]}.${on ? "turn_off" : "turn_on"}`, {}, on ? { ...options, depends: [] } : options);
  }

  private stopCurveDemo(restore = false): void {
    window.clearInterval(this.curveDemoTimer);
    this.curveDemoTimer = undefined;
    const saved = this.curveMinuteBeforeDemo;
    this.curveMinuteBeforeDemo = undefined;
    if (!this.lightCurveDemo) return;
    this.lightCurveDemo = false;
    if (restore && saved !== undefined) {
      this.curveMinute = saved;
      this.curvePreview.clear();
      this.curveTimeDraft = undefined;
    }
  }

  previewCurveLevel(id: number, level: number): void {
    this.stopCurveDemo(false);
    this.curvePreview.set(id, level);
    this.requestUpdate();
  }

  chooseCurveMinute(minute: number): void {
    const wasDemo = this.lightCurveDemo;
    this.stopCurveDemo(false);
    const changed = wasDemo || minute !== this.curveMinute || this.curveTimeDraft !== undefined;
    if (!changed) return;
    this.curveMinute = minute;
    this.curvePreview.clear();
    this.curveTimeDraft = undefined;
    this.requestUpdate();
  }

  setCurveTimeDraft(draft?: string): void {
    const wasDemo = this.lightCurveDemo;
    this.stopCurveDemo(false);
    if (!wasDemo && draft === this.curveTimeDraft) return;
    this.curveTimeDraft = draft;
    this.requestUpdate();
  }

  chooseCurveTab(curve: boolean): void {
    this.curveTab = curve;
    this.stopCurveDemo(true);
    this.requestUpdate();
  }

  showLightCurveDemo(show: boolean, end = 1440): void {
    if (!show) {
      this.stopCurveDemo(true);
      this.requestUpdate();
      return;
    }
    this.stopCurveDemo(false);
    const span = end > 1440 ? 2880 : 1440;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const interval = reduced ? 500 : 100;
    const delta = reduced ? span / 24 : Math.max(1, Math.round(span / 120));
    this.curveMinuteBeforeDemo = this.curveMinute;
    this.curveMinute = 0;
    this.curvePreview.clear();
    this.curveTimeDraft = undefined;
    this.lightCurveDemo = true;
    this.curveDemoTimer = window.setInterval(() => {
      if (!this.isConnected || !this.lightCurveDemo) {
        this.stopCurveDemo(false);
        return;
      }
      this.curveMinute = (this.curveMinute + delta) % span;
      this.curvePreview.clear();
      this.curveTimeDraft = undefined;
      this.requestUpdate();
    }, interval);
    this.requestUpdate();
  }

  selectLightKelvin(kelvin?: number): void {
    this.lightKelvin = kelvin;
    this.requestUpdate();
  }

  setStirScheduleDraft(draft?: StirScheduleDraft): void {
    if (draft) this.stirScheduleChannel = draft.channel;
    this.stirScheduleDraft = draft;
    this.requestUpdate();
  }

  setFanScheduleDraft(draft?: FanScheduleDraft): void {
    this.fanScheduleDraft = draft;
    if (!draft && this.actions.get("fan_schedule")?.failed) this.actions.delete("fan_schedule");
    this.requestUpdate();
  }

  setFanThresholdDraft(draft?: FanThresholdDraft): void {
    this.fanThresholdDraft = draft;
    if (this.actions.get("fan_thresholds")?.failed) this.actions.delete("fan_thresholds");
    this.requestUpdate();
  }

  setHeaterScheduleDraft(periods?: readonly HeaterPeriodDraft[]): void {
    this.heaterScheduleDraft = periods;
    if (this.actions.get("heater_schedule")?.failed) this.actions.delete("heater_schedule");
    this.requestUpdate();
  }

  setHeaterAutoDefaultsDraft(draft?: HeaterAutoDefaultsDraft): void {
    this.heaterAutoDefaultsDraft = draft;
    this.requestUpdate();
  }

  setHeaterBacklightDraft(draft?: HeaterBacklightDraft): void {
    this.heaterBacklightDraft = draft;
    this.requestUpdate();
  }

  setPumpScheduleDraft(channel: number, draft?: PumpScheduleDraft): void {
    if (draft) {
      this.clearSaved();
      this.pumpScheduleDrafts.set(channel, draft);
    } else {
      this.pumpScheduleDrafts.delete(channel);
      const key = `pump_schedule_${channel}`;
      if (this.actions.get(key)?.failed) this.actions.delete(key);
    }
    this.requestUpdate();
  }

  actionState(id: EntityId): "pending" | "failed" | undefined {
    const action = id ? this.actions.get(id) : undefined;
    return action?.pending ? "pending" : action?.failed ? "failed" : undefined;
  }

  setLightSceneDraft(periods?: readonly LightPeriod[], dayNotice = ""): void {
    this.lightDayNotice = dayNotice;
    this.lightSceneDraft = periods;
    if (this.actions.get("light_schedule")?.failed) this.actions.delete("light_schedule");
    this.requestUpdate();
  }

  setLightCurveDraft(curve?: LightCurve): void {
    this.stopCurveDemo(false);
    this.lightCurveDraft = curve;
    if (this.actions.get("light_curve")?.failed) this.actions.delete("light_curve");
    if (curve === undefined) {
      this.curvePreview.clear();
      this.curveTimeDraft = undefined;
    }
    this.requestUpdate();
  }

  lampPower(lights: readonly string[], on: boolean): void {
    for (const id of lights) {
      this.run(id, on ? "light.turn_off" : "light.turn_on");
    }
  }

  private currentNumber(id: EntityId): number | null {
    return id?.startsWith("fan.") ? this.state(id)?.attributes.percentage ?? null : num(this.value(id));
  }

  numberValue(id: EntityId): number | null {
    return (id ? this.numberEdits.get(id)?.value : undefined) ?? this.currentNumber(id);
  }

  stepNumber(id: EntityId, direction: number): void {
    const attributes = this.state(id)?.attributes;
    const value = this.numberValue(id);
    if (!id || !attributes || value === null || !this.available(id)) return;
    const next = Math.min(attributes.max ?? 99, Math.max(attributes.min ?? 0, value + (attributes.step ?? 0.5) * direction));
    this.previewNumber(id, Math.round(next * 100) / 100);
    window.clearTimeout(this.stepTimer);
    this.stepId = id;
    this.stepTimer = window.setTimeout(() => this.flushStep(), STEP_DELAY);
  }

  private flushStep(): void {
    window.clearTimeout(this.stepTimer);
    this.commitNumber(this.stepId);
    this.stepId = undefined;
  }

  previewNumber(id: EntityId, value: number): void {
    if (!id) return;
    this.numberEdits.set(id, { value });
    this.requestUpdate();
  }

  commitNumber(id: EntityId): void {
    if (!id) return;
    const edit = this.numberEdits.get(id);
    if (!edit || edit.submitted) return;
    if (edit.value === this.currentNumber(id)) {
      this.numberEdits.delete(id);
      this.requestUpdate();
      return;
    }
    if (id.startsWith("fan.")) {
      this.submitEdit(this.numberEdits, id, edit, "fan", "set_percentage", { percentage: edit.value });
    } else {
      this.submitEdit(this.numberEdits, id, edit, "number", "set_value", { value: edit.value });
    }
  }

  lightValues(id: string, channels = false): readonly number[] | undefined {
    const edit = this.lightEdits.get(id);
    return channels ? edit?.channels ?? edit?.value : edit?.value;
  }

  previewLight(id: string, values: readonly number[], index: number, value: number): void {
    let edit = this.lightEdits.get(id);
    if (!edit || edit.submitted || edit.channels) {
      const attributes = this.state(id)?.attributes;
      const source = attributes?.rgbw_color ?? attributes?.rgb_color;
      const brightness = attributes?.brightness ?? 255;
      const raw = this.deviceLayout?.kind === "light" && this.deviceLayout.channel_maxima;
      const components = raw ? undefined : edit?.components?.slice() ?? source?.map((v) => Math.round(v * brightness / 255));
      edit = { value: [...values], components };
      this.lightEdits.set(id, edit);
    }
    edit.value[index] = value;
    if (edit.components) edit.components[index] = Math.round(value * 255 / 100);
    this.requestUpdate();
  }

  previewLightLevels(id: string, values: number[], raw = false): void {
    const components = !raw && values.length > 1 ? values.map((p) => Math.round(p * 255 / 100)) : undefined;
    const layout = this.deviceLayout;
    const channels = components && layout?.kind === "light" && layout.power_profile
      ? nativePreviewLevels(this, layout, components) : undefined;
    this.lightEdits.set(id, { value: raw ? values.map(Math.round) : values, components, channels });
    this.requestUpdate();
  }

  commitLight(id: string): void {
    const edit = this.lightEdits.get(id);
    if (!edit || edit.submitted) return;
    const values = edit.components ?? edit.value;
    const maximum = Math.max(...values);
    if (maximum === 0) {
      this.submitEdit(this.lightEdits, id, edit, "light", "turn_off", {});
      return;
    }
    if (!edit.components && this.deviceLayout?.kind === "light" && this.deviceLayout.channel_maxima) {
      this.submitEdit(this.lightEdits, id, edit, "chihiros", "set_led_levels", { levels: edit.value });
      return;
    }
    const colorMode = values.length === 4 ? "rgbw_color" : values.length === 3 ? "rgb_color" : null;
    const data: ServiceData = colorMode
      ? { [colorMode]: values.map((value) => Math.round(value * 255 / maximum)), brightness: maximum }
      : { brightness_pct: Math.round(maximum) };
    this.submitEdit(this.lightEdits, id, edit, "light", "turn_on", data);
  }

  private submitEdit<T>(edits: Map<string, Edit<T>>, id: string, edit: Edit<T>, domain: string, service: string, data: ServiceData): void {
    edit.submitted = true;
    const status: ActionStatus = { pending: true };
    this.actions.set(id, status);
    this.requestUpdate();
    void this.call(domain, service, id, data, { status, failure: this.t.settingFailed }).then((ok) => {
      status.pending = false;
      status.failed = !ok;
      if (ok && this.actions.get(id) === status) this.actions.delete(id);
      if (edits.get(id) === edit) edits.delete(id);
      this.requestUpdate();
    });
  }

  private call(domain: string, service: string, id: EntityId, data: ServiceData,
    { depends = [], field = false, failure, status }: CallOptions = {}): Promise<boolean> {
    const home = this.home;
    const device = this.config?.device;
    if (!id || !home || !device) return Promise.resolve(false);
    // Re-check dependencies *inside* the queue: the preceding blur may have failed.
    this.serviceQueue = this.serviceQueue.then(async () => {
      if (device !== this.config?.device) return false;
      if (this.blocked(depends)) {
        if (status) status.message = this.t.fixFields;
        return false;
      }
      try {
        await home.callService(domain, service, domain === "chihiros" ? { device_id: device, ...data } : { entity_id: id, ...data });
        if (device !== this.config?.device) return false;
        if (field) {
          this.rejectedWrites.delete(id);
          if (!this.fieldEdits.has(id)) this.errors.delete(id);
        }
        return true;
      } catch (error) {
        if (device !== this.config?.device) return false;
        const response = error as { code?: string; translation_domain?: string; translation_key?: string } | null;
        const message = response?.code === "unauthorized" ? this.t.permissionDenied
          : response?.code === "invalid_format" ? this.t.requestRejected
          : response?.translation_domain === "chihiros" && response.translation_key === "pump_color_not_saved"
            ? this.t.channelColorNotSaved
            : response?.translation_domain === "chihiros" && response.translation_key === "fan_schedule_stale"
              ? this.t.fanScheduleStale
              : response?.translation_domain === "chihiros" && response.translation_key === "pump_schedule_stale"
                ? this.t.pumpScheduleStale
                : failure ?? (field ? this.t.settingFailed : this.t.commandFailed);
        if (field) {
          this.rejectedWrites.add(id);
          this.errors.set(id, message);
        }
        if (status) status.message = message;
        return false;
      } finally {
        if (device === this.config?.device) {
          this.requestUpdate();
        }
      }
    });
    return this.serviceQueue;
  }
}

declare global {
  interface Window {
    customCards?: { type: string; name: string; description: string; documentationURL: string; preview?: boolean }[];
  }
}

if (!customElements.get("chihiros-card")) {
  customElements.define("chihiros-card", ChihirosCard);
  (window.customCards ??= []).push({
    type: "chihiros-card",
    name: "Chihiros",
    description: "Dosing pump, lamp, heater, CO2 controller, cooling fan or stirrer: levels, schedules and settings in one card.",
    documentationURL: "https://github.com/TheMicDiet/chihiros-led-control",
    preview: true,
  });
}
if (!customElements.get("chihiros-pump-card")) {
  customElements.define("chihiros-pump-card", class extends ChihirosCard {});
}
