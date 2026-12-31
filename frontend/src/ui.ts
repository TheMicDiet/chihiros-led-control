import { html, nothing, svg } from "lit";
import type { TemplateResult } from "lit";
import type { EntityId, EntityState, FanPeriod, HomeAssistant, LightCurve, LightPeriod, SavedSchedule, ServiceData } from "./ha";
import type { Messages } from "./strings";

export interface Segment {
  start: number;
  end: number;
  title?: string;
}

export interface FieldOptions {
  placeholder?: string;
  context?: string;
  confirm?: (value: string) => string;
  min?: number;
  max?: number;
  step?: number;
  disabled?: boolean;
}

export interface ActionOptions {
  depends?: readonly EntityId[];
  confirm?: string;
  confirmLabel?: string;
  destructive?: boolean;
  success?: string;
  disabled?: boolean;
  primary?: boolean;
  schedule?: boolean;
  failure?: string;
  feedbackKey?: string;
  onSuccess?: () => void;
}

export interface StirPointDraft {
  readonly start: string;
  readonly seconds: string;
}

export interface FanPeriodDraft {
  readonly start: string;
  readonly end: string;
  readonly speed: string;
  readonly temperature: string;
  readonly weekdays: number;
}

export interface FanScheduleDraft {
  readonly expected: readonly FanPeriod[];
  readonly periods: readonly FanPeriodDraft[];
}

export type FanThresholdDraft = Partial<Record<"low" | "high", string>>;

export interface HeaterPeriodDraft {
  readonly start: string;
  readonly end: string;
  readonly temperature: string;
}

export interface HeaterAutoDefaultsDraft {
  readonly temperature?: string;
  readonly power?: string;
}

export interface HeaterBacklightDraft {
  readonly start: string;
  readonly end: string;
  readonly weekdays: number;
  readonly editing?: boolean;
}

export type PumpMode = "single" | "auto" | "timer" | "free";

export interface PumpTimerRow {
  readonly time: string;
  readonly ml: string;
}

export interface PumpWindowRow {
  readonly start: string;
  readonly end: string;
  readonly count: string;
}

export interface PumpScheduleDraft {
  readonly compensate?: boolean;
  readonly active?: boolean;
  readonly expected: {
    readonly schedule: SavedSchedule | null;
    readonly active: boolean | null;
    readonly compensate: boolean | null;
    readonly interruption_count: number;
  };
  readonly type: PumpMode;
  readonly frequency: number;
  readonly doseTime: string;
  readonly dailyMl: string;
  readonly hourlyMinute: string;
  readonly timer: readonly PumpTimerRow[];
  readonly windows: readonly PumpWindowRow[];
}

export interface StirScheduleDraft {
  readonly channel: number;
  readonly active: boolean;
  readonly frequency: number;
  readonly points: readonly StirPointDraft[];
}

export interface View {
  readonly hass?: HomeAssistant;
  readonly t: Messages;
  readonly heading: string;
  readonly compact: boolean;
  readonly minuteOfDay: number;
  readonly weekdayIndex: number;
  readonly lightSceneDraft?: readonly LightPeriod[];
  setLightSceneDraft(periods?: readonly LightPeriod[], dayNotice?: string): void;
  readonly lightCurveDraft?: LightCurve;
  setLightCurveDraft(curve?: LightCurve): void;
  readonly lightDayNotice: string;
  readonly curveMinute: number;
  readonly curveTimeDraft?: string;
  readonly curveTab?: boolean;
  readonly curvePreview: Map<number, number>;
  previewCurveLevel(id: number, level: number): void;
  readonly lightCurveDemo: boolean;
  showLightCurveDemo(show: boolean, end?: number): void;
  readonly lightKelvin?: number;
  selectLightKelvin(kelvin?: number): void;
  readonly stirScheduleChannel?: number;
  readonly stirScheduleDraft?: StirScheduleDraft;
  setStirScheduleDraft(draft?: StirScheduleDraft): void;
  readonly fanScheduleDraft?: FanScheduleDraft;
  setFanScheduleDraft(draft?: FanScheduleDraft): void;
  readonly fanThresholdDraft?: FanThresholdDraft;
  setFanThresholdDraft(draft?: FanThresholdDraft): void;
  readonly heaterScheduleDraft?: readonly HeaterPeriodDraft[];
  setHeaterScheduleDraft(periods?: readonly HeaterPeriodDraft[]): void;
  readonly heaterAutoDefaultsDraft?: HeaterAutoDefaultsDraft;
  setHeaterAutoDefaultsDraft(draft?: HeaterAutoDefaultsDraft): void;
  readonly heaterBacklightDraft?: HeaterBacklightDraft;
  setHeaterBacklightDraft(draft?: HeaterBacklightDraft): void;
  readonly pumpScheduleDrafts: ReadonlyMap<number, PumpScheduleDraft>;
  setPumpScheduleDraft(channel: number, draft?: PumpScheduleDraft): void;
  chooseCurveMinute(minute: number): void;
  setCurveTimeDraft(draft?: string): void;
  chooseCurveTab(curve: boolean): void;
  confirm(message: string, confirmLabel?: string, destructive?: boolean): Promise<boolean>;
  actionState(id: EntityId): 'pending' | 'failed' | undefined;
  readonly colors?: readonly string[];
  state(id: EntityId): EntityState | undefined;
  value(id: EntityId): string | null;
  label(id: EntityId, option?: string | null): string;
  available(id: EntityId): boolean;
  field(label: string, id: EntityId, kind: "text" | "time" | "number", options?: FieldOptions): TemplateResult;
  unit(id: EntityId): string;
  blocked(ids: readonly EntityId[]): boolean;
  command(label: string, id: EntityId, service: string, data?: ServiceData, options?: ActionOptions): TemplateResult;
  run(id: EntityId, service: string, data?: ServiceData, options?: ActionOptions): void;
  runDevice(feedbackKey: string, service: string, data?: ServiceData, options?: ActionOptions): void;
  switchControl(label: string, id: EntityId, sub?: string, options?: ActionOptions): TemplateResult | typeof nothing;
  doseButton(id: EntityId, volumeId: EntityId, name: string, channel: number): TemplateResult;
  feedback(id: EntityId): TemplateResult | typeof nothing;
  notify(message: string): void;
  options(id: EntityId, cls: "seg" | "chips", labels?: Readonly<Record<string, string>>): TemplateResult;
  selectOption(id: EntityId, option: string): void;
  fmt(value: unknown, digits?: number): string;
  formatTime(timestamp: number): string;
  formatDateTime(iso: string): string | null;
  head(sub: string | TemplateResult, available: boolean, control?: TemplateResult): TemplateResult;
  settingsHead(heading?: string, sub?: string): TemplateResult;
  switchButton(label: string, on: boolean, disabled: boolean, onClick: () => void): TemplateResult;
  timeline(segments: readonly Segment[]): TemplateResult | typeof nothing;
  toggle(id: EntityId, options?: ActionOptions): void;
  open(channel?: number, trigger?: string): void;
  numberValue(id: EntityId): number | null;
  stepNumber(id: EntityId, direction: number): void;
  previewNumber(id: EntityId, value: number): void;
  commitNumber(id: EntityId): void;
  lightValues(id: string, channels?: boolean): readonly number[] | undefined;
  previewLight(id: string, values: readonly number[], index: number, value: number): void;
  previewLightLevels(id: string, values: number[], raw?: boolean): void;
  commitLight(id: string): void;
  lampPower(lights: readonly string[], on: boolean): void;
  moreInfo(id: EntityId): void;
}

