import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, expect } from '@playwright/test';

// This run uses the dedicated server/role created by the accompanying serve.py.
const root = fileURLToPath(new URL('../../', import.meta.url));
const stage = process.argv[2] ?? 'after';
assert.ok(['before', 'after'].includes(stage));
const work = process.env.RDP_OPINION_AXES_WORK || path.join(root, '.local/opinion-axes-2026-11-18');
const output = stage === 'before' && process.argv.includes('--record')
  ? path.join(root, 'docs/verification/opinion-axes-2026-11-18')
  : path.join(work, 'screenshots');
const session = JSON.parse(await readFile(path.join(work, 'session.json'), 'utf8'));
const baseURL = 'http://127.0.0.1:8074';
assert.equal(session.base_url, baseURL);
const check = expect.configure({ timeout: 15000 });
const desktop = { width: 1920, height: 1080 };
const laptop = { width: 1366, height: 768 };
const tablet = { width: 820, height: 1180 };
const mobile = { width: 390, height: 844 };
const browser = await chromium.launch({ channel: 'msedge' });
const button = (page, name) => page.getByRole('button', { name, exact: typeof name === 'string' });
const region = (page, name) => page.getByRole('region', { name, exact: true });
const good = '星座模型を自分で動かせたのが面白かった';
const bad = '2階の展示室の出口付近でエレベーターの案内が見つからず迷った';
const pageUrl = id => '/admin/results?' + new URLSearchParams({ survey_id: id });
const query = page => new URL(page.url()).searchParams;
const countButton = (page, label, count) => button(page, new RegExp(label + '\\s*' + count + '\\s*件'));
const imageDir = path.join(output, stage);
await mkdir(imageDir, { recursive: true });

async function json(response) {
  assert.ok(response.ok(), response.status() + ' ' + new URL(response.url()).pathname);
  return response.json();
}

async function staff(role, facility = 'museum', viewport = laptop) {
  const touch = viewport.width <= tablet.width;
  const context = await browser.newContext({ baseURL, locale: 'ja-JP', viewport, isMobile: touch, hasTouch: touch });
  const health = await json(await context.request.get('/api/health'));
  assert.equal(health.ai_mode, 'demo');
  assert.equal(health.auth_required, true);
  const { csrf_token, account } = await json(await context.request.post('/api/auth/login', {
    data: session.facilities[facility][role], headers: { Origin: baseURL },
  }));
  assert.equal(account.role, role);
  const headers = { Origin: baseURL, 'X-RDP-CSRF': csrf_token };
  const post = (url, data) => context.request.post(url, { data, headers }).then(json);
  return { page: await context.newPage(), post, request: context.request, headers };
}

async function survey(admin) {
  return admin.post('/api/projects/start', {
    title: '【架空】星の展示と移動の聞き取り',
    purpose: '星座模型の体験、館内の移動、展示の案内を改善する。',
  });
}

async function collect(admin, id, fixture) {
  const examples = await json(await admin.request.get('/api/demo/fixtures'));
  const { messages } = examples.find(example => example.id === fixture);
  const conversation = await admin.post('/api/conversations', { survey_id: id });
  for (const text of messages) await admin.post('/api/conversations/' + conversation.id + '/messages', { text });
  await admin.post('/api/conversations/' + conversation.id + '/finish');
  return conversation;
}

async function screenshot(page, name) {
  await page.mouse.move(0, 0);
  await page.evaluate(() => document.fonts.ready);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), name + ' overflows');
  await page.screenshot({ path: path.join(imageDir, name + '.png'), animations: 'disabled' });
  console.log(name);
}

async function baseline(page, url) {
  await page.goto(url);
  await check(page.getByRole('heading', { name: '概要' })).toBeVisible();
  const direction = button(region(page, '話題'), '案内');
  await check(direction).toBeVisible();
  await screenshot(page, '01-top-1366');
  await direction.click();
  await check(button(region(page, '話題の詳細'), '来訪者の発言')).toBeVisible();
  await screenshot(page, '02-topic-1366');
}

async function singleVoice(page, label) {
  await check(region(page, '個別の意見').getByRole('heading', { name: label, exact: true })).toBeVisible();
  const id = query(page).get('voice');
  assert.ok(id);
  return id;
}

async function selectFromList(page, label) {
  const list = region(page, '評価別の意見');
  const row = button(list, label);
  await check(row).toBeVisible();
  await check(button(list, 'その他の操作')).toHaveCount(0);
  await row.click();
  return singleVoice(page, label);
}

