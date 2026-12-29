// Browser checks for a local, login-required test instance with four independent roles.
// The harness injects disposable test keys. Never enter, save or print production credentials.
import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const base = new URL(process.env.AFQ_URL);
assert(["127.0.0.1", "localhost", "[::1]"].includes(base.hostname));
const browser = await chromium.launch({
  ...(process.env.AFQ_CHROME
    ? { executablePath: process.env.AFQ_CHROME }
    : { channel: "chrome" }),
  headless: true,
});
try {
  const page = await browser.newPage({ locale: "zh-CN" });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 400) errors.push(res.status() + " " + res.url());
  });
  await page.route("**/*", (route) => {
    const req = route.request();
    if (req.method() !== "GET" || new URL(req.url()).origin !== base.origin) {
      errors.push(req.method() + " " + req.url());
      return route.abort();
    }
    return route.continue();
  });
  const health = await page.request.get(new URL("/health/ready", base).href);
  assert.equal(health.status(), 200);
  const info = await health.json();
  assert.equal(info.login_required, true);
  assert.equal(info.live_trading, false);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const check = async (name, visible) =>
    assert.equal(await button(name).count(), Number(visible), name);
  const visit = async (id, name) => {
    await page.goto(new URL("#/" + id, base).href);
    await page.locator(".title h1").filter({ hasText: name }).waitFor();
  };
  const roles = {
    viewer: "只读",
    research: "研究员",
    validator: "独立验证员",
    risk: "独立风控",
  };
  for (const [role, name] of Object.entries(roles)) {
    const key = process.env["AFQ_TEST_" + role.toUpperCase()];
    assert(key && key.length >= 24, "缺少独立测试密钥");
    await page.goto(new URL("#/jobs", base).href);
    await page.getByLabel("本地访问密钥").fill(key);
    const bench = page.waitForResponse("**/api/v1/workbench");
    await button("进入工作台").click();
    const { role: returned, registry } = await (await bench).json();
    assert.equal(returned, role);
    await page
      .locator(".terminal-bar .role")
      .filter({ hasText: name })
      .waitFor();
    await page.getByLabel("选择实验").waitFor();
    const id = await page.getByLabel("选择实验").inputValue();
    const state = registry.find((entry) => entry.run_id === id)?.state;
    await check("启动实验", false);
    await page.locator('a[href="#/runtime?tab=training"]').first().click();
    await page.locator('.training-form').first().waitFor();
    await check("启动实验", role === "research");
    await visit("sources", "数据源与采集");
    await check("导入并校验", role === "research");
    await visit("admission", "策略准入与回退");
    await check(
      "回退至隔离",
      !!state && state !== "quarantined" && role === "risk",
    );
    await check(
      "驳回策略",
      ["candidate", "validated", "shadow", "paper"].includes(state) &&
        role === "validator",
    );
    assert.equal(
      await page.getByPlaceholder("填写原因后选择操作").count(),
      Number(["risk", "validator"].includes(role)),
    );
    await visit("risk", "风险控制");
    await page
      .getByText(/未触发紧急停止|全局已冻结/)
      .first()
      .waitFor();
    await check("全局紧急停止", false);
    await page.locator('a[href="#/runtime?tab=risk"]').first().click();
    await page.locator('.rc-stage').getByText(/未触发紧急停止|全局已冻结/).first().waitFor();
    const stopped = (await page.getByText(/全局已冻结/).count()) !== 0;
    await check(
      "全局紧急停止",
      !stopped && ["research", "risk"].includes(role),
    );
    await check("解除全局冻结", stopped && role === "risk");
    if (role !== "risk") await check("恢复所选账户", false);
    if (!stopped && ["research", "risk"].includes(role)) {
      assert(await button("全局紧急停止").isDisabled());
      await page
        .getByPlaceholder("填写原因后选择操作")
        .fill("仅校验操作可见性");
      assert(await button("全局紧急停止").isEnabled());
    }
    await button("退出").click();
    await page.getByLabel("本地访问密钥").waitFor();
    assert.equal(await page.getByLabel("本地访问密钥").inputValue(), "");
    assert.equal(
      await page.evaluate(() => localStorage.length + sessionStorage.length),
      0,
    );
    console.log("Role OK", role, "| registry", state);
  }
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
