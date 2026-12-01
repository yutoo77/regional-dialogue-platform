import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const [sessionFile, outputDir] = process.argv.slice(2);
assert.ok(sessionFile && outputDir, 'Pass the isolated fixture session and screenshot directory.');
const session = JSON.parse(await readFile(sessionFile, 'utf8'));
const baseURL = session.base_url;
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);
const browser = await chromium.launch({ channel: 'msedge' });
const check = expect.configure({ timeout: 15000 });
const desktop = { width: 1920, height: 1080 };
const laptop = { width: 1366, height: 768 };
const tablet = { width: 820, height: 1000 };
const mobile = { width: 390, height: 844 };
const museum = session.facilities.museum;
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });

async function json(response) {
  assert.ok(response.ok(), `${response.status()} ${new URL(response.url()).pathname}`);
  return response.json();
}

async function staff(role, facility = museum, viewport = desktop) {
  const phone = viewport.width <= 390;
  const context = await browser.newContext({ baseURL, viewport, locale: 'ja-JP', isMobile: phone, hasTouch: phone });
  const health = await json(await context.request.get('/api/health'));
  assert.equal(health.ai_mode, 'demo');
  assert.equal(health.auth_required, true);
  const login = await json(await context.request.post('/api/auth/login', {
    data: facility[role], headers: { Origin: baseURL },
  }));
  assert.equal(login.account.role, role);
  return { context, page: await context.newPage(), headers: { Origin: baseURL, 'X-RDP-CSRF': login.csrf_token } };
}

async function shot(page, file, fullPage = false) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'Horizontal overflow on ' + file);
  await page.mouse.move(0, 0);
  await page.screenshot({ path: path.join(outputDir, file + '.png'), animations: 'disabled', fullPage });
  console.log(file);
}

