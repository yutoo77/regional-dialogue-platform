import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import type { VoiceResults } from '../src/admin/ResultsPage';

async function createSurvey(request: APIRequestContext) {
  const project = await request.post('/api/projects/start', { data: {
    title: '架空・職員画面の自動更新',
    purpose: '展望台の利用体験と気付いたことを聞く',
  } });
  expect(project.ok()).toBeTruthy();
  const { id: surveyId } = await project.json();
  const fixtures: { id: string; messages: string[] }[] = await (await request.get('/api/demo/fixtures')).json();
  const fixture = fixtures.find(item => item.id === 'event_attributes');
  if (!fixture) throw new Error('出来事の架空サンプルが見つかりませんでした');
  return { surveyId, text: fixture.messages[0] };
}

async function sendVisitorVoice(visitor: Page, text: string) {
  await visitor.getByRole('button', { name: 'はじめる', exact: true }).click();
  await visitor.getByRole('button', { name: '文字で入力', exact: true }).click();
  const input = visitor.getByLabel('体験や感想', { exact: true });
  await input.fill(text);
  await visitor.getByRole('button', { name: '送る', exact: true }).click();
  await expect(input).toHaveCount(0);
}

async function closeVisitorConversation(visitor: Page) {
  const closing = visitor.waitForResponse(response =>
    response.request().method() === 'POST' && /\/api\/conversations\/[^/]+\/close$/.test(new URL(response.url()).pathname));
  await visitor.getByRole('button', { name: '終了', exact: true }).click();
  const response = await closing;
  expect(response.status()).toBe(202);
  const conversation = await response.json();
  expect(conversation).toMatchObject({ status: 'closed', processing_status: 'queued' });
  await expect(visitor.getByRole('button', { name: '次の方へ', exact: true })).toBeVisible();
  return conversation as { id: string; processing_job_id: string };
}

