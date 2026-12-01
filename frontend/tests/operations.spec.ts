import { expect, test, type Page } from '@playwright/test';

const facility = 'ops-fixture';
const survey = { id: 'ops-survey', title: '架空施設の来訪調査', schemas: [] };
const sourceId = 'fixture-source', revisionId = 'fixture-document';
const jobId = 'fixture-job', conversationId = 'fixture-conversation';
const traceId = 'b'.repeat(32), secondTrace = 'd'.repeat(32);
const stamp = 1796112000;
const source = { source_id: sourceId, id: revisionId, revision: 5, version: 2, title: '架空施設の閉館時間',
  facility_id: facility, content: '閉館時間は17時です。', status: 'active', source_type: 'manual', fictional: true,
  effective_from: '2025-01-01', effective_to: '2026-01-01', freshness: 'expired' };
const queued = { job_id: 'fixture-old-queue', task: 'extract', state: 'queued', reason: 'queued_overdue',
  survey_id: survey.id, conversation_id: 'fixture-waiter' };
const failed = { job_id: jobId, task: 'extract', state: 'failed', reason: 'failed', survey_id: survey.id, conversation_id: conversationId };
const trace = { trace_id: traceId, span_id: 'a'.repeat(32), parent_id: null, name: 'schema.setup', started_at: stamp,
  duration_ms: 230, outcome: 'error', status: 'error', subject: 'c'.repeat(32), attributes: { reason: 'ledger_unavailable' } };
const incident = { code: 'ledger_unavailable', trace_id: traceId, count: 16, trace_count: 16, latest_at: stamp,
  assessment: 'later_success', later_success_at: stamp + 3600 };

async function environment(page: Page, role = 'admin') {
  const requests: URL[] = [], mutations: string[] = [];
  let expired = true, pending = true;
  const docs = (applicable: boolean) => ({ items: expired && applicable ? [source] : [], total: expired && applicable ? 1 : 0, page: 1, page_size: 15, applicable });
  const jobs = () => ({ items: pending ? [failed, queued] : [queued], total: pending ? 2 : 1, page: 1, page_size: 15, oldest_waiting_seconds: 552 });
  await page.route('**/api/health', route => route.fulfill({ json: {
    auth_required: true, ai_mode: 'demo', generation_enabled: true, ops_available: true,
  } }));
  await page.route('**/api/auth/session', route => route.fulfill({ json: {
    account: { id: 'operator-fixture', username: 'operator-fixture', display_name: '架空の管理者', role,
      facility_id: facility, facility_name: '架空科学館' }, csrf_token: 'fixture',
  } }));
  await page.route('**/api/surveys', route => route.fulfill({ json: [survey] }));
  await page.route(url => url.pathname === '/api/ops' || url.pathname.startsWith('/api/ops/'), route => {
    const url = new URL(route.request().url());
    requests.push(url);
    expect(route.request().method()).toBe('GET');
    const applicable = !url.searchParams.has('survey_id');
    if (url.pathname === '/api/ops/current/documents') return route.fulfill({ json: docs(applicable) });
    if (url.pathname === '/api/ops/current/jobs') return route.fulfill({ json: jobs() });
    if (url.pathname === '/api/ops/traces') return route.fulfill({ json: {
      traces: [{ ...trace, trace_id: url.searchParams.get('page') === '2' ? secondTrace : traceId }],
      total: url.searchParams.has('incident') ? 16 : 1, page: Number(url.searchParams.get('page')), page_size: 15,
    } });
    if (url.pathname.startsWith('/api/ops/traces/')) return route.fulfill({ json: {
      spans: [trace], truncated: false, incidents: [incident],
    } });
    return route.fulfill({ json: {
      sample_size: 2, truncated: false, retention_days: 14, metrics: [], traces: [],
      current: { state: 'attention', expired_sources: docs(applicable), jobs: jobs() }, history: { incidents: [incident] },
      worker: { state: 'unknown', age_seconds: null }, queue: [], activity: { typed_replies: 0, routed_to_guidance: 0, guidance: 0, searched_again: 0 },
    } });
  });
  await page.route(url => url.pathname === '/api/knowledge', route => route.fulfill({ json: [expired ? source : { ...source,
    id: 'fixture-updated-document', version: 3, revision: 6, freshness: 'applicable', effective_to: '2030-01-01' }] }));
  await page.route(`**/api/knowledge/${sourceId}`, route => {
    mutations.push(route.request().method());
    expect(route.request().postDataJSON()).toMatchObject({ expected_revision: 5, effective_to: '2030-01-01' });
    expired = false;
    return route.fulfill({ json: { ...source, id: 'fixture-updated-document', version: 3, revision: 6, freshness: 'applicable', effective_to: '2030-01-01' } });
  });
  await page.route(url => url.pathname === '/api/conversations', route => route.fulfill({ json: [{ id: conversationId, status: 'closed',
    survey_id: survey.id, processing_status: pending ? 'failed' : 'queued', schema_id: 'fixture-schema', created_at: '2026-12-01T08:00:00Z',
    messages: [{ id: 'm1', role: 'user', text: 'ベンチの場所を教えてください。', created_at: '2026-12-01T08:00:00Z' }], candidates: [] }] }));
  await page.route(url => url.pathname === '/api/candidates', route => route.fulfill({ json: [] }));
  await page.route(url => url.pathname === '/api/jobs', route => route.fulfill({ json: [{ id: jobId, task: 'extract',
    conversation_id: conversationId, state: pending ? 'failed' : 'queued', retryable: pending, attempts: 1 }] }));
  await page.route(`**/api/jobs/${jobId}/retry`, route => {
    mutations.push(route.request().method()); pending = false;
    return route.fulfill({ status: 202, json: { accepted: true } });
  });
  return { requests, mutations };
}

