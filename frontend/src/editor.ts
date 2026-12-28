import { css, html, LitElement, type TemplateResult } from "lit";
import type { DeviceLayout, HomeAssistant } from "./ha";
import { messages } from "./strings";

interface CardConfig {
  readonly device?: string;
  readonly title?: string;
  readonly colors?: readonly string[];
  readonly compact?: boolean;
}

interface EditorChannel {
  readonly channel: number;
  readonly liquid: string | null;
}

interface FormData {
  [key: string]: unknown;
}

function colorToRgb(color: string | undefined): readonly number[] | undefined {
  const match = color?.trim().match(/^#([\da-f]{3}|[\da-f]{6})$/i);
  if (!match) return undefined;
  const hex = match[1].length === 3 ? [...match[1]].map((char) => char + char).join("") : match[1];
  return [0, 2, 4].map((offset) => Number.parseInt(hex.slice(offset, offset + 2), 16));
}

function rgbToHex(value: unknown): string | undefined {
  if (!Array.isArray(value) || value.length < 3) return undefined;
  const channels = value.slice(0, 3);
  if (!channels.every((part) => typeof part === "number" && Number.isFinite(part))) return undefined;
  return `#${channels.map((part: number) =>
    Math.max(0, Math.min(255, Math.round(part))).toString(16).padStart(2, "0")).join("")}`;
}

export class ChihirosCardEditor extends LitElement {
  static styles = css`
    :host { display: block; }
  `;

  private config?: CardConfig;
  private home?: HomeAssistant;
  private channels: readonly EditorChannel[] = [];
  private requestedDevice?: string;

  get hass(): HomeAssistant | undefined {
    return this.home;
  }

  set hass(hass: HomeAssistant | undefined) {
    this.home = hass;
    this.loadChannels();
    this.requestUpdate();
  }

  setConfig(config: CardConfig): void {
    this.config = config;
    this.loadChannels();
    this.requestUpdate();
  }

  private loadChannels(): void {
    const device = this.config?.device;
    if (!device || !this.home || this.requestedDevice === device) return;
    this.requestedDevice = device;
    this.channels = [];
    const request = this.home.callWS<DeviceLayout>({ type: "chihiros/device_entities", device_id: device });
    void request.then((layout) => {
      if (this.requestedDevice !== device) return;
      this.channels = layout.kind === "pump"
        ? layout.channels.map((channel) => ({ channel: channel.channel, liquid: channel.entities.liquid ?? null }))
        : [];
      this.requestUpdate();
    }).catch(() => {
      if (this.requestedDevice === device) this.requestUpdate();
    });
  }

  private colorSlots(): readonly EditorChannel[] {
    const count = Math.max(this.channels.length, this.config?.colors?.length ?? 0);
    return Array.from({ length: count }, (_, index) =>
      this.channels[index] ?? { channel: index + 1, liquid: null });
  }

  private get strings() {
    return messages(this.home?.locale?.language || this.home?.language);
  }

  private channelLabel(index: number): string {
    const slot = this.colorSlots()[index];
    const liquid = slot?.liquid ? this.home?.states[slot.liquid]?.state.trim() : "";
    return this.strings.pumpColor(liquid || this.strings.pump(slot?.channel ?? index + 1));
  }

  private computeLabel = (schema: { name: string }): string | undefined => {
    const t = this.strings;
    if (schema.name === "device") return t.editorDevice;
    if (schema.name === "title") return t.editorTitle;
    if (schema.name === "compact") return t.editorCompact;
    const match = /^color_(\d+)$/.exec(schema.name);
    if (match) return this.channelLabel(Number(match[1]) - 1);
    return undefined;
  };

  private computeHelper = (schema: { name: string }): string | undefined =>
    /^color_\d+$/.test(schema.name) ? this.strings.pumpColorHint : undefined;

  private valueChanged(event: CustomEvent<{ value: FormData }>): void {
    event.stopPropagation();
    const value = event.detail.value;
    const slots = this.colorSlots();
    const colors = slots.map((_, index) => rgbToHex(value[`color_${index + 1}`]) ?? "");
    while (colors.length && !colors[colors.length - 1]) colors.pop();
    const config: {
      device?: string;
      title?: string;
      colors?: readonly string[];
      compact?: boolean;
    } = { ...this.config };
    if (typeof value.device === "string" && value.device) config.device = value.device;
    else delete config.device;
    if (typeof value.title === "string" && value.title.trim()) config.title = value.title;
    else delete config.title;
    if (value.compact === true) config.compact = true;
    else delete config.compact;
    if (colors.length) config.colors = colors;
    else delete config.colors;
    this.dispatchEvent(new CustomEvent("config-changed", {
      detail: { config },
      bubbles: true,
      composed: true,
    }));
  }

  protected render(): TemplateResult {
    const slots = this.colorSlots();
    const schema = [
      { name: "device", required: true, selector: { device: { integration: "chihiros" } } },
      { name: "title", selector: { text: {} } },
      { name: "compact", selector: { boolean: {} } },
      ...slots.map((_, index) => ({ name: `color_${index + 1}`, selector: { color_rgb: {} } })),
    ];
    const data: FormData = { device: this.config?.device, title: this.config?.title, compact: this.config?.compact };
    slots.forEach((_, index) => {
      const rgb = colorToRgb(this.config?.colors?.[index]);
      if (rgb) data[`color_${index + 1}`] = rgb;
    });
    return html`<ha-form
      .hass=${this.home}
      .data=${data}
      .schema=${schema}
      .computeLabel=${this.computeLabel}
      .computeHelper=${this.computeHelper}
      @value-changed=${this.valueChanged}
    ></ha-form>`;
  }
}

if (!customElements.get("chihiros-card-editor")) {
  customElements.define("chihiros-card-editor", ChihirosCardEditor);
}
