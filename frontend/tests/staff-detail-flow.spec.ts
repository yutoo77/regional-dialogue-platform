import { expect, test } from '@playwright/test';

test('話題の個別の声から原文と対応を開き、対象とフォーカスを保って戻る', async ({ page, request }) => {
  const project = await request.post('/api/projects/start', { data: {
    title: '架空・話題から対応へ戻る', purpose: '展望台の利用体験を確認する',
  } });
  expect(project.ok()).toBeTruthy();
  const survey = await project.json();
  const fixtures = await (await request.get('/api/demo/fixtures')).json();
  const fixture = fixtures.find((item: { id: string }) => item.id === 'event_attributes');
  expect(fixture).toBeDefined();
  for (let index = 0; index < 2; index++) {
    const created = await request.post('/api/conversations', { data: { survey_id: survey.id } });
    expect(created.ok()).toBeTruthy();
    const conversation = await created.json();
    const route = '/api/conversations/' + conversation.id;
    for (const text of fixture.messages) {
      expect((await request.post(route + '/messages', { data: { text } })).ok()).toBeTruthy();
    }
    expect((await request.post(route + '/finish')).ok()).toBeTruthy();
  }

  await page.goto('/admin/results?' + new URLSearchParams({
    survey_id: survey.id, period: '7', section: 'concern', q: 'ペットボトル',
  }));
  const grid = page.getByRole('region', { name: '話題', exact: true });
  await grid.getByRole('button', { name: '清掃', exact: true }).click();
  const topic = page.getByRole('region', { name: '話題の詳細', exact: true });
  const opinions = topic.getByRole('listitem').getByRole('button');
  await expect(opinions).toHaveCount(2);
  for (const opinion of await opinions.all()) await expect(opinion).toBeVisible();
  const rowId = await opinions.first().getAttribute('id');
  await expect(topic.getByRole('button', { name: '来訪者の発言' })).toHaveCount(0);
  await opinions.first().click();
  const row = page.getByRole('region', { name: '個別の意見', exact: true });
  const original = row.getByRole('button', { name: '来訪者の発言', exact: true });
  await original.click();
  const source = page.getByRole('dialog', { name: '来訪者の発言', exact: true });
  await expect(source.locator('mark')).toContainText('ペットボトルが3本くらい');
  await page.keyboard.press('Escape');
  await expect(original).toBeFocused();

  const scope = new URL(page.url());
  expect(rowId).toMatch(/^opinion-voice-/);
  const actions = row.getByRole('button', { name: 'その他の操作', exact: true });
  await actions.focus();
  await page.keyboard.press('Enter');
  const add = row.getByRole('button', { name: '対応に追加', exact: true });
  await expect(add).toBeVisible();
  await add.click();
  const dialog = page.getByRole('dialog', { name: '対応に追加', exact: true });
  const title = '展望台の清掃状況を確認する';
  await expect(dialog.getByLabel('メモ（任意）')).toBeHidden();
  await dialog.getByText('担当・メモ', { exact: true }).click();
  await dialog.getByLabel('メモ（任意）').fill('通路脇を確かめる');
  await dialog.getByText('担当・メモ', { exact: true }).click();
  await dialog.getByLabel('件名').fill(title);
  await dialog.getByRole('button', { name: '対応を登録', exact: true }).click();
  await expect(actions).toBeFocused();
  await row.getByRole('link', { name: '登録した対応を見る', exact: true }).click();
  await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
  const back = page.getByRole('link', { name: '意見へ戻る', exact: true });
  const returnUrl = new URL((await back.getAttribute('href'))!, page.url());
  expect(returnUrl.pathname).toEqual(scope.pathname);
  for (const key of ['survey_id', 'topic', 'voice', 'period', 'section', 'q']) {
    expect(returnUrl.searchParams.get(key), key).toEqual(scope.searchParams.get(key));
  }
  expect(returnUrl.searchParams.get('focus')).toBe(rowId);
  await back.click();
  await expect(row).toBeVisible();
  await expect(page.locator('[id="' + rowId + '"]')).toBeFocused();
  await row.getByRole('button', { name: '一覧へ戻る' }).click();
  await expect(opinions.first()).toBeFocused();
});
