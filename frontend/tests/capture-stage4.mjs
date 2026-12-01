import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, expect } from '@playwright/test';

const [mode, sessionFile, output, searchMode] = process.argv.slice(2);
assert.ok(['compare', 'rehearsal', 'product', 'search', 'staff-review', 'consent'].includes(mode) && sessionFile && output);
const outputDir = path.resolve(output);
assert.ok(outputDir.split(path.sep).includes('.local'), 'Screenshots and recordings belong under .local');
const { base_url: baseURL, survey_id: surveyId, staff: credentials } = JSON.parse(await readFile(sessionFile, 'utf8'));
assert.match(baseURL, /^(?:http:\/\/127\.0\.0\.1|https:\/\/localhost):\d+$/);
assert.ok(!['8065', '8066'].includes(new URL(baseURL).port), 'Use an isolated RDP instance');
const caseName = surveyId === 'aonami-release' ? 'release_product.json' : 'stage4_product.json';
const scenarioPath = fileURLToPath(new URL(`../../evaluation/cases/${caseName}`, import.meta.url));
const fixture = JSON.parse(await readFile(scenarioPath, 'utf8'));
assert.equal(surveyId, fixture.facility);
const secure = baseURL.startsWith('https:');
const realModel = mode === 'product' || mode === 'search';
const recordMedia = mode === 'product' || mode === 'rehearsal';
if (realModel) assert.ok(process.env.RDP_STAGE4_REVIEW_APPROVAL, 'A separately approved rehearsal is required');
await mkdir(outputDir, { recursive: true });
const viewport = { width: 1440, height: 900 };
const check = expect.configure({ timeout: 20000 });
const fakeMic = process.env.RDP_STAGE4_FAKE_MIC;
const args = ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'];
if (fakeMic && recordMedia) args.push('--use-fake-device-for-media-stream', `--use-file-for-fake-audio-capture=${path.resolve(fakeMic)}`);
const browser = await chromium.launch({ channel: 'msedge', args });
const sessions = [];
const evidence = { mode, viewport, browser: 'Edge', origin: baseURL, steps: [], screenshots: [], recordings: [] };
const waiting = [];
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const region = (scope, name) => scope.getByRole('region', { name, exact: true });
const resultsUrl = (section = 'results', extras = {}) => `/admin/${section}?` + new URLSearchParams({ survey_id: surveyId, ...extras });
const visitorUrl = `/visit/${surveyId}`;
const pathname = response => new URL(response.url()).pathname;

async function json(response) {
  assert.ok(response.ok(), `${response.status()} ${pathname(response)}`);
  return response.json();
}

async function surface(name, size = viewport) {
  const context = await browser.newContext({ baseURL, ignoreHTTPSErrors: secure, locale: 'ja-JP', viewport: size,
    ...(recordMedia ? { recordVideo: { dir: outputDir, size } } : {}),
    ...(fakeMic && name.startsWith('visitor') ? { permissions: ['microphone'] } : {}) });
  await context.route('**/*', route => {
    const target = new URL(route.request().url());
    return target.protocol.startsWith('http') && target.origin !== baseURL ? route.abort() : route.continue();
  });
  const page = await context.newPage();
  sessions.push({ name, context, page });
  if (name.startsWith('visitor') && recordMedia) {
    let voiceCount = 0;
    page.on('response', response => {
      if (pathname(response) !== '/api/speech/synthesize') return;
      const sequence = ++voiceCount;
      waiting.push((async () => {
        const entry = { session: name, audio_response_at: Date.now(), status: response.status() };
        evidence.steps.push(entry);
        if (!response.ok()) return;
        const actual = await response.json();
        if (!actual.audio_base64) return;
        const file = `${name}-speech-${String(sequence).padStart(2, '0')}.wav`;
        await writeFile(path.join(outputDir, file), Buffer.from(actual.audio_base64, 'base64'));
        Object.assign(entry, { file, duration: actual.timing?.duration, vowel_count: actual.timing?.segments?.length });
      })().catch(() => {}));
    });
  }
  return { context, page };
}

