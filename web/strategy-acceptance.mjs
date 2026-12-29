// Read-only check against a completed local research task. No injected quotes or trades.
import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const root = new URL(process.env.AFQ_URL || "http://127.0.0.1:8888");
assert(["127.0.0.1", "localhost", "[::1]"].includes(root.hostname));
const browser = await chromium.launch({
  ...(process.env.AFQ_CHROME ? {executablePath:process.env.AFQ_CHROME} : {channel:"chrome"}),
  headless:true,
});
try {
  const page = await browser.newPage({locale:"zh-CN"});
  page.setDefaultTimeout(40000);
  const errors = [];
  page.on("pageerror", e=>errors.push(e.message));
  page.on("response", r=>{if(r.status()>=400&&r.url().includes("/strategies"))errors.push(r.url()+' '+r.status())});
  const panel = page.locator(".strategy-center");
  const tab = async name => panel.getByRole("button",{name,exact:true}).first().click();
  const check = async name => {
    await panel.locator("tbody tr").first().waitFor();
    const result = await panel.evaluate(el=>{
      const issues = [];
      let rows=0, cells=0, overflow=0, drawer=0;
      if (document.documentElement.scrollWidth>innerWidth+1) issues.push("page overflow");
      for(const r of el.querySelectorAll("tr")){
        if(!r.getClientRects().length)continue;
        rows++;
        const box=r.closest(".scroll");
        if(box && box.scrollWidth>box.clientWidth)overflow++;
        for(const cell of r.cells){
          cells++;
          if(cell.closest("dialog"))drawer++;
          if(getComputedStyle(cell).whiteSpace!=="nowrap" || cell.querySelector("br"))issues.push(cell.textContent);
          const lines=new Set();
          const walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT);
          while(walker.nextNode()){
            const node=walker.currentNode;
            if(!node.textContent.trim())continue;
            const range=document.createRange();
            range.selectNodeContents(node);
            for(const rect of range.getClientRects())if(rect.width>0)lines.add(Math.round((rect.top+rect.bottom)/2));
          }
          if(Math.max(...lines)-Math.min(...lines)>7)issues.push(cell.textContent);
        }
      }
      return {rows,cells,overflow,drawer,issues};
    });
    console.log(name,JSON.stringify(result));
    assert.deepEqual(result.issues,[]);
    assert(result.rows>0);
    return result;
  };
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:910});
    await page.goto(new URL("/#/strategy",root).href);
    await panel.getByText("相同约束下的策略表现").waitFor();
    await check("compare "+width);
    await tab("查看盈利验证与衰减诊断");
    await page.getByRole("dialog").getByText("证据缺口与风险").waitFor();
    assert.equal(await page.getByRole("dialog").locator("tbody tr").count(),9);
    assert((await check("review "+width)).drawer>0);
    await page.keyboard.press("Escape");
    await tab("策略库");
    await check("rules "+width);
    await tab("新建策略");
    await page.getByRole("dialog").getByRole("textbox").fill("策略长名称测试".repeat(8));
    await page.keyboard.press("Escape");
    await tab("生成与调度");
    await check("schedule "+width);
    await tab("模拟竞争");
    await panel.getByText("模拟交易与盈利验证反馈").waitFor();
    await check("rotation "+width);
    await tab("进化记录");
    await check("generation "+width);
    await tab("信号与仓位");
    await panel.getByText("决策原因",{exact:true}).waitFor();
    await check("signals "+width);
    await panel.locator("tbody button").first().click();
    await page.getByRole("dialog").getByText("时点输入").waitFor();
    assert((await check("drawer "+width)).drawer>0);
    await page.keyboard.press("Escape");
    await tab("执行追溯");
    await panel.getByText("触发条件",{exact:true}).waitFor();
    await check("orders "+width);
    const decision=await panel.locator("tbody button").first().innerText();
    await panel.locator("tbody button").first().click();
    await panel.getByText("决策原因",{exact:true}).waitFor();
    assert.equal(await panel.locator("label").filter({hasText:"决策日"}).locator("select").inputValue(),decision);
    await tab("策略对比");
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close()}
