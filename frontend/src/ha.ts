export type EntityId = string | null | undefined;

export interface SavedSchedule {
  type: string;
  frequency: number | null;
  daily_ml: number | null;
  points: readonly {
    start_hour: number;
    start_minute: number;
    volume_ml?: number;
    duration_minutes?: number;
    number?: number;
  }[];
}

export type LightLevels = Readonly<Record<string, number>>;
export type LightCurve = Readonly<Record<string, readonly (readonly [number, number])[]>>;

export interface LightPeriod {
  readonly start: string;
  readonly end: string;
  readonly ramp_up_minutes: number;
  readonly weekdays: readonly string[];
  readonly brightness: number | LightLevels;
}

export interface LinkedCo2State {
  readonly linked?: boolean;
  readonly linked_master?: string | null;
  readonly linked_master_name?: string | null;
  readonly linked_delay_minutes?: number;
  readonly synced_delay_minutes?: number;
  readonly synced_scenes?: readonly {
    readonly start: string;
    readonly end: string;
    readonly weekdays: number;
    readonly installed_weekdays?: number;
  }[];
  readonly available_lights?: readonly { readonly address: string; readonly name: string }[];
}

export interface FanPeriod {
  readonly start: string;
  readonly end: string;
  readonly speed: number;
  readonly temperature_c: number;
  readonly weekdays: number;
}