async function staff(name, size) {
  const { context, page } = await surface(name, size);
  const login = await json(await context.request.post('/api/auth/login', { data: credentials, headers: { Origin: baseURL } }));
  assert.equal(login.account.role, 'admin');
  const headers = { Origin: baseURL, 'X-RDP-CSRF': login.csrf_token };
  const get = async route => json(await context.request.get(route));
  const change = async (method, route, data) => json(await context.request.fetch(route, { method, headers, data }));
  return { context, page, get, change };
}

async function capture(page, name) {
  await page.mouse.move(0, 0);
  await page.evaluate(() => document.fonts.ready);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), `${name} overflows`);
  const file = `${name}.png`;
  await page.screenshot({ path: path.join(outputDir, file), animations: 'disabled' });
  evidence.screenshots.push(file);
}

async function openVisitor(page, useLocalMicrophone = false) {
  if (useLocalMicrophone && !evidence.runtime.server_audio_only) {
    await json(await page.context().request.post('/api/auth/login', {
      headers: { Origin: baseURL }, data: credentials,
    }));
    await page.goto(resultsUrl('device'));
    const method = page.getByLabel('音声入力の方式', { exact: true });
    await method.selectOption('local');
    await button(page, '来訪者画面を開く').click();
    assert.equal(new URL(page.url()).pathname, visitorUrl);
  } else {
    await page.goto(visitorUrl);
  }
  await check(button(page, 'はじめる')).toBeEnabled();
  if (process.env.RDP_STAGE4_GUIDE_ASSET) {
    await check(page.locator('.vrm-stage canvas')).toBeVisible();
  }
}

async function begin(page) {
  const consent = page.getByRole('checkbox', { name: '会話の利用について確認し、同意します' });
  if (await consent.isVisible()) await consent.check();
  const started = page.waitForResponse(response => response.request().method() === 'POST' && pathname(response) === '/api/visitor/conversations');
  await button(page, 'はじめる').click();
  return json(await started);
}

const input = page => page.getByRole('textbox', { name: '体験や感想', exact: true });
async function composeText(page) {
  if (!(await input(page).isVisible())) await button(page, '文字で入力').click();
  await check(input(page)).toBeVisible();
}

async function transcribe(page) {
  await button(page, 'マイクで入力').click();
  const consent = button(page, '同意して聞き取りを開始');
  if (await consent.isVisible()) await consent.click();
  const stop = button(page, '聞き取りを終了');
  await check(stop).toBeVisible();
  // The fake device emits the approved synthetic WAV in real time.
  await new Promise(resolve => setTimeout(resolve, 8_000));
  const started = Date.now();
  const response = page.waitForResponse(r => pathname(r) === '/api/speech/transcribe', { timeout: 60_000 });
  await stop.click();
  const recognized = await json(await response);
  assert.ok(recognized.text?.trim(), 'Local STT returned no text');
  await check(input(page)).toHaveValue(recognized.text.trim());
  const visibleMs = Date.now() - started;
  await capture(page, '04-visitor-voice');
  evidence.steps.push({ input: 'synthetic microphone', recognized: recognized.text, visible_ms: visibleMs,
    performance: recognized.performance });
}

async function playReply(page) {
  await page.getByLabel('返答の音声', { exact: true }).click();
  const start = Date.now();
  await button(page, '直近の返答を読み上げる').click();
  const avatar = page.locator('.avatar-panel');
  await check(avatar).toHaveAttribute('data-lip-mode', 'vowels');
  evidence.steps.push({ output: 'VOICEVOX', lip_sync: 'vowels', playback_start_ms: Date.now() - start });
  await capture(page, '04b-visitor-playback');
  await check(avatar).not.toHaveAttribute('data-lip-mode', 'vowels', { timeout: 30_000 });
}

