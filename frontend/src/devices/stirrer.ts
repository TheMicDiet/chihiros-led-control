import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import type { StirrerLayout } from '../ha';
import { icon, minutes, type StirPointDraft, type View } from '../ui';

const MAX_STIR_POINTS = 16;

function validPoint(point: StirPointDraft): boolean {
  if (!/^\d{2}:\d{2}$/.test(point.start) || point.minutes.trim() === '') return false;
  const mins = Number(point.minutes);
  return Number.isInteger(mins) && mins >= 1 && mins <= 999;
}

function hasOverlap(points: readonly StirPointDraft[]): boolean {
  const intervals = points
    .filter(validPoint)
    .map((point) => {
      const start = minutes(point.start);
      return [start, start + Number(point.minutes)] as const;
    })
    .sort((a, b) => a[0] - b[0]);
  for (let i = 0; i < intervals.length; i += 1) {
    for (let j = i + 1; j < intervals.length; j += 1) {
      if (intervals[j][0] <= intervals[i][1] || intervals[j][0] - intervals[i][0] < 2) {
        return true;
      }
    }
  }
  return false;
}

function nextFreeStart(points: readonly StirPointDraft[]): string {
  const valid = points.filter(validPoint);
  if (!valid.length) return '08:00';
  for (let candidate = 8 * 60; candidate <= 23 * 60 + 45; candidate += 15) {
    const start = `${String(Math.floor(candidate / 60)).padStart(2, '0')}:${String(candidate % 60).padStart(2, '0')}`;
    if (!hasOverlap([...valid, { start, minutes: '10' }])) return start;
  }
  const latestEnd = Math.max(...valid.map((p) => minutes(p.start) + Number(p.minutes)));
  const fallback = Math.min(23 * 60 + 50, latestEnd + 5);
  return `${String(Math.floor(fallback / 60)).padStart(2, '0')}:${String(fallback % 60).padStart(2, '0')}`;
}

function formatFrequency(view: View, mask: number): string {
  if ((mask & 127) === 127) return view.t.lightDaily;
  return view.t.weekdays
    .filter((_, index) => (mask & (0x40 >> index)) !== 0)
    .map(([label]) => label)
    .join(' ');
}

function draftFromSaved(
  channel: number,
  saved?: { readonly active: boolean; readonly frequency: number; readonly points: readonly { readonly start: string; readonly minutes: number }[] } | null,
) {
  return saved && saved.points.length
    ? {
        channel,
        active: saved.active,
        frequency: saved.frequency || 127,
        points: saved.points.map((point) => ({ start: point.start, minutes: String(point.minutes) })),
      }
    : { channel, active: true, frequency: 127, points: [{ start: '08:00', minutes: '10' }] };
}

