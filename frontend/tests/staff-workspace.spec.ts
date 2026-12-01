import { expect, test } from '@playwright/test';

test('まとめの取得中・通信失敗・0件・整理失敗を分け、閲覧から生成しない', async ({ page }) => {
  let state: 'offline' | 'empty' | 'failed' = 'offline';
  let releaseRequest!: () => void;
  const firstRequest = new Promise<void>(resolve => { releaseRequest = resolve; });
  let generationRequests = 0;
  await page.route('**/api/**', async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === '/api/results/generate' || pathname.endsWith('/retry')) {
      generationRequests++;
      return route.fulfill({ status: 403, json: { detail: 'この試験では生成を停止しています。' } });
    }
    if (pathname === '/api/surveys') return route.fulfill({ json: [{ id: 'staff-states', title: '架空・状態確認', schemas: [] }] });
    if (pathname === '/api/jobs') return route.fulfill({ json: [{ id: 'failed-extract', task: 'extract', state: 'failed', retryable: false, error: '整理を完了できませんでした。' }] });
    if (pathname !== '/api/results') return route.continue();
    if (state === 'offline') {
      await firstRequest;
      return route.fulfill({ status: 503, json: { detail: 'まとめに接続できませんでした。' } });
    }
    const failed = state === 'failed';
    return route.fulfill({ json: {
      survey_id: 'staff-states', version: 1, fingerprint: state, generated_at: '2026-11-11T05:00:00Z',
      scope: { origin: 'demo_fixture', date_from: null, date_to: null, schema_id: null },
      state: 'current', headline: failed ? 'まだ整理できていない声があります。' : 'この条件の声はまだ届いていません。',
      counts: { conversations: failed ? 1 : 0, represented_conversations: 0, voices: 0, inquiries: 0,
        opinions: 0, included: 0, held: 0, excluded: 0, unreviewed: 0, processing_pending: 0, processing_failed: failed ? 1 : 0 },
      topics: [], exceptions: [],
    } });
  });
  await page.goto('/admin/results?analysis=1&survey_id=staff-states');
  try {
    await expect(page.getByRole('status')).toContainText('届いた声を読み込んでいます');
    await expect(page.locator('.results-counts')).toHaveCount(0);
  } finally {
    releaseRequest();
  }
  await expect(page.getByRole('alert')).toContainText('まとめに接続できませんでした');
  state = 'empty';
  await page.getByRole('button', { name: '再読み込み', exact: true }).click();
  await expect(page.getByRole('region', { name: '声の全体像' })).toContainText('この条件の声はまだ届いていません');
  state = 'failed';
  await page.getByRole('button', { name: '更新状況を確認', exact: true }).click();
  const processing = page.getByRole('region', { name: '整理の進み具合' });
  await expect(processing).toContainText('発言は保存されています');
  await processing.getByText('失敗した処理と復帰').click();
  await expect(processing.getByRole('button', { name: 'この会話の整理を再試行' })).toBeDisabled();
  await expect(page.getByText('この条件の声はまだ届いていません。')).toHaveCount(0);
  expect(generationRequests).toBe(0);
});
