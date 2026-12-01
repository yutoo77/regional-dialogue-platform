import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';

const input = [];
for await (const chunk of process.stdin) input.push(chunk);
const { origin, port, pin, target, members, expired } = JSON.parse(Buffer.concat(input).toString('utf8'));
assert.equal(origin, 'https://staff.rdp.example.test');
assert.ok(Number.isInteger(port) && port > 0 && port < 65536);
const output = process.argv[2];
const check = expect.configure({ timeout: 12000 });
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', args: [
  '--no-proxy-server',
  '--host-resolver-rules=MAP staff.rdp.example.test:443 127.0.0.1:' + port,
  '--ignore-certificate-errors-spki-list=' + pin,
] });
const proof = { browser: 'Chromium', tls: 'loopback certificate pinned to this process', provider: 'demo_fixture',
  issuer: 'local RS256 fixture', database: 'isolated PostgreSQL test schema' };
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const capture = (page, name) => page.screenshot({ path: path.join(output, name + '.png'), animations: 'disabled' });
const resultsURL = '/admin/results?' + new URLSearchParams({ survey_id: target.survey, period: 'all' });
const candidateURL = '/api/candidates/' + target.id;

async function session(role, viewport) {
  const member = members[role];
  const edge = { assertion: member.assertion };
  const context = await browser.newContext({ baseURL: origin, locale: 'ja-JP', viewport });
  // Represent the upstream Access gateway solely on this reserved test origin.
  await context.route('**/*', route => {
    if (new URL(route.request().url()).origin !== origin) return route.abort();
    return route.continue({ headers: { ...route.request().headers(), 'cf-access-jwt-assertion': edge.assertion } });
  });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  await page.goto('/admin/results');
  await page.getByLabel('ユーザー名').fill(member.username);
  await page.getByLabel('パスワード').fill(member.password);
  const loggedIn = page.waitForResponse(response => new URL(response.url()).pathname === '/api/auth/login');
  await button(page, 'ログイン').click();
  const response = await loggedIn;
  assert.equal(response.status(), 200);
  const cookie = (await response.headerValue('set-cookie')).toLowerCase().split(';').slice(1).map(s => s.trim());
  for (const attr of ['secure', 'httponly', 'samesite=strict', 'path=/api']) assert.ok(cookie.includes(attr));
  assert.ok(!cookie.some(attr => attr.startsWith('domain=')));
  const account = await response.json();
  assert.equal(account.account.role, role === 'other' ? 'viewer' : role);
  return { page, edge, csrf: account.csrf_token };
}

async function openVoice(page, summary) {
  await page.goto(resultsURL);
  await button(page, /悪かった点/).click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await check(single.getByRole('heading', { name: summary, exact: true })).toBeVisible();
  await button(single, '来訪者の発言').click();
  await check(page.getByRole('dialog', { name: '来訪者の発言' }).locator('mark').first()).toContainText(target.quote);
  return single;
}

try {
  const viewer = await session('viewer', { width: 390, height: 844 });
  await openVoice(viewer.page, target.summary);
  await capture(viewer.page, '01-viewer-390-source');
  await viewer.page.keyboard.press('Escape');
  const deniedEdit = await viewer.page.evaluate(async ({ url, revision, csrf }) => {
    const reply = await fetch(url, { method: 'PATCH', headers: { 'Content-Type': 'application/json', 'X-RDP-CSRF': csrf },
      body: JSON.stringify({ status: 'confirmed', expected_revision: revision, summary: '架空・閲覧者は訂正できません' }) });
    return reply.status;
  }, { url: candidateURL, revision: target.revision, csrf: viewer.csrf });
  assert.equal(deniedEdit, 403);
  proof.viewerReadQuote = true;
  proof.viewerEditStatus = deniedEdit;

  const editor = await session('editor', { width: 1440, height: 900 });
  const single = await openVoice(editor.page, target.summary);
  await capture(editor.page, '02-editor-1440-source');
  await editor.page.keyboard.press('Escape');
  await button(single, 'その他の操作').click();
  await single.getByRole('link', { name: '意見を修正' }).click();
  const detail = editor.page.getByRole('region', { name: '意見の詳細' });
  const draft = detail.getByRole('textbox', { name: '意見のまとめ', exact: true });
  const correction = '二階の展示室を出た所でエレベーターへの案内を見つけられなかった';
  await draft.fill(correction);
  editor.edge.assertion = expired;
  const attempt = () => editor.page.waitForResponse(response => new URL(response.url()).pathname === candidateURL &&
    response.request().method() === 'PATCH');
  const failedSave = attempt();
  await button(detail, '保存').click();
  const denied = await failedSave;
  assert.equal(denied.status(), 401);
  assert.equal(await denied.headerValue('x-rdp-check'), 'access');
  await check(detail.getByRole('alert')).toContainText('別のタブ');
  await check(draft).toHaveValue(correction);
  await capture(editor.page, '03-editor-expired-unsaved');
  editor.edge.assertion = members.editor.assertion;
  const savedPromise = attempt();
  await button(detail, '保存').click();
  const savedResponse = await savedPromise;
  assert.equal(savedResponse.status(), 200);
  const saved = await savedResponse.json();
  assert.equal(saved.revision, target.revision + 1);
  assert.equal(saved.summary, correction);
  assert.equal(saved.evidence[0].quote, target.quote);
  await openVoice(viewer.page, correction);
  proof.editorRetry = { expiredStatus: denied.status(), draftRetained: true, revisionIncrease: 1, visibleToViewer: true };
  const other = await session('other', { width: 820, height: 1180 });
  const sourceStatus = await other.page.evaluate(async id => (await fetch('/api/conversations/' + id)).status, target.conversation);
  assert.ok([403, 404].includes(sourceStatus));
  const ownSurveys = await other.page.evaluate(async () => (await (await fetch('/api/surveys')).json()).map(item => item.id));
  assert.ok(!ownSurveys.includes(target.survey));
  proof.otherFacilitySourceStatus = sourceStatus;
  proof.secureCookieVerified = true;
  proof.passed = true;
  await writeFile(path.join(output, 'result.json'), JSON.stringify(proof, null, 2), 'utf8');
  console.log('PASS: two staff accounts in one facility, source and correction, Access expiry, facility separation.');
} finally {
  await browser.close();
}
