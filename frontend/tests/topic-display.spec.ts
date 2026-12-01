import { expect, test, type Page } from '@playwright/test';

const survey = { id: 'survey-topic-display', title: '架空の展示館', active_schema_id: 'schema-active', schemas: [] };
const baseCategory = { id: 'category-stable', category: '案内', display_name: null as string | null, icon: 'default' };
const active = { schema_id: 'schema-active', schema_version: 2, active: true, revision: 0, updated_at: null, categories: [baseCategory] };
const older = { ...active, schema_id: 'schema-older', schema_version: 1, active: false,
  categories: [{ ...baseCategory, id: 'category-older' }] };

async function staff(page: Page, role: 'admin' | 'editor' | 'viewer') {
  await page.route('**/api/health', route => route.fulfill({ json: { auth_required: true, ai_mode: 'demo', generation_enabled: true } }));
  await page.route('**/api/auth/session', route => route.fulfill({ json: {
    csrf_token: 'fake-token',
    account: { id: role, role, display_name: '架空の職員', facility_id: 'museum', facility_name: '架空の展示館' },
  } }));
  await page.route('**/api/surveys', route => route.fulfill({ json: [survey] }));
}

test('施設別に保存した分類表示で質問を見分け、別の質問と混ぜずに引用を読める', async ({ page }) => {
  await staff(page, 'admin');
  const questions = [
    { category: '案内', displayName: '投影の利用案内', quote: '星空投影に予約は必要ですか' },
    { category: '体験講座', displayName: '工作の参加方法', quote: '工作に持ち物は必要ですか？' },
  ];
  const topics = questions.map(({ category, quote }, index) => {
    const id = 'question-' + index;
    const source = { candidate_id: id, conversation_id: 'conversation-' + index, message_id: 'message-' + index,
      quote, revision: 1 };
    return { id: 'topic-' + id, label: quote, category: '施設案内への問い合わせ', source_categories: [category],
      location: null, sentiment: 'neutral', section: 'inquiry', opinions: 1, conversations: 1, candidate_ids: [id],
      representative_quotes: [source], observations: [{ id, schema_id: active.schema_id, summary: quote, category,
        information_type: 'inquiry', conversation_id: source.conversation_id, evidence: [source] }] };
  });
  await page.route('**/api/staff/topic-display**', route => route.fulfill({ json: { survey_id: survey.id, schemas: [
    { ...active, categories: questions.map(({ category, displayName }, index) => ({
      ...baseCategory, id: 'category-' + index, category, display_name: displayName,
    })) },
  ] } }));
  await page.route('**/api/results?*', route => route.fulfill({ json: {
    survey_id: survey.id, scope: { date_from: null, date_to: null, origin: 'demo_fixture', schema_id: active.schema_id },
    state: 'current', overview: { text: '施設の使い方について質問が届いています。', counts: { inquiry: 2 } },
    counts: { conversations: 2, opinions: 2, included: 2, inquiries: 2 }, topics, inquiry_topics: topics, exceptions: [],
  } }));
  await page.goto('/admin/results?survey_id=' + survey.id);
  const ratings = page.getByRole('region', { name: '評価から探す' });
  await expect(ratings.getByRole('button')).toHaveCount(2);
  await expect(ratings.getByRole('button', { name: /良かった点\s*0件/ })).toBeVisible();
  await expect(ratings.getByRole('button', { name: /悪かった点\s*0件/ })).toBeVisible();
  await page.getByRole('button', { name: '絞り込み', exact: true }).click();
  await page.getByRole('button', { name: '質問', exact: true }).click();
  await page.keyboard.press('Escape');
  const grid = page.getByRole('region', { name: '話題', exact: true });
  await expect(grid.getByRole('button', { name: questions[1].displayName, exact: true })).toBeVisible();
  await grid.getByRole('button', { name: questions[0].displayName, exact: true }).click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('heading')).toHaveText(questions[0].quote);
  await expect(single).not.toContainText(questions[1].quote);
  await expect(single.getByRole('button', { name: '来訪者の発言', exact: true })).toBeVisible();
  await single.getByRole('button', { name: 'その他の操作' }).click();
  await expect(single.getByRole('button', { name: '対応に追加' })).toHaveCount(0);
});

