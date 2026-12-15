export type EntityId = string | null | undefined;

export interface EntityState {
  readonly state: string;
  readonly attributes: {
    readonly options?: readonly string[];
    readonly schedule_type?: string | null;
    readonly supported_color_modes?: readonly string[];
    readonly rgb_color?: readonly number[];
    readonly rgbw_color?: readonly number[];
    readonly brightness?: number;
    readonly friendly_name?: string;
    readonly unit_of_measurement?: string;
    readonly preset_mode?: string;
    readonly percentage?: number;
    readonly min?: number;
    readonly max?: number;
    readonly step?: number;
  };
}

export type ServiceData = Record<string, string | number | readonly number[]>;

export interface HomeAssistant {
  readonly states: Readonly<Record<string, EntityState | undefined>>;
  readonly language?: string;
  readonly locale?: { readonly language?: string; readonly number_format?: string };
  readonly config?: { readonly time_zone?: string };
  callWS<T>(message: { type: "chihiros/device_entities"; device_id: string }): Promise<T>;
  callService(domain: string, service: string, data: ServiceData): Promise<unknown>;
  formatEntityState?(state: EntityState, value?: string): string;
}

interface Layout<Kind extends string> {
  readonly kind: Kind;
  readonly name: string | null;
  readonly parts: Readonly<Partial<Record<string, string>>>;
  readonly lights: readonly string[];
}

type PumpPart =
  | "liquid" | "schedule" | "schedule_save" | "schedule_type" | "days" | "daily_dose" | "dose_time"
  | "hourly_minute" | "container_size" | "container_remaining" | "container_refilled" | "days_left"
  | "dose" | "dose_volume" | "dosed_today" | `timer_${number}_${"time" | "ml"}`
  | `window_${number}_${"start" | "end" | "count"}`;

type Channel<Part extends string> = {
  readonly channel: number;
  readonly entities: Readonly<Partial<Record<Part, string | null>>>;
};

export type PumpChannel = Channel<PumpPart>;
export type PumpEntities = PumpChannel["entities"];
export type PumpLayout = Layout<"pump"> & {
  readonly channels: readonly PumpChannel[];
  /** Existing select options indexed by weekday mask, with Monday in bit 0. */
  readonly day_options?: readonly (string | null)[];
};
export type StirrerLayout = Layout<"stirrer"> & { readonly channels: readonly Channel<"switch" | "speed" | "pre_run">[] };
export type LightLayout = Layout<"light">;
export type HeaterLayout = Layout<"heater">;
export type Co2Layout = Layout<"co2">;
export type DeviceLayout = PumpLayout | StirrerLayout | LightLayout | HeaterLayout | Co2Layout | Layout<"other">;
