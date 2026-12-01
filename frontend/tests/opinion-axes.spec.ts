import { expect, test, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import type { Candidate, Conversation, Fixture } from '../src/api';

const button = (scope: Page | Locator, name: string | RegExp) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const ratingButton = (page: Page, name: string, count: number) => button(page, new RegExp(name + '\\s*' + count + '\\s*件$'));

async function seed(request: APIRequestContext) {
  const project = await request.post('/api/projects/start', { data: {
    title: '架空・展示館の評価と話題', purpose: '展示体験と案内の分かりやすさを聞く',
  } });
  expect(project.ok()).toBeTruthy();
  const survey = await project.json();
  const fixtures: Fixture[] = await (await request.get('/api/demo/fixtures')).json();
  const stay = fixtures.find(item => item.id === 'museum_mixed_visit')!;
  const conversation = await (await request.post('/api/conversations', { data: { survey_id: survey.id } })).json();
  for (const text of stay.messages) {
    expect((await request.post('/api/conversations/' + conversation.id + '/messages', { data: { text } })).ok()).toBeTruthy();
  }
  expect((await request.post('/api/conversations/' + conversation.id + '/finish')).ok()).toBeTruthy();
  const candidates: Candidate[] = await (await request.get('/api/candidates?survey_id=' + survey.id)).json();
  const good = candidates.find(item => item.summary.includes('星座模型'))!;
  const bad = candidates.find(item => item.summary.includes('エレベーター'))!;
  expect(good.conversation_id).toBe(bad.conversation_id);
  expect(good.id).not.toBe(bad.id);
  return { surveyId: survey.id as string, good, bad };
}

test('評価と話題から同じ意見を開き、戻る・進むでそれぞれの閲覧条件と選択を復元する', async ({ page, request }) => {
  const { surveyId, good, bad } = await seed(request);
  // Cross midnight in Japan while staying on the same UTC day.
  const sourceDays = ['2026-11-20T14:59:00Z', '2026-11-20T15:01:00Z'];
  await page.route('**/api/conversations/' + good.conversation_id, async route => {
    const response = await route.fetch();
    const conversation: Conversation = await response.json();
    let visitorIndex = 0;
    const messages = conversation.messages.map(message => message.role === 'user'
      ? { ...message, created_at: sourceDays[visitorIndex++] }
      : message);
    await route.fulfill({ response, json: { ...conversation, messages } });
  });
  const url = '/admin/results?' + new URLSearchParams({ survey_id: surveyId, period: '7' });
  await page.goto(url);
  const list = page.getByRole('region', { name: '評価別の意見' });
  const single = page.getByRole('region', { name: '個別の意見' });
  for (const [label, included, excluded, expectedDays] of [
    ['良かった点', good, bad, ['2026/11/20']],
    ['悪かった点', bad, good, ['2026/11/20', '2026/11/21']],
  ] as const) {
    const entry = ratingButton(page, label, 1);
    await entry.focus();
    await page.keyboard.press('Enter');
    await expect(single.getByRole('heading')).toHaveText(included.summary);
    await expect(single).not.toContainText(excluded.summary);
    await expect(list).toHaveCount(0);
    const ratedUrl = new URL(page.url());
    expect(ratedUrl.searchParams.get('voice')).toBe(included.id);
    expect(ratedUrl.searchParams.get('rating')).toBe(label === '良かった点' ? 'positive' : 'concern');
    await expect(single).toContainText(included.summary);
    await expect(single.locator('time')).toHaveCount(0);
    await button(single, '来訪者の発言').click();
    const source = page.getByRole('dialog', { name: '来訪者の発言' });
    await expect(source.locator('mark').first()).toContainText(included.evidence[0].quote);
    await expect(source.locator('time')).toHaveText(expectedDays);
    if (included === good) {
      const laterWords = bad.evidence.at(-1)!.quote;
      await expect(source).not.toContainText(laterWords);
      await button(source, '会話の全文').click();
      const transcript = page.getByRole('dialog', { name: '会話の全文' });
      await expect(transcript).toContainText(laterWords);
      await expect(transcript.locator('mark')).toHaveText(good.evidence[0].quote);
    }
    await page.keyboard.press('Escape');
    await page.goBack();
    await expect(entry).toBeFocused();
    await expect(button(page, '直近7日')).toHaveAttribute('aria-pressed', 'true');
    await page.goForward();
    await expect(single.getByRole('heading')).toHaveText(included.summary);
    await expect(button(single, '一覧へ戻る')).toHaveText('意見一覧');
    await button(single, '一覧へ戻る').click();
    await expect(entry).toBeFocused();
  }

  await button(page, '検索').click();
  await page.getByRole('searchbox', { name: '意見を検索' }).fill('エレベーター');
  await expect(ratingButton(page, '良かった点', 0)).toBeVisible();
  await expect(ratingButton(page, '悪かった点', 1)).toBeVisible();
  const topic = page.getByRole('region', { name: '話題', exact: true }).getByRole('button').first();
  await topic.click();
  const topicList = page.getByRole('region', { name: '話題の詳細' });
  await expect(single.getByRole('heading')).toHaveText(bad.summary);
  await expect(topicList).toHaveCount(0);
  const topicUrl = new URL(page.url());
  expect(topicUrl.searchParams.get('voice')).toBe(bad.id);
  expect(topicUrl.searchParams.get('topic')).toBeTruthy();
  expect(topicUrl.searchParams.get('q')).toBe('エレベーター');
  expect(topicUrl.searchParams.get('period')).toBe('7');
  await page.reload();
  await expect(single).toContainText(bad.summary);
  await button(single, '一覧へ戻る').click();
  await expect(topic).toBeFocused();
  await expect(page.getByRole('searchbox')).toHaveValue('エレベーター');
  await expect(button(page, '直近7日')).toHaveAttribute('aria-pressed', 'true');
  const noGood = ratingButton(page, '良かった点', 0);
  await noGood.click();
  await expect(list).toContainText('条件に合う意見はありません。');
  await expect(list.getByRole('listitem')).toHaveCount(0);
  await expect(single).toHaveCount(0);
  await button(list, '一覧へ戻る').click();
  await expect(noGood).toBeFocused();

  await page.goto('/admin/conversations?' + new URLSearchParams({ survey_id: surveyId, conversation_id: good.conversation_id }));
  await expect(page.getByRole('heading', { name: '整理した意見' })).toBeVisible();
  const impressions = page.locator('.related-candidate');
  await expect(impressions).toHaveCount(2);
  await expect(impressions.first()).not.toContainText(/未確認|確認済み/);
  await expect(impressions.last()).not.toContainText(/未確認|確認済み/);
  await button(page.locator('.review-conversation-content'), good.summary).click();
  await expect(page.getByRole('heading', { name: '意見の詳細' })).toBeVisible();
});

test('保存していた従来の一覧URLは1件でも開け、個別画面から元の一覧に戻れる', async ({ page, request }) => {
  const { surveyId, good } = await seed(request);
  const query = new URLSearchParams({ survey_id: surveyId, rating: 'positive', period: '30' });
  await page.goto('/admin/results?' + query);
  const list = page.getByRole('region', { name: '評価別の意見' });
  const row = button(list, good.summary);
  await expect(list.getByRole('listitem')).toHaveCount(1);
  await row.click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('heading')).toHaveText(good.summary);
  expect(new URL(page.url()).searchParams.get('voice')).toBe(good.id);

  // A bookmarked individual opinion has no history from a visit to its list.
  query.set('voice', good.id);
  await page.goto('about:blank');
  await page.goto('/admin/results?' + query);
  await expect(single.getByRole('heading')).toHaveText(good.summary);
  await button(single, '一覧へ戻る').click();
  await expect(row).toBeFocused();
  await expect(list.getByRole('listitem')).toHaveCount(1);
  expect(new URL(page.url()).searchParams.get('period')).toBe('30');
});