function renderScheduleSection(view: View, layout: StirrerLayout): TemplateResult | typeof nothing {
  const { t } = view;
  const channels = layout.channels || [];
  const firstSwitch = channels.find((ch) => ch.entities.switch)?.entities.switch;
  if (!channels.length || !firstSwitch) return nothing;
  const initialChannel = channels[0];
  const initialSaved = view.state(initialChannel.entities.switch)?.attributes.saved_stir_schedule;
  const draft = view.stirScheduleDraft ?? draftFromSaved(initialChannel.channel, initialSaved);
  const selectedChannel = channels.find((ch) => ch.channel === draft.channel) ?? channels[0];
  const saved = view.state(selectedChannel.entities.switch)?.attributes.saved_stir_schedule;
  const saving = view.actionState('stir_schedule') === 'pending';
  const allValid = draft.points.length > 0 && draft.points.every(validPoint);
  const overlap = hasOverlap(draft.points);
  const canSave = !saving && view.available(selectedChannel.entities.switch ?? firstSwitch) && allValid && !overlap && draft.frequency > 0;
  const updateDraft = (patch: Partial<typeof draft>) => view.setStirScheduleDraft({ ...draft, ...patch });
  const updatePoint = (index: number, patch: Partial<StirPointDraft>) => {
    updateDraft({
      points: draft.points.map((point, i) => (i === index ? { ...point, ...patch } : point)),
    });
  };
  const isDirty = (): boolean => {
    const base = draftFromSaved(selectedChannel.channel, saved);
    return draft.active !== base.active
      || draft.frequency !== base.frequency
      || JSON.stringify(draft.points) !== JSON.stringify(base.points);
  };
  const selectChannel = (channel: number, selectEl?: HTMLSelectElement) => {
    if (channel === selectedChannel.channel) return;
    const apply = () => {
      const ch = channels.find((item) => item.channel === channel);
      const chSaved = view.state(ch?.entities.switch)?.attributes.saved_stir_schedule;
      view.setStirScheduleDraft(draftFromSaved(channel, chSaved));
    };
    if (!isDirty()) {
      apply();
      return;
    }
    void view.confirm(t.stirScheduleDiscard, t.stirDiscard, true).then((ok) => {
      if (ok) apply();
      else if (selectEl) selectEl.value = String(selectedChannel.channel);
    });
  };
  const sendSchedule = () => {
    if (!canSave) return;
    view.run(
      selectedChannel.entities.switch ?? firstSwitch,
      'chihiros.set_stir_schedule',
      {
        channel: selectedChannel.channel,
        active: draft.active,
        frequency: draft.frequency,
        points: draft.points.map((point) => ({ start: point.start, minutes: Number(point.minutes) })),
      },
      { success: t.stirScheduleSaved, schedule: true, feedbackKey: 'stir_schedule', onSuccess: () => view.setStirScheduleDraft(undefined) },
    );
  };
  const savedText = saved && saved.points.length
    ? [
        saved.active ? formatFrequency(view, saved.frequency) : t.stirSchedulePaused,
        ...saved.points.map((point) => `${point.start} · ${point.minutes} min`),
      ].join(' · ')
    : null;
  return html`<section class="settings-section">
    <div><h3>${t.stirSchedule}</h3><p class="hint">${t.stirScheduleHint}</p></div>
    ${savedText ? html`<p class="hint">${savedText}</p>` : nothing}
    <label>${t.stirScheduleChannel}
      <select .value=${live(String(selectedChannel.channel))}
        @change=${(event: Event) => {
          const el = event.currentTarget as HTMLSelectElement;
          selectChannel(Number(el.value), el);
        }}>
        ${channels.map((ch) => html`<option value=${ch.channel}>${t.channel(ch.channel)}</option>`)}
      </select>
    </label>
    <div class="switchrow">
      <div class="grow"><strong>${t.stirScheduleActive}</strong></div>
      ${view.switchButton(t.stirScheduleActive, draft.active, !view.available(selectedChannel.entities.switch ?? firstSwitch),
        () => updateDraft({ active: !draft.active }))}
    </div>
    <fieldset>
      <legend>${t.days}</legend>
      <div class="weekdays">${t.weekdays.map(([label, name], index) => {
        const bit = 0x40 >> index;
        const pressed = (draft.frequency & bit) !== 0;
        const last = draft.frequency === bit;
        return html`<button type="button" aria-label=${name}
          aria-pressed=${pressed} aria-disabled=${last}
          @click=${() => { if (!last) updateDraft({ frequency: draft.frequency ^ bit }); }}>${label}</button>`;
      })}</div>
      ${(draft.frequency & (draft.frequency - 1)) === 0 ? html`<p class="hint">${t.atLeastOneDay}</p>` : nothing}
    </fieldset>
    ${draft.points.map((point, index) => {
      const startOk = /^\d{2}:\d{2}$/.test(point.start);
      const mins = Number(point.minutes);
      const minsOk = point.minutes.trim() !== '' && Number.isInteger(mins) && mins >= 1 && mins <= 999;
      return html`<div class="grid2">
        <label>${t.stirScheduleStart}
          <input type="time" .value=${live(point.start)} aria-invalid=${startOk ? 'false' : 'true'}
            @input=${(event: Event) => updatePoint(index, { start: (event.currentTarget as HTMLInputElement).value })}>
        </label>
        <div class="row" style="align-items:end">
          <label class="grow">${t.stirScheduleMinutes}
            <input type="number" min="1" max="999" step="1" .value=${live(point.minutes)}
              aria-invalid=${minsOk ? 'false' : 'true'}
              @input=${(event: Event) => updatePoint(index, { minutes: (event.currentTarget as HTMLInputElement).value })}>
          </label>
          ${draft.points.length > 1 ? html`<button class="icon" aria-label=${t.stirScheduleRemove(index + 1)}
            @click=${() => updateDraft({ points: draft.points.filter((_, i) => i !== index) })}>${icon('minus')}</button>` : nothing}
        </div>
      </div>`;
    })}
    ${!allValid ? html`<p class="field-error" role="alert">${t.fixFields}</p>` : nothing}
    ${overlap ? html`<p class="field-error" role="alert">${t.stirScheduleOverlap}</p>` : nothing}
    ${draft.points.length < MAX_STIR_POINTS ? html`<div class="actions">
      <button @click=${() => updateDraft({ points: [...draft.points, { start: nextFreeStart(draft.points), minutes: '10' }] })}>${t.stirScheduleAdd}</button>
    </div>` : nothing}
    <div class="actions">
      <button class="primary" ?disabled=${!canSave} @click=${sendSchedule}>${saving ? t.saving : t.stirScheduleSave}</button>
    </div>
    ${view.feedback('stir_schedule')}
  </section>`;
}

