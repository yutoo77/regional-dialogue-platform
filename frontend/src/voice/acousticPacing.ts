const frameInterval = 40;
const minWindowCount = 25;
const maxWindowCount = 750;

/** Sparse PCM energy windows from one recording. The waveform never leaves the analyser. */
export class AcousticPacing {
  private windows: { time: number; rms: number }[] = [];
  private clipped = 0;

  sample(time: number, rms: number, samples: Float32Array<ArrayBuffer>) {
    const previous = this.windows.at(-1);
    if (this.windows.length >= maxWindowCount || (previous && time - previous.time < frameInterval)) return;
    if (!Number.isFinite(time) || !Number.isFinite(rms)) return;
    if (samples.some(sample => Math.abs(sample) >= .985)) this.clipped += 1;
    this.windows.push({ time, rms });
  }

  hasLongPauses(): boolean {
    const { windows } = this;
    const duration = (windows.at(-1)?.time ?? 0) - (windows[0]?.time ?? 0);
    if (windows.length < minWindowCount || duration < 1800 || this.clipped > windows.length * .05) return false;
    const energy = windows.map(window => window.rms).sort((a, b) => a - b);
    const quiet = energy[Math.floor(energy.length * .2)];
    const active = energy[Math.floor(energy.length * .8)];
    // Insufficient contrast or a very quiet recording makes pacing unreliable.
    if (active < .015 || quiet > active / 4) return false;
    const threshold = Math.max(.008, active * .2);
    let lastWindow = windows[0].time;
    let lastSound = -Infinity;
    let soundStart = lastSound;
    let afterPause = false;
    let pauseCount = 0;
    for (const { time, rms } of windows) {
      // A throttled browser frame must never look like a pause in speech.
      if (time - lastWindow > 160) return false;
      lastWindow = time;
      if (rms < threshold) continue;
      const gap = time - lastSound;
      if (gap > 160) {
        afterPause = lastSound - soundStart >= 120 && gap >= 400 && gap <= 1250;
        soundStart = time;
      }
      if (afterPause && time - soundStart >= 120) {
        pauseCount += 1;
        afterPause = false;
      }
      lastSound = time;
    }
    return pauseCount >= 2;
  }
}

/** A small delivery change. Acoustic cues do not determine text or emotion. */
export const ACOUSTIC_PLAYBACK_RATE = .94;
