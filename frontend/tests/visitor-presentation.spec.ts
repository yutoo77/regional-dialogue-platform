import { expect, test } from '@playwright/test';
import type { VisitorCharacter } from '../src/api';
import { syntheticVRM } from './support/syntheticVRM';

test('明示同意を求める施設では開始前に説明を読み、来訪者が替わると確認を取り直す', async ({ page, request }) => {
  const seed = await request.post('/api/projects/start', { data: { title: '架空・会話の利用確認', purpose: '利用開始時の説明を確認する' } });
  expect(seed.ok()).toBeTruthy();
  const { id } = await seed.json();
  await page.route('**/api/health', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), ai_mode: 'llm', visitor_consent_required: true } });
  });
  await page.goto(`/visit/${id}`);
  const start = page.getByRole('button', { name: 'はじめる', exact: true });
  const consent = page.getByRole('checkbox', { name: '会話の利用について確認し、同意します' });
  await expect(page.locator('#visitor-save-notice')).toContainText('発言を外部AIに送ります。');
  await expect(consent).not.toBeChecked();
  await expect(start).toBeDisabled();
  await consent.check();
  const submission = page.waitForRequest(outgoing => new URL(outgoing.url()).pathname === '/api/conversations' && outgoing.method() === 'POST');
  await start.click();
  expect((await submission).postDataJSON()).toEqual({ survey_id: id, consent_accepted: true });
  await page.getByRole('button', { name: '最初に戻る', exact: true }).click();
  await expect(consent).not.toBeChecked();
  await expect(start).toBeDisabled();
});

test('公開一覧が空でも招待URLは単独で開き、存在しない招待では一覧を表示しない', async ({ page }) => {
  const directId = 'survey-invitation-only';
  const title = '架空・招待限定の案内所';
  const requested: string[] = [];
  await page.route('**/api/health', route => route.fulfill({
    json: { auth_required: true, ai_mode: 'llm', generation_enabled: true },
  }));
  await page.route('**/api/visitor/fixtures', route => route.fulfill({ json: [] }));
  await page.route('**/api/visitor/surveys**', route => {
    const path = new URL(route.request().url()).pathname;
    requested.push(path);
    if (path === '/api/visitor/surveys') return route.fulfill({ json: [] });
    if (path === '/api/visitor/surveys/' + directId) return route.fulfill({
      json: { id: directId, title, active_schema_id: 'schema-invitation' },
    });
    return route.fulfill({ status: 404, json: { detail: '招待が見つかりません。' } });
  });

  await page.goto('/visit/' + directId);
  await expect(page.getByRole('heading', { name: title })).toBeVisible();
  const start = page.getByRole('button', { name: 'はじめる', exact: true });
  await expect(start).toBeEnabled();
  await expect(start).toHaveAccessibleDescription(/発言を外部AIに送ります/);
  await expect(page.getByText(/発言を外部AIに送ります/)).toBeVisible();
  await expect(page.getByLabel('ヒアリングする調査')).toHaveCount(0);
  expect(requested).toEqual(['/api/visitor/surveys/' + directId]);

  await page.goto('/visit/survey-missing');
  await expect(page.getByText(/招待URLをご確認ください/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'はじめる', exact: true })).toBeDisabled();
  expect(requested).toEqual(['/api/visitor/surveys/' + directId, '/api/visitor/surveys/survey-missing']);

  await page.goto('/visit');
  await expect(page.getByText(/現在、公開中のヒアリングはありません/)).toBeVisible();
  await expect(page.getByRole('button', { name: 'はじめる', exact: true })).toBeDisabled();
  expect(requested.at(-1)).toEqual('/api/visitor/surveys');
});