function masterSection(view: View, layout: StirrerLayout, linked: boolean, master: string | null | undefined, masterName: string | undefined) {
  const { t } = view;
  const pumps = layout.available_pumps ?? [];
  const feedback = 'stir_master';
  const disabled = view.actionState(feedback) === 'pending'
    || !layout.channels.some((ch) => view.available(ch.entities.switch));
  const link = (event: SubmitEvent) => {
    event.preventDefault();
    const select = (event.currentTarget as HTMLFormElement).elements.namedItem('master_address') as HTMLSelectElement;
    if (!disabled && select.value) {
      view.runDevice(feedback, 'chihiros.set_stirrer_master', { master_address: select.value }, {
        success: t.stirMasterLinked,
      });
    }
  };
  return html`<section class="settings-section">
    <h3>${t.stirMasterPump}</h3>
    ${linked ? html`<p class="hint">${master ? html`${t.master(masterName ?? master)} · ` : nothing}${t.stirScheduleFromPump}</p>
      <div class="actions">
        <button ?disabled=${disabled} @click=${() => view.runDevice(feedback, 'chihiros.mirror_stirrer', {}, {
          success: t.stirMirrorDone,
        })}>${t.stirMirrorFromPump}</button>
        <button ?disabled=${disabled} @click=${() => view.runDevice(feedback, 'chihiros.set_stirrer_master', {}, {
          confirm: t.stirMasterUnlinkConfirm, confirmLabel: t.stirMasterUnlink, success: t.stirMasterUnlinked,
        })}>${t.stirMasterUnlink}</button>
      </div>` : pumps.length ? html`<p class="hint">${t.linkPump}</p>
      <form class="stack" @submit=${link}>
        <label>${t.stirMasterPump}
          <select name="master_address" required ?disabled=${disabled}>
            <option value="">${t.stirChoosePump}</option>
            ${pumps.map(({ address, name }) => html`<option value=${address}>${name} (${address})</option>`)}
          </select>
        </label>
        <div class="actions"><button type="submit" class="primary" ?disabled=${disabled}>${t.stirMasterLink}</button></div>
      </form>` : html`<p class="hint">${t.stirNoPumps}</p>`}
    ${view.feedback(feedback)}
  </section>`;
}

