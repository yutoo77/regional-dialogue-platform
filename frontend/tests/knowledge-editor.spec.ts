import { expect, test } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

test('資料を行で編集し、保存結果が届かなければ同じ受付を確かめられる', async ({ page, request }) => {
  const started = await request.post('/api/projects/start', {
    data: { title: '架空・施設資料の入力', purpose: '館内案内に関する声を集める。' },
  });
  expect(started.ok()).toBeTruthy();
  const survey = await started.json();
  const facility = survey.facility_id || survey.id;
  await page.goto(`/admin/knowledge?survey_id=${survey.id}`);
  await page.getByRole('button', { name: '登録ツール', exact: true }).click();
  await page.getByRole('button', { name: 'まとめて登録・更新', exact: true }).click();
  await expect(page.getByLabel('一括登録する資料データ')).toBeHidden();
  await page.getByLabel('資料1の名前').fill('休憩場所');
  await page.getByLabel('資料1の本文').fill('架空の案内です。入口近くにベンチがあります。');
  await page.getByRole('button', { name: '入力欄を追加' }).click();
  const name = page.getByLabel('資料2の名前');
  await expect(name).toBeFocused();
  await name.fill('園内案内');
  await page.getByLabel('資料2の本文').fill('架空の案内です。入口で地図を配布しています。');

  const inspect = page.getByRole('button', { name: '保存前に内容を確認' });
  const apply = page.getByRole('button', { name: '確認した内容をまとめて保存' });
  await inspect.click();
  await expect(page.getByRole('region', { name: '一括登録の保存前確認' })).toContainText('2件追加');
  await name.fill('園内の地図');
  await expect(apply).toHaveCount(0);
  await inspect.click();

  await page.route('**/api/knowledge/import', async route => {
    const response = await route.fetch();
    expect(response.ok()).toBeTruthy();
    await route.abort('failed');
  }, { times: 1 });
  await apply.click();
  await expect(page.getByRole('alert')).toContainText('同じ保存操作');
  await expect(name).toHaveValue('園内の地図');
  await apply.click();
  await expect(page.getByRole('status').filter({ hasText: '前回の保存結果' })).toContainText('登録2件');

  const stored = await (await request.get(`/api/knowledge?facility_id=${facility}`)).json();
  expect(stored.map((item: { title: string }) => item.title).sort()).toEqual(['休憩場所', '園内の地図']);
  expect(stored.every((item: { revision: number; status: string }) => item.revision === 1 && item.status === 'draft')).toBeTruthy();
});