test('会話開始の拒否で中継のHTTP番号とRDPのエラー理由を区別して表示する', async ({ page }) => {
  const surveyId = 'survey-remote-preview';
  await page.route('**/api/health', route => route.fulfill({
    json: { auth_required: true, ai_mode: 'demo', generation_enabled: true },
  }));
  await page.route('**/api/visitor/fixtures', route => route.fulfill({ json: [] }));
  await page.route('**/api/visitor/surveys/' + surveyId, route => route.fulfill({
    json: { id: surveyId, title: '架空の遠隔案内所', active_schema_id: 'schema-remote' },
  }));

  let proxyRejected = true;
  await page.route('**/api/visitor/conversations', route => proxyRejected
    ? route.fulfill({ status: 401, contentType: 'text/plain', body: 'Unauthorized' })
    : route.fulfill({ status: 403, json: { detail: '同じRDP画面から操作してください。' } }));

  await page.goto('/visit/' + surveyId);
  const start = page.getByRole('button', { name: 'はじめる', exact: true });
  const alert = page.getByRole('alert');
  await start.click();
  await expect(alert).toContainText('接続の認証を確認できませんでした。（HTTP 401）');
  await expect(alert).not.toContainText('Unauthorized');
  proxyRejected = false;
  await start.click();
  await expect(alert).toContainText('同じRDP画面から操作してください。');
});

