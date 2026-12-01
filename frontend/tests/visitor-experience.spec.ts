import { test, expect, type APIRequestContext } from '@playwright/test';
import { syntheticVRM } from './support/syntheticVRM';

async function seed(request: APIRequestContext) {
  const survey=await(await request.post('/api/surveys',{data:{title:'架空・会話中心の画面',purpose:'会話と端末準備を分けて確認する。',collection_targets:'体験と場所',reference_material:''}})).json();
  const schema=await(await request.post(`/api/surveys/${survey.id}/schema/propose`)).json();
  expect((await request.post(`/api/schemas/${schema.id}/confirm`)).ok()).toBeTruthy();return survey;
}

test('準備した端末設定を保ち、下書き破棄の確認と空対話の取消を行い、次の来訪者もマイクを使える',async({page,request})=>{
  await page.addInitScript(()=>{
    const host=window as any;host.__recognitions=[];
    host.SpeechRecognition=class{onstart:any;onend:any;onresult:any;onerror:any;constructor(){host.__recognitions.push(this);}start(){this.onstart?.();}stop(){this.onend?.();}abort(){this.onend?.();}};
  });
  const survey=await seed(request);
  await page.goto(`/admin/device?survey_id=${survey.id}`);
  await page.getByLabel('マイクの操作',{exact:true}).selectOption('hold');
  await page.getByRole('button',{name:'3Dガイドを表示',exact:true}).click();
  await page.getByText('VRMモデルを選ぶ',{exact:true}).click();
  await page.getByLabel('端末のVRMファイル',{exact:true}).setInputFiles({name:'fixture.vrm',mimeType:'model/gltf-binary',buffer:syntheticVRM()});
  await page.getByLabel('この調査・表示環境での使用許可と必要なクレジット表記を確認しました').check();
  await page.getByRole('button',{name:'このVRMを表示する',exact:true}).click();
  await expect(page.locator('canvas[data-avatar-canvas="vrm"]')).toBeVisible();
  await page.getByRole('button',{name:'来訪者画面を開く',exact:true}).click();
  await expect(page.getByLabel('端末のVRMファイル')).toHaveCount(0);
  await expect(page.getByText('接続方法と診断',{exact:true})).toHaveCount(0);
  await page.getByRole('button',{name:'はじめる',exact:true}).click();
  await expect(page.getByRole('button',{name:'マイクで入力',exact:true})).toHaveCount(0);
  const hold=page.getByRole('button',{name:'押している間話す',exact:true});
  expect(await page.evaluate(()=>(window as any).__recognitions.length)).toBe(0);
  await hold.focus();await page.keyboard.down('Space');await expect(page.locator('.voice-status')).toContainText('聞き取り中');await page.keyboard.up('Space');
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();
  await page.getByLabel('体験や感想',{exact:true}).fill('未送信の下書き');
  page.once('dialog',dialog=>dialog.dismiss());await page.getByRole('button',{name:'最初に戻る',exact:true}).click();
  await expect(page.getByLabel('体験や感想',{exact:true})).toHaveValue('未送信の下書き');
  page.once('dialog',dialog=>dialog.accept());await page.getByRole('button',{name:'最初に戻る',exact:true}).click();
  await expect(page.getByRole('button',{name:'はじめる',exact:true})).toBeVisible();
  const stats=await(await request.get(`/api/stats?survey_id=${survey.id}`)).json();expect(stats.conversations).toBe(0);expect(stats.abandoned_conversations).toBe(1);
  const about = page.locator('.visitor-about');
  await expect(about.getByText('架空・VRM1読込確認', { exact: false })).toBeHidden();
  await about.locator('summary').click();
  await expect(about.getByText('架空・VRM1読込確認', { exact: false })).toBeVisible();
  await about.locator('summary').click();
  await page.getByRole('button',{name:'はじめる',exact:true}).click();
  await hold.focus();await page.keyboard.down('Space');await expect(page.locator('.voice-status')).toContainText('聞き取り中');await page.keyboard.up('Space');
  expect(await page.evaluate(()=>(window as any).__recognitions.length)).toBe(2);
  await expect(page.locator('canvas[data-avatar-canvas="vrm"]')).toBeVisible();
});

