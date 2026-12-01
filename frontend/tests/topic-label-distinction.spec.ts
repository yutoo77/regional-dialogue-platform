import { expect, test, type APIRequestContext, type Page } from '@playwright/test';
import type { ResultTopic } from '../src/admin/ResultsPage';
import type { SemanticTheme } from '../src/admin/SemanticThemes';
import { topicDisplayTitles, type OpinionTopic, type OpinionVoice } from '../src/admin/opinionTopics';

test('目印となる名詞を使い、発言の途中や質問の前置きを話題名にしない', () => {
  const entry = (id: string, title: string, summary: string, section: OpinionVoice['section'], kind: string): OpinionTopic => ({
    id, title, category: title, aliases: [],
    voices: [{ id, section, kind, summary, evidence: [{ message_id: id, quote: summary }] }],
  });
  const labels = topicDisplayTitles([
    entry('model', '展示体験', '星座模型を自分で動かせて面白かった。', 'positive', 'appreciation'),
    entry('description', '展示体験', '展示室の中の解説は読みやすかった。', 'positive', 'appreciation'),
    entry('question', '案内', 'ひとりですが、そこは何時まで使えますか？', 'inquiry', 'inquiry'),
    entry('sign', '案内', '案内板をもう一枚増やしてほしいです。', 'concern', 'request'),
    {
      ...entry('calm', '展示体験', '', 'positive', 'appreciation'),
      voices: [{ id: 'calm', section: 'positive', summary: '窓で星の模型を眺めていると、雨音を聞くときのようにだんだん落ち着く感じがした。',
        evidence: [{ message_id: 'rain', quote: '屋根を打つ音がだんだん落ち着いてきて。' },
          { message_id: 'display', quote: '窓で星の模型を眺めるのもそんな感じでした。' }] }],
    },
  ]);
  expect(labels.get('model')).toBe('展示体験（星座模型）');
  expect(labels.get('question')).toBe('案内（質問）');
  expect(labels.get('sign')).toBe('案内（案内板）');
  expect(labels.get('calm')).toBe('展示体験（好評）');
});

function topic(id: string, category: string, kind: string, quote?: string): ResultTopic {
  const location = '入口付近';
  const evidence = quote ? [{ message_id: 'message-' + id, quote }] : [];
  const candidateId = 'voice-' + id;
  const conversationId = 'conv-' + id;
  return {
    id, label: category, category, location,
    sentiment: kind === 'problem' ? 'negative' : 'neutral',
    section: 'concern', opinions: 1, conversations: 1,
    candidate_ids: [candidateId],
    representative_quotes: evidence.map(source => ({
      ...source, candidate_id: candidateId, conversation_id: conversationId, revision: 1,
    })),
    observations: [{
      id: candidateId, kind, location, conversation_id: conversationId,
      summary: '入口付近で設備についての発言があった', evidence,
    }],
  };
}

async function seed(page: Page, request: APIRequestContext, topics: ResultTopic[], themes: SemanticTheme[] = []) {
  const response = await request.post('/api/projects/start', { data: {
    title: '架空・似た名前の話題を探す', purpose: '案内と施設運営の体験を伺う',
  } });
  expect(response.ok()).toBeTruthy();
  const survey = await response.json();
  await page.route('**/api/results?*', async route => {
    const response = await route.fetch();
    const baseline = await response.json();
    await route.fulfill({ response, json: {
      ...baseline, topics, themes, counts: { ...baseline.counts, included: topics.length },
    } });
  });
  await page.route(/\/api\/conversations\/conv-[^/]+$/, async route => {
    const id = new URL(route.request().url()).pathname.split('/').at(-1);
    const voice = topics.flatMap(item => item.observations ?? []).find(item => item.conversation_id === id);
    if (!voice) return route.continue();
    await route.fulfill({ json: {
      id, survey_id: survey.id,
      candidates: [{ id: voice.id, status: 'unreviewed', aggregation_status: 'included', evidence: voice.evidence }],
      messages: voice.evidence.map(({ message_id, quote }) => ({
        id: message_id, role: 'user', text: quote, created_at: '2026-11-18T02:05:00Z',
      })),
    } });
  });
  await page.goto('/admin/results?survey_id=' + survey.id);
}

const viewports = [
  { width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 390, height: 844 },
];

