import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { chromium } from "playwright-core";

const base = new URL(process.env.AFQ_URL || "http://127.0.0.1:8888");
assert(["127.0.0.1", "localhost", "[::1]"].includes(base.hostname));
const browser = await chromium.launch({
  ...(process.env.AFQ_CHROME
    ? { executablePath: process.env.AFQ_CHROME }
    : { channel: "chrome" }),
  headless: true,
});
try {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 1030 },
    locale: "zh-CN",
  });
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  const get = async (path) => {
    const resp = await page.request.get(new URL(path, base).href);
    assert.equal(resp.status(), 200, path);
    return resp.json();
  };
  const ready = await get("/health/ready");
  assert.equal(ready.login_required, false);
  assert.equal(ready.live_trading, false);
  const text = (s) => page.getByText(s, { exact: true }).first();
  if (process.env.AFQ_COLD_CSV) {
    assert.equal((await get("/api/v1/jobs")).length, 0);
    await page.goto(base.href);
    await text("暂无完成的实验").waitFor();
    assert.equal(await page.locator("canvas").count(), 0);
    await text("数据与快照").click();
    await page.getByLabel("日线文件").setInputFiles(process.env.AFQ_COLD_CSV);
    await page.getByPlaceholder("来源名称").fill("工程验收样例");
    await page.getByLabel("已获本地研究授权").check();
    await text("导入并校验").click();
    await text("取消选择").waitFor();
    await page.locator("input[type=number]").fill("1");
    await text("启动实验").click();
    await text("取消任务").waitFor();
    await page.reload();
    await page.locator("canvas").waitFor({ timeout: 180000 });
    await page.getByText(/多数类基线/).waitFor();
    await text("历史模拟").click();
    await text("初始化观察账户").click();
    await text("同步所选快照").waitFor();
    await page.getByText(/已登记前瞻 0 天/).waitFor();
    console.log("Cold start import, training and forward initialization OK");
  }
  const experiments = (await get("/api/v1/jobs")).filter(
    (j) => j.state === "done",
  );
  assert(experiments.length, "请先运行一次研究实验");
  const id = experiments[0].run_id;
  const evidence = await get("/api/v1/evaluations/" + id + "/evidence");
  await page.goto(base.href);
  await page.locator("canvas").waitFor();
  assert.equal(await page.locator("input[type=password]").count(), 0);
  await text("计划与信号").click();
  const auto = await get("/api/v1/automation");
  assert.equal(auto.live_trading, false);
  if (auto.run) {
    await page.getByText(/20 日上涨概率/).waitFor();
    assert.equal(
      await page.locator('[data-testid="auto"] tbody tr').count(),
      auto.axis.length - 1,
    );
  } else if (!auto.configured) {
    await text("启用自动模拟").waitFor();
  }
  await text("收起计划").click();
  await text("分年收益、回撤与拒单分析").click();
  await page.getByText(/年化跟踪误差/).waitFor();
  await text("分年收益、回撤与拒单分析").click();
  await text("数据与快照").click();
  await text("跨市场日线分区").waitFor();
  const archive = page.getByTitle("核对该来源的交易日").first();
  if (await archive.count()) {
    await archive.click();
    await page.getByTestId("coverage").waitFor();
    await page.getByTestId("market-data").locator("tbody tr").first().locator("button").last().click();
    await page.getByText(/校验通过 ·/).first().waitFor();
  }
  await text("可用快照").waitFor();
  await text("选用").click();
  await text("取消选择").click();
  await text("训练与切分").click();
  await text("fold-1").waitFor();
  const download = page.waitForEvent("download");
  await page.getByText(/导出报告/).click();
  const file = await download;
  assert.equal(file.suggestedFilename(), "AFQ-" + id + ".md");
  assert.equal(await readFile(await file.path(), "utf8"), evidence.report);
  await text("盈利验证").click();
  await text("成本、风险与模型增益").waitFor();
  if ((await get("/api/v1/evaluations/"+id)).validation) {
    await text("3 倍").waitFor();
  }
  await text("风控与账本").click();
  let rejected = false;
  for (const job of experiments.slice(0, 10)) {
    const data = await get("/api/v1/evaluations/" + job.run_id + "/evidence");
    if (!data.rejected.length) continue;
    await page.getByLabel("选择实验").selectOption(job.run_id);
    await text("查看输入").click();
    await text("查看决策日特征").waitFor();
    await page.keyboard.press("Escape");
    await page.locator("dialog").waitFor({state:"hidden"});
    rejected = true;
    break;
  }
  await page.getByLabel("选择实验").selectOption(id);
  await page.waitForFunction(
    (current) =>
      document.querySelector("select[aria-label='选择实验']")?.value ===
      current,
    id,
  );
  await text("风控与账本").click();
  await text("历史模拟").click();
  await text("追溯").click();
  await page.getByText(/上行概率/).waitFor();
  await page.reload();
  await page.locator("canvas").waitFor();
  await page.setViewportSize({ width: 390, height: 850 });
  await page.waitForFunction(
    () => {
      const chart = document.querySelector(".chart");
      const canvas = chart?.querySelector("canvas");
      return (
        chart && canvas && Math.abs(canvas.clientWidth - chart.clientWidth) < 2
      );
    },
    undefined,
    { timeout: 5000 },
  );
  const width = await page.evaluate(() => ({
    page: document.documentElement.scrollWidth,
    screen: window.innerWidth,
  }));
  assert(width.page <= width.screen, JSON.stringify(width));
  assert.deepEqual(errors, []);
  assert(
    rejected ||
      (await get("/api/v1/evaluations/" + id + "/evidence")).rejected.length ===
        0,
  );
  console.log("Browser OK", id, "| rejection example checked", rejected);
} finally {
  await browser.close();
}
