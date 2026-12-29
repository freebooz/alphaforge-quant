import {chromium} from "playwright-core";
import assert from "node:assert/strict";
const origin=new URL(process.env.AFQ_URL||"http://127.0.0.1:18963");
assert(["localhost","127.0.0.1"].includes(origin.hostname));
const browser=await chromium.launch({channel:"chrome",headless:true});
try {
  const page=await browser.newPage({locale:"zh-CN"});
  page.setDefaultTimeout(90000);
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  page.on("response",r=>{if(r.status()>=400&&r.url().includes("/api/"))errors.push(r.url()+":"+r.status())});
  await page.goto(new URL("/#/forecast",origin).href);
  const verify=async target=>{
    const result=await target.evaluate(table=>{
      const cells=[...table.querySelectorAll("td,th")];
      const broken=cells.filter(c=>{
        const range=document.createRange();
        range.selectNodeContents(c);
        const lines=[...range.getClientRects()].filter(r=>r.height>0&&r.width>0).map(r=>(r.top+r.bottom)/2);
        return getComputedStyle(c).whiteSpace!=="nowrap"||c.querySelector("br")||
          (lines.length>1&&Math.max(...lines)-Math.min(...lines)>9);
      });
      const box=table.closest(".scroll");
      return {cells:cells.length,broken:broken.map(v=>v.innerText),scroll:box.scrollWidth>box.clientWidth,
              overflow:document.documentElement.scrollWidth>innerWidth+1};
    });
    assert(result.cells>20);assert.deepEqual(result.broken,[]);assert(!result.overflow);
    return result;
  };
  for(const width of [1440,375]){
    await page.setViewportSize({width,height:900});
    const table=page.getByRole("table",{name:"多周期股票预测"});
    await table.waitFor().catch(async e=>{
      console.log(page.url(), errors, (await page.locator("body").innerText()).slice(0,1300));
      throw e;
    });
    const current=await verify(table);
    if(width===375)assert(current.scroll);
    await table.getByRole("button").first().click();
    const drawer=page.getByRole("table",{name:"逐因子贡献"});
    await drawer.waitFor();
    const detail=await verify(drawer);
    await page.keyboard.press("Escape");
    await drawer.waitFor({state:"hidden"});
    console.log(width,{current,detail});
  }
  const area=page.getByRole("region",{name:"逐股预测"});
  await area.getByRole("combobox").last().selectOption("20");
  await area.getByText(/开盘计算 20 日收益/).waitFor();
  await area.getByRole("searchbox").fill("AAPL");
  await area.getByRole("button",{name:"AAPL"}).waitFor();
  assert.equal(await area.locator("table[aria-label] tbody tr").count(),1);
  for(const hash of ["models","jobs"]){
    await page.goto(new URL("/#/"+hash,origin).href);
    await page.locator(".card table").first().waitFor();
    if(hash==="models"){
      const graph = page.getByRole("region",{name:"训练损失复核"});
      await graph.locator("canvas").waitFor();
      await graph.getByRole("combobox").first().selectOption("4");
      await graph.getByRole("combobox").last().selectOption("3");
      await graph.getByText(/所选目标验证损失 [0-9]+\.[0-9]{5}/).waitFor();
      assert(await graph.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      if(process.env.AFQ_CHECK_STABILITY==="1"){
        const section=page.getByRole("region",{name:"动态股票池稳定性"});
        const variants=section.getByRole("table",{name:"动态池多种子对照"});
        await variants.waitFor();
        const sample=variants.locator("tbody tr").first().locator("td").nth(1);
        const count=Number(await sample.innerText());
        await section.getByRole("checkbox").check();
        assert(Number(await sample.innerText())<count);
        await section.getByRole("checkbox").uncheck();
        await section.locator("summary").click();
        await section.locator("canvas").waitFor();
        await section.getByRole("button",{name:"动态池逐股复核"}).click();
        const predictions=section.getByRole("table",{name:"动态池逐股预测"});
        await predictions.waitFor();
        for(const width of [375,1440]){
          await page.setViewportSize({width,height:900});
          for(const table of await section.getByRole("table").all()){
            const output=await verify(table);
            if(width===375)assert(output.scroll);
            console.log("stability",width,output);
          }
        }
        const input=section.getByRole("searchbox");
        await input.fill("AAPL");
        assert.equal(await predictions.locator("tbody tr").count(),1);
        await section.getByRole("combobox").selectOption("paper");
        await section.getByText(/2026-12-23 · 第 4 折/).waitFor();
        await section.locator('input[type="date"]').fill("2026-06-26");
        await section.getByText(/2026-06-26 · 第 4 折/).waitFor();
        await input.fill("AAPL");
        assert.equal(await predictions.locator("tbody tr").count(),1);
        assert(!(await predictions.innerText()).includes("未核验"));
        await input.clear();
        await page.setViewportSize({width:375,height:900});
      }
    }
    for(const t of await page.locator(".card table:visible").all()){
      if(await t.locator("th,td").count()>20)console.log(hash,await verify(t));
    }
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close()}