test('案内資料の追加と本文の閲覧が、横長画面とスマートフォンで使える', async ({ page, request }) => {
  const created = await request.post('/api/projects/start', {
    data: { title: '【架空】星浜展示館の来訪体験', purpose: '展示・移動・設備の案内を改善する。' },
  });
  expect(created.ok()).toBeTruthy();
  const survey = await created.json();
  const facilityId = survey.facility_id || survey.id;
  const documentTitle = '休憩所とエレベーターの案内';
  const content = '休憩所は2階の銀色の扉の前にあります。2階へは展示室の出口から左のエレベーターをご利用ください。';
  for (const source of [
    { title: 'プラネタリウムの入場案内', content: '投影開始の10分前から入場できます。', status: 'active', effective_from: '2026-01-01' },
    { title: '星座模型の体験案内', content: '模型を台座から外さずに動かせます。', status: 'draft' },
    { title: '前年度の臨時休館案内', content: '2025年12月に一時休館しました。', status: 'active', effective_from: '2025-12-01', effective_to: '2025-12-31' },
  ]) {
    const saved = await request.post('/api/knowledge', { data: { facility_id: facilityId, fictional: true, source_type: 'fictional', ...source } });
    expect(saved.ok()).toBeTruthy();
  }

  const output = process.env.RDP_GUIDANCE_SCREENSHOTS_DIR;
  if (output) await mkdir(output, { recursive: true });
  const capture = async (file: string) => {
    if (output) await page.screenshot({ path: path.join(output, file), fullPage: true });
  };
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto('/admin/knowledge?survey_id=' + survey.id);
  const add = page.getByRole('button', { name: '資料を追加', exact: true });
  await expect(page.locator('.knowledge-source')).toHaveCount(3);
  await capture('guidance-inventory-1920.png');
  const titleSearch = page.getByRole('button', { name: '資料名で検索', exact: true });
  const titleInput = page.getByRole('searchbox', { name: '資料名で検索', exact: true });
  await expect(titleInput).toHaveCount(0);
  await titleSearch.focus();
  await page.keyboard.press('Enter');
  await expect(titleInput).toBeFocused();
  await titleInput.fill('模型');
  await expect(page.locator('.knowledge-source')).toHaveCount(1);
  await page.keyboard.press('Escape');
  await expect(titleSearch).toBeFocused();
  await expect(page.getByRole('button', { name: '模型', exact: true })).toBeVisible();
  await expect(page.locator('.knowledge-source')).toContainText('星座模型');
  await page.getByRole('button', { name: '検索を解除' }).click();
  await expect(page.locator('.knowledge-source')).toHaveCount(3);
  const tools = page.getByRole('button', { name: '登録ツール', exact: true });
  await tools.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('button', { name: 'まとめて登録・更新', exact: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(tools).toBeFocused();
  await expect(tools).toHaveAttribute('aria-expanded', 'false');
  await add.focus();
  await page.keyboard.press('Enter');
  const editor = page.getByRole('form', { name: '案内資料を編集' });
  await expect(editor.getByLabel('資料名', { exact: true })).toBeFocused();
  await expect(editor.getByLabel('適用開始日', { exact: true })).toBeHidden();
  await editor.getByLabel('資料名', { exact: true }).fill(documentTitle);
  await editor.getByLabel('案内する内容', { exact: true }).fill(content);
  await editor.getByLabel('資料の使用状態').selectOption('active');
  await editor.getByLabel('適用開始日', { exact: true }).fill('2026-01-01');
  await editor.getByText('出典と資料の種類', { exact: true }).click();
  await editor.getByLabel('資料の種類', { exact: true }).selectOption('fictional');
  await editor.getByText('出典と資料の種類', { exact: true }).click();
  await capture('guidance-add-1920.png');
  await editor.getByRole('button', { name: '資料を保存', exact: true }).click();
  const reader = page.getByRole('region', { name: '案内資料の詳細' });
  await expect(reader.getByRole('heading', { name: documentTitle })).toBeVisible();
  await expect(reader.locator('.knowledge-read-content')).toHaveText(content);
  await expect(reader.locator('.knowledge-read-meta')).toBeHidden();
  await capture('guidance-reader-1920.png');

  await page.setViewportSize({ width: 1366, height: 768 });
  await capture('guidance-reader-1366.png');
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('region', { name: '登録した案内資料' })).toBeHidden();
  await expect(reader.locator('.knowledge-read-content')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await capture('guidance-reader-390.png');
  await reader.getByRole('button', { name: '一覧へ', exact: true }).click();
  await expect(add).toBeFocused();
  await expect(page.getByRole('button', { name: new RegExp(documentTitle) })).toContainText('現在の案内');
  await capture('guidance-inventory-390.png');
  await titleSearch.click();
  await titleInput.fill('エレベーター');
  const filteredRow = page.getByRole('button', { name: new RegExp(documentTitle) });
  await filteredRow.click();
  await expect(reader).toBeVisible();
  await reader.getByRole('button', { name: '一覧へ' }).click();
  await expect(filteredRow).toBeFocused();
  await expect(titleInput).toHaveValue('エレベーター');
  await expect(page.locator('.knowledge-source')).toHaveCount(1);
});

test.describe('タッチ操作の案内資料', () => {
  test.use({ hasTouch: true });

  test('390pxの資料編集では保存行が職員メニューと重ならない', async ({ page, request }) => {
    const started = await request.post('/api/projects/start', {
      data: { title: '星波科学館（架空）', purpose: '来訪者への施設案内を更新する。' },
    });
    expect(started.ok()).toBeTruthy();
    const survey = await started.json();
    const fixture = await request.post('/api/knowledge', {
      data: {
        facility_id: survey.facility_id || survey.id, title: '休憩室のご案内（架空）',
        content: '架空施設の休憩室は東入口の近くです。', fictional: true, source_type: 'fictional',
        status: 'active', effective_from: '2000-01-01', effective_to: '2001-01-01',
      },
    });
    expect(fixture.ok()).toBeTruthy();
    const source = await fixture.json();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`/admin/knowledge?survey_id=${survey.id}`);
    await page.getByRole('button', { name: /休憩室のご案内（架空）/ }).tap();
    await page.getByRole('button', { name: '編集', exact: true }).tap();
    const editor = page.getByRole('form', { name: '案内資料を編集' });
    await editor.getByLabel('適用終了日', { exact: true }).fill('2099-01-01');
    const save = editor.getByRole('button', { name: '新しい版として保存' });
    await expect(save).toBeEnabled();
    const output = process.env.RDP_GUIDANCE_SCREENSHOTS_DIR;
    if (output) {
      await mkdir(output, { recursive: true });
      await page.screenshot({ path: path.join(output, 'guidance-save-390.png'), animations: 'disabled' });
    }

    const readingBounds = await page.locator('.main-shell').boundingBox();
    const railBounds = await page.locator('.staff-rail').boundingBox();
    expect(readingBounds!.y + readingBounds!.height).toBeLessThanOrEqual(railBounds!.y);

    await editor.getByText('出典と資料の種類', { exact: true }).focus();
    await page.keyboard.press('Tab');
    await expect(save).toBeFocused();
    const saveBounds = await save.boundingBox();
    expect(saveBounds!.y + saveBounds!.height).toBeLessThanOrEqual(railBounds!.y);
    if (output) await page.screenshot({ path: path.join(output, 'guidance-save-focus-390.png'), animations: 'disabled' });
    await save.tap();
    await expect(page.getByRole('status')).toContainText('保存');
    const stored = await (await request.get(`/api/knowledge?facility_id=${survey.facility_id || survey.id}`)).json();
    expect(stored).toContainEqual(expect.objectContaining({
      source_id: source.source_id, version: 2, effective_to: '2099-01-01',
    }));
  });

  test('検索・本文・登録ツールを、ホバーなしで開閉できる', async ({ page, request }) => {
    const created = await request.post('/api/projects/start', {
      data: { title: '【架空】案内資料の閲覧', purpose: '展示館の案内を確かめる。' },
    });
    expect(created.ok()).toBeTruthy();
    const survey = await created.json();
    for (const width of [820, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto('/admin/knowledge?survey_id=' + survey.id);
      const titleSearch = page.getByRole('button', { name: '資料名で検索', exact: true });
      const opinions = page.getByRole('navigation', { name: '職員メニュー' })
        .getByRole('button', { name: '意見', exact: true });
      await opinions.hover();
      const railHint = opinions.locator('..').locator('.staff-rail-tooltip');
      await expect(railHint).toHaveText('意見');
      await expect(railHint).toBeHidden();
      await titleSearch.hover();
      const toolHint = page.locator('.staff-tool-hint');
      await expect(toolHint).toHaveText('資料名で検索');
      await expect(toolHint).toBeHidden();
      await titleSearch.tap();
      const query = page.getByRole('searchbox', { name: '資料名で検索' });
      await expect(query).toBeFocused();
      await query.fill('星座');
      await page.getByRole('button', { name: '検索を閉じる' }).tap();
      await expect(page.getByRole('button', { name: '星座', exact: true })).toBeVisible();
      const textSearch = page.getByRole('button', { name: '本文を検索', exact: true });
      await textSearch.tap();
      await expect(page.getByRole('textbox', { name: '案内の質問' })).toBeFocused();
      await page.getByRole('button', { name: '一覧へ', exact: true }).tap();
      await expect(textSearch).toBeFocused();
      await expect(page.getByRole('button', { name: '星座', exact: true })).toBeVisible();
      const tools = page.getByRole('button', { name: '登録ツール', exact: true });
      await tools.tap();
      await expect(page.getByRole('button', { name: 'まとめて登録・更新', exact: true })).toBeVisible();
      await page.getByRole('heading', { name: '案内資料', exact: true }).tap();
      await expect(tools).toHaveAttribute('aria-expanded', 'false');
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  });
});
