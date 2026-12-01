import { test, expect, type APIRequestContext } from '@playwright/test';
import { mkdir, readFile } from 'node:fs/promises';
import path from 'node:path';

const screenshots = process.env.RDP_SCREENSHOTS_DIR
  ? path.resolve(process.env.RDP_SCREENSHOTS_DIR)
  : path.resolve(import.meta.dirname, '../../.local/e2e-screens/workflow');
test.beforeAll(async () => { await mkdir(screenshots, { recursive: true }); });

async function seed(request: APIRequestContext, fixtureId = 'scenery_litter_noise') {
  const s = await (await request.post('/api/surveys', { data: {
    title: `架空・画面テスト ${fixtureId}`, purpose: '架空の来訪体験と改善要望の根拠を確認する。',
    collection_targets: '場所、話題、意見', reference_material: '',
  } })).json();
  const schema = await (await request.post(`/api/surveys/${s.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();
  const fixture = (await (await request.get('/api/demo/fixtures')).json()).find((f: { id: string }) => f.id === fixtureId);
  const c = await (await request.post('/api/conversations', { data: { survey_id: s.id } })).json();
  for (const text of fixture.messages) {
    expect((await request.post(`/api/conversations/${c.id}/messages`, { data: { text } })).ok()).toBeTruthy();
  }
  const completed = await (await request.post(`/api/conversations/${c.id}/finish`)).json();
  return { survey: s, conversation: completed };
}

test('調査作成からスキーマ編集、会話、原文確認、修正、CSVまで動く', async ({ page, request }) => {
  const errors: string[] = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto('/');
  await expect(page.getByText('模擬モード', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '職員メニューの詳細' }).click();
  await page.getByRole('button', { name: '収集設定（上級）', exact: true }).click();
  const createSurvey = page.getByRole('button', { name: '新しい調査', exact: true });
  await expect(createSurvey).toHaveText('');
  await createSurvey.click();
  await page.getByLabel('調査名', { exact: true }).fill('岬の展望エリア 来訪者ヒアリング（架空）');
  await page.getByLabel('調査目的', { exact: true }).fill('観光地の魅力と快適性の課題を、原文根拠とともに収集する。');
  await expect(page.getByLabel('収集したい内容', { exact: true })).toBeHidden();
  await page.getByText('収集内容・参考資料（任意）', { exact: true }).click();
  await page.getByLabel('収集したい内容', { exact: true }).fill('景観、清掃、騒音、対象場所、改善要望');
  await page.getByLabel('既存の質問票・分類表など').fill('架空分類表：景観・清掃・騒音・案内・その他');
  await page.getByRole('button', { name: '調査を保存', exact: true }).click();
  await expect(page.getByRole('button', { name: '設定案を作る', exact: true })).toBeVisible();
  await createSurvey.click();
  await expect(page.getByLabel('調査名', { exact: true })).toHaveValue('');
  await expect(page.getByLabel('調査目的', { exact: true })).toHaveValue('');
  await page.getByRole('button', { name: /岬の展望エリア 来訪者ヒアリング/ }).click();
  await page.getByRole('button', { name: '設定案を作る', exact: true }).click();
  await page.getByLabel('項目名', { exact: true }).fill('来訪者の体験・意見');
  await page.getByRole('button', { name: '下書きを保存', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('下書きを保存しました');
  await page.getByRole('button', { name: '収集設定を確定', exact: true }).click();
  await expect(page.getByText('来訪者への案内', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '対話を始める', exact: true })).toHaveCount(0);
  await expect(page.getByRole('link', { name: '来訪者画面を開く', exact: true })).toBeHidden();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(screenshots, '02-survey-schema.png'), fullPage: true });
  await page.getByText('来訪者への案内', { exact: true }).click();
  await page.getByRole('link', { name: '来訪者画面を開く', exact: true }).click();
  await expect(page).toHaveURL(/\/visit\//);
  await expect(page.locator('nav')).toHaveCount(0);
  const visitorSurveyId = new URL(page.url()).pathname.split('/').at(-1)!;
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByLabel('開発用の架空会話で試す', { exact: true }).click();
  await page.getByLabel('架空会話を選択').selectOption('scenery_litter_noise');
  await page.getByRole('button', { name: 'この会話例を入力' }).click();
  await expect(page.locator('.visitor-caption .visitor-line')).toBeVisible();
  await expect(page.getByRole('log')).toHaveCount(0);
  await expect.poll(async () => {
    const recorded = await (await request.get(`/api/conversations?survey_id=${visitorSurveyId}`)).json();
    return recorded[0]?.messages.find((message: { role: string }) => message.role === 'user')?.text;
  }).toContain('展望台のベンチ付近にゴミがあった');
  await page.screenshot({ path: path.join(screenshots, '03-visitor-dialogue.png'), fullPage: true });
  await page.getByRole('button', { name: '終了' }).click();
  await expect(page.locator('.visitor-complete').getByRole('button', { name: '次の方へ' })).toBeVisible();
  await expect.poll(async () => (await (await request.get(`/api/candidates?survey_id=${visitorSurveyId}`)).json()).length).toBe(3);
  await expect(page.locator('nav')).toHaveCount(0);
  await page.goto(`/admin/review?survey_id=${visitorSurveyId}`);
  await expect(page.locator('.candidate-row')).toHaveCount(3);
  await page.locator('.candidate-row').filter({ hasText: '展望台のベンチ付近にゴミがあった' }).click();
  await page.getByRole('button', {name:'来訪者の発言', exact:true}).click();
  await expect(page.locator('mark')).toContainText('展望台のベンチ付近にゴミがあった');
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.getByRole('textbox', { name: '意見のまとめ', exact: true }).fill('展望台のベンチ付近の清掃状況を改善してほしい');
  await page.getByText('分類・確認状態', {exact:true}).click();
  await page.getByRole('textbox', { name: /確認メモ/ }).fill('原文と場所を照合し、検討用の要約を修正。');
  await page.getByRole('combobox', { name: '確認状態', exact: true }).selectOption('confirmed');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('確認済み');
  await expect(page.locator('.review-summary-meta')).not.toContainText('確認済み');
  await page.reload();
  await expect(page.locator('.candidate-row')).toHaveCount(3);
  await expect(page.locator('.candidate-row[aria-pressed="true"]')).toContainText('展望台のベンチ付近の清掃状況を改善してほしい');
  await expect(page.locator('.review-summary-text')).toHaveText('展望台のベンチ付近の清掃状況を改善してほしい');
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: path.join(screenshots, '04-evidence-review.png'), fullPage: true });
  await page.getByText('絞り込み', { exact: true }).click();
  await page.getByLabel('確認状態で絞り込み').selectOption('confirmed');
  await page.getByLabel('話題で絞り込み').selectOption('清掃');
  await page.getByLabel('場所で絞り込み').fill('ベンチ');
  await expect(page.locator('.candidate-row')).toHaveCount(1);
  const [download] = await Promise.all([
    page.waitForEvent('download'), page.getByRole('link', { name: 'CSV出力' }).click(),
  ]);
  const contents = await readFile((await download.path())!);
  expect([...contents.subarray(0, 3)]).toEqual([239, 187, 191]);
  expect(contents.toString('utf8')).toContain('展望台のベンチ付近の清掃状況を改善してほしい');
  expect(contents.toString('utf8')).toContain('demo_fixture');
  const surveys = await (await request.get('/api/surveys')).json();
  const selected = surveys.find((s: { title: string }) => s.title === '岬の展望エリア 来訪者ヒアリング（架空）');
  const stats = await (await request.get(`/api/stats?survey_id=${selected.id}`)).json();
  expect(stats).toMatchObject({ conversations: 1, opinions: 3, confirmed: 1, pending: 2 });
  await page.goto(`/admin/overview?survey_id=${selected.id}`);
  await expect(page.getByRole('heading', { name: '傾向', exact: true })).toBeVisible();
  await expect(page.locator('.trend-voices a')).toHaveCount(3);
  await page.getByRole('button', { name: '職員メニューの詳細' }).click();
  await expect(page.getByRole('button', { name: '集計の詳細' })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.getByText('詳細な集計', { exact: true }).click();
  await expect(page.getByRole('heading', { name: '分類ごとの声' })).toBeVisible();
  await expect(page.getByRole('button', { name: '清掃 1件', exact: true })).toBeVisible();
  await page.screenshot({ path: path.join(screenshots, '01-trends.png'), fullPage: true });
  expect(errors).toEqual([]);
});

test('複数発言の言い直し、保留、却下、履歴と会話一覧を確認できる', async ({ page, request }) => {
  const { survey, conversation } = await seed(request, 'correction');
  await page.goto('/?page=review');
  await page.getByLabel('対象の調査', { exact: true }).selectOption(survey.id);
  await expect(page.locator('.candidate-row')).toHaveCount(1);
  await page.locator('.candidate-row').click();
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.getByRole('button', {name:'来訪者の発言', exact:true}).click();
  await expect(page.locator('mark')).toHaveCount(2);
  const checks = page.locator('.review-checks');
  await checks.getByText('確認したい点', { exact: true }).click();
  await expect(checks.getByText('分類の候補は「設備」です。', { exact: true })).toBeVisible();
  await page.getByText('分類・確認状態', {exact:true}).click();
  await page.getByRole('combobox', { name: '確認状態', exact: true }).selectOption('on_hold');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.locator('.review-summary-meta')).toContainText('保留');
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.getByText('分類・確認状態', {exact:true}).click();
  await page.getByRole('combobox', { name: '確認状態', exact: true }).selectOption('rejected');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.locator('.review-summary-meta')).toContainText('却下');
  await page.getByRole('button', { name: '変更履歴', exact: true }).click();
  await expect(page.getByRole('heading', { name: '現在の保存内容' })).toBeVisible();
  const latestReview = page.locator('.review-history-entry').first();
  await expect(latestReview.locator('dd')).toHaveText('保留→却下');
  await latestReview.getByText('変更の詳細データ').click();
  await expect(latestReview.locator('pre')).toContainText('"before"');
  const saved = await (await request.get(`/api/conversations/${conversation.id}`)).json();
  expect(saved.candidates[0].history).toHaveLength(2);
  expect(saved.candidates[0].ai_proposal.location).toBe('展望台のベンチ');
  await page.getByRole('button', { name: '会話', exact: true }).click();
  await expect(page.locator('.review-list')).toContainText('入口のベンチが壊れていました');
  await page.getByRole('button', { name: /入口のベンチが壊れていました/ }).click();
  await expect(page.locator('.review-detail')).toContainText('入口のベンチが壊れていました');
});

test('収録外の自由発話は保存し、模擬モードの限界を表示する', async ({ page, request }) => {
  const { survey, conversation: seeded } = await seed(request, 'positive');
  const message = 'この文章は固定例に含まれない架空の発言です。';
  await page.goto(`/visit/${survey.id}`);
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await page.getByLabel('体験や感想', { exact: true }).fill(message);
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.locator('.visitor-caption .visitor-line')).toContainText('用意した会話例だけを意見として整理します');
  await page.getByRole('button', { name: '終了' }).click();
  await expect(page.locator('.visitor-complete').getByRole('button', { name: '次の方へ' })).toBeVisible();
  await expect.poll(async () => {
    const conversations = await (await request.get(`/api/conversations?survey_id=${survey.id}`)).json();
    return conversations.some((item: { id: string; extraction_warnings?: string[]; messages: { text: string }[] }) =>
      item.id !== seeded.id && item.messages.some(entry => entry.text === message) &&
      item.extraction_warnings?.some(warning => warning.includes('抽出していません')),
    );
  }).toBeTruthy();
  await expect(page.locator('.visitor-main')).not.toContainText('抽出していません');
  const candidates = await (await request.get(`/api/candidates?survey_id=${survey.id}`)).json();
  expect(candidates.every((item: { conversation_id: string }) => item.conversation_id === seeded.id)).toBeTruthy();
});

test('タブレットでも確認画面と対話画面が横にはみ出さない', async ({ page, request }) => {
  const { survey } = await seed(request, 'ambiguous');
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto('/?page=review');
  await page.getByLabel('対象の調査', { exact: true }).selectOption(survey.id);
  await expect(page.locator('.candidate-row')).toHaveCount(1);
  await page.locator('.candidate-row').click();
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await expect(page.getByRole('button', { name: '保存', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.screenshot({ path: path.join(screenshots, '05-tablet-review.png'), fullPage: true });
  await page.goto(`/visit/${survey.id}`);
  await expect(page.getByRole('button', { name: 'はじめる', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('nav')).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.screenshot({ path: path.join(screenshots, '06-mobile-visitor.png'), fullPage: true });
});

test('APIエラーを画面に表示して実行結果を偽装しない', async ({ page }) => {
  await page.route('**/api/surveys', route => route.fulfill({
    status: 503, contentType: 'application/json', body: JSON.stringify({ detail: '保存領域のテストエラーです。' }),
  }));
  await page.goto('/');
  await expect(page.getByRole('alert')).toContainText('保存領域のテストエラーです。');
});

test('作成元を記録していない収集設定でも上級設定を開ける', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・作成元が未記録の調査', purpose: '既存の収集設定を表示する。',
  } });
  expect(created.ok()).toBeTruthy();
  const survey = await created.json();
  await page.route('**/api/surveys', async route => {
    const response = await route.fetch();
    const surveys = await response.json();
    const seeded = surveys.find((item: { id: string }) => item.id === survey.id);
    for (const schema of seeded.schemas) delete schema.origin;
    await route.fulfill({ response, json: surveys });
  });

  await page.goto(`/admin?survey_id=${survey.id}`);
  await page.getByRole('button', { name: '職員メニューの詳細' }).click();
  await page.getByRole('button', { name: '収集設定（上級）', exact: true }).click();
  await expect(page).toHaveURL(/\/admin\/surveys\?/);
  const settings = page.locator('.survey-workspace-schema');
  await expect(settings.getByRole('heading', { name: /収集設定.*第1版/ })).toBeVisible();
  await expect(settings.getByRole('button', { name: '新しい版の案を作る', exact: true })).toBeEnabled();
  await expect(settings.getByText('作成元：', { exact: false })).toHaveCount(0);
});

test('新しいスキーマ版で選択肢を入力・確定し、過去の会話の版を維持できる', async ({ page, request }) => {
  const { survey, conversation } = await seed(request, 'out_of_category');
  await page.goto(`/admin/surveys?survey_id=${survey.id}`);
  await expect(page.getByText('来訪者への案内', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '新しい版の案を作る', exact: true }).click();
  await page.getByRole('combobox', { name: '値の型', exact: true }).selectOption('enum');
  const options = page.getByRole('textbox', { name: '選択肢', exact: true });
  await options.fill('良い');
  await options.pressSequentially('、改善');
  await expect(options).toHaveValue('良い、改善');
  await page.getByRole('button', { name: '収集設定を確定', exact: true }).click();
  await expect(page.getByRole('button', { name: '新しい版の案を作る', exact: true })).toBeVisible();
  const saved = await (await request.get(`/api/surveys/${survey.id}`)).json();
  const current = saved.schemas.find((s: { id: string }) => s.id === saved.active_schema_id);
  expect(current.version).toBe(2);
  expect(current.fields[0]).toMatchObject({ type: 'enum', options: ['良い', '改善'] });
  const original = await (await request.get(`/api/conversations/${conversation.id}`)).json();
  expect(original.schema_id).toBe(conversation.schema_id);
  expect(original.schema_id).not.toBe(current.id);
  await page.getByRole('button', { name: '新しい調査', exact: true }).click();
  await expect(page.getByRole('heading', { name: '新しい調査を作成', exact: true })).toBeVisible();
  await page.locator('.survey-card').filter({ hasText: survey.title }).click();
  await expect(page.getByRole('button', { name: '新しい版の案を作る', exact: true })).toBeVisible();
});

test('収集設定の未保存入力を守り、設定案を作る前にAIへ送る内容を示す', async ({ page, request }) => {
  const { survey } = await seed(request);
  await page.route('**/api/health', async route => {
    const response = await route.fetch();
    // Select the live UI only. All requests are still handled by the local demo provider.
    await route.fulfill({ response, json: { ...await response.json(), ai_mode: 'llm' } });
  });
  await page.goto(`/admin/surveys?survey_id=${survey.id}`);
  const propose = page.getByRole('button', { name: '新しい版の案を作る' });
  await expect(propose).toHaveAccessibleDescription('設定案の作成時に、調査名・目的・収集内容・参考資料をAIの接続先に送ります。');
  await propose.click();

  const draft = page.getByLabel('項目名', { exact: true });
  const original = await draft.inputValue();
  await draft.fill('未保存の項目名');
  const addSurvey = page.getByRole('button', { name: '新しい調査', exact: true });
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('未保存の入力');
    await dialog.dismiss();
  });
  await addSurvey.click();
  await expect(draft).toHaveValue('未保存の項目名');
  page.once('dialog', dialog => dialog.accept());
  await addSurvey.click();

  const title = page.getByLabel('調査名', { exact: true });
  await title.fill('未保存の調査');
  const selectedSurvey = page.getByRole('button', { name: survey.title, exact: true });
  page.once('dialog', dialog => dialog.dismiss());
  await selectedSurvey.click();
  await expect(title).toHaveValue('未保存の調査');
  page.once('dialog', dialog => dialog.accept());
  await selectedSurvey.click();
  await expect(draft).toHaveValue(original);
});
