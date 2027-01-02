import { html, nothing, type TemplateResult } from 'lit';
import { live } from 'lit/directives/live.js';
import { repeat } from 'lit/directives/repeat.js';
import type { EntityState, StirrerLayout } from '../ha';
import { icon, isAdmin, minutes, num, type StirPointDraft, type View } from '../ui';
import { clock, daySegments, weekdayGrid } from './shared';

const MAX_STIR_POINTS = 16;
const MAX_STIR_SECONDS = 999;

function validPoint(point: StirPointDraft, preSeconds = 0): boolean {
  if (!/^\d{2}:\d{2}$/.test(point.start) || point.seconds.trim() === '') return false;
  const secs = Number(point.seconds);
  return Number.isInteger(secs) && secs >= 1 && secs <= MAX_STIR_SECONDS && secs + preSeconds <= MAX_STIR_SECONDS;
}

function hasOverlap(points: readonly StirPointDraft[], preSeconds = 0): boolean {
  const intervals = points
    .filter((point) => validPoint(point, preSeconds))
    .map((point) => {
      const start = minutes(point.start);
      const effStart = preSeconds > 0 ? start - 1 : start;
      const end = start + Math.ceil(Number(point.seconds) / 60) + 1;
      return [effStart, end] as const;
    })
    .sort((a, b) => a[0] - b[0]);
  for (let i = 1; i < intervals.length; i += 1) {
    if (intervals[i][0] <= intervals[i - 1][1]) {
      return true;
    }
  }
  return false;
}

function nextFreeStart(points: readonly StirPointDraft[], preSeconds = 0): string {
  const valid = points.filter((point) => validPoint(point, preSeconds));
  if (!valid.length) return '08:00';
  for (let candidate = 8 * 60; candidate <= 23 * 60 + 45; candidate += 15) {
    const start = clock(candidate);
    if (!hasOverlap([...valid, { start, seconds: '60' }], preSeconds)) return start;
  }
  const latestEnd = Math.max(...valid.map((p) => minutes(p.start) + Math.ceil(Number(p.seconds) / 60) + 1));
  const fallback = Math.min(23 * 60 + 50, latestEnd + 2);
  return clock(fallback);
}

function formatFrequency(view: View, mask: number): string {
  if ((mask & 127) === 127) return view.t.lightDaily;
  return view.t.weekdays
    .filter((_, index) => (mask & (0x40 >> index)) !== 0)
    .map(([label]) => label)
    .join(' ');
}

type SavedTimers = NonNullable<EntityState['attributes']['saved_stir_schedule']>;

function nextRun(view: View, saved: SavedTimers) {
  const { weekdayIndex, minuteOfDay } = view;
  // Include next week if today's last timer has passed and no other day is enabled.
  for (let offset = 0; offset <= 7; offset++) {
    const day = (weekdayIndex + offset) % 7;
    if (!((saved.frequency || 127) & (0x40 >> day))) continue;
    let next: SavedTimers['points'][number] | undefined;
    for (const point of saved.points) {
      if (!offset && minutes(point.start) <= minuteOfDay) continue;
      if (!next || point.start < next.start) next = point;
    }
    if (next) return view.t.stirNext(view.t.weekdays[day][1], next.start, view.t.durationSeconds(next.seconds));
  }
}

function draftFromSaved(channel: number, saved?: SavedTimers | null) {
  return saved && saved.points.length
    ? {
        channel,
        active: saved.active,
        frequency: saved.frequency || 127,
        points: saved.points.map((point) => ({ start: point.start, seconds: String(point.seconds) })),
      }
    : { channel, active: true, frequency: 127, points: [{ start: '08:00', seconds: '60' }] };
}

function scheduleDirty(view: View, layout: StirrerLayout): boolean {
  const draft = view.stirScheduleDraft;
  if (!draft) return false;
  const channel = layout.channels.find((ch) => ch.channel === draft.channel);
  const base = draftFromSaved(draft.channel, view.state(channel?.entities.switch ?? channel?.entities.speed)?.attributes.saved_stir_schedule);
  return draft.active !== base.active || draft.frequency !== base.frequency
    || draft.points.length !== base.points.length
    || draft.points.some((point, index) => point.start !== base.points[index].start || point.seconds !== base.points[index].seconds);
}