export function renderStirrer(view: View, layout: StirrerLayout, settings: boolean): TemplateResult {
  const { t } = view;
  const channels = layout.channels || [];
  let master = layout.master;
  for (const { entities } of channels) {
    const liveMaster = view.state(entities.switch)?.attributes.stirrer_master;
    if (liveMaster === undefined) continue;
    master = liveMaster;
    break;
  }
  const linked = master === undefined ? !!layout.linked : !!master;
  const masterName = master ? layout.available_pumps?.find((pump) => pump.address === master)?.name : undefined;
  if (settings) {
    const preRunChannels = linked ? channels.filter((ch) => view.state(ch.entities.pre_run)) : [];
    return html`${view.settingsHead()}
      ${masterSection(view, layout, linked, master, masterName)}
      ${linked ? html`<section class="settings-section">
        <h3>${t.beforeDose}</h3>
        <p class="hint">${t.preRunHint}</p>
        ${preRunChannels.length ? html`<p class="hint">${t.immediateHint}</p>
          <div class="grid2">${repeat(preRunChannels, (ch) => ch.channel, (ch) => {
            const context = t.channel(ch.channel);
            return view.field(`${context} · ${t.preRun}`, ch.entities.pre_run, 'number', { context });
          })}</div>` : nothing}
        ${channels.some((ch) => !view.state(ch.entities.pre_run))
          ? html`<p class="hint">${t.enablePreRun}</p>` : nothing}
      </section>` : renderScheduleSection(view, layout)}`;
  }
  const states = channels.map((ch) => view.state(ch.entities.switch)?.state);
  const known = states.every((state) => state === 'on' || state === 'off');
  const subtitle = known && channels.length
    ? t.commandCount(states.filter((state) => state === 'on').length, channels.length)
    : t.stirChannels(channels.length);
  return html`${view.head(subtitle, channels.some((ch) => view.available(ch.entities.switch)))}
    ${linked ? html`<p class="hint">${master ? html`${t.master(masterName ?? master)} · ` : nothing}${t.stirScheduleFromPump}</p>` : nothing}
    <p class="hint">${t.commanded}</p>
    ${repeat(channels, (ch) => ch.channel, (ch) => {
      const id = ch.entities.speed;
      const speedObj = view.state(id);
      const speed = view.numberValue(id);
      const switchObj = view.state(ch.entities.switch);
      const state = switchObj?.state;
      const saved = linked ? undefined : switchObj?.attributes.saved_stir_schedule;
      const parts = [
        state === 'on' || state === 'off' ? t.lastCommand(state === 'on') : '',
        saved && saved.points.length
          ? (saved.active ? t.stirScheduleCount(saved.points.length) : t.stirSchedulePaused)
          : '',
      ].filter(Boolean);
      const status = parts.join(' · ');
      const label = state === 'off' ? t.setSpeed : t.speed;
      const min = speedObj?.attributes.min ?? 0;
      const max = speedObj?.attributes.max ?? 20;
      const todayBit = 0x40 >> view.weekdayIndex;
      const yesterdayBit = 0x40 >> ((view.weekdayIndex + 6) % 7);
      const timelineSegments = saved?.active && saved.points.length
        ? saved.points.flatMap((point) => {
            const mask = saved.frequency || 127;
            const start = minutes(point.start);
            const end = (start + point.minutes) % 1440;
            const title = `${point.start} · ${point.minutes} min`;
            if (start + point.minutes <= 1440) {
              return (mask & todayBit) !== 0 ? [{ start, end: start + point.minutes, title }] : [];
            }
            const parts: { start: number; end: number; title: string }[] = [];
            if ((mask & yesterdayBit) !== 0 && end > 0) parts.push({ start: 0, end, title });
            if ((mask & todayBit) !== 0 && start < 1440) parts.push({ start, end: 1440, title });
            return parts;
          })
        : [];
      return html`${view.switchControl(t.channel(ch.channel), ch.entities.switch, status)}
        <div class=${state === 'off' ? 'lightrow muted' : 'lightrow'}>
          <label for=${`${id}-speed`}>${label}</label>
          ${speedObj && speed !== null ? html`<input id=${`${id}-speed`} type="range"
            min=${min} max=${max} style=${`--level:${max > min ? 100 * (speed - min) / (max - min) : 0}%`}
            step=${speedObj.attributes.step ?? 1} .value=${live(String(speed))}
            ?disabled=${!view.available(id) || !view.available(ch.entities.switch)}
            aria-label=${`${t.channel(ch.channel)} ${label}`}
            @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
            @change=${() => view.commitNumber(id)}>` : html`<span></span>`}
          <output>${speed === null ? '—' : view.fmt(speed, 0)}</output>
        </div>
        ${timelineSegments.length ? view.timeline(timelineSegments, '#7c3aed') : nothing}
        ${view.feedback(id)}`;
    })}`;
}
