import { expect, test, type APIRequestContext } from '@playwright/test';
import type { Candidate, Conversation, Fixture, Survey } from '../src/api';
import type { SemanticTheme } from '../src/admin/SemanticThemes';

async function seed(request: APIRequestContext) {
  const created = await request.post('/api/projects/start', { data: {
    title: '架空・公園の声の整理',
    purpose: '公園での体験を整理する',
    theme_profile: 'legacy_park',
  } });
  expect(created.ok()).toBeTruthy();
  const survey: Survey = await created.json();
  const fixtures: Fixture[] = await (await request.get('/api/demo/fixtures')).json();
  for (const id of ['event_attributes', 'scenery_litter_noise']) {
    const example = fixtures.find(item => item.id === id);
    expect(example).toBeDefined();
    const started = await request.post('/api/conversations', { data: { survey_id: survey.id } });
    expect(started.ok()).toBeTruthy();
    const conversation: Conversation = await started.json();
    const endpoint = '/api/conversations/' + conversation.id;
    for (const message of example!.messages)
      expect((await request.post(endpoint + '/messages', { data: { text: message } })).ok()).toBeTruthy();
    expect((await request.post(endpoint + '/finish')).ok()).toBeTruthy();
  }
  return survey;
}

async function themes(request: APIRequestContext, surveyId: string): Promise<SemanticTheme[]> {
  const response = await request.get('/api/themes', { params: { survey_id: surveyId, origin: 'demo_fixture' } });
  expect(response.ok()).toBeTruthy();
  const data: { state: string; themes: SemanticTheme[] } = await response.json();
  expect(data.state).toBe('current');
  return data.themes;
}

