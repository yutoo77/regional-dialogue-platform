import { test, expect } from '@playwright/test';

const internalLabels = /実LLM|模擬モード|保存結果の参照|生成停止/;

for (const [aiMode, runtimeMode, generation] of [
  ['demo', 'live', true],
  ['llm', 'live', true],
  ['llm', 'live', false],
  ['llm', 'archive', false],
] as const) {
  test(`起動モードを表示せず、会話の受付状態を維持する（${aiMode}/${runtimeMode}/${generation}）`, async ({ page, request }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const title = `架空・受付状態の確認（${aiMode}/${runtimeMode}/${generation}）`;
    const project = await request.post('/api/projects/start', {
      data: { title, purpose: '会話の受付表示を確認する' },
    });
    expect(project.ok()).toBeTruthy();
    const { id } = await project.json();
    await page.route('**/api/health', route => route.fulfill({ json: {
      status: 'ok', ai_mode: aiMode, generation_enabled: generation,
      runtime_mode: runtimeMode, auth_required: false,
    } }));

    await page.goto(`/visit/${id}`);
    await expect(page.getByRole('heading', { name: title })).toBeVisible();
    const start = page.getByRole('button', { name: 'はじめる' });
    if (generation) await expect(start).toBeEnabled();
    else {
      await expect(start).toBeDisabled();
      await expect(page.getByText('現在、対話の受付を停止しています。担当者へお声がけください。')).toBeVisible();
    }
    await expect(page.locator('.visitor-topbar')).not.toContainText(internalLabels);
    await page.goto('/admin/results');
    await expect(page.getByLabel('対象の調査').getByRole('option', { name: title })).toHaveCount(1);
    await expect(page.locator('.staff-toolbar')).not.toContainText(internalLabels);
  });
}
