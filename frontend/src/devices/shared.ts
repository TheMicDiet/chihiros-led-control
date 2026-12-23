import { html } from 'lit';
import type { EntityId } from '../ha';
import type { Segment, View } from '../ui';

export const clock = (minute: number): string =>
  `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;

export function withUnit(view: View, label: string, id: EntityId): string {
  const unit = view.unit(id);
  return unit ? `${label} (${unit})` : label;
}

export function weekdayGrid(view: View, mask: number, change: (mask: number) => void) {
  return html`<div class="weekdays">${view.t.weekdays.map(([label, name], index) => {
    const bit = 0x40 >> index;
    const last = mask === bit;
    return html`<button type="button" aria-label=${name} aria-pressed=${(mask & bit) !== 0}
      aria-disabled=${last} @click=${() => { if (!last) change(mask ^ bit); }}>${label}</button>`;
  })}</div>`;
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