async function send(page, text, record = true) {
  await composeText(page);
  await input(page).fill(text);
  const response = page.waitForResponse(r => /\/api\/visitor\/conversations\/[^/]+\/messages$/.test(pathname(r)) && r.request().method() === 'POST', { timeout: 125000 });
  const sentAt = Date.now();
  await button(page, '送る').click();
  const saved = await json(await response);
  assert.equal(saved.messages.filter(row => row.role === 'user').at(-1).text, text);
  const reply = saved.messages.at(-1);
  assert.equal(reply.role, 'assistant', 'Saved, but reply failed. Stop this trial.');
  await check(page.locator('[data-message-id]').filter({ hasText: reply.text.slice(0, 12) }).first()).toBeVisible();
  if (record) evidence.steps.push({ text, reply: reply.text, route: reply.knowledge_route, retrieval: reply.knowledge_retrieval,
    documents: (reply.knowledge_references || []).map(row => ({ title: row.title, excerpt: row.excerpt })), visible_ms: Date.now() - sentAt });
  return saved;
}

async function finish(page) {
  const response = page.waitForResponse(r => /\/api\/visitor\/conversations\/[^/]+\/close$/.test(pathname(r)));
  const closedAt = Date.now();
  await button(page, '終了').click();
  const saved = await json(await response);
  await check(button(page, '次の方へ')).toBeVisible();
  return { closedAt, saved };
}

async function organized(admin, id) {
  const status = () => admin.get('/api/conversations/' + id).then(value => value.processing_status);
  await expect.poll(status, { timeout: 125000, intervals: [500, 1000, 2000] }).toBe('organized');
  return (await admin.get('/api/candidates?survey_id=' + surveyId)).filter(candidate => candidate.conversation_id === id);
}

async function guide(admin) {
  const guidePath = '/api/staff/visitor-guide';
  const settings = await admin.get(guidePath);
  const publication = await admin.get('/api/staff/visitor-discovery/' + surveyId);
  if (!publication.listed) await admin.change('PUT', '/api/staff/visitor-discovery/' + surveyId,
    { expected_revision: publication.revision, listed: true });
  const asset = process.env.RDP_STAGE4_GUIDE_ASSET;
  if (!asset && !recordMedia) return;
  const { version, ...profile } = settings.profile;
  await admin.change('PUT', guidePath, { expected_revision: settings.revision,
    profile: { ...profile, opening_text: 'こんにちは、しずくちゃんです。青波科学館で気づいたことを聞かせてください。' },
    presentation: { voice_mode: recordMedia ? 'voicevox' : 'device', ...(recordMedia ? { speaker_id: 2 } : {}),
      ...(asset ? { vrm_mode: 'asset', asset_id: asset } : { vrm_mode: 'device' }) } });
}

async function staffJourney(admin, candidate) {
  const page = admin.page;
  await page.goto(resultsUrl());
  await check(region(page, '話題')).toBeVisible();
  await capture(page, '06-staff-results');
  await button(page, /悪かった点/).first().click();
  const single = region(page, '個別の意見');
  const related = region(page, '評価別の意見').locator('[id=' + JSON.stringify('opinion-voice-' + candidate.id) + ']');
  await check(single.or(related).first()).toBeVisible();
  if (await related.isVisible()) await related.click();
  await check(single).toBeVisible();
  await check(single).toContainText(candidate.summary);
  await capture(page, '07-opinion');
  await button(single, '来訪者の発言').first().click();
  const source = page.getByRole('dialog', { name: '来訪者の発言' });
  await check(source.locator('mark').first()).toBeVisible();
  await capture(page, '08-original');
  await page.keyboard.press('Escape');
  await button(single, 'その他の操作').click();
  await single.getByRole('link', { name: '意見を修正', exact: true }).click();
  const detail = region(page, '意見の詳細');
  const draft = detail.getByRole('textbox', { name: '意見のまとめ' });
  await check(draft).toBeVisible();
  await capture(page, '09-correction');
  if (mode === 'product' || mode === 'staff-review') {
    const revised = mode === 'staff-review'
      ? '展示室の出口側の矢印が見づらく、次に進む方向に迷った。'
      : (await draft.inputValue()).replace(/。?$/, '（出口案内）');
    await draft.fill(revised);
    await button(detail, '保存').click();
    await check(draft).toHaveCount(0);
    const revisedRow = (await admin.get('/api/candidates?survey_id=' + surveyId)).find(item => item.id === candidate.id);
    assert.equal(revisedRow.revision, candidate.revision + 1);
    assert.deepEqual(revisedRow.evidence, candidate.evidence);
    evidence.steps.push({ correction_revision: revisedRow.revision, original_preserved: true });
  } else {
    await button(detail, 'キャンセル').click();
  }
  await page.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await button(single, 'その他の操作').click();
  await button(single, '対応に追加').click();
  const dialog = page.getByRole('dialog', { name: '対応に追加' });
  await dialog.getByLabel('件名').fill('展示室出口の案内を見直す');
  await button(dialog, '対応を登録').click();
  await single.getByRole('link', { name: '登録した対応を見る', exact: true }).click();
  await check(region(page, '対応の詳細')).toBeVisible();
  await capture(page, '10-action');
  for (const [section, title, file] of [
    ['insights', '傾向', '11-trends'], ['knowledge', '案内資料', '12-knowledge'],
    ['guide', '案内役', '13-guide'], ['surveys', '収集設定', '14-survey'],
  ]) {
    await page.goto(resultsUrl(section));
    await check(page.getByRole('heading', { name: new RegExp(title) }).first()).toBeVisible();
    await capture(page, file);
  }
  await page.setViewportSize({ width: 820, height: 1000 });
  await page.goto(resultsUrl());
  await check(region(page, '話題')).toBeVisible();
  await capture(page, '15-staff-tablet');
}

