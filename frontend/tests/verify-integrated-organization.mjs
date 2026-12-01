import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const [sessionFile, evidenceDir] = process.argv.slice(2);
assert.ok(sessionFile && evidenceDir, 'Pass the local integrated session file and a new evidence directory.');
const { base_url: baseURL, facilities } = JSON.parse(await readFile(sessionFile, 'utf8'));
assert.match(baseURL, /^http:\/\/127\.0\.0\.1:\d+$/);
await mkdir(evidenceDir);
const browser = await chromium.launch({ channel: 'msedge' });
const check = expect.configure({ timeout: 15000 });
const context = () => browser.newContext({ baseURL, viewport: { width: 1440, height: 900 }, locale: 'ja-JP' });
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const detail = page => page.getByRole('region', { name: '話題の詳細', exact: true });
const capture = (page, name) => page.screenshot({ path: path.join(evidenceDir, name + '.png'), animations: 'disabled' });
const proof = { browser: 'Microsoft Edge', provider: 'demo_fixture', data: 'fictional', passed: false };

async function json(response) {
  assert.ok(response.ok(), `${response.status()} ${new URL(response.url()).pathname}`);
  return response.json();
}

async function login(ctx, account, role) {
  const session = await json(await ctx.request.post('/api/auth/login', {
    data: account, headers: { Origin: baseURL },
  }));
  assert.equal(session.account.role, role);
  return session;
}

async function visit(guest, surveyId, messages) {
  await guest.goto('/visit/' + surveyId);
  await button(guest, 'はじめる').click();
  for (const text of messages) {
    await button(guest, '文字で入力').click();
    const draft = guest.getByRole('textbox', { name: '体験や感想', exact: true });
    await draft.fill(text);
    const response = guest.waitForResponse(reply => reply.request().method() === 'POST' &&
      /\/api\/visitor\/conversations\/[^/]+\/messages$/.test(new URL(reply.url()).pathname));
    await button(guest, '送る').click();
    const saved = await json(await response);
    assert.equal(saved.messages.filter(message => message.role === 'user').at(-1).text, text);
    await check(draft).toHaveCount(0);
  }
  const response = guest.waitForResponse(reply => reply.request().method() === 'POST' && reply.url().endsWith('/close'));
  await button(guest, '終了').click();
  const receipt = await response;
  assert.equal(receipt.status(), 202);
  const saved = await json(receipt);
  assert.equal(saved.processing_status, 'queued');
  await check(guest.getByRole('button', { name: '次の方へ', exact: true })).toBeVisible();
  return saved;
}