test('operations links to a current revision and refreshes the same scope after a save', async ({ page }) => {
  const state = await environment(page);
  await page.goto('/admin/diagnostics?hours=168');
  const docs = page.getByRole('link', { name: /案内資料 有効期限切れ 1件/ });
  await expect(docs).toHaveAttribute('aria-current', 'true');
  await expect(page.getByRole('combobox', { name: '期間' })).not.toBeVisible();
  await expect(page.getByRole('button', { name: /意見整理 待機中 · 最長9分 2件/ })).toBeVisible();
  await docs.click();
  await expect(page.getByRole('heading', { name: source.title })).toBeFocused();
  await expect(page.getByText('現在の版 第2版 · 適用期間 2025-01-01〜2026-01-01')).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: '編集', exact: true }).click();
  await page.locator('input[aria-label="適用終了日"]').fill('2030-01-01');
  const save = page.getByRole('button', { name: '新しい版として保存', exact: true });
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect.poll(() => save.evaluate(el => el.getBoundingClientRect().bottom < document.querySelector('.staff-rail')!.getBoundingClientRect().top)).toBe(true);
  await save.click();
  await expect(page.getByText('資料の第3版を保存しました。')).toBeVisible();
  await page.getByRole('link', { name: '運用状況へ戻る' }).click();
  await expect(page).toHaveURL(/\/admin\/diagnostics\?.*hours=168.*view=documents/);
  await expect(page.getByText('現在、期限切れの案内資料はありません。')).toBeVisible();
  expect(state.mutations).toEqual(['PUT']);
  expect(state.requests.filter(url => url.pathname.startsWith('/api/ops/current')).every(url => !url.searchParams.has('hours'))).toBe(true);
});

test('mobile operations keeps the actionable rows and returns from a guarded retry', async ({ page }) => {
  const state = await environment(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/diagnostics?survey=ops-survey');
  const job = page.getByRole('button', { name: /意見整理 待機中/ });
  await expect(job).toBeVisible();
  await expect(page.locator('#ops-section')).not.toBeVisible();
  await job.focus();
  await page.keyboard.press('Enter');
  await expect(page.getByRole('heading', { name: '意見整理', exact: true })).toBeFocused();
  await expect(job).not.toBeVisible();
  await page.getByRole('button', { name: '一覧へ戻る' }).click();
  await expect(job).toBeFocused();
  await page.keyboard.press('Enter');
  await page.getByRole('link', { name: /意見抽出 失敗/ }).click();
  await expect(page.getByText('ベンチの場所を教えてください。')).toBeVisible();
  await page.getByRole('button', { name: 'この会話の整理を再試行' }).click();
  await expect(page.getByText('保存した発言の整理を再試行します。')).toBeVisible();
  await expect(page.getByRole('button', { name: 'この会話の整理を再試行' })).not.toBeVisible();
  await page.getByRole('link', { name: '運用状況へ戻る' }).click();
  await expect(page).toHaveURL(/\/admin\/diagnostics\?.*survey=ops-survey.*view=jobs/);
  await expect(page.getByRole('link', { name: /意見抽出 失敗/ })).not.toBeVisible();
  await expect(page.getByRole('link', { name: /意見抽出 待機中/ })).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  expect(state.mutations).toEqual(['POST']);
});

test('history filters and pages in the server before drilling to evidence', async ({ page }) => {
  const state = await environment(page);
  await page.goto('/admin/diagnostics');
  await page.getByRole('button', { name: '処理履歴', exact: true }).click();
  await page.getByRole('combobox', { name: '期間' }).selectOption('168');
  await page.getByRole('button', { name: /利用台帳を確認できない 16件/ }).click();
  await expect.poll(() => state.requests.at(-1)?.searchParams.get('incident')).toBe('ledger_unavailable');
  await expect.poll(() => state.requests.at(-1)?.searchParams.get('status')).toBe('failed');
  await page.getByRole('button', { name: '次のページ' }).click();
  await expect.poll(() => state.requests.at(-1)?.searchParams.get('page')).toBe('2');
  await page.getByRole('button', { name: /収集設定.+失敗/ }).click();
  await expect(page.getByRole('heading', { name: '個別処理' })).toBeFocused();
  await expect(page.getByText('利用台帳を確認できず、モデルに送信していません')).toBeVisible();
  await expect(page.getByText(/元の会話の結果は別途確認してください/)).toBeVisible();
  const detail = state.requests.at(-1);
  expect(detail?.pathname).toBe(`/api/ops/traces/${secondTrace}`);
  expect(detail?.searchParams.get('hours')).toBe('168');
  expect(detail?.searchParams.get('incident')).toBe('ledger_unavailable');
  await page.getByRole('button', { name: '処理履歴へ戻る' }).click();
  await expect(page.getByRole('button', { name: /収集設定.+失敗/ })).toBeFocused();
  expect(state.mutations).toEqual([]);
});

test('viewer and forged return targets cannot open the operations workflow', async ({ page }) => {
  const state = await environment(page, 'viewer');
  await page.goto('/admin/diagnostics');
  await expect(page.getByRole('heading', { name: 'この操作には管理者権限が必要です' })).toBeVisible();
  expect(state.requests).toEqual([]);
  await page.goto('/admin/knowledge?return_to=https%3A%2F%2Finvalid.example%2Fadmin%2Fdiagnostics&source_id=fixture-source');
  await expect(page.getByRole('link', { name: '運用状況へ戻る' })).not.toBeVisible();
  expect(state.mutations).toEqual([]);
});