export function isAdmin(view: View): boolean {
  return view.hass?.user?.is_admin === true;
}

export function num(value: unknown): number | null {
  const parsed = typeof value === "number" ? value : typeof value === "string" ? Number.parseFloat(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

export const hhmm = (value: string | null | undefined): string => value && value.length >= 5 ? value.slice(0, 5) : "";
export const minutes = (value: string): number => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));

const ICON = {
  light: svg`<path d="M5 4h14l3 5H2zM12 13v7M6 13l-3 5m15-5 3 5"></path>`,
  pump: svg`<path d="M12 2C10 6 5 11 5 15a7 7 0 0 0 14 0c0-4-5-9-7-13Z M8.5 15a3.5 3.5 0 0 0 3.5 3.5"></path>`,
  heater: svg`<path d="M7 13V5a3 3 0 0 1 6 0v8a5 5 0 1 1-6 0ZM10 8v9M17 5h4m-4 4h2m-2 4h4"></path>
    <circle cx="10" cy="17" r="1"></circle>`,
  co2: svg`<circle cx="9" cy="15" r="6"></circle><circle cx="17" cy="6" r="3.5"></circle>
    <path d="M6.5 15A2.5 2.5 0 0 1 9 12.5"></path>`,
  stirrer: svg`<path d="M5 3v10a3 3 0 0 0 3 3h8a3 3 0 0 0 3-3V3M5 8c5-3 9 3 14 0M10 13h4M3 20h18"></path>`,
  fan: svg`<circle cx="12" cy="12" r="2.5"></circle>
    ${[0, 120, 240].map(angle => svg`<path transform="rotate(${angle} 12 12)"
      d="M10 10.5C6 3 12 1 16 3c3 2-3 3-3 7"></path>`)}`,
  copy: svg`<rect x="8" y="8" width="12" height="13" rx="2"></rect><path d="M5 16H4a1 1 0 0 1-1-1V5a2 2 0 0 1 2-2h10a1 1 0 0 1 1 1v1"></path>`,
  expand: svg`<path d="m6 9 6 6 6-6"></path>`,
  back: svg`<path d="M20 12H4m7-7-7 7 7 7"></path>`,
  settings: svg`<circle cx="12" cy="12" r="3.25"></circle>
    <path d="M10 2h4l.6 2.5 2.5 1.4 2.4-.7 2 3.5-1.9 1.8v3l1.9 1.8-2 3.5-2.4-.7-2.5 1.4L14 22h-4l-.6-2.5-2.5-1.4-2.4.7-2-3.5 1.9-1.8v-3L2.5 8.7l2-3.5 2.4.7 2.5-1.4Z"></path>`,
  minus: svg`<path d="M5 12h14"></path>`,
  plus: svg`<path d="M5 12h14M12 5v14"></path>`,
};

export const icon = (name: keyof typeof ICON): TemplateResult =>
  html`<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[name]}</svg>`;
