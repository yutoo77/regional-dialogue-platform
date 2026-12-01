import type { RecognitionLanguage, STTPerformance } from './localSpeech';
import { AcousticPacing } from './acousticPacing';

function recordingMime(type: string): string | undefined {
  const format = type.split(';')[0].trim().toLowerCase();
  // Some WebKit versions describe their audio-only ISO BMFF as video/mp4.
  if (format === 'video/mp4') return 'audio/mp4';
  return ['audio/webm', 'audio/ogg', 'audio/mp4', 'audio/wav', 'audio/x-wav'].includes(format) ? format : undefined;
}

/** One local recording, bounded in time and memory; no automatic conversation send. */
export class LocalRecorder {
  private epoch = 0;
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private controller: AbortController | null = null;
  private timer: number | null = null;
  private recognitionTimer: number | null = null;
  private context: AudioContext | null = null;
  private frame = 0;
  private stopping = false;

  constructor(private callbacks: { state: (state: 'starting'|'listening'|'stopping'|'idle'|'error') => void; final: (text: string, measuredPace: boolean) => void; error: (message: string) => void; performance?: (value: STTPerformance) => void }) {}

  private releaseDevices() {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null; cancelAnimationFrame(this.frame); this.frame = 0;
    this.stream?.getTracks().forEach(t => t.stop()); this.stream = null;
    if (this.context) void this.context.close().catch(() => undefined);
    this.context = null;
  }
  cancel() {
    this.epoch += 1; this.stopping = false;
    if (this.recognitionTimer !== null) window.clearTimeout(this.recognitionTimer);
    this.recognitionTimer = null;
    this.controller?.abort(); this.controller = null;
    const recorder = this.recorder; this.recorder = null;
    if (recorder) { recorder.onstop = null; recorder.ondataavailable = null; recorder.onerror = null; try { if (recorder.state !== 'inactive') recorder.stop(); } catch { /* Device already ended. */ } }
    this.releaseDevices();
  }

  private fail(message: string) {
    this.cancel();
    this.callbacks.error(message);
    this.callbacks.state('error');
  }