test('評価を訂正して保存すると元の意見と引用を保ち、各評価の件数と一覧が更新される', async ({ page, request }) => {
  const { surveyId, good } = await seed(request);
  await page.goto('/admin/results?survey_id=' + surveyId);
  const list = page.getByRole('region', { name: '評価別の意見' });
  await ratingButton(page, '良かった点', 1).click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await button(single, 'その他の操作').click();
  await single.getByRole('link', { name: '意見を修正' }).click();
  const editor = page.getByRole('region', { name: '意見の詳細' });
  await editor.getByText('分類・確認状態', { exact: true }).click();
  await editor.locator('summary').filter({ hasText: /^発言の種類$/ }).click();
  await editor.getByRole('combobox', { name: '発言の種類', exact: true }).selectOption('problem');
  await editor.getByText('対象項目・値・評価', { exact: true }).click();
  await editor.getByRole('combobox', { name: '評価', exact: true }).selectOption('negative');
  const saved = page.waitForResponse(r => r.request().method() === 'PATCH' && r.url().endsWith('/api/candidates/' + good.id));
  await button(editor, '保存').click();
  const response = await saved;
  expect(response.ok()).toBeTruthy();
  const corrected: Candidate = await response.json();
  expect(corrected.id).toBe(good.id);
  expect(corrected.evidence).toEqual(good.evidence);
  expect(corrected.ai_proposal).toEqual(good.ai_proposal);
  expect(corrected.revision).toBe(good.revision + 1);
  await expect(editor.getByRole('button', { name: '修正する', exact: true })).toBeFocused();
  await page.getByRole('link', { name: '意見へ戻る' }).click();
  await expect(single).toContainText(good.summary);
  await button(single, '一覧へ戻る').click();
  await expect(ratingButton(page, '良かった点', 0)).toBeFocused();
  await expect(list).toHaveCount(0);
  await ratingButton(page, '悪かった点', 2).click();
  await expect(list.getByRole('listitem')).toHaveCount(2);
  await expect(button(list, good.summary)).toBeVisible();
});