async function inspect(editor, surveyId) {
  const page = editor.page;
  const url = pageUrl(surveyId);
  await page.setViewportSize(desktop);
  await page.goto(url);
  await check(countButton(page, '良かった点', 1)).toBeVisible();
  await check(countButton(page, '悪かった点', 1)).toBeVisible();
  await check(page.getByRole('heading', { name: /^(概要|AI要約)$/ })).toHaveCount(0);
  await check(page.getByText(good, { exact: true })).toHaveCount(0);
  await screenshot(page, '01-top-1920');
  await page.setViewportSize(laptop);
  await screenshot(page, '02-top-1366');
  await countButton(page, '良かった点', 1).click();
  const goodId = await singleVoice(page, good);
  await check(region(page, '評価別の意見')).toHaveCount(0);
  await check(region(page, '個別の意見')).not.toContainText(bad);
  await screenshot(page, '03-positive-detail');
  await page.goBack();
  await check(countButton(page, '悪かった点', 1)).toBeVisible();
  await countButton(page, '悪かった点', 1).click();
  const id = await singleVoice(page, bad);
  assert.notEqual(id, goodId);
  await check(region(page, '評価別の意見')).toHaveCount(0);
  await check(region(page, '個別の意見')).not.toContainText(good);
  await screenshot(page, '04-concern-detail');
  const opener = button(region(page, '個別の意見'), '来訪者の発言');
  await opener.click();
  const source = page.getByRole('dialog', { name: '来訪者の発言' });
  await check(source.locator('mark').filter({ hasText: '2階のエレベーターの場所が分からなくて少し迷いました' })).toBeVisible();
  await check(source.locator('mark').filter({ hasText: 'エレベーターの案内が見つからなかったのは、2階の展示室の出口付近です。' })).toBeVisible();
  await screenshot(page, '06-source');
  await page.keyboard.press('Escape');
  await check(opener).toBeFocused();
  await button(page, '一覧へ戻る').click();
  await check(countButton(page, '悪かった点', 1)).toBeFocused();
  const direction = button(region(page, '話題'), '案内');
  await direction.click();
  assert.equal(await singleVoice(page, bad), id);
  await check(region(page, '話題の詳細')).toHaveCount(0);
  await screenshot(page, '07-topic-detail');
  await page.goBack();
  await check(direction).toBeFocused();
  await page.goForward();
  await check(region(page, '個別の意見')).toContainText(bad);
  assert.equal(query(page).get('voice'), id);
  await page.goto(url);
  await button(page, '直近7日').click();
  await button(page, '検索').click();
  await page.getByRole('searchbox', { name: '意見を検索' }).fill('エレベーター');
  await check(countButton(page, '良かった点', 0)).toBeVisible();
  await countButton(page, '悪かった点', 1).click();
  assert.equal(await singleVoice(page, bad), id);
  await button(page, '一覧へ戻る').click();
  await check(page.getByRole('searchbox')).toHaveValue('エレベーター');
  await check(button(page, '直近7日')).toHaveAttribute('aria-pressed', 'true');

  const tabletEditor = await staff('editor', 'museum', tablet);
  await tabletEditor.page.goto(url);
  await check(countButton(tabletEditor.page, '良かった点', 1)).toBeVisible();
  await screenshot(tabletEditor.page, '08-top-820');
  const viewer = await staff('viewer', 'museum', mobile);
  const phone = viewer.page;
  await phone.goto(url);
  await check(countButton(phone, '良かった点', 1)).toBeVisible();
  await screenshot(phone, '09-top-390');
  await countButton(phone, '悪かった点', 1).tap();
  assert.equal(await singleVoice(phone, bad), id);
  await check(region(phone, '評価別の意見')).toHaveCount(0);
  await screenshot(phone, '10-detail-390');
  await check(button(region(phone, '個別の意見'), 'その他の操作')).toHaveCount(0);
  await button(phone, '来訪者の発言').tap();
  const mobileSource = phone.getByRole('dialog', { name: '来訪者の発言' });
  await check(mobileSource).toHaveAttribute('aria-modal', 'false');
  await check(mobileSource.locator('mark').first()).toBeVisible();
  await screenshot(phone, '11-source-390');

  const outsider = await staff('viewer', 'park');
  assert.equal((await outsider.request.get('/api/results?survey_id=' + surveyId)).status(), 404);
  console.log('PASS two axes, shared ID, quotes, browser history, search, period, touch, viewer and facility isolation');
}

