import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const [sessionFile, outputDir, httpsOrigin] = process.argv.slice(2);
assert.ok(sessionFile && outputDir, 'Pass the ignored integrated session file and a new evidence directory.');
const { base_url: sessionOrigin, facilities } = JSON.parse(await readFile(sessionFile, 'utf8'));
const baseURL = httpsOrigin || sessionOrigin;
const isHttpsRehearsal = !!httpsOrigin;
if (isHttpsRehearsal) {
  const origin = new URL(httpsOrigin);
  assert.equal(origin.origin, httpsOrigin);
  assert.equal(origin.protocol, 'https:');
  assert.match(origin.hostname, /^(?:127\.0\.0\.1|(?:[a-z0-9-]+\.)*localhost)$/);
} else {
  const origin = new URL(baseURL);
  assert.equal(origin.origin, baseURL);
  assert.equal(origin.protocol, 'http:');
  assert.equal(origin.hostname, '127.0.0.1');
  assert.ok(origin.port, 'Pass an explicit port for the loopback demo server.');
}
await mkdir(outputDir, { recursive: true });
const check = expect.configure({ timeout: 15000 });
const browser = await chromium.launch({
  channel: 'msedge', args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
});
const desktop = { width: 1440, height: 900 };
const context = () => browser.newContext({
  baseURL, viewport: desktop, locale: 'ja-JP',
  // This switch only permits the explicitly verified loopback rehearsal origin.
  ignoreHTTPSErrors: isHttpsRehearsal,
});
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const heading = (scope, name) => scope.getByRole('heading', { name, exact: true });
const topicGrid = page => page.getByRole('region', { name: '話題', exact: true });
const single = page => page.getByRole('region', { name: '個別の意見', exact: true });
const source = page => page.getByRole('dialog', { name: '来訪者の発言', exact: true });
const results = (id, params = {}) => '/admin/results?' + new URLSearchParams({ survey_id: id, ...params });
const screenshots = [];
const steps = [];
const capture = async (page, name) => {
  await page.screenshot({ path: path.join(outputDir, name + '.png'), animations: 'disabled' });
  screenshots.push(name + '.png');
};
const record = (name, details) => {
  steps.push({ name, ...details });
  console.log('PASS', name);
};

async function json(response) {
  assert.ok(response.ok(), `${response.status()} ${new URL(response.url()).pathname}`);
  return response.json();
}

async function login(ctx, credentials, role) {
  const page = await ctx.newPage();
  await page.goto('/admin');
  await heading(page, '職員ログイン').waitFor();
  await page.getByLabel('ユーザー名').fill(credentials.username);
  await page.getByLabel('パスワード').fill(credentials.password);
  const loginResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/api/auth/login');
  await button(page, 'ログイン').click();
  const authResponse = await loginResponse;
  await json(authResponse);
  if (isHttpsRehearsal) {
    const setCookie = await authResponse.headerValue('set-cookie');
    assert.ok(setCookie);
    const cookie = setCookie.split(';').slice(1).map(value => value.trim().toLowerCase());
    for (const attribute of ['secure', 'httponly', 'samesite=strict', 'path=/api']) {
      assert.ok(cookie.includes(attribute), 'Missing staff cookie attribute: ' + attribute);
    }
    assert.ok(!cookie.some(value => value.startsWith('domain=')), 'Staff cookie must stay scoped to its host.');
  }
  const session = await json(await ctx.request.get('/api/auth/session'));
  assert.equal(session.account.role, role);
  return { page, session };
}

async function overview(page) {
  await check(heading(page, '意見')).toBeVisible();
  await check(page.getByText(/意見を読み込/)).toHaveCount(0);
}

async function send(page, text) {
  await button(page, '文字で入力').click();
  const input = page.getByRole('textbox', { name: '体験や感想', exact: true });
  await input.fill(text);
  const result = page.waitForResponse(response =>
    response.request().method() === 'POST' && /\/api\/visitor\/conversations\/[^/]+\/messages$/.test(new URL(response.url()).pathname));
  await button(page, '送る').click();
  const saved = await json(await result);
  assert.equal(saved.messages.filter(item => item.role === 'user').at(-1).text, text);
  await check(input).toHaveCount(0);
  return saved;
}

async function close(page) {
  const response = page.waitForResponse(value => value.request().method() === 'POST' && value.url().endsWith('/close'));
  await button(page, '終了').click();
  const accepted = await response;
  assert.equal(accepted.status(), 202);
  const saved = await json(accepted);
  assert.equal(saved.processing_status, 'queued');
  await check(page.getByRole('button', { name: '次の方へ', exact: true })).toBeVisible();
  return saved;
}

