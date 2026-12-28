import { html } from 'lit';
import type { EntityId } from '../ha';
import { minutes, type Segment, type View } from '../ui';

export const clock = (minute: number): string =>
  `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;

export const timelineHours = html`<div class="hours">
  <span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span>
</div>`;

export function formatDays(view: View, frequency: number | null): string {
  if (!frequency) return '';
  if ((frequency & 127) === 127) return view.t.lightDaily;
  return view.t.weekdays
    .filter((_, index) => (frequency & (0x40 >> index)) !== 0)
    .map(([label]) => label)
    .join(', ');
}

export function withUnit(view: View, label: string, id: EntityId): string {
  const unit = view.unit(id);
  return unit ? `${label} (${unit})` : label;
}

function navigateDays(event: KeyboardEvent) {
  const group = event.currentTarget as HTMLElement;
  const focus = event.target as HTMLButtonElement;
  const next = event.key === 'Home' ? group.firstElementChild
    : event.key === 'End' ? group.lastElementChild
    : event.key === 'ArrowRight' ? focus.nextElementSibling ?? group.firstElementChild
    : event.key === 'ArrowLeft' ? focus.previousElementSibling ?? group.lastElementChild : null;
  if (next instanceof HTMLButtonElement) {
    event.preventDefault();
    next.focus();
  }
}

export function weekdayGrid(view: View, mask: number, change: (mask: number) => void) {
  return html`<div class="weekdays" role="group" aria-label=${view.t.days}
    @keydown=${navigateDays}>${view.t.weekdays.map(([label, name], index) => {
    const bit = 0x40 >> index;
    const last = mask === bit;
    return html`<button type="button" aria-label=${name} aria-pressed=${(mask & bit) !== 0}
      aria-disabled=${last} @click=${() => { if (!last) change(mask ^ bit); }}>${label}</button>`;
  })}</div>
  ${mask && (mask & (mask - 1)) === 0 ? html`<p class="hint">${view.t.atLeastOneDay}</p>` : null}`;
}

// The heater and fan share a scene encoder: midnight ends are sent as 23:59.
export function sceneEnd(end: string): string {
  return end === '00:00' ? '23:59' : end;
}

export function sceneConflicts(periods: readonly { start: string; end: string; weekdays?: number }[]): boolean[] {
  const conflicts = periods.map(() => false);
  const spans = periods.map(({ start, end, weekdays = 127 }) => {
    const from = minutes(start);
    const to = minutes(sceneEnd(end));
    return { from, to: to < from ? to + 1440 : to, weekdays };
  });
  // Monday is bit 6. A Sunday overnight period carries into Monday.
  type Span = typeof spans[number];
  const spillsInto = (first: Span, second: Span) =>
    first.to > 1440 + second.from && (((first.weekdays >> 1) | (first.weekdays << 6)) & second.weekdays) !== 0;
  for (let i = 0; i < spans.length; i++) {
    const a = spans[i];
    for (let j = 0; j < i; j++) {
      const b = spans[j];
      if (((a.weekdays & b.weekdays) && a.from < b.to && b.from < a.to) || spillsInto(a, b) || spillsInto(b, a)) {
        conflicts[i] = conflicts[j] = true;
      }
    }
  }
  return conflicts;
}

export function daySegments(start: number, end: number, mask: number, weekday: number, title: string): Segment[] {
  const today = 0x40 >> weekday;
  const yesterday = 0x40 >> ((weekday + 6) % 7);
  if (end > start) return mask & today ? [{ start, end, title }] : [];
  if (end === start) return [];
  const result: Segment[] = [];
  if (mask & yesterday && end > 0) result.push({ start: 0, end, title });
  if (mask & today) result.push({ start, end: 1440, title });
  return result;
}