async function compare(admin) {
  const { page } = await surface('visitor-compare');
  await openVisitor(page, Boolean(fakeMic && recordMedia));
  await capture(page, '01-visitor-start');
  await begin(page);
  await capture(page, '02-visitor-dialogue');
  await composeText(page);
  await capture(page, '03-visitor-text');
  const list = await admin.get('/api/demo/fixtures');
  const sample = list.find(item => item.id === 'museum_mixed_visit');
  assert.ok(sample);
  for (const [index, text] of sample.messages.entries()) {
    if (index === 0 && fakeMic && recordMedia) await transcribe(page);
    await send(page, text, recordMedia);
    if (index === 0 && recordMedia) await playReply(page);
  }
  const { saved } = await finish(page);
  await capture(page, '05-visitor-end');
  const candidates = await organized(admin, saved.id);
  const concern = candidates.find(item => item.sentiment === 'negative' && item.evidence.length
    && item.aggregation_status !== 'held');
  assert.ok(concern);
  await staffJourney(admin, concern);
}

async function product(admin) {
  const candidates = [];
  await admin.page.goto(resultsUrl());
  await check(region(admin.page, '話題')).toBeVisible();
  for (const [index, conversation] of fixture.conversations.entries()) {
    const { page } = await surface(`visitor-${index + 1}`);
    await openVisitor(page, Boolean(index === 0 && fakeMic));
    if (index === 0) await capture(page, '01-visitor-start');
    await begin(page);
    if (index === 0) await capture(page, '02-visitor-dialogue');
    for (const [turn, text] of conversation.entries()) {
      if (index === 0 && turn === 1 && fakeMic) await transcribe(page);
      await send(page, text);
      if (index === 0 && turn === 1) await playReply(page);
    }
    const { saved, closedAt } = await finish(page);
    if (index === 0) await capture(page, '05-visitor-end');
    const organizedRows = await organized(admin, saved.id);
    candidates.push(...organizedRows);
    evidence.steps.push({ session: index + 1, organization_ms: Date.now() - closedAt,
      candidates: organizedRows.map(row => ({ id: row.id, kind: row.kind, summary: row.summary, state: row.aggregation_status })) });
  }
  const concern = candidates.find(item => item.kind === 'problem' && item.aggregation_status === 'included' && item.evidence.length);
  assert.ok(concern, 'No supported concern for the staff workflow.');
  await staffJourney(admin, concern);
}

