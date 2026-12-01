import { expect, test } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/surveys', route => route.fulfill({ json: [] }));
});

test('職員ナビはホバーとキーボードで操作名を示し、詳細メニューを閉じると操作に戻る', async ({ page }) => {
  await page.goto('/admin');
  const nav = page.getByRole('navigation', { name: '職員メニュー' });
  const opinions = nav.getByRole('button', { name: '意見', exact: true });
  const cases = nav.getByRole('button', { name: '対応', exact: true });
  const trends = nav.getByRole('button', { name: '傾向', exact: true });
  const documents = nav.getByRole('button', { name: '案内資料', exact: true });
  const more = page.getByRole('button', { name: '職員メニューの詳細' });
  const menu = page.getByRole('region', { name: '職員メニューの詳細' });

  await expect(opinions).toHaveAttribute('aria-current', 'page');
  await expect(cases).toHaveText('');
  await cases.hover();
  const tooltip = cases.locator('..').locator('.staff-rail-tooltip');
  await expect(tooltip).toHaveText('対応');
  await expect(tooltip).toBeVisible();
  await tooltip.hover();
  await expect(tooltip).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(tooltip).toHaveCount(0);
  await expect(menu).toHaveCount(0);

  await page.mouse.move(300, 200);
  await opinions.focus();
  await page.keyboard.press('Tab');
  await expect(cases).toBeFocused();
  await expect(tooltip).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(url => url.pathname === '/admin/insights' && url.searchParams.get('tab') === 'issues');
  await expect(cases).toHaveAttribute('aria-current', 'page');
  await page.keyboard.press('Tab');
  await expect(trends).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(url => url.searchParams.get('tab') === 'overview');
  await expect(trends).toHaveAttribute('aria-current', 'page');
  await page.keyboard.press('Tab');
  await expect(documents).toBeFocused();
  await page.keyboard.press('Space');
  await expect(page).toHaveURL(/\/admin\/knowledge/);

  await page.keyboard.press('Tab');
  await expect(more).toBeFocused();
  await page.keyboard.press('Space');
  await expect(more).toHaveAttribute('aria-expanded', 'true');
  await expect(menu).toBeVisible();
  await page.keyboard.press('Tab');
  const review = menu.getByRole('button', { name: '届いた声' });
  await expect(review).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(more).toBeFocused();
  await page.keyboard.press('Enter');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();
  await expect(page).toHaveURL(/\/admin\/review/);
});

test('職員専用の接続先では来訪者用の端末設定へ誘導しない', async ({ page }) => {
  await page.route('**/api/health', route => route.fulfill({ json: {
    auth_required: true, runtime_mode: 'named-staff', ai_mode: 'demo', generation_enabled: false,
  } }));
  await page.route('**/api/auth/session', route => route.fulfill({ json: {
    csrf_token: 'test-token', account: { id: 'test-admin', username: 'admin', display_name: '試験職員',
      role: 'admin', facility_id: 'test-facility', facility_name: '架空施設' },
  } }));
  await page.goto('/admin/device');
  await expect(page.getByRole('heading', { name: '端末設定は来訪者も利用できる接続先で開いてください' })).toBeVisible();
  await expect(page.getByRole('button', { name: '来訪者画面を開く' })).toHaveCount(0);
  await page.getByRole('button', { name: '職員メニューの詳細' }).click();
  const menu = page.getByRole('region', { name: '職員メニューの詳細' });
  await expect(menu.getByRole('button', { name: '端末設定' })).toHaveCount(0);
  await expect(menu.getByRole('button', { name: '案内役の設定' })).toBeVisible();
});

test.describe('職員ナビのタッチ操作', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test('アイコンをタップして移動し、詳細メニューを外側のタップで閉じる', async ({ page }) => {
    await page.goto('/admin');
    const nav = page.getByRole('navigation', { name: '職員メニュー' });
    const documents = nav.getByRole('button', { name: '案内資料', exact: true });
    await expect(documents).toHaveText('');
    await documents.tap();
    await expect(page.getByRole('heading', { name: '案内資料', exact: true })).toBeVisible();

    const more = page.getByRole('button', { name: '職員メニューの詳細' });
    const menu = page.getByRole('region', { name: '職員メニューの詳細' });
    await more.tap();
    await expect(menu).toBeVisible();
    await page.getByRole('heading', { name: '案内資料', exact: true }).tap();
    await expect(menu).toHaveCount(0);
    await more.tap();
    await menu.getByRole('button', { name: '届いた声' }).tap();
    await expect(page).toHaveURL(/\/admin\/review/);
  });
});