function changeTimerChannel(view: View, layout: StirrerLayout, channel: number, done?: () => void, select?: HTMLSelectElement) {
  const selected = view.stirScheduleChannel ?? layout.channels[0].channel;
  if (channel === selected) {
    done?.();
    return;
  }
  const apply = () => {
    const ch = layout.channels.find((item) => item.channel === channel);
    const saved = view.state(ch?.entities.switch ?? ch?.entities.speed)?.attributes.saved_stir_schedule;
    view.setStirScheduleDraft(draftFromSaved(channel, saved));
    done?.();
  };
  if (!scheduleDirty(view, layout)) {
    apply();
    return;
  }
  void view.confirm(view.t.stirScheduleDiscard, view.t.discardDraft, true).then((ok) => {
    if (ok) apply();
    else if (select) select.value = String(selected);
  });
}

function renderScheduleSection(view: View, layout: StirrerLayout): TemplateResult | typeof nothing {
  const { t } = view;
  const channels = layout.channels || [];
  if (!channels.length) return nothing;
  const initialChannel = channels.find((ch) => ch.channel === view.stirScheduleChannel) ?? channels[0];
  const initialSaved = view.state(initialChannel.entities.switch ?? initialChannel.entities.speed)?.attributes.saved_stir_schedule;
  const draft = view.stirScheduleDraft ?? draftFromSaved(initialChannel.channel, initialSaved);
  const selectedChannel = channels.find((ch) => ch.channel === draft.channel) ?? channels[0];
  const scheduleId = selectedChannel.entities.switch ?? selectedChannel.entities.speed;
  const saved = view.state(scheduleId)?.attributes.saved_stir_schedule;
  const preSeconds = Math.max(0, Math.round(view.numberValue(selectedChannel.entities.pre_run) ?? 0));
  const saving = view.actionState('stir_schedule') === 'pending' || view.actionState('stir_reset') === 'pending';
  const allValid = draft.points.length > 0 && draft.points.every((point) => validPoint(point, preSeconds));
  const overlap = hasOverlap(draft.points, preSeconds);
  const canSave = !saving && view.available(scheduleId) && allValid && !overlap && draft.frequency > 0;
  const updateDraft = (patch: Partial<typeof draft>) => view.setStirScheduleDraft({ ...draft, ...patch });
  const updatePoint = (index: number, patch: Partial<StirPointDraft>) => {
    updateDraft({
      points: draft.points.map((point, i) => (i === index ? { ...point, ...patch } : point)),
    });
  };
  const dirty = scheduleDirty(view, layout);
  const sendSchedule = () => {
    if (!canSave) return;
    view.run(
      scheduleId,
      'chihiros.set_stir_schedule',
      {
        channel: selectedChannel.channel,
        active: draft.active,
        frequency: draft.frequency,
        points: draft.points.map((point) => ({ start: point.start, seconds: Number(point.seconds) })),
      },
      { success: t.stirScheduleSaved, schedule: true, feedbackKey: 'stir_schedule', onSuccess: () => {
        if (view.stirScheduleDraft === draft) view.setStirScheduleDraft(undefined);
      } },
    );
  };
  const savedText = saved && saved.points.length
    ? [
        saved.active ? formatFrequency(view, saved.frequency) : t.stirSchedulePaused,
        ...saved.points.map((point) => `${point.start} · ${t.durationSeconds(point.seconds)}`),
      ].join(' · ')
    : null;
  const maxDuration = MAX_STIR_SECONDS - preSeconds;
  const exceedsLimit = maxDuration < 1 || draft.points.some((point) => {
    const s = Number(point.seconds);
    return point.seconds.trim() !== '' && Number.isInteger(s) && s >= 1 && s + preSeconds > MAX_STIR_SECONDS;
  });
  return html`<section class="settings-section">
    <p class="hint">${t.scheduleHint}</p>
    <label>${t.stirScheduleChannel}
      <select aria-label=${t.stirScheduleChannel} .value=${live(String(selectedChannel.channel))} ?disabled=${saving}
        @change=${(event: Event) => {
          const el = event.currentTarget as HTMLSelectElement;
          changeTimerChannel(view, layout, Number(el.value), undefined, el);
        }}>
        ${channels.map((ch) => {
          const custom = view.value(ch.entities.name)?.trim();
          const label = custom ? `${t.channel(ch.channel)} · ${custom}` : t.channel(ch.channel);
          return html`<option value=${ch.channel}>${label}</option>`;
        })}
      </select>
    </label>
    ${savedText ? html`<p class="hint">${savedText}</p>` : nothing}
    ${saved?.active && saved.points.length ? html`<p class="next-event">${nextRun(view, saved)}</p>` : nothing}
    <div class="switchrow">
      <div class="grow"><strong>${t.stirScheduleActive}</strong></div>
      ${view.switchButton(t.stirScheduleActive, draft.active, !view.available(scheduleId),
        () => updateDraft({ active: !draft.active }))}
    </div>
    <fieldset>
      <legend>${t.days}</legend>
      ${weekdayGrid(view, draft.frequency, (frequency) => updateDraft({ frequency }))}
    </fieldset>
    ${draft.points.map((point, index) => {
      const startOk = /^\d{2}:\d{2}$/.test(point.start);
      const secs = Number(point.seconds);
      const secsOk = point.seconds.trim() !== '' && Number.isInteger(secs) && secs >= 1 && secs <= MAX_STIR_SECONDS
        && secs + preSeconds <= MAX_STIR_SECONDS;
      return html`<div class="period-head">
        <strong>${t.timerNumber(index + 1)}</strong>
        <button type="button" class="icon" aria-label=${`${t.duplicateTimer} · ${index + 1}`}
          title=${t.duplicateTimer} ?disabled=${saving || draft.points.length >= MAX_STIR_POINTS}
          @click=${() => updateDraft({ points: [...draft.points, { ...point }] })}>${icon('copy')}</button>
        ${draft.points.length > 1 ? html`<button class="icon" aria-label=${t.stirScheduleRemove(index + 1)}
          @click=${() => updateDraft({ points: draft.points.filter((_, i) => i !== index) })}>${icon('minus')}</button>` : nothing}
      </div>
      <div class="grid2">
        <label>${t.stirScheduleStart}
          <input type="time" .value=${live(point.start)} aria-invalid=${startOk ? 'false' : 'true'}
            @input=${(event: Event) => updatePoint(index, { start: (event.currentTarget as HTMLInputElement).value })}>
        </label>
        <label>${t.stirScheduleSeconds}
          <input type="number" min="1" max=${Math.max(1, MAX_STIR_SECONDS - preSeconds)} step="1"
            .value=${live(point.seconds)} aria-invalid=${secsOk ? 'false' : 'true'}
            @input=${(event: Event) => updatePoint(index, { seconds: (event.currentTarget as HTMLInputElement).value })}>
        </label>
      </div>`;
    })}
    ${!allValid && !exceedsLimit ? html`<p class="field-error" role="alert">${t.fixFields}</p>` : nothing}
    ${overlap || exceedsLimit ? html`<p class="field-error" role="alert">${t.stirScheduleOverlap}</p>` : nothing}
    ${draft.points.length < MAX_STIR_POINTS ? html`<div class="actions">
      <button @click=${() => updateDraft({ points: [...draft.points, { start: nextFreeStart(draft.points, preSeconds), seconds: '60' }] })}>${t.stirScheduleAdd}</button>
    </div>` : nothing}
    ${view.command(t.resetChannel, scheduleId, 'chihiros.reset_stir_channel',
      { channel: selectedChannel.channel }, {
        confirm: t.stirResetChannelConfirm(selectedChannel.channel),
        confirmLabel: t.resetChannel,
        destructive: true,
        disabled: saving,
        success: t.resetChannelDone,
        feedbackKey: 'stir_reset',
        onSuccess: () => {
          if (view.stirScheduleDraft === draft) view.setStirScheduleDraft(undefined);
        },
      })}
    <footer class="draft-actions">
      <p class="hint" role="status">${dirty ? t.draftPending : t.draftClean}</p>
      <div class="actions">
        <button ?disabled=${!dirty || saving} @click=${() => view.setStirScheduleDraft(undefined)}>${t.discardDraft}</button>
        <button class="primary" ?disabled=${!canSave} @click=${sendSchedule}>${saving ? t.saving : t.saveSchedule}</button>
      </div>
      ${view.feedback('stir_schedule')}
    </footer>
  </section>`;
}

