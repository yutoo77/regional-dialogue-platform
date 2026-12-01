import { test, expect, type Locator, type Page } from '@playwright/test';

const button = (scope: Page | Locator, name: string) => scope.getByRole('button', { name, exact: true });

test('意見を絞り、選んだ声の原文を必要なときだけ開き、一覧の条件へ戻れる', async ({ page, request }) => {
  const project = await request.post('/api/projects/start', { data: {
    title: '架空・意見の操作確認', purpose: '展望台での体験を確認する',
  } });
  expect(project.ok()).toBeTruthy();
  const survey = await project.json();
  const fixtures = await (await request.get('/api/demo/fixtures')).json();
  const fixture = fixtures.find((item: { id: string }) => item.id === 'event_attributes');
  const conversation = await (await request.post('/api/conversations', { data: { survey_id: survey.id } })).json();
  for (const text of fixture.messages) {
    expect((await request.post('/api/conversations/' + conversation.id + '/messages', { data: { text } })).ok()).toBeTruthy();
  }
  expect((await request.post('/api/conversations/' + conversation.id + '/finish')).ok()).toBeTruthy();

  let sourceRequests = 0;
  let generationRequests = 0;
  page.on('request', request => {
    if (request.method() === 'GET' && request.url().includes('/api/conversations/')) sourceRequests += 1;
    if (request.method() === 'POST' && request.url().includes('/api/results/generate')) generationRequests += 1;
  });
  await page.goto('/admin/results?survey_id=' + survey.id);
  await expect(page.getByRole('heading', { name: '意見', exact: true })).toBeVisible();
  const grid = page.getByRole('region', { name: '話題', exact: true });
  const cleaning = button(grid, '清掃');
  await expect(cleaning).toBeVisible();
  await expect(cleaning).toHaveText('清掃');
  await expect(grid.getByRole('button', { name: /景色|景観/ })).toBeVisible();
  const filters = button(page, '絞り込み');
  const concern = button(page, '困りごと・要望');
  await expect(concern).toHaveCount(0);
  await filters.focus();
  await page.keyboard.press('Enter');
  await expect(concern).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(concern).toHaveCount(0);
  await expect(filters).toBeFocused();
  await filters.click();
  await concern.click();
  await expect(grid.getByRole('button', { name: /景色|景観/ })).toHaveCount(0);
  await page.getByRole('button', { name: '検索', exact: true }).click();
  const search = page.getByRole('searchbox', { name: '意見を検索' });
  await expect(search).toBeFocused();
  await search.fill('ペットボトル');
  await button(page, '直近7日').click();
  await cleaning.click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('heading', { name: /ペットボトルが3本くらい/ })).toBeFocused();
  await expect(page.getByRole('region', { name: '話題の詳細' })).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: '来訪者の発言' })).toHaveCount(0);
  expect(sourceRequests).toBe(0);

  const opener = single.getByRole('button', { name: '来訪者の発言', exact: true });
  await expect(opener).toHaveText('');
  await opener.hover();
  await expect(page.locator('.staff-tool-hint')).toHaveText('来訪者の発言');
  await page.keyboard.press('Escape');
  await expect(page.locator('.staff-tool-hint')).toHaveCount(0);
  await opener.click();
  const source = page.getByRole('dialog', { name: '来訪者の発言' });
  await expect(source).toBeVisible();
  await expect(source.getByRole('heading', { name: '来訪者の発言' })).toBeFocused();
  await expect(source.locator('mark')).toContainText('ペットボトルが3本くらい');
  expect(sourceRequests).toBe(1);
  await source.getByRole('button', { name: '会話の全文', exact: true }).click();
  await page.getByRole('dialog', { name: '会話の全文', exact: true })
    .getByRole('button', { name: '引用に戻る', exact: true }).click();
  await expect(source.locator('mark')).toContainText('ペットボトルが3本くらい');
  await page.keyboard.press('Escape');
  await expect(source).toHaveCount(0);
  await expect(opener).toBeFocused();
  const menu = button(single, 'その他の操作');
  await menu.click();
  const recordHref = await single.getByRole('link', { name: '意見の記録', exact: true }).getAttribute('href');
  expect(new URL(recordHref!, page.url()).searchParams.get('candidate_id')).toBeTruthy();
  await menu.click();

  await button(single, '一覧へ戻る').click();
  await expect(search).toHaveValue('ペットボトル');
  await expect(button(page, '直近7日')).toHaveAttribute('aria-pressed', 'true');
  await expect(cleaning).toBeFocused();
  if (!await concern.isVisible()) await filters.click();
  await expect(concern).toHaveAttribute('aria-pressed', 'true');
  await page.keyboard.press('Escape');
  await page.setViewportSize({ width: 390, height: 844 });
  await cleaning.click();
  await opener.click();
  await expect(source).toHaveAttribute('aria-modal', 'false');
  await expect(single.getByRole('heading')).toBeInViewport();
  await expect(source.locator('mark')).toBeVisible();
  await expect(source.locator('mark')).toBeInViewport();
  await page.keyboard.press('Tab');
  await expect(source.locator(':focus')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(source).toHaveCount(0);
  await expect(opener).toBeFocused();
  expect(generationRequests).toBe(0);
});

