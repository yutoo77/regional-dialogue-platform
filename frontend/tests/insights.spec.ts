import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';

async function seed(request: APIRequestContext, conversationCount = 2) {
  const survey = await (await request.post('/api/surveys', { data: {
    title: '架空・声の分析と改善検討', purpose: '原文を根拠に清掃の改善を検討する。',
    collection_targets: '景観、清掃、騒音、場所', reference_material: '',
  } })).json();
  const schema = await (await request.post(`/api/surveys/${survey.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();
  const fixture = (await (await request.get('/api/demo/fixtures')).json()).find((f: { id: string }) => f.id === 'scenery_litter_noise');
  const candidates = [];
  for (let index = 0; index < conversationCount; index += 1) {
    let conversation = await (await request.post('/api/conversations', { data: { survey_id: survey.id } })).json();
    for (const text of fixture.messages) conversation = await (await request.post(`/api/conversations/${conversation.id}/messages`, { data: { text } })).json();
    conversation = await (await request.post(`/api/conversations/${conversation.id}/finish`)).json();
    for (const candidate of conversation.candidates) {
      if (candidate.category === '清掃' || (index === 0 && candidate.category === '景観')) {
        const saved = await request.patch(`/api/candidates/${candidate.id}`, { data: { status: 'confirmed', expected_revision: candidate.revision, note: '架空データの原文を照合した画面動作確認。' } });
        expect(saved.ok()).toBeTruthy(); candidates.push(await saved.json());
      }
    }
  }
  return { survey, schema, candidates };
}

async function openFilters(page: Page) {
  const filters = page.getByRole('button', { name: '絞り込み', exact: true });
  if (await filters.getAttribute('aria-expanded') !== 'true') await filters.click();
}

async function currentInsights(page: Page, request: APIRequestContext) {
  const filters = new URL(page.url()).searchParams;
  const response = await request.get(`/api/insights?${filters}`);
  expect(response.ok()).toBeTruthy();
  return await response.json();
}

async function editLocationLabel(page: Page, surveyId: string, candidateId: string) {
  await page.goto(`/admin/review?survey_id=${surveyId}&candidate_id=${candidateId}`);
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.locator('.review-organize > summary').click();
  await page.getByText(/^共通の場所ラベルを設定/).click();
}

test('場所が不明な対応にも関連する意見があり、更新はその意見を開いて確認できる', async ({ page, request }) => {
  const { survey, candidates } = await seed(request, 1);
  const source = candidates.find(candidate => candidate.category === '清掃');
  const locationRemoved = await request.patch(`/api/candidates/${source.id}`, { data: {
    status: 'confirmed', expected_revision: source.revision, location: null, note: '場所を特定できない架空の意見。',
  } });
  expect(locationRemoved.ok()).toBeTruthy();
  const candidate = await locationRemoved.json();
  const response = await request.post('/api/improvement-issues', { data: {
    title: '架空・清掃の対応', candidate_ids: [candidate.id],
  } });
  expect(response.ok()).toBeTruthy();
  const issue = await response.json();
  expect(issue.group_key.location).toBeNull();
  const revised = await request.patch(`/api/candidates/${candidate.id}`, { data: {
    status: 'confirmed', expected_revision: candidate.revision, summary: '清掃が気になった。',
    note: '意見のまとめを修正した。',
  } });
  expect(revised.ok()).toBeTruthy();

  await page.goto(`/admin/insights?survey_id=${survey.id}&tab=issues&issue_id=${issue.id}`);
  const detail = page.getByRole('region', { name: '対応の詳細' });
  await expect(detail.getByRole('heading', { name: '架空・清掃の対応' })).toBeVisible();
  await expect(detail.getByText(/登録時の場所は不明|同じ地点で発生/)).toHaveCount(0);
  const sourceChanged = detail.getByText('元の意見は対応の登録後に更新されています。', { exact: true });
  await expect(sourceChanged).toBeHidden();
  await detail.getByRole('button', { name: '清掃が気になった。' }).click();
  await expect(sourceChanged).toBeVisible();
  await expect(detail.getByRole('link', { name: '来訪者の発言' })).toBeVisible();
});

test('確認済みの分析から複数条件、CSV、改善検討、原文確認へ進める', async ({ page, request }) => {
  const { survey, schema, candidates } = await seed(request);
  const screenshots = process.env.RDP_SCREENSHOTS_DIR
    ? path.resolve(process.env.RDP_SCREENSHOTS_DIR)
    : path.resolve(import.meta.dirname, '../../.local/e2e-screens/insights');
  await mkdir(screenshots, { recursive: true });
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await page.goto(`/admin/insights?survey_id=${survey.id}`);
  await expect(page.getByRole('heading', { name: '傾向', exact: true })).toBeVisible();
  await expect(page.getByLabel('分析の確認状態')).toHaveValue('eligible');
  await expect(page.getByLabel('分析の場所')).toBeHidden();
  await expect(page.getByLabel('分析の開始日')).toBeHidden();
  await expect(page.getByRole('heading', { name: '場所ごとの声', exact: true })).toBeHidden();
  await expect(page.locator('.trend-voices a').first()).toBeVisible();
  await page.getByText('詳細な集計', { exact: true }).click();
  await expect(page.getByText('元になった会話', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '評価別の件数', exact: true })).toHaveCount(0);
  await expect(page.getByText(/を、意見の抽出日で集計しています/)).toHaveCount(0);
  expect((await currentInsights(page, request)).summary).toMatchObject({ opinions: 6, conversations: 2 });
  await expect(page.getByRole('heading', { name: '繰り返し届いている声', exact: true })).toBeVisible();
  await page.getByText('詳細な集計', { exact: true }).click();
  await page.screenshot({ path: path.join(screenshots, '08-insights-overview.png'), fullPage: true });
  await openFilters(page);
  await page.locator('.insight-advanced-filters > summary').click();
  await page.getByLabel('分析の確認状態').selectOption('all');
  await page.getByRole('button', { name: '条件を適用', exact: true }).click();
  await expect(page).toHaveURL(/status=all/);
  expect((await currentInsights(page, request)).summary.opinions).toBe(6);
  await openFilters(page);
  await page.getByLabel('分析の確認状態').selectOption('confirmed');

  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo' }).format(new Date(candidates[0].created_at));
  await page.getByLabel('分析の開始日').fill(today);
  await page.getByLabel('分析の終了日').fill(today);
  await page.getByLabel('分析の分類').selectOption('清掃');
  await page.getByLabel('分析の場所').fill('ベンチ');
  await page.getByLabel('分析の評価').selectOption('negative');
  await page.getByLabel('分析のスキーマ版').selectOption(schema.id);
  await page.getByRole('button', { name: '条件を適用', exact: true }).click();
  await expect(page).toHaveURL(/status=confirmed/);
  await expect(page.locator('.trend-voices a').first()).toBeVisible();
  expect((await currentInsights(page, request)).summary.opinions).toBe(2);
  await page.screenshot({ path: path.join(screenshots, '09-insights-filtered.png'), fullPage: true });
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: 'CSVをダウンロード', exact: true }).click()]);
  const csv = await readFile((await download.path())!, 'utf8');
  expect(csv).toContain('清掃'); expect(csv).not.toContain(',景観,'); expect(csv).not.toContain(',騒音,');
  const query = new URL(page.url()).searchParams;
  const filtered = await (await request.get(`/api/candidates?${query}`)).json();
  expect(filtered).toHaveLength(2);
  await expect(page.getByLabel('推移の集計単位')).toBeHidden();
  await page.getByText('詳細な集計', { exact: true }).click();
  await page.getByLabel('推移の集計単位').selectOption('week');
  await expect(page).toHaveURL(/granularity=week/);
  await expect(page.locator('.insight-timeline button')).toHaveCount(1);

  await page.getByRole('button', { name: '場所・分類', exact: true }).click();
  await expect(page.locator('.insight-group-card')).toHaveCount(1);
  const repeated = page.getByRole('checkbox', { name: '複数の会話のみ' });
  await expect(repeated).toBeHidden();
  await openFilters(page);
  await repeated.check();
  await page.getByRole('button', { name: '条件を適用', exact: true }).click();
  await expect(page).toHaveURL(/repeated=1/);
  await expect(page.locator('.insight-group-card')).toHaveCount(1);
  await expect(page.getByRole('button', { name: '複数の会話のみ' })).toBeVisible();
  await page.locator('.insight-group-card').click();
  const details = page.getByRole('region', { name: '関連する声の詳細' });
  await expect(details.locator('.insight-opinion')).toHaveCount(2);
  await page.goBack();
  await expect(page.locator('.insight-group-card')).toHaveCount(1);
  await expect(details).toBeHidden();
  await page.goForward();
  await expect(details.locator('.trend-reading-link')).toHaveCount(2);
  await expect(page.getByLabel('分析の分類')).toHaveValue('清掃');
  await expect(details.getByLabel('新しい改善検討の名前')).toHaveCount(0);
  await expect(page.locator('.insight-group-grid')).toHaveCount(0);
  await expect(details.getByRole('checkbox')).toHaveCount(0);
  await expect(details.locator('blockquote')).toHaveCount(0);
  await details.getByRole('button', { name: '対応に登録', exact: true }).click();
  await expect(details.getByRole('button', { name: '登録', exact: true })).toBeDisabled();
  await details.getByRole('button', { name: 'すべて選択', exact: true }).click();

  await details.getByLabel('新しい改善検討の名前').fill('展望台ベンチ付近の清掃状況を確認');
  await details.getByText('担当・状況・メモ', { exact: true }).click();
  await details.getByLabel('新しい改善検討のメモ').fill('異なる2会話から届いた架空の声。原文を確認して現地調査の対象にする。');
  await page.screenshot({ path: path.join(screenshots, '10-insights-related-sources.png'), fullPage: true });
  await details.getByRole('button', { name: '登録（2件）', exact: true }).click();
  const issue = page.getByRole('region', { name: '対応の詳細' });
  await expect(issue).toBeVisible();
  await issue.getByRole('button', { name: '編集', exact: true }).click();
  await issue.getByLabel('対応状況', { exact: true }).selectOption('investigating');
  await issue.getByLabel('対応メモ').fill('清掃担当へ確認するため、現地の状況を調査する。');
  await issue.getByRole('button', { name: '保存', exact: true }).click();
  await expect(issue.locator('.insight-case-heading')).toContainText('調査中');
  await expect(page.getByRole('status').filter({ hasText: '対応を保存しました。' })).toBeVisible();
  await issue.getByRole('button', { name: '変更履歴' }).click();
  await expect(issue.locator('.insight-issue-history').getByText('清掃担当へ確認するため、現地の状況を調査する。', { exact: true })).toBeVisible();
  await page.screenshot({ path: path.join(screenshots, '11-improvement-status.png'), fullPage: true });
  await page.reload();
  await expect(issue.locator('.insight-case-heading')).toContainText('調査中');
  await page.getByRole('button', { name: '状況で絞り込み' }).click();
  await page.getByLabel('対応状況で絞り込み').selectOption('investigating');
  await page.locator('.insight-issue-row').filter({ hasText: '展望台ベンチ付近の清掃状況を確認' }).click();
  await expect(issue.locator('.insight-case-heading')).toContainText('調査中');
  const sources = issue.getByRole('region', { name: '関連する意見', exact: true });
  const sourceLink = sources.getByRole('link', { name: '来訪者の発言', exact: true }).first();
  await expect(sourceLink).toBeHidden();
  const quoteDetails = sources.locator('.case-source-quotes').first();
  await expect(quoteDetails.locator('blockquote').first()).toBeHidden();
  const sourceRow = sources.getByRole('button').first();
  await sourceRow.click();
  await expect(sourceRow).toHaveAttribute('aria-expanded', 'true');
  await expect(sourceLink).toBeVisible();
  await expect(quoteDetails.locator('blockquote').first()).toBeVisible();
  await sourceLink.click();
  await expect(page).toHaveURL(/\/admin\/review\?.*candidate_id=/);
  await expect(page.locator('.review-detail')).toBeVisible();
  await expect(page.locator('mark')).not.toHaveCount(0);
  await expect(page.getByRole('link', { name: '対応へ戻る', exact: true })).toBeVisible();
  await page.screenshot({ path: path.join(screenshots, '12-insights-source-review.png'), fullPage: true });
  await page.getByRole('link', { name: '対応へ戻る', exact: true }).click();
  await expect(issue.locator('.insight-case-heading')).toContainText('調査中');
  await expect(page.getByLabel('対応状況で絞り込み')).toHaveValue('investigating');
  await expect(page.getByLabel('分析の条件')).toHaveCount(0);
  await page.getByRole('button', { name: '傾向', exact: true }).click();
  await openFilters(page);
  await expect(page.getByLabel('分析の場所')).toHaveValue('ベンチ');
  expect((await currentInsights(page, request)).summary.opinions).toBe(2);
  await page.setViewportSize({ width: 820, height: 1100 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.screenshot({ path: path.join(screenshots, '13-insights-tablet.png'), fullPage: true });
  await page.getByLabel('分析の場所').fill('存在しない架空の場所');
  await page.getByRole('button', { name: '直近7日', exact: true }).click();
  await expect(page.getByLabel('分析の場所')).toHaveValue('存在しない架空の場所');
  await expect(page.getByText('入力した条件は未適用です', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '条件を適用', exact: true }).click();
  await expect(page.getByRole('heading', { name: '条件に合う意見がありません', exact: true })).toBeVisible();
  expect((await currentInsights(page, request)).summary.opinions).toBe(0);
  await expect(page.getByText('詳細な集計', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '分類ごとの声', exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('一会話の傾向では日別の件数と比較を常設せず、キーボードで詳細を開ける', async ({ page, request }) => {
  const { survey } = await seed(request, 1);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/admin/insights?survey_id=${survey.id}`);
  await expect(page.getByText('1回の会話から届いた意見です。', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '良かった点', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '困りごと・要望', exact: true })).toBeVisible();
  const sourceLink = page.locator('.trend-voices a').first();
  await expect(sourceLink).toHaveAttribute('href', /candidate_id=.*&source=1&return_to=/);
  await sourceLink.click();
  await expect(page.locator('.review-detail mark').first()).toBeVisible();
  await page.getByRole('link', { name: '傾向へ戻る' }).click();
  await expect(sourceLink).toBeVisible();
  await expect(page.getByRole('heading', { name: '繰り返し届いている声' })).toHaveCount(0);
  await expect(page.getByLabel('推移の集計単位')).toBeHidden();
  const more = page.getByText('詳細な集計', { exact: true });
  await more.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByLabel('推移の集計単位')).toBeVisible();
  await expect(page.getByRole('heading', { name: '直近2期間の件数' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});

test('同じ発言に質問と困りごとがあるとき、傾向の質問欄には引用した質問が出る', async ({ page, request }) => {
  const { survey, candidates } = await seed(request, 1);
  const original = candidates[0];
  const question = '休憩所はどこですか？';
  const concern = '案内板の矢印が見えなかった。';
  await page.route('**/api/insights?*', async route => {
    const response = await route.fetch();
    const snapshot = await response.json();
    // Reproduce the provider returning the adjacent concern as the inquiry's summary.
    snapshot.candidates = [{
      ...original, information_type: 'inquiry', summary: concern,
      evidence: [{ message_id: original.evidence[0].message_id, quote: question }],
    }];
    await route.fulfill({ response, json: snapshot });
  });
  await page.goto('/admin/insights?survey_id=' + survey.id);
  const list = page.locator('.trend-voices');
  await expect(list.getByRole('heading', { name: '質問', exact: true })).toBeVisible();
  await expect(list.getByRole('link', { name: question })).toHaveAttribute('href', new RegExp('candidate_id=' + original.id));
  await expect(list).not.toContainText(concern);
});

test('改善検討は分析条件と独立し、保存競合や移動取消でも編集中の内容を保持する', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const cleaning = candidates.filter(candidate => candidate.category === '清掃');
  const created = await request.post('/api/improvement-issues', { data: {
    title: '架空・未保存の復帰確認', candidate_ids: cleaning.map(candidate => candidate.id), note: '元のメモ',
  } });
  expect(created.ok()).toBeTruthy();
  const saved = await created.json();
  await page.goto(`/admin/insights?survey_id=${survey.id}&date_from=invalid&tab=issues`);
  await expect(page.getByRole('form', { name: '分析の条件' })).toHaveCount(0);
  await page.locator('.insight-issue-row').filter({ hasText: '架空・未保存の復帰確認' }).click();
  const detail = page.getByRole('region', { name: '対応の詳細' });
  await detail.getByRole('button', { name: '編集', exact: true }).click();
  await expect(detail.getByLabel('対応の件名')).toBeHidden();
  await detail.getByText('件名・担当', { exact: true }).click();
  await detail.getByLabel('対応の件名').fill('編集中の件名を保持');
  await detail.getByLabel('対応メモ').fill('まだ保存していないメモ');
  await page.route(`**/api/improvement-issues/${saved.id}`, async route => {
    if (route.request().method() === 'PATCH') await route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ detail: '別の更新を検出しました。' }) });
    else await route.continue();
  });
  await detail.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('入力を保持しています');
  await expect(detail.getByLabel('対応の件名')).toHaveValue('編集中の件名を保持');
  await expect(detail.getByLabel('対応メモ')).toHaveValue('まだ保存していないメモ');
  page.once('dialog', dialog => dialog.dismiss());
  await page.getByRole('button', { name: '傾向', exact: true }).click();
  await expect(detail.getByLabel('対応の件名')).toHaveValue('編集中の件名を保持');
  page.once('dialog', dialog => dialog.accept());
  await page.getByRole('button', { name: '傾向', exact: true }).click();
  await expect(page.getByLabel('分析の場所')).toBeHidden();
  await openFilters(page);
  await expect(page.getByLabel('分析の場所')).toBeVisible();
  expect((await (await request.get(`/api/improvement-issues/${saved.id}`)).json()).title).toBe('架空・未保存の復帰確認');
});