test('声を移してから分類だけを訂正し、話題をまとめても原文・履歴・旧リンクを保持する', async ({ page, request }) => {
  const survey = await seed(request);
  const initial = await themes(request, survey.id);
  const cleaning = initial.find(theme => theme.label.startsWith('清掃'))!;
  const scenery = initial.find(theme => theme.label.startsWith('景色'))!;
  const origin = '/admin/results?survey_id=' + survey.id;
  const oldTopicUrl = origin + '&topic=' + cleaning.id;
  const candidates = async (): Promise<Candidate[]> => (await request.get('/api/candidates', { params: { survey_id: survey.id } })).json();
  const before = (await candidates()).find(item => cleaning.member_ids.includes(item.id) && item.summary.includes('ペットボトル'))!;

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(oldTopicUrl);
  const detail = page.getByRole('region', { name: '話題の詳細' });
  await expect(detail.getByRole('listitem')).toHaveCount(2);
  await detail.getByRole('button', { name: before.summary, exact: true }).click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await single.getByRole('button', { name: 'その他の操作', exact: true }).click();
  await single.getByRole('button', { name: '分類・話題を変更', exact: true }).click();
  const voiceModal = page.getByRole('dialog', { name: '話題と分類を編集' });
  await expect(voiceModal).toBeVisible();
  await voiceModal.getByLabel('操作').selectOption('move');
  await voiceModal.getByLabel('移動先').selectOption(scenery.id);
  await voiceModal.getByRole('button', { name: '別の話題へ移す', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '声を別の話題へ移しました' })).toBeVisible();
  await expect(page).toHaveURL(new RegExp('topic=' + scenery.id));
  const updated = await themes(request, survey.id);
  const afterMove = updated.find(theme => theme.id === scenery.id)!;
  expect(afterMove.member_ids).toContain(before.id);
  const movedId = before.id;
  const moved = (await candidates()).find(item => item.id === movedId)!;
  expect(moved.category).toBe('清掃');
  expect(moved.revision).toBe(1);

  // Change the category of a single voice independently in the same modal.
  await page.goto(oldTopicUrl);
  const priorChange = (await candidates()).find(item => cleaning.member_ids.includes(item.id) && item.id !== movedId)!;
  await detail.getByRole('button', { name: priorChange.summary, exact: true }).click();
  await single.getByRole('button', { name: 'その他の操作', exact: true }).click();
  const organizeVoice = single.getByRole('button', { name: '分類・話題を変更', exact: true });
  await organizeVoice.click();
  await voiceModal.getByLabel('操作').selectOption('category');
  await voiceModal.getByRole('combobox', { name: '分類', exact: true }).selectOption('その他');
  await voiceModal.getByRole('button', { name: '分類を変える', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '分類を変更しました' })).toBeVisible();
  const corrected = (await candidates()).find(item => item.id === priorChange.id)!;
  expect(corrected.category).toBe('その他');
  expect(corrected.evidence).toEqual(priorChange.evidence);
  expect(corrected.ai_proposal).toEqual(priorChange.ai_proposal);
  expect(corrected.history).toHaveLength(1);

  // A topic name can be adjusted while preserving its identifier.
  await page.goto(origin + '&topic=' + scenery.id);
  await detail.getByRole('button', { name: '話題を編集' }).click();
  const groupModal = page.getByRole('dialog', { name: '話題を編集' });
  await groupModal.getByLabel('話題名', { exact: true }).fill('園内で気づいたこと');
  await groupModal.getByRole('button', { name: '話題名を変える', exact: true }).click();
  await expect(detail.getByRole('heading', { name: '園内で気づいたこと', exact: true })).toBeVisible();

  const current = await themes(request, survey.id);
  const noise = current.find(theme => theme.label.includes('騒音'))!;
  const absorbed = origin + '&topic=' + noise.id;
  await page.goto(absorbed);
  await detail.getByRole('button', { name: '話題を編集' }).click();
  await groupModal.getByLabel('操作').selectOption('merge');
  await groupModal.getByLabel('まとめる先').selectOption(scenery.id);
  await groupModal.getByRole('button', { name: '別の話題にまとめる', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '話題をまとめました' })).toBeVisible();
  await page.goto(absorbed);
  await expect(detail.getByRole('heading', { name: '園内で気づいたこと', exact: true })).toBeVisible();
  await detail.getByRole('listitem').first().getByRole('button').click();
  await single.getByRole('button', { name: '来訪者の発言', exact: true }).click();
  const original = page.getByRole('dialog', { name: '来訪者の発言' });
  await expect(original.locator('mark').first()).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(single.getByRole('button', { name: '来訪者の発言', exact: true })).toBeFocused();
  await single.getByRole('button', { name: '一覧へ戻る' }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();

  await detail.getByRole('button', { name: '話題を編集' }).click();
  await groupModal.getByLabel('操作').selectOption('hide');
  await groupModal.getByRole('button', { name: '話題を外す', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: '話題を外しました' })).toBeVisible();
  await expect(page.getByRole('region', { name: '話題', exact: true })).toBeVisible();
  const hidden = (await themes(request, survey.id)).find(theme => theme.id === scenery.id)!;
  expect(hidden.hidden).toBe(true);
  expect(await candidates()).toHaveLength(5);
});

test('閲覧者の画面には声や話題の整理操作を出さない', async ({ page, request }) => {
  const survey = await seed(request);
  const cleaning = (await themes(request, survey.id)).find(theme => theme.label.startsWith('清掃'))!;
  await page.route('**/api/health', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), auth_required: true } });
  });
  await page.route('**/api/auth/session', route => route.fulfill({ json: {
    account: { id: 'viewer', role: 'viewer', display_name: '閲覧者', facility_id: 'park', facility_name: '架空の公園' },
    csrf_token: 'test-token',
  } }));
  await page.goto('/admin/results?survey_id=' + survey.id + '&topic=' + cleaning.id);
  const detail = page.getByRole('region', { name: '話題の詳細' });
  await expect(detail).toBeVisible();
  await expect(detail.getByRole('button', { name: '話題を編集' })).toHaveCount(0);
  await detail.getByRole('listitem').first().getByRole('button').click();
  const single = page.getByRole('region', { name: '個別の意見' });
  await expect(single.getByRole('button', { name: 'その他の操作' })).toHaveCount(0);
  await expect(single.getByRole('button', { name: '来訪者の発言', exact: true })).toBeVisible();
});