async function candidates(ctx, id, conversationId) {
  return (await json(await ctx.request.get('/api/candidates?survey_id=' + id)))
    .filter(item => item.conversation_id === conversationId);
}

async function checkSource(page, label, quote) {
  await button(topicGrid(page), label).first().click();
  await check(single(page).getByRole('heading')).toBeVisible();
  await button(single(page), '来訪者の発言').click();
  await check(source(page).locator('mark').filter({ hasText: quote }).first()).toBeVisible();
}

const suffix = randomUUID().slice(0, 7);
const surveyTitle = '【架空】星の展示と移動の聞き取り ' + suffix;
const guideName = 'つむぎ・統合案内';
const documentName = '【架空】プラネタリウムの入場案内 ' + suffix;
const documentText = 'この架空の展示館では、プラネタリウムの入場前に入口の案内札で時刻を確かめてください。';
let failed = true;

try {
  const admin = await context();
  const visitor = await context();
  const staff = await context();
  const readOnly = await context();
  const park = await context();
  const health = await json(await visitor.request.get('/api/health'));
  check(health).toMatchObject({ ai_mode: 'demo', origin: 'demo_fixture', auth_required: true, generation_enabled: true });
  assert.equal((await visitor.request.get('/api/surveys')).status(), 401);
  const list = await json(await visitor.request.get('/api/demo/fixtures'));
  const getFixture = id => {
    const fixture = list.find(item => item.id === id);
    assert.ok(fixture, 'Missing demonstration fixture: ' + id);
    return fixture.messages;
  };
  const mixed = getFixture('museum_mixed_visit');
  const rest = getFixture('rest_area_feedback');
  const correction = getFixture('correction');
  const declined = getFixture('declined_location');

  const { page: adminPage, session: adminSession } = await login(admin, facilities.museum.admin, 'admin');
  await adminPage.goto('/admin/start');
  await adminPage.getByLabel('声を集める場所・調査名').fill(surveyTitle);
  await adminPage.getByLabel('知りたいこと・調査目的').fill('星座模型の展示体験や、館内の案内と休憩設備への意見を聞く。');
  const created = adminPage.waitForResponse(response => response.url().endsWith('/api/projects/start'));
  await button(adminPage, 'この目的で収集を始める').click();
  const survey = await json(await created);
  assert.equal(survey.facility_id, adminSession.account.facility_id);
  assert.ok(survey.active_schema_id);
  await check(adminPage.getByRole('region', { name: '収集の準備完了' })).toBeVisible();
  await capture(adminPage, '01-admin-setup');

  await adminPage.goto('/admin/surveys?survey_id=' + survey.id + '#visitor-publication');
  await check(adminPage.getByLabel('来訪者用URL')).toHaveValue(baseURL + '/visit/' + survey.id);
  const publication = adminPage.locator('#visitor-publication');
  await check(publication.getByRole('status')).toHaveText('非掲載');
  await button(publication, '一覧に掲載する').click();
  await check(publication.getByRole('status')).toHaveText('掲載中');
  await adminPage.reload();
  await check(publication.getByRole('status')).toHaveText('掲載中');

  await adminPage.goto('/admin/guide?survey_id=' + survey.id);
  const basic = adminPage.getByRole('region', { name: '案内役の基本設定' });
  await button(basic, '基本設定を編集').click();
  const guideInput = adminPage.getByRole('textbox', { name: '案内役の名前', exact: true });
  const revisedGuideName = (await guideInput.inputValue()) === guideName ? guideName + '・星' : guideName;
  await guideInput.fill(revisedGuideName);
  await button(adminPage, '設定を保存').click();
  await check(basic.getByText(revisedGuideName, { exact: true })).toBeVisible();
  await adminPage.reload();
  await check(basic.getByText(revisedGuideName, { exact: true })).toBeVisible();
  const museumGuide = await json(await admin.request.get('/api/staff/visitor-guide'));
  await capture(adminPage, '02-admin-guide');

  await adminPage.goto('/admin/topic-display?survey_id=' + survey.id);
  const displayName = '体験展示';
  await check(adminPage.getByLabel('収集設定の版')).toHaveValue(survey.active_schema_id);
  const categoryNames = await adminPage.locator('.topic-display-name strong').allTextContents();
  // The active schema is the source of truth for the fixture's good-experience category.
  const exhibitionCategory = categoryNames.includes('展示体験') ? '展示体験' : '景観';
  await adminPage.getByLabel(exhibitionCategory + 'の表示名').fill(displayName);
  await adminPage.getByLabel(exhibitionCategory + 'のアイコン').selectOption('exhibition');
  await button(adminPage, '表示設定を保存').click();
  await check(adminPage.getByText('分類の表示設定を保存しました。')).toBeVisible();
  await adminPage.reload();
  await check(adminPage.getByLabel('収集設定の版')).toHaveValue(survey.active_schema_id);
  await check(adminPage.getByLabel(exhibitionCategory + 'の表示名')).toHaveValue(displayName);
  await check(adminPage.getByLabel(exhibitionCategory + 'のアイコン')).toHaveValue('exhibition');

  await adminPage.goto('/admin/knowledge?survey_id=' + survey.id);
  await button(adminPage, '資料を追加').click();
  await adminPage.getByLabel('資料名', { exact: true }).fill(documentName);
  await adminPage.getByLabel('案内する内容', { exact: true }).fill(documentText);
  await adminPage.getByLabel('資料の使用状態', { exact: true }).selectOption('active');
  await adminPage.getByLabel('適用開始日', { exact: true }).fill('2026-01-01');
  await adminPage.getByText('出典と資料の種類', { exact: true }).click();
  const sourceType = adminPage.getByLabel('資料の種類', { exact: true });
  await check(sourceType).toBeVisible();
  await sourceType.selectOption('fictional');
  await button(adminPage, '資料を保存').click();
  await check(heading(adminPage, documentName)).toBeVisible();
  await adminPage.reload();
  await button(adminPage, new RegExp(documentName)).click();
  await check(adminPage.getByText(documentText, { exact: true })).toBeVisible();
  await capture(adminPage, '03-admin-document');
  record('admin-created, published, and reopened survey, guide, display and knowledge', {
    surveyId: survey.id, schemaId: survey.active_schema_id, guideRevision: museumGuide.revision,
  });

  const { page: board, session: editorSession } = await login(staff, facilities.museum.editor, 'editor');
  const options = { period: '7', section: 'concern', q: 'エレベーター' };
  await board.goto(results(survey.id, options));
  await overview(board);
  await check(board.getByText('条件に合う意見はありません。', { exact: true })).toBeVisible();
  let reloads = 0;
  board.on('request', request => {
    if (request.isNavigationRequest() && request.resourceType() === 'document') reloads++;
  });
  const guest = await visitor.newPage();
  await guest.goto('/visit');
  const chooser = guest.getByLabel('ヒアリングする調査', { exact: true });
  await chooser.selectOption({ label: surveyTitle });
  await check(guest.locator('.visitor-speaker')).toHaveText(revisedGuideName);
  await check(guest.locator('canvas[data-avatar-canvas]').first()).toBeVisible();
  await capture(guest, '04-visitor-desktop');
  await button(guest, 'はじめる').click();
  const firstPost = guest.waitForRequest(request =>
    request.method() === 'POST' && /\/api\/visitor\/conversations\/[^/]+\/messages$/.test(new URL(request.url()).pathname));
  const start = await send(guest, mixed[0]);
  if (isHttpsRehearsal) {
    const cookie = (await visitor.cookies(baseURL + '/api/visitor/surveys')).find(item => item.name === 'rdp_visitor');
    assert.ok(cookie?.secure && cookie?.httpOnly && cookie?.sameSite === 'Strict');
    assert.equal(cookie.path, '/api');
  }
  const submitted = (await firstPost).postDataJSON();
  assert.ok(submitted.client_message_id);
  const repeatedMessage = await json(await visitor.request.post('/api/visitor/conversations/' + start.id + '/messages', {
    data: submitted, headers: { 'X-RDP-Visitor': '1', Origin: baseURL },
  }));
  assert.deepEqual(repeatedMessage.messages.map(item => item.id), start.messages.map(item => item.id));
  const firstMessageId = start.messages.find(item => item.role === 'user').id;
  const savedBeforeClose = await json(await staff.request.get('/api/conversations/' + start.id));
  assert.equal(savedBeforeClose.messages.find(item => item.id === firstMessageId).text, mixed[0]);
  await send(guest, mixed[1]);
  const closed = await close(guest);
  await guest.screenshot({ path: path.join(outputDir, '05-visitor-saved.png'), animations: 'disabled' });
  screenshots.push('05-visitor-saved.png');
  await board.bringToFront();
  const processing = board.getByText('1会話を整理中。', { exact: true });
  await check(processing).toBeVisible();
  await capture(board, '05b-staff-processing-desktop');
  await check(board.getByText(/新着の意見が1件届きました/)).toBeVisible({ timeout: 20000 });
  assert.equal(reloads, 0);
  const extracted = await candidates(staff, survey.id, closed.id);
  assert.equal(extracted.length, 2);
  const concern = extracted.find(item => item.sentiment === 'negative');
  const positive = extracted.find(item => item.sentiment === 'positive');
  assert.ok(concern && positive);
  assert.equal(concern.schema_id, survey.active_schema_id);
  assert.ok(concern.evidence.some(item => item.message_id === firstMessageId));
  assert.ok(positive.evidence.some(item => item.message_id === firstMessageId));
  await capture(board, '06-staff-arrival-desktop');
  const beforeCloseAgain = await json(await visitor.request.post('/api/visitor/conversations/' + closed.id + '/close', {
    data: {}, headers: { 'X-RDP-Visitor': '1', Origin: baseURL },
  }));
  assert.equal(beforeCloseAgain.id, closed.id);
  const raw = await json(await staff.request.get('/api/conversations/' + closed.id));
  const jobs = (await json(await staff.request.get('/api/jobs?survey_id=' + survey.id)))
    .filter(item => item.task === 'extraction' && item.conversation_id === closed.id);
  assert.equal(jobs.length, 1);
  assert.equal(jobs[0].attempts, 1);
  assert.deepEqual(raw.messages.filter(item => item.role === 'user').map(item => item.text), mixed);
  assert.deepEqual((await candidates(staff, survey.id, closed.id)).map(item => item.id), extracted.map(item => item.id));
  await button(guest, '次の方へ').click();
  await check(button(guest, 'はじめる')).toBeVisible();
  assert.equal((await visitor.request.get('/api/visitor/conversations/' + closed.id)).status(), 404);

  const topicName = await topicGrid(board).getByRole('button').first().innerText();
  await checkSource(board, topicName, '2階のエレベーター');
  await capture(board, '07-staff-source-desktop');
  await board.keyboard.press('Escape');
  const topicBefore = new URL(board.url()).searchParams.get('topic');
  await single(board).getByRole('button', { name: 'その他の操作', exact: true }).first().click();
  await single(board).getByRole('link', { name: '意見を修正', exact: true }).first().click();
  const editor = board.getByRole('region', { name: '意見の詳細' });
  const desired = '2階の展示室の出口付近でエレベーター案内を見つけられなかった';
  await editor.getByRole('textbox', { name: '意見のまとめ', exact: true }).fill(desired);
  const patch = '/api/candidates/' + concern.id;
  if (isHttpsRehearsal) {
    const originalPath = '/api/conversations/' + closed.id;
    assert.equal((await visitor.request.get(originalPath)).status(), 401);
    const allowedOriginal = await staff.request.get(originalPath);
    assert.equal(allowedOriginal.status(), 200);
    assert.match(allowedOriginal.headers()['cache-control'], /no-store/);
    const data = { expected_revision: concern.revision, status: concern.status, summary: desired };
    const missingCsrf = await staff.request.patch(patch, { data, headers: { Origin: baseURL } });
    assert.equal(missingCsrf.status(), 403);
    const missingOrigin = await staff.request.patch(patch, {
      data, headers: { 'X-RDP-CSRF': editorSession.csrf_token },
    });
    assert.equal(missingOrigin.status(), 403);
    const foreignOrigin = await staff.request.patch(patch, {
      data, headers: { Origin: 'https://different-origin.invalid', 'X-RDP-CSRF': editorSession.csrf_token },
    });
    assert.equal(foreignOrigin.status(), 403);
    const unchecked = await candidates(staff, survey.id, closed.id);
    assert.equal(unchecked.find(item => item.id === concern.id).revision, concern.revision);
    record('HTTPS staff cookie, anonymous original refusal and write-origin/CSRF checks', {
      secureCookies: true, privateOriginal: true, anonymousOriginal: 401,
      missingCsrf: 403, missingOrigin: 403, foreignOrigin: 403,
    });
  }
  const edited = board.waitForResponse(response => response.request().method() === 'PATCH' && response.url().endsWith(patch));
  await button(editor, '保存').click();
  const updated = await json(await edited);
  assert.equal(updated.revision, concern.revision + 1);
  assert.equal(updated.history.at(-1).actor_identity, editorSession.account.id);
  assert.deepEqual(updated.evidence, concern.evidence);
  assert.deepEqual(updated.ai_proposal, concern.ai_proposal);
  const conflict = await admin.request.patch(patch, {
    headers: { Origin: baseURL, 'X-RDP-CSRF': adminSession.csrf_token },
    data: { expected_revision: concern.revision, status: concern.status, summary: '上書きされてはならない内容' },
  });
  assert.equal(conflict.status(), 409);
  await board.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await check(single(board)).toContainText(desired);
  await single(board).getByRole('button', { name: 'その他の操作', exact: true }).first().click();
  await button(single(board), '対応に追加').click();
  const caseDialog = board.getByRole('dialog', { name: '対応に追加', exact: true });
  const issueTitle = '2階展示室の案内表示を確認する';
  await caseDialog.getByLabel('件名').fill(issueTitle);
  await button(caseDialog, '対応を登録').click();
  await single(board).getByRole('link', { name: '登録した対応を見る', exact: true }).click();
  const caseDetail = board.getByRole('region', { name: '対応の詳細', exact: true });
  await check(heading(caseDetail, issueTitle)).toBeVisible();
  await button(caseDetail, '編集').click();
  await caseDetail.getByLabel('対応メモ').fill('展示室の出口からの見え方を確認する。');
  await button(caseDetail, '保存').click();
  await check(board.getByRole('status').filter({ hasText: '対応を保存しました。' })).toBeVisible();
  await check(caseDetail.locator('.insight-case-note')).toHaveText('展示室の出口からの見え方を確認する。');
  await capture(board, '08-staff-case-desktop');
  await caseDetail.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await check(single(board)).toContainText(desired);
  const returned = new URL(board.url()).searchParams;
  assert.equal(returned.get('topic'), topicBefore);
  for (const [name, value] of Object.entries(options)) assert.equal(returned.get(name), value);
  record('visitor mixed experience to staff, source, correction, case and return', {
    twoDistinctVoices: true, pendingReceipt: true, noDocumentReloadsBeforeArrival: reloads === 0,
    preservedOriginalAndProposal: true, staleEditStatus: 409, repeatedMessageKeptSameIds: true, extractionJobs: jobs.length,
  });

  await board.goto(results(survey.id, { section: 'positive' }));
  await checkSource(board, displayName, '星座模型を自分で動かせた');
  await board.keyboard.press('Escape');
  await guest.goto('/visit/' + survey.id);
  await button(guest, 'はじめる').click();
  const inquiry = await send(guest, rest[0]);
  await check(guest.locator('.visitor-line')).toContainText('2階の銀色の扉の前');
  await check(guest.locator('.visitor-caption')).toContainText('架空資料');
  await capture(guest, '09-visitor-guidance');
  for (const text of rest.slice(1)) await send(guest, text);
  const restClosed = await close(guest);
  assert.equal(restClosed.id, inquiry.id);
  await check.poll(async () => (await candidates(staff, survey.id, restClosed.id)).length, { timeout: 20000 }).toBe(3);
  const restVoices = await candidates(staff, survey.id, restClosed.id);
  assert.deepEqual(restVoices.map(item => item.kind).sort(), ['appreciation', 'inquiry', 'problem']);
  record('fictional facility guidance, separate inquiry, praise and concern', {
    referenceFromSameFacility: true, kinds: restVoices.map(item => item.kind),
  });

  for (const [fixture, type] of [[correction, 'correction'], [declined, 'decline']]) {
    await guest.goto('/visit/' + survey.id);
    await button(guest, 'はじめる').click();
    for (const message of fixture) await send(guest, message);
    if (type === 'decline') await check(guest.locator('.visitor-line')).toContainText(/大丈夫|承知/);
    const receipt = await close(guest);
    await check.poll(async () => (await candidates(staff, survey.id, receipt.id)).length).toBe(1);
    const [voice] = await candidates(staff, survey.id, receipt.id);
    if (type === 'correction') {
      assert.equal(voice.location, '展望台のベンチ');
      assert.equal(voice.evidence.length, 2);
      await board.goto(results(survey.id, { section: 'concern', q: '壊れていた' }));
      await button(topicGrid(board), /.+/).first().click();
      const row = single(board);
      await check(row.getByRole('heading')).toContainText('壊れていた');
      await row.getByRole('button', { name: 'その他の操作', exact: true }).click();
      await button(row, '分類・話題を変更').click();
      const organize = board.getByRole('dialog', { name: '話題と分類を編集', exact: true });
      await organize.getByLabel('操作').selectOption('category');
      await organize.getByRole('combobox', { name: '分類', exact: true }).selectOption('案内');
      const changedCategory = board.waitForResponse(response =>
        response.request().method() === 'PATCH' && response.url().endsWith('/api/candidates/' + voice.id));
      await button(organize, '分類を変える').click();
      const categorized = await json(await changedCategory);
      assert.equal(categorized.category, '案内');
      assert.deepEqual(categorized.evidence, voice.evidence);
      assert.deepEqual(categorized.ai_proposal, voice.ai_proposal);
    } else {
      assert.equal(voice.location, null);
      assert.ok(voice.confirmation_points.some(point => point.resolution === 'declined'));
    }
  }
  record('corrected location, staff classification and declined detail', {
    noInventedDeclinedLocation: true, preservedOriginalAndProposal: true,
  });

  const { page: viewerPage, session: viewerSession } = await login(readOnly, facilities.museum.viewer, 'viewer');
  const { session: parkSession } = await login(park, facilities.park.admin, 'admin');
  assert.notEqual(parkSession.account.facility_id, adminSession.account.facility_id);
  const parkGuide = await json(await park.request.get('/api/staff/visitor-guide'));
  assert.notEqual(parkGuide.profile.display_name, museumGuide.profile.display_name);
  const forbidden = await readOnly.request.patch(patch, {
    data: { expected_revision: updated.revision, status: updated.status, summary: '閲覧者による不許可編集' },
    headers: { Origin: baseURL, 'X-RDP-CSRF': viewerSession.csrf_token },
  });
  assert.equal(forbidden.status(), 403);
  assert.equal((await staff.request.get('/api/staff/visitor-guide')).status(), 403);
  assert.equal((await park.request.get('/api/results?survey_id=' + survey.id)).status(), 404);
  assert.equal((await park.request.get('/api/conversations/' + closed.id)).status(), 404);
  assert.equal((await park.request.get('/api/knowledge?facility_id=' + adminSession.account.facility_id)).status(), 404);
  const parkDocuments = await json(await park.request.get('/api/knowledge?facility_id=' + parkSession.account.facility_id));
  assert.ok(parkDocuments.some(document => document.content.includes('東入口すぐの青い屋根')));
  assert.ok(parkDocuments.every(document => document.facility_id === parkSession.account.facility_id));
  const museumPublic = await json(await visitor.request.get('/api/visitor/surveys/' + survey.id));
  const parkPublic = await json(await visitor.request.get('/api/visitor/surveys/' + facilities.park.survey_id));
  assert.notEqual(parkPublic.character.display_name, museumPublic.character.display_name);
  record('read-only viewer, editor permissions and two facility boundaries', { viewer: 403, foreignScope: 404 });

  for (const size of [{ width: 820, height: 1180 }, { width: 390, height: 844 }]) {
    await viewerPage.setViewportSize(size);
    await viewerPage.goto(results(survey.id, options));
    await overview(viewerPage);
    await check(topicGrid(viewerPage).getByRole('button').first()).toBeVisible();
    assert.ok(await viewerPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await capture(viewerPage, '10-staff-' + size.width);
    const name = await topicGrid(viewerPage).getByRole('button').first().innerText();
    await checkSource(viewerPage, name, 'エレベーター');
    await check(single(viewerPage).getByRole('link', { name: '意見を修正', exact: true })).toHaveCount(0);
    await capture(viewerPage, '11-source-' + size.width);
    await guest.setViewportSize(size);
    await guest.goto('/visit/' + survey.id);
    await check(button(guest, 'はじめる')).toBeVisible();
    assert.ok(await guest.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await capture(guest, '12-visitor-' + size.width);
  }
  record('tablet and smartphone staff and visitor screens', { sizes: [820, 390], noHorizontalOverflow: true });
  failed = false;
} finally {
  await writeFile(path.join(outputDir, 'journey.json'), JSON.stringify({
    outcome: failed ? 'incomplete' : 'passed', browser: 'Microsoft Edge', browserVersion: browser.version(),
    baseURL, httpsRehearsal: isHttpsRehearsal, data: 'fictional', provider: 'demo_fixture', steps, screenshots,
  }, null, 2) + '\n');
  await browser.close();
}