test('別の来訪者が会話を保存すると、開いている意見に新着が届き、通信失敗からも復帰する', async ({ page: staff, browser, baseURL, request }) => {
  const { surveyId, text } = await createSurvey(request);
  let initialResult: VoiceResults | undefined;
  let showPendingOnce = false;
  let failNextPoll = false;
  let surveyUnavailable = false;
  let nextPollGate: Promise<void> | undefined;
  let documentRequests = 0;
  let generationRequests = 0;
  staff.on('request', req => {
    if (req.isNavigationRequest() && req.resourceType() === 'document') documentRequests++;
    if (req.method() !== 'GET' && /\/api\/(?:results\/generate|jobs\/[^/]+\/retry)$/.test(new URL(req.url()).pathname)) {
      generationRequests++;
    }
  });
  await staff.route('**/api/results?**', async route => {
    if (surveyUnavailable) return route.fulfill({ status: 404, json: { detail: '対象の調査が見つかりません' } });
    if (failNextPoll) {
      failNextPoll = false;
      return route.fulfill({ status: 503, json: { detail: '架空・一時的な通信失敗' } });
    }
    const gate = nextPollGate;
    nextPollGate = undefined;
    if (gate) await gate;
    const response = await route.fetch();
    const data: VoiceResults = await response.json();
    if (!initialResult) initialResult = data;
    if (showPendingOnce && (data.counts.processing_pending || data.counts.voices)) {
      showPendingOnce = false;
      // The fake provider can complete between polls; expose one queued snapshot to test that intermediate UI.
      return route.fulfill({ response, json: {
        ...initialResult,
        state: 'partial',
        counts: { ...initialResult.counts, processing_pending: 1 },
      } });
    }
    return route.fulfill({ response });
  });

  const conditions = { survey_id: surveyId, period: '7', section: 'concern', q: 'ペットボトル' };
  await staff.goto('/admin/results?' + new URLSearchParams(conditions));
  await expect(staff.getByText('条件に合う意見はありません。', { exact: true })).toBeVisible();
  expect(initialResult?.counts.included).toBe(0);

  const visitorContext = await browser.newContext({ baseURL });
  try {
    const visitor = await visitorContext.newPage();
    await visitor.goto('/visit/' + surveyId);
    await sendVisitorVoice(visitor, text);
    showPendingOnce = true;
    await closeVisitorConversation(visitor);
    await staff.bringToFront();

    await expect(staff.getByRole('status').filter({ hasText: '1会話を整理中。' })).toBeVisible();
    const cleaning = staff.getByRole('region', { name: '話題', exact: true }).getByRole('button', { name: '清掃', exact: true });
    await expect(cleaning).toBeVisible();
    await expect(staff.getByRole('status').filter({ hasText: '新着の意見が1件届きました。' })).toBeVisible();
    await expect(staff.getByRole('status').filter({ hasText: '整理中' })).toHaveCount(0);
    await expect(staff.getByRole('searchbox', { name: '意見を検索' })).toHaveValue(conditions.q);
    for (const [key, value] of Object.entries(conditions)) {
      expect(new URL(staff.url()).searchParams.get(key), key).toBe(value);
    }

    failNextPoll = true;
    const failure = staff.getByRole('alert').filter({ hasText: '意見の更新に失敗しました。' });
    await expect(failure).toBeVisible();
    await expect(cleaning).toBeVisible();
    await expect(failure).toHaveCount(0, { timeout: 15000 });

    failNextPoll = true;
    await expect(failure).toBeVisible();
    let releasePoll!: () => void;
    nextPollGate = new Promise<void>(resolve => { releasePoll = resolve; });
    try {
      await failure.getByRole('button', { name: '再試行', exact: true }).click();
      await expect(staff.getByRole('status').filter({ hasText: '意見を再取得中…' })).toBeVisible();
      await expect(cleaning).toBeVisible();
    } finally {
      releasePoll();
    }
    await expect(staff.getByText('意見を再取得中…', { exact: true })).toHaveCount(0);
    await expect(staff.getByRole('alert')).toHaveCount(0);

    await cleaning.click();
    const single = staff.getByRole('region', { name: '個別の意見' });
    await expect(single.getByRole('heading')).toContainText('ペットボトル');
    const original = single.getByRole('button', { name: '来訪者の発言', exact: true });
    await original.click();
    const source = staff.getByRole('dialog', { name: '来訪者の発言', exact: true });
    await expect(source.locator('mark')).toContainText('ペットボトルが3本くらい');
    await staff.keyboard.press('Escape');
    await expect(original).toBeFocused();

    surveyUnavailable = true;
    await single.getByRole('button', { name: '一覧へ戻る', exact: true }).click();
    await expect(staff.getByRole('alert')).toContainText('この調査の意見を表示できません。');
    await expect(cleaning).toHaveCount(0);
    expect(documentRequests).toBe(1);
    expect(generationRequests).toBe(0);
  } finally {
    await visitorContext.close();
  }
});
test('原文と編集中の訂正を保ち、戻ると新着を確認できる。同じ会話の終了は一度だけ集計する', async ({ page: staff, browser, baseURL, request }) => {
  const { surveyId, text } = await createSurvey(request);
  const initial = await request.post('/api/conversations', { data: { survey_id: surveyId } });
  expect(initial.ok()).toBeTruthy();
  const { id: initialId } = await initial.json();
  expect((await request.post('/api/conversations/' + initialId + '/messages', { data: { text } })).ok()).toBeTruthy();
  expect((await request.post('/api/conversations/' + initialId + '/finish')).ok()).toBeTruthy();

  let resultReads = 0;
  staff.on('request', req => {
    if (req.method() === 'GET' && new URL(req.url()).pathname === '/api/results') resultReads++;
  });
  await staff.clock.install();
  const filters = { survey_id: surveyId, period: '7', section: 'concern', q: 'ペットボトル' };
  await staff.goto('/admin/results?' + new URLSearchParams(filters));
  const cleaning = staff.getByRole('region', { name: '話題', exact: true }).getByRole('button', { name: '清掃', exact: true });
  await cleaning.click();
  const topic = staff.getByRole('region', { name: '話題の詳細', exact: true });
  const voices = topic.getByRole('listitem').getByRole('button');
  const single = staff.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('heading')).toContainText('ペットボトル');
  await expect(topic).toHaveCount(0);
  const initialVoiceId = new URL(staff.url()).searchParams.get('voice');
  expect(initialVoiceId).toBeTruthy();
  const initialVoice = topic.locator('[id="opinion-voice-' + initialVoiceId + '"]');
  await single.getByRole('button', { name: '来訪者の発言', exact: true }).click();
  const source = staff.getByRole('dialog', { name: '来訪者の発言', exact: true });
  const quote = source.locator('mark');
  await expect(quote).toContainText('ペットボトルが3本くらい');
  const openTopicUrl = staff.url();
  const beforeNewVoice = resultReads;

  const visitorContext = await browser.newContext({ baseURL });
  try {
    const visitor = await visitorContext.newPage();
    await visitor.goto('/visit/' + surveyId);
    await sendVisitorVoice(visitor, text);
    const second = await closeVisitorConversation(visitor);
    await expect.poll(async () =>
      (await (await request.get('/api/conversations/' + second.id)).json()).status,
    ).toBe('completed');

    await staff.bringToFront();
    await staff.clock.runFor(3500);
    await expect(quote).toContainText('ペットボトルが3本くらい');
    await expect(single).toBeVisible();
    await expect(staff).toHaveURL(openTopicUrl);
    expect(resultReads).toBe(beforeNewVoice);
    await staff.keyboard.press('Escape');
    await expect(single.getByRole('button', { name: '来訪者の発言', exact: true })).toBeFocused();
    await single.getByRole('button', { name: '一覧へ戻る' }).click();

    await expect(cleaning).toBeFocused();
    await expect(staff.getByRole('status').filter({ hasText: '新着の意見が1件届きました。' })).toBeVisible();
    await cleaning.click();
    await expect(voices).toHaveCount(2);
    await initialVoice.click();
    await single.getByRole('button', { name: 'その他の操作', exact: true }).click();
    await single.getByRole('link', { name: '意見を修正', exact: true }).click();
    const editor = staff.getByRole('region', { name: '意見の詳細' });
    const summary = editor.getByRole('textbox', { name: '意見のまとめ', exact: true });
    const draft = '展望台のベンチでペットボトルを約3本見かけたとの申告';
    await summary.fill(draft);
    await expect(editor.locator('mark')).toHaveCount(0);
    await editor.getByRole('button', { name: '来訪者の発言', exact: true }).click();
    await expect(editor.locator('mark')).toContainText('ペットボトルが3本くらい');
    const editingUrl = staff.url();

    await visitor.getByRole('button', { name: '次の方へ', exact: true }).click();
    await sendVisitorVoice(visitor, text);
    const third = await closeVisitorConversation(visitor);
    const duplicate = await visitorContext.request.post('/api/conversations/' + third.id + '/close');
    expect(duplicate.status()).toBe(202);
    expect(await duplicate.json()).toMatchObject({ id: third.id, processing_job_id: third.processing_job_id });
    await expect.poll(async () =>
      (await (await request.get('/api/conversations/' + third.id)).json()).status,
    ).toBe('completed');

    await staff.bringToFront();
    await staff.clock.runFor(3500);
    await expect(staff).toHaveURL(editingUrl);
    await expect(summary).toHaveValue(draft);
    await expect(editor.locator('mark')).toContainText('ペットボトルが3本くらい');
    const discard = staff.waitForEvent('dialog').then(dialog => dialog.dismiss());
    await Promise.all([discard, staff.getByRole('link', { name: '意見へ戻る', exact: true }).click()]);
    await expect(summary).toHaveValue(draft);
    await editor.getByRole('button', { name: '保存', exact: true }).click();
    await expect(summary).toHaveCount(0);
    await staff.getByRole('link', { name: '意見へ戻る', exact: true }).click();

    await expect(single).toContainText(draft);
    await single.getByRole('button', { name: '一覧へ戻る' }).click();
    await expect(voices).toHaveCount(3);
    await expect(initialVoice).toContainText(draft);
    for (const [key, value] of Object.entries(filters)) {
      expect(new URL(staff.url()).searchParams.get(key), key).toBe(value);
    }
    const jobs = await (await request.get('/api/jobs?survey_id=' + surveyId)).json();
    const extractionJobs = jobs.filter((job: { task: string; conversation_id: string }) =>
      job.task === 'extraction' && job.conversation_id === third.id);
    expect(extractionJobs).toHaveLength(1);
  } finally {
    await visitorContext.close();
  }
});
