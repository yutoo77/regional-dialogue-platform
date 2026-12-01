import type { PlaybackFrame } from './playback';

export type AvatarPhase = 'idle' | 'greeting' | 'starting' | 'listening' | 'stopping' | 'preparing_speech' | 'awaiting_speech' | 'speaking' | 'paused_speech' | 'error' | 'thinking' | 'completed';

/** Temporary delivery style, never an assessment of the visitor's emotions. */
export interface Presentation {
  expression: 'neutral'|'warm'|'attentive'|'gentle';
  gesture: 'none'|'nod'|'tilt';
  intensity: number;
}
export const NEUTRAL_PRESENTATION: Presentation = { expression: 'neutral', gesture: 'none', intensity: 0 };

export function safePresentation(value: unknown): Presentation {
  if (!value || typeof value !== 'object') return NEUTRAL_PRESENTATION;
  const plan = value as Partial<Presentation>;
  if (!['neutral', 'warm', 'attentive', 'gentle'].includes(plan.expression ?? '') ||
      !['none', 'nod', 'tilt'].includes(plan.gesture ?? '') ||
      typeof plan.intensity !== 'number' || !Number.isFinite(plan.intensity) || plan.intensity < 0 || plan.intensity > .4) return NEUTRAL_PRESENTATION;
  return { expression: plan.expression!, gesture: plan.gesture!, intensity: plan.intensity };
}

function gesturePulse(seconds: number, delay: number, duration: number) {
  const progress = (seconds - delay) / duration;
  return progress > 0 && progress < 1 ? Math.sin(progress * Math.PI) ** 2 : 0;
}

/** Gestures advance from the real clip clock, not a scheduled wall-clock timer.
 * Speech without a trustworthy clock keeps a mild static expression only.
 */
export function presentationPose(value: unknown, frame: PlaybackFrame | undefined, speaking: boolean, reducedMotion: boolean) {
  const plan = safePresentation(value);
  const active = speaking && !!frame && frame.mode !== 'none';
  const seconds = frame?.elapsed ?? frame?.time ?? 0;
  const timed = active && frame.mode === 'vowels' && Number.isFinite(seconds) && seconds >= 0;
  const pulse = timed && !reducedMotion ? gesturePulse(seconds, .12, .95) : 0;
  return {
    expression:active ? plan.expression : 'neutral',
    weight: active ? plan.intensity * .6 : 0,
    pitch: plan.gesture === 'nod' ? pulse * plan.intensity * .17 : 0,
    roll: plan.gesture === 'tilt' ? pulse * plan.intensity * .17 : 0,
    timed,
  };
}

/** Adjacent transport phases keep one pose through microphone or audio preparation. */
export function avatarActivity(phase: AvatarPhase) {
  switch (phase) {
    case 'greeting': return 'greeting';
    case 'starting':
    case 'listening': return 'listening';
    case 'stopping':
    case 'thinking':
    case 'preparing_speech': return 'thinking';
    case 'speaking': return 'speaking';
    case 'awaiting_speech':
    case 'paused_speech': return 'paused';
    case 'completed': return 'completed';
    case 'error': return 'recovering';
    default: return 'idle';
  }
}

const posture = {
  idle: { pitch: 0, yaw: 0, roll: 0, lean: 0, gazeX: 0, gazeY: 0 },
  greeting: { pitch: 0, yaw: 0, roll: 0, lean: 0, gazeX: 0, gazeY: 0 },
  listening: { pitch: .024, yaw: 0, roll: -.026, lean: .037, gazeX: 0, gazeY: .015 },
  thinking: { pitch: -.013, yaw: .023, roll: .016, lean: .012, gazeX: .065, gazeY: .035 },
  speaking: { pitch: -.008, yaw: -.01, roll: 0, lean: .019, gazeX: 0, gazeY: 0 },
  paused: { pitch: 0, yaw: 0, roll: 0, lean: .009, gazeX: 0, gazeY: 0 },
  completed: { pitch: 0, yaw: 0, roll: 0, lean: 0, gazeX: 0, gazeY: 0 },
  recovering: { pitch: .009, yaw: 0, roll: 0, lean: 0, gazeX: 0, gazeY: -.012 },
};

/** One bounded pose per interaction state. Only breathing and blinking repeat. */
export function avatarPose(phase: AvatarPhase, value: unknown, frame: PlaybackFrame | undefined, clock: number, secondsInActivity: number, reducedMotion: boolean) {
  const activity = avatarActivity(phase);
  const current = posture[activity];
  const speech = presentationPose(value, frame, activity === 'speaking', reducedMotion);
  const greeting = activity === 'greeting' && !reducedMotion ? gesturePulse(secondsInActivity, .15, 1.2) : 0;
  const bow = activity === 'completed' && !reducedMotion ? gesturePulse(secondsInActivity, .07, 1.05) : 0;
  const glance = activity === 'thinking' && !reducedMotion ? gesturePulse(secondsInActivity, .13, 1.6) : 0;
  const breath = reducedMotion || activity === 'paused' || activity === 'completed' ? 0 : Math.sin(clock * 1.3);
  const blinkTime = clock % 12.1;
  const blink = reducedMotion ? 0 : Math.max(
    gesturePulse(blinkTime, 2.7, .17), gesturePulse(blinkTime, 6.2, .15), gesturePulse(blinkTime, 10.8, .18),
  );
  return {
    pitch: current.pitch + speech.pitch + greeting * .055 + bow * .071,
    yaw: activity === 'thinking' ? current.yaw * glance : current.yaw,
    roll: current.roll + speech.roll,
    lean: current.lean + greeting * .032 + bow * .041 + speech.pitch * .24,
    arms: greeting * .045 + speech.pitch * .4,
    breath,
    gazeX: current.gazeX * glance,
    gazeY: current.gazeY * (activity === 'thinking' ? glance : 1),
    blink,
    expression: activity === 'completed' ? 'gentle' as const : activity === 'greeting' ? 'warm' as const : speech.expression,
    expressionWeight: activity === 'completed' ? .12 : activity === 'greeting' ? .12 + greeting * .13 : speech.weight,
  };
}
