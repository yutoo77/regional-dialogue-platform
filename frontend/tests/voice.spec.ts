import { test, expect, type APIRequestContext, type Page } from '@playwright/test';

async function survey(request: APIRequestContext) {
  const created = await request.post('/api/surveys', { data: {
    title: '架空・音声画面の確認', purpose: '来訪者の体験を原文に遡って確認する。',
    collection_targets: '意見、場所、分類', reference_material: '',
  } });
  expect(created.ok()).toBeTruthy();
  const s = await created.json();
  const proposed = await (await request.post(`/api/surveys/${s.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${proposed.id}/confirm`)).ok()).toBeTruthy();
  return s;
}

/** Tests browser-boundary events; they do not claim real microphone or audible output. */
async function fakeSpeech(page: Page) {
  await page.addInitScript(() => {
    const state = { starts: 0, stops: 0, aborts: 0, canceled: 0, deferStart: false, paused: false, instances: [] as any[], spoken: [] as any[] };
    class Recognition {
      lang = ''; continuous = false; interimResults = false; maxAlternatives = 1;
      onstart: null | (() => void) = null;
      onresult: null | ((event: unknown) => void) = null;
      onend: null | (() => void) = null;
      onerror: null | ((event: unknown) => void) = null;
      constructor() { state.instances.push(this); }
      start() { state.starts += 1; this.onstart?.(); }
      stop() { state.stops += 1; this.onend?.(); }
      abort() { state.aborts += 1; this.onend?.(); }
    }
    class Utterance {
      lang = ''; rate = 1; voice = null; onstart: null | (() => void) = null;
      onend: null | (() => void) = null; onerror: null | ((event: unknown) => void) = null;
      constructor(public text: string) {}
    }
    const host = window as any;
    host.__speechTest = state;
    host.SpeechRecognition = Recognition;
    host.SpeechSynthesisUtterance = Utterance;
    Object.defineProperty(host, 'speechSynthesis', { configurable: true, value: {
      cancel() { state.canceled += 1; },
      get paused() { return state.paused; },
      pause() { state.paused = true; },
      resume() { state.paused = false; },
      getVoices() { return [{ name: '架空のローカル音声', lang: 'ja-JP', localService: true }]; },
      speak(utterance: any) { state.spoken.push(utterance); if (!state.deferStart && !state.paused) utterance.onstart?.(); },
    } });
  });
}

