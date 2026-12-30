// Default is a read-only integration check. --replay serves the local build with
// synthetic telemetry intercepted in the test tab only. Neither path submits jobs.
import assert from "node:assert/strict"
import {chromium} from "playwright-core"
import {fileURLToPath} from "node:url"

const replay=process.argv.includes("--replay")
const origin=new URL(process.env.AFQ_URL||"http://127.0.0.1:8888").origin
assert(["127.0.0.1","localhost"].includes(new URL(origin).hostname))
const browser=await chromium.launch({channel:"chrome", headless:true})
const page=await browser.newPage({locale:"zh-CN",reducedMotion:"reduce"})
const errors=[]
page.on("pageerror",e=>errors.push(e.message))
page.setDefaultTimeout(25000)
const panel=page.getByRole("region",{name:"全局训练监控"})
const row=panel.locator(".kpi-row")
const values=()=>row.locator("strong").allInnerTexts()
const now=Date.now(), stamp=s=>new Date(now-s*1000).toISOString()
const epochs=[1,2,3].map(n=>({
  at:stamp((3-n)*8),step:n,fold:"fold-3",network:"gru",epoch:n,epochs:8,
  training:.9-.1*n,validation:.5+.1*n,best:1,best_loss:.6,wait:n-1,patience:5,
  checkpoint:true,device:"cuda",seconds:8,lr:.001,train_samples:9600,validation_samples:800,
  samples_per_second:1200,memory_mb:1024,gpu_mb:620,resumed:0
}))
const active={
  as_of:stamp(0),enabled:true,configured:true,allowed:true,alerts:[],note:"队列监测",
  counts:{running:1,queued:2,paused:1},running:1,queued_since:stamp(130),
  recent:{done:3,failed:1},age:2,device:{
    time:now/1000-2,collector:"rust",train_device:"cuda",gpu_name:"Synthetic GPU 监测样本",
    training_concurrency:1,gpu_free_mb:2048,gpu_total_mb:8192,gpu_utilization:0,
    gpu_available:true,cpu_cores:.5,cpu_limit:2,memory_mb:1024,max_memory_mb:2048,max_seconds:3600
  },
  task:{id:"test-job",note:"合成验收样本",training:true,expired:false,started:stamp(45),retries:1,epochs,
    pace:{window:3,seconds:8,samples_per_second:1200,remaining:40,early_stop:false}}
}
const idle={...active,running:0,counts:{done:2},queued_since:null,recent:{done:0,failed:0},task:null,
  device:{...active.device,time:now/1000-180,collector:null},age:180,missing:true,day:"2025-07-03",next_day:"2025-07-07"}
