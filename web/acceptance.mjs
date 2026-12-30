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
  const shell = page.locator(".dq-shell > header");
  const enterWorkspace = async () => {
    await page.goto(base.href);
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await page.getByRole("link", { name: "运行总览", exact: true }).click();
    await shell.waitFor();
    await page.locator(".system-overview").waitFor();
  };
  const navigate = async (id) => {
    const menu = page.locator("#workspace-navigation");
    const destination = menu.locator('[data-page="' + id + '"]');
    const group = await destination.evaluate(b => b.parentElement.dataset.group);
    if (group === "grid") {
      await page.locator(".dq-centers a").click();
      await page.locator(".system-overview").waitFor();
      return;
    }
    await page.locator('.dq-centers [data-center="' + group + '"]').click();
    const label = await destination.getAttribute("aria-label");
    await destination.click();
    await page.waitForURL("**/#/" + id);
    await page.locator("dialog[open]").waitFor({ state: "hidden" });
    if (id !== "overview")
      await page.locator(".title h1, .module-center h1, .model-heading h1, .sim .top h1, [data-testid=validation-dashboard] h1, .rc-stage h1").filter({ hasText: label }).waitFor();
  };
  const calls = new Set();
  const track = (r) => r.url().includes("/api/v1/");
  page.on("request", (req) => {
    if (track(req)) calls.add(req);
  });
  page.on("requestfinished", (req) => calls.delete(req));
  page.on("requestfailed", (req) => calls.delete(req));
  page.on("response", (res) => {
    if (track(res) && res.status() >= 400)
      errors.push(res.status() + " " + res.url());
  });
  let rowCount = 0,
    cellCount = 0,
    drawerCells = 0,
    longValues = 0,
    overflowAreas = 0;
  async function rendered(label) {
    await page.evaluate(
      () =>
        new Promise((r) =>
          requestAnimationFrame(() => requestAnimationFrame(r)),
        ),
    );
    for (let i = 0; i < 100 && calls.size; i++) await page.waitForTimeout(75);
    const data = await page.evaluate(() => {
      const issues = [];
      let cells = 0,
        long = 0,
        drawers = 0,
        scroll = 0;
      const full = document.documentElement.scrollWidth;
      if (full > window.innerWidth + 1)
        issues.push(
          "page overflow " +
            full +
            "/" +
            window.innerWidth +
            " " +
            [...document.querySelectorAll("main *")]
              .filter(
                (el) =>
                  el.getBoundingClientRect().right > window.innerWidth + 1 &&
                  !el.closest(".scroll"),
              )
              .slice(0, 4)
              .map((el) => el.tagName + "." + el.className),
        );
      for (const box of document.querySelectorAll(".scroll")) {
        if (!box.clientWidth) continue;
        if (box.scrollWidth > box.clientWidth + 1) {
          scroll++;
          if (!["auto", "scroll"].includes(getComputedStyle(box).overflowX))
            issues.push("horizontal overflow unavailable");
        }
      }
      const rows = new Map();
      for (const cell of document.querySelectorAll("th,td")) {
        if (!cell.clientWidth) continue;
        cells++;
        if (cell.closest("dialog[open]")) drawers++;
        if (cell.innerText.length >= 26) long++;
        const lines = [];
        const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          if (!walker.currentNode.textContent.trim()) continue;
          const range = document.createRange();
          range.selectNodeContents(walker.currentNode);
          for (const rect of range.getClientRects())
            if (rect.width > 0) lines.push(rect.top + rect.height / 2);
        }
        const row = cell.closest("tr");
        if (!rows.has(row)) rows.set(row, []);
        rows.get(row).push(...lines);
        if (
          (lines.length && Math.max(...lines) - Math.min(...lines) > 6) ||
          cell.querySelector("br") ||
          getComputedStyle(cell).whiteSpace !== "nowrap"
        )
          issues.push("multiline " + cell.innerText);
        if (cell.scrollWidth > cell.clientWidth + 1)
          issues.push("clipped " + cell.innerText);
        for (const el of cell.querySelectorAll("button,a,input,select")) {
          const r = el.getBoundingClientRect(),
            p = cell.getBoundingClientRect();
          if (
            r.left < p.left - 1 ||
            r.right > p.right + 1 ||
            el.scrollWidth > el.clientWidth + 1
          )
            issues.push("control clipped " + el.innerText);
        }
      }
      for (const [row, centers] of rows) {
        if (centers.length && Math.max(...centers) - Math.min(...centers) > 6)
          issues.push("row text staggered " + row.innerText);
      }
      return {
        rows: rows.size,
        cells,
        drawers,
        long,
        scroll,
        issues: issues.slice(0, 8),
      };
    });
    rowCount += data.rows;
    cellCount += data.cells;
    drawerCells += data.drawers;
    longValues += data.long;
    overflowAreas += data.scroll;
    assert.deepEqual(
      data.issues,
      [],
      label + " " + JSON.stringify(data.issues),
    );
  }
  if (process.env.AFQ_COLD_CSV) {
    assert.equal((await get("/api/v1/jobs")).length, 0);
    await enterWorkspace();
    assert.equal(await page.locator("canvas").count(), 0);
    await navigate("sources");
    await page.getByLabel("日线文件").setInputFiles(process.env.AFQ_COLD_CSV);
    await page
      .getByPlaceholder("来源名称")
      .fill("工程验收样例" + "独立隔离测试".repeat(13));
    await page.getByLabel("已获本地研究授权").check();
    await text("导入并校验").click();
    await text("可用快照").click();
    await text("取消选择").waitFor();
    await text("配置实验").click();
    await page.getByLabel("训练轮数").fill("1");
    await text("启动实验").click();
    await page.getByRole("link",{name:"前往控制面板"}).waitFor();
    await page.reload();
    await page.getByLabel("选择实验").waitFor({ timeout: 200000 });
    await navigate("backtest");
    await page.locator("canvas").first().waitFor();
    await page
      .getByText(/多数类基线/)
      .first()
      .waitFor();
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
  const report = await get("/api/v1/evaluations/" + id);
  await enterWorkspace();
  await navigate("runtime");
  await page.locator(".rc-board").waitFor();
  assert.equal(await page.locator("input[type=password]").count(), 0);
  const routes = await page
    .locator(".af-menu [data-page]")
    .evaluateAll((nodes) => nodes.map((n) => n.dataset.page));
  assert.equal(new Set(routes).size, 32);
  assert.equal(routes.length, new Set(routes).size);
  assert(routes.includes("runtime") && !routes.includes("schedule") && !routes.includes("trade-control"));
  assert.equal(await page.locator(".dq-centers [data-center]").count(), 5);
  const auto = await get("/api/v1/automation");
  assert.equal(auto.live_trading, false);
  let rejected = false;
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width > 500 ? 1030 : 850 });
    for (const id of routes) {
      await navigate(id);
      await rendered(width + " " + id);
      if (id === "overview") {
        assert.equal(await page.locator(".overview-center").count(), 5);
        assert.equal(await page.locator(".system-overview").locator("input,button,select,summary").count(), 0);
      }
      if (id === "models") {
        assert.equal(
          await page.getByTestId("followup").locator("tbody tr").count(),
          report.competition?.followup ? 2 : 0,
        );
        if (report.competition?.followup)
          await page.getByText(/已见样本，仅供复核，无晋升资格/).waitFor();
      }
      if (id === "forecast" && report.competition) {
        await page
          .getByRole("button", { name: /· 校准/ })
          .first()
          .click();
        await page.locator("dialog table").waitFor();
        await rendered("calibration drawer");
        await page.keyboard.press("Escape");
        await page.getByLabel("评估区间").selectOption("paper");
        await text("增量候选 · 校准").waitFor();
      }
      if (id === "market") await page.locator('.db-tabs a[href*="tab=pool"]').click();
      if (id === "market" && (await text("查询当日资格").count())) {
        await text("查询当日资格").click();
        await page.getByTestId("eligibility").waitFor();
        assert(
          (await page.getByTestId("eligibility").locator("tbody tr").count()) >
            0,
        );
        await page.getByLabel("按代码过滤").fill("A");
        await rendered("dynamic eligibility");
      }
      if (id === "sources") {
        await text("可用快照").waitFor();
        const hub = page.getByTestId("center");
        await hub.getByLabel("检索证券").waitFor();
        for (const title of ["数据版本", "调度与额度", "质量核验", "证券覆盖"]) {
          await hub.getByRole("button", {name:title,exact:true}).click();
          await rendered("center "+title);
        }
        if (process.env.AFQ_COLD_CSV) {
          await text("可用快照").click();
          const source = page.getByTitle(
            "工程验收样例" + "独立隔离测试".repeat(13),
          );
          await source.focus();
          assert(
            await source.evaluate(
              (s) =>
                s.scrollWidth <= s.clientWidth + 1 && s.title === s.innerText,
            ),
          );
          await rendered("long source revealed by focus");
        }
        await text("选用").click();
        await text("取消选择").click();
      }
      if (id === "account" && process.env.AFQ_COLD_CSV) {
        const preview = page.waitForResponse("**/portfolio?method=equal");
        await text("计算目标权重").click();
        const calculation = await preview;
        assert.equal(calculation.status(), 200);
        const scenario = await calculation.json();
        assert.equal(scenario.research_only, true);
        assert.equal(scenario.executable, false);
        await text("风险贡献").waitFor();
        await rendered("read-only portfolio");
      }
      if (id === "quality") {
        await page.locator('.db-tabs a[href*="tab=checks"]').click();
        await text("跨市场日线分区").waitFor();
        const archive = page.getByTitle("核对该来源的交易日").first();
        if (await archive.count()) {
          await archive.click();
          await page.getByTestId("coverage").waitFor();
          await page
            .getByTestId("market-data")
            .locator("tbody tr")
            .first()
            .locator("button")
            .last()
            .click();
          await page
            .getByText(/校验通过 ·/)
            .first()
            .waitFor();
          await rendered("nested partition proof");
        }
      }
      if (id === "plan") {
        if (auto.run) {
          await page.getByText(/20 日上涨概率/).waitFor();
          assert.equal(
            await page.locator('[data-testid="auto"] tbody tr').count(),
            auto.axis.length - 1,
          );
        } else if (!auto.configured) await text("控制面板 · 模拟计划").waitFor();
        await text("收起计划").click();
        await text("计划与信号").click();
      }
      if (id === "samples") await text("fold-1").waitFor();
      if (id === "profit") {
        await text("成本、风险与模型增益").waitFor();
        await page.getByTestId("operating").waitFor();
        await rendered("operating ledger and capacity");
        if (report.validation) await text("3 倍").waitFor();
      }
      if (id === "backtest") {
        await text("分段收益、策略筛选与近期实验").click();
        await rendered("backtest detail");
        await text("分段收益、策略筛选与近期实验").click();
        await text("分年收益、回撤与拒单分析").click();
        await page.getByText(/年化跟踪误差/).waitFor();
        await rendered("attribution");
        await text("历史模拟").click();
        if (evidence.positions && (await text("追溯").count())) {
          await text("追溯").click();
          await text("查看决策日特征").click();
          await rendered("trade trace drawer");
          await page.keyboard.press("Escape");
        }
      }
      if (id === "risk") {
        assert.equal(await text("恢复全局调度").count(), 0);
        assert.equal(await text("恢复所选账户").count(), 0);
      }
      if (id === "admission")
        assert.equal(await page.getByText(/审核为|回退至隔离/).count(), 0);
    }
    console.log(
      "Routes",
      width,
      routes.length,
      "cumulative rows",
      rowCount,
      "cells",
      cellCount,
      "long values",
      longValues,
      "drawer",
      drawerCells,
      "scroll areas",
      overflowAreas,
    );
  }
  const download = page.waitForEvent("download");
  await page
    .getByText(/导出报告/)
    .first()
    .click();
  const file = await download;
  assert.equal(file.suggestedFilename(), "AFQ-" + id + ".md");
  assert.equal(await readFile(await file.path(), "utf8"), evidence.report);
  await navigate("risk");
  for (const job of experiments.slice(0, 10)) {
    const data = await get("/api/v1/evaluations/" + job.run_id + "/evidence");
    if (!data.rejected.length) continue;
    await page.getByLabel("选择实验").selectOption(job.run_id);
    await text("查看输入").click();
    await text("查看决策日特征").click();
    await rendered("rejection drawer");
    await page.keyboard.press("Escape");
    await page.locator("dialog[open]").waitFor({ state: "hidden" });
    rejected = true;
    break;
  }
  await page.getByLabel("选择实验").selectOption(id);
  await page.reload();
  await page.getByLabel("选择实验").waitFor();
  await page.waitForFunction(
    (id) => document.querySelector("select[aria-label=选择实验]")?.value === id,
    id,
  );
  assert.equal(await page.getByLabel("选择实验").inputValue(), id);
  assert.deepEqual(errors, []);
  assert(rejected || evidence.rejected.length === 0);
  assert(cellCount > 0 && longValues > 0 && overflowAreas > 0);
  if (report.competition || rejected) assert(drawerCells > 0);
  console.log("Browser OK", id, "| rejection example checked", rejected);
} finally {
  await browser.close();
}