async function consent() {
  const { page } = await surface('visitor-consent');
  // Exercise disclosures and optional controls without requesting a physical microphone.
  await page.route('**/api/speech/status', route => route.fulfill({ json: {
    local_stt: { available: true, message: 'ローカル音声認識（検証）', downloads_enabled: false, max_seconds: 30 },
    voicevox: { available: false, voices: [], message: '音声合成を使わない画面検証' },
    acoustic_pacing: true, setup: { voicevox: '', local_stt: '' },
  } }));
  await openVisitor(page, true);
  await capture(page, '01-start');
  await page.getByText('会話と保存について', { exact: true }).click();
  await capture(page, '02-start-explanation');
  await begin(page);
  await check(button(page, 'マイクで入力')).toBeVisible();
  await capture(page, '03-microphone-controls');
  const pacing = page.getByText('読み上げの調整', { exact: true });
  if (!await pacing.isVisible()) {
    const audioOptions = page.getByLabel('返答の音声', { exact: true });
    if (await audioOptions.isVisible()) await audioOptions.click();
  }
  if (await pacing.isVisible()) {
    await pacing.click();
    await capture(page, '04-pacing-details');
  }
}

async function staffReview(admin) {
  const query = new URLSearchParams({ survey_id: surveyId, origin: 'llm' });
  const topics = await admin.get('/api/themes?' + query);
  evidence.topics = topics.themes.map(({ id, label, method, member_ids }) => ({ id, label, method, member_ids }));
  const page = admin.page;
  await page.goto(resultsUrl());
  await check(region(page, '話題')).toBeVisible();
  await capture(page, '01-staff-topics');
  for (const [label, file] of [['出口の案内', '02-exit-group'], ['休憩・座席', '03-seats-group']]) {
    if (evidence.topics.some(item => item.method === 'embedding_related_subjects' && item.label === label)) {
      await page.goto(resultsUrl());
      await button(region(page, '話題'), label).click();
      await check(region(page, '話題の詳細')).toBeVisible();
      await capture(page, file);
    }
  }
  if (process.env.RDP_STAGE4_STAFF_EDIT === '1') {
    const rows = await admin.get('/api/candidates?' + query);
    const item = rows.find(candidate => candidate.kind === 'problem' && candidate.evidence?.length
      && candidate.aggregation_status !== 'held' && /出口/.test(`${candidate.location ?? ''} ${candidate.summary}`));
    assert.ok(item, 'The expected grounded concern is missing');
    await staffJourney(admin, item);
  }
}

try {
  const admin = await staff('staff');
  const health = await admin.get('/api/health');
  evidence.runtime = health;
  assert.equal(health.ai_mode, realModel || mode === 'staff-review' ? 'llm' : 'demo');
  assert.equal(health.generation_enabled, mode !== 'staff-review');
  if (!['search', 'staff-review'].includes(mode)) await guide(admin);
  if (mode === 'compare' || mode === 'rehearsal') await compare(admin);
  if (mode === 'consent') await consent();
  if (mode === 'staff-review') await staffReview(admin);
  if (mode === 'product') {
    assert.equal(health.knowledge_search, 'hybrid');
    await product(admin);
  }
  if (mode === 'search') {
    assert.ok(['hybrid', 'agentic'].includes(searchMode));
    assert.equal(health.knowledge_search, searchMode);
    const { page } = await surface('visitor-search');
    await openVisitor(page);
    await begin(page);
    await send(page, fixture.search_comparison);
    await capture(page, `search-${searchMode}`);
    // Do not queue an additional extraction for the search comparison.
    await page.close();
  }
  evidence.status = 'completed';
} catch (error) {
  evidence.status = 'failed';
  evidence.failure = error instanceof Error ? error.message : String(error);
  throw error;
} finally {
  await Promise.allSettled(waiting);
  for (const { name, context, page } of sessions) {
    const video = page.video();
    await context.close();
    if (video) {
      const file = `${name}.webm`;
      await video.saveAs(path.join(outputDir, file));
      await video.delete();
      evidence.recordings.push(file);
    }
  }
  await browser.close();
  await writeFile(path.join(outputDir, 'evidence.json'), JSON.stringify(evidence, null, 2) + '\n', { flag: 'wx' });
}