function masterSection(view: View, layout: StirrerLayout, linked: boolean, master: string | null | undefined, masterName: string | undefined) {
  const { t } = view;
  const pumps = layout.available_pumps ?? [];
  const feedback = 'stir_master';
  const admin = isAdmin(view);
  const disabled = view.actionState(feedback) === 'pending'
    || !layout.channels.some((ch) => view.available(ch.entities.switch ?? ch.entities.speed));
  const adminDisabled = disabled || !admin;
  const link = (event: SubmitEvent) => {
    event.preventDefault();
    const select = (event.currentTarget as HTMLFormElement).elements.namedItem('master_address') as HTMLSelectElement;
    if (!adminDisabled && select.value) {
      view.runDevice(feedback, 'chihiros.set_stirrer_master', { master_address: select.value }, {
        success: t.stirMasterLinked,
      });
    }
  };
  if (linked) return html`<section class="settings-section">
    <h3>${t.stirMasterPump}</h3>
    <p class="hint">${master ? html`${t.master(masterName ?? master)} · ` : nothing}${t.stirScheduleFromPump}</p>
    ${admin ? nothing : html`<p class="hint">${t.stirMasterAdminOnly}</p>`}
      <div class="actions">
        <button ?disabled=${adminDisabled} @click=${() => view.runDevice(feedback, 'chihiros.mirror_stirrer', {}, {
          success: t.stirMirrorDone,
        })}>${t.stirMirrorFromPump}</button>
        <button ?disabled=${adminDisabled} @click=${() => view.runDevice(feedback, 'chihiros.set_stirrer_master', {}, {
          confirm: t.stirMasterUnlinkConfirm, confirmLabel: t.stirMasterUnlink, success: t.stirMasterUnlinked,
        })}>${t.stirMasterUnlink}</button>
      </div>
    ${view.feedback(feedback)}
  </section>`;
  return html`<details class="disclosure settings-section">
    <summary>${t.stirLinkOptions}</summary>
    <div class="stack">
      ${pumps.length ? html`<p class="hint">${admin ? t.linkPump : t.stirMasterAdminOnly}</p>
      <form class="stack" @submit=${link}>
        <label>${t.stirMasterPump}
          <select name="master_address" required ?disabled=${adminDisabled}>
            <option value="">${t.stirChoosePump}</option>
            ${pumps.map(({ address, name }) => html`<option value=${address}>${name} (${address})</option>`)}
          </select>
        </label>
        <div class="actions"><button type="submit" class="primary" ?disabled=${adminDisabled}>${t.stirMasterLink}</button></div>
      </form>` : html`<p class="hint">${t.stirNoPumps}</p>`}
      ${view.feedback(feedback)}
    </div>
  </details>`;
}