async function layout(label,width){
  await page.setViewportSize({width,height:960})
  await page.evaluate(()=>new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok))))
  const result=await page.evaluate(()=>{
    const issues=[]
    if(document.documentElement.scrollWidth>innerWidth+1)issues.push("page overflow")
    for(const c of document.querySelectorAll(".training-monitor :is(strong,b,dd,.meters>div),.training-monitor")){
      if(c.clientWidth&&c.scrollWidth>c.clientWidth+1)issues.push(c.innerText.slice(0,30))
    }
    let cells=0
    for(const c of document.querySelectorAll(".model-workspace :is(td,th),.drawer :is(td,th)")){
      if(!c.getClientRects().length)continue
      cells++
      const range=document.createRange()
      range.selectNodeContents(c)
      const y=[...range.getClientRects()].filter(r=>r.width&&r.height).map(r=>(r.top+r.bottom)/2)
      if(getComputedStyle(c).whiteSpace!=="nowrap"||!c.closest(".scroll")||c.querySelector("br")||
          Math.max(...y)-Math.min(...y)>9||c.scrollWidth>c.clientWidth+1)issues.push(c.innerText.slice(0,50))
    }
    return {cells,issues}
  })
  console.log(label,width,result)
  assert.deepEqual(result.issues,[])
  if(process.env.AFQ_KPI_CAPTURE==="1"&&width!==320)await panel.screenshot({path:".dev/train-"+label+"-"+width+".png"})
}
try{
  let snapshots=0
  const calls={model_readiness:0,model_summary:0,model_quality:0}
  await page.route("**/*",async route=>{
    const req=route.request(),url=new URL(req.url()),p=url.pathname
    if(url.origin!==origin || req.method()!=="GET")return route.abort()
    if(replay){
      if(p==="/"||/^\/assets\/[\w.-]+$/.test(p))return route.fulfill({
        path:fileURLToPath(new URL("./dist"+(p==="/"?"/index.html":p),import.meta.url))})
      if(p.endsWith("/model-center/training/live"))return route.fulfill({json:snapshots++?idle:active})
      if(p.endsWith("/model-center/readiness")){
        const count=++calls.model_readiness
        return route.fulfill({json:{as_of:stamp(0),ready:true,enabled:true,automatic_blockers:[],
          version:"test",budget_left:count,factors:12,snapshots:[],blockers:[]}})
      }
      if(p.endsWith("/model-center"))calls.model_summary++
      if(p.endsWith("/model-center/quality"))calls.model_quality++
    }
    return route.continue()
  })
  if(replay){
    await page.addInitScript(()=>{
      const original=window.fetch.bind(window)
      window.fetch=(input,opts)=>{
        if(!String(input).endsWith("/training/events")&&!String(input).endsWith("/runtime/events"))
          return original(input,opts)
        const body=new ReadableStream({start(controller){
          if(String(input).endsWith("/training/events")){
            window.pushEpoch=v=>controller.enqueue(new TextEncoder().encode("event: training\r\ndata: "+JSON.stringify(v)+"\r\n\r\n"))
            window.breakFeed=()=>controller.error(new Error("simulated disconnect"))
          }else window.pushRuntime=v=>controller.enqueue(new TextEncoder().encode("event: runtime\ndata: "+JSON.stringify(v)+"\n\n"))
          opts.signal.addEventListener("abort",()=>controller.error(new Error("aborted")))
        }})
        return Promise.resolve(new Response(body,{headers:{"Content-Type":"text/event-stream"}}))
      }
    })
    await page.goto(origin+"/#/jobs")
    await page.waitForFunction(()=>!!window.pushEpoch)
    await page.evaluate(v=>window.pushEpoch(v),active)
    await panel.getByRole("img",{name:"实时训练收敛曲线"}).waitFor()
    assert.deepEqual(await values(),["训练中","1 / 1","37.50%","40秒","1200","75.00%"])
    const emphasis=()=>row.locator("strong").evaluateAll(nodes=>nodes.map(n=>[n.dataset.emphasis,getComputedStyle(n).color]))
    const tones=await emphasis()
    assert.deepEqual(tones.map(v=>v[0]),["healthy","caution","info","info","info","caution"])
    assert.equal(new Set(tones.map(v=>v[1])).size,3)
    const text=await panel.innerText()
    for(const word of ["过拟合","最长排队 2分10秒","0.600000","0.800000","9600 / 800","0.00%","75.00%","620 MiB"])assert(text.includes(word),word)
    for(const width of [1600,390,320])await layout("active",width)
    for(const mode of ["吞吐","耗时","资源"]){
      await panel.getByLabel("训练曲线").selectOption(mode)
      await panel.getByRole("img",{name:"实时训练"+mode+"曲线"}).waitFor()
    }
    const send=task=>page.evaluate(v=>window.pushEpoch(v),{...active,task:{...active.task,...task}})
    await send({pace:{...active.task.pace,early_stop:true,remaining:0}})
    await row.getByText("已早停").waitFor()
    await send({training:false,note:"正在独立核验"})
    await panel.getByText("正在独立核验").waitFor()
    assert.deepEqual((await values()).slice(2,5),["—","—","—"])
    assert(!(await panel.innerText()).includes("过拟合"))
    await send({expired:true})
    await row.getByText("租约失效").waitFor()
    assert.equal((await emphasis())[0][0],"critical")
    await page.evaluate(()=>window.breakFeed())
    await panel.getByText(/上次数据已过期/).waitFor()
    await row.getByText("行情逾期").waitFor()
    assert.equal((await values()).at(-1),"—")
    assert.equal(await panel.locator(".training-chart").count(),0)
    assert.deepEqual(await panel.locator(".meters b").allInnerTexts(),Array(4).fill("—"))
    assert.equal(snapshots,2)
    const revisions={model_summary:"A",model_readiness:"A",model_quality:"A"}
    const publish=(revision,seconds,gpu)=>page.evaluate(v=>window.pushRuntime(v),{
      observed:stamp(-seconds),centers:[],activity:[],records:[],collection:{},version:1,state:"RUNNING",preset:"custom",
      resources:{...active.device,time:now/1000+seconds,gpu_utilization:gpu,gpu_free_mb:1024,memory_mb:2048},
      trading:{mode:"OFF",accounts:[],stop:{version:0,frozen:false,reason:""}},kpi_revisions:{training:revision,...revisions}
    })
    const nextSnapshot=()=>page.waitForResponse(r=>r.url().endsWith("/model-center/training/live"))
    await Promise.all([nextSnapshot(),publish("A",1,.42)])
    await panel.getByText("42.00%",{exact:true}).waitFor()
    assert.deepEqual(await panel.locator(".reading b").evaluateAll(ns=>ns.map(n=>n.dataset.emphasis)),["info","caution","info","critical"])
    assert.match(await panel.innerText(),/接近上限/)
    assert.match(await panel.innerText(),/已达上限/)
    await publish("A",2,.57)
    await panel.getByText("57.00%",{exact:true}).waitFor()
    await Promise.all([nextSnapshot(),publish("B",3,.63)])
    await panel.getByText("63.00%",{exact:true}).waitFor()
    assert.equal(snapshots,4)
    const setupReads=calls.model_readiness
    assert(setupReads>0)
    await page.goto(origin+"/#/model-center")
    const ready=page.getByRole("region",{name:"训练就绪检查"})
    await ready.locator("summary").click()
    await ready.getByText("剩余研究预算 "+(setupReads+1)+" 次").waitFor()
    await row.waitFor()
    // A previous quality response can still be in flight while the readiness panel is usable.
    if(calls.model_quality)await page.locator('.kpi-quality .top small').waitFor()
    const before={...calls}
    revisions.model_readiness="B"
    await publish("B",4,.55)
    await ready.getByText("剩余研究预算 "+(setupReads+2)+" 次").waitFor()
    assert.equal(calls.model_summary,before.model_summary)
    assert.equal(calls.model_quality,before.model_quality)
    revisions.model_summary="B"
    await Promise.all([page.waitForResponse(r=>r.url().endsWith("/model-center")),publish("B",5,.64)])
    assert.equal(calls.model_summary,before.model_summary+1)
    assert.equal(calls.model_readiness,setupReads+2)
    if(calls.model_quality){
      const previous=calls.model_quality
      revisions.model_quality="B"
      await Promise.all([page.waitForResponse(r=>calls.model_quality>previous&&r.url().includes("/model-center/quality?")),publish("B",6,.70)])
      assert.equal(calls.model_quality,previous+1)
    }
    console.log("Model topic reads",calls)
    console.log("Replay passed: epochs, early stop, expiry, reconnect, stale worker, bus deduplication, resource colors")
  } else {
    for(const key of ["model-center","jobs"]){
      const live=page.waitForResponse(r=>r.url().endsWith("/model-center/training/live")&&r.status()===200)
      await page.goto(origin+"/#/"+key)
      const sample=await (await live).json()
      await row.waitFor()
      if(key==="model-center"){
        const ready=page.getByRole("region",{name:"训练就绪检查"})
        await ready.locator("summary").click()
        const folds=page.locator(".fold-review summary")
        if(await folds.isVisible()){
          await folds.click()
          await page.getByRole("table",{name:"分折诊断"}).waitFor()
        }
      }else await page.locator(".training-form table, .training-form .alert, .training-form p").first().waitFor()
      const v=await values()
      console.log(key,v)
      assert.equal(v.length,6)
      assert.equal(v[1],sample.running+" / "+sample.device.training_concurrency)
      const {done,failed}=sample.recent
      assert.equal(v[5],done+failed?(done*100/(done+failed)).toFixed(2)+"%":"—")
      assert.equal(await panel.locator(".meters b").count(),4)
      assert(!/NaN|undefined|Infinity/.test(await panel.innerText()))
      for(const width of [1600,390,320])await layout(key,width)
      await page.setViewportSize({width:1600,height:960})
    }
  }
  assert.deepEqual(errors,[])
} catch(e) {
  console.error(errors,(await page.locator("body").innerText()).slice(0,900))
  throw e
} finally {await browser.close()}
