import { html, nothing, type TemplateResult } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { live } from 'lit/directives/live.js';
import type { EntityId, LightLayout } from '../ha';
import type { View } from '../ui';
import { lightCurveEditor } from './light-curve';
import { lightEditor, sceneDraftDirty, storedLight } from './light-schedule';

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
  const periodsDirty = sceneDraftDirty(view);
  const curveDirty = view.lightCurveDraft !== undefined;
  const dualSchedule = hasCurve && !!layout.scene_supported;
  const noticeText = periodsDirty && !curveDirty && dualSchedule
    ? t.lightDraftChangedIn(t.lightPeriods)
    : curveDirty && !periodsDirty && dualSchedule
      ? t.lightDraftChangedIn(t.customLightCurve)
      : periodsDirty || curveDirty ? t.lightDraftChanged : undefined;
  const notice = noticeText ? html`<p class="warn">${noticeText}</p>` : nothing;
  const mode = !p.auto_mode || temporaryOn ? nothing : html`
    <div class="mode-picker" role="group" aria-label=${t.lightMode}><div class="chips">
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
    ${acclim?.attributes.error ? html`<p class="warn" role="alert">${t.acclimError}</p>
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
    ${canEditSchedule ? html`<section class="settings-section">
      <div><h3>${t.lampAuto}</h3></div>
      ${notice}
      <div class="actions"><button data-settings-trigger="schedule"
        @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>
    </section>` : nothing}
    ${p.lower_power_mode ? view.switchControl(t.lowerPowerMode, p.lower_power_mode) : nothing}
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
  const subtitle = temporaryOn ? t.temporaryActive : acclimOn ? t.acclimatization
    : manual && powerKnown ? (anyOn ? t.lampOn : t.lampOff) : '';
  const power = view.state(p.estimated_power);
  const watts = view.value(p.estimated_power);
  const budget = power?.attributes.max_show_power;
  const fan = p.fan;
  const fanState = view.state(fan);
  const rpm = view.value(p.fan_rpm);
  const fanTemp = view.value(p.fan_temperature_celsius);
  const fanBits = [fanState?.attributes.preset_mode === 'Auto' ? t.fanAuto : fanState?.attributes.preset_mode === 'Manual' ? t.fanManual : '',
    fanState?.attributes.preset_mode !== 'Auto' && fanState?.attributes.percentage != null ? `${fanState.attributes.percentage}%` : '',
    rpm !== null ? `${view.fmt(rpm, 0)} ${view.unit(p.fan_rpm)}` : '',
    fanTemp !== null ? `${view.fmt(fanTemp)} ${view.unit(p.fan_temperature_celsius)}` : ''].filter(Boolean);

  const showOverviewSchedule = canEditSchedule && !temporaryOn
    && (!p.auto_mode || autoState !== 'off' || periodsDirty || curveDirty);

  return html`
    ${view.head(subtitle, anyAvailable, powerKnown && manual && !temporaryOn
      ? view.switchButton(t.lamp, anyOn, !anyAvailable, () => view.lampPower(lights, anyOn)) : undefined)}
    ${mode}
    ${power ? html`<div class="big"><span>${t.estimatedPower}</span>
      <strong>${watts === null ? '—' : view.fmt(watts, 0)}${budget ? ` / ${view.fmt(budget, 0)}` : ''} W</strong>
    </div>` : nothing}
    ${temporaryOn ? nothing : manual
      ? repeat(sliderLights, (id) => id, (id) => lightSliders(view, layout, id, anyOn))
      : autoState === 'on' ? storedLight(view, layout)
      : html`<p class="note">${t.lightModeUnknown}</p>`}
    ${lights.map((id) => view.feedback(id))}
    ${!temporaryOn ? notice : nothing}
    ${programStatus}
    ${showOverviewSchedule ? html`<div class="actions"><button data-settings-trigger="schedule"
      @click=${() => view.open(undefined, 'schedule')}>${t.editLightSchedule}</button></div>` : nothing}
    ${temporaryControl(view, layout)}
    ${fan ? view.switchControl(t.fan, fan, fanBits.join(' · '), fanState?.attributes.preset_mode === 'Auto' ? { confirm: t.fanOffAutoConfirm } : undefined) : nothing}`;
}

function scheduleEditor(view: View, layout: LightLayout): TemplateResult {
  const { t } = view;
  const hasCurve = Boolean(layout.parts.auto_mode && layout.curve_channels && Object.keys(layout.curve_channels).length > 0);
  const hasPeriods = layout.scene_supported && !!layout.parts.auto_mode;
  const savedKind = view.state(layout.parts.auto_mode)?.attributes.saved_kind;
  const showCurve = hasCurve && (!hasPeriods || (view.curveTab ?? savedKind === 'curve'));
  const both = hasCurve && hasPeriods;
  const periodsDirty = sceneDraftDirty(view);
  const curveDirty = view.lightCurveDraft !== undefined;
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
    ${storedLight(view, layout, true)}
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
      return feedback === nothing && attrs?.error ? html`<p class="warn" role="alert">${t.temporaryError}</p>` : feedback;
    }
    const level = view.fmt(view.value(p.light_temporary_brightness), 0);
    const minutes = view.fmt(view.value(p.light_temporary_minutes), 0);
    return view.command(`${t.temporary(minutes)} · ${level}%`, id, 'switch.turn_on', {}, {
      depends: [p.light_temporary_brightness, p.light_temporary_minutes],
    });
  }
  const remaining = attrs?.deadline ? Math.max(0, Math.ceil((Date.parse(attrs.deadline) - Date.now()) / 60_000)) : 0;
  return html`<div>
    ${attrs?.error ? html`<p class="warn" role="alert">${t.temporaryError}</p>`
      : html`<strong>${t.temporaryDeadline(remaining)}${attrs?.brightness != null ? ` · ${attrs.brightness}%` : ''}</strong>`}
    <p class="hint">${attrs?.restore_target?.mode === 'auto' ? t.restoreAuto : t.restoreManual}</p>
  </div>${view.command(attrs?.error ? t.retryTemporary : t.stopTemporary, id, 'switch.turn_off')}`;
}