  stop() {
    if (this.stopping) return;
    // Permission can resolve after a PTT release. Invalidate that operation.
    if (!this.recorder) { this.cancel(); this.callbacks.state('idle'); return; }
    const recorder = this.recorder;
    this.stopping = true; this.callbacks.state('stopping');
    try {
      if (recorder.state !== 'inactive') recorder.stop();
      this.releaseDevices();
      if (this.recorder === recorder) {
        this.timer = window.setTimeout(() => {
          this.fail('録音を読み取れませんでした。入力済みの文字を確認し、文字で続けられます。');
        }, 4000);
      }
    } catch {
      this.fail('録音を終了できませんでした。入力済みの文字を確認し、文字で続けられます。');
    }
  }
  async start(autoStopSilence: boolean, adaptPacing: boolean, language: RecognitionLanguage | '') {
    this.cancel(); const epoch = this.epoch;
    const current = () => this.epoch === epoch;
    let pacing = adaptPacing ? new AcousticPacing() : undefined;
    this.callbacks.state('starting');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: false });
      if (!current()) { stream.getTracks().forEach(t => t.stop()); return; }
      this.stream = stream;
      const mime = typeof MediaRecorder.isTypeSupported === 'function'
        ? ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4'].find(t => MediaRecorder.isTypeSupported(t))
        : undefined;
      const recorder = this.recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      const chunks: Blob[] = []; let bytes = 0;
      recorder.ondataavailable = event => {
        if (!current() || !event.data.size) return;
        bytes += event.data.size;
        if (bytes > 8 * 1024 * 1024) { this.fail('録音が大きすぎます。短い発話で試してください。'); return; }
        chunks.push(event.data);
      };
      recorder.onerror = () => { if (current()) this.fail('録音を続けられません。文字で入力できます。'); };
      recorder.onstop = async () => {
        if (!current()) return;
        this.releaseDevices();
        this.recorder = null;
        const measuredPace = pacing?.hasLongPauses() ?? false;
        pacing = undefined;
        if (!chunks.length) {
          this.fail('録音できた音声がありません。もう一度試すか、文字で続けられます。');
          return;
        }
        const recordedMime = chunks.map(chunk => recordingMime(chunk.type)).find(Boolean)
          ?? recordingMime(recorder.mimeType || mime || '');
        if (!recordedMime) {
          this.fail('録音の形式に対応できませんでした。文字で続けられます。');
          return;
        }
        const audio = new Blob(chunks, { type: recordedMime });
        this.stopping = true;
        this.callbacks.state('stopping');
        const controller = this.controller = new AbortController();
        // The server allows 90 seconds for recognition. Bound the browser wait too.
        this.recognitionTimer = window.setTimeout(() => {
          if (current()) this.fail('音声認識の応答を確認できませんでした。入力済みの文字は残っています。');
        }, 120_000);
        try {
          const endpoint = language ? `/api/speech/transcribe?language=${language}` : '/api/speech/transcribe';
          const response = await fetch(endpoint, { method: 'POST', body: audio,
            headers: { 'Content-Type': audio.type }, signal: controller.signal });
          const data = await response.json().catch(() => null);
          if (!current()) return;
          if (!response.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : 'ローカル認識に失敗しました。文字で続けられます。');
          if (typeof data?.text !== 'string') throw new Error('認識結果を読み取れませんでした。文字で続けられます。');
          if (data.performance && typeof data.performance.worker_reused === 'boolean' && Number.isFinite(data.performance.elapsed_seconds)) this.callbacks.performance?.(data.performance);
          if (data.text.trim()) this.callbacks.final(data.text, measuredPace);
          else this.callbacks.error('声を認識できませんでした。文字で続けられます。');
          this.callbacks.state('idle');
        } catch (error) {
          if (!current()) return;
          this.fail(error instanceof TypeError
            ? '音声認識サービスに接続できません。入力済みの文字を確認し、文字で続けてください。'
            : error instanceof Error ? error.message : 'ローカル認識に失敗しました。文字で続けられます。');
        } finally {
          if (this.controller === controller) {
            this.controller = null;
            this.stopping = false;
            if (this.recognitionTimer !== null) window.clearTimeout(this.recognitionTimer);
            this.recognitionTimer = null;
          }
        }
      };
      recorder.start(200); this.callbacks.state('listening');
      this.timer = window.setTimeout(() => this.stop(), 30000);
      if ((autoStopSilence || pacing) && typeof AudioContext !== 'undefined') {
        try {
          const context = this.context = new AudioContext();
          const source = context.createMediaStreamSource(stream), analyser = context.createAnalyser();
          analyser.fftSize = 1024; source.connect(analyser); void context.resume().catch(() => undefined);
          const samples = new Float32Array(analyser.fftSize);
          const started = performance.now(); let spoken = false, above = 0, silence = 0;
          let sampledAudio = false;
          const tick = (now: number) => {
            if (!current() || this.stopping) return;
            analyser.getFloatTimeDomainData(samples);
            const rms = Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);
            if (pacing) {
              // Timestamp the analyser windows on the audio clock, independently of UI frame timing.
              if (document.hidden || (sampledAudio && context.state !== 'running')) pacing = undefined;
              else if (context.state === 'running') {
                pacing.sample(context.currentTime * 1000, rms, samples);
                sampledAudio = true;
              }
            }
            if (autoStopSilence) {
              if (rms >= .018) { above ||= now; if (now - above > 180) spoken = true; silence = 0; }
              else { above = 0; if (spoken) silence ||= now; }
              if ((spoken && silence && now - silence > 1400) || (!spoken && now - started > 8000)) { this.stop(); return; }
            }
            this.frame = requestAnimationFrame(tick);
          };
          this.frame = requestAnimationFrame(tick);
        } catch { /* Manual stop and 30s limit remain available. */ }
      }
    } catch (error) {
      if (!current()) return;
      this.fail(error instanceof DOMException && error.name === 'NotAllowedError'
        ? 'マイクの利用が許可されていません。ブラウザの設定を確認するか、文字で入力してください。'
        : 'マイクを開始できません。接続を確認するか、文字で入力してください。');
    }
  }
}