export interface EntityState {
  readonly state: string;
  readonly attributes: LinkedCo2State & {
    readonly assumed_state?: boolean;
    readonly options?: readonly string[];
    readonly schedule_type?: string | null;
    readonly saved_schedule?: SavedSchedule | null;
    readonly stirrer_master?: string | null;
    readonly saved_stir_schedule?: {
      readonly active: boolean;
      readonly frequency: number;
      readonly points: readonly { readonly start: string; readonly seconds: number }[];
    } | null;
    readonly saved_fan_schedule?: readonly FanPeriod[];
    readonly fan_schedule_uncertain?: boolean;
    readonly fan_thresholds?: { readonly low: number | null; readonly high: number | null };
    readonly fan_thresholds_confirmed?: boolean;
    readonly confirmed_thresholds?: readonly [number, number];
    readonly saved_heater_schedule?: readonly { start: string; end: string; temperature_c: number }[] | null;
    readonly backlight_schedule?: { readonly start: string; readonly end: string; readonly weekdays: number } | null;
    readonly saved_point_count?: number | null;
    readonly saved_curve?: LightCurve | null;
    readonly saved_periods?: readonly LightPeriod[] | null;
    readonly saved_kind?: "scene" | "curve" | "cleared" | "partial" | "unknown" | "writing";
    readonly operation?: string;
    readonly can_start?: boolean;
    readonly restore_target?: { mode: string } | null;
    readonly start_percent?: number | null;
    readonly duration_days?: number | null;
    readonly schedule_editable?: boolean;
    readonly active?: boolean | null;
    readonly programming_uncertain?: boolean;
    readonly interruption_count?: number;
    readonly compensate?: boolean | null;
    readonly dose_delay?: boolean | null;
    readonly volume_alert?: boolean;
    readonly last_sent_color?: number | null;
    readonly override_until?: string;
    readonly override_on?: boolean;
    readonly source?: string;
    readonly error?: string | null;
    readonly alarms?: readonly string[];
    readonly deadline?: string | null;
    readonly percent?: number | null;
    readonly periods?: readonly Required<Co2Period>[];
    readonly needs_recovery?: boolean;
    readonly preset_modes?: readonly string[];
    readonly percentage_step?: number;
    readonly supported_color_modes?: readonly string[];
    readonly color?: string;
    readonly rgb_color?: readonly number[];
    readonly rgbw_color?: readonly number[];
    readonly raw_levels?: LightLevels;
    readonly available_levels?: LightLevels;
    readonly max_power?: number;
    readonly display_basis?: number;
    readonly max_show_power?: number;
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

export interface Co2Period {
  readonly row_id?: number;
  readonly start: string;
  readonly end: string;
  readonly enabled: boolean;
}

export interface DosingPoint {
  readonly start: string;
  readonly ml?: number;
  readonly end?: string;
  readonly count?: number;
}

export type ServiceData = Record<string, boolean | string | number | readonly number[] | readonly LightPeriod[] | readonly Co2Period[] | readonly DosingPoint[] | readonly { readonly start: string; readonly seconds: number }[] | readonly FanPeriod[] | readonly { readonly start: string; readonly end: string; readonly temperature_c: number }[] | LightCurve | { readonly schedule: SavedSchedule | null; readonly active: boolean | null; readonly compensate: boolean | null }>;

export interface HomeAssistant {
  readonly themes?: { readonly darkMode: boolean };
  readonly states: Readonly<Record<string, EntityState | undefined>>;
  readonly entities?: Readonly<Record<string, { readonly device_id?: string | null; readonly platform?: string }>>;
  readonly devices?: Readonly<Record<string, {
    readonly name?: string | null;
    readonly name_by_user?: string | null;
    readonly manufacturer?: string | null;
  }>>;
  readonly connected?: boolean;
  readonly user?: { readonly is_admin: boolean };
  readonly connection: {
    subscribeMessage<T>(callback: (event: T) => void, message:
      { type: "config_entries/subscribe" } | { type: "subscribe_events"; event_type: "entity_registry_updated" }): Promise<() => void>;
  };
  readonly language?: string;
  readonly locale?: {
    readonly language?: string;
    readonly number_format?: string;
    readonly time_zone?: "local" | "server";
  };
  readonly config?: {
    readonly time_zone?: string;
    readonly unit_system?: { readonly temperature?: string };
  };
  callWS<T>(message: { type: "chihiros/device_entities"; device_id: string }): Promise<T>;
  callWS<T>(message: { type: "config/entity_registry/get"; entity_id: string }): Promise<T>;
  callWS<T>(message: {
    type: "recorder/statistics_during_period";
    start_time: string;
    end_time: string;
    statistic_ids: string[];
    period: "hour";
    units?: { temperature: "°C" | "°F" | "K" };
    types: ("mean" | "min" | "max")[];
  }): Promise<T>;
  callService(domain: string, service: string, data: ServiceData): Promise<unknown>;
  callApi<T>(method: "POST" | "DELETE", path: string, data?: Readonly<Record<string, string | number>>): Promise<T>;
  formatEntityState?(state: EntityState, value?: string): string;
}

interface Layout<Kind extends string> {
  readonly kind: Kind;
  readonly name: string | null;
  readonly parts: Readonly<Partial<Record<string, string>>>;
  readonly lights: readonly string[];
}

type PumpPart =
  | "liquid" | "schedule" | "container_size" | "container_remaining" | "container_refilled" | "days_left"
  | "dose" | "dose_volume" | "dosed_today" | "total_dosed" | "last_calibration";

type Channel<Part extends string> = {
  readonly channel: number;
  readonly entities: Readonly<Partial<Record<Part, string | null>>>;
};

export type PumpChannel = Channel<PumpPart>;
export type PumpEntities = PumpChannel["entities"];
export type PumpLayout = Layout<"pump"> & {
  readonly legacy_pump: boolean;
  readonly calibration_issue?: string;
  readonly channels: readonly PumpChannel[];
};
export type StirrerLayout = Layout<"stirrer"> & {
  readonly channels: readonly Channel<"switch" | "speed" | "pre_run" | "name" | "liquid">[];
  readonly master?: string | null;
  readonly linked?: boolean;
  readonly available_pumps?: readonly { readonly address: string; readonly name: string }[];
};
export type LightLayout = Layout<"light"> & {
  readonly channel_maxima?: LightLevels | null;
  readonly power_profile?: {
    readonly max_power: number;
    readonly display_basis: number;
    readonly max_show_power: number;
    readonly power_loss: number;
    readonly factor: number;
    readonly raw_budget: number;
    readonly watts: Readonly<Record<string, readonly number[]>>;
    readonly minimum_watts?: Readonly<Record<string, readonly number[]>>;
  } | null;
  readonly scene_channel?: string;
  readonly scene_channels: readonly string[];
  readonly curve_channels?: Readonly<Record<string, number>>;
  readonly curve_time_step?: number;
  readonly supports_weekdays: boolean;
  readonly scene_supported?: boolean;
  readonly min_fan_speed?: number;
  readonly color_presets?: Readonly<Record<string, LightLevels>>;
  readonly cct_anchors?: readonly { readonly kelvin: number; readonly levels: LightLevels }[];
};
export type HeaterLayout = Layout<"heater">;
export type Co2Layout = Layout<"co2"> & LinkedCo2State & {
  readonly supports_override?: boolean;
  readonly supports_linked_co2?: boolean;
};
export type FanLayout = Layout<"fan">;
export type DeviceLayout = PumpLayout | StirrerLayout | LightLayout | HeaterLayout | Co2Layout | FanLayout | Layout<"other">;
