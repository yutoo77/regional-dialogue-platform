import { test, expect, type APIRequestContext } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import path from "node:path";

async function seed(request: APIRequestContext) {
  const survey = await (
    await request.post("/api/surveys", {
      data: {
        title: "架空・原文確認と保存の操作",
        purpose: "保存失敗時も入力を保持して声を確認する。",
        collection_targets: "景観・清掃・騒音と原文",
        reference_material: "",
      },
    })
  ).json();
  const schema = await (
    await request.post(`/api/surveys/${survey.id}/schema/propose`)
  ).json();
  expect(
    (await request.post(`/api/schemas/${schema.id}/confirm`)).ok(),
  ).toBeTruthy();
  const fixture = (await (await request.get("/api/demo/fixtures")).json()).find(
    (item: { id: string }) => item.id === "scenery_litter_noise",
  );
  let conversation = await (
    await request.post("/api/conversations", { data: { survey_id: survey.id } })
  ).json();
  for (const text of fixture.messages)
    conversation = await (
      await request.post(`/api/conversations/${conversation.id}/messages`, {
        data: { text },
      })
    ).json();
  conversation = await (
    await request.post(`/api/conversations/${conversation.id}/finish`)
  ).json();
  const cleaning = conversation.candidates.find(
    (candidate: { category: string }) => candidate.category === "清掃",
  );
  return { survey, conversation, cleaning };
}

test("保存して次へは成功後だけ進み、409と未保存の項目切替で下書きを失わない", async ({
  page,
  request,
}) => {
  const { survey, conversation, cleaning } = await seed(request);
  const noise = conversation.candidates.find((candidate: { category: string }) => candidate.category === "騒音");
  await page.setViewportSize({ width: 1440, height: 1000 });
  let rejected = false;
  await page.route(`**/api/candidates/${cleaning.id}`, async (route) => {
    if (route.request().method() === "PATCH" && !rejected) {
      rejected = true;
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({
          detail:
            "架空の409応答：ほかの更新が保存されています。入力を保持して確認してください。",
        }),
      });
    } else await route.continue();
  });
  await page.goto(
    `/admin/review?survey_id=${survey.id}&candidate_id=${cleaning.id}`,
  );
  await page.getByRole("button", { name: "修正する", exact: true }).click();
  await page.getByText("分類・確認状態", { exact: true }).click();
  const summary = page.getByRole("textbox", { name: "意見のまとめ", exact: true });
  await expect(summary).toHaveValue(cleaning.summary);
  await summary.fill("架空・ベンチ周辺の清掃を確認する");
  await page.getByRole("combobox", { name: "確認状態", exact: true }).selectOption("confirmed");
  await page
    .getByRole("textbox", { name: /確認メモ/ })
    .fill("原文と場所を照合した架空の操作。");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.locator("#review-candidate-" + noise.id).click();
  await expect(summary).toHaveValue("架空・ベンチ周辺の清掃を確認する");
  await expect(page.locator(".candidate-row.selected")).toHaveAttribute("id", "review-candidate-" + cleaning.id);
  await page
    .getByRole("button", { name: "保存して次へ", exact: true })
    .click();
  await expect(page.getByRole("alert")).toContainText("ほかの更新");
  const screenshots = process.env.RDP_SCREENSHOTS_DIR
    ? path.resolve(process.env.RDP_SCREENSHOTS_DIR)
    : path.resolve(
        import.meta.dirname,
        "../../.local/e2e-screens/review",
      );
  await mkdir(screenshots, { recursive: true });
  await page.getByRole("alert").scrollIntoViewIfNeeded();
  // Actual application at 100% viewport. Only the API's conflict response is mocked.
  await page.screenshot({
    path: path.join(screenshots, "17-review-conflict.png"),
    fullPage: false,
  });
  await expect(summary).toHaveValue("架空・ベンチ周辺の清掃を確認する");
  await expect(page.getByRole("textbox", { name: /確認メモ/ })).toHaveValue(
    "原文と場所を照合した架空の操作。",
  );
  await expect(page.locator(".candidate-row.selected")).toHaveAttribute("id", "review-candidate-" + cleaning.id);
  await page
    .getByRole("button", { name: "保存して次へ", exact: true })
    .click();
  await expect(page.locator(".candidate-row.selected")).toHaveAttribute("id", "review-candidate-" + noise.id);
  const saved = (
    await (await request.get(`/api/candidates?survey_id=${survey.id}`)).json()
  ).find((candidate: { id: string }) => candidate.id === cleaning.id);
  expect(saved.status).toBe("confirmed");
  expect(saved.summary).toBe("架空・ベンチ周辺の清掃を確認する");
  expect(saved.history).toHaveLength(1);
});

