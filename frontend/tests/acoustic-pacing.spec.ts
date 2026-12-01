import { expect, test } from '@playwright/test';
import { AcousticPacing } from '../src/voice/acousticPacing';

/** Generated PCM sample windows, independent of browser timers and audio devices. */
function analyzeRecording({ duration = 2550, noise = .003, interruption = false, clipped = false } = {}) {
  const pacing = new AcousticPacing();
  for (let time = 0; time <= duration; time += 50) {
    if (interruption && time >= 600 && time <= 800) continue;
    const active = time < 480 || (time >= 980 && time < 1460) || time >= 1950;
    const amplitude = active ? (clipped ? 1.1 : .16) : noise;
    const samples = Float32Array.from({ length: 1024 }, (_, index) => amplitude * Math.sin(index * .07));
    const rms = Math.sqrt(samples.reduce((total, sample) => total + sample * sample, 0) / samples.length);
    pacing.sample(time, rms, samples);
  }
  return pacing.hasLongPauses();
}

test('明瞭な発話に挟まれた二つの間だけを読み上げの調整に使う', () => {
  expect(analyzeRecording()).toBe(true);
  expect(analyzeRecording({ duration: 1920 })).toBe(false);
});

test('短い録音、背景音、クリッピング、計測の中断では調整しない', () => {
  expect(analyzeRecording({ duration: 1200 })).toBe(false);
  expect(analyzeRecording({ noise: .06 })).toBe(false);
  expect(analyzeRecording({ clipped: true })).toBe(false);
  expect(analyzeRecording({ interruption: true })).toBe(false);
});
