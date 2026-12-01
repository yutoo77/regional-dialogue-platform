import type { PlaybackFrame } from '../avatar/playback';
import { api } from '../api';

export type RecognitionLanguage = 'ja' | 'en' | 'zh' | 'ko' | 'auto';

export interface VoiceOption { id: number; name: string; style: string; credit: string; terms_url: string }
export interface VoiceTuning { speed: number; pitch: number; intonation: number }
export const DEFAULT_VOICE_TUNING: Readonly<VoiceTuning> = { speed: 1, pitch: 0, intonation: 1 };
export interface STTEngine { device: 'cpu' | 'cuda'; compute_type: 'int8' | 'int8_float32' | 'float16' | 'int8_float16' }
export interface STTPerformance { worker_reused: boolean; worker_generation: number; model_load_seconds: number; recognition_seconds: number; elapsed_seconds: number; engine?: STTEngine }
export interface SpeechStatus {
  voicevox: { available: boolean; version?: string; voices: VoiceOption[]; message: string };
  local_stt: { available: boolean; message: string; downloads_enabled: boolean; max_seconds: number; configured_engine?: STTEngine|null; worker?: { state: 'cold'|'loading'|'busy'|'ready'; model_loaded: boolean; worker_generation: number; requests_in_worker: number; idle_timeout_seconds: number; max_requests_per_worker: number; model_load_seconds: number|null; engine?: STTEngine|null } };
  acoustic_pacing?: boolean;
  setup: { voicevox: string; local_stt: string };
}
interface Synthesized { audio_base64: string; mime_type: string; voice: VoiceOption; timing: { mode: string; duration: number; segments: { vowel: 'a'|'i'|'u'|'e'|'o'; start: number; end: number }[] } }

async function jsonResponse<T>(response: Response): Promise<T> {
  const value = await response.json();
  if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : '音声サービスへ接続できません。');
  return value as T;
}
export async function speechStatus(signal?: AbortSignal): Promise<SpeechStatus> {
  return jsonResponse(await fetch('/api/speech/status', { signal }));
}

/** Final validated dialogue text only; this queue never writes conversation messages. */
export function speechSentences(text: string): string[] {
  const sentences = text.match(/[^。！？!?\n]+[。！？!?\n]*/gu) ?? [text];
  return sentences.flatMap(sentence => {
    const chars = Array.from(sentence.trim()), chunks: string[] = [];
    while (chars.length) chunks.push(chars.splice(0, 120).join(''));
    return chunks;
  }).filter(Boolean);
}

export class VoicevoxQueue {
  private epoch = 0;
  private abort: AbortController | null = null;
  private audio: HTMLAudioElement | null = null;
  private url: string | null = null;
  private frame = 0;
  private release: (() => void) | null = null;
  private rejectPlayback: ((error: Error) => void) | null = null;
  private watchdog: number | null = null;
  private progressedAt = 0;
  private elapsedBeforeAudio = 0;

  constructor(private callbacks: {
    state: (state: 'preparing_speech'|'awaiting_speech'|'speaking'|'paused_speech'|'idle') => void;
    playback: (frame: PlaybackFrame) => void;
  }) {}

  stop() {
    this.epoch += 1;
    this.abort?.abort(); this.abort = null;
    cancelAnimationFrame(this.frame); this.frame = 0;
    if (this.audio) {
      this.detach(this.audio);
      this.audio.pause(); this.audio.removeAttribute('src'); this.audio.load(); this.audio = null;
    }
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = null; this.release?.(); this.release = null;
    this.rejectPlayback = null;
    if (this.watchdog !== null) window.clearInterval(this.watchdog);
    this.watchdog = null;
    this.elapsedBeforeAudio = 0;
    this.callbacks.playback({ mode: 'none', time: 0 });
  }

  private detach(audio: HTMLAudioElement) {
    audio.onplaying = null; audio.onended = null; audio.onerror = null;
    audio.onpause = null; audio.onwaiting = null; audio.onstalled = null; audio.onseeking = null;
  }

  pause() {
    if (!this.audio) return;
    this.audio.pause();
    cancelAnimationFrame(this.frame); this.frame = 0;
    this.callbacks.playback({ mode: 'none', time: this.audio.currentTime, elapsed: this.elapsedBeforeAudio+this.audio.currentTime });
    this.callbacks.state('paused_speech');
  }

  resume() {
    const audio = this.audio;
    const rejectPlayback = this.rejectPlayback;
    if (!audio || !rejectPlayback) return;
    this.progressedAt = performance.now();
    this.callbacks.state('preparing_speech');
    this.play(audio, rejectPlayback);
  }

  private play(audio: HTMLAudioElement, reject: (error: Error) => void) {
    const epoch = this.epoch;
    void audio.play().catch(error => {
      if (this.epoch !== epoch || this.audio !== audio) return;
      // After a synthesis request, Safari may require a fresh gesture on
      // the media element. Keep the generated clip for that tap.
      if (error?.name === 'NotAllowedError') {
        this.callbacks.state('awaiting_speech');
        return;
      }
      reject(error instanceof Error ? error : new Error('音声を再生できませんでした。'));
    });
  }