test('多数の意見を追加表示して選択しても、個別画面から元の行へ戻れる', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・図書展示', purpose: '多数の意見を整理する',
  } });
  expect(created.ok()).toBeTruthy();
  const { id } = await created.json();
  const observations = Array.from({ length: 37 }, (_, index) => ({
    id: 'voice-' + index, conversation_id: 'visit-' + index, category: '展示体験',
    kind: 'appreciation', sentiment: 'positive', summary: '展示で興味を持った本 ' + (index + 1), evidence: [],
  }));
  const allIds = observations.map(voice => voice.id);
  await page.route('**/api/results?*', async route => {
    const response = await route.fetch();
    const baseline = await response.json();
    await route.fulfill({ response, json: { ...baseline, topics: [{
      id: 'books', category: '展示体験', label: '展示体験', sentiment: 'positive', section: 'positive',
      opinions: observations.length, conversations: observations.length, candidate_ids: allIds,
      observations, representative_quotes: [],
    }], counts: { ...baseline.counts, included: observations.length }, } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/results?survey_id=' + id);
  await expect(ratingButton(page, '悪かった点', 0)).toBeVisible();
  await ratingButton(page, '良かった点', observations.length).click();
  const list = page.getByRole('region', { name: '評価別の意見' });
  const more = button(list, '続きの意見を表示');
  for (const count of [12, 24, 36]) {
    await expect(list.getByRole('listitem')).toHaveCount(count);
    await more.click();
  }
  await expect(list.getByRole('listitem')).toHaveCount(observations.length);
  const last = list.getByRole('listitem').last().getByRole('button');
  await last.click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single).toContainText(observations.at(-1)!.summary);
  await button(single, '一覧へ戻る').click();
  await expect(last).toBeFocused();
  await expect(last).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('一つの話題に好評と困りごとがあり別の話題と重複しても、両軸から同じ意見IDを開ける', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・展示体験と模型', purpose: '同じ展示の異なる体験を確かめる',
  } });
  expect(created.ok()).toBeTruthy();
  const { id } = await created.json();
  const positive = { id: 'moving-model', kind: 'appreciation', sentiment: 'positive', summary: '星座模型を動かせて楽しかった' };
  const negative = { id: 'small-letters', kind: 'problem', sentiment: 'negative', summary: '展示の説明の文字が小さかった' };
  const topics = [positive, negative].map(voice => {
    const evidence = { candidate_id: voice.id, conversation_id: 'same-visit', message_id: 'm-' + voice.id,
      quote: voice.summary, revision: 1 };
    return {
      id: 'bucket-' + voice.id, label: '展示体験', category: '展示体験', location: null, sentiment: voice.sentiment,
      section: voice === positive ? 'positive' : 'concern', opinions: 1, conversations: 1,
      candidate_ids: [voice.id], representative_quotes: [evidence],
      observations: [{ ...voice, category: '展示体験', conversation_id: evidence.conversation_id, evidence: [evidence] }],
    };
  });
  const theme = (key: string, label: string, members: string[]) => ({
    id: key, label, method: 'human_adjustment', reason: '', manual_adjustment: true, relatedness: 'related',
    revision: 1, member_ids: members, conversations: 1, observations: [],
  });
  await page.route('**/api/results?*', async route => {
    const response = await route.fetch();
    const baseline = await response.json();
    await route.fulfill({ response, json: { ...baseline, topics, themes: [
      theme('exhibits', '展示体験', [positive.id, negative.id]), theme('model', '星座模型', [positive.id]),
    ], counts: { ...baseline.counts, conversations: 1, included: 2, opinions: 2 } } });
  });
  await page.goto('/admin/results?survey_id=' + id);
  const topicEntries = page.getByRole('region', { name: '話題', exact: true });
  const list = page.getByRole('region', { name: '話題の詳細' });
  const detail = page.getByRole('region', { name: '個別の意見' });
  for (const [label, voice] of [['良かった点', positive], ['悪かった点', negative]] as const) {
    await ratingButton(page, label, 1).click();
    await expect(detail.getByRole('heading')).toHaveText(voice.summary);
    const ratingId = new URL(page.url()).searchParams.get('voice');
    expect(ratingId).toBe(voice.id);
    await button(detail, '一覧へ戻る').click();
    await expect(ratingButton(page, label, 1)).toBeFocused();
    const exhibits = button(topicEntries, '展示体験');
    await exhibits.click();
    await expect(list.getByRole('listitem')).toHaveCount(2);
    const row = button(list, voice.summary);
    await row.click();
    await expect(detail.getByRole('heading')).toHaveText(voice.summary);
    expect(new URL(page.url()).searchParams.get('voice')).toBe(ratingId);
    await page.goBack();
    await expect(row).toBeFocused();
    await page.goForward();
    await expect(detail.getByRole('heading')).toHaveText(voice.summary);
    await button(detail, '一覧へ戻る').click();
    await expect(row).toBeFocused();
    await button(list, '一覧へ戻る').click();
    await expect(exhibits).toBeFocused();
  }
  const model = button(topicEntries, '星座模型');
  await model.click();
  await expect(detail.getByRole('heading')).toHaveText(positive.summary);
  expect(new URL(page.url()).searchParams.get('voice')).toBe(positive.id);
  await expect(list).toHaveCount(0);
  await button(detail, '一覧へ戻る').click();
  await expect(model).toBeFocused();
});