test("親メニュー・履歴移動・実beforeunloadで未保存の要約とメモを保護する", async ({
  page,
  request,
}) => {
  const dialogTypes: string[] = [];
  page.on("dialog", dialog => dialogTypes.push(dialog.type()));
  const { survey, cleaning } = await seed(request);
  await page.goto(`/admin?survey_id=${survey.id}`);
  await expect(
    page.getByRole("heading", { name: "意見", exact: true }),
  ).toBeVisible();
  const more = page.getByRole("button", { name: "職員メニューの詳細" });
  await more.focus();
  await more.press("Enter");
  await expect(more).toHaveAttribute("aria-expanded", "true");
  await more.press("Escape");
  await expect(more).toBeFocused();
  await expect(more).toHaveAttribute("aria-expanded", "false");
  await more.click();
  await page.getByRole("region", { name: "職員メニューの詳細" })
    .getByRole("button", { name: "届いた声", exact: true }).click();
  await expect(page).toHaveURL(/\/admin\/review\?/);
  await page
    .locator(".candidate-row")
    .filter({ hasText: cleaning.summary })
    .click();
  await page.getByRole("button", { name: "修正する", exact: true }).click();
  await page.getByText("分類・確認状態", { exact: true }).click();
  const summary = page.getByRole("textbox", { name: "意見のまとめ", exact: true });
  const memo = page.getByRole("textbox", { name: /確認メモ/ });
  await summary.fill("画面を移動する前の未保存の要約");
  await memo.fill("破棄しない限り残す確認メモ");
  const reviewUrl = page.url();

  page.once("dialog", (dialog) => dialog.dismiss());
  await page
    .locator("nav")
    .getByRole("button", { name: "意見", exact: true })
    .click();
  await expect(page).toHaveURL(reviewUrl);
  await expect(summary).toHaveValue("画面を移動する前の未保存の要約");
  await expect(memo).toHaveValue("破棄しない限り残す確認メモ");

  // This invokes the browser's real unload handling; it is not a dispatched proxy event.
  const leaving = page.waitForEvent("dialog");
  await page.close({ runBeforeUnload: true });
  const unload = await leaving;
  expect(unload.type()).toBe("beforeunload");
  await unload.dismiss();
  expect(page.isClosed()).toBe(false);
  await expect(summary).toHaveValue("画面を移動する前の未保存の要約");
  await expect(memo).toHaveValue("破棄しない限り残す確認メモ");

  const cancelBack = page.waitForEvent("dialog");
  const cancelledNavigation = page.goBack();
  await (await cancelBack).dismiss();
  await cancelledNavigation;
  expect(dialogTypes).toEqual(["confirm", "beforeunload", "confirm"]);
  await expect(page).toHaveURL(reviewUrl);
  await expect(summary).toHaveValue("画面を移動する前の未保存の要約");
  await expect(memo).toHaveValue("破棄しない限り残す確認メモ");

  const acceptBack = page.waitForEvent("dialog");
  const acceptedNavigation = page.goBack();
  await (await acceptBack).accept();
  await acceptedNavigation;
  expect(dialogTypes).toEqual(["confirm", "beforeunload", "confirm", "confirm"]);
  await expect(
    page.getByRole("heading", { name: "意見", exact: true }),
  ).toBeVisible();
  await expect(page).toHaveURL(`/admin?survey_id=${survey.id}`);
});

test("保存済みだが一覧更新に失敗した場合は入力と改訂を保持し、再保存を重複させない", async ({
  page,
  request,
}) => {
  const { survey, cleaning } = await seed(request);
  let patches = 0,
    failRefresh = true;
  await page.route("**/api/candidates**", async (route) => {
    const method = route.request().method();
    if (method === "PATCH") patches += 1;
    if (method === "GET" && patches && failRefresh) {
      failRefresh = false;
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "架空の一覧読込失敗" }),
      });
    } else await route.continue();
  });
  await page.goto(
    `/admin/review?survey_id=${survey.id}&candidate_id=${cleaning.id}`,
  );
  await page.getByRole("button", { name: "修正する", exact: true }).click();
  await page.getByText("分類・確認状態", { exact: true }).click();
  const summary = page.getByRole("textbox", { name: "意見のまとめ", exact: true });
  await expect(summary).toHaveValue(cleaning.summary);
  await summary.fill("架空・保存できた清掃の声");
  await page.getByRole("combobox", { name: "確認状態", exact: true }).selectOption("confirmed");
  await page
    .getByRole("textbox", { name: /確認メモ/ })
    .fill("一覧更新失敗時の入力保持。");
  await page
    .getByRole("button", { name: "保存して次へ", exact: true })
    .click();
  await expect(page.getByRole("alert")).toContainText("保存は完了しましたが");
  await expect(summary).toHaveValue("架空・保存できた清掃の声");
  await expect(page.getByRole("textbox", { name: /確認メモ/ })).toHaveValue(
    "一覧更新失敗時の入力保持。",
  );
  await expect(
    page.getByRole("button", { name: "保存して次へ", exact: true }),
  ).toBeDisabled();
  await expect(page.locator(".candidate-row.selected")).toHaveAttribute("id", "review-candidate-" + cleaning.id);
  expect(patches).toBe(1);
  await page
    .getByRole("button", { name: "一覧を再読み込み", exact: true })
    .click();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(summary).toHaveValue("架空・保存できた清掃の声");
  await expect(page.getByRole("textbox", { name: /確認メモ/ })).toHaveValue("");
  await expect(page.getByRole("combobox", { name: "確認状態", exact: true })).toHaveValue("confirmed");
  expect(patches).toBe(1);
});

