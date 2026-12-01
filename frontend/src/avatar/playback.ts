/** Presentation events only. They do not alter conversation or saved opinions. */
export type Vowel = 'a' | 'i' | 'u' | 'e' | 'o';
export interface PlaybackFrame {
  mode: 'none' | 'simple' | 'vowels';
  time: number;
  /** Accumulated actual playback time across the sentence queue. */
  elapsed?: number;
  vowel?: Vowel;
  weight?: number;
}
export interface PlaybackRef { current: PlaybackFrame }
export const SILENT_PLAYBACK: PlaybackFrame = { mode: 'none', time: 0 };

export function mouthFrame(frame: PlaybackFrame | undefined, speaking: boolean, clock: number, reducedMotion = false): { vowel: Vowel; weight: number; timed: boolean } {
  if (!speaking || !frame || frame.mode === 'none') return { vowel: 'a', weight: 0, timed: false };
  if (frame.mode === 'vowels') {
    if (!Number.isFinite(frame.time) || frame.time < 0) return { vowel: 'a', weight: 0, timed: false };
    const vowel = frame.vowel && ['a', 'i', 'u', 'e', 'o'].includes(frame.vowel) ? frame.vowel : 'a';
    return { vowel, weight: Math.max(0, Math.min(1, Number.isFinite(frame.weight) ? frame.weight! : 0)), timed: true };
  }
  return { vowel: 'a', weight: reducedMotion ? .3 : .2 + Math.abs(Math.sin(clock * 8)) * .45, timed: false };
}
