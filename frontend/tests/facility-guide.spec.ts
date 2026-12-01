import { expect, test, type Page } from "@playwright/test";

const survey = {
  id: "survey-fictional", facility_id: "fictional-park", title: "架空・みはらし公園の調査",
  active_schema_id: "schema-demo", schemas: [],
};
const guide = {
  facility_id: "fictional-park", facility_name: "架空・みはらし公園",
  revision: 0, updated_at: null as string | null,
  profile: {
    id: "shizuku", version: 1, display_name: "しずくちゃん", character_description: "架空施設の案内役",
    personality: ["穏やか"], speech_style: "短い丁寧語", acknowledgements: { received: [], declined: [] },
    fictional_backstory: "", fictional_memories: [], opening_text: null,
  },
  presentation: {
    voice_mode: "device", speaker_id: null, background: "coastal", vrm_mode: "device", asset_id: null,
  },
  assets: [{ id: "licensed-model", label: "検証用モデル" }],
};

async function staff(page: Page, role: "viewer" | "editor" | "admin") {
  await page.route("**/api/health", route => route.fulfill({
    json: { ai_mode: "demo", generation_enabled: true, auth_required: true },
  }));
  await page.route("**/api/auth/session", route => route.fulfill({ json: {
    csrf_token: "test-token",
    account: {
      id: "test-" + role, username: role, display_name: "試験職員", role,
      facility_id: guide.facility_id, facility_name: guide.facility_name,
    },
  } }));
  await page.route("**/api/surveys", route => route.fulfill({ json: [survey] }));
}

