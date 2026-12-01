import { test, expect, type Page } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

// API doubles exercise the browser's editing/recovery boundaries, not LLM quality.
const survey = { id: 'synthetic-ui-survey', facility_id: 'synthetic-ui-facility', title: '架空・案内と休憩の聞き取り', purpose: '案内表示と休憩場所を改善するための架空調査', schemas: [], active_schema_id: 'schema-ui', created_at: '2026-11-09T03:00:00Z' };
const evidence = { message_id: 'message-ui', quote: '展望台への道順が分かりにくかったです。' };
const observation = { id: 'observation-ui', summary: '展望台への道順が分かりにくかった', location: '展望台への道', category: '案内', evidence: [evidence], review_url: '/admin/review?candidate_id=observation-ui' };
const second = { ...observation, id: 'observation-ui-2', summary: '案内板を探したが見つけにくかった', evidence: [{ message_id: 'message-ui-2', quote: '案内板を探しましたが見つけにくかったです。' }] };
const source = { id: 'source-v1', document_id: 'source-v1', source_id: 'source-ui', facility_id: survey.facility_id, title: '架空・展望エリアの休憩案内', content: '展望エリアの北側に休憩スペースを掲載しています。', source_type: 'fictional', source_url: null, fictional: true, status: 'active', freshness: 'unknown', effective_from: null, effective_to: null, version: 1, revision: 1, retrieved_at: '2026-11-09T03:00:00Z', versions: [{ id: 'source-v1', version: 1, title: '架空・展望エリアの休憩案内', status: 'active' }] };

async function setup(page: Page, handler: (pathname: string, method: string, body: any) => { status?: number; body: unknown } | undefined) {
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url());
    const body = request.postData() ? request.postDataJSON() : null;
    const custom = handler(url.pathname, request.method(), body);
    const data = custom || (url.pathname === '/api/health' ? { body: { ai_mode: 'demo', generation_enabled: true } } : url.pathname === '/api/surveys' ? { body: [survey] } : url.pathname === '/api/demo/fixtures' ? { body: [] } : undefined);
    await route.fulfill({ status: data?.status || 200, json: data?.body ?? [] });
  });
}