test('分類表示の保存競合は入力を保持し、明示的な読み直しと収集設定版の切替ができる', async ({ page }) => {
  await staff(page, 'admin');
  let value = active;
  let needConflict = true;
  await page.route('**/api/staff/topic-display**', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { survey_id: survey.id, schemas: [value, older] } });
    expect(route.request().headers()['x-rdp-csrf']).toBe('fake-token');
    const body = route.request().postDataJSON();
    expect(body.expected_revision).toBe(value.revision);
    if (needConflict) {
      needConflict = false;
      value = { ...value, revision: 1, categories: [{ ...baseCategory, display_name: '受付案内' }] };
      return route.fulfill({ status: 409, json: { detail: '保存競合' } });
    }
    expect(body.categories).toEqual([{ id: baseCategory.id, display_name: '展示室の順路', icon: 'wayfinding' }]);
    value = { ...value, revision: value.revision + 1, categories: [{ ...baseCategory, ...body.categories[0] }] };
    return route.fulfill({ json: value });
  });
  await page.goto('/admin/topic-display?survey_id=' + survey.id);
  const name = page.getByLabel('案内の表示名', { exact: true });
  const save = page.getByRole('button', { name: '表示設定を保存' });
  await name.fill('私の下書き');
  await save.click();
  await expect(page.getByRole('alert')).toContainText('入力した内容を保持');
  await expect(name).toHaveValue('私の下書き');
  await expect(save).toBeDisabled();
  page.once('dialog', dialog => dialog.dismiss());
  await page.getByRole('button', { name: '最新の設定を読み込む' }).click();
  await expect(name).toHaveValue('私の下書き');
  page.once('dialog', dialog => dialog.accept());
  await page.getByRole('button', { name: '最新の設定を読み込む' }).click();
  await expect(name).toHaveValue('受付案内');
  await name.fill('展示室の順路');
  await page.getByLabel('案内のアイコン', { exact: true }).selectOption('wayfinding');
  await save.click();
  await expect(page.getByRole('status')).toContainText('保存しました');
  const version = page.getByLabel('収集設定の版', { exact: true });
  await version.selectOption(older.schema_id);
  await expect(name).toHaveValue('');
  await version.selectOption(active.schema_id);
  await expect(name).toHaveValue('展示室の順路');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

for (const role of ['viewer', 'editor'] as const) {
  test(role + 'には分類の設定画面を開かない', async ({ page }) => {
    await staff(page, role);
    let calls = 0;
    await page.route('**/api/staff/topic-display**', route => {
      calls++;
      return route.fulfill({ status: 403, json: { detail: '権限なし' } });
    });
    await page.goto('/admin/topic-display?survey_id=' + survey.id);
    await expect(page.getByText('この操作には管理者権限が必要です')).toBeVisible();
    await expect(page.getByLabel('案内の表示名')).toHaveCount(0);
    expect(calls).toBe(0);
  });
}

test('自動で用意したアイコンを表示し、手動設定から提案へ戻せる', async ({ page }) => {
  await staff(page, 'admin');
  const suggested = { ...baseCategory, icon: 'wayfinding', icon_source: 'ai', suggested_icon: 'wayfinding' };
  let value = { ...active, categories: [suggested] };
  await page.route('**/api/staff/topic-display**', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { survey_id: survey.id, schemas: [value] } });
    const { expected_revision, categories: [choice] } = route.request().postDataJSON();
    expect(expected_revision).toBe(value.revision);
    value = { ...value, revision: value.revision + 1, categories: [{
      ...suggested, icon: choice.icon, icon_source: choice.inherit_icon ? 'ai' : 'manual',
    }] };
    return route.fulfill({ json: value });
  });
  await page.goto('/admin/topic-display?survey_id=' + survey.id);
  const row = page.locator('.topic-display-row').first();
  const icon = row.getByLabel('案内のアイコン', { exact: true });
  const save = page.getByRole('button', { name: '表示設定を保存' });
  await expect(icon).toHaveValue('wayfinding');
  await expect(row.getByText('AI提案', { exact: true })).toBeVisible();
  await icon.selectOption('default');
  await save.click();
  await expect(page.getByRole('status')).toContainText('保存しました');
  await page.reload();
  await expect(icon).toHaveValue('default');
  await expect(row.getByText('手動設定', { exact: true })).toBeVisible();
  await row.getByRole('button', { name: '案内のアイコンを提案に戻す' }).click();
  await expect(icon).toHaveValue('wayfinding');
  await expect(row.getByText('提案を使用', { exact: true })).toBeVisible();
  await save.click();
  await expect(row.getByText('AI提案', { exact: true })).toBeVisible();
});