test('動的な話題を白い画面に同じ大きさで並べ、狭い幅でも続きに進める', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・話題の表示', purpose: '動的な話題を等しく表示する',
  } });
  expect(created.ok()).toBeTruthy();
  const survey = await created.json();
  const topics = Array.from({ length: 16 }, (_, index) => {
    const id = 'topic-' + index;
    const label = index === 6 ? '制作工程を見学する小学生と付き添いの方への案内表示の分かりやすさ' : '工房の体験 ' + String(index + 1);
    const summary = '工房の発言 ' + String(index + 1);
    return { id, label, category: label, location: null, sentiment: 'positive', opinions: 1, conversations: 1,
      candidate_ids: [id], representative_quotes: [],
      observations: [{ id, conversation_id: id, summary, evidence: [] }],
    };
  });
  await page.route('**/api/results?*', async route => {
    const response = await route.fetch();
    const results = await response.json();
    const exceptions = [
      { candidate_id: 'safety', summary: '手すりにゆるみがあった', reasons: [{ code: 'critical_report' }] },
      { candidate_id: 'location', summary: '場所を思い出せなかった', reasons: [{ code: 'location_missing' }] },
    ];
    await route.fulfill({ response, json: { ...results, topics, exceptions, counts: { ...results.counts, included: topics.length } } });
  });

  await page.goto('/admin/results?survey_id=' + survey.id);
  const desktopHeading = page.getByRole('heading', { name: '意見', exact: true });
  await expect(desktopHeading).toHaveCSS('font-size', '28px');
  const cards = page.getByRole('region', { name: '話題', exact: true }).locator('.opinion-topic');
  await expect(cards).toHaveCount(12);
  await page.getByText('安全に関わる申告', { exact: true }).click();
  await expect(page.getByRole('link', { name: '手すりにゆるみがあった' })).toBeVisible();
  await expect(page.getByRole('link', { name: '場所を思い出せなかった' })).toHaveCount(0);
  await button(page, 'さらに表示').click();
  await expect(cards).toHaveCount(16);
  await expect(cards.last()).toHaveAccessibleName('工房の体験 16');
  await expect(page.locator('.staff-shell')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  for (const viewport of [{ width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    const widths = await cards.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().width));
    expect(Math.max(...widths) - Math.min(...widths)).toBeLessThanOrEqual(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  }
  await cards.last().click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('heading', { name: '工房の発言 16', exact: true })).toBeVisible();
  await expect(single.getByRole('button', { name: '来訪者の発言' })).toHaveCount(0);
});