test('施設資料は明示保存し、適用日・架空区分を示し、競合時も編集を保持する', async ({ page }) => {
  const presentationTitle = source.title + '（' + '見学期間中のご案内'.repeat(10) + '）';
  const longDocument = source.content + '\n' + 'VisitorInformation'.repeat(24);
  let saved = { ...source, title: presentationTitle, content: longDocument, source_url: 'https://example.invalid/guide' as string | null }, conflict = true, generated = 0;
  await setup(page, (pathname, method, body) => {
    if (pathname.includes('/generate')) generated += 1;
    if (pathname === '/api/knowledge' && method === 'GET') return { body: [saved] };
    if (pathname === '/api/knowledge/search') return { body: { results: [saved], notices: ['適用開始日が不明です。'] } };
    if (pathname === '/api/knowledge/source-ui' && method === 'PUT') {
      if (conflict) { conflict = false; saved = {...saved, revision:2,version:2}; return { status: 409, body: { detail: '別の操作で更新されています。編集は保持し、最新の版を確認してください。' } }; }
      expect(body.expected_revision).toBe(2);
      saved = { ...saved, ...body, version: 3, revision: 3, id: 'source-v2' };
      return { body: saved };
    }
  });
  await page.goto('/admin/knowledge?survey_id=' + survey.id);
  await expect(page.getByRole('heading', { name: '案内資料', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: /架空・展望エリアの休憩案内/ })).toContainText('適用開始日が不明');
  await page.getByRole('button', { name: '本文を検索', exact: true }).click();
  await page.getByLabel('案内の質問', { exact: true }).fill('休める場所はどこですか？');
  await page.getByRole('button', { name: '資料を検索', exact: true }).click();
  await expect(page.locator('.knowledge-match')).toContainText('現在有効な案内としては断定できません');
  const documentRow = page.getByRole('button', { name: /架空・展望エリアの休憩案内/ });
  await documentRow.click();
  const document = page.getByRole('region', { name: '案内資料の詳細' });
  await expect(document.getByRole('heading', { name: presentationTitle })).toBeFocused();
  await expect(documentRow).toHaveAttribute('aria-current', 'true');
  await expect(document.getByText('開始日不明〜終了日未設定', { exact: true })).toBeHidden();
  await document.getByText('出典・版履歴', { exact: true }).click();
  await expect(document.getByText('開始日不明〜終了日未設定', { exact: true })).toBeVisible();
  await expect(document.getByRole('link', { name: '登録された出典を開く' })).toHaveAttribute('href', 'https://example.invalid/guide');
  await expect(document.getByRole('textbox')).toHaveCount(0);
  for (const width of [820, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(document.locator('.knowledge-read-content')).toContainText(longDocument.replace('\n', ' '));
    expect(await page.evaluate(() => window.document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.keyboard.press('Escape');
  await expect(document).toBeHidden();
  await expect(documentRow).toBeFocused();
  await documentRow.press('Enter');
  await page.getByRole('button', { name: '編集', exact: true }).click();
  await page.getByLabel('案内する内容', { exact: true }).fill('展望エリアの北側に休憩スペースがあります。利用できるかは当日の状況をご確認ください。');
  await page.getByRole('button', { name: '新しい版として保存', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('別の操作で更新');
  await expect(page.getByLabel('案内する内容', { exact: true })).toHaveValue('展望エリアの北側に休憩スペースがあります。利用できるかは当日の状況をご確認ください。');
  page.once('dialog', dialog => dialog.dismiss());
  await page.getByRole('navigation', { name: '職員メニュー' }).getByRole('button', { name: '意見', exact: true }).click();
  await expect(page).toHaveURL(/admin\/knowledge/);
  await page.getByRole('button', { name: '最新の版と見比べる', exact: true }).click();
  await expect(page.getByRole('region', {name:'最新の資料と編集中の内容'})).toContainText('第2版');
  await page.getByRole('button', {name:'最新の版へ編集を引き継ぐ',exact:true}).click();
  await page.getByRole('button', { name: '新しい版として保存', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('第3版を保存');
  await page.reload();
  await documentRow.click();
  await document.getByText('出典・版履歴', { exact: true }).click();
  await expect(document.locator('.knowledge-read-meta')).toContainText('第3版');
  expect(generated).toBe(0);
});

test('要点から原文へ戻れ、関連話題の調整は未保存と保存失敗を保護する', async ({ page }) => {
  let theme = { id: 'theme-ui', label: '道順と案内の分かりやすさ', method: 'rules', reason: '案内・道順の表現が共通しています。場所や出来事の同一性は判定していません。', member_ids: [observation.id, second.id], excluded_ids: [] as string[], added_ids: [] as string[], observations: [observation, second], conversations: 2, revision: 1, knowledge_results: [source] };
  let state = 'current', failures = 1, generated = 0;
  const response = () => ({ survey_id: survey.id, scope: { date_from: null, date_to: null, origin: 'demo_fixture', schema_id: 'schema-ui' }, version: 1, fingerprint: 'ui-synthetic-fingerprint', generated_at: '2026-11-09T03:00:00Z', origin: 'deterministic', state: 'current', headline: '案内に関する声が届いています。', counts: { conversations: 2, represented_conversations: 2, opinions: 2, included: 2, held: 0, excluded: 0, unreviewed: 2, processing_pending: 0, processing_failed: 0 }, topics: [{ id: 'topic-ui', label: '案内', category: '案内', location: null, sentiment: 'negative', opinions: 2, conversations: 2, candidate_ids: [observation.id, second.id], representative_quotes: [{ ...evidence, candidate_id: observation.id, conversation_id: 'conversation-ui', revision: 1 }], summary: '保存済みの声を分類して表示しています。', observations: [observation, second] }], positive_topics: [], concern_topics: [], exceptions: [], sources: [], themes: [theme], insight: { state, origin: 'demo_fixture', claims: [{ id: 'claim-ui', topic_id:'theme-ui', text: '展望台へ向かう道順と案内の見つけやすさに、関連する指摘が届いています。', kind: 'concern', interpretation_type: 'commonality', supporting_observation_ids: [observation.id, second.id], supporting_evidence: [{ ...evidence, observation_id: observation.id }, { ...second.evidence[0], observation_id: second.id }] }], notices: [] } });
  await setup(page, (pathname, method, body) => {
    if (pathname === '/api/results') return { body: response() };
    if (pathname === '/api/themes') return {body:{themes:[theme]}};
    if (pathname === '/api/results/generate') { generated += 1; return { status: 202, body: { state: 'queued' } }; }
    if (pathname === '/api/themes/theme-ui' && method === 'PATCH') {
      if (failures-- > 0) {theme={...theme,revision:2}; return { status: 409, body: { detail: '話題が更新されました。入力は保持して最新の関連付けを確認してください。' } };}
      expect(body.expected_revision).toBe(2); expect(body.excluded_ids).toEqual([second.id]);
      theme = { ...theme, label: body.label, member_ids: [observation.id], excluded_ids: [second.id], observations: [observation], conversations: 1, revision: 2 };
      return { body: { themes: [theme] } };
    }
  });
  await page.goto('/admin/results?analysis=1&survey_id=' + survey.id);
  const claims = page.getByRole('region', { name: '根拠付きの要点' });
  await expect(claims).toContainText('道順と案内の見つけやすさ');
  await claims.getByText('保存した整理文', { exact: true }).click();
  await expect(claims.getByRole('link',{name:'関連する声を比べる',exact:true})).toHaveAttribute('href','#related-theme-ui');
  await claims.getByText('この整理の根拠を見る', { exact: true }).click();
  await expect(claims.locator('blockquote').first()).toContainText(evidence.quote);
  await expect(claims.getByRole('link', { name: '元の声・詳細・訂正', exact: true }).first()).toHaveAttribute('href', /candidate_id=observation-ui.*return_to=/);
  const themes = page.getByRole('region', { name: '意味が関連する話題' });
  await themes.getByRole('button', { name: /関連する声と原文を比べる/ }).click();
  await themes.getByText('関連する施設の案内を確かめる（1件）', { exact: true }).click();
  await expect(themes).toContainText('来訪者が当時この設備を利用できたこと');
  await expect(themes).toContainText('適用時期が不明');
  await themes.getByText('関連付けの根拠と変更', { exact: true }).click();
  await themes.getByRole('button', { name: 'この話題の関連付けを調整', exact: true }).click();
  await page.getByLabel('話題名', { exact: true }).fill('展望台への道順');
  await page.getByRole('checkbox', { name: second.summary }).uncheck();
  page.once('dialog', dialog => dialog.dismiss());
  await page.getByRole('button', { name: '直近7日', exact: true }).click();
  await expect(page.getByLabel('話題名', { exact: true })).toHaveValue('展望台への道順');
  await page.getByRole('button', { name: '関連付けを保存', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('話題が更新されました');
  await expect(page.getByLabel('話題名', { exact: true })).toHaveValue('展望台への道順');
  await page.getByRole('button', {name:'最新の関連付けを確認',exact:true}).click();
  await expect(page.getByRole('region',{name:'最新の関連付け',exact:true})).toBeVisible();
  await page.getByRole('button', {name:'最新の関連付けへ変更を引き継ぐ',exact:true}).click();
  await page.getByRole('button', { name: '関連付けを保存', exact: true }).click();
  await expect(page.getByRole('status')).toContainText('話題の関連付けを保存');
  await expect(themes).toContainText('展望台への道順');
  state = 'stale';
  await page.getByRole('button', { name: '更新状況を確認', exact: true }).click();
  await expect(claims).toContainText('以前の文章は表示していません');
  await expect(claims).not.toContainText('道順と案内の見つけやすさ');
  await expect(page.locator('.results-counts')).toContainText('2件の声');
  expect(generated).toBe(0);
  const folder = path.resolve(process.env.RDP_SCREENSHOTS_DIR || '../.local/knowledge-insights/ui-mock-screens');
  await mkdir(folder, { recursive: true });
  await page.screenshot({ path: path.join(folder, 'stale-ui-synthetic-api.png'), fullPage: false });
});

test('保存済み文章の話題反映はローカル再適用し、原文の改訂競合では古い本文を隠す', async ({page}) => {
  let changed=false,replays=0,generations=0;
  await setup(page,(pathname,method)=>{
    if(pathname==='/api/jobs/summary-ui-replay/replay-relations'&&method==='POST'){
      replays+=1;changed=true;return {status:409,body:{detail:'根拠の原文が変わっています。保存済みの出力は再適用できません。'}};
    }
    if(pathname==='/api/results/generate'){generations+=1;return {status:403,body:{detail:'生成は禁止されています。'}};}
    if(pathname==='/api/results')return {body:{survey_id:survey.id,scope:{date_from:null,date_to:null,origin:'demo_fixture',schema_id:null},version:1,fingerprint:changed?'changed':'original',generated_at:'2026-11-09T03:00:00Z',origin:'deterministic',state:'current',headline:'保存した声があります。',counts:{conversations:1,opinions:1,included:1,held:0,excluded:0,unreviewed:1,processing_pending:0,processing_failed:0},topics:[],positive_topics:[],concern_topics:[],exceptions:[],sources:[],themes:[],insight:{state:changed?'stale':'current',origin:'demo_fixture',source_fingerprint:changed?'changed':'original',claims:changed?[]:[{id:'claim-replay',text:'保存されていた道順の整理です。',kind:'concern',interpretation_type:'direct',supporting_observation_ids:[observation.id],supporting_evidence:[{...evidence,observation_id:observation.id}]}],postprocessing_status:'failed',postprocessing_job_id:'summary-ui-replay',processing_notice:'文章は保存済みですが、関連話題の反映に失敗しました。',notices:[]}}};
  });
  await page.goto('/admin/results?analysis=1&survey_id='+survey.id);
  await expect(page.getByRole('region',{name:'根拠付きの要点'})).toContainText('保存されていた道順の整理です');
  await page.getByRole('button',{name:'関連話題の反映を再試行',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('現在の原文と整理内容を確かめてください');
  await expect(page.getByRole('region',{name:'根拠付きの要点'})).toContainText('以前の文章は表示していません');
  await expect(page.getByRole('region',{name:'根拠付きの要点'})).not.toContainText('保存されていた道順の整理です');
  await expect(page.getByRole('button',{name:'保存した声を要約',exact:true})).toHaveCount(0);
  expect(replays).toBe(1);expect(generations).toBe(0);
});