function fanSettings(view: View, layout: LightLayout): TemplateResult | typeof nothing {
  const t = view.t;
  const p = layout.parts;
  const id = p.fan;
  if (!id) return nothing;
  const state = view.state(id);
  const auto = state?.attributes.preset_mode === 'Auto';
  const percentage = view.numberValue(id);
  const presets = state?.attributes.preset_modes ?? [];
  const unitLabel = (label: string, entity: EntityId): string => {
    const unit = view.unit(entity);
    return unit ? `${label} (${unit})` : label;
  };
  return html`<section class="settings-section">
    <div><h3>${t.fan}</h3><p class="hint">${t.fanImmediate}</p><p class="hint">${t.fanAutoHint}</p></div>
    <div class="chips">${presets.map((preset) => {
      const current = state?.attributes.preset_mode === preset;
      return html`<button class="opt ${current ? 'sel' : ''}" aria-pressed=${current}
        ?disabled=${!view.available(id)} @click=${() => {
          if (!current) view.run(id, 'fan.set_preset_mode', { preset_mode: preset });
        }}>${preset === 'Auto' ? t.fanAuto : t.fanManual}</button>`;
    })}</div>
    ${percentage != null && !auto ? html`<div class="lightrow">
      <label for="fan-speed">${t.fanSpeed}</label>
      <input id="fan-speed" type="range" min="0" max="100" step=${state?.attributes.percentage_step ?? 1}
        style=${`--level:${percentage}%`} .value=${live(String(percentage))}
        ?disabled=${!view.available(id)}
        @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
        @change=${() => view.commitNumber(id)}>
      <output>${percentage}%</output></div>` : nothing}
    ${view.feedback(id)}
    ${layout.min_fan_speed ? html`<p class="hint">${t.fanMinimum(layout.min_fan_speed)}</p>` : nothing}
    <div class="grid2">
      ${p.fan_start_temp ? view.field(unitLabel(t.fanStart, p.fan_start_temp), p.fan_start_temp, 'number') : nothing}
      ${p.fan_stop_temp ? view.field(unitLabel(t.fanStop, p.fan_stop_temp), p.fan_stop_temp, 'number') : nothing}
    </div>
    ${view.switchControl(t.temperatureProtection, p.temp_protect)}
    ${view.switchControl(t.indicatorLed, p.bluetooth_led)}
  </section>`;
}

function lightSliders(view: View, layout: LightLayout, id: string, enabled: boolean): TemplateResult | typeof nothing {
  const state = view.state(id);
  if (!state) return nothing;
  const modes = state.attributes.supported_color_modes || [];
  const on = state.state === 'on';
  const pending = view.lightValues(id);
  const white = modes.includes('rgbw');
  const rgb = white || modes.includes('rgb');
  const components = white ? state.attributes.rgbw_color : state.attributes.rgb_color;
  const brightness = state.attributes.brightness;
  const labels = rgb
    ? (white ? ['R', 'G', 'B', 'W'] as const : ['R', 'G', 'B'] as const).map((color) => view.t.colors[color])
    : [state.attributes.friendly_name?.replace(layout.name ?? '', '').trim() || id];
  const names = layout.scene_channels;
  const raw = state.attributes.raw_levels;
  const limits = view.state(layout.parts.estimated_power)?.attributes.available_levels;
  const maximum = (index: number) => limits?.[names[index]] ?? layout.channel_maxima?.[names[index]] ?? 100;
  const pcts = pending ?? (raw ? names.map((name) => raw[name])
    : on && brightness != null && (!rgb || (components && components.length >= labels.length))
    ? rgb
      ? components!.slice(0, labels.length).map((component) => Math.round(component / 255 * brightness / 255 * 100))
      : [Math.round(brightness / 255 * 100)]
    : state.state === 'off' ? labels.map(() => 0) : undefined);
  const tones = ['#d94b49', '#219462', '#4285dc', '#8893a1'];
  const channel = !rgb && layout.lights.length > 1 ? state.attributes.color : undefined;
  return html`${labels.map((label, index) => html`<div class="lightrow" data-channel=${channel ?? nothing}>
    <label for=${`${id}-${index}`}>${label}</label>
    ${pcts && pcts[index] != null ? html`<input id=${`${id}-${index}`} type="range" min="0" max=${maximum(index)}
      style=${`--level:${100 * pcts[index] / Math.max(1, maximum(index))}%;${rgb ? `--tone:${tones[index]}` : ''}`}
      .value=${live(String(pcts[index]))} ?disabled=${!enabled || !view.available(id) || !maximum(index)}
      aria-label=${`${view.heading} · ${view.t.brightness(label)}`}
      @input=${(event: Event) => view.previewLight(id, pcts, index, Number((event.currentTarget as HTMLInputElement).value))}
      @change=${() => view.commitLight(id)}>` : html`<span></span>`}
    <output>${pcts?.[index] != null ? `${pcts[index]}%` : '—'}</output>
  </div>`)}`;
}