test('トップに要約を常設せず、傾向から保存元・期間・根拠・鮮度を確認する', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・概要の出典', purpose: '概要ラベルを検証する',
  } });
  expect(created.ok()).toBeTruthy();
  const survey = await created.json();
  const quote = { observation_id: 'voice-1', message_id: 'message-1', quote: '道順が分かりにくかったです。' };
  const claim = { id: 'overview-1', kind: 'overview', text: '進む方向の分かりにくさが報告されました。'.repeat(8),
    interpretation_type: 'direct', supporting_observation_ids: [quote.observation_id], supporting_evidence: [quote] };
  let insight: object = { state: 'current', origin: 'llm', overview_claim_id: claim.id, claims: [claim] };
  let generationRequests = 0;
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().includes('/api/results/generate')) generationRequests += 1;
  });
  await page.route('**/api/results?*', async route => {
    const response = await route.fetch();
    const results = await response.json();
    await route.fulfill({ response, json: { ...results, insight,
      counts: { ...results.counts, included: 1 },
      overview: { text: '対象期間に届いた保存済みの意見です。', counts: {}, highlights: [] },
    } });
  });
  await page.goto('/admin/results?survey_id=' + survey.id);
  const assertQuietTop = async () => {
    await expect(page.getByRole('button', { name: /良かった点/ })).toBeVisible();
    await expect(page.getByText('AI要約', { exact: true })).toHaveCount(0);
    await expect(page.getByText('概要', { exact: true })).toHaveCount(0);
    await expect(page.getByText(claim.text, { exact: true })).toHaveCount(0);
    await expect(button(page, '要約の根拠')).toHaveCount(0);
  };
  const openAnalysis = async () => {
    await button(page, '絞り込み').click();
    await page.getByRole('link', { name: '集計・整理の詳細' }).click();
  };
  await assertQuietTop();
  await openAnalysis();
  const saved = page.getByRole('region', { name: '根拠付きの要点' });
  await saved.getByText('保存した整理文', { exact: true }).click();
  await expect(saved.getByText('AIによる要約', { exact: true })).toBeVisible();
  for (const viewport of [{ width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await expect(saved.getByText(claim.text, { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  }
  await saved.getByText('この整理の根拠を見る', { exact: true }).click();
  await expect(saved.getByText(quote.quote, { exact: true })).toBeVisible();
  await page.goBack();
  await assertQuietTop();

  await button(page, '直近7日').click();
  await openAnalysis();
  await expect(button(page, '直近7日')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText(/指定期間の件数・分類・原文/)).toBeVisible();
  await expect(page.getByText(claim.text, { exact: true })).toHaveCount(0);
  await button(page, '全期間').click();

  insight = { state: 'current', origin: 'demo_fixture', overview_claim_id: claim.id, claims: [claim] };
  await page.reload();
  await saved.getByText('保存した整理文', { exact: true }).click();
  await expect(saved.getByText(/架空データの要約/)).toBeVisible();
  await expect(saved.getByText('AIによる要約', { exact: true })).toHaveCount(0);
  insight = { state: 'stale', origin: 'llm', overview_claim_id: claim.id, claims: [claim] };
  await page.reload();
  await expect(saved).toContainText('根拠の変更を反映する必要');
  await expect(saved.getByText(claim.text, { exact: true })).toHaveCount(0);
  await expect(page.getByRole('region', { name: '声の全体像' })).toContainText('対象期間に届いた保存済みの意見です。');
  expect(generationRequests).toBe(0);
});

test('引用で確かめられる見出しを選び、同名の声は別々に開ける', async ({ page, request }) => {
  const response = await request.post('/api/projects/start', { data: {
    title: '架空・文化施設の体験', purpose: '表示名の情報源を確認する',
  } });
  const survey = await response.json();
  function topic(id: string, category: string, location: string, quote: string, kind: string, attributeQuote?: string) {
    const evidence = [{ message_id: id, quote }];
    return { id, label: category, category, location, sentiment: kind === 'appreciation' ? 'positive' : 'negative',
      opinions: 1, conversations: 1, candidate_ids: [id], representative_quotes: [],
      observations: [{ id, kind, location, evidence, summary: quote, attributes: attributeQuote
        ? [{ name: 'time_of_day', label: '時間帯', raw_text: '朝', value: '朝', evidence: [{ message_id: id, quote: attributeQuote }] }]
        : [] }] };
  }
  const topics = [
    topic('first', 'その他', '収蔵室', '朝の収蔵室は静かでした。', 'appreciation', '朝の収蔵室'),
    topic('second', '案内', '受付の手前の壁の案内', '受付の手前で壁の案内が見えなかった。', 'problem'),
    topic('third', 'その他', '根拠にない場所', '落ち着きました。', 'appreciation', '根拠にない場所'),
    topic('fourth', 'その他', '未記録の場所', '座り心地がよかった。', 'appreciation'),
    topic('fifth', '景色', '北の広場', '北の広場の眺めが良かったです。', 'appreciation'),
    topic('sixth', '景色', '南の園路', '南の園路の眺めが良かったです。', 'appreciation'),
  ];
  await page.route('**/api/results?*', async route => {
    const original = await route.fetch();
    const results = await original.json();
    await route.fulfill({ response: original, json: { ...results, topics, counts: { ...results.counts, included: topics.length } } });
  });
  await page.goto('/admin/results?survey_id=' + survey.id);
  const grid = page.getByRole('region', { name: '話題', exact: true });
  await expect(button(grid, '朝の収蔵室（好評）')).toBeVisible();
  await expect(button(grid, '壁の案内')).toBeVisible();
  await expect(button(grid, '景色（北の広場）')).toBeVisible();
  await expect(button(grid, '景色（南の園路）')).toBeVisible();
  await expect(grid).not.toContainText('根拠にない場所');
  await grid.getByRole('button').filter({ hasText: '座り心地' }).click();
  await expect(page.getByRole('region', { name: '個別の意見' }).getByRole('heading')).toHaveText('座り心地がよかった。');
});
