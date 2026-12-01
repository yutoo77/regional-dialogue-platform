import { test, expect, type APIRequestContext } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

async function seed(request: APIRequestContext) {
  const s = await (await request.post('/api/surveys', { data: {
    title: '架空・3Dガイド表示確認', purpose: '来訪者の感想を原文とともに整理する。',
    collection_targets: '意見と場所', reference_material: '',
  } })).json();
  const schema = await (await request.post(`/api/surveys/${s.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();
  return s;
}

test('任意の3Dガイドを実WebGLで表示し、OFFで外し、再表示できる', async ({ page, request }) => {
  const s = await seed(request);
  await page.goto(`/admin/device?survey_id=${s.id}`);
  await expect(page.getByRole('button', { name: '3Dガイドを表示', exact: true })).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('canvas[data-avatar-canvas]')).toHaveCount(0);
  await page.getByRole('button', { name: '3Dガイドを表示', exact: true }).click();
  const canvas = page.locator('canvas[data-avatar-canvas="guide"]');
  await expect(canvas).toBeVisible();
  expect(await canvas.evaluate(node => !!(node as HTMLCanvasElement).getContext('webgl2'))).toBeTruthy();
  await expect(page.getByText('お話を待っています', { exact: true })).toBeVisible();
  if (process.env.RDP_SCREENSHOTS_DIR) {
    const screenshots = path.resolve(process.env.RDP_SCREENSHOTS_DIR);
    await mkdir(screenshots, { recursive: true });
    await page.screenshot({ path: path.join(screenshots, '07-procedural-3d-guide.png'), fullPage: true });
  }
  await page.getByRole('button', { name: '3Dガイドを非表示', exact: true }).click();
  await expect(canvas).toHaveCount(0);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.getByRole('button', { name: '3Dガイドを表示', exact: true }).click();
  await expect(canvas).toBeVisible();
  await canvas.dispatchEvent('webglcontextlost', { cancelable: true });
  await expect(page.getByText('3Dを表示できません。このまま文字と音声で会話できます。')).toBeVisible();
  await expect(canvas).toHaveCount(0);
  await page.getByRole('button', { name: '来訪者画面を開く', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await expect(page.getByLabel('体験や感想', { exact: true })).toBeVisible();
});

test('WebGLが使えなくても文字で会話を送信・保存できる', async ({ page, request }) => {
  await page.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext;
    (HTMLCanvasElement.prototype as any).getContext = function (kind: string, ...args: unknown[]) {
      if (kind === 'webgl2' || kind === 'webgl' || kind === 'experimental-webgl') return null;
      return (original as any).call(this, kind, ...args);
    };
  });
  const s = await seed(request);
  await page.goto(`/admin/device?survey_id=${s.id}`);
  await page.getByRole('button', { name: '3Dガイドを表示', exact: true }).click();
  await expect(page.getByText('3Dを表示できません。このまま文字と音声で会話できます。')).toBeVisible();
  await page.getByRole('button', { name: '来訪者画面を開く', exact: true }).click();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await page.getByLabel('体験や感想', { exact: true }).fill('展望台からの景色が良かったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(page.getByLabel('体験や感想', { exact: true })).toHaveCount(0);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await expect(page.locator('.visitor-complete')).toBeVisible();
});
