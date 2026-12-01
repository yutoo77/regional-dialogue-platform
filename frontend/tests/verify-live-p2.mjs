import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const [previewOrigin, savedOrigin, previewCredentials, savedCredentials, previewSurveys, savedSurvey, output] = process.argv.slice(2);
assert.ok(output, 'Usage: node frontend/tests/verify-live-p2.mjs PREVIEW_ORIGIN SAVED_ORIGIN PREVIEW_CREDENTIALS SAVED_CREDENTIALS PREVIEW_SURVEYS SAVED_SURVEY_ID OUTPUT');
for (const address of [previewOrigin, savedOrigin]) {
  const origin = new URL(address);
  assert.equal(origin.origin, address);
  assert.equal(origin.protocol, 'http:');
  assert.equal(origin.hostname, '127.0.0.1');
}
assert.notEqual(previewOrigin, savedOrigin);
assert.match(savedSurvey, /^survey_[a-f0-9]+$/);
const fixtures = JSON.parse(await fs.readFile(previewSurveys, 'utf8'));
const credentials = JSON.parse(await fs.readFile(previewCredentials, 'utf8'));
const savedLogin = JSON.parse(await fs.readFile(savedCredentials, 'utf8'));
assert.notEqual(fixtures.coast, fixtures.museum);
for (const id of [fixtures.coast, fixtures.museum]) assert.match(id, /^survey_[a-f0-9]+$/);
await fs.mkdir(output, { recursive: true });