try {
  const staff = await context();
  const admin = await context();
  const visitor = await context();
  const health = await json(await visitor.request.get('/api/health'));
  check(health).toMatchObject({ ai_mode: 'demo', origin: 'demo_fixture', auth_required: true });
  const fixtures = await json(await visitor.request.get('/api/demo/fixtures'));
  const fixture = name => fixtures.find(item => item.id === name).messages;
  const editor = await login(staff, facilities.park.editor, 'editor');
  const administrator = await login(admin, facilities.park.admin, 'admin');
  assert.equal(editor.account.facility_id, administrator.account.facility_id);
  const survey = await json(await admin.request.post('/api/projects/start', {
    data: {
      title: '【架空】最終監査・話題と通信 ' + randomUUID().slice(0, 8),
      purpose: '公園で気づいた清掃、景色、騒音を聞く。',
      theme_profile: 'legacy_park',
    },
    headers: { 'X-RDP-CSRF': administrator.csrf_token, Origin: baseURL },
  }));
  assert.equal(survey.facility_id, editor.account.facility_id);
  proof.surveyId = survey.id;
  proof.editorId = editor.account.id;
  const results = params => '/admin/results?' + new URLSearchParams({ survey_id: survey.id, ...params });
  const readCandidates = async () => json(await staff.request.get('/api/candidates', { params: { survey_id: survey.id } }));
  const readThemes = async () => json(await staff.request.get('/api/themes', { params: { survey_id: survey.id, origin: 'demo_fixture' } }));
  const guest = await visitor.newPage();
  const event = await visit(guest, survey.id, fixture('event_attributes'));
  await visit(guest, survey.id, fixture('scenery_litter_noise'));
  await check.poll(async () => (await readCandidates()).length).toBe(5);

  const board = await staff.newPage();
  let abortResult = false;
  let abortSave = false;
  let resultFailures = 0;
  let saveFailures = 0;
  const resultPattern = '**/api/results?**';
  await board.route(resultPattern, route => {
    if (!abortResult) return route.continue();
    abortResult = false;
    resultFailures++;
    return route.abort('failed');
  });

  const filters = { period: '7', section: 'concern', q: 'ペットボトル' };
  await board.goto(results(filters));
  const cleaningCard = button(board.getByRole('region', { name: '話題', exact: true }), '清掃');
  await check(cleaningCard).toBeVisible();
  abortResult = true;
  const networkError = board.getByRole('alert').filter({ hasText: '意見の更新に失敗しました。' });
  await check(networkError).toBeVisible();
  await check(cleaningCard).toBeVisible();
  await capture(board, '01-retained-after-read-failure');
  await button(networkError, '再試行').click();
  await check(networkError).toHaveCount(0);
  assert.equal(resultFailures, 1);
  for (const [key, value] of Object.entries(filters)) assert.equal(new URL(board.url()).searchParams.get(key), value);

  await cleaningCard.click();
  const single = board.getByRole('region', { name: '個別の意見', exact: true });
  await check(single.getByRole('heading')).toContainText('ペットボトル');
  const original = button(single, '来訪者の発言');
  await original.click();
  await check(board.getByRole('dialog', { name: '来訪者の発言', exact: true }).locator('mark')).toContainText('ペットボトルが3本くらい');
  await board.keyboard.press('Escape');
  await check(original).toBeFocused();

  const before = (await readCandidates()).find(item => item.conversation_id === event.id && item.category === '清掃');
  assert.ok(before);
  const patch = '/api/candidates/' + before.id;
  await board.route('**' + patch, route => {
    if (!abortSave || route.request().method() !== 'PATCH') return route.continue();
    abortSave = false;
    saveFailures++;
    return route.abort('failed');
  });
  await single.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await single.getByRole('link', { name: '意見を修正', exact: true }).click();
  const edit = board.getByRole('region', { name: '意見の詳細' });
  const summary = edit.getByRole('textbox', { name: '意見のまとめ', exact: true });
  const revised = '展望台のベンチでペットボトルを約3本見かけたとの申告';
  await summary.fill(revised);
  await button(edit, '来訪者の発言').click();
  const editingURL = board.url();
  const newVisitor = await visit(guest, survey.id, fixture('event_attributes'));
  await check.poll(async () => (await readCandidates()).filter(item => item.conversation_id === newVisitor.id).length).toBe(2);
  await board.bringToFront();
  await check(summary).toHaveValue(revised);
  assert.equal(board.url(), editingURL);
  await check(edit.locator('mark')).toContainText('ペットボトルが3本くらい');
  const stay = board.waitForEvent('dialog').then(dialog => dialog.dismiss());
  await Promise.all([stay, board.getByRole('link', { name: '意見へ戻る', exact: true }).click()]);
  await check(summary).toHaveValue(revised);

  abortSave = true;
  const rejectedSave = board.waitForEvent('requestfailed', request =>
    request.method() === 'PATCH' && request.url().endsWith(patch));
  await button(edit, '保存').click();
  await rejectedSave;
  const saveError = edit.getByRole('alert').filter({ hasText: '接続できません' });
  await check(saveError).toContainText('入力を保持しています');
  await check(button(saveError, '入力を破棄して最新の内容を読み込む')).toHaveCount(0);
  // The edit request never reached the backend. Retrying should save just once.
  await check(button(edit, '保存')).toBeEnabled();
  await check(summary).toHaveValue(revised);
  const unchanged = (await readCandidates()).find(item => item.id === before.id);
  assert.equal(unchanged.revision, before.revision);
  assert.equal(unchanged.summary, before.summary);
  await capture(board, '02-unsaved-after-write-failure');
  const savedResponse = board.waitForResponse(response =>
    response.request().method() === 'PATCH' && response.url().endsWith(patch));
  await button(edit, '保存').click();
  const updated = await json(await savedResponse);
  assert.equal(updated.revision, before.revision + 1);
  assert.equal(updated.history.at(-1).actor_identity, editor.account.id);
  assert.deepEqual(updated.evidence, before.evidence);
  assert.deepEqual(updated.ai_proposal, before.ai_proposal);
  assert.equal(saveFailures, 1);
  await check(summary).toHaveCount(0);
  await board.getByRole('link', { name: '意見へ戻る', exact: true }).click();
  await check(single).toContainText(revised);
  for (const [key, value] of Object.entries(filters)) assert.equal(new URL(board.url()).searchParams.get(key), value);
  proof.recovery = { readFailures: resultFailures, saveFailures, sameDraft: true, singleRevision: updated.revision, sourceUnchanged: true };
  console.log('PASS staff list and editing recover from aborted requests');

  await board.goto(results({}));
  await check(board.getByRole('region', { name: '話題', exact: true })).toBeVisible();
  await check.poll(async () => (await readThemes()).state).toBe('current');
  const initial = (await readThemes()).themes;
  const cleaning = initial.find(theme => theme.label.startsWith('清掃'));
  const scenery = initial.find(theme => theme.label.startsWith('景色'));
  const noise = initial.find(theme => theme.label.includes('騒音'));
  assert.ok(cleaning && scenery && noise);
  const toOrganize = params => board.goto(results({ topic: params }));
  await toOrganize(cleaning.id);
  await detail(board).getByRole('button', { name: revised, exact: true }).click();
  await single.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await button(single, '分類・話題を変更').click();
  const voice = board.getByRole('dialog', { name: '話題と分類を編集', exact: true });
  await voice.getByLabel('操作').selectOption('move');
  await voice.getByLabel('移動先').selectOption(scenery.id);
  const moveNote = '最終監査・声の移動 ' + survey.id.slice(-8);
  await voice.getByLabel('変更メモ（任意）').fill(moveNote);
  await button(voice, '別の話題へ移す').click();
  await check(board.getByRole('status').filter({ hasText: '声を別の話題へ移しました' })).toBeVisible();
  assert.equal(new URL(board.url()).searchParams.get('topic'), scenery.id);
  const moved = (await readThemes()).themes.find(item => item.id === scenery.id);
  assert.ok(moved.member_ids.includes(before.id));
  assert.ok(moved.membership.find(member => member.observation_id === before.id).methods.includes('human_adjustment'));
  assert.deepEqual((await readCandidates()).find(item => item.id === before.id), updated);
  await capture(board, '03-topic-move');

  await toOrganize(noise.id);
  await button(detail(board), '話題を編集').click();
  const group = board.getByRole('dialog', { name: '話題を編集', exact: true });
  await group.getByLabel('操作').selectOption('merge');
  await group.getByLabel('まとめる先').selectOption(scenery.id);
  const mergeNote = '最終監査・話題の統合 ' + survey.id.slice(-8);
  await group.getByLabel('変更メモ（任意）').fill(mergeNote);
  await button(group, '別の話題にまとめる').click();
  await check(board.getByRole('status').filter({ hasText: '話題をまとめました' })).toBeVisible();
  await toOrganize(noise.id);
  await check(detail(board).getByRole('heading', { name: scenery.label, exact: true })).toBeVisible();
  const final = (await readThemes()).themes.find(item => item.id === scenery.id);
  assert.ok(final.aliases.includes(noise.id));
  assert.ok(noise.member_ids.every(id => final.member_ids.includes(id)));
  assert.deepEqual((await readCandidates()).find(item => item.id === before.id), updated);
  await detail(board).getByRole('listitem').getByRole('button').first().click();
  await button(single, '来訪者の発言').click();
  await check(board.getByRole('dialog', { name: '来訪者の発言', exact: true }).locator('mark').first()).toBeVisible();
  await capture(board, '04-merged-topic-source');
  proof.organization = {
    candidateId: before.id, sourceId: cleaning.id, destinationId: scenery.id, mergedId: noise.id, moveNote, mergeNote,
    preservedRevisionAndEvidence: true, oldLinkResolved: true,
  };
  console.log('PASS topic moves and merges persist while keeping source and old links');
  proof.passed = true;
} finally {
  await writeFile(path.join(evidenceDir, 'verification.json'), JSON.stringify(proof, null, 2) + '\n');
  await browser.close();
}