test('同名の改善検討も登録の情報で見分け、各案件の根拠と履歴を開ける', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const candidateIds = candidates.filter(candidate => candidate.category === '清掃').map(candidate => candidate.id);
  const title = '架空・清掃を確認';
  const cases: { id: string; note: string }[] = [];
  for (const [caseTitle, note] of [[title, '最初の巡回'], [title, '次の巡回'], ['架空・通常の件名', '月末の巡回']]) {
    const response = await request.post('/api/improvement-issues', { data: { title: caseTitle, candidate_ids: candidateIds, note } });
    expect(response.ok()).toBeTruthy();
    cases.push(await response.json());
  }
  expect(new Set(cases.map(item => item.id)).size).toBe(3);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/admin/insights?survey_id=${survey.id}&tab=issues`);
  const detail = page.getByRole('region', { name: '対応の詳細' });
  const rows = cases.slice(0, 2).map(item => page.locator('#issue-row-' + item.id));
  const contexts = await Promise.all(rows.map(async row => {
    await expect(row.locator('.insight-issue-context')).toContainText('登録');
    return row.locator('.insight-issue-context').innerText();
  }));
  expect(new Set(contexts).size).toBe(2);
  await expect(page.locator('#issue-row-' + cases[2].id).locator('.insight-issue-context')).toHaveCount(0);

  for (const [index, row] of rows.entries()) {
    await row.click();
    await expect(detail.getByRole('heading', { name: title, exact: true })).toBeFocused();
    await expect(detail).toContainText(contexts[index]);
    await expect(detail.locator('.insight-case-note')).toHaveText(cases[index].note);
    await expect(detail.getByRole('heading', { name: '関連する意見', exact: true })).toBeVisible();
    const source = detail.locator('.case-source-toggle').first();
    await expect(source).toHaveAttribute('aria-expanded', 'false');
    await source.click();
    await expect(detail.getByRole('link', { name: /来訪者の発言/ }).first()).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(source).toBeFocused();
    await expect(source).toHaveAttribute('aria-expanded', 'false');
    await detail.getByRole('button', { name: '変更履歴' }).click();
    await expect(detail.getByText('対応を登録', { exact: true })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(detail.getByRole('button', { name: '変更履歴' })).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(row).toBeFocused();
  }
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('意見の修正で共通の場所ラベルを設定でき、保存競合時は入力を保持する', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const candidate = candidates.find(item => item.category === '清掃');
  await editLocationLabel(page, survey.id, candidate.id);
  const label = page.getByLabel('共通の場所ラベル', { exact: true });
  const memo = page.getByRole('textbox', { name: /確認メモ/ });
  const save = page.getByRole('button', { name: '保存', exact: true });
  await label.fill('架空・共通の展望台ベンチ');
  await expect(memo).toHaveAttribute('aria-required', 'true');
  await save.click();
  await expect(page.getByRole('alert')).toContainText('共通の場所ラベルを変更する理由');
  await memo.fill('同じ場所と確認した架空の理由');
  await page.route(`**/api/candidates/${candidate.id}`, async route => {
    if (route.request().method() === 'PATCH') await route.fulfill({ status: 409, json: { detail: '競合を検出しました。' } });
    else await route.continue();
  });
  await save.click();
  await expect(page.getByRole('alert')).toContainText('競合を検出しました。');
  await expect(label).toHaveValue('架空・共通の展望台ベンチ');
  await expect(memo).toHaveValue('同じ場所と確認した架空の理由');
  const latest = (await (await request.get(`/api/candidates?survey_id=${survey.id}`)).json())
    .find((item: { id: string }) => item.id === candidate.id);
  expect(latest.location_label).toBe(candidate.location_label);
  expect(latest.revision).toBe(candidate.revision);
  page.once('dialog', dialog => dialog.dismiss());
  await page.getByRole('navigation', { name: '職員メニュー' }).getByRole('button', { name: '傾向', exact: true }).click();
  await expect(label).toBeVisible();
});

test('対応の保存後は一覧の再取得を待たずに元の話題へ戻れる', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const created = await (await request.post('/api/improvement-issues', { data: {
    title: '架空・一覧の再取得を待たずに戻る', candidate_ids: [candidates[0].id],
  } })).json();
  const back = `/admin/results?survey_id=${survey.id}&topic=example`;
  const route = new URLSearchParams({ survey_id: survey.id, tab: 'issues', issue_id: created.id, return_to: back });
  await page.goto(`/admin/insights?${route}`);
  const detail = page.getByRole('region', { name: '対応の詳細' });
  await detail.getByRole('button', { name: '編集', exact: true }).click();
  await detail.getByLabel('対応状況', { exact: true }).selectOption('investigating');
  let release: (() => void) | undefined;
  await page.route('**/api/improvement-issues?survey_id=*', async route => {
    await new Promise<void>(resolve => { release = resolve; });
    await route.continue();
  });
  await detail.getByRole('button', { name: '保存', exact: true }).click();
  try {
    await expect.poll(() => !!release).toBeTruthy();
    await expect(page.locator('#issue-row-' + created.id)).toContainText('調査中');
    await detail.getByRole('link', { name: '話題へ戻る', exact: true }).click();
    await expect(page).toHaveURL(/\/admin\/results\?/);
  } finally {
    release?.();
  }
});

test('保存中の移動を確認して許可した後、遅い応答で元の改善検討へ戻らない', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const created = await (await request.post('/api/improvement-issues', { data: {
    title: '架空・遅い保存の復帰確認', candidate_ids: candidates.filter(item => item.category === '清掃').map(item => item.id), note: '元のメモ',
  } })).json();
  await page.goto(`/admin/insights?survey_id=${survey.id}&tab=issues`);
  await page.locator('.insight-issue-row').filter({ hasText: '架空・遅い保存の復帰確認' }).click();
  const detail = page.getByRole('region', { name: '対応の詳細' });
  await detail.getByRole('button', { name: '編集', exact: true }).click();
  await detail.getByLabel('対応メモ').fill('保存中の新しいメモ');
  let release: (() => void) | undefined;
  await page.route(`**/api/improvement-issues/${created.id}`, async route => {
    if (route.request().method() !== 'PATCH') return route.continue();
    await new Promise<void>(resolve => { release = resolve; });
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...created, note: '保存中の新しいメモ', revision: created.revision + 1 }) });
  });
  await detail.getByRole('button', { name: '保存', exact: true }).click();
  await expect.poll(() => !!release).toBeTruthy();
  page.once('dialog', dialog => dialog.accept());
  await page.getByRole('button', { name: '傾向', exact: true }).click();
  await expect(page.getByRole('button', { name: '傾向', exact: true })).toHaveAttribute('aria-current', 'page');
  const response = page.waitForResponse(value => value.url().endsWith(`/api/improvement-issues/${created.id}`) && value.request().method() === 'PATCH');
  release!();
  await (await response).finished();
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(detail).toHaveCount(0);
  await expect(page.getByRole('button', { name: '傾向', exact: true })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByLabel('分析の場所')).toBeHidden();
});

test('意見の修正でそろえた場所表記から意見を比較し、対応を登録できる', async ({ page, request }) => {
  const { survey, candidates } = await seed(request);
  const cleaning = candidates.filter(item => item.category === '清掃');
  const expressions = ['展望台のベンチ', '展望台ベンチ付近'];
  for (let index = 0; index < cleaning.length; index += 1) {
    const saved = await request.patch(`/api/candidates/${cleaning[index].id}`, { data: {
      status: 'confirmed', location: expressions[index], expected_revision: cleaning[index].revision, note: '架空の場所表記の操作確認。',
    } });
    expect(saved.ok()).toBeTruthy();
    await editLocationLabel(page, survey.id, cleaning[index].id);
    await page.getByLabel('共通の場所ラベル', { exact: true }).fill('展望台・ベンチエリア');
    await page.getByRole('textbox', { name: /確認メモ/ }).fill('原文を照合し、同じ場所と確認した架空の操作記録。');
    await page.getByRole('button', { name: '保存', exact: true }).click();
    await expect(page.getByRole('status').filter({ hasText: '変更を保存しました。' })).toBeVisible();
  }
  const folder = process.env.RDP_SCREENSHOTS_DIR ? path.resolve(process.env.RDP_SCREENSHOTS_DIR) : path.resolve(import.meta.dirname, '../../.local/e2e-screens/insights');
  await mkdir(folder, { recursive: true });
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await page.goto(`/admin/insights?survey_id=${survey.id}`);
  await openFilters(page);
  await page.getByRole('button', { name: '直近7日', exact: true }).click();
  await expect(page.locator('.insight-active-filters')).toContainText('期間：');
  await openFilters(page);
  await page.getByLabel('分析の分類').selectOption('清掃');
  await expect(page.getByText('入力した条件は未適用です', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '条件を適用', exact: true }).click();
  await expect(page.locator('.insight-active-filters')).toContainText('分類：清掃');
  await page.getByRole('button', { name: '場所・分類', exact: true }).click();
  await expect(page.getByText('場所の表記を整理する', { exact: true })).toHaveCount(0);
  await expect(page.locator('.insight-group-card')).toHaveCount(1);
  await page.screenshot({ path: path.join(folder, 'insights-location-labels.png'), fullPage: true });
  await page.locator('.insight-group-card').click();
  await page.getByRole('button', { name: '対応に登録', exact: true }).click();
  await page.getByRole('button', { name: 'すべて選択', exact: true }).click();
  const related = page.getByRole('region', { name: '関連する声の詳細' });
  await expect(related.getByRole('button', { name: '登録（2件）', exact: true })).toBeEnabled();
  await related.getByText('集計の範囲', { exact: true }).click();
  await expect(related).toContainText('元の場所表現：展望台のベンチ ／ 展望台ベンチ付近');
  await related.getByRole('button', { name: '発言を比較', exact: true }).click();
  await expect(related.locator('.is-comparing .insight-opinion')).toHaveCount(2);
  await page.screenshot({ path: path.join(folder, 'insights-compare-sources.png'), fullPage: true });
  await related.getByLabel('新しい改善検討の名前').fill('架空・展望台の清掃');
  await related.getByText('担当・状況・メモ', { exact: true }).click();
  await related.getByLabel('新しい改善検討のメモ').fill('原文を見て現地の清掃状況を確認する。');
  await related.getByRole('button', { name: '登録（2件）', exact: true }).click();
  const issue = page.getByRole('region', { name: '対応の詳細' });
  await expect(issue.locator('.insight-case-note')).toHaveText('原文を見て現地の清掃状況を確認する。');
  await issue.getByRole('button', { name: '編集', exact: true }).click();
  await expect(issue.getByLabel('対応の件名')).toBeHidden();
  await issue.getByText('件名・担当', { exact: true }).click();
  await issue.getByLabel('対応の件名').fill('架空・展望台の清掃を再確認');
  await issue.getByLabel('対応状況', { exact: true }).selectOption('investigating');
  await issue.getByRole('button', { name: '保存', exact: true }).click();
  await expect(issue.locator('.insight-case-note')).toHaveText('原文を見て現地の清掃状況を確認する。');
  await issue.getByRole('button', { name: '変更履歴' }).click();
  await expect(issue).toContainText('件名：架空・展望台の清掃 → 架空・展望台の清掃を再確認');
  await page.screenshot({ path: path.join(folder, 'insights-issue-history.png'), fullPage: true });
  await page.reload();
  await expect(issue.getByRole('heading', { name: '架空・展望台の清掃を再確認', exact: true })).toBeVisible();
  await expect(issue.locator('.insight-case-note')).toHaveText('原文を見て現地の清掃状況を確認する。');
  expect(errors).toEqual([]);
});

test('傾向で保存済みの要約を開き、同じ調査の根拠に戻れる', async ({ page, request, browser }) => {
  const { survey } = await seed(request, 1);
  const scope = { survey_id: survey.id, origin: 'demo_fixture' };
  const saved = await request.post('/api/results/generate', { data: scope });
  expect(saved.ok()).toBeTruthy();
  const endpoint = '/api/results?' + new URLSearchParams(scope);
  await expect.poll(async () => (await (await request.get(endpoint)).json()).insight?.state, { timeout: 20000 }).toBe('current');
  const result = await (await request.get(endpoint)).json();
  const claim = result.insight.claims.find((entry: { supporting_evidence: unknown[] }) => entry.supporting_evidence.length);
  expect(claim).toBeTruthy();
  const generations: string[] = [];
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().includes('/api/results/generate')) generations.push(req.url());
  });
  await page.goto('/admin/insights?survey_id=' + survey.id);
  const disclosure = page.locator('#saved-summary');
  const toggle = disclosure.locator('> summary');
  await expect(toggle).toHaveText('意見の要約');
  await expect(disclosure.getByText(claim.text, { exact: true })).toHaveCount(0);
  await toggle.focus();
  await page.keyboard.press('Enter');
  await expect(disclosure).toContainText('架空データの要約');
  const reading = disclosure.locator('article').filter({ hasText: claim.text }).first();
  await expect(reading).toBeVisible();
  await reading.getByText('この整理の根拠を見る').click();
  const source = reading.getByRole('link').first();
  const href = new URL((await source.getAttribute('href'))!, page.url());
  expect(href.searchParams.get('survey_id')).toBe(survey.id);
  expect(href.searchParams.get('candidate_id')).toBe(claim.supporting_evidence[0].observation_id);
  expect(href.searchParams.get('return_to')).toContain('#saved-summary');
  await source.click();
  await expect(page.locator('mark').first()).toBeVisible();
  await page.locator('a.insights-return').click();
  await expect(source).toBeFocused();
  await expect(page).toHaveURL(/#saved-summary$/);
  await reading.getByText('この整理の根拠を見る').click();
  await expect(disclosure.getByText(claim.text, { exact: true }).first()).toBeVisible();

  const capture = process.env.RDP_FINAL_TRENDS_SCREENS;
  const screenshot = async (screen: Page, file: string) => {
    if (!capture) return;
    await mkdir(capture, { recursive: true });
    await screen.screenshot({ path: path.join(capture, file + '.png') });
  };
  await page.setViewportSize({ width: 1440, height: 900 });
  await screenshot(page, 'trends-summary-1440');
  await toggle.click();
  await expect(disclosure.getByText(claim.text, { exact: true })).toHaveCount(0);
  await screenshot(page, 'trends-1440');
  await page.route('**/api/results?*', route => route.fulfill({ json: { ...result, insight: { ...result.insight, state: 'stale' } } }));
  await toggle.click();
  await expect(disclosure).toContainText('根拠の変更');
  await expect(disclosure.getByText(claim.text, { exact: true })).toHaveCount(0);
  await openFilters(page);
  await page.getByRole('button', { name: '直近7日', exact: true }).click();
  await expect(disclosure).toHaveCount(0);
  await expect(page).not.toHaveURL(/#saved-summary/);
  expect(generations).toEqual([]);

  await page.getByRole('button', { name: '意見', exact: true }).click();
  await expect(page.getByRole('button', { name: /良かった点/ })).toBeVisible();
  await expect(page.locator('.staff-rail > nav')).toBeVisible();
  await expect(page.locator('.staff-brand')).toHaveCount(0);
  await page.mouse.move(0, 0);
  await screenshot(page, 'opinions-1440');
  const mobile = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
  try {
    const phone = await mobile.newPage();
    await phone.goto(page.url());
    await expect(phone.getByRole('button', { name: /良かった点/ })).toBeVisible();
    await screenshot(phone, 'opinions-390');
    await phone.getByRole('button', { name: '傾向', exact: true }).tap();
    const summary = phone.locator('#saved-summary');
    await expect(summary.locator('> summary')).toBeVisible();
    await screenshot(phone, 'trends-390');
    await summary.locator('> summary').tap();
    await expect(summary.getByText(claim.text, { exact: true }).first()).toBeVisible();
    await screenshot(phone, 'trends-summary-390');
    expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  } finally {
    await mobile.close();
  }
});