const browser = await chromium.launch({ channel: 'msedge', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
async function ctx(baseURL) {
  const context = await browser.newContext({ baseURL, viewport: { width: 1440, height: 900 }, locale: 'ja-JP' });
  context.setDefaultTimeout(20000);
  return context;
}
const check = expect.configure({ timeout: 20000 });
const button = (page, name) => page.getByRole('button', { name, exact: true });
const shot = (page, file) => page.screenshot({ path: path.join(output, file + '.png'), animations: 'disabled' });
const endpoint = '/api/staff/visitor-guide';

async function json(response) {
  assert.ok(response.ok(), 'HTTP ' + response.status() + ' ' + new URL(response.url()).pathname);
  return response.json();
}

async function login(context, account, role) {
  assert.ok((await context.request.post('/api/auth/login', { data: account })).ok(), 'Local staff sign-in failed.');
  const session = await json(await context.request.get('/api/auth/session'));
  assert.equal(session.account.role, role);
  return session;
}

async function save(page, fields) {
  await button(page, '基本設定を編集').click();
  await button(page, '声と見た目を編集').click();
  await page.getByLabel('案内役の名前').fill(fields.name);
  await page.getByLabel('最初のあいさつ').fill(fields.opening);
  await page.getByRole('combobox', { name: '読み上げ' }).selectOption(fields.voice);
  await page.getByRole('combobox', { name: '背景' }).selectOption(fields.background);
  await page.getByRole('combobox', { name: '案内役の表示' }).selectOption(fields.model);
  if (fields.model === 'asset') await page.getByRole('combobox', { name: 'VRMモデル' }).selectOption(fields.asset);
  const saveButton = button(page, '設定を保存');
  if (await saveButton.isEnabled()) {
    const response = page.waitForResponse(r => r.url().endsWith(endpoint) && r.request().method() === 'PUT');
    await saveButton.click();
    const saved = await json(await response);
    await check(button(page, '基本設定を編集')).toBeVisible();
    return saved;
  }
  await button(page, '基本設定の編集欄を閉じる').click();
  await button(page, '声と見た目の編集欄を閉じる').click();
  return json(await page.request.get(endpoint));
}

function visitLink(id) {
  return '/visit/' + id;
}

try {
  const saved = await ctx(savedOrigin);
  const savedHealth = await json(await saved.request.get('/api/health'));
  assert.equal(savedHealth.ai_mode, 'llm');
  assert.equal(savedHealth.generation_enabled, false);
  assert.equal(savedHealth.auth_required, true);
  await login(saved, savedLogin.viewer, 'viewer');
  const resultsPage = await saved.newPage();
  resultsPage.on('dialog', dialog => dialog.dismiss());
  await resultsPage.goto('/admin/results?survey_id=' + savedSurvey);
  await check(resultsPage.getByText('AI要約', { exact: true })).toBeVisible();
  await check(resultsPage.getByText(/夜の展示室で作品をゆっくり鑑賞できたという評価/)).toBeVisible();
  await shot(resultsPage, '01-live-staff-overview');
  await button(resultsPage, '要約の根拠').click();
  const evidence = resultsPage.locator('.opinion-summary-details a');
  await check(evidence).toHaveCount(2);
  await shot(resultsPage, '02-live-staff-evidence');
  await evidence.filter({ hasText: 'エレベーター' }).click();
  await check(resultsPage.getByText(/出口の手前で床の案内が途切れて/).first()).toBeVisible();
  await shot(resultsPage, '03-live-staff-original');
  console.log('Saved live overview, both evidence links, and the original in the staff interface: OK');

  const coastContext = await ctx(previewOrigin);
  const previewHealth = await json(await coastContext.request.get('/api/health'));
  assert.equal(previewHealth.ai_mode, 'demo');
  assert.equal(previewHealth.auth_required, true);
  const museumContext = await ctx(previewOrigin);
  await login(coastContext, credentials.admin, 'admin');
  await login(museumContext, credentials.editor, 'admin');
  const coastInitial = await json(await coastContext.request.get(endpoint));
  const museumInitial = await json(await museumContext.request.get(endpoint));
  assert.equal(coastInitial.facility_id, 'nov16-coast');
  assert.equal(museumInitial.facility_id, 'nov16-museum');
  assert.equal(museumInitial.assets.length, 0);
  const coastAsset = coastInitial.assets.find(asset => asset.id === 'coastal-sample');
  assert.ok(coastAsset, 'Provide the permitted VRM in the local asset catalog.');
  for (const [key, role] of [['coast_editor', 'editor'], ['viewer', 'viewer']]) {
    const limited = await ctx(previewOrigin);
    const session = await login(limited, credentials[key], role);
    assert.equal((await limited.request.get(endpoint)).status(), 403);
    assert.equal((await limited.request.get(endpoint + '/versions')).status(), 403);
    const forbidden = await limited.request.put(endpoint, { data: {}, headers: { 'X-RDP-CSRF': session.csrf_token } });
    assert.equal(forbidden.status(), 403);
    await limited.close();
  }
  const coastPage = await coastContext.newPage();
  await coastPage.goto('/admin/guide');
  const coast = {
    name: 'しずくちゃん',
    opening: 'こんにちは、しずくです。海辺の案内所でお話をお聞きします。',
    voice: 'device', background: 'coastal', model: 'asset', asset: coastAsset.id,
  };
  const coastGuide = await save(coastPage, coast);
  assert.equal(coastGuide.presentation.asset_id, coastAsset.id);
  const visitorContext = await ctx(previewOrigin);
  const visitor = await visitorContext.newPage();
  await visitor.goto(visitLink(fixtures.coast));
  const modelCredit = visitor.locator('.visitor-about').getByText(/^モデル /);
  await check(modelCredit).toHaveCount(1);
  await check(modelCredit).toBeHidden();
  await check(visitor.locator('canvas[data-avatar-canvas="vrm"]')).toBeVisible();
  await check(visitor.locator('.visitor-room')).toHaveAttribute('data-background', 'coastal');
  await check(visitor.getByText(coast.opening, { exact: true })).toBeVisible();
  await visitor.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await shot(visitor, '05-coastal-visitor');
  await button(visitor, 'はじめる').click();
  await check(button(visitor, '終了')).toBeVisible();
  const changed = 'こんにちは。海辺で過ごしたことを聞かせてください。';
  await save(coastPage, { ...coast, opening: changed });
  await check(visitor.getByText(coast.opening, { exact: true })).toBeVisible();
  const newGuest = await ctx(previewOrigin);
  const newVisitor = await newGuest.newPage();
  await newVisitor.goto(visitLink(fixtures.coast));
  await check(newVisitor.getByText(changed, { exact: true })).toBeVisible();
  await newGuest.close();
  await button(visitor, '最初に戻る').click();
  await check(button(visitor, 'はじめる')).toBeVisible();
  await save(coastPage, coast);
  await shot(coastPage, '07-admin-guide-presentation');
  await coastPage.getByRole('heading', { name: '案内役の設定', exact: true }).evaluate(node => node.scrollIntoView({ block: 'start' }));
  await shot(coastPage, '04-admin-guide');

  const museumPage = await museumContext.newPage();
  await museumPage.goto('/admin/guide');
  const museum = {
    name: 'あかりさん', opening: 'こんにちは。展示室での体験を教えてください。',
    voice: 'browser', background: 'neutral', model: 'guide',
  };
  const museumGuide = await save(museumPage, museum);
  assert.equal(museumGuide.profile.display_name, museum.name);
  assert.equal(museumGuide.presentation.voice_mode, 'browser');
  await visitor.goto(visitLink(fixtures.museum));
  await check(visitor.getByText(museum.opening, { exact: true })).toBeVisible();
  await check(visitor.locator('.visitor-room')).toHaveAttribute('data-background', 'neutral');
  await check(modelCredit).toHaveCount(0);
  await check(visitor.locator('canvas[data-avatar-canvas="guide"]')).toBeVisible();
  await visitor.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await shot(visitor, '06-museum-visitor');
  assert.equal((await json(await coastContext.request.get(endpoint))).profile.display_name, coast.name);
  assert.equal((await visitorContext.request.get('/api/visitor/surveys/' + fixtures.museum + '/guide-assets/' + coastAsset.id)).status(), 404);
  console.log('Both facilities, immutable active conversation greeting, role restrictions, VRM scope, and actual WebGL: OK');
} finally {
  await browser.close();
}