  async speak(text: string, speaker: number, tuning: Readonly<VoiceTuning> = DEFAULT_VOICE_TUNING, playbackRate = 1): Promise<void> {
    this.stop();
    const epoch = this.epoch;
    const abort = this.abort = new AbortController();
    const current = () => this.epoch === epoch && !abort.signal.aborted;
    const parts = speechSentences(text);
    let played = 0;
    const generate = (part: string) => api<Synthesized>(
      '/speech/synthesize', 'POST', { text: part, speaker_id: speaker, ...tuning }, abort.signal,
    );
    try {
      this.callbacks.state('preparing_speech');
      // Safari grants media permission per element, so reuse it across clips.
      const player = new Audio();
      // One sentence ahead, keeping order while synthesis overlaps current playback.
      let pending = parts.length ? generate(parts[0]) : null;
      for (let index = 0; index < parts.length; index += 1) {
        const result = await pending!;
        if (!current()) return;
        pending = index + 1 < parts.length ? generate(parts[index + 1]) : null;
        pending?.catch(() => undefined); // Re-thrown when awaited, no orphan rejection.
        const bytes = Uint8Array.from(atob(result.audio_base64), c => c.charCodeAt(0));
        const url = this.url = URL.createObjectURL(new Blob([bytes], { type: 'audio/wav' }));
        const audio = this.audio = player;
        audio.src = url;
        audio.playbackRate = playbackRate;
        await new Promise<void>((resolve, reject) => {
          this.release = resolve;
          this.rejectPlayback = reject;
          let progressTime = audio.currentTime, playing = false;
          this.progressedAt = performance.now();
          const silence = (state: 'preparing_speech'|'paused_speech') => {
            if (!current() || this.audio !== audio) return;
            playing = false; cancelAnimationFrame(this.frame); this.frame = 0;
            this.callbacks.playback({ mode: 'none', time: audio.currentTime, elapsed: this.elapsedBeforeAudio+audio.currentTime });
            this.callbacks.state(state);
          };
          const tick = () => {
            if (!current() || this.audio !== audio || !playing) return;
            const scale = Number.isFinite(audio.duration) && result.timing.duration > 0 ? audio.duration / result.timing.duration : 1;
            const time = audio.currentTime / scale;
            const segment = result.timing.segments.find(v => time >= v.start && time < v.end);
            this.callbacks.playback({ mode: result.timing.mode === 'vowels' ? 'vowels' : 'simple', time: audio.currentTime, elapsed: this.elapsedBeforeAudio+audio.currentTime,
              ...(segment ? { vowel: segment.vowel, weight: Math.min(1, Math.max(0, Math.min((time - segment.start) / .025, (segment.end - time) / .025))) } : { weight: 0 }) });
            this.frame = requestAnimationFrame(tick);
          };
          audio.onplaying = () => { if (current()) { playing = true; this.progressedAt = performance.now(); this.callbacks.state('speaking'); cancelAnimationFrame(this.frame); tick(); } };
          audio.onended = () => resolve();
          audio.onerror = () => reject(new Error('音声を再生できませんでした。'));
          audio.onpause = () => silence('paused_speech');
          audio.onwaiting = audio.onstalled = audio.onseeking = () => silence('preparing_speech');
          // A frozen playback clock must not leave the avatar's mouth open.
          this.watchdog = window.setInterval(() => {
            if (!current() || this.audio !== audio || audio.paused) return;
            const now = performance.now();
            if (Math.abs(audio.currentTime - progressTime) > .002) {
              progressTime = audio.currentTime; this.progressedAt = now;
              if (!playing) { playing = true; this.callbacks.state('speaking'); tick(); }
            } else if (now - this.progressedAt > 700 && playing) silence('preparing_speech');
            if (now - this.progressedAt > 15000) reject(new Error('音声再生が進みませんでした。文字で返答を確認できます。'));
          }, 250);
          this.play(audio, reject);
        });
        if (!current()) return; // stop() already disposed this sentence; do not touch a newer queue.
        if (this.watchdog !== null) window.clearInterval(this.watchdog);
        this.watchdog = null; this.rejectPlayback = null;
        cancelAnimationFrame(this.frame); this.release = null;
        this.callbacks.playback({ mode: 'none', time: 0 });
        this.elapsedBeforeAudio += Number.isFinite(audio.duration) ? audio.duration : audio.currentTime;
        this.detach(audio);
        if (this.audio === audio) this.audio = null;
        URL.revokeObjectURL(url); if (this.url === url) this.url = null;
        if (!current()) return;
        played += 1;
        if (index + 1 < parts.length) this.callbacks.state('preparing_speech');
      }
      if (current()) this.callbacks.state('idle');
    } catch (error) {
      if (!current()) return;
      this.stop();
      this.callbacks.state('idle');
      // Do not repeat sentences already heard when switching to browser speech.
      throw Object.assign(new Error(error instanceof Error ? error.message : 'VOICEVOXで読み上げできません。'), { remainingText: parts.slice(played).join('') });
    }
  }
}
