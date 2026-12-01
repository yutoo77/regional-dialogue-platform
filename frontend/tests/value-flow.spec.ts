import { test, expect } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

test('目的から始め、未承認の声と出来事の属性が自動で届き、訂正・除外がまとめへ反映される', async ({ page, request }) => {
  const folder = path.resolve(process.env.RDP_SCREENSHOTS_DIR || '../.local/value-first/staff-e2e-screens');
  await mkdir(folder, { recursive: true });
  let schemaApprovals = 0, opinionApprovals = 0;
  page.on('request', event => {
    if (event.method() === 'POST' && /\/schemas\/[^/]+\/confirm$/.test(event.url())) schemaApprovals += 1;
    if (event.method() === 'PATCH' && /\/candidates\//.test(event.url()) && event.postDataJSON()?.status === 'confirmed') opinionApprovals += 1;
  });
  await page.goto('/admin/start');
  await page.getByLabel('声を集める場所・調査名').fill('架空・目的から始める来訪者ヒアリング');
  await page.getByLabel('知りたいこと・調査目的').fill('観光施設の良かった点や困りごとを知り、案内や休憩場所の改善に使いたい。');
  await page.getByText('質問票・施設資料を引き継ぐ（任意）', { exact: true }).click();
  await page.getByRole('checkbox', { name: '公園向けの既存の話題分類を使う' }).check();
  await page.screenshot({ path: path.join(folder, 'value-01-purpose.png'), fullPage: false });
  const created = page.waitForResponse(response => response.url().endsWith('/api/projects/start') && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'この目的で収集を始める', exact: true }).click();
  const survey = await (await created).json();
  expect(survey.active_schema_id).toBeTruthy();
  expect(survey.schemas[0]).toMatchObject({ status: 'active', activated_by: 'system' });
  await expect(page.getByRole('region', { name: '収集の準備完了' })).toBeVisible();
  await page.getByRole('button', { name: '来訪者画面を開く', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  const fixture = (await (await request.get('/api/demo/fixtures')).json()).find((item: { id: string }) => item.id === 'event_attributes');
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await page.getByLabel('体験や感想', { exact: true }).fill(fixture.messages[0]);
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.getByLabel('体験や感想', { exact: true })).toHaveCount(0);
  await page.screenshot({ path: path.join(folder, 'value-02-conversation.png'), fullPage: false });
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
  // Open a provisional topic before the semantic grouping arrives.
  let hideSemanticThemes = true;
  await page.route('**/api/results?*', async route => {
    if (!hideSemanticThemes || new URL(route.request().url()).searchParams.get('survey_id') !== survey.id) {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), themes: [] } });
  });
  await page.goto(`/admin/results?analysis=1&survey_id=${survey.id}`);
  await expect(page.locator('.results-counts')).toContainText('2件の声', { timeout: 20000 });
  expect(schemaApprovals).toBe(0); expect(opinionApprovals).toBe(0);
  const candidates = await (await request.get(`/api/candidates?survey_id=${survey.id}`)).json();
  const cleaning = candidates.find((item: { category: string }) => item.category === '清掃');
  expect(cleaning).toMatchObject({ status: 'pending', human_review: 'unreviewed', aggregation_status: 'included' });
  await page.screenshot({ path: path.join(folder, 'value-03-summary.png'), fullPage: false });
  const topic = page.getByRole('region', { name: '意味が関連する話題' })
    .getByRole('button', { name: /^清掃/ });
  const topicDetail = page.getByRole('region', { name: '話題の詳細' });
  await expect(page.getByRole('region', { name: '声の全体像' })).toContainText(cleaning.summary);
  await topic.click();
  await expect(topicDetail.locator('blockquote')).not.toBeVisible();
  await topicDetail.getByText('引用と属性', { exact: true }).click();
  await expect(topicDetail.locator('.results-attributes')).toContainText('朝9時頃');
  await expect(topicDetail.locator('.results-attributes')).toContainText('3本くらい');
  await expect(topicDetail.locator('blockquote')).toContainText('ペットボトルが3本くらい');
  await page.screenshot({ path: path.join(folder, 'value-04-evidence-attributes.png'), fullPage: false });
  await topicDetail.getByRole('button', { name: '対応を検討', exact: true }).click();
  await page.getByLabel('検討名', { exact: true }).fill('架空・ベンチ周辺の申告を調べる');
  await page.getByRole('button', { name: '検討を登録', exact: true }).click();
  await expect(page.locator('.results-notice[role="status"]').filter({hasText:'改善検討を登録しました'})).toBeVisible();
  const unchanged = (await (await request.get(`/api/candidates?survey_id=${survey.id}`)).json()).find((item: { id: string }) => item.id === cleaning.id);
  expect(unchanged.status).toBe('pending');
  await topicDetail.getByRole('link', { name: '元の声を見る', exact: true }).click();
  await expect(page.locator('.source-message mark')).toContainText('ペットボトルが3本くらい');
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await expect(page.getByRole('textbox', { name: '意見のまとめ', exact: true })).toHaveValue(cleaning.summary);
  await page.getByRole('textbox', { name: '意見のまとめ', exact: true }).fill('架空・朝9時頃にベンチ付近でペットボトルを約3本見かけた');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.locator('.review-product')).toHaveAttribute('aria-busy', 'false');
  await expect(page.getByRole('button', { name: '修正する', exact: true })).toBeVisible();
  await expect.poll(async () => {
    const response = await request.get(`/api/results?survey_id=${survey.id}`);
    const result = await response.json();
    return result.themes?.some((theme: { relatedness: string; member_ids: string[] }) =>
      theme.relatedness !== 'possible' && theme.member_ids.includes(cleaning.id));
  }, { timeout: 15000 }).toBe(true);
  hideSemanticThemes = false;
  await page.getByRole('link', { name: '集計へ戻る', exact: true }).click();
  await expect(topicDetail).toContainText('架空・朝9時頃にベンチ付近でペットボトルを約3本見かけた');
  await expect(page).toHaveURL(/(?:[?&])topic=theme_/);
  await expect(topicDetail.getByRole('link', { name: '元の声を見る', exact: true })).toBeFocused();
  await topicDetail.getByRole('link', { name: '元の声を見る', exact: true }).click();
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.getByText('分類・確認状態', { exact: true }).click();
  await page.getByRole('combobox',{ name:'確認状態', exact: true }).selectOption('rejected');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.locator('.review-summary-meta')).toContainText('却下');
  await page.getByRole('link', { name: '集計へ戻る', exact: true }).click();
  await expect(page.locator('.results-counts')).toContainText('1件の声');
  await expect(topic).toHaveCount(0);
  expect(opinionApprovals).toBe(0);
  await writeFile(path.join(folder, 'value-flow-operations.json'), JSON.stringify({ input_kind: 'scripted_synthetic', schema_approval_operations: schemaApprovals, opinion_approval_operations: opinionApprovals, automatic_opinions_before_review: 2, edited_without_confirmation: true, excluded_updates_summary: true }, null, 2));
});
