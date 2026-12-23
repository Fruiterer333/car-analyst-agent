import { expect, test } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
const dir = resolve(process.env.DEMO_SCREENSHOTS || "test-results/screenshots");
test.beforeAll(() => mkdirSync(dir, { recursive: true }));
test("离线真实查询、实时状态、历史、澄清和错误", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const shot = (n: string) =>
    page.screenshot({ path: resolve(dir, n + ".png") });
  await page.goto("/");
  await expect(
    page
      .locator(".workspace-header-left")
      .getByText("离线演示", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "新建分析对话" }).click();
  await shot("01-home");
  await page.getByLabel("分析问题").fill("最近90天成交量前五的车型有哪些？");
  await page.getByRole("button", { name: "提问分析" }).click();
  await expect(page.locator(".analyst-running")).toBeVisible();
  await shot("02-running");
  await expect(page.locator(".analyst-ledger")).toBeVisible();
  await expect(page.locator(".analyst-prose")).toContainText("成交量最高");
  await expect(
    page.getByRole("columnheader", { name: "deals", exact: true }),
  ).toBeVisible();
  await expect(page.locator(".analyst-figure img").first()).toBeVisible();
  await expect
    .poll(() =>
      page
        .locator(".analyst-figure img")
        .first()
        .evaluate((img: HTMLImageElement) => img.naturalWidth),
    )
    .toBeGreaterThan(0);
  await page.locator(".chat-scroll-area").evaluate((e) => (e.scrollTop = 0));
  await expect(page.locator(".analyst-ledger")).toContainText("笔");
  await expect(page.locator(".ledger-sample")).toHaveCount(0);
  await expect(
    page.locator(".workspace-header-right .ant-select-selection-item"),
  ).toHaveText("离线演示");
  const chartWidthRatio = await page
    .locator(".analyst-figure")
    .first()
    .evaluate(
      (el) =>
        el.getBoundingClientRect().width /
        el.closest(".analyst-reply")!.getBoundingClientRect().width,
    );
  expect(chartWidthRatio).toBeLessThanOrEqual(0.701);
  await page.mouse.move(300, 60);
  await shot("03-answer");
  await page.locator(".analyst-figure .ant-image").first().click();
  await expect(page.locator(".ant-image-preview-img")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".ant-image-preview-img")).not.toBeVisible();
  await page.getByRole("button", { name: /查看 SQL/ }).click();
  await expect(page.locator(".analyst-sql-drawer")).toContainText(
    "SELECT model",
  );
  await shot("04-sql");
  await page.getByRole("button", { name: "新建分析对话" }).click();
  await page
    .locator(".session-item")
    .filter({ hasText: "最近90天成交量前五的车型有哪些？" })
    .first()
    .click();
  await expect(page.locator(".analyst-prose")).toContainText("成交量最高");
  await page.getByRole("button", { name: "新建分析对话" }).click();
  await page.getByLabel("分析问题").fill("最近卖得好的车型有哪些？");
  await page.getByRole("button", { name: "提问分析" }).click();
  await expect(
    page.getByRole("button", { name: "最近 30 天", exact: true }),
  ).toBeVisible();
  await shot("05-clarification");
  await page.getByRole("button", { name: "最近 30 天", exact: true }).click();
  await expect(page.locator(".analyst-ledger")).toBeVisible();
  await page.reload();
  await expect(page.locator(".analyst-ledger")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "✓ 最近 30 天", exact: true }),
  ).toBeDisabled();
  await page.getByRole("button", { name: "新建分析对话" }).click();
  await page.getByLabel("分析问题").fill("演示错误场景");
  await page.getByRole("button", { name: "提问分析" }).click();
  await expect(page.locator(".analyst-error-text")).toContainText("ValueError");
  await shot("06-error");
  expect(errors).toEqual([]);
});
test("后端不可用时不生成默认模型或示例回答", async ({ page }) => {
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    (r) => r.abort(),
  );
  await page.goto("/");
  await expect(
    page.getByText("后端连接失败，请检查服务后刷新页面。"),
  ).toBeVisible();
  await expect(page.locator(".analyst-ledger")).toHaveCount(0);
  await page.getByLabel("分析问题").fill("最近90天成交量前五的车型有哪些？");
  await expect(page.getByRole("button", { name: "提问分析" })).toBeDisabled();
});