test("別の保存との競合は編集を保持し、明示確認後にだけ最新データへ戻す", async ({
  page,
  request,
}) => {
  const { survey, cleaning } = await seed(request);
  await page.goto(
    `/admin/review?survey_id=${survey.id}&candidate_id=${cleaning.id}`,
  );
  await page.getByRole("button", { name: "修正する", exact: true }).click();
  await page.getByText("分類・確認状態", { exact: true }).click();
  const summary = page.getByRole("textbox", { name: "意見のまとめ", exact: true });
  await expect(summary).toHaveValue(cleaning.summary);
  await summary.fill("手元で編集中の要約");
  await page.getByRole("textbox", { name: /確認メモ/ }).fill("手元の確認メモ");
  expect(
    (
      await request.patch(`/api/candidates/${cleaning.id}`, {
        data: {
          status: "pending",
          summary: "別の保存で更新された要約",
          expected_revision: cleaning.revision,
          note: "架空の別担当者更新",
        },
      })
    ).ok(),
  ).toBeTruthy();
  await page.getByRole("combobox", { name: "確認状態", exact: true }).selectOption("confirmed");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("ほかの更新");
  await expect(summary).toHaveValue("手元で編集中の要約");
  page.once("dialog", (dialog) => dialog.dismiss());
  await page
    .getByRole("button", {
      name: "入力を破棄して最新の内容を読み込む",
      exact: true,
    })
    .click();
  await expect(summary).toHaveValue("手元で編集中の要約");
  page.once("dialog", (dialog) => dialog.accept());
  await page
    .getByRole("button", {
      name: "入力を破棄して最新の内容を読み込む",
      exact: true,
    })
    .click();
  await expect(summary).toHaveValue("別の保存で更新された要約");
  await expect(page.getByRole("textbox", { name: /確認メモ/ })).toHaveValue("");
});

test("狭い画面でも原文を読んで絞り込みを保った一覧の同じ声へ戻る", async ({
  page,
  request,
}) => {
  const { survey, cleaning } = await seed(request);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/admin/review?survey_id=${survey.id}`);
  await expect(page.getByLabel("確認状態で絞り込み")).toBeHidden();
  await page.getByText("絞り込み", { exact: true }).click();
  await page.getByLabel("話題で絞り込み").selectOption("清掃");
  await page.getByLabel("場所で絞り込み").fill("ベンチ");
  const row = page.locator(`#review-candidate-${cleaning.id}`);
  await row.click();
  await expect(page.getByRole("heading", { name: "意見の詳細", exact: true })).toBeFocused();
  await page.getByRole("button", { name:"来訪者の発言", exact:true }).click();
  await expect(page.locator("mark")).toBeVisible();
  await expect(page.locator("mark")).toContainText("ゴミ");
  await expect(page.getByRole("textbox", { name: "意見のまとめ", exact: true })).toHaveCount(0);
  await expect(row).toBeHidden();
  await expect(page).toHaveURL(new RegExp(`candidate_id=${cleaning.id}`));
  await page.getByRole("button", { name: "一覧へ戻る", exact: true }).click();
  await expect(row).toBeFocused();
  await expect(page.getByLabel("話題で絞り込み")).toHaveValue("清掃");
  await expect(page.getByLabel("場所で絞り込み")).toHaveValue("ベンチ");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.reload();
  await expect(row).toBeVisible();
  await expect(page.getByLabel("場所で絞り込み")).toHaveValue("ベンチ");
});