test('スマートフォン相当のキーボード表示で案内役と入力を同時に保ち、200%表示相当の画面で送信できる',async({page,request})=>{
  const survey=await seed(request);
  await page.setViewportSize({width:390,height:844});await page.goto(`/visit/${survey.id}`);await page.getByRole('button',{name:'はじめる',exact:true}).click();
  const input=page.getByLabel('体験や感想',{exact:true}), send=page.getByRole('button',{name:'送る',exact:true});
  await expect(input).toHaveCount(0);
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();
  await expect(input).toBeFocused();
  await expect(send).toHaveText('');
  await input.fill('キーボード表示中の下書き');await input.focus();
  const canvas=page.locator('.visitor-stage .avatar-stage canvas');
  await expect(canvas).toBeVisible();
  const beforeKeyboard=await canvas.elementHandle();
  // Match Safari's two viewports: a keyboard shrinks and can shift the visual
  // viewport independently of the layout viewport.
  for (const visibleHeight of [440,330]) {
    await page.evaluate(height=>{
      const viewport=window.visualViewport!;
      Object.defineProperties(viewport,{
        height:{value:height, configurable:true},
        offsetTop:{value:93, configurable:true},
      });
      viewport.dispatchEvent(new Event('resize'));
    },visibleHeight);
    await expect(page.locator('.visitor-shell')).toHaveClass(/is-keyboard-open/);
    await expect(page.getByRole('region',{name:'現在の台詞'})).toBeHidden();
    await expect(canvas).toBeVisible();
    const avatarBounds=await canvas.boundingBox();
    const inputBounds=await input.boundingBox();
    const sendBounds=await send.boundingBox();
    expect(avatarBounds!.y).toBeGreaterThanOrEqual(93);
    expect(avatarBounds!.height).toBeGreaterThanOrEqual(160);
    expect(inputBounds!.y).toBeGreaterThanOrEqual(avatarBounds!.y+avatarBounds!.height);
    expect(sendBounds!.y+sendBounds!.height).toBeLessThanOrEqual(93+visibleHeight);
    expect(await beforeKeyboard!.evaluate(element=>element.isConnected)).toBe(true);
    await expect(input).toBeFocused();
  }
  // The controls must stay put between blur and the keyboard's closing resize.
  await send.focus();
  await expect(page.locator('.visitor-shell')).toHaveClass(/is-keyboard-open/);
  await page.evaluate(()=>{
    const viewport=window.visualViewport!;
    Reflect.deleteProperty(viewport,'height');
    Reflect.deleteProperty(viewport,'offsetTop');
    viewport.dispatchEvent(new Event('resize'));
  });
  await expect(page.locator('.visitor-shell')).not.toHaveClass(/is-keyboard-open/);
  await expect(page.getByRole('region',{name:'現在の台詞'})).toBeVisible();
  await input.focus();
  await page.setViewportSize({width:390,height:440});
  await expect(page.locator('.visitor-shell')).toHaveClass(/is-keyboard-open/);
  const bounds=await send.boundingBox();expect(bounds).not.toBeNull();expect(bounds!.y+bounds!.height).toBeLessThanOrEqual(440);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy();
  await expect(input).toHaveValue('キーボード表示中の下書き');
  await input.blur();
  // A halved CSS viewport models the layout space at 200% desktop zoom.
  // This does not claim a physical keyboard or browser zoom-control trial.
  await page.setViewportSize({width:410,height:550});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy();
  await expect(input).toBeVisible();await send.click();await expect(input).toHaveCount(0);
  await expect(page.getByRole('button',{name:'文字で入力',exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'文字で入力',exact:true})).not.toBeFocused();
  await expect(page.getByRole('button',{name:'終了',exact:true})).toHaveText('終了');
  await expect(page.getByRole('button',{name:'最初に戻る',exact:true})).toHaveText('');
  await page.setViewportSize({width:390,height:440});
  await expect(page.getByRole('log')).toHaveCount(0);
  await expect(page.locator('.visitor-caption .visitor-line')).toHaveAttribute('data-message-id', /.+/);
  const caption = await page.locator('.visitor-caption').boundingBox();
  expect(caption).not.toBeNull();
  expect(caption!.y + caption!.height).toBeLessThanOrEqual(440);
});

