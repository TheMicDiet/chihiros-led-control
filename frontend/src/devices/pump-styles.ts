import { css } from 'lit';

export const pumpStyles = css`
  .pump-channel { gap: 9px; }
  .pump-channel .row { align-items: start; }
  .pump-channel .channel-settings { padding: 5px 6px; margin: -5px -6px; }
  .pump-channel .info { gap: 3px; }
  .supply { display: grid; justify-items: center; gap: 4px; min-width: 50px; }
  .reservoir { position: relative; display: block; width: 40px; height: 82px;
    overflow: hidden; border: 1.5px solid color-mix(in srgb, var(--liquid) 65%, var(--muted));
    border-radius: 4px 4px 10px 10px; background: color-mix(in srgb, var(--liquid) 8%, transparent); }
  .reservoir[data-low] { border: 2px solid var(--error-ink); }
  .reservoir-fill { position: absolute; inset: auto 0 0; background: var(--liquid); }
  @media (prefers-reduced-motion: no-preference) {
    .reservoir-fill { transition: height 350ms cubic-bezier(.16,1,.3,1); }
  }
  .reservoir-scale { position: absolute; inset: 0; width: 10px;
    background: repeating-linear-gradient(to bottom, transparent 0 calc(25% - 1.5px), var(--primary-text-color) calc(25% - 1.5px) 25%);
    opacity: .65; }
  .reservoir-reading { color: var(--primary-text-color); font-size: 19px; line-height: 1.1; font-weight: 600; }
  .pump-channel .next-dose { margin-block: 2px; }
  .pump-channel .info .warn { padding: 0; background: none; color: var(--error-ink); }
  .pump-timeline { direction: ltr; padding: 4px 2px 0; }
  .pump-timeline-rail { position: relative; height: 4px; background: var(--rail); border-radius: 2px; }
  .pump-dose-tick { position: absolute; top: -3px; width: 10px; height: 10px;
    background: var(--liquid); transform: translateX(-50%); border-radius: 50%;
    outline: 1px solid color-mix(in srgb, var(--liquid) 35%, var(--primary-text-color)); }
  .pump-now { position: absolute; top: -5px; width: 2px; height: 14px;
    background: var(--primary-text-color); transform: translateX(-50%); }
  .pump-timeline-labels { display: flex; justify-content: space-between; gap: 6px;
    margin-top: 7px; color: var(--muted); font-size: 12px; }
  ha-card[compact] .reservoir { width: 30px; height: 56px; }
  ha-card[compact] .reservoir-reading { font-size: 15px; }
  ha-card[compact] .supply { min-width: 36px; }
`;
