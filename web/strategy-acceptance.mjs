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
    const study=process.env.AFQ_RUNTIME_TEST==="isolated"&&process.env.AFQ_UI_STUDY;
    await page.goto(new URL("/#/strategy"+(study?"?study="+study:""),root).href);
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
    const listing=page.waitForResponse(r=>r.url().endsWith("/strategies/continuous")&&r.request().method()==="GET");
    await tab("连续组合与进化");
    const portfolios=await (await listing).json();
    if(portfolios[0]?.sessions){
      await panel.getByText("滚动复评",{exact:true}).waitFor();
      const daily=await check("continuous "+width);
      if(width<500)assert(daily.overflow>0);
      const date=panel.locator("label").filter({hasText:"交易日"}).locator("select");
      await date.selectOption({value:"1"});
      await panel.getByText("滚动复评",{exact:true}).waitFor();
      await check("continuous-first-day "+width);
    }else if(!portfolios.length){
      await panel.getByText(/暂无组合/).waitFor();
    }
    await tab("进化记录");
    await check("generation "+width);
    await tab("组合与复盘");
    await panel.getByText("组合敞口与调仓").waitFor();
    if (await panel.locator("summary").filter({hasText:"相关性热力图"}).count()) {
      await panel.locator("summary").filter({hasText:"相关性热力图"}).click();
      await panel.getByText("模拟引擎交叉核验 · 历史回放").waitFor();
      const simRows = panel.locator("summary").filter({hasText:"模拟成交明细"});
      if (await simRows.count()) {
        await simRows.click();
        await panel.getByText("成交后持仓",{exact:true}).waitFor();
        const next=panel.getByRole("button",{name:"下一页",exact:true});
        if(await next.count() && await next.first().isEnabled()){
          await next.first().click();
          await panel.getByRole("button",{name:"上一页",exact:true}).first().click();
        }
      }
      await panel.getByText("机会复盘 · 反事实").waitFor();
      const layout=await check("portfolio "+width);
      if(width<500)assert(layout.overflow>0);
    }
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