test('分類名が同じか似ていて場所も同じ場合に引用で区別し、検索・絞り込みから原文を開いて戻れる', async ({ page, request }) => {
  const category = '音声案内 B';
  const volume = '音量が小さかったです。';
  const captions = '字幕もあると助かります。';
  const interruption = '途中で音が途切れました。';
  const topics = [
    topic('volume', category, 'problem', volume),
    topic('captions', '音声案内 Ｂ', 'request', captions),
    topic('interruption', category, 'problem', interruption),
  ];
  let writeRequests = 0;
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/api/')) writeRequests += 1;
  });
  await seed(page, request, topics);

  const grid = page.getByRole('region', { name: '話題', exact: true });
  const captionCard = grid.getByRole('button', { name: /字幕/ });
  const volumeCard = grid.getByRole('button', { name: /音量/ });
  const interruptionCard = grid.getByRole('button', { name: /途切れ/ });
  for (const viewport of viewports) {
    await page.setViewportSize(viewport);
    await expect(volumeCard).toBeVisible();
    await expect(captionCard).toBeVisible();
    await expect(interruptionCard).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
    if (viewport.width === 390) {
      const columns = await grid.locator('.opinion-topic-grid').evaluate(element => getComputedStyle(element).gridTemplateColumns.split(' ').length);
      expect(columns).toBe(2);
    }
  }
  const cardTitles = await grid.locator('.opinion-topic-title').allTextContents();
  expect(new Set(cardTitles).size).toBe(3);
  expect(cardTitles.every(title => !/（\d+）$/.test(title))).toBeTruthy();

  const savedTitle = await captionCard.innerText();
  await page.getByRole('button', { name: '絞り込み', exact: true }).click();
  const concern = page.getByRole('button', { name: '困りごと・要望', exact: true });
  await concern.click();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: '検索', exact: true }).click();
  const search = page.getByRole('searchbox', { name: '意見を検索' });
  await search.fill('字幕');
  await expect(grid.getByRole('button')).toHaveCount(1);
  await expect(captionCard).toHaveAccessibleName(savedTitle);
  await captionCard.click();

  const single = page.getByRole('region', { name: '個別の意見', exact: true });
  await expect(single.getByRole('heading', { name: topics[1].observations![0].summary, exact: true })).toBeFocused();
  expect(new URL(page.url()).searchParams.get('topic')).toBe('captions');
  expect(new URL(page.url()).searchParams.get('voice')).toBe('voice-captions');
  await single.getByRole('button', { name: '来訪者の発言', exact: true }).click();
  const source = page.getByRole('dialog', { name: '来訪者の発言', exact: true });
  await expect(source.locator('mark')).toHaveText(captions);
  await page.keyboard.press('Escape');
  await single.getByRole('button', { name: '一覧へ戻る', exact: true }).click();

  await expect(captionCard).toBeFocused();
  await expect(search).toHaveValue('字幕');
  expect(new URL(page.url()).searchParams.get('section')).toBe('concern');
  expect(new URL(page.url()).searchParams.has('topic')).toBeFalsy();
  expect(writeRequests).toBe(0);
});

test('職員による話題名を保ち、根拠の足りない同名だけ番号で分ける', async ({ page, request }) => {
  const category = '入館案内';
  const naming = topic('staff-named', category, 'problem', '受付票の場所が分かりませんでした。');
  const automated = topic('automated', category, 'problem', '整理券の順番が分かりませんでした。');
  const first = topic('first-unknown', '館内設備', 'problem');
  const second = topic('second-unknown', '館内設備', 'problem');
  first.observations![0].summary = '原文にない場所の想定A';
  second.observations![0].summary = '原文にない場所の想定B';
  const manual: SemanticTheme = {
    id: 'staff-topic', label: category, method: 'human_adjustment', reason: '職員設定',
    revision: 2, member_ids: naming.candidate_ids, observations: naming.observations!,
    conversations: 1, manual_adjustment: true,
  };
  const sharedTitle = '館内移動';
  const staffWithoutQuote = { ...topic('staff-without-quote', sharedTitle, 'context'), section: 'other' as const };
  const automaticWithoutQuote = { ...topic('automated-without-quote', sharedTitle, 'context'), section: 'other' as const };
  const savedManual: SemanticTheme = {
    ...manual, id: 'staff-without-quote-theme', label: sharedTitle,
    member_ids: staffWithoutQuote.candidate_ids, observations: staffWithoutQuote.observations!,
  };
  await seed(page, request, [naming, automated, first, second, staffWithoutQuote, automaticWithoutQuote], [manual, savedManual]);

  const grid = page.getByRole('region', { name: '話題', exact: true });
  await expect(grid.getByRole('button', { name: category, exact: true })).toBeVisible();
  await expect(grid.getByRole('button', { name: /整理券/ })).toBeVisible();
  await expect(grid.getByRole('button', { name: sharedTitle, exact: true })).toBeVisible();
  await expect(grid.getByRole('button', { name: /^館内移動（\d+）$/ })).toBeVisible();
  await expect(grid).not.toContainText('原文にない');
  const unresolved = grid.getByRole('button', { name: /^館内設備/ });
  await expect(unresolved).toHaveCount(2);
  const labels = await unresolved.locator('.opinion-topic-title').allTextContents();
  expect(new Set(labels).size).toBe(2);
  expect(labels.every(label => /（\d+）$/.test(label))).toBeTruthy();
  await unresolved.first().click();
  await expect(page.getByRole('region', { name: '個別の意見' }).getByRole('heading')).toContainText('原文にない場所の想定');
});
