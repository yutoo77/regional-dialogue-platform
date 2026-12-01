import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const [origin, work, output] = process.argv.slice(2);
assert.match(origin ?? '', /^http:\/\/127\.0\.0\.1:80(?:39|41)$/);
assert.ok(work && output, 'Pass the loopback origin, ignored runner work directory, and output directory.');
await fs.mkdir(output, { recursive: true });
const read = async file => JSON.parse(await fs.readFile(path.join(work, file), 'utf8'));
const credentials = await read('credentials.json');
const sites = ['mihara-park', 'hoshihama-hall'];
const browser = await chromium.launch({ channel: 'msedge', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const check = expect.configure({ timeout: 12_000 });
const button = (page, name) => page.getByRole('button', { name, exact: true });
const sizes = [[1440, 900], [820, 1180], [390, 844]];
const details = {};

async function runSite(site) {
  const { id } = await read('schema-' + site + '-api.json');
  const resultUrl = '/admin/results?survey_id=' + encodeURIComponent(id);
  const ctx = await browser.newContext({ baseURL: origin, viewport: { width: 1440, height: 900 }, locale: 'ja-JP' });
  const shot = (page, key) => page.screenshot({ path: path.join(output, site + '-' + key + '.png'), animations: 'disabled' });
  const health = await (await ctx.request.get('/api/health')).json();
  assert.equal(health.auth_required, true);
  assert.equal(health.generation_enabled, false);
  assert.equal(health.ai_mode, 'llm');
  const login = await ctx.request.post('/api/auth/login', { data: credentials[site].editor });
  assert.ok(login.ok(), 'Synthetic editor sign-in failed.');
  const page = await ctx.newPage();
  let generationRequests = 0;
  page.on('request', request => {
    if (request.method() !== 'GET' && /\/(generate|messages|projects\/start)(?:$|[?/])/.test(request.url())) generationRequests++;
  });
  const data = await (await ctx.request.get('/api/results?survey_id=' + id)).json();
  let grid = page.getByRole('region', { name: '話題', exact: true });
  const overview = page.getByRole('heading', { name: 'AI要約', exact: true });
  details[site] = { insight: data.insight?.state, responsive: [], visibleTopics: [], source: false, correction: false, case: false };
  const result = details[site];

  if (!origin.endsWith(':8041')) {
    const guest = await ctx.newPage();
    await guest.goto('/visit/' + id);
    await check(button(guest, 'はじめる')).toBeVisible();
    const avatar = await (await ctx.request.get('/api/visitor/surveys/' + id)).json();
    const mode = avatar.character?.presentation?.asset_url ? 'vrm' : 'guide';
    await check(guest.locator('canvas[data-avatar-canvas="' + mode + '"]')).toBeVisible({ timeout: 20_000 });
    await guest.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await shot(guest, 'visitor');
    await guest.close();
  }

  if (!origin.endsWith(':8041')) {
    for (const [width, height] of sizes) {
      await page.setViewportSize({ width, height });
      await page.goto(resultUrl);
      await check(grid.getByRole('button').first()).toBeVisible();
      if (data.insight?.state === 'current' && data.insight?.overview_claim_id)
        await check(overview).toBeVisible();
      else
        await check(page.getByRole('heading', { name: '概要', exact: true })).toBeVisible();
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Horizontal overflow at ' + width);
      const colors = await page.evaluate(() => ({
        page: getComputedStyle(document.body).backgroundColor,
        overview: getComputedStyle(document.querySelector('.opinion-page')).color,
      }));
      result.responsive.push({ width, height, ...colors });
      await shot(page, 'opinions-' + width);
    }
  }

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(resultUrl);
  await check(grid.getByRole('button').first()).toBeVisible();
  result.visibleTopics = await grid.getByRole('button').allTextContents();
  if (!origin.endsWith(':8041') && await overview.isVisible()) {
    await button(page, '要約の根拠').click();
    await check(page.locator('.opinion-summary-details a').first()).toBeVisible();
    result.overviewEvidence = await page.locator('.opinion-summary-details a').count();
    await shot(page, 'summary-links');
    await page.locator('.opinion-summary-details a').first().click();
    await check(page.getByRole('heading', { name: '声と原文', exact: true })).toBeVisible();
    await check(page.locator('mark').first()).toBeVisible();
    await page.goto(resultUrl);
  }

  // Prefer a shared theme with a supported experience. Inquiries do not create cases.
  const topicButton = grid.getByRole('button', { name: /順路|案内|道順|分岐|方向|迷|説明|解説/ }).first();
  await (await topicButton.isVisible() ? topicButton : grid.getByRole('button').first()).click();
  const detail = page.getByRole('region', { name: '話題の詳細' });
  await check(detail.getByRole('heading').first()).toBeVisible();
  if (!origin.endsWith(':8041')) {
    await shot(page, 'topic');
    for (const [width, height] of [sizes[0], sizes[2]]) {
      await page.setViewportSize({ width, height });
      const source = button(detail, '原文');
      await source.click();
      const dialog = page.getByRole('dialog', { name: '原文' });
      await check(dialog.locator('mark').first()).toBeVisible();
      if (width === 390) await check(dialog).toHaveAttribute('aria-modal', 'true');
      await shot(page, 'source-' + width);
      await page.keyboard.press('Escape');
      await check(source).toBeFocused();
      result.source = true;
    }
  } else {
    if (await button(detail, '訂正する声を選ぶ').isVisible()) await button(detail, '訂正する声を選ぶ').click();
    const edit = detail.getByRole('link', { name: /^(訂正する|この声を訂正)$/ }).first();
    await edit.click();
    const input = page.getByRole('textbox', { name: '要約', exact: true });
    await check(input).toBeVisible();
    const original = await input.inputValue();
    await input.fill(original.replace(/[。]+$/, '') + '。');
    if ((await input.inputValue()) === original) await input.fill(original.replace(/。$/, ''));
    await shot(page, 'edit');
    await button(page, '修正して保存').click();
    await check(button(page, '訂正する')).toBeVisible();
    await page.getByRole('link', { name: '話題へ戻る', exact: true }).click();
    await check(detail.getByRole('heading').first()).toBeVisible();
    result.correction = true;
    if (await button(detail, '対応に追加する声を選ぶ').isVisible()) await button(detail, '対応に追加する声を選ぶ').click();
    const add = detail.getByRole('button', { name: /^(対応に追加|この声を対応に追加)$/ }).first();
    if (!await add.isVisible()) {
      await page.goto(resultUrl);
      await grid.getByRole('button', { name: /展示|景観|景色|眺め|清掃|混雑|ごみ/ }).first().click();
      if (await button(detail, '対応に追加する声を選ぶ').isVisible()) await button(detail, '対応に追加する声を選ぶ').click();
    }
    await add.click();
    const dialog = page.getByRole('dialog', { name: '対応に追加' });
    await dialog.getByLabel('件名').fill('架空の操作確認');
    await button(dialog, '対応を登録').click();
    await page.getByRole('link', { name: '登録した対応を見る' }).click();
    await check(page.getByText('架空の操作確認', { exact: true }).first()).toBeVisible();
    await shot(page, 'case');
    result.case = true;
    await page.goto(resultUrl);
    await check(page.getByText('根拠が更新されたため、現在の概要を表示しています。')).toBeVisible();
    await check(overview).toHaveCount(0);
    await shot(page, 'after-correction');
    result.staleProtected = true;
  }
  assert.equal(generationRequests, 0);
  await ctx.close();
}
try {
  for (const site of sites) await runSite(site);
} finally {
  await fs.writeFile(path.join(output, origin.endsWith(':8041') ? 'editor-checks.json' : 'saved-checks.json'), JSON.stringify(details, null, 2) + '\n');
  await browser.close();
}