test('操作名はアイコンに触れたときだけ表示し、キーボードで音声の設定を開閉できる', async ({ page, request }) => {
  await fakeSpeech(page);
  const s = await survey(request);
  await enter(page, s.id);
  const microphone = page.getByRole('button', { name: 'マイクで入力', exact: true });
  const typing = page.getByRole('button', { name: '文字で入力', exact: true });
  const audio = page.getByLabel('返答の音声', { exact: true });
  const hint = page.locator('.visitor-icon-tooltip');

  await expect(hint).toHaveCount(0);
  await microphone.hover();
  await expect(hint.getByText('話す', { exact: true })).toBeVisible();
  await page.mouse.move(0, 0);
  await expect(hint).toHaveCount(0);
  await microphone.focus();
  await page.keyboard.press('Tab');
  await expect(typing).toBeFocused();
  await expect(hint.getByText('文字で入力', { exact: true })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(typing).toBeFocused();
  await expect(hint).toHaveCount(0);
  await page.keyboard.press('Tab');
  await expect(audio).toBeFocused();
  await expect(hint.getByText('返答の音声', { exact: true })).toBeVisible();
  await page.keyboard.press('Enter');
  const autoRead = page.getByLabel('返答を読み上げる', { exact: true });
  await expect(autoRead).toBeVisible();
  await expect(hint.getByText('返答の音声', { exact: true })).not.toBeVisible();
  await autoRead.press('Escape');
  await expect(audio).toBeFocused();
  await expect(autoRead).not.toBeVisible();
});

test('一時停止から停止した後は再読でき、開始イベントのない音声は文字へ復帰する', async ({ page, request }) => {
  await fakeSpeech(page);
  await page.clock.install();
  const s = await survey(request);
  await enter(page, s.id);
  const replay = page.getByRole('button', { name: '直近の返答を読み上げる', exact: true });
  const stop = page.getByRole('button', { name: '読み上げ停止', exact: true });
  const status = page.locator('.voice-status');
  await expect(replay).not.toBeVisible();
  await openAudioOptions(page);
  await page.getByLabel('返答を読み上げる', { exact: true }).press('Escape');
  await expect(replay).not.toBeVisible();
  await expect(page.locator('.voice-options > summary')).toBeFocused();
  await openAudioOptions(page);
  await replay.click();
  await expect(status).toContainText('返答を読み上げています');
  await expect(page.getByLabel('返答の音声', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '読み上げを一時停止', exact: true }).click();
  await expect(status).toContainText('読み上げを一時停止しています');
  await stop.click();
  await openAudioOptions(page);
  await replay.click();
  await expect(status).toContainText('返答を読み上げています');
  await stop.click();

  await page.evaluate(() => { (window as any).__speechTest.deferStart = true; });
  await openAudioOptions(page);
  await replay.click();
  await expect(status).toContainText('読み上げを準備しています');
  await page.clock.fastForward(10_500);
  await expect(page.locator('.voice-error')).toContainText('返答は画面の文字で確認できます');
  await expect(stop).toHaveCount(0);
  await openTyping(page);
  await expect(page.getByLabel('体験や感想')).toBeEnabled();
  await expect(page.locator('.visitor-caption .visitor-line')).toBeVisible();
});

async function enter(page: Page, id: string) {
  await page.goto(`/visit/${id}`);
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await expect(page.getByRole('button', { name: '文字で入力', exact: true })).toBeVisible();
  await expect(page.getByLabel('体験や感想', { exact: true })).toHaveCount(0);
}

const openTyping = (page: Page) => page.getByRole('button', { name: '文字で入力', exact: true }).click();

async function openAudioOptions(page: Page) {
  const options = page.locator('.voice-options');
  await expect(options).toBeVisible();
  if (await options.getAttribute('open') === null) await options.locator('summary').click();
}

test('マイク許可の拒否と無音での聞き取り上限から、下書きを保って文字入力に戻れる', async ({ page, request }) => {
  await fakeSpeech(page);
  await page.clock.install();
  const s = await survey(request);
  await page.goto(`/admin/device?survey_id=${s.id}`);
  const language = page.getByLabel('音声入力の言語', { exact: true });
  await expect(language.getByRole('option', { name: '自動検出' })).toHaveCount(0);
  await language.selectOption('en');
  await page.getByRole('button', { name: '来訪者画面を開く', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  const draft = page.getByLabel('体験や感想', { exact: true });
  const microphone = page.getByRole('button', { name: 'マイクで入力', exact: true });
  const error = page.locator('.voice-error');
  await openTyping(page);
  await draft.fill('展望台からの景色が良かったです。');
  await microphone.click();
  expect(await page.evaluate(() => (window as any).__speechTest.instances.at(-1).lang)).toBe('en-US');
  await page.evaluate(() => (window as any).__speechTest.instances.at(-1).onerror({ error: 'not-allowed' }));
  await expect(error).toContainText('マイクの利用が許可されていません');
  await expect(draft).toHaveValue('展望台からの景色が良かったです。');
  await expect(draft).toBeEditable();

  await microphone.click();
  await expect(page.locator('.voice-status')).toContainText('聞き取り中');
  await page.clock.fastForward(30_100);
  await expect(error).toContainText('声を聞き取れませんでした');
  expect(await page.evaluate(() => (window as any).__speechTest.stops)).toBe(1);
  await expect(draft).toHaveValue('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.locator('.visitor-caption .visitor-line')).toHaveAttribute('data-message-id', /.+/);
  await expect(page.getByRole('log')).toHaveCount(0);
  const saved = await (await request.get(`/api/conversations?survey_id=${s.id}`)).json();
  expect(saved[0].messages.filter((message: { role: string }) => message.role === 'user').map((message: { text: string }) => message.text)).toEqual(['展望台からの景色が良かったです。']);
});

test('開始前に音声の扱いを表示し、マイクは1回で開始して下書きと変換を守る', async ({ page, request }) => {
  let sentMessages = 0;
  page.on('request', outgoing => { if (outgoing.method() === 'POST' && /\/api\/conversations\/[^/]+\/messages$/.test(outgoing.url())) sentMessages += 1; });
  await fakeSpeech(page);
  const s = await survey(request);
  await page.goto(`/visit/${s.id}`);
  await expect(page.locator('#visitor-save-notice')).toContainText('音声がブラウザの提供元に送られる場合があります。');
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  const input = page.getByLabel('体験や感想', { exact: true });
  await openTyping(page);
  await input.fill('手入力の下書き');
  expect(await page.evaluate(() => (window as any).__speechTest.starts)).toBe(0);
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await expect(page.getByText('聞き取り中', { exact: true })).toBeVisible();
  expect(await page.evaluate(() => (window as any).__speechTest.starts)).toBe(1);
  await page.evaluate(() => (window as any).__speechTest.instances.at(-1).onresult({ resultIndex: 0,
    results: [{ isFinal: false, length: 1, 0: { transcript: '途中の文字' } }] }));
  await expect(input).toHaveValue('手入力の下書き');
  await expect(page.locator('.voice-interim')).toContainText('途中の文字');
  for (let repeat = 0; repeat < 2; repeat += 1) {
    await page.evaluate(() => (window as any).__speechTest.instances.at(-1).onresult({ resultIndex: 0,
      results: [{ isFinal: true, length: 1, 0: { transcript: '景色は良かったです。' } }] }));
  }
  await expect(input).toHaveValue('手入力の下書き');
  expect(sentMessages).toBe(0);
  await input.dispatchEvent('compositionstart');
  await input.fill('手入力の下書き\n文字を変換中');
  await page.evaluate(() => (window as any).__speechTest.instances.at(-1).onresult({ resultIndex: 1,
    results: [{ isFinal: true, length: 1, 0: { transcript: '景色は良かったです。' } },
      { isFinal: true, length: 1, 0: { transcript: 'ゴミがありました。' } }] }));
  await expect(input).not.toHaveValue(/ゴミ/);
  await page.evaluate(() => (window as any).__speechTest.instances.at(-1).onerror({ error: 'network' }));
  await expect(page.locator('.voice-error')).toContainText('接続できません');
  const captured = page.getByRole('group', { name: '聞き取った内容' });
  await expect(captured).toHaveCount(0);
  await input.dispatchEvent('compositionend');
  await expect(captured).toContainText('景色は良かったです。ゴミがありました。');
  await expect(input).toHaveValue('手入力の下書き\n文字を変換中');
  await expect(page.getByRole('button', { name: '送る' })).toBeDisabled();
  await captured.getByRole('button', { name: '下書きに追加' }).click();
  await expect(input).toHaveValue('手入力の下書き\n文字を変換中\n景色は良かったです。ゴミがありました。');
  await input.fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await page.evaluate(() => {
    const host = window as any;
    host.__lateRecognitionResult = host.__speechTest.instances.at(-1).onresult;
  });
  await page.getByRole('button', { name: 'キャンセル', exact: true }).click();
  await page.evaluate(() => (window as any).__lateRecognitionResult({ resultIndex: 0,
    results: [{ isFinal: true, length: 1, 0: { transcript: 'キャンセル後の文字' } }] }));
  await expect(input).toHaveValue('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(input).toHaveCount(0);
  expect(sentMessages).toBe(1);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
  await page.evaluate(() => (window as any).__lateRecognitionResult({ resultIndex: 0,
    results: [{ isFinal: true, length: 1, 0: { transcript: '終了後の文字' } }] }));
  await expect(page.locator('.visitor-complete')).not.toContainText('終了後の文字');
});

test('読み上げは明示的に有効化した後の新しい返答のみで、停止や遅延イベントで再開しない', async ({ page, request }) => {
  await fakeSpeech(page);
  const s = await survey(request);
  await enter(page, s.id);
  expect(await page.evaluate(() => (window as any).__speechTest.spoken.length)).toBe(0);
  await openAudioOptions(page);
  await page.getByLabel('返答を読み上げる', { exact: true }).check();
  expect(await page.evaluate(() => (window as any).__speechTest.spoken.length)).toBe(0);
  await page.evaluate(() => { (window as any).__speechTest.deferStart = true; });
  await openTyping(page);
  await page.getByLabel('体験や感想', { exact: true }).fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.getByRole('button', { name: '読み上げ停止' })).toBeVisible();
  await expect(page.locator('.voice-status')).toContainText('読み上げを準備しています');
  await expect(page.locator('.voice-status')).not.toContainText('返答を読み上げています');
  expect(await page.evaluate(() => (window as any).__speechTest.spoken.length)).toBe(1);
  await page.evaluate(() => {
    const host = window as any;
    host.__lateSpeechStart = host.__speechTest.spoken.at(-1).onstart;
    host.__lateSpeechError = host.__speechTest.spoken.at(-1).onerror;
    host.__lateSpeechEnd = host.__speechTest.spoken.at(-1).onend;
  });
  await page.getByRole('button', { name: '読み上げ停止' }).click();
  await page.evaluate(() => {
    const host = window as any;
    host.__lateSpeechStart();
    host.__lateSpeechError({ error: 'network' });
    host.__lateSpeechEnd();
  });
  await expect(page.getByRole('button', { name: '読み上げ停止' })).toHaveCount(0);
  await expect(page.locator('.voice-error')).toHaveCount(0);
  expect(await page.evaluate(() => (window as any).__speechTest.spoken.length)).toBe(1);
  await openAudioOptions(page);
  await page.getByRole('button', { name: '直近の返答を読み上げる' }).click();
  await expect(page.locator('.voice-status')).toContainText('読み上げを準備しています');
  await page.evaluate(() => (window as any).__speechTest.spoken.at(-1).onstart());
  await expect(page.locator('.voice-status')).toContainText('返答を読み上げています');
  await expect(page.getByRole('button', { name: '読み上げ停止' })).toBeVisible();
  await page.getByRole('button', { name: 'マイクで入力', exact: true }).click();
  await expect(page.getByRole('button', { name: '聞き取りを終了' })).toBeVisible();
  await expect(page.getByRole('button', { name: '読み上げ停止' })).toHaveCount(0);
  await page.getByRole('button', { name: '聞き取りを終了' }).click();
  await expect(page.getByRole('button', { name: 'マイクで入力', exact: true })).toBeVisible();
  expect(await page.evaluate(() => (window as any).__speechTest.canceled)).toBeGreaterThan(0);
});

test('音声非対応の環境でも来訪者は文字で会話を終了できる', async ({ page, request }) => {
  await page.addInitScript(() => {
    const host = window as any;
    Object.defineProperty(host, 'SpeechRecognition', { configurable: true, value: undefined });
    Object.defineProperty(host, 'webkitSpeechRecognition', { configurable: true, value: undefined });
  });
  const s = await survey(request);
  await enter(page, s.id);
  await expect(page.getByRole('button', { name: 'マイクで入力', exact: true })).toBeDisabled();
  await expect(page.getByText('このブラウザでは音声入力を利用できません。文字でそのまま会話できます。')).toBeVisible();
  await openTyping(page);
  await page.getByLabel('体験や感想', { exact: true }).fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.getByLabel('体験や感想', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
});
