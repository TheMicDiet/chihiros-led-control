import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import type { LightLayout } from '../ha';
import type { View } from '../ui';
import { num } from '../ui';
import { renderThresholds } from './fan';
import { curveDraftDirty, lightCurveEditor } from './light-curve';
import { manualPreviewPower, renderManualLight, resolveManualLights } from './light-manual';
import { powerMeter } from './light-power';
import { lightEditor, sceneDraftDirty, storedLight } from './light-schedule';

const WATTS_PER_UNIT: Readonly<Record<string, number>> = {
  mW: 0.001, W: 1, kW: 1000, MW: 1e6, GW: 1e9, TW: 1e12, 'BTU/h': 0.29307107,
};

function sensorWatts(view: View, id: string | undefined): number | null {
  const value = num(view.value(id));
  const factor = WATTS_PER_UNIT[view.unit(id)];
  return value === null || factor === undefined ? null : value * factor;
}

export function renderLight(view: View, layout: LightLayout, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  if (page === 'schedule') return scheduleEditor(view, layout);
  const t = view.t;
  const p = layout.parts;
  const lights = layout.lights;
  const autoState = view.state(p.auto_mode)?.state;
  const temporary = view.state(p.light_temporary_light);
  const acclim = view.state(p.light_acclimatization);
  const temporaryOn = temporary?.state === 'on';
  const acclimOn = acclim?.state === 'on';
  const manual = !p.auto_mode || autoState === 'off';
  const hasCurve = Boolean(p.auto_mode && layout.curve_channels && Object.keys(layout.curve_channels).length > 0);
  const canEditSchedule = hasCurve || (layout.scene_supported && !!p.auto_mode);
  const periodsDirty = sceneDraftDirty(view, layout);
  const curveDirty = curveDraftDirty(view, layout);
  const dualSchedule = hasCurve && !!layout.scene_supported;
  const noticeText = periodsDirty && !curveDirty && dualSchedule
    ? t.lightDraftChangedIn(t.lightPeriods)
    : curveDirty && !periodsDirty && dualSchedule
      ? t.lightDraftChangedIn(t.customLightCurve)
      : periodsDirty || curveDirty ? t.lightDraftChanged : undefined;
  const notice = noticeText ? html`<p class="warn">${noticeText}</p>` : nothing;
  const mode = !p.auto_mode || temporaryOn ? nothing : html`
    <div class="mode-picker" role="group" aria-label=${t.lightMode} aria-description=${t.modeImmediate}>
      <div class="chips">
      ${[false, true].map((auto) => {
        const selected = autoState === (auto ? 'on' : 'off');
        return html`<button class="opt ${selected ? 'sel' : ''}" aria-pressed=${selected}
          ?disabled=${!view.available(p.auto_mode)}
          @click=${() => {
            if (!selected) view.run(p.auto_mode, auto ? 'switch.turn_on' : 'switch.turn_off', {},
              { confirm: !auto && acclimOn ? t.manualOverride : undefined });
          }}>${auto ? t.lampAuto : t.lampManual}</button>`;
      })}
    </div>${view.feedback(p.auto_mode)}</div>`;
  const programStatus = html`
    ${acclimOn && acclim?.attributes.percent != null ? html`<p class="note">
      ${t.acclimProgress(view.fmt(acclim.attributes.percent, 0))}
      ${temporaryOn ? t.acclimPaused : nothing}</p>` : nothing}
    ${acclim?.attributes.error ? html`<p class="alert" role="alert">${t.acclimError}</p>
      ${view.command(t.retryAcclim, p.light_acclimatization, 'switch.turn_on', {}, {
        disabled: !acclim.attributes.can_start,
      })}` : nothing}`;

  if (page === 'settings') return html`
    ${view.settingsHead()}
    ${temporaryOn ? temporaryControl(view, layout) : nothing}
    ${p.light_acclimatization && layout.scene_supported ? html`<section class="settings-section">
      ${view.switchControl(t.acclimatization, p.light_acclimatization,
        !acclimOn && !acclim?.attributes.can_start ? t.acclimRequirements : undefined, {
        depends: [p.light_acclim_weeks, p.light_acclim_start], disabled: temporaryOn || (!acclimOn && !acclim?.attributes.can_start),
      })}
      ${acclimOn ? html`<p class="hint">${t.activeAcclim(view.fmt(acclim?.attributes.start_percent), view.fmt(acclim?.attributes.duration_days))}</p>` : nothing}
      ${programStatus}
      <div class="grid2">
        ${view.field(t.acclimWeeks, p.light_acclim_weeks, 'number', { disabled: acclimOn })}
        ${view.field(t.acclimStart, p.light_acclim_start, 'number', { disabled: acclimOn })}
      </div>
    </section>` : nothing}
    ${p.light_temporary_light ? html`<section class="settings-section">
      <div><h3>${t.temporaryActive}</h3><p class="hint">${t.stagedSettings}</p></div>
      <div class="grid2">
        ${view.field(t.temporaryDuration, p.light_temporary_minutes, 'number')}
        ${view.field(t.temporaryBrightness, p.light_temporary_brightness, 'number')}
      </div>
    </section>` : nothing}
    ${fanSettings(view, layout)}`;

  const anyOn = lights.some((id) => view.state(id)?.state === 'on');
  const powerKnown = anyOn || (lights.length > 0 && lights.every((id) => view.state(id)?.state === 'off'));
  const anyAvailable = lights.some((id) => view.available(id));
  // If a combined RGB/RGBW entity is enabled alongside per-channel entities, avoid duplicate sliders.
  const combinedLight = lights.find((id) => {
    const modes = view.state(id)?.attributes.supported_color_modes || [];
    return modes.includes('rgbw') || modes.includes('rgb');
  });
  const sliderLights = combinedLight ? [combinedLight] : lights;
  const showManual = !temporaryOn && autoState !== 'on' && manual;
  const manualLights = showManual && sliderLights.length ? resolveManualLights(view, sliderLights) : undefined;
  const subtitle = temporaryOn ? t.temporaryActive : acclimOn ? t.acclimatization : '';
  const power = view.state(p.estimated_power);
  const previewPower = manual && !temporaryOn && layout.power_profile
    ? manualPreviewPower(view, layout, sliderLights, manualLights)
    : undefined;
  const watts = previewPower ? previewPower.watts : sensorWatts(view, p.estimated_power);
  const budget = previewPower ? previewPower.budget : power?.attributes.max_show_power;

  return html`
    ${view.head(subtitle, anyAvailable,
      powerKnown && manual && !temporaryOn
        ? view.switchButton(t.lamp, anyOn, !anyAvailable, () => view.lampPower(lights, anyOn)) : undefined)}
    ${mode}
    ${power ? powerMeter(view, t.estimatedPower, watts, budget) : nothing}
    ${!temporaryOn && autoState === 'on'
      ? html`<section aria-label=${t.lightSaved}>${storedLight(view, layout)}</section>` : nothing}
    ${temporaryOn || autoState === 'on' ? nothing : manual
      ? renderManualLight(view, layout, sliderLights, anyOn, manualLights)
      : html`<p class="note">${t.lightModeUnknown}</p>`}
    ${lights.map((id) => view.feedback(id))}
    ${notice}
    ${programStatus}
    ${canEditSchedule ? html`<div class="actions"><button data-settings-trigger="schedule"
      @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>` : nothing}
    ${temporaryControl(view, layout)}
    ${p.fan ? fanOverview(view, layout, manual && !temporaryOn) : nothing}`;
}

