import { expect, test, type Page } from '@playwright/test';

const survey = { id: 'ops-demo-survey', title: '架空施設の来訪調査' };
const time = 1796112000;
const traceId = 'b'.repeat(32);
const subject = 'c'.repeat(32);
const trace = { trace_id: traceId, span_id: 'a'.repeat(32), parent_id: null, name: 'turn.request', started_at: time,
  duration_ms: 230, outcome: 'error', status: 'error', subject, attributes: { reason: 'connection_failed' } };
const span = { ...trace, span_id: 'd'.repeat(32), parent_id: trace.span_id, name: 'provider.call', started_at: time + .03,
  duration_ms: 175, attributes: { model: 'fixture-model', reason: 'connection_failed', prompt_version: 'dialogue-v1' } };

async function session(page: Page, role = 'admin') {
  await page.route('**/api/health', route => route.fulfill({ json: {
    auth_required: true, ai_mode: 'demo', generation_enabled: true, ops_available: true,
  } }));
  await page.route('**/api/auth/session', route => route.fulfill({ json: {
    account: { id: 'operator-fixture', username: 'operator-fixture', display_name: '架空の管理者', role,
      facility_id: 'ops-demo', facility_name: '架空科学館' }, csrf_token: 'fixture',
  } }));
  await page.route('**/api/surveys', route => route.fulfill({ json: [survey] }));
}

test('operators see an action first and disclose the scoped technical evidence on demand', async ({ page }) => {
  await session(page);
  const filters: { hours?: string; subject?: string; survey_id?: string }[] = [];
  const details: string[] = [];
  await page.route(url => url.pathname === '/api/ops', route => {
    const query = Object.fromEntries(new URL(route.request().url()).searchParams);
    filters.push(query);
    const empty = query.survey_id === survey.id;
    return route.fulfill({ json: {
      sample_size: empty ? 0 : 2, truncated: false, retention_days: 14, metrics: [], traces: empty ? [] : [trace],
      state: empty ? 'unobserved' : 'attention', data_mode: 'demo', worker: { state: 'unknown', age_seconds: null }, queue: [],
      activity: { typed_replies: 0, routed_to_guidance: 0, guidance: 0, searched_again: 0 },
      coverage: { spans: empty ? 0 : 2, unscoped_spans: 0, dropped_spans: 0, last_write_failure_at: null,
        retention_limited: false, data_modes: { demo: 1, llm: 1, unknown: 0 } },
      alerts: empty ? [] : [{ code: 'documents_expired', severity: 'warning', count: 2, destination: 'knowledge' },
        { code: 'model_unavailable', severity: 'error', count: 1, destination: 'device', trace_id: traceId }],
      usage: { requests: empty ? 0 : 2, denied: 0, token_usage_known: 0, estimate_known: 0, reservation_known: 2,
        input_tokens: null, output_tokens: null, estimate_usd: null, reserved_usd: .025 },
      trend: empty ? [] : [{ start: time - 3600, count: 4, errors: 1, held: 1 }, { start: time, count: 0, errors: 0, held: 0 }],
    } });
  });
  await page.route(`**/api/ops/traces/${traceId}`, route => {
    details.push(route.request().method());
    return route.fulfill({ json: { spans: [trace, span], truncated: false } });
  });

  await page.goto('/admin/diagnostics');
  await expect(page.getByRole('heading', { name: '運用状況' })).toBeVisible();
  await expect(page.getByRole('heading', { name: '対応が必要な項目があります' })).toBeVisible();
  await expect(page.getByRole('link', { name: '案内資料を見る' })).toHaveAttribute('href', '/admin/knowledge');
  await expect(page.getByText('架空科学館', { exact: true })).toBeVisible();
  await expect(page.getByText('模擬モード', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: '工程別集計' })).not.toBeVisible();
  expect(filters[0]).toEqual({ hours: '24' });
  expect(details).toEqual([]);

  const chart = page.getByRole('group', { name: '時間帯ごとの処理数' });
  const missing = chart.getByRole('button', { name: /記録なし/ });
  await missing.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(chart.getByRole('button', { name: /処理4件/ })).toBeFocused();
  await expect(page.getByText('保留 1件', { exact: true })).toBeVisible();
  await page.getByText('利用状況', { exact: true }).click();
  await expect(page.locator('.ops-usage dd').filter({ hasText: '0.025 USD' })).toBeVisible();
  await expect(page.getByText('不明', { exact: true })).toHaveCount(2);

  await page.getByRole('button', { name: '処理履歴を見る' }).click();
  await expect(page.getByRole('heading', { name: '個別処理の内訳' })).toBeFocused();
  await expect(page.getByText('モデルの接続設定は運用担当者に確認してください。', { exact: true })).toBeVisible();
  await expect(page.getByText('モデル実行', { exact: true })).toBeVisible();
  expect(details).toEqual(['GET']);
  await page.getByText('記録の詳細', { exact: true }).last().click();
  await expect(page.getByText('dialogue-v1', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '同じ会話の処理を見る' }).click();
  await expect(page.getByText('同じ会話の処理を表示中')).toBeVisible();
  await expect.poll(() => filters.at(-1)).toEqual({ hours: '24', subject });
  await page.getByRole('button', { name: '工程別集計' }).click();
  await expect(page.getByText(/記録時の設定 · 模擬 1件 · 実AI設定 1件/)).toBeVisible();

  await page.getByRole('combobox', { name: '調査', exact: true }).selectOption(survey.id);
  await page.getByRole('combobox', { name: '期間', exact: true }).selectOption('168');
  await expect(page.getByRole('heading', { name: 'この期間の処理記録はありません' })).toBeVisible();
  await expect.poll(() => filters.at(-1)).toEqual({ hours: '168', survey_id: survey.id });
  await expect(page.getByText('同じ会話の処理を表示中')).not.toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test('a viewer cannot open management diagnostics', async ({ page }) => {
  await session(page, 'viewer');
  const requests: string[] = [];
  await page.route('**/api/ops**', route => { requests.push(route.request().method()); return route.abort(); });
  await page.goto('/admin/diagnostics');
  await expect(page.getByRole('heading', { name: 'この操作には管理者権限が必要です' })).toBeVisible();
  await page.getByRole('button', { name: '職員メニューの詳細' }).click();
  await expect(page.getByRole('button', { name: '運用状況' })).not.toBeVisible();
  expect(requests).toEqual([]);
});