test('来訪者には現在の台詞だけを見せ、再入場後も送信済みの発言はDBに残す',async({page,request})=>{
  const survey=await seed(request);
  await page.goto(`/visit/${survey.id}`);await page.getByRole('button',{name:'はじめる',exact:true}).click();
  const text='展望台からの景色が良かったです。';
  const followup='ベンチ付近にゴミがありました。';
  const caption=page.locator('.visitor-caption .visitor-line');
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();
  await page.getByLabel('体験や感想',{exact:true}).fill(text);await page.getByRole('button',{name:'送る',exact:true}).click();
  await expect(page.getByLabel('体験や感想',{exact:true})).toHaveCount(0);
  const firstReply = await caption.getAttribute('data-message-id');
  expect(firstReply).toBeTruthy();
  await page.getByRole('button',{name:'文字で入力',exact:true}).click();
  await page.getByLabel('体験や感想',{exact:true}).fill(followup);
  await page.getByRole('button',{name:'送る',exact:true}).click();
  await expect(page.getByLabel('体験や感想',{exact:true})).toHaveCount(0);
  await expect(caption).toHaveCount(1);
  await expect(caption).not.toHaveAttribute('data-message-id',firstReply!);
  await expect(page.getByRole('log')).toHaveCount(0);
  await expect(page.getByText(text,{exact:true})).toHaveCount(0);
  const conversations=await(await request.get(`/api/conversations?survey_id=${survey.id}`)).json();const original=conversations[0];
  await page.evaluate(({key,id})=>sessionStorage.setItem(key,id),{key:`rdp-active-visitor:${survey.id}`,id:original.id});
  await page.reload();
  await expect(page.getByRole('button',{name:'はじめる',exact:true})).toBeVisible();
  await expect(caption).not.toHaveAttribute('data-message-id',/.+/);
  await expect(page.getByRole('log')).toHaveCount(0);
  expect(await page.evaluate(key=>sessionStorage.getItem(key),`rdp-active-visitor:${survey.id}`)).toBeNull();
  const saved=await(await request.get(`/api/conversations/${original.id}`)).json();
  expect(saved.status).toBe('active');
  expect(saved.messages.filter((message:{role:string})=>message.role==='user').map((message:{text:string})=>message.text)).toEqual([text,followup]);
});

test('案内所の背景に台詞を重ねても、長い返答は人物を覆わずキーボードで全文を読める', async ({ page, request }) => {
  const survey = await seed(request);
  const ending = 'ここが返答の末尾です。';
  const longReply = '案内所から展望台へは、海側の通路に沿ってお進みください。'.repeat(24) + ending;
  await page.route('**/api/conversations/*/messages', async route => {
    const response = await route.fetch();
    const conversation = await response.json();
    conversation.messages.at(-1).text = longReply;
    await route.fulfill({ response, json: conversation });
  }, { times: 1 });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/visit/${survey.id}`);
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await page.getByLabel('体験や感想', { exact: true }).fill('展望台までの道が分かりにくかったです。');
  await page.getByRole('button', { name: '送る', exact: true }).click();

  const line = page.locator('.visitor-line');
  await expect(line).toContainText(ending);
  await expect(line).toHaveAttribute('tabindex', '0');
  const stage = await page.locator('.visitor-stage').boundingBox();
  const dock = await page.locator('.visitor-dock').boundingBox();
  const room = await page.locator('.visitor-room').boundingBox();
  const caption = await line.boundingBox();
  expect(dock!.y).toBeLessThan(stage!.y + stage!.height);
  expect(room!.y + room!.height).toBeGreaterThan(dock!.y + dock!.height);
  expect(caption!.y).toBeGreaterThan(stage!.y + stage!.height);
  await line.focus();
  await page.keyboard.press('End');
  await expect.poll(() => line.evaluate(element => element.scrollTop)).toBeGreaterThan(0);
});
