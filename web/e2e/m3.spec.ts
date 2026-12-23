import { expect, test } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
const dir = resolve(process.env.DEMO_SCREENSHOTS || "test-results/screenshots");
test("真实数据字典、维度、评测分组与逐次筛选", async ({ page }) => {
  mkdirSync(dir, { recursive: true });
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("/");
  await page
    .locator(".sidebar")
    .getByRole("button", { name: "数据与指标参考" })
    .click();
  const drawer = page.locator(".ant-drawer-body");
  await expect(drawer.locator("canvas")).toBeVisible();
  await page.screenshot({ path: resolve(dir, "07-data.png") });
  await page.getByRole("tab", { name: /标准指标口径/ }).click();
  await drawer
    .getByPlaceholder("搜索标准指标名称或口径说明…")
    .fill("avg_deal_price");
  await expect(drawer.getByText("平均成交价", { exact: true })).toBeVisible();
  await drawer.getByText("查看指标计算 SQL").click();
  await expect(drawer.locator(".sql-code-block")).toContainText(
    "AVG(selling_price)",
  );
  await page.getByRole("tab", { name: /包含字段与维度/ }).click();
  await drawer.getByPlaceholder("搜索字段名称或含义…").fill("body_type");
  await drawer.getByRole("button", { name: "查看取值" }).click();
  await expect(drawer.getByText("SUV", { exact: true })).toBeVisible();
  await page.locator(".ant-drawer-close").click();
  await page
    .locator(".sidebar")
    .getByRole("button", { name: "评测记录" })
    .click();
  await expect(page.getByText("总体准确率（按题多数）")).toBeVisible();
  await expect(page.locator(".eval-container canvas")).toBeVisible();
  const runPicker = page.locator('.ant-select[aria-label="评测运行"]');
  await runPicker.click();
  const pro = page
    .locator(".ant-select-dropdown")
    .getByTitle("b5_v4pro_full · deepseek-v4-pro · full", { exact: true });
  await pro.click();
  await expect(runPicker).toContainText(
    "b5_v4pro_full · deepseek-v4-pro · full",
  );
  await expect(page.getByText("通过题数：")).toContainText("148");

  await page.getByTitle("全部题目类别", { exact: true }).click();
  await page
    .locator(".ant-select-dropdown")
    .getByTitle("L1", { exact: true })
    .click();
  await page.getByTitle("全部结果", { exact: true }).click();
  await page
    .locator(".ant-select-dropdown")
    .getByTitle("仅看通过", { exact: true })
    .click();
  await expect(page.locator(".ant-table-tbody tr").first()).toContainText("L1");
  await page.getByText("总体准确率（按题多数）").click();
  await page.screenshot({ path: resolve(dir, "08-evaluation.png") });
  await page.getByRole("button", { name: "查看详情" }).first().click();
  await expect(
    page.locator(".ant-drawer-body").getByText("Agent 实际回答"),
  ).toBeVisible();
  await expect(
    page.locator(".ant-drawer-body").getByText("参考标准答案"),
  ).toBeVisible();
  await page.screenshot({ path: resolve(dir, "09-evaluation-detail.png") });
  expect(errors).toEqual([]);
});
