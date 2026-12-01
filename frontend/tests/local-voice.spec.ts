import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

async function seed(request: APIRequestContext) {
  const survey = await (await request.post('/api/surveys', { data: {
    title: '架空・ローカル音声の接続境界（模擬）', purpose: '音声の取消と編集後送信を確認する。',
    collection_targets: '体験と根拠', reference_material: '',
  } })).json();
  const schema = await (await request.post(`/api/surveys/${survey.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();
  return survey;
}

/** Real UI with controlled device/transport/clock events; no real STT/TTS or microphone claim. */
async function localSpeechBoundary(page: Page, options: { serverAudio?: boolean; safariMP4?: boolean; blockAutoplay?: boolean; acousticPacing?: boolean } = {}) {
  await page.addInitScript(options => {
    const host = window as any;
    const state = host.__localVoice = {
      deferPermission: false, permissionDenied: false, emptyAudio: false,
      permissions: [] as any[], streams: [] as any[], recorders: [] as any[],
      transcriptions: [] as any[], syntheses: [] as any[], audios: [] as any[], nativeSpoken: [] as any[],
      recordStarts: 0, trackStops: 0, pauses: 0, audioLoads: 0, nativeCancels: 0, browserStarts: 0,
      acousticContexts: 0, acousticFrames: 0,
      autoplayBlocked: !!options.blockAutoplay,
    };
    const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
    const stream = () => {
      const track = { stopped: false, stop() { if (!this.stopped) { this.stopped = true; state.trackStops += 1; } } };
      const value = { getTracks: () => [track] }; state.streams.push(value); return value;
    };
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {
      getUserMedia() {
        if (state.permissionDenied) return Promise.reject(new DOMException('Synthetic permission denial', 'NotAllowedError'));
        return state.deferPermission ? new Promise(resolve => state.permissions.push(() => resolve(stream()))) : Promise.resolve(stream());
      },
      enumerateDevices: async () => [{ kind: 'audioinput' }, { kind: 'audiooutput' }],
    } });
    class Recorder {
      static isTypeSupported(type: string) { return type.startsWith('audio/webm'); }
      state = 'inactive'; mimeType = options.safariMP4 ? '' : 'audio/webm;codecs=opus';
      ondataavailable: any = null; onstop: any = null; onerror: any = null;
      constructor() { state.recorders.push(this); }
      start() { this.state = 'recording'; state.recordStarts += 1; }
      stop() {
        if (this.state === 'inactive') return;
        this.state = 'inactive';
        const bytes = state.emptyAudio ? [] : [new Uint8Array([1, 2, 3, 4])];
        const type = options.safariMP4 ? 'video/mp4;codecs=mp4a.40.2' : this.mimeType;
        this.ondataavailable?.({ data: new Blob(bytes, { type }) });
        this.onstop?.();
      }
    }
    if (options.safariMP4) {
      Reflect.deleteProperty(Recorder, 'isTypeSupported');
      Reflect.deleteProperty(AbortSignal, 'any');
    }
    host.MediaRecorder = Recorder;
    if (options.acousticPacing) {
      // Run only the recorder's analysis callbacks from a fixed stimulus. UI animation frames still use the browser scheduler.
      let captureNext = false;
      let captureFrame: FrameRequestCallback | null = null;
      const captureFrameId = -1;
      const requestFrame = window.requestAnimationFrame.bind(window);
      const cancelFrame = window.cancelAnimationFrame.bind(window);
      host.requestAnimationFrame = (callback: FrameRequestCallback) => {
        if (!captureNext) return requestFrame(callback);
        captureNext = false;
        captureFrame = callback;
        return captureFrameId;
      };
      host.cancelAnimationFrame = (id: number) => {
        if (id === captureFrameId) captureFrame = null;
        else cancelFrame(id);
      };
      host.__localVoice.sampleRecording = () => {
        for (let index = 0; index < 52; index += 1) {
          if (!captureFrame) throw new Error('Expected the recorder analyser to request its next window');
          const callback = captureFrame;
          captureFrame = null;
          captureNext = true;
          callback(performance.now());
        }
        return state.acousticFrames;
      };
      host.AudioContext = class {
        state: AudioContextState = 'running';
        currentTime = 0;
        constructor() { state.acousticContexts += 1; state.acousticFrames = 0; }
        resume = async () => undefined;
        close = async () => undefined;
        createMediaStreamSource = () => ({ connect() {} });
        createAnalyser = () => {
          captureNext = true;
          return {
            fftSize: 1024,
            getFloatTimeDomainData: (frame: Float32Array) => {
              const time = state.acousticFrames++ * 50;
              this.currentTime = time / 1000;
              const active = time < 480 || (time >= 980 && time < 1460) || time >= 1950;
              const amplitude = active ? .16 : .003;
              for (let index = 0; index < frame.length; index += 1) frame[index] = amplitude * Math.sin(index * .07);
            },
          };
        };
      };
    }
    class Recognition {
      lang = ''; continuous = false; interimResults = false; maxAlternatives = 1;
      onstart: any = null; onend: any = null; onerror: any = null; onresult: any = null;
      start() { state.browserStarts += 1; this.onstart?.(); } stop() { this.onend?.(); } abort() { this.onend?.(); }
    }
    host.SpeechRecognition = Recognition;
    class Utterance { lang = ''; rate = 1; voice = null; onstart: any = null; onend: any = null; onerror: any = null; constructor(public text: string) {} }
    host.SpeechSynthesisUtterance = Utterance;
    Object.defineProperty(host, 'speechSynthesis', { configurable: true, value: {
      getVoices: () => [{ name: '架空のローカル音声', localService: true, lang: 'ja-JP' }],
      cancel() { state.nativeCancels += 1; }, speak(utterance: any) { state.nativeSpoken.push(utterance); utterance.onstart?.(); },
    } });
    class Audio {
      private position = 0;
      private playingSince: number | null = null;
      private source = '';
      duration = 1; paused = true; onplaying: any = null; onended: any = null; onerror: any = null; onpause: any = null;
      onwaiting: (() => void) | null = null;
      constructor(src = '') { this.src = src; state.audios.push(this); }
      get src() { return this.source; }
      set src(value: string) { this.source = value; this.paused = true; this.position = 0; this.playingSince = null; }
      get currentTime() {
        return this.position + (this.playingSince === null ? 0 : (performance.now() - this.playingSince) / 1000);
      }
      set currentTime(value: number) {
        this.position = value;
        if (this.playingSince !== null) this.playingSince = performance.now();
      }
      private freezeClock() { this.position = this.currentTime; this.playingSince = null; }
      play() {
        if (state.autoplayBlocked) {
          state.autoplayBlocked = false;
          return Promise.reject(new DOMException('Synthetic autoplay policy', 'NotAllowedError'));
        }
        this.freezeClock();
        this.playingSince = performance.now();
        this.paused = false;
        this.onplaying?.();
        return Promise.resolve();
      }
      pause() { this.freezeClock(); this.paused = true; state.pauses += 1; this.onpause?.(); }
      waitForData() { this.freezeClock(); this.onwaiting?.(); }
      removeAttribute(name: string) { if (name === 'src') this.src = ''; }
      load() { state.audioLoads += 1; }
      // End is driven by the test so slow runners can still act on the playing clip.
      finish() { this.freezeClock(); this.currentTime = this.duration; this.onended?.(); }
    }
    host.Audio = Audio;
    const voice = { id: 17, name: '架空ガイド音声', style: '標準', credit: 'VOICEVOX:架空ガイド音声（模擬）', terms_url: 'https://voicevox.hiroshiba.jp/term/' };
    // Valid mono PCM WAV. Decoding and physical output are outside this boundary test.
    const wav = new Uint8Array(44 + 32000), view = new DataView(wav.buffer);
    const word = (at: number, value: string) => { [...value].forEach((letter, index) => wav[at + index] = letter.charCodeAt(0)); };
    word(0, 'RIFF'); view.setUint32(4, wav.length - 8, true); word(8, 'WAVE'); word(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true); view.setUint32(24, 16000, true); view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true); word(36, 'data'); view.setUint32(40, 32000, true);
    const audio = btoa(String.fromCharCode(...wav));
    const originalFetch = window.fetch.bind(window);
    host.fetch = (input: any, init?: RequestInit) => {
      const url = new URL(typeof input === 'string' ? input : input.url, location.href);
      if (url.pathname === '/api/health' && options.serverAudio) return Promise.resolve(response({
        status: 'ok', ai_mode: 'demo', generation_enabled: true, server_audio_only: true,
      }));
      if (url.pathname === '/api/speech/status') return Promise.resolve(response({
        voicevox: { available: true, version: 'synthetic', voices: [voice], message: 'VOICEVOX接続（模擬）' },
        local_stt: { available: true, message: 'ローカルSTT接続（模擬）', downloads_enabled: false, max_seconds: 30 },
        acoustic_pacing: !!options.acousticPacing,
        setup: { voicevox: '架空の接続です。', local_stt: '架空の認識です。' },
      }));
      if (url.pathname === '/api/speech/transcribe') {
        if (options.serverAudio) state.transcriptions.push({ body: init?.body });
        else return new Promise(resolve => state.transcriptions.push({
          signal: init?.signal, body: init?.body, language: url.searchParams.get('language'),
          resolve: (text: string) => resolve(response({ text })),
        }));
      }
      if (url.pathname === '/api/speech/synthesize') return new Promise(resolve => state.syntheses.push({
        request: JSON.parse(String(init?.body)), signal: init?.signal,
        resolve: () => resolve(response({ audio_base64: audio, mime_type: 'audio/wav', voice,
          timing: { mode: 'vowels', duration: 1, segments: [{ vowel: 'a', start: .1, end: .3 }, { vowel: 'i', start: .4, end: .6 }, { vowel: 'u', start: .7, end: .9 }] } })),
        fail: () => resolve(response({ detail: '模擬的な音声合成失敗' }, 503)),
      }));
      if (url.pathname === '/api/speech/voices/17/terms') return Promise.resolve(response({ credit: voice.credit, policy_text: '架空の利用条件表示確認です。', note: '実際の配布条件ではありません。' }));
      return originalFetch(input, init);
    };
  }, options);
}

async function enter(page: Page, id: string, input = 'local', output = 'browser', avatar: boolean | 'off' = false, activation = 'toggle', language?: string) {
  await page.goto(`/admin/device?survey_id=${id}`);
  const diagnostics = page.getByText('接続方法と診断', { exact: true });
  await expect(page.getByText('ローカルSTT接続（模擬）', { exact: true })).not.toBeVisible();
  await diagnostics.click();
  await expect(page.getByText('ローカルSTT接続（模擬）', { exact: true })).toBeVisible();
  await diagnostics.click();
  await page.getByLabel('音声入力の方式', { exact: true }).selectOption(input);
  if (language) await page.getByLabel('音声入力の言語', { exact: true }).selectOption(language);
  await page.getByLabel('読み上げの方式', { exact: true }).selectOption(output);
  await page.getByLabel('マイクの操作', { exact: true }).selectOption(activation);
  if (avatar) await page.getByRole('button', { name: '3Dガイドを表示', exact: true }).click();
  if (avatar === 'off') await page.getByRole('button', { name: '3Dガイドを非表示', exact: true }).click();
  await page.getByRole('button', { name: '端末の音声を確認', exact: true }).click();
  await expect(page.getByText(/マイク入力 1件・音声出力 1件/)).toBeVisible();
  expect(await page.evaluate(() => (window as any).__localVoice.streams.length)).toBe(0);
  if(output === 'voicevox') {
    await expect(page.getByLabel('VOICEVOXの声', { exact: true })).toHaveValue('17');
    await page.getByRole('button', { name: '選択した声の利用条件', exact: true }).click();
    await expect(page.locator('.voice-policy')).toContainText('実際の配布条件ではありません');
  }
  await page.getByRole('button', { name: '来訪者画面を開く', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await expect(page.getByLabel('音声入力の方式', { exact: true })).toHaveCount(0);
  await expect(page.getByLabel('音声入力の言語', { exact: true })).toHaveCount(0);
}

async function screenshot(page: Page, name: string) {
  const folder = process.env.RDP_SCREENSHOTS_DIR ? path.resolve(process.env.RDP_SCREENSHOTS_DIR) : path.resolve(import.meta.dirname, '../../.local/e2e-screens/voice');
  await mkdir(folder, { recursive: true });
  await page.screenshot({ path: path.join(folder, name), fullPage: true });
}

async function regressionScreenshot(page: Page, name: string) {
  const folder = process.env.RDP_VOICE_REGRESSION_SCREENSHOTS_DIR;
  if (!folder) return;
  await mkdir(folder, { recursive: true });
  await writeFile(path.join(folder, name), await page.screenshot({ fullPage: false }), { flag: 'wx' });
}

const openTyping = (page: Page) => page.getByRole('button', { name: '文字で入力', exact: true }).click();

async function openAudioOptions(page: Page) {
  const options = page.locator('.voice-options');
  await expect(options).toBeVisible();
  if (await options.getAttribute('open') === null) await options.getByLabel('返答の音声', { exact: true }).click();
}

test('音の間隔は同意した録音の未編集送信に対応する返答だけに使う', async ({ page, request }) => {
  await localSpeechBoundary(page, { acousticPacing: true });
  const survey = await seed(request);
  // The causal audio flow does not need a software-rendered avatar. Separate tests cover VRM playback.
  await enter(page, survey.id, 'local', 'browser', 'off');
  const choice = page.getByLabel('話す間に合わせて返答の読み上げを調整する（任意）');
  const microphone = page.getByRole('button', { name: 'マイクで入力', exact: true });
  const draft = page.getByLabel('体験や感想', { exact: true });
  const writes: string[][] = [];
  page.on('request', outgoing => {
    if (outgoing.method() === 'POST' && /\/api\/conversations\/[^/]+\/messages$/.test(new URL(outgoing.url()).pathname)) {
      writes.push(Object.keys(outgoing.postDataJSON()).sort());
    }
  });

  const stopRecording = async (record: number, analysisEnabled: boolean) => {
    await expect(page.getByRole('button', { name: '聞き取りを終了', exact: true })).toBeVisible();
    if (analysisEnabled) {
      expect(await page.evaluate(() => (window as any).__localVoice.sampleRecording())).toBe(52);
    }
    await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
    await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(record + 1);
  };
  const resolveTranscript = async (record: number, text: string) => {
    await page.evaluate(({ record, text }) => (window as any).__localVoice.transcriptions[record].resolve(text), { record, text });
  };
  const sendAndRead = async (rate: number) => {
    const spokenCount = await page.evaluate(() => (window as any).__localVoice.nativeSpoken.length);
    await page.getByRole('button', { name: '送る', exact: true }).click();
    await openAudioOptions(page);
    await page.getByRole('button', { name: '直近の返答を読み上げる' }).click();
    await expect.poll(() => page.evaluate(index => (window as any).__localVoice.nativeSpoken[index]?.rate, spokenCount)).toBe(rate);
    await page.getByRole('button', { name: '読み上げ停止', exact: true }).click();
  };

  await expect(choice).not.toBeVisible();
  await openAudioOptions(page);
  await page.getByText('読み上げの調整', { exact: true }).click();
  await expect(choice).not.toBeChecked();
  await choice.check();
  await microphone.click();
  await expect(choice).not.toBeVisible();
  const positive = '展望台からの景色はよかったです。';
  await stopRecording(0, true);
  await resolveTranscript(0, positive);
  await expect(draft).toHaveValue(positive);
  await sendAndRead(.94);

  const concern = '案内板が少し見づらかったです。';
  await microphone.click();
  await stopRecording(1, true);
  await resolveTranscript(1, concern);
  await expect(draft).toHaveValue(concern);
  await draft.fill('案内板が見づらかったです。');
  await draft.fill(concern);
  await sendAndRead(1);

  await microphone.click();
  await stopRecording(2, true);
  await page.getByRole('button', { name: 'キャンセル', exact: true }).click();
  expect(await page.evaluate(() => (window as any).__localVoice.transcriptions[2].signal.aborted)).toBe(true);
  await resolveTranscript(2, '取り消した録音です。');
  await expect(draft).toHaveCount(0);
  await openTyping(page);
  await draft.fill('取消後は文字で入力します。');
  await sendAndRead(1);

  await page.getByRole('button', { name: '終了', exact: true }).click();
  await page.getByRole('button', { name: '次の方へ', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await openAudioOptions(page);
  await page.getByText('読み上げの調整', { exact: true }).click();
  await expect(choice).not.toBeChecked();
  await microphone.click();
  const nextVisitor = '休憩所でゆっくり過ごせました。';
  await stopRecording(3, false);
  await resolveTranscript(3, nextVisitor);
  await expect(draft).toHaveValue(nextVisitor);
  await sendAndRead(1);
  expect(await page.evaluate(() => (window as any).__localVoice.acousticContexts)).toBe(3);
  expect(writes).toEqual(Array.from({ length: 4 }, () => ['client_message_id', 'text']));
});

test('音声処理中は会話操作を止め、取消後も下書きを送信できる', async ({ page, request }) => {
  await localSpeechBoundary(page);
  const survey = await seed(request);
  await enter(page, survey.id);
  const draft = page.getByLabel('体験や感想', { exact: true });
  await openTyping(page);
  const send = page.getByRole('button', { name: '送る', exact: true });
  const finish = page.getByRole('button', { name: '終了', exact: true });
  const example = page.getByRole('button', { name: 'この会話例を入力', exact: true });
  const microphone = page.getByRole('button', { name: 'マイクで入力', exact: true });
  const cancel = page.getByRole('button', { name: 'キャンセル', exact: true });
  const voiceStatus = page.locator('.voice-status');
  const writes: string[] = [];
  page.on('request', outgoing => {
    const pathname = new URL(outgoing.url()).pathname;
    if (outgoing.method() === 'POST' && /\/api\/conversations\/[^/]+\/(messages|close)/.test(pathname)) writes.push(pathname);
  });
  // The server saves the real synthetic turn. The response double exposes the
  // retry control for this test without causing a model or transport failure.
  await page.route('**/api/conversations/*/messages', async route => {
    const response = await route.fetch();
    const conversation = await response.json();
    const visitorMessage = conversation.messages?.find((message: { role: string }) => message.role === 'user');
    if (visitorMessage) {
      visitorMessage.reply_state = 'failed';
      visitorMessage.reply_attempts = 1;
      visitorMessage.reply_error = '模擬確認用の返答エラーです。';
    }
    await route.fulfill({ response, json: conversation });
  });
  await page.getByLabel('開発用の架空会話で試す', { exact: true }).click();
  await page.getByLabel('架空会話を選択', { exact: true }).selectOption('event_attributes');
  await draft.fill('手入力した下書きを残します。');
  await expect(example).toBeEnabled();
  await microphone.click();
  await expect(voiceStatus).toContainText('聞き取り中');
  await regressionScreenshot(page, 'recording-with-draft-mock.png');
  await expect(send).toBeDisabled({ timeout: 2500 });
  await expect(example).toBeDisabled();
  await expect(draft).toBeEditable();
  await draft.press('Control+Enter');
  await expect(voiceStatus).toContainText('聞き取り中');
  expect(writes).toHaveLength(0);

  await draft.fill('聞き取り中も編集した下書きです。');
  await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(1);
  await expect(voiceStatus).toContainText('文字にしています');
  await regressionScreenshot(page, 'transcribing-with-draft-mock.png');
  await expect(send).toBeDisabled();
  await expect(example).toBeDisabled();
  await draft.press('Control+Enter');
  await expect(voiceStatus).toContainText('文字にしています');
  expect(writes).toHaveLength(0);
  await cancel.click();
  expect(await page.evaluate(() => (window as any).__localVoice.transcriptions[0].signal.aborted)).toBeTruthy();
  await page.evaluate(() => (window as any).__localVoice.transcriptions[0].resolve('取り消し後の遅い結果'));
  await expect(draft).toHaveValue('聞き取り中も編集した下書きです。');
  await expect(send).toBeEnabled();
  await send.click();
  await expect(draft).toHaveCount(0);
  expect(writes).toHaveLength(1);

  const retry = page.getByRole('button', { name: '返答をもう一度準備', exact: true });
  await expect(retry).toBeEnabled();
  await expect(finish).toBeEnabled();
  await microphone.click();
  await expect(voiceStatus).toContainText('聞き取り中');
  await expect(draft).toHaveCount(0);
  await expect(finish).toBeDisabled();
  await expect(retry).toBeDisabled();
  expect(writes).toHaveLength(1);
  await cancel.click();
  await expect(retry).toBeEnabled();
  await finish.click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
  expect(writes).toHaveLength(2);
});

test('文字入力を選ぶと、マイクを起動せず下書き欄にフォーカスする', async ({ page, request }) => {
  await localSpeechBoundary(page);
  const survey = await seed(request);
  await enter(page, survey.id);
  const draft = page.getByLabel('体験や感想', { exact: true });
  await page.getByRole('button', { name: '文字で入力', exact: true }).press('Enter');
  await regressionScreenshot(page, 'direct-to-text-mock.png');
  await expect(draft).toBeFocused({ timeout: 2500 });
  await page.keyboard.insertText('文字で体験を伝えます。');
  await expect(draft).toHaveValue('文字で体験を伝えます。');
  expect(await page.evaluate(() => (window as any).__localVoice.streams.length)).toBe(0);
});

test('権限拒否・空録音・30秒上限でも、手入力した下書きから再開できる', async ({ page, request }) => {
  await localSpeechBoundary(page);
  const survey = await seed(request);
  await enter(page, survey.id);
  const draft = page.getByLabel('体験や感想', { exact: true });
  await openTyping(page);
  const microphone = page.getByRole('button', { name: 'マイクで入力', exact: true });
  const warning = page.locator('.voice-error');
  const status = page.locator('.voice-status');
  const transcriptCount = () => page.evaluate(() => (window as any).__localVoice.transcriptions.length);
  const original = '音声に切り替えても残す下書きです。';
  await draft.fill(original);

  await test.step('ブラウザがマイク許可を拒否する', async () => {
    await page.evaluate(() => { (window as any).__localVoice.permissionDenied = true; });
    await microphone.click();
    await expect(warning).toContainText('マイクの利用が許可されていません');
    await expect(draft).toHaveValue(original);
    expect(await transcriptCount()).toBe(0);
  });

  await test.step('録音データが空のときは認識要求を出さない', async () => {
    await page.evaluate(() => {
      const voice = (window as any).__localVoice;
      voice.permissionDenied = false;
      voice.emptyAudio = true;
    });
    await microphone.click();
    await expect(status).toContainText('聞き取り中');
    await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
    await expect(warning).toContainText('録音できた音声がありません');
    await expect(draft).toHaveValue(original);
    expect(await transcriptCount()).toBe(0);
  });

  await test.step('30秒の上限で録音が終わり、空の認識結果は下書きに足さない', async () => {
    await page.evaluate(() => { (window as any).__localVoice.emptyAudio = false; });
    await page.clock.install();
    await microphone.click();
    await expect(status).toContainText('聞き取り中');
    await page.clock.fastForward(30000);
    await expect.poll(transcriptCount).toBe(1);
    await expect(status).toContainText('文字にしています');
    await page.evaluate(() => (window as any).__localVoice.transcriptions[0].resolve(''));
    await expect(warning).toContainText('声を認識できませんでした');
    await expect(draft).toHaveValue(original);
    await expect(page.getByRole('button', { name: '送る', exact: true })).toBeEnabled();
    await expect(page.getByRole('log')).toHaveCount(0);
  });
});

test('ローカル録音はPTT解除と遅い権限・認識を取消し、確定結果だけを編集後に送信する', async ({ page, request }) => {
  await localSpeechBoundary(page); const s = await seed(request); await enter(page, s.id, 'local', 'browser', false, 'toggle', 'auto');
  const input = page.getByLabel('体験や感想', { exact: true });
  await openTyping(page);
  let sent = 0; page.on('request', outgoing => { if (/\/api\/conversations\/[^/]+\/messages$/.test(outgoing.url()) && outgoing.method() === 'POST') sent += 1; });
  await input.fill('手入力の下書き');
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('聞き取り中');
  await expect(page.getByLabel('読み上げの方式', { exact: true })).toHaveCount(0);
  await expect(page.getByLabel('返答を読み上げる', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: 'キャンセル', exact: true }).click();
  expect(await page.evaluate(() => (window as any).__localVoice.recordStarts)).toBe(1);

  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('聞き取り中');
  await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(1);
  expect(await page.evaluate(() => (window as any).__localVoice.transcriptions[0].language)).toBe('auto');
  await page.evaluate(() => (window as any).__localVoice.transcriptions[0].resolve('展望台からの景色が良かったです。'));
  const recognized = page.getByRole('group', { name: '聞き取った内容' });
  await expect(recognized).toContainText('展望台からの景色が良かったです。');
  await expect(input).toHaveValue('手入力の下書き');
  await expect(page.getByRole('button', { name: '送る' })).toBeDisabled();
  await recognized.getByRole('button', { name: '下書きに追加' }).click();
  await expect(input).toHaveValue('手入力の下書き\n展望台からの景色が良かったです。');
  expect(sent).toBe(0);
  await screenshot(page, 'local-stt-editable-draft-mock.png');

  const rerecord = page.getByRole('button', { name: 'マイクで入力', exact: true });
  await rerecord.hover();
  await expect(page.locator('.visitor-icon-tooltip').getByText('録り直す', { exact: true })).toBeVisible();
  await expect(page.locator('.visitor-draft-footer').getByRole('button', { name: 'マイクで入力', exact: true })).toBeVisible();
  await expect(page.getByLabel('返答の音声', { exact: true })).toHaveCount(0);
  await rerecord.click();
  await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(2);
  await page.getByRole('button', { name: 'キャンセル', exact: true }).click();
  expect(await page.evaluate(() => (window as any).__localVoice.transcriptions[1].signal.aborted)).toBeTruthy();
  await page.evaluate(() => (window as any).__localVoice.transcriptions[1].resolve('キャンセル後の遅い結果'));
  await expect(input).toHaveValue('手入力の下書き\n展望台からの景色が良かったです。');
  for (const [index, action, expected] of [
    [2, '聞き取った内容を破棄', '手入力の下書き\n展望台からの景色が良かったです。'],
    [3, '下書きと置き換え', '景色が綺麗です。'],
  ] as const) {
    await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
    await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
    await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(index + 1);
    await page.evaluate(index => (window as any).__localVoice.transcriptions[index].resolve('景色が綺麗です。'), index);
    await recognized.getByRole('button', { name: action, exact: true }).click();
    await expect(input).toHaveValue(expected);
  }
  await input.fill('');
  await expect(input).toBeVisible();
  await expect(page.getByRole('button', { name: '送る', exact: true })).toBeDisabled();
  await input.fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(input).toHaveCount(0); expect(sent).toBe(1);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
});

test('VOICEVOXは動的話者と文順序を守り、再生時刻で母音同期し、新しい入力で停止する', async ({ page, request }) => {
  await localSpeechBoundary(page); const s = await seed(request); await enter(page, s.id, 'local', 'voicevox', true);
  await openAudioOptions(page);
  await expect(page.locator('.voice-options .voice-credit')).toHaveText('VOICEVOX:架空ガイド音声（模擬）');
  await page.getByRole('button', { name: '直近の返答を読み上げる', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(1);
  expect(await page.evaluate(() => (window as any).__localVoice.syntheses[0].request.speaker_id)).toBe(17);
  await page.evaluate(() => (window as any).__localVoice.syntheses[0].resolve());
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(2);
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.audios.length)).toBe(1);
  await page.evaluate(() => { (window as any).__localVoice.audios[0].currentTime = .15; });
  await expect(page.locator('.voice-status')).toContainText('返答を読み上げています');
  await expect(page.getByRole('group', { name: '読み上げの操作' }).locator('.voice-credit')).toBeVisible();
  await expect(page.locator('.avatar-panel[data-lip-mode]')).toHaveAttribute('data-lip-mode', 'vowels');
  await page.evaluate(() => (window as any).__localVoice.audios[0].waitForData());
  await expect(page.locator('.voice-status')).toContainText('読み上げを準備しています');
  await expect(page.locator('.avatar-panel[data-lip-mode]')).toHaveAttribute('data-lip-mode', 'none');
  await page.evaluate(() => { const audio = (window as any).__localVoice.audios[0]; audio.currentTime = .45; return audio.play(); });
  await expect(page.locator('.voice-status')).toContainText('返答を読み上げています');
  await page.getByRole('button', { name: '読み上げを一時停止', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('読み上げを一時停止しています');
  await expect(page.locator('.avatar-panel[data-lip-mode]')).toHaveAttribute('data-lip-mode', 'none');
  await screenshot(page, 'voice-paused-mock.png');
  await page.getByRole('button', { name: '読み上げを再開', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('返答を読み上げています');
  const stage = await page.locator('.visitor-stage').boundingBox();
  const caption = await page.locator('.visitor-caption').boundingBox();
  expect(stage).not.toBeNull();
  expect(caption).not.toBeNull();
  expect(stage!.width).toBeGreaterThan(700);
  expect(caption!.y).toBeGreaterThan(stage!.y);
  await page.evaluate(() => (window as any).__localVoice.syntheses[1].resolve());
  expect(await page.evaluate(() => (window as any).__localVoice.audios.length)).toBe(1);
  await screenshot(page, 'voicevox-vowel-playback-mock.png');
  await page.setViewportSize({ width: 820, height: 1100 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await screenshot(page, 'voice-tablet-mock.png');
  await page.setViewportSize({ width: 1440, height: 1000 });
  const firstClip = await page.evaluate(() => (window as any).__localVoice.audios[0].src);
  await page.evaluate(() => (window as any).__localVoice.audios[0].finish());
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.audios[0].src)).not.toBe(firstClip);
  expect(await page.evaluate(() => (window as any).__localVoice.audios.length)).toBe(1);
  await page.evaluate(() => { const s = (window as any).__localVoice; s.latePlaying = s.audios[0].onplaying; });
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('聞き取り中');
  await expect(page.getByRole('button', { name: '読み上げ停止', exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).__localVoice.pauses)).toBeGreaterThan(0);
  await page.evaluate(() => (window as any).__localVoice.latePlaying());
  await expect(page.locator('.voice-status')).toContainText('聞き取り中');
  await expect(page.locator('.avatar-panel[data-lip-mode]')).toHaveAttribute('data-lip-mode', 'none');
});

test('別端末の音声はMP4をサーバーへ送り、タップでVOICEVOXを再生し、失敗時は文字で続ける', async ({ page, request }) => {
  await localSpeechBoundary(page, { serverAudio: true, safariMP4: true, blockAutoplay: true });
  const uploads: { mime: string | null; origin: string | null }[] = [];
  await page.route('**/api/speech/transcribe', async route => {
    const upload = route.request();
    uploads.push({
      mime: await upload.headerValue('Content-Type'),
      origin: await upload.headerValue('Origin'),
    });
    await route.fulfill({ json: { text: '展望台からの景色がきれいでした。' } });
  });
  const survey = await seed(request);
  await page.goto(`/visit/${survey.id}`);
  await expect(page.locator('#visitor-save-notice')).toContainText('送った発言を保存し、職員が読みます。');
  const recordingNotice = page.getByText('マイクの音声は施設のサーバーで文字にし、録音は残しません。');
  await expect(recordingNotice).not.toBeVisible();
  await page.getByText('会話と保存について', { exact: true }).click();
  await expect(recordingNotice).toBeVisible();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  // A fresh visitor page has no prior Admin Device configuration.
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await page.getByRole('button', { name: '聞き取りを終了', exact: true }).click();
  await expect.poll(() => uploads).toEqual([{ mime: 'audio/mp4', origin: new URL(page.url()).origin }]);
  expect(await page.evaluate(() => {
    const state = (window as any).__localVoice;
    return { bytes: state.transcriptions[0]?.body.size, browser: state.browserStarts };
  })).toEqual({ bytes: 4, browser: 0 });
  const text = page.getByLabel('体験や感想', { exact: true });
  await expect(text).toHaveValue('展望台からの景色がきれいでした。');
  await text.fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await openAudioOptions(page);
  await page.getByRole('button', { name: '直近の返答を読み上げる', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBeGreaterThan(0);
  await page.evaluate(() => (window as any).__localVoice.syntheses[0].resolve());
  await expect(page.getByRole('button', { name: '読み上げを再生', exact: true })).toBeVisible();
  const generated = await page.evaluate(() => (window as any).__localVoice.syntheses.length);
  await page.getByRole('button', { name: '読み上げを再生', exact: true }).click();
  await expect(page.locator('.voice-status')).toContainText('返答を読み上げています');
  expect(await page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(generated);
  await page.getByRole('button', { name: '読み上げ停止', exact: true }).click();
  await openAudioOptions(page);
  await page.getByRole('button', { name: '直近の返答を読み上げる', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBeGreaterThan(generated);
  await page.evaluate(index => (window as any).__localVoice.syntheses[index].fail(), generated);
  await expect(page.locator('.voice-error')).toContainText('返答は文字で確認できます');
  expect(await page.evaluate(() => (window as any).__localVoice.nativeSpoken.length)).toBe(0);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
});

test('VOICEVOX途中失敗のブラウザ切替は、既に再生した文を繰り返さない', async ({ page, request }) => {
  await localSpeechBoundary(page); const s = await seed(request); await enter(page, s.id, 'local', 'voicevox');
  await openAudioOptions(page);
  await page.getByRole('button', { name: '直近の返答を読み上げる', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(1);
  await page.evaluate(() => (window as any).__localVoice.syntheses[0].resolve());
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(2);
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.audios.length)).toBe(1);
  await page.evaluate(() => (window as any).__localVoice.syntheses[1].fail());
  expect(await page.evaluate(() => (window as any).__localVoice.nativeSpoken.length)).toBe(0);
  await page.evaluate(() => (window as any).__localVoice.audios[0].finish());
  await expect(page.getByLabel('読み上げの方式', { exact: true })).toHaveCount(0);
  await expect(page.locator('.voice-error')).toContainText('残りをブラウザで読み上げます');
  const heard = await page.evaluate(() => { const s = (window as any).__localVoice; return { first: s.syntheses[0].request.text, remaining: s.syntheses[1].request.text, spoken: s.nativeSpoken.map((u: any) => u.text) }; });
  expect(heard.spoken).toEqual([heard.remaining]); expect(heard.spoken[0]).not.toContain(heard.first);
  await page.getByRole('button', { name: '読み上げ停止', exact: true }).click();
  await expect(page.locator('.voice-status')).toBeEmpty();

  // A terminal engine failure must also recover when native speech is unavailable.
  await page.evaluate(() => Object.defineProperty(window, 'speechSynthesis', { configurable: true, value: undefined }));
  await openAudioOptions(page);
  await page.getByLabel('返答を読み上げる', { exact: true }).check();
  await page.getByRole('button', { name: '直近の返答を読み上げる', exact: true }).click();
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.syntheses.length)).toBe(3);
  await page.evaluate(() => (window as any).__localVoice.syntheses[2].fail());
  await expect(page.locator('.voice-status')).toBeEmpty();
  await expect(page.locator('.voice-error')).toContainText('返答は文字で確認できます');
  await openTyping(page);
  await expect(page.getByLabel('体験や感想', { exact: true })).toBeEnabled();
  await page.goBack();
  await expect(page.getByLabel('読み上げの方式', { exact: true })).toHaveValue('voicevox');
});

test('押して話す方式では、解除後の遅いマイク許可と取消後の認識を破棄する', async ({ page, request }) => {
  await localSpeechBoundary(page); const s = await seed(request); await enter(page, s.id, 'local', 'browser', false, 'hold');
  const hold=page.getByRole('button', { name: '押している間話す', exact: true });
  const input=page.getByLabel('体験や感想', { exact: true });
  await openTyping(page);
  await input.fill('残す下書き');
  expect(await page.evaluate(()=>(window as any).__localVoice.recordStarts)).toBe(0);
  await page.evaluate(() => { (window as any).__localVoice.deferPermission = true; });
  await hold.press('Space');await expect(page.locator('.voice-controls')).toHaveAttribute('data-voice-state', 'idle');
  await page.evaluate(() => (window as any).__localVoice.permissions[0]());
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.trackStops)).toBe(1);
  expect(await page.evaluate(() => (window as any).__localVoice.recordStarts)).toBe(0);
  await page.evaluate(() => { (window as any).__localVoice.deferPermission = false; });
  await hold.focus();await page.keyboard.down('Space');await expect(page.locator('.voice-status')).toContainText('聞き取り中');await page.keyboard.up('Space');
  await expect.poll(() => page.evaluate(() => (window as any).__localVoice.transcriptions.length)).toBe(1);
  await page.getByRole('button',{name:'キャンセル',exact:true}).click();
  expect(await page.evaluate(() => (window as any).__localVoice.transcriptions[0].signal.aborted)).toBeTruthy();
  await page.evaluate(() => (window as any).__localVoice.transcriptions[0].resolve('取消後の文字'));
  await expect(input).toHaveValue('残す下書き');
});