await mkdir(outputDir, { recursive: true });
try {
  const admin = await staff('admin');
  const fixtures = await json(await admin.context.request.get('/api/demo/fixtures'));
  const demoCase = fixtures.find(item => item.id === 'museum_mixed_visit');
  assert.ok(demoCase, 'Missing fictional museum case');
  const post = async (url, data) => json(await admin.context.request.post(url, { data, headers: admin.headers }));
  const survey = await post('/api/projects/start', {
    title: '【架空】星の展示と移動の聞き取り',
    purpose: '星座模型の体験、館内の移動、展示の案内を改善する。',
  });
  const conversation = await post('/api/conversations', { survey_id: survey.id });
  for (const text of demoCase.messages) await post('/api/conversations/' + conversation.id + '/messages', { text });
  await post('/api/conversations/' + conversation.id + '/finish');
  const url = (section, params = {}) => '/admin/' + section + '?' + new URLSearchParams({ survey_id: survey.id, ...params });

  const editor = await staff('editor');
  const { page } = editor;
  await page.goto(url('results'));
  const topics = page.getByRole('region', { name: '話題', exact: true });
  const direction = button(topics, /^案内/).first();
  await check(direction).toHaveText('案内');
  await check(topics).not.toContainText('星座模型');
  await check(button(topics, /展示/).first()).toBeVisible();
  await shot(page, '01-opinions-desktop');
  await page.setViewportSize(laptop);
  await shot(page, '02-opinions-laptop');

  await direction.click();
  const detail = page.getByRole('region', { name: '話題の詳細' });
  const listRow = detail.getByRole('button', { name: /エレベーター/ }).first();
  const row = page.getByRole('region', { name: '個別の意見', exact: true });
  await check(listRow).toBeVisible();
  await shot(page, '03-topic');
  await listRow.click();
  const original = button(row, '来訪者の発言');
  await original.hover();
  await check(page.locator('.staff-tool-hint')).toHaveText('来訪者の発言');
  await page.screenshot({ path: path.join(outputDir, '14-statement-hint.png'), animations: 'disabled' });
  await original.click();
  const panel = page.getByRole('dialog', { name: '来訪者の発言' });
  await check(panel.locator('mark').first()).toBeVisible();
  await shot(page, '04-statements');
  await page.keyboard.press('Escape');
  await check(original).toBeFocused();

  await row.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await check(row.getByRole('link', { name: '意見を修正', exact: true })).toBeVisible();
  await shot(page, '15-opinion-menu');
  await row.getByRole('link', { name: '意見を修正', exact: true }).click();
  const edit = page.getByRole('region', { name: '意見の詳細' });
  const draft = edit.getByRole('textbox', { name: '意見のまとめ', exact: true });
  await check(draft).toBeVisible();
  await button(edit, '来訪者の発言').click();
  await check(edit.locator('mark').first()).toBeVisible();
  await shot(page, '05-edit');
  const revised = '2階の展示室出口付近でエレベーター案内を見つけられなかった';
  await draft.fill(revised);
  await button(edit, '保存').click();
  await check(draft).toHaveCount(0);
  await edit.getByRole('button', { name: '変更履歴', exact: true }).click();
  await check(edit).toContainText(revised);
  await page.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await check(row).toContainText(revised);
  await row.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await button(row, '対応に追加').click();
  const add = page.getByRole('dialog', { name: '対応に追加' });
  const issue = '展示室出口のエレベーター表示を確認する';
  await add.getByLabel('件名').fill(issue);
  await add.getByText('担当・メモ', { exact: true }).click();
  await add.getByLabel('メモ（任意）').fill('出口の案内板からエレベーターへの矢印が見えるか確かめる。');
  await button(add, '対応を登録').click();
  const caseLink = row.getByRole('link', { name: '登録した対応を見る', exact: true });
  const issueUrl = await caseLink.getAttribute('href');
  assert.ok(new URL(issueUrl, baseURL).searchParams.get('issue_id'));
  await caseLink.click();
  const issueDetail = page.getByRole('region', { name: '対応の詳細' });
  await check(issueDetail.getByRole('heading', { name: issue })).toBeVisible();
  await shot(page, '06-response');
  await button(issueDetail, '編集').click();
  const changed = '出口に立ち、案内板と矢印を確認する。';
  await issueDetail.getByLabel('対応メモ', { exact: true }).fill(changed);
  await button(issueDetail, '保存').click();
  await check(issueDetail.getByText(changed, { exact: true })).toBeVisible();
  await check(button(issueDetail, '編集')).toBeVisible();
  await issueDetail.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await check(row.locator('[id^="opinion-voice-"]')).toBeFocused();

  await button(page.getByRole('navigation'), '傾向').click();
  await check(page.getByRole('heading', { name: '傾向', exact: true })).toBeVisible();
  await check(page.locator('.insight-stats').first()).toBeHidden();
  await check(page.getByLabel('分析の場所', { exact: true })).toBeHidden();
  await check(page.locator('.trend-voices')).toContainText('星座模型');
  await shot(page, '07-trends', true);
  await page.getByText('詳細な集計', { exact: true }).click();
  await check(page.getByRole('heading', { name: /場所/ }).first()).toBeVisible();

  await admin.page.setViewportSize(laptop);
  await admin.page.goto(url('knowledge'));
  await check(admin.page.getByRole('heading', { name: '案内資料', exact: true })).toBeVisible();
  const documentName = '星座模型の体験案内';
  await button(admin.page, '資料を追加').click();
  await admin.page.getByLabel('資料名', { exact: true }).fill(documentName);
  await admin.page.getByLabel('案内する内容', { exact: true }).fill('模型は展示室入口から順に見学できます。');
  await button(admin.page, '資料を保存').click();
  const document = admin.page.getByRole('region', { name: '案内資料の詳細' });
  await check(document).toContainText('展示室入口');
  await shot(admin.page, '08-knowledge');
  await button(document, '編集').click();
  await admin.page.getByLabel('案内する内容', { exact: true }).fill('模型は入口左側で体験できます。');
  await button(admin.page, '新しい版として保存').click();
  await check(document).toContainText('入口左側');
  await document.getByText('出典・版履歴', { exact: true }).click();
  await check(document.getByText(/第2版/).first()).toBeVisible();

  await page.setViewportSize(tablet);
  await page.goto(url('results'));
  await check(topics).toBeVisible();
  await shot(page, '09-opinions-tablet');

  await page.setViewportSize(mobile);
  await page.goto(url('results'));
  await direction.click();
  await listRow.click();
  await row.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await row.getByRole('link', { name: '意見を修正', exact: true }).click();
  await check(draft).toBeVisible();
  await shot(page, '12-edit-mobile');
  await page.goto(issueUrl);
  await check(issueDetail.getByRole('heading', { name: issue })).toBeVisible();
  await shot(page, '13-response-mobile');

  const viewer = await staff('viewer', museum, mobile);
  await viewer.page.goto(url('results'));
  const mobileTopics = viewer.page.getByRole('region', { name: '話題', exact: true });
  await check(button(mobileTopics, /^案内/).first()).toHaveText('案内');
  await shot(viewer.page, '10-opinions-mobile');
  await button(mobileTopics, /^案内/).first().click();
  const mobileTopic = viewer.page.getByRole('region', { name: '話題の詳細' });
  await mobileTopic.getByRole('listitem').getByRole('button').first().click();
  const mobileVoice = viewer.page.getByRole('region', { name: '個別の意見' });
  await check(button(mobileVoice, 'その他の操作')).toHaveCount(0);
  await button(mobileVoice, '来訪者の発言').first().click();
  const mobileSource = viewer.page.getByRole('dialog', { name: '来訪者の発言' });
  await check(mobileSource).toHaveAttribute('aria-modal', 'false');
  await check(mobileSource.locator('mark').first()).toBeVisible();
  await shot(viewer.page, '11-statements-mobile');
  await viewer.page.keyboard.press('Escape');
  await check(mobileSource).toHaveCount(0);
  await viewer.page.goto(url('knowledge'));
  await check(button(viewer.page, '資料を追加')).toHaveCount(0);
  const other = await staff('viewer', session.facilities.park);
  assert.equal((await other.context.request.get('/api/results?survey_id=' + survey.id)).status(), 404);
  console.log('PASS saved correction, case update, document revision, viewer restrictions and facility isolation');
} finally {
  await browser.close();
}
