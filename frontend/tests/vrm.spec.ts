import { test, expect, type APIRequestContext } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import path from 'node:path';

import { syntheticVRM } from './support/syntheticVRM';

async function seed(request: APIRequestContext) {
  const survey=await(await request.post('/api/surveys',{data:{title:'架空・VRMと地域対話',purpose:'アバターの表示と会話の継続を確認する。',collection_targets:'体験と場所',reference_material:''}})).json();
  const schema=await(await request.post(`/api/surveys/${survey.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();
  return survey;
}

test('ローカルVRMの条件を確認して実WebGLで読み込み、切替と次の来訪者で端末のモデルを維持する',async({page,request})=>{
  const survey=await seed(request);
  const externalRequests:string[]=[];page.on('request',r=>{if(r.url().includes('not-used.invalid'))externalRequests.push(r.url());});
  await page.goto(`/admin/device?survey_id=${survey.id}`);
  await page.getByRole('button',{name:'3Dガイドを表示',exact:true}).click();
  await page.getByText('VRMモデルを選ぶ',{exact:true}).click();
  await page.getByLabel('端末のVRMファイル',{exact:true}).setInputFiles({name:'synthetic.vrm',mimeType:'model/gltf-binary',buffer:syntheticVRM()});
  await expect(page.getByText('架空・VRM1読込確認（独自テスト形状）',{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'このVRMを表示する',exact:true})).toBeDisabled();
  await expect(page.locator('canvas[data-avatar-canvas="vrm"]')).toHaveCount(0);
  const screenshots = process.env.RDP_SCREENSHOTS_DIR ? path.resolve(process.env.RDP_SCREENSHOTS_DIR) : null;
  if (screenshots) {
    await mkdir(screenshots, { recursive: true });
    await page.screenshot({ path: path.join(screenshots, 'vrm-license-local.png'), fullPage: true });
  }
  await page.getByLabel('この調査・表示環境での使用許可と必要なクレジット表記を確認しました').check();
  await page.getByRole('button',{name:'このVRMを表示する',exact:true}).click();
  const canvas=page.locator('canvas[data-avatar-canvas="vrm"]');await expect(canvas).toBeVisible();
  await expect(page.getByText('VRMを読み込んでいます…',{exact:true})).toHaveCount(0);
  await expect(page.locator('.vrm-current')).toContainText('架空・VRM1読込確認');
  if (screenshots) await page.screenshot({ path: path.join(screenshots, 'vrm-local-synthetic.png'), fullPage: true });
  await canvas.evaluate(node => { node.setAttribute('data-original-canvas', 'true'); });
  const framing = page.getByLabel('アバターの表示範囲', { exact: true });
  await framing.selectOption('full');
  await expect(canvas).toHaveAttribute('data-original-canvas', 'true');
  await framing.selectOption('portrait');
  await expect(canvas).toHaveAttribute('data-original-canvas', 'true');
  await page.getByRole('button',{name:'3Dガイドを非表示',exact:true}).click();await expect(canvas).toHaveCount(0);
  await page.getByRole('button',{name:'3Dガイドを表示',exact:true}).click();await expect(canvas).toBeVisible();
  await page.getByText('VRMモデルを選ぶ',{exact:true}).click();
  await page.getByLabel('端末のVRMファイル',{exact:true}).setInputFiles({name:'second-synthetic.vrm',mimeType:'model/gltf-binary',buffer:syntheticVRM({name:'架空・切替先VRM（独自テスト形状）'})});
  await page.getByLabel('この調査・表示環境での使用許可と必要なクレジット表記を確認しました').check();await page.getByRole('button',{name:'このVRMを表示する',exact:true}).click();
  await expect(page.getByText('VRMを読み込んでいます…',{exact:true})).toHaveCount(0);await expect(canvas).toHaveCount(1);
  await expect(page.locator('.vrm-current')).toContainText('架空・切替先VRM');
  await page.getByRole('button',{name:'来訪者画面を開く',exact:true}).click();
  const modelCredit = page.locator('.visitor-about').getByText('架空・切替先VRM', { exact: false });
  await expect(modelCredit).toBeHidden();
  await page.getByText('会話と保存について', { exact: true }).click();
  await expect(modelCredit).toBeVisible();
  await page.getByRole('button',{name:'はじめる',exact:true}).click();
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();await expect(page.getByLabel('体験や感想',{exact:true})).toBeVisible();
  await expect(canvas).toBeVisible();
  await expect(modelCredit).toHaveCount(0);
  await page.getByLabel('体験や感想',{exact:true}).fill('これは架空のVRM操作確認です。');
  await page.getByRole('button',{name:'送る',exact:true}).click();await expect(page.getByLabel('体験や感想',{exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'終了',exact:true}).click();await expect(page.locator('.visitor-complete')).toBeVisible();
  await expect(page.locator('.avatar-visitor')).toHaveAttribute('data-avatar-phase', 'completed');
  await page.getByRole('button',{name:'次の方へ'}).click();await expect(canvas).toBeVisible();await expect(page.getByLabel('端末のVRMファイル')).toHaveCount(0);
  await page.getByText('会話と保存について', { exact: true }).click();
  await expect(modelCredit).toBeVisible();
  expect(externalRequests).toEqual([]);
  await page.reload();
  await expect(modelCredit).toHaveCount(0);
  await expect(canvas).toHaveCount(0);
  await expect(page.locator('canvas[data-avatar-canvas="guide"]')).toBeVisible();
});

test('外部参照や旧形式のVRMを止め、文字の対話と保存を維持する',async({page,request})=>{
  const survey=await seed(request);const externalRequests:string[]=[];page.on('request',r=>{if(r.url().includes('not-used.invalid'))externalRequests.push(r.url());});
  await page.goto(`/admin/device?survey_id=${survey.id}`);await page.getByRole('button',{name:'3Dガイドを表示',exact:true}).click();await page.getByText('VRMモデルを選ぶ',{exact:true}).click();
  const input=page.getByLabel('端末のVRMファイル',{exact:true});
  await input.setInputFiles({name:'external.vrm',mimeType:'model/gltf-binary',buffer:syntheticVRM({external:true})});
  await expect(page.getByRole('alert')).toContainText('外部ファイルを参照するVRM');expect(externalRequests).toEqual([]);
  await input.setInputFiles({name:'old.vrm',mimeType:'model/gltf-binary',buffer:syntheticVRM({version:'0.0'})});
  await expect(page.getByRole('alert')).toContainText('VRM 1.0に対応');
  await input.setInputFiles({name:'invalid.vrm',mimeType:'model/gltf-binary',buffer:Buffer.from('invalid file')});await expect(page.getByRole('alert')).toContainText('内容を確認できません');
  await page.getByRole('button',{name:'来訪者画面を開く',exact:true}).click();await page.getByRole('button',{name:'はじめる',exact:true}).click();
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();await page.getByLabel('体験や感想',{exact:true}).fill('この発言は架空の動作確認です。');await page.getByRole('button',{name:'送る',exact:true}).click();await expect(page.getByLabel('体験や感想',{exact:true})).toHaveCount(0);await page.getByRole('button',{name:'終了',exact:true}).click();await expect(page.locator('.visitor-complete')).toBeVisible();
});