function scheduleEditor(view: View, layout: LightLayout): TemplateResult {
  const { t } = view;
  const hasCurve = Boolean(layout.parts.auto_mode && layout.curve_channels && Object.keys(layout.curve_channels).length > 0);
  const hasPeriods = layout.scene_supported && !!layout.parts.auto_mode;
  const savedKind = view.state(layout.parts.auto_mode)?.attributes.saved_kind;
  const showCurve = hasCurve && (!hasPeriods || (view.curveTab ?? savedKind === 'curve'));
  const both = hasCurve && hasPeriods;
  const periodsDirty = sceneDraftDirty(view, layout);
  const curveDirty = curveDraftDirty(view, layout);
  return html`
    ${view.settingsHead(view.heading, t.editLightSchedule)}
    ${both ? html`<div class="mode-picker"><div class="chips" role="tablist" aria-label=${t.lightScheduleType}
      @keydown=${(event: KeyboardEvent) => {
        const tabs = (event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('[role="tab"]');
        const index = event.key === 'Home' ? 0 : event.key === 'End' ? 1
          : event.key === 'ArrowLeft' || event.key === 'ArrowRight' ? Number(event.target === tabs[0]) : -1;
        if (index < 0) return;
        event.preventDefault();
        view.chooseCurveTab(index === 1);
        tabs[index].focus();
      }}>
      ${[false, true].map((curve) => {
        const selected = showCurve === curve;
        const id = curve ? 'curve' : 'periods';
        const tabDirty = curve ? curveDirty : periodsDirty;
        return html`<button class="opt ${selected ? 'sel' : ''}" role="tab" id=${`${id}-tab`}
          tabindex=${selected ? 0 : -1} aria-selected=${selected} aria-controls=${`${id}-panel`}
          data-dirty=${tabDirty ? 'true' : nothing}
          aria-description=${tabDirty ? t.lightDraftChanged : nothing}
          @click=${() => view.chooseCurveTab(curve)}>${curve ? t.customLightCurve : t.lightPeriods}${tabDirty ? html`<span class="tab-dot" aria-hidden="true"></span>` : nothing}</button>`;
      })}
    </div></div>` : nothing}
    ${savedKind === 'scene' && view.state(layout.parts.auto_mode)?.attributes.saved_periods?.length
      ? html`<section class="settings-section">
          <h3>${t.lightSaved}</h3>
          ${storedLight(view, layout, true)}
        </section>`
      : storedLight(view, layout, true)}
    ${both ? html`
      <div id="periods-panel" role="tabpanel" aria-labelledby="periods-tab" ?hidden=${showCurve}>
        ${showCurve ? nothing : lightEditor(view, layout)}
      </div>
      <div id="curve-panel" role="tabpanel" aria-labelledby="curve-tab" ?hidden=${!showCurve}>
        ${showCurve ? lightCurveEditor(view, layout) : nothing}
      </div>` : showCurve ? lightCurveEditor(view, layout) : lightEditor(view, layout)}`;
}

function temporaryControl(view: View, layout: LightLayout) {
  const { t } = view;
  const p = layout.parts;
  const id = p.light_temporary_light;
  if (!id) return nothing;
  const session = view.state(id);
  const attrs = session?.attributes;
  if (session?.state !== 'on') {
    if (!attrs?.can_start) {
      const feedback = view.feedback(id);
      return feedback === nothing && attrs?.error ? html`<p class="alert" role="alert">${t.temporaryError}</p>` : feedback;
    }
    const level = view.fmt(view.value(p.light_temporary_brightness), 0);
    const minutes = view.fmt(view.value(p.light_temporary_minutes), 0);
    return view.command(`${t.temporary(minutes)} · ${level}%`, id, 'switch.turn_on', {}, {
      depends: [p.light_temporary_brightness, p.light_temporary_minutes],
    });
  }
  const remaining = attrs?.deadline ? Math.max(0, Math.ceil((Date.parse(attrs.deadline) - Date.now()) / 60_000)) : 0;
  return html`<div>
    ${attrs?.error ? html`<p class="alert" role="alert">${t.temporaryError}</p>`
      : html`<strong>${t.temporaryDeadline(remaining)}${attrs?.brightness != null ? ` · ${attrs.brightness}%` : ''}</strong>`}
    <p class="hint">${attrs?.restore_target?.mode === 'auto' ? t.restoreAuto : t.restoreManual}</p>
  </div>${view.command(attrs?.error ? t.retryTemporary : t.stopTemporary, id, 'switch.turn_off')}`;
}

function fanOverview(view: View, layout: LightLayout, manual: boolean) {
  const { t } = view;
  const p = layout.parts;
  const fanState = view.state(p.fan);
  const rpm = view.value(p.fan_rpm);
  const fanTemp = view.value(p.fan_temperature_celsius);
  const auto = fanState?.attributes.preset_mode === 'Auto';
  const fanBits = [auto ? t.fanModeAuto : fanState?.attributes.preset_mode === 'Manual' ? t.fanModeManual : '',
    !auto && fanState?.attributes.percentage != null ? `${fanState.attributes.percentage}%` : '',
    rpm !== null ? `${view.fmt(rpm, 0)} ${view.unit(p.fan_rpm)}` : '',
    fanTemp !== null ? `${view.fmt(fanTemp)} ${view.unit(p.fan_temperature_celsius)}` : ''].filter(Boolean);
  const status = view.available(p.fan) ? fanBits.join(' · ') : t.unavailable;
  const options = auto ? { confirm: t.fanOffAutoConfirm } : undefined;
  if (!manual) return view.switchControl(t.fan, p.fan, status, options);
  return html`<details class="disclosure device-tools">
    <summary>${t.fan}<span class="hint">${status}</span></summary>
    <div class="stack">
      ${view.switchControl(t.fan, p.fan, undefined, options)}
      ${fanControls(view, layout)}
    </div>
  </details>`;
}

function fanControls(view: View, layout: LightLayout) {
  const { t } = view;
  const id = layout.parts.fan;
  const state = view.state(id);
  const auto = state?.attributes.preset_mode === 'Auto';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  return html`<div class="mode-picker" role="group" aria-label=${t.fan}><div class="chips">
    ${presets.map((preset) => {
      const current = state?.attributes.preset_mode === preset;
      return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
        aria-label=${preset === 'Auto' ? t.fanAuto : t.fanManual}
        ?disabled=${!view.available(id)} @click=${() => {
          if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
        }}>${preset === 'Auto' ? t.fanModeAuto : t.fanModeManual}</button>`;
    })}</div></div>
    ${percentage != null && !auto ? html`<div class="lightrow">
      <label for="fan-speed">${t.speed}</label>
      <input id="fan-speed" aria-label=${t.fanSpeed} type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
        style=${`--level:${percentage}%`} .value=${live(String(percentage))}
        ?disabled=${!view.available(id)}
        @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
        @change=${() => view.commitNumber(id)}>
      <output>${percentage}%</output></div>` : nothing}
    ${layout.min_fan_speed ? html`<p class="hint">${t.fanMinimum(layout.min_fan_speed)}</p>` : nothing}`;
}

function fanSettings(view: View, layout: LightLayout): TemplateResult | typeof nothing {
  const { t } = view;
  const p = layout.parts;
  if (!p.fan) return nothing;
  return html`<section class="settings-section">
    <div><h3>${t.fan}</h3><p class="hint">${t.fanImmediate}</p><p class="hint">${t.fanAutoHint}</p></div>
    ${fanControls(view, layout)}
    ${view.feedback(p.fan)}
    ${p.fan_start_temp || p.fan_stop_temp
      ? renderThresholds(view, p.fan, { low: p.fan_stop_temp, high: p.fan_start_temp }) : nothing}
    ${view.switchControl(t.temperatureProtection, p.temp_protect)}
    ${view.switchControl(t.indicatorLed, p.bluetooth_led)}
  </section>`;
}