test("意見一覧から訂正だけを開き、入力を守ってから元の条件へ戻る", async ({ page, request }) => {
  const { survey, cleaning } = await seed(request);
  const back = new URLSearchParams({ survey_id: survey.id, q: "清掃" });
  const destination = `/admin/results?${back}`;
  const params = new URLSearchParams({
    survey_id: survey.id,
    candidate_id: cleaning.id,
    return_to: destination,
    edit: "1",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/admin/review?${params}`);
  const detail = page.getByRole("region", { name: "意見の詳細" });
  const summary = detail.getByRole("textbox", { name: "意見のまとめ", exact: true });
  await expect(summary).toBeFocused();
  await expect(detail.locator("mark")).toHaveCount(0);
  const save = detail.getByRole("button", { name: "保存", exact: true });
  const status = detail.getByRole("combobox", { name: "確認状態", exact: true });
  await expect(save).toBeDisabled();
  await expect(status).toBeHidden();
  await detail.getByText("分類・確認状態", {exact:true}).click();
  await expect(status).toHaveValue("pending");
  await status.selectOption("on_hold");
  await expect(detail.getByText("保留の意見は集計から外れます。", { exact: true })).toBeVisible();
  await expect(save).toBeEnabled();
  await status.selectOption("pending");
  await expect(save).toBeDisabled();
  await expect(page.getByRole("region", { name: "意見の一覧" })).toHaveCount(0);
  await summary.fill("架空・ベンチ付近でゴミを見かけた");
  await detail.getByRole("button", { name: "来訪者の発言", exact: true }).click();
  await expect(detail.getByRole("heading", {name:"来訪者の発言"})).toBeFocused();
  await expect(detail.locator("mark")).toContainText("ゴミ");
  await expect(detail.locator("mark")).toBeVisible();
  await detail.getByRole("button", { name: "修正欄に戻る", exact: true }).click();
  await expect(summary).toBeFocused();
  await expect(summary).toHaveValue("架空・ベンチ付近でゴミを見かけた");
  page.once("dialog", dialog => dialog.dismiss());
  await page.getByRole("link", { name: "意見一覧へ戻る", exact: true }).click();
  await expect(summary).toHaveValue("架空・ベンチ付近でゴミを見かけた");
  await save.click();
  await expect(detail.getByRole("button", { name: "修正する", exact: true })).toBeFocused();
  await expect(detail.getByRole("textbox", { name: "意見のまとめ", exact: true })).toHaveCount(0);
  await expect(detail.locator(".review-summary-meta")).toContainText("職員による修正");
  await expect(detail.locator(".review-summary-meta")).not.toContainText("未確認");
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL(new URL(destination, page.url()).href);
});

test("ノートPCの修正画面では、スクロールせずに保存とキャンセルを選べる", async ({ page, request }) => {
  const { survey, cleaning } = await seed(request);
  const back = new URLSearchParams({ survey_id: survey.id });
  const params = new URLSearchParams({
    survey_id: survey.id,
    candidate_id: cleaning.id,
    return_to: "/admin/results?" + back,
    edit: "1",
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto("/admin/review?" + params);

  const detail = page.getByRole("region", { name: "意見の詳細" });
  const summary = detail.getByRole("textbox", { name: "意見のまとめ", exact: true });
  await expect(summary).toBeFocused();
  await expect(detail.getByRole("button", { name: "保存", exact: true })).toBeInViewport({ ratio: 0.99 });
  await expect(detail.getByRole("button", { name: "キャンセル", exact: true })).toBeInViewport({ ratio: 0.99 });
  await expect(detail.locator(".review-confirmation-points")).not.toHaveAttribute("open", "");
  await expect(detail.locator(".source-column")).toHaveCount(0);
  await detail.getByRole("button", {name:"来訪者の発言", exact:true}).click();
  await expect(detail.locator(".source-column mark").first()).toBeVisible();
  await expect(detail.locator(".source-column")).not.toContainText(/発言\s*\d/);
  const transcript = detail.getByRole("button", { name: "会話の全文", exact: true });
  await transcript.focus();
  await transcript.press("Enter");
  await expect(detail.getByRole("button", { name: "引用に戻る" })).toHaveAttribute("aria-expanded", "true");
  await expect(detail.getByRole("heading", { name: "会話の全文", exact: true })).toBeVisible();
  await expect(detail.locator(".source-message.assistant").first()).toBeVisible();
  await detail.getByRole("button", { name: "引用に戻る" }).press("Space");
  await expect(transcript).toHaveAttribute("aria-expanded", "false");
  await expect(detail.locator(".source-message.assistant")).toHaveCount(0);
});
