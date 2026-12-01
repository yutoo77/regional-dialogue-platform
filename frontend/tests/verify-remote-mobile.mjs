import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, devices, expect, webkit } from '@playwright/test';

const [httpsOrigin, sessionFile, journeyFile, outputDir, engine = 'webkit'] = process.argv.slice(2);
assert.ok(httpsOrigin && sessionFile && journeyFile && outputDir, 'Pass the loopback HTTPS origin and ignored rehearsal files.');
assert.ok(['webkit', 'edge'].includes(engine));
const origin = new URL(httpsOrigin);
assert.equal(origin.protocol, 'https:');
assert.equal(origin.origin, httpsOrigin);
assert.match(origin.hostname, /^(?:127\.0\.0\.1|(?:[a-z0-9-]+\.)*localhost)$/);
const { facilities } = JSON.parse(await readFile(sessionFile, 'utf8'));
const previous = JSON.parse(await readFile(journeyFile, 'utf8'));
assert.equal(previous.outcome, 'passed');
assert.equal(previous.data, 'fictional');
assert.equal(previous.baseURL, httpsOrigin);
const survey = previous.steps.find(step => step.surveyId)?.surveyId;
assert.ok(survey);

await mkdir(outputDir, { recursive: true });
const check = expect.configure({ timeout: 15000 });
const browser = engine === 'webkit' ? await webkit.launch() : await chromium.launch({
  channel: 'msedge', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
});
const deviceContext = device => browser.newContext({
  ...devices[device], baseURL: httpsOrigin, locale: 'ja-JP', ignoreHTTPSErrors: true,
  ...(engine === 'webkit' && process.platform === 'win32' && { deviceScaleFactor: 1 }),
});
// Windows WebKit has mobile viewport/UA emulation, but its touch dispatch is
// unavailable. Exercise actual synthetic taps in Chromium's touch emulator.
const touchInput = engine === 'edge';
const activate = locator => touchInput ? locator.tap() : locator.click();
const checks = [];
const capture = (page, name) => page.screenshot({ path: path.join(outputDir, name), animations: 'disabled', scale: 'css' });
let completed = false;
try {
  for (const [device, key] of [['iPhone 13', 'iphone'], ['iPad Pro 11', 'ipad']]) {
    const context = await deviceContext(device);
    const page = await context.newPage();
    await page.addInitScript(() => {
      window.rehearsalTouchEvents = 0;
      window.addEventListener('pointerdown', event => {
        if (event.pointerType === 'touch') window.rehearsalTouchEvents++;
      });
    });
    const target = '/admin/results?' + new URLSearchParams({
      survey_id: survey, period: '7', section: 'concern', q: 'エレベーター',
    });
    await page.goto(target);
    assert.equal(await page.evaluate(() => window.isSecureContext), true);
    if (touchInput) assert.ok(await page.evaluate(() => navigator.maxTouchPoints > 0));
    await page.getByLabel('ユーザー名').fill(facilities.museum.viewer.username);
    await page.getByLabel('パスワード').fill(facilities.museum.viewer.password);
    const login = page.waitForResponse(response => new URL(response.url()).pathname === '/api/auth/login');
    await activate(page.getByRole('button', { name: 'ログイン', exact: true }));
    const loginResponse = await login;
    assert.equal(loginResponse.status(), 200);
    const header = await loginResponse.headerValue('set-cookie');
    assert.ok(header);
    const cookieFlags = header.split(';').slice(1).map(flag => flag.trim().toLowerCase());
    assert.ok(cookieFlags.includes('samesite=strict'));
    assert.ok(!cookieFlags.some(flag => flag.startsWith('domain=')));
    const cookie = (await context.cookies(httpsOrigin + '/api/auth/session')).find(item => item.name === 'rdp_staff');
    assert.ok(cookie?.secure && cookie?.httpOnly);
    assert.equal(cookie.path, '/api');
    // Windows WebKit's cookie inspector reports None even for this Strict
    // response header. Only Chromium's readback is asserted as Strict.
    if (engine === 'edge') assert.equal(cookie.sameSite, 'Strict');
    const session = await context.request.get('/api/auth/session');
    assert.equal(session.status(), 200);
    assert.equal((await session.json()).account?.role, 'viewer');
    const topic = page.getByRole('region', { name: '話題', exact: true }).getByRole('button').first();
    await check(topic).toBeVisible();
    const size = await page.evaluate(() => ({ viewport: innerWidth, content: document.documentElement.scrollWidth }));
    assert.ok(size.content <= size.viewport + 1, device + ' horizontal overflow');
    await capture(page, key + '-opinions.png');
    await activate(topic);
    const single = page.getByRole('region', { name: '個別の意見' });
    await check(single.getByRole('heading')).toContainText('エレベーター');
    await check(single.getByRole('link', { name: /訂正/ })).toHaveCount(0);
    await check(single.getByRole('button', { name: /対応に追加/ })).toHaveCount(0);
    await activate(single.getByRole('button', { name: '来訪者の発言' }));
    const original = page.getByRole('dialog', { name: '来訪者の発言', exact: true });
    await check(original.locator('mark').filter({ hasText: 'エレベーター' }).first()).toBeVisible();
    const bounds = await original.boundingBox();
    assert.ok(bounds && bounds.x >= -1 && bounds.x + bounds.width <= size.viewport + 1, device + ' original panel overflow');
    await capture(page, key + '-original.png');
    await activate(original.getByRole('button', { name: '閉じる', exact: true }));
    await check(original).toBeHidden();
    await activate(single.getByRole('button', { name: '一覧へ戻る' }));
    await check(topic).toBeVisible();
    const more = page.getByRole('button', { name: '職員メニューの詳細' });
    await activate(more);
    await check(page.getByRole('region', { name: '職員メニューの詳細' })).toBeVisible();
    await activate(more);
    await check(page.getByRole('region', { name: '職員メニューの詳細' })).toHaveCount(0);
    const touchEvents = await page.evaluate(() => window.rehearsalTouchEvents);
    if (touchInput) assert.ok(touchEvents > 0);
    checks.push({
      device, viewport: size.viewport, secureCookie: true, strictCookieHeader: true,
      reportedSameSite: cookie.sameSite, originalVisible: true, touchEvents,
      readOnlyActionsHidden: true, noHorizontalOverflow: true,
    });
    await context.close();
    console.log('PASS staff actions and quoted original on ' + device + ' emulation (' + (touchInput ? 'touch' : 'mouse') + ')');
  }

  const context = await deviceContext('iPhone 13');
  const assetSurvey = facilities.park.survey_id;
  const publication = await context.request.get('/api/visitor/surveys/' + assetSurvey);
  assert.equal(publication.status(), 200);
  const data = await publication.json();
  const assetPath = data.character.presentation.asset_url;
  const assetUrl = new URL(assetPath, httpsOrigin);
  assert.equal(assetUrl.origin, httpsOrigin);
  assert.equal(assetUrl.pathname, '/api/visitor/surveys/' + assetSurvey + '/guide-assets/coastal-sample');
  const asset = await context.request.get(assetPath);
  assert.equal(asset.status(), 200);
  assert.match(asset.headers()['content-type'], /^model\/gltf-binary/);
  assert.equal((await asset.body()).subarray(0, 4).toString(), 'glTF');
  const partial = await context.request.get(assetPath, { headers: { Range: 'bytes=0-11' } });
  assert.equal(partial.status(), 206);
  assert.equal((await partial.body()).length, 12);
  assert.equal((await context.request.get('/api/visitor/surveys/' + facilities.museum.survey_id + '/guide-assets/coastal-sample')).status(), 404);
  const visitor = await context.newPage();
  const background = visitor.waitForResponse(response => /\/assets\/coastal-visitor-center-.*\.webp$/.test(response.url()));
  const model = visitor.waitForResponse(response => response.url() === assetUrl.href);
  await visitor.goto('/visit/' + assetSurvey);
  assert.equal((await background).status(), 200);
  assert.equal((await model).status(), 200);
  await check(visitor.getByRole('button', { name: 'はじめる', exact: true })).toBeVisible();
  const canvas = visitor.locator('canvas[data-avatar-canvas="vrm"]');
  const modelCredit = visitor.locator('.visitor-about').getByText('RDPの架空テスト形状', { exact: false });
  const fallback = visitor.getByText(/3Dを表示できません|標準表示へ切り替えました/);
  const loading = visitor.locator('.avatar-loading');
  let former = '';
  let settled = '';
  await check.poll(async () => {
    const state = await loading.first().isVisible() ? ''
      : await modelCredit.count() === 1 && await canvas.isVisible() ? 'ready'
      : await fallback.first().isVisible() ? 'fallback' : '';
    settled = state === former ? state : '';
    former = state;
    return settled;
  }).toMatch(/^(ready|fallback)$/);
  const vrmReady = settled === 'ready';
  await capture(visitor, 'iphone-visitor.png');
  checks.push({ asset: 'synthetic VRM', builtBackgroundStatus: 200, sameOriginAssetStatus: 200, rangeStatus: 206, wrongFacilityStatus: 404, vrmReady });
  completed = true;
  console.log('PASS background and same-origin VRM transport, including Range and facility scope');
} finally {
  await writeFile(path.join(outputDir, 'mobile-https.json'), JSON.stringify({
    browser: engine === 'webkit' ? 'Playwright WebKit' : 'Microsoft Edge', browserVersion: browser.version(),
    localHttps: true, physicalIos: false, outcome: completed ? 'passed' : 'incomplete', checks,
  }, null, 2) + '\n');
  await browser.close();
}