async function correctionAndCase(admin, editor) {
  const page = editor.page;
  const { id } = await survey(admin);
  const url = pageUrl(id);
  await page.goto(url);
  await check(countButton(page, '良かった点', 0)).toBeVisible();
  await check(countButton(page, '悪かった点', 0)).toBeVisible();
  const loads = await page.evaluate(() => performance.timeOrigin);
  await collect(admin, id, 'museum_mixed_visit');
  await check(countButton(page, '良かった点', 1)).toBeVisible();
  await check(countButton(page, '悪かった点', 1)).toBeVisible();
  assert.equal(await page.evaluate(() => performance.timeOrigin), loads);
  // Introduce an incorrect staff assessment in this disposable survey. The editor
  // can now correct it against the actual quotation through the normal UI.
  const candidates = await json(await admin.request.get('/api/candidates?survey_id=' + id));
  const original = candidates.find(candidate => candidate.summary === bad);
  assert.ok(original);
  await json(await admin.request.patch('/api/candidates/' + original.id, {
    data: { expected_revision: original.revision, status: original.status, kind: 'appreciation', sentiment: 'positive' },
    headers: admin.headers,
  }));
  await check(countButton(page, '悪かった点', 0)).toBeVisible();
  await countButton(page, '良かった点', 2).click();
  const ratingList = region(page, '評価別の意見');
  await check(ratingList.getByRole('listitem')).toHaveCount(2);
  await check(button(ratingList, good)).toBeVisible();
  await screenshot(page, '05-multiple-opinions');
  const voiceId = await selectFromList(page, bad);
  const detail = region(page, '個別の意見');
  await button(detail, 'その他の操作').click();
  await button(detail, '対応に追加').click();
  const add = page.getByRole('dialog', { name: '対応に追加' });
  const title = '2階の展示室出口の案内を確認';
  await add.getByLabel('件名').fill(title);
  await button(add, '対応を登録').click();
  await detail.getByRole('link', { name: '登録した対応を見る' }).click();
  const issue = region(page, '対応の詳細');
  await check(issue.getByRole('heading', { name: title })).toBeVisible();
  await issue.locator('a[href*="voice="], a[href*="voice%3D"]').click();
  await check(detail).toContainText(bad);
  assert.equal(query(page).get('voice'), voiceId);
  assert.equal(query(page).get('rating'), 'positive');
  await button(detail, 'その他の操作').click();
  await detail.getByRole('link', { name: '意見を修正' }).click();
  const edit = region(page, '意見の詳細');
  await check(edit.getByRole('textbox', { name: '意見のまとめ' })).toBeVisible();
  await edit.getByText('分類・確認状態', { exact: true }).click();
  await edit.locator('summary').filter({ hasText: /^発言の種類$/ }).click();
  await edit.getByRole('combobox', { name: '発言の種類', exact: true }).selectOption('problem');
  await edit.getByText('対象項目・値・評価', { exact: true }).click();
  await edit.getByRole('combobox', { name: '評価', exact: true }).selectOption('negative');
  await button(edit, '保存').click();
  await check(edit.getByRole('textbox', { name: '意見のまとめ' })).toHaveCount(0);
  await edit.getByRole('button', { name: '変更履歴', exact: true }).click();
  await check(edit).toContainText(bad);
  const updated = (await json(await admin.request.get('/api/candidates?survey_id=' + id))).find(candidate => candidate.id === original.id);
  assert.equal(updated.revision, original.revision + 2);
  assert.equal(updated.history.length, original.history.length + 2);
  assert.deepEqual(updated.evidence, original.evidence);
  assert.deepEqual(updated.ai_proposal, original.ai_proposal);
  await page.locator('a[href*="/admin/results?"][href*="voice="]').click();
  await check(detail).toContainText(bad);
  await button(page, '一覧へ戻る').click();
  await check(button(region(page, '評価別の意見'), bad)).toHaveCount(0);
  await button(page, '一覧へ戻る').click();
  await check(countButton(page, '良かった点', 1)).toBeVisible();
  await check(countButton(page, '悪かった点', 1)).toBeVisible();
  await button(region(page, '話題'), '案内').click();
  assert.equal(await singleVoice(page, bad), voiceId);
  await button(detail, '来訪者の発言').click();
  await check(page.getByRole('dialog', { name: '来訪者の発言' }).locator('mark').first()).toBeVisible();
  console.log('PASS arrival without reload, case return, rating edit, history, counts, topic and original');
}

async function questions(admin, editor) {
  const { id } = await survey(admin);
  await collect(admin, id, 'rest_area_feedback');
  const page = editor.page;
  await page.goto(pageUrl(id));
  await check(countButton(page, '良かった点', 1)).toBeVisible();
  await check(countButton(page, '悪かった点', 1)).toBeVisible();
  await button(page, '絞り込み').click();
  await button(page, '質問').click();
  await check(countButton(page, '良かった点', 0)).toBeVisible();
  await check(countButton(page, '悪かった点', 0)).toBeVisible();
  const topic = region(page, '話題').getByRole('button');
  await check(topic).toHaveCount(1);
  await topic.click();
  await singleVoice(page, '休憩所はどこですか？');
  await button(page, '来訪者の発言').click();
  await check(page.getByRole('dialog', { name: '来訪者の発言' }).locator('mark')).toHaveText('休憩所はどこですか？');
  console.log('PASS inquiry outside both ratings, accessible through topic/filter and grounded in its own quotation');
}

try {
  const admin = await staff('admin');
  const editor = await staff('editor');
  const fixtureFile = path.join(work, 'screenshot-survey.json');
  let surveyId;
  try {
    surveyId = JSON.parse(await readFile(fixtureFile, 'utf8')).id;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    const created = await survey(admin);
    await collect(admin, created.id, 'museum_mixed_visit');
    await writeFile(fixtureFile, JSON.stringify({ id: created.id }), { flag: 'wx' });
    surveyId = created.id;
  }
  if (stage === 'before') await baseline(editor.page, pageUrl(surveyId));
  else {
    await inspect(editor, surveyId);
    await correctionAndCase(admin, editor);
    await questions(admin, editor);
  }
} finally {
  await browser.close();
}
