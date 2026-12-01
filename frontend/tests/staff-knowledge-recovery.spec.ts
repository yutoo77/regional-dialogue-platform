import { expect, test } from '@playwright/test';

test('一括編集の競合を見比べ、選んだ内容だけを最新版に引き継ぐ', async ({ page, request }) => {
  const response = await request.post('/api/projects/start', {
    data: { title: '架空・施設資料の競合復帰', purpose: '施設案内の使い方を知る。' },
  });
  expect(response.ok()).toBeTruthy();
  const survey = await response.json();
  const facilityId = survey.facility_id || survey.id;
  const created = await request.post('/api/knowledge', {
    data: { facility_id: facilityId, title: '架空・休憩場所', content: '入口付近のベンチ。', external_id: 'rest-guide' },
  });
  expect(created.ok()).toBeTruthy();
  const original = await created.json();

  await page.goto(`/admin/knowledge?survey_id=${survey.id}`);
  await page.locator('.knowledge-source').click();
  const detail = page.getByRole('region', { name: '案内資料の詳細' });
  await detail.getByText('出典・版履歴', { exact: true }).click();
  await expect(detail.locator('.knowledge-read-meta')).toContainText('第1版');
  await detail.getByRole('button', { name: '一覧へ', exact: true }).click();
  await page.getByRole('button', { name: '登録ツール', exact: true }).click();
  await page.getByRole('button', { name: 'まとめて登録・更新', exact: true }).click();
  await page.getByRole('button', { name: '登録済み資料を編集用に読み込む' }).click();
  const name = page.getByLabel('資料1の名前', { exact: true });
  const content = page.getByLabel('資料1の本文', { exact: true });
  await name.fill('架空・休憩場所と利用案内');
  await content.fill('入口付近と展望台にベンチ。');
  const inspect = page.getByRole('button', { name: '保存前に内容を確認' });
  const apply = page.getByRole('button', { name: '確認した内容をまとめて保存' });
  await inspect.click();
  await expect(page.getByRole('region', { name: '一括登録の保存前確認' })).toContainText('1件更新');

  const concurrent = await request.put(`/api/knowledge/${original.source_id}`, {
    data: { expected_revision: original.revision, content: '東側通路にベンチ。', status: 'retired' },
  });
  expect(concurrent.ok()).toBeTruthy();
  await apply.click();
  await expect(content).toHaveValue('入口付近と展望台にベンチ。');
  await expect(apply).toHaveCount(0);
  await page.getByRole('button', { name: '競合した資料を最新版と見比べる' }).click();
  const comparison = page.getByRole('region', { name: '一括登録と最新版の比較' });
  await expect(comparison.getByText('入口付近と展望台にベンチ。', { exact: true })).toBeVisible();
  const rebase = comparison.getByRole('button', { name: 'この資料を最新版へ引き継ぐ' });
  await expect(rebase).toBeDisabled();
  await comparison.getByRole('radio', { name: /最新版.*東側通路にベンチ/ }).check();
  await rebase.click();
  await expect(name).toHaveValue('架空・休憩場所と利用案内');
  await expect(content).toHaveValue('東側通路にベンチ。');
  await expect(apply).toHaveCount(0);
  await inspect.click();
  await apply.click();
  await expect(page.getByRole('status').filter({ hasText: '更新1件' })).toBeVisible();

  const stored = await (await request.get(`/api/knowledge?facility_id=${facilityId}`)).json();
  expect(stored).toHaveLength(1);
  expect(stored[0]).toMatchObject({ title: '架空・休憩場所と利用案内', content: '東側通路にベンチ。', status: 'retired', revision: 3 });
});
