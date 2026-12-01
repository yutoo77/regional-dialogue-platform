import { test, expect } from '@playwright/test';

test('確認専用の架空APIで場所不明を表示し、必須メモを増やさず判断を保存できる', async ({ page }) => {
  const time = '2026-11-06T03:00:00Z';
  const confirmationPoints = [{
    kind: 'location',
    question: '景色を眺めた場所はどこですか？',
    evidence: [{ message_id: 'synthetic-user', quote: 'あの辺りの場所の名前は覚えていません。' }],
  }];
  const proposal = {
    item_id: 'opinion', category: '景観', value: '景色が良かった', summary: '景色が良かった',
    location: null, sentiment: 'positive',
    evidence: [{ message_id: 'synthetic-user', quote: '景色は良かったです。' }],
    confirmation_points: confirmationPoints,
    needs_confirmation: true, suggested_category: null,
  };
  let candidate = {
    ...proposal, id: 'synthetic-candidate', conversation_id: 'synthetic-conversation',
    schema_id: 'synthetic-schema', origin: 'demo_fixture', status: 'pending', revision: 1,
    created_at: time, updated_at: time, validation_issues: [], ai_proposal: proposal,
    history: [] as Record<string, unknown>[],
  };
  const survey = {
    id: 'synthetic-survey', title: '確認事項の画面試験（架空）', purpose: '原文と確認事項を表示する。',
    collection_targets: '景観', reference_material: '', created_at: time, active_schema_id: 'synthetic-schema',
    schemas: [{ id: 'synthetic-schema', survey_id: 'synthetic-survey', version: 1, status: 'confirmed',
      origin: 'demo_fixture', created_at: time, categories: ['景観'], fields: [{
        id: 'opinion', label: '体験・意見', type: 'string', options: [], required: false, confirmation_rule: '',
      }] }],
  };
  const conversation = {
    id: 'synthetic-conversation', survey_id: survey.id, schema_id: 'synthetic-schema',
    status: 'completed', created_at: time, messages: [{
      id: 'synthetic-user', role: 'user', text: '景色は良かったです。あの辺りの場所の名前は覚えていません。', created_at: time,
    }],
  };
  const patches: Record<string, unknown>[] = [];
  await page.route('**/api/**', async route => {
    const pathname = new URL(route.request().url()).pathname;
    let body: unknown;
    if (pathname === '/api/health') body = { status: 'ok', ai_mode: 'demo', generation_enabled: false };
    else if (pathname === '/api/demo/fixtures') body = [];
    else if (pathname === '/api/surveys') body = [survey];
    else if (pathname === '/api/stats') body = {
      conversations: 1, opinions: 1, confirmed: candidate.status === 'confirmed' ? 1 : 0,
      pending: candidate.status === 'pending' ? 1 : 0, on_hold: 0, rejected: 0,
      by_category: [{ label: '景観', count: 1 }], by_location: [{ label: '場所未確認', count: 1 }],
    };
    else if (pathname === '/api/conversations') body = [{ ...conversation, candidates: [candidate] }];
    else if (pathname === '/api/candidates') body = [candidate];
    else if (pathname === '/api/candidates/synthetic-candidate' && route.request().method() === 'PATCH') {
      const patch = route.request().postDataJSON();
      patches.push(patch);
      const before = structuredClone(candidate);
      candidate = {
        ...candidate, status: patch.status, summary: patch.summary, confirmation_points: patch.confirmation_points, needs_confirmation: false, revision: 2,
        history: [{ before, after: { status: patch.status, summary: patch.summary }, note: patch.note }],
      };
      body = candidate;
    } else throw new Error('未定義の架空API要求: ' + pathname);
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });

  await page.goto('/?page=review');
  await expect(page.getByText('AI生成停止中', { exact: true })).toHaveCount(0);
  await page.locator('.candidate-row').click();
  await page.getByRole('button', { name: '修正する', exact: true }).click();
  await page.getByRole('button', { name:'来訪者の発言', exact:true }).click();
  await page.getByText('分類・確認状態', { exact:true }).click();
  await page.locator('.review-confirmation-points > summary').click();
  const points = page.getByRole('region', { name: '確認事項の編集' });
  await expect(page.getByLabel('確認事項1の内容')).toHaveValue(confirmationPoints[0].question);
  await points.getByText('関連する発言と確認先', { exact: false }).click();
  await expect(page.getByLabel('確認事項1の根拠1の引用')).toHaveValue(confirmationPoints[0].evidence[0].quote);
  await expect(page.locator('.source-message mark')).toContainText(confirmationPoints[0].evidence[0].quote);
  const memo = page.getByRole('textbox', { name: /確認メモ/ });
  await expect(memo).toHaveAttribute('aria-required', 'false');
  expect(patches).toHaveLength(0);
  await memo.fill('原文を照合し、場所は不明として保存する判断を記録。');
  await page.getByLabel('確認事項1の状態', { exact: true }).selectOption('unknown');
  await expect(page.getByLabel('確認事項1の判断対象', { exact: true })).toHaveValue('reviewer');
  await expect(page.getByLabel('確認事項1の判断対象', { exact: true })).toBeDisabled();
  await page.getByRole('textbox', { name: '意見のまとめ', exact: true }).fill('景観に肯定的な感想。場所は未特定。');
  await page.getByRole('combobox', { name: '確認状態', exact: true }).selectOption('confirmed');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('確認済み');
  expect(patches).toHaveLength(1);
  expect(patches[0].note).toContain('場所は不明');
  expect(candidate.confirmation_points[0]).toMatchObject({ resolution: 'unknown', audience: 'reviewer' });
  expect(patches[0].confirmation_points).toEqual(candidate.confirmation_points);
  expect(candidate.ai_proposal).toEqual(proposal);
  await expect(page.getByRole('button', { name: '修正する', exact: true })).toBeVisible();
  await page.goto(`/visit/${survey.id}`);
  await expect(page.locator('nav')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'はじめる', exact: true })).toBeDisabled();
});