test('施設の案内役と表示を切り替え、会話中は受付時の設定を使う', async ({ page, request }) => {
  const create = async (title: string) => {
    const response = await request.post('/api/projects/start', { data: { title, purpose: '架空施設の案内役を確認する' } });
    expect(response.ok()).toBeTruthy();
    return (await response.json()).id as string;
  };
  const coastalId = await create('架空・海辺の案内所');
  const neutralId = await create('架空・まちの資料室');
  const assetPath = `/api/visitor/surveys/${neutralId}/guide-assets/approved_model`;
  const tuning = { speed: 1.15, pitch: -0.03, intonation: 1.2 };
  const coastal: VisitorCharacter = { display_name: 'しずくちゃん', opening_text: 'こんにちは。海辺のご感想を聞かせてください。' };
  const neutral: VisitorCharacter = {
    display_name: 'あかりさん', opening_text: 'こんにちは。資料室での体験を教えてください。',
    presentation: { background: 'neutral', vrm_mode: 'asset', asset_url: assetPath, voice_mode: 'voicevox', speaker_id: 17, voice_tuning: tuning },
  };
  const next: VisitorCharacter = {
    display_name: 'ひかりさん', opening_text: 'こんにちは。資料室へようこそ。',
    presentation: { background: 'coastal', vrm_mode: 'guide', voice_mode: 'browser' },
  };
  let surveyCharacter = neutral;
  let assetRequests = 0;
  let selectedSynthesis: (typeof tuning & { speaker_id: number }) | undefined;
  let browserSpeechRequests = 0;
  await page.route('**/api/surveys', async route => {
    const response = await route.fetch();
    const surveys = await response.json();
    await route.fulfill({ response, json: surveys.map((survey: {id: string}) => ({
      ...survey, character: survey.id === coastalId ? coastal : surveyCharacter,
    })) });
  });
  await page.route('**/guide-assets/**', async route => {
    expect(new URL(route.request().url()).pathname).toBe(assetPath);
    assetRequests += 1;
    await route.fulfill({ contentType: 'model/gltf-binary', body: syntheticVRM() });
  });
  await page.route('**/api/speech/status', route => route.fulfill({
    json: { voicevox: { available: true, voices: [{ id: 17, name: '試験音声', style: '標準', credit: '試験音声' }] }, local_stt: { available: false } },
  }));
  await page.route('**/api/speech/synthesize', route => {
    selectedSynthesis = route.request().postDataJSON();
    return route.fulfill({ status: 503, json: { detail: '試験用の音声エラー' } });
  });
  await page.exposeFunction('recordBrowserSpeech', () => { browserSpeechRequests += 1; });
  await page.addInitScript(() => {
    const callback = (window as unknown as { recordBrowserSpeech: () => void }).recordBrowserSpeech;
    window.speechSynthesis.speak = utterance => {
      callback();
      window.setTimeout(() => {
        utterance.onstart?.(new SpeechSynthesisEvent('start', { utterance }));
        utterance.onend?.(new SpeechSynthesisEvent('end', { utterance }));
      }, 0);
    };
  });
  let conversationCharacter: VisitorCharacter;
  await page.route(/\/api\/conversations(?:\/[^/?]+\/messages)?$/, async route => {
    if (route.request().method() !== 'POST') return route.continue();
    const response = await route.fetch();
    const conversation = await response.json();
    if (new URL(route.request().url()).pathname === '/api/conversations') conversationCharacter = structuredClone(surveyCharacter);
    const character = structuredClone(conversationCharacter);
    if (character.presentation?.vrm_mode === 'asset') {
      character.presentation.asset_url = assetPath + '?conversation_id=' + conversation.id;
    }
    await route.fulfill({ response, json: { ...conversation, character } });
  });

  await page.goto('/visit');
  const select = page.getByLabel('ヒアリングする調査');
  const caption = page.getByRole('region', { name: '現在の台詞' });
  await select.selectOption(coastalId);
  await expect(caption).toContainText(coastal.opening_text);
  await expect(page.locator('canvas[data-avatar-canvas="guide"]')).toBeVisible();
  await select.selectOption(neutralId);
  await expect(caption).toContainText(neutral.display_name);
  await expect(caption).toContainText(neutral.opening_text);
  await expect(page.locator('.visitor-room')).toHaveAttribute('data-background', 'neutral');
  await expect(page.locator('canvas[data-avatar-canvas="vrm"]')).toBeVisible();
  const about = page.locator('.visitor-about');
  const credit = about.getByText('独自テスト形状', { exact: false });
  await expect(credit).toBeHidden();
  const saveNotice = page.locator('#visitor-save-notice');
  await expect(saveNotice).toBeVisible();
  await expect(saveNotice).toContainText('施設の改善のため、送った発言を保存し、職員が読みます。');
  await expect(about.getByText('聞き取った文字は送る前に直せます。', { exact: false })).toBeHidden();
  await about.locator('summary').click();
  await expect(credit).toBeVisible();
  await expect(about.getByText('聞き取った文字は送る前に直せます。', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await expect(page.getByRole('button', { name: '文字で入力', exact: true })).toBeVisible();
  surveyCharacter = next;
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await page.getByRole('textbox', { name: '体験や感想', exact: true }).fill('資料をきれいに展示していました。');
  await page.getByRole('button', { name: '送る', exact: true }).click();
  await expect(caption).toContainText(neutral.display_name);
  await expect(page.locator('.visitor-room')).toHaveAttribute('data-background', 'neutral');
  await expect(page.locator('canvas[data-avatar-canvas="vrm"]')).toBeVisible();
  expect(assetRequests).toBe(1);
  await expect(page.getByLabel('読み上げの方式')).toHaveCount(0);
  await expect(page.getByLabel('端末のVRMファイル')).toHaveCount(0);
  await page.getByLabel('返答の音声', { exact: true }).click();
  await page.getByRole('button', { name: '直近の返答を読み上げる' }).click();
  await expect.poll(() => selectedSynthesis).toMatchObject({ speaker_id: 17, ...tuning });
  await expect.poll(() => browserSpeechRequests).toBeGreaterThan(0);
  await page.getByRole('button', { name: '終了', exact: true }).click();
  await page.getByRole('button', { name: '次の方へ' }).click();
  await expect(caption).toContainText(next.display_name);
  await expect(caption).toContainText(next.opening_text);
  await expect(page.locator('.visitor-room')).toHaveAttribute('data-background', 'coastal');
  await expect(page.locator('canvas[data-avatar-canvas="guide"]')).toBeVisible();
});

test('登録したVRMが使えない場合も標準ガイドと文字入力を使える', async ({ page, request }) => {
  const response = await request.post('/api/projects/start', { data: { title: '架空・標準ガイド試験', purpose: '人物表示と会話を確認する' } });
  const { id } = await response.json();
  const missing = `/api/visitor/surveys/${id}/guide-assets/missing_model`;
  await page.route('**/api/surveys', async route => {
    const result = await route.fetch();
    const data = await result.json();
    await route.fulfill({ response: result, json: data.map((survey: {id: string}) => ({
      ...survey, character: { display_name: '案内役', opening_text: 'こんにちは。', presentation: { background: 'neutral', vrm_mode: 'asset', asset_url: missing, voice_mode: 'browser' } },
    })) });
  });
  await page.route('**/guide-assets/missing_model', route => route.fulfill({ status: 404 }));
  await page.goto('/visit/' + id);
  await expect(page.getByText('標準ガイドでご案内します')).toBeVisible();
  await expect(page.locator('canvas[data-avatar-canvas="guide"]')).toBeVisible();
  await page.getByRole('button', { name: 'はじめる', exact: true }).click();
  await page.getByRole('button', { name: '文字で入力', exact: true }).click();
  await expect(page.getByRole('textbox', { name: '体験や感想', exact: true })).toBeVisible();
});