function channelPairForm(view: View, ch: StirrerLayout['channels'][number]) {
  const { t } = view;
  const { pre_run } = ch.entities;
  const context = t.channel(ch.channel);
  const key = `stir_settings_${ch.channel}`;
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    const fields = new FormData(event.currentTarget as HTMLFormElement);
    view.runDevice(key, 'chihiros.set_stirrer_settings', {
      channel: ch.channel, speed: Number(fields.get('speed')), pre_seconds: Number(fields.get('pre_seconds')),
    });
  };
  return html`<form class="stir-pair" @submit=${submit}>
    <fieldset class="stir-pair-fields" ?disabled=${!view.available(pre_run) || view.actionState(key) === 'pending'}>
      <legend>${context}</legend>
      <div class="stir-pair-row">
        <label>${t.speed}<input name="speed" type="number" min="0" max="20" placeholder="0–20" required></label>
        <label>${t.preRun}<input name="pre_seconds" type="number" min="0" max="999" placeholder="0–999" required></label>
        <button class="stir-pair-apply" type="submit">${t.applyStirSettings}</button>
      </div>
      ${view.feedback(key)}
    </fieldset>
  </form>`;
}

export function renderStirrer(view: View, layout: StirrerLayout, page: 'overview' | 'schedule' | 'settings'): TemplateResult {
  const { t } = view;
  const channels = layout.channels || [];
  let master = layout.master;
  for (const { entities } of channels) {
    const liveMaster = view.state(entities.switch ?? entities.speed)?.attributes.stirrer_master;
    if (liveMaster === undefined) continue;
    master = liveMaster;
    break;
  }
  const linked = master === undefined ? !!layout.linked : !!master;
  const masterName = master ? layout.available_pumps?.find((pump) => pump.address === master)?.name : undefined;
  // The switch can report a new link before the registry layout catches up.
  const inheritedName = (ch: StirrerLayout['channels'][number]) =>
    master && master === layout.master && view.available(ch.entities.liquid)
      ? view.value(ch.entities.liquid)?.trim() || undefined : undefined;
  if (page === 'schedule') return html`${view.settingsHead(view.heading, t.stirSchedule)}
    ${linked ? html`<p class="hint">${t.stirScheduleFromPump}</p>` : renderScheduleSection(view, layout)}`;
  if (page === 'settings') {
    const preRunChannels = channels.filter((ch) => view.state(ch.entities.pre_run));
    const nameChannels = channels.filter((ch) => view.state(ch.entities.name));
    const ready = preRunChannels.filter((ch) => view.value(ch.entities.speed) !== null && view.value(ch.entities.pre_run) !== null);
    const pending = preRunChannels.filter((ch) => view.value(ch.entities.speed) === null || view.value(ch.entities.pre_run) === null);
    const nameSection = nameChannels.length ? html`<section class="settings-section">
      <h3>${t.stirChannelName}</h3>
      <p class="hint">${t.immediateHint}</p>
      <div class="grid2">${repeat(nameChannels, (ch) => ch.channel, (ch) => {
        const context = t.channel(ch.channel);
        return view.field(`${context} · ${t.stirChannelName}`, ch.entities.name, 'text', {
          placeholder: inheritedName(ch),
        });
      })}</div>
    </section>` : nothing;
    const preRunSection = html`<section class="settings-section">
      <h3>${t.beforeDose}</h3>
      <p class="hint">${t.preRunHint}</p>
      ${ready.length ? html`<div class="grid2">${repeat(ready, (ch) => ch.channel, (ch) =>
        view.field(`${t.channel(ch.channel)} · ${t.preRun}`, ch.entities.pre_run, 'number'))}</div>` : nothing}
      ${pending.length ? html`<div class="stir-pairs">${repeat(pending, (ch) => ch.channel, (ch) =>
        channelPairForm(view, ch))}</div>` : nothing}
      ${channels.some((ch) => !view.state(ch.entities.pre_run))
        ? html`<p class="hint">${t.enablePreRun}</p>` : nothing}
    </section>`;
    return html`${view.settingsHead()}
      ${linked ? masterSection(view, layout, linked, master, masterName) : nothing}
      ${pending.length ? html`${preRunSection}${nameSection}` : html`${nameSection}${preRunSection}`}
      ${linked ? nothing : masterSection(view, layout, linked, master, masterName)}`;
  }
  const anyNeedsSetup = channels.some((ch) => {
    const speedVal = view.numberValue(ch.entities.speed);
    const preRunMissing = view.state(ch.entities.pre_run) !== undefined && view.value(ch.entities.pre_run) === null;
    return speedVal === null || preRunMissing;
  });
  return html`${view.head(linked && master ? t.master(masterName ?? master) : t.stirChannels(channels.length),
    channels.some((ch) => view.available(ch.entities.switch ?? ch.entities.speed)))}
    ${anyNeedsSetup ? html`<div class="note stir-setup-note">
      <p>${t.stirSetupRequired}</p>
      <button type="button" class="text-action" data-settings-trigger="stir-setup"
        @click=${() => view.open(undefined, 'stir-setup')}>${t.stirOpenSetup}</button>
    </div>` : nothing}
    ${repeat(channels, (ch) => ch.channel, (ch) => {
      const id = ch.entities.speed;
      const speedObj = view.state(id);
      const speed = view.numberValue(id);
      const switchObj = view.state(ch.entities.switch);
      const state = switchObj?.state;
      const saved = linked ? undefined : (switchObj ?? speedObj)?.attributes.saved_stir_schedule;
      const name = view.value(ch.entities.name)?.trim() || inheritedName(ch);
      const title = name || t.channel(ch.channel);
      const preRun = num(view.value(ch.entities.pre_run));
      const parts = [
        preRun ? `${t.preRun}: ${view.fmt(preRun, 0)}` : '',
        state === 'on' || state === 'off' ? t.lastCommand(state === 'on') : '',
        saved && saved.points.length
          ? (saved.active ? t.stirScheduleCount(saved.points.length) : t.stirSchedulePaused)
          : '',
      ].filter(Boolean);
      const status = parts.join(' · ');
      const label = state === 'off' ? t.setSpeed : t.speed;
      const min = speedObj?.attributes.min ?? 0;
      const max = speedObj?.attributes.max ?? 20;
      const next = saved?.active && saved.points.length ? nextRun(view, saved) : undefined;
      const timelineSegments = saved?.active && saved.points.length
        ? saved.points.flatMap((point) => {
            const start = minutes(point.start);
            const spanMinutes = Math.max(1, Math.ceil(point.seconds / 60));
            const end = start + spanMinutes;
            return daySegments(start, end <= 1440 ? end : end % 1440, saved.frequency || 127,
              view.weekdayIndex, `${point.start} · ${t.durationSeconds(point.seconds)}`);
          })
        : [];
      return html`<article class="stir-channel">
        ${ch.entities.switch ? view.switchControl(title, ch.entities.switch, status)
          : html`<div class="switchrow"><div class="grow"><strong>${title}</strong><span>${status}</span></div></div>`}
        ${speedObj && speed !== null ? html`<div class="stir-speed">
          <input id=${`${id}-speed`} type="range"
            min=${min} max=${max} style=${`--level:${max > min ? 100 * (speed - min) / (max - min) : 0}%`}
            step=${speedObj.attributes.step ?? 1} .value=${live(String(speed))}
            ?disabled=${!view.available(id) || !view.available(ch.entities.switch ?? ch.entities.speed)}
            aria-label=${`${title} ${label}`} title=${label}
            @input=${(event: Event) => view.previewNumber(id, Number((event.currentTarget as HTMLInputElement).value))}
            @change=${() => view.commitNumber(id)}>
          <output for=${`${id}-speed`}>${view.fmt(speed, 0)}<small> / ${max}</small></output>
        </div>` : nothing}
        ${next ? html`<strong class="next-event">${next}</strong>` : nothing}
        ${!view.compact && timelineSegments.length ? view.timeline(timelineSegments) : nothing}
        ${view.feedback(id)}
        ${!linked && view.stirScheduleDraft?.channel === ch.channel && scheduleDirty(view, layout)
          ? html`<p class="warn">${t.draftPending}</p>` : nothing}
        ${!linked && (ch.entities.switch || id) ? html`<div class="actions"><button
          data-settings-trigger=${`schedule-${ch.channel}`}
          aria-label=${`${title} · ${t.stirEditTimers}`}
          ?disabled=${view.actionState('stir_schedule') === 'pending'}
          @click=${() => changeTimerChannel(view, layout, ch.channel,
            () => view.open(undefined, `schedule-${ch.channel}`))}>${t.stirEditTimers}</button></div>` : nothing}
      </article>`;
    })}`;
}