test("管理者は案内役の設定を保存し、来訪者画面の確認と過去の版の利用ができる", async ({ page }) => {
  await staff(page, "admin");
  await page.route("**/api/speech/status", route => route.fulfill({ json: { voicevox: {
    available: true, voices: [{ id: 3, name: "試験話者", style: "ノーマル", credit: "検証用クレジット", terms_url: "" }],
  } } }));
  let savedGuide = { ...guide, revision: 1, profile: { ...guide.profile, version: 2 } };
  let saves = 0;
  let previews = 0;
  const tuning = { speed: 1.05, pitch: 0.01, intonation: 0.95 };
  await page.route("**/api/speech/synthesize", route => {
    expect(route.request().postDataJSON()).toEqual({
      text: "こんにちは、今日はあなたのお話を聞かせてください。", speaker_id: 3, ...tuning,
    });
    previews += 1;
    return route.fulfill({ status: 503, json: { detail: "試聴の確認用エラー" } });
  });
  await page.route("**/api/staff/visitor-guide", async route => {
    if (route.request().method() === "GET") return route.fulfill({ json: savedGuide });
    expect(route.request().headers()["x-rdp-csrf"]).toBe("test-token");
    const data = route.request().postDataJSON();
    expect(data.expected_revision).toBe(1);
    expect(data.profile.display_name).toBe("つむぎ");
    expect(data.profile.fictional_memories).toEqual(["森を散歩するのが好き"]);
    expect(data.profile).not.toHaveProperty("version");
    expect(data.presentation).toEqual({
      voice_mode: "voicevox", speaker_id: 3, background: "neutral", vrm_mode: "asset", asset_id: "licensed-model",
      voice_tuning: tuning,
    });
    savedGuide = { ...guide, revision: 2, profile: { ...data.profile, version: 3 }, presentation: data.presentation };
    saves += 1;
    return route.fulfill({ json: savedGuide });
  });
  await page.route("**/api/staff/visitor-guide/versions", route => route.fulfill({ json: { versions: [
    { ...guide, revision: 2, profile: { ...guide.profile, display_name: "つむぎ", version: 3 } },
    { ...guide, revision: 1, profile: { ...guide.profile, version: 2 } },
  ] } }));
  await page.goto("/admin/guide");
  await expect(page.getByRole("heading", { name: "案内役の設定" })).toBeVisible();
  const basic = page.getByRole("region", { name: "案内役の基本設定" });
  const appearance = page.getByRole("region", { name: "声と見た目" });
  await expect(basic.getByText("しずくちゃん", { exact: true })).toBeVisible();
  await expect(basic.getByRole("textbox")).toHaveCount(0);
  await expect(appearance.getByRole("combobox")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "架空の思い出" })).toHaveCount(0);
  const preview = page.getByRole("link", { name: "来訪者画面で確認" });
  await expect(preview).toHaveAttribute("href", "/visit/" + survey.id);
  await expect(preview).toHaveAttribute("target", "_blank");
  await basic.getByRole("button", { name: "基本設定を編集" }).press("Enter");
  await page.getByRole("textbox", { name: "案内役の名前" }).fill("つむぎ");
  await basic.getByRole("button", { name: "基本設定の編集欄を閉じる" }).click();
  await expect(basic.getByText("つむぎ", { exact: true })).toBeVisible();
  await expect(page.getByText(/来訪者画面では保存済みの設定/)).toBeVisible();
  await page.getByText("相づちと架空の設定", { exact: true }).click();
  await page.getByRole("textbox", { name: "架空の思い出" }).fill("森を散歩するのが好き");
  const editAppearance = appearance.getByRole("button", { name: "声と見た目を編集" });
  const closeAppearance = appearance.getByRole("button", { name: "声と見た目の編集欄を閉じる" });
  const hint = page.locator(".staff-tool-hint");
  await editAppearance.hover();
  await expect(hint).toHaveText("編集");
  await editAppearance.click();
  await appearance.getByRole("heading").hover();
  await closeAppearance.hover();
  await expect(hint).toHaveText("閉じる");
  await expect(basic.getByRole("textbox")).toHaveCount(0);
  await expect(appearance.getByText("声の調整", { exact: true })).toHaveCount(0);
  await page.getByRole("combobox", { name: "読み上げ" }).selectOption("voicevox");
  await page.getByRole("combobox", { name: "VOICEVOXの声" }).selectOption("3");
  await expect(appearance.getByText("検証用クレジット", { exact: true })).toHaveCount(0);
  const tuningDetails = appearance.getByText("声の調整", { exact: true });
  await expect(appearance.getByRole("slider")).toHaveCount(0);
  await tuningDetails.click();
  const speed = appearance.getByRole("slider", { name: "速さ" });
  const pitch = appearance.getByRole("slider", { name: "高さ" });
  const intonation = appearance.getByRole("slider", { name: "抑揚" });
  const reset = appearance.getByRole("button", { name: "リセット" });
  await expect(speed).toHaveValue("1");
  await expect(pitch).toHaveValue("0");
  await expect(intonation).toHaveValue("1");
  await expect(reset).toBeDisabled();
  await speed.press("ArrowRight");
  await expect(speed).toHaveValue("1.05");
  await expect(speed).toHaveAttribute("aria-valuetext", "1.05倍");
  await expect(appearance.getByText("×1.05", { exact: true })).toBeVisible();
  await reset.hover();
  await expect(hint).toHaveText("リセット");
  await reset.click();
  await expect(speed).toHaveValue("1");
  await speed.press("ArrowRight");
  await pitch.press("ArrowRight");
  await intonation.press("ArrowLeft");
  await expect(appearance.getByText("+0.01", { exact: true })).toBeVisible();
  await expect(appearance.getByText("×0.95", { exact: true })).toBeVisible();
  const sample = appearance.getByRole("button", { name: "試聴", exact: true });
  await sample.hover();
  await expect(hint).toHaveText("試聴");
  await sample.click();
  await expect(appearance.getByRole("alert")).toHaveText("試聴の確認用エラー");
  expect(previews).toBe(1);
  expect(saves).toBe(0);
  await page.getByRole("combobox", { name: "背景" }).selectOption("neutral");
  await page.getByRole("combobox", { name: "案内役の表示" }).selectOption("asset");
  await page.getByRole("combobox", { name: "VRMモデル" }).selectOption("licensed-model");
  await page.getByRole("button", { name: "設定を保存" }).click();
  await expect(page.getByText(/版 2 を保存しました/)).toBeVisible();
  await expect(page.getByRole("button", { name: "設定を保存" })).toHaveCount(0);
  await expect(appearance.getByText("試験話者／ノーマル")).toBeVisible();
  await page.reload();
  await expect(basic.getByText("つむぎ", { exact: true })).toBeVisible();
  await expect(appearance.getByText("検証用モデル", { exact: true })).toBeVisible();
  await editAppearance.click();
  await tuningDetails.click();
  await expect(speed).toHaveValue("1.05");
  await expect(pitch).toHaveValue("0.01");
  await expect(intonation).toHaveValue("0.95");
  await closeAppearance.click();
  expect(saves).toBe(1);
  await page.getByText("保存した版", { exact: true }).click();
  const version = page.getByRole("combobox", { name: "表示する版" });
  const restore = page.getByRole("button", { name: "この版で編集" });
  await version.selectOption("2");
  await expect(restore).toBeDisabled();
  await version.selectOption("1");
  await restore.click();
  await expect(basic.getByText("しずくちゃん", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "設定を保存" })).toBeEnabled();
  await expect(page.getByText(/内容を読み込みました/)).toBeVisible();
  for (const size of [{ width: 1440, height: 900 }, { width: 820, height: 1180 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(size);
    await expect(basic.getByText("しずくちゃん", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  }
});

test("保存が競合しても入力を保持し、明示的な確認後に最新の版を開く", async ({ page }) => {
  await staff(page, "admin");
  let revision = 0;
  await page.route("**/api/staff/visitor-guide", async route => {
    if (route.request().method() === "PUT") {
      revision = 1;
      return route.fulfill({ status: 409, json: { detail: "競合" } });
    }
    await route.fulfill({ json: { ...guide, revision,
      profile: { ...guide.profile, display_name: revision ? "別の管理者の設定" : "しずくちゃん", version: revision + 1 },
    } });
  });
  await page.goto("/admin/guide");
  await page.getByRole("button", { name: "基本設定を編集" }).click();
  const name = page.getByRole("textbox", { name: "案内役の名前" });
  await name.fill("編集中の設定");
  await page.getByRole("button", { name: "設定を保存" }).click();
  await expect(page.getByRole("alert")).toContainText("別の管理者");
  await expect(name).toHaveValue("編集中の設定");
  await expect(page.getByRole("button", { name: "設定を保存" })).toBeDisabled();
  const latest = page.getByRole("button", { name: "最新の設定を開く" });
  page.once("dialog", dialog => dialog.dismiss());
  await latest.click();
  await expect(name).toHaveValue("編集中の設定");
  page.once("dialog", dialog => dialog.accept());
  await latest.click();
  await expect(page.getByRole("region", { name: "案内役の基本設定" }).getByText("別の管理者の設定")).toBeVisible();
  await expect(name).toHaveCount(0);
});

test("対話AIで対応する推論強度と検索方式を独立して保存できる", async ({ page }) => {
  await staff(page, "admin");
  const dialogueOptions = [
    { model: "gpt-6-luna", label: "GPT-6 Luna", reasoning_efforts: ["none", "low", "medium", "high"] },
    { model: "gpt-6.2-sol", label: "GPT-6.2 Sol", reasoning_efforts: ["low", "medium", "high"] },
  ];
  let saved = { ...guide, dialogue_options: dialogueOptions, dialogue_settings: null as { model: string; reasoning_effort: string } | null,
    knowledge_search: null as string | null, knowledge_search_default: "hybrid" };
  await page.route("**/api/staff/visitor-guide", async route => {
    if (route.request().method() === "PUT") {
      const data = route.request().postDataJSON();
      expect(data.expected_revision).toBe(saved.revision);
      saved = { ...saved, revision: saved.revision + 1, dialogue_settings: data.dialogue_settings, knowledge_search: data.knowledge_search };
    }
    return route.fulfill({ json: saved });
  });

  await page.goto("/admin/guide");
  await page.getByText("対話AI", { exact: true }).click();
  const model = page.getByRole("combobox", { name: "対話モデル" });
  const effort = page.getByRole("combobox", { name: "推論強度" });
  const search = page.getByRole("combobox", { name: "検索方式" });
  await expect(model).toHaveValue("");
  await expect(effort).toHaveCount(0);
  await expect(search.locator("option:checked")).toHaveText("起動設定に従う（Hybrid RAG）");
  await model.selectOption("gpt-6-luna");
  await effort.selectOption("none");
  await model.selectOption("gpt-6.2-sol");
  await expect(effort).toHaveValue("low");
  await expect(effort.locator('option[value="none"]')).toHaveCount(0);
  await effort.selectOption("medium");
  await search.selectOption("agentic");
  await page.getByRole("button", { name: "設定を保存" }).click();
  await expect(page.getByRole("status")).toContainText("次に始まる会話から反映");
  expect(saved.dialogue_settings).toEqual({ model: "gpt-6.2-sol", reasoning_effort: "medium" });
  expect(saved.knowledge_search).toBe("agentic");
  await page.reload();
  await page.getByText("対話AI", { exact: true }).click();
  await expect(model).toHaveValue("gpt-6.2-sol");
  await expect(effort).toHaveValue("medium");
  await expect(search).toHaveValue("agentic");
  await model.selectOption("");
  await page.getByRole("button", { name: "設定を保存" }).click();
  await expect(page.getByRole("status")).toContainText("版 2 を保存");
  expect(saved.dialogue_settings).toBeNull();
  expect(saved.knowledge_search).toBe("agentic");
  await search.selectOption("hybrid");
  await page.getByRole("button", { name: "設定を保存" }).click();
  await expect(page.getByRole("status")).toContainText("版 3 を保存");
  expect(saved.knowledge_search).toBe("hybrid");
});

for (const role of ["viewer", "editor"] as const) {
  test(role + "からは案内役の管理項目や管理APIを開かない", async ({ page }) => {
    await staff(page, role);
    let requests = 0;
    await page.route("**/api/staff/visitor-guide**", route => {
      requests += 1;
      return route.fulfill({ status: 403, json: { detail: "権限がありません" } });
    });
    await page.goto("/admin/guide");
    await expect(page.getByRole("heading", { name: "この操作には管理者権限が必要です" })).toBeVisible();
    await expect(page.getByRole("textbox", { name: "案内役の名前" })).toHaveCount(0);
    await page.getByRole("button", { name: "職員メニューの詳細" }).click();
    await expect(page.getByRole("button", { name: "案内役の設定" })).toHaveCount(0);
    expect(requests).toBe(0);
  });
}
