// Run after npm run build. Chrome never connects to a running trading environment.
import assert from "node:assert/strict"
import { mkdir } from "node:fs/promises"
import { randomUUID } from "node:crypto"
import { fileURLToPath } from "node:url"
import { join } from "node:path"
import { chromium } from "playwright-core"

const output = process.argv[2]
if (output) await mkdir(output,{recursive:true})
const origin = "http://127.0.0.1:41978"
const browser = await chromium.launch({
  ...(process.env.AFQ_CHROME ? {executablePath:process.env.AFQ_CHROME} : {channel:"chrome"}),
  headless:true
})
try {
  const page = await browser.newPage({viewport:{width:1920,height:1080},locale:"zh-CN",serviceWorkers:"block"})
  page.setDefaultTimeout(6000)
  const token = randomUUID(), issues = []
  const localToken = "local."+randomUUID()
  let local = false, revoked = false
  let dev = true, unsafe = false, expired = false
  // Exercise the actual streaming parser without opening a production connection.
  await page.addInitScript(()=>{
    const original=window.fetch.bind(window)
    window.activityRequests=0
    window.fetch=async(url,options)=>{
      if(url!=="/api/v1/runtime/events")return original(url,options)
      window.activityRequests++
      const body=new ReadableStream({start(controller){
        const send=(state,n)=>{
          const data={state:"RUNNING",observed:new Date().toISOString(),collection:{},activity:[],
            centers:[{key:"evolution",name:"自主进化中心",state,running:n,waiting:0,permitted:true}],
            resources:{time:Date.now()/1000},trading:{accounts:[]}}
          const bytes=new TextEncoder().encode("event: runtime\r\ndata: "+JSON.stringify(data)+"\r\n\r\n")
          controller.enqueue(bytes.slice(0,19))
          controller.enqueue(bytes.slice(19))
        }
        window.emitActivity=send
        window.dropActivity=()=>controller.close()
        options.signal.addEventListener("abort",()=>{try{controller.close()}catch{}},{once:true})
        send("空闲",0)
      }})
      return new Response(body,{headers:{"Content-Type":"text/event-stream"}})
    }
  })
  page.on("pageerror", e => issues.push(e.message))
  page.on("console", e => {
    if(e.type()==="error" && !e.text().includes("401")) issues.push(e.text().slice(0,160))
  })
  await page.route("**/*",route=>{
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    if(local && url.origin===origin && req.method()==="POST"){
      if(path==="/api/v1/auth/login")return route.fulfill({json:{role:"research",token:localToken}})
      if(path==="/api/v1/auth/logout"){
        revoked=req.headers().authorization==="Bearer "+localToken
        return route.fulfill({status:204})
      }
    }
    if (url.origin === origin && req.method()==="GET") {
      if (path==="/" || /^\/assets\/[\w.-]+$/.test(path)) {
        const file = path==="/" ? "/index.html" : path
        return route.fulfill({path:fileURLToPath(new URL("./dist"+file,import.meta.url))})
      }
      if (path==="/health/ready") return route.fulfill({json:{
        ready:true,environment:"paper",login_required:!dev,local_login:local,live_trading:unsafe
      }})
      if (path.startsWith("/api/v1/") && !unsafe) {
        if (expired || (!dev && req.headers().authorization!=="Bearer "+(local?localToken:token)))
          return route.fulfill({status:401,json:{detail:"未通过身份验证"}})
        const fixtures = {
          "workbench":{role:dev?"dev":local?"research":"viewer",version:"1.2.0",registry:[]},
          "jobs":[], "history":{available:false}, "operations":{training_concurrency:2},
          "risk/global":{frozen:false},
          "center/coverage":{items:[{code:"EXAMPLE",name:"测试标的",identity_status:"测试数据"}]},
          "center/equities":{summary:null,items:[],total:0},
          "center/detail":{membership:[],events:[],gaps:[]}
        }
        const key = path.slice("/api/v1/".length)
        // Keep navigation usable while the individual dashboards have no data.
        if (["center/kpis","center/kpis/events","center/kpis/trends","model-center","model-center/readiness",
             "model-center/training/live","validation-center/kpis","profit/independent","simulation"].includes(key))
          return route.fulfill({status:204})
        if(Object.hasOwn(fixtures,key)) return route.fulfill({json:fixtures[key]})
      }
    }
    issues.push(req.method()+" "+path)
    return route.abort()
  })
  const el = s=>page.locator(s)
  const btn = name=>page.getByRole("button",{name,exact:true})
  const click = name=>btn(name).click()
  const size = (width,height)=>page.setViewportSize({width,height})
  const snap = async name=>{
    await page.evaluate(()=>document.fonts.ready)
    if(output) await page.screenshot({animations:"disabled",path:join(output,name+".png"),
      mask:[el("#af-user,#af-password,.dq-avatar,.af-identity,.dq-profile strong")],maskColor:"#19304b"})
    const overflow=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll(
      ".af-portal,.dq-portal-main,.dq-shell,.dq-shell>header,.dq-footer,.drawer-body,.dq-sidebar[open]"
    )].filter(e=>e.scrollWidth>e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth]))
    if(overflow.length) issues.push([name,overflow])
    console.log("checked",name)
  }
  const submit = el(".af-form button[type=submit]")
  const signed = async()=>{
    await el(".af-select").waitFor()
    assert.deepEqual(await el(".af-center-entry").evaluateAll(nodes => nodes.map(a=>a.hash)),[
      "#/data-center","#/model-center","#/validation-center","#/trading-center","#/system-center"
    ])
    assert.equal(await el(".af-center-pages a").count(),26)
    const links=await el(".af-select a").evaluateAll(nodes=>nodes.map(a=>a.hash))
    assert.equal(new Set(links).size,32)
    assert.equal(await el(".dq-common a").count(),2)
    assert.equal(await el(".af-tilehead .af-symbol .icon").count(),5)
  }
  const workspace = async()=>{
    await el(".module-center").waitFor()
    await el(".dq-feed.subscribed:text-is('已连接')").waitFor()
    assert.match(await el(".dq-footer").innerText(),/实盘关闭/)
    assert.match(page.url(),/#\/system-center$/)
    assert.equal(await el('.dq-shell > header :is([aria-label="刷新数据"],[aria-label="全部页面"])').count(),0)
    if(page.viewportSize().width<=600){
      await click("登录用户")
      assert(await btn("返回中心选择").isVisible())
      await page.keyboard.press("Escape")
    }else assert(await btn("返回中心选择").isVisible())
    assert.equal(await el(".dq-footer").evaluate(e=>e.getBoundingClientRect().right),page.viewportSize().width)
  }
  const drawer = el("dialog.drawer[open]")
  const account = btn("登录用户")
  const menu = el(".dq-account-panel")
  async function checkAccount(label,workspaceView=false) {
    assert.equal(await account.getAttribute("aria-expanded"),"false")
    await account.focus()
    await page.keyboard.press("ArrowDown")
    await menu.waitFor()
    assert.equal(await account.getAttribute("aria-expanded"),"true")
    assert.equal(await menu.locator("a:focus").getAttribute("href"),"#/audit")
    assert.equal(await drawer.count(),0)
    assert.equal(await btn("全屏展示").isVisible(),workspaceView)
    assert(await menu.evaluate(e=>{
      const r=e.getBoundingClientRect()
      return r.left>=0&&r.right<=innerWidth&&r.bottom<=innerHeight&&e.scrollWidth<=e.clientWidth+1
    }))
    await snap(label)
    await page.keyboard.press("ArrowUp")
    assert(await btn("退出登录").evaluate(b=>b===document.activeElement))
    await page.keyboard.press("Escape")
    assert(await account.evaluate(b=>b===document.activeElement))
    assert(!await menu.isVisible())
    await account.click()
    await page.mouse.click(2,2)
    assert(!await menu.isVisible())
  }
  const checkPanels=async()=>assert.deepEqual(await page.evaluate(()=>{
    const panels=document.querySelectorAll(".af-form,.af-center,.af-center-pages,.dq-sidebar,.dq-rail-brand,.card,.dq-account-panel,.module-status")
    return [...panels].filter(e=>["Top","Left","Right","Bottom"].some(side=>
      parseFloat(getComputedStyle(e)["border"+side+"Width"])>1)).map(e=>e.className)
  }),[])
  const esc = async()=>{
    await page.keyboard.press("Escape")
    await el("dialog[open]").waitFor({state:"hidden"})
  }
  await page.goto(origin)
  await btn("登录").waitFor()
  await snap("01-login")
  await checkPanels()
  assert.equal(await el('.af-form').evaluate(e=>getComputedStyle(e).borderTopWidth),'1px')
  await submit.click()
  await el('.dq-centers [data-center="data"][aria-current]').waitFor()
  assert.equal(await el('.af-menu [aria-current]').getAttribute('data-page'),'data-center')
  await click("返回中心选择")
  await signed()
  await snap("02-centers")
  await checkPanels()
  await checkAccount("02-account")
  await el('.af-center-entry[href="#/system-center"]').click()
  await workspace()
  assert.equal(await el(".center-activity .ca-state").innerText(),"空闲")
  await page.evaluate(()=>emitActivity("运行中",1))
  await el(".ca-state:text-is('运行中')").waitFor()
  assert.equal(await page.evaluate(()=>activityRequests),1)
  await page.evaluate(()=>dropActivity())
  await el(".ca-warning").waitFor()
  await el(".ca-state:text-is('空闲')").waitFor()
  assert.equal(await page.evaluate(()=>activityRequests),2)
  await snap("03-workspace")
  for(const width of [1920,1440,1280,1024,901,900,760,661,660,601,600,390,320]){
    await size(width,850)
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))))
    const result=await el(".dq-shell > header").evaluate(bar=>{
      const entries=[...bar.querySelectorAll(".dq-centers > *")]
      const controls=[bar.querySelector(".dq-menu-toggle"),bar.querySelector(".dq-centers"),bar.querySelector('.af-search input'),bar.querySelector('.dq-user')]
      const rects=controls.map(c=>c.getBoundingClientRect())
      const mid=rects.map(r=>r.top+r.height/2)
      return {count:entries.length,labeled:entries.every(c=>/^[\u4e00-\u9fff]{4}$/.test(c.innerText.trim())&&c.getAttribute('aria-label')&&
        Math.abs(parseFloat(getComputedStyle(c.querySelector('span')).fontSize)-16)<.01&&c.scrollWidth<=c.clientWidth+1&&
        c.querySelector("svg").getBoundingClientRect().width===23),
        active:entries.filter(c=>c.hasAttribute("aria-current")).length,
        aligned:Math.max(...mid)-Math.min(...mid)<2,
        fits:rects.every((r,i)=>r.width>=30&&r.left>=0&&r.right<=innerWidth&&(!i||r.left>=rects[i-1].right-1))}
    })
    assert.deepEqual(result,{count:6,labeled:true,active:1,aligned:true,fits:true},'one toolbar at '+width)
  }
  await size(1920,1080)
  await checkPanels()
  assert(await el(".dq-sidebar").evaluate(e=>getComputedStyle(e).boxShadow!=="none"))
  await checkAccount("03-account",true)
  for(const [key,count] of Object.entries({data:7,model:6,chart:7,wallet:6,panel:5})){
    await el(`.dq-centers [data-center="${key}"]`).click()
    await el(`.af-menu [data-group="${key}"]:visible`).waitFor()
    assert.equal(await el(".af-menu [data-page]:visible").count(),count)
  }
  await size(1366,768)
  const handle=page.getByRole("separator",{name:"调整侧栏宽度"})
  const expectRail=async width=>{
    await page.waitForFunction(w=>{
      const rail=document.querySelector("aside.dq-sidebar")
      return rail && rail.getBoundingClientRect().width===w &&
        [".dq-shell>header",".dq-workspace",".dq-footer"].every(s=>{
          const r=document.querySelector(s).getBoundingClientRect()
          return r.left===(s===".dq-footer"?0:w)&&r.right===innerWidth
        })
    },width)
    assert.equal(await handle.getAttribute("aria-valuenow"),String(width))
    assert.equal(await el(".dq-sidebar").evaluate(rail=>[...rail.querySelectorAll(".dq-brand,.dq-menu-head,.dq-item span")]
      .some(e=>e.offsetWidth && (e.scrollWidth>e.clientWidth+1||e.getBoundingClientRect().right>rail.getBoundingClientRect().right))),false)
  }
  const dragRail=async delta=>{
    const r=await handle.boundingBox()
    await page.mouse.move(r.x+r.width/2,250)
    await page.mouse.down()
    await page.mouse.move(r.x+r.width/2+delta,324,{steps:6})
    await page.mouse.up()
  }
  await expectRail(216)
  await dragRail(68)
  await expectRail(284)
  await dragRail(180)
  await expectRail(320)
  await size(1101,768)
  await expectRail(320)
  await size(901,768)
  await expectRail(181)
  assert(await el('.af-search input').evaluate(e=>{
    const style=getComputedStyle(e)
    const insets=[style.paddingLeft,style.paddingRight,style.borderLeftWidth,style.borderRightWidth]
    const available=e.getBoundingClientRect().width-insets.reduce((sum,v)=>sum+parseFloat(v),0)
    const ctx=document.createElement('canvas').getContext('2d')
    ctx.font=style.font
    return available>=ctx.measureText(e.placeholder).width
  }),'search hint fits beside the expanded rail')
  await size(900,768)
  await handle.waitFor({state:'detached'})
  await size(1366,768)
  await expectRail(320)
  await dragRail(-210)
  await expectRail(160)
  await handle.dblclick()
  await expectRail(216)
  await handle.press("ArrowRight")
  await expectRail(224)
  assert.equal(await page.evaluate(()=>localStorage.getItem("dq.rail.width")),"224")
  const fold = el("header .dq-menu-toggle")
  assert.equal(await fold.innerText(),"")
  assert.equal(await fold.getAttribute("aria-expanded"),"true")
  await click("收起菜单")
  assert.equal(await fold.getAttribute("aria-expanded"),"false")
  await el(".dq-folded").waitFor()
  assert.equal(await handle.count(),0)
  await snap("04-folded")
  await checkPanels()
  await click("展开菜单")
  assert.equal(await fold.getAttribute("aria-expanded"),"true")
  await expectRail(224)
  await handle.press("Enter")
  await expectRail(216)
  console.log("Sidebar resize, bounds, breakpoint, keyboard, fold, storage and reset passed")
  const pages=await el(".af-menu [data-page]").evaluateAll(nodes=>nodes.map(b=>"#/"+b.dataset.page))
  assert.equal(pages.length,32)
  assert.equal(new Set(pages).size,32)
  const openSecurity=async()=>{
    await page.keyboard.press("Control+k")
    await el('[role=combobox]:focus').fill("exam")
    await el('[role=option]').first().waitFor()
    await page.keyboard.press("Enter")
    await drawer.getByText(/历史指数成分区间/).waitFor()
  }
  await openSecurity()
  await snap("05-drawer")
  await esc()
  await el(".af-pop").waitFor({state:"hidden"})
  await click("返回中心选择")
  await signed()
  await snap("06-centers-desktop")
  assert.deepEqual(await el(".af-tiles a").evaluateAll(nodes=>nodes.map(a=>a.hash)),pages.slice(1))
  await size(1024,768)
  await snap("06-centers-tablet")
  await page.emulateMedia({reducedMotion:"reduce"})
  await size(390,844)
  await snap("07-centers-mobile")
  await checkAccount("07-account")
  await el('.af-center-entry[href="#/system-center"]').click()
  await workspace()
  await snap("08-workspace-mobile")
  await el(".af-search input").click()
  await el(".af-search .close-search").waitFor()
  const searchBox=await el(".af-search input").evaluate(e=>{
    const r=e.getBoundingClientRect()
    return [r.left,innerWidth-r.right,r.width]
  })
  assert.deepEqual(searchBox,[8,8,374],"mobile search must fit the 390px toolbar")
  await el(".af-search .close-search").click()
  await el(".af-pop").waitFor({state:"hidden"})
  await checkAccount("08-account",true)
  await click("中心菜单")
  await el("dialog.dq-sidebar[open]").waitFor()
  await snap("09-menu-mobile")
  await checkPanels()
  await click("关闭菜单")
  await el(".dq-centers [data-center=model]").click()
  await el(".dq-sidebar [data-page=factors]").waitFor()
  assert.equal(await el('.dq-sidebar [data-page="factors"]').isVisible(),true)
  await el('.dq-sidebar [data-page="model-center"]').click()
  await el(".dq-centers [data-center=panel]").click()
  await el(".dq-sidebar [data-page=system-center]").click()
  await el("dialog.dq-sidebar").waitFor({state:"hidden"})
  await openSecurity()
  assert.equal(await drawer.evaluate(e=>getComputedStyle(e).animationName),"none")
  await snap("10-drawer-mobile")
  assert.equal(await drawer.evaluate(e=>getComputedStyle(e).borderLeftWidth),"0px")
  await esc()
  await click("登录用户")
  await click("退出登录")
  await btn("登录").waitFor()
  await snap("11-login-mobile")
  await page.goto(origin+"/?center=platform")
  await workspace()
  await size(1366,768)
  await click("返回中心选择")
  await signed()
  await click("登录用户")
  await click("退出登录")
  dev=false
  unsafe=true
  await page.reload()
  await btn("重新连接").waitFor()
  assert.equal(await el("#af-user").isDisabled(),true)
  unsafe=false
  await submit.click()
  await btn("登录").waitFor()
  await snap("12-login-token")
  await el("#af-user").fill("research")
  await el("#af-password").fill(randomUUID())
  await submit.click()
  await page.getByText(/用户名或访问令牌错误/).waitFor()
  await el("#af-password").fill(token)
  await submit.click()
  await page.getByText(/对应的角色名/).waitFor()
  await el("#af-user").fill("viewer")
  await submit.click()
  await el('.dq-centers [data-center="data"][aria-current]').waitFor()
  assert.equal(await el('.af-menu [aria-current]').getAttribute('data-page'),'data-center')
  await click("返回中心选择")
  await signed()
  await el('.af-center-entry[href="#/system-center"]').click()
  await workspace()
  expired=true
  await el('.af-menu [data-page="settings"]').click()
  await page.getByText(/会话已失效/).waitFor()
  assert.equal(await el("#af-password").inputValue(),"")
  assert.equal(await page.evaluate(t=>(JSON.stringify(localStorage)+JSON.stringify(sessionStorage)+location.href).includes(t),token),false)
  local=true
  expired=false
  await size(320,640)
  await page.goto(origin)
  const longName="research-user-"+"示例".repeat(12)
  await el("#af-user:enabled").fill(longName)
  await el("#af-password").fill(randomUUID())
  await submit.click()
  await el('.dq-centers [data-center="data"][aria-current]').waitFor()
  assert.equal(await el('.af-menu [aria-current]').getAttribute('data-page'),'data-center')
  await click("登录用户")
  await click("返回中心选择")
  await signed()
  await checkAccount("13-long-name")
  await el('.af-center-entry[href="#/system-center"]').click()
  await workspace()
  await checkAccount("14-long-name",true)
  await account.click()
  assert.equal(await menu.locator(".dq-profile strong").innerText(),longName)
  await click("退出登录")
  await btn("登录").waitFor()
  assert(revoked)
  assert.deepEqual(issues,[])
  console.log("Portal acceptance passed. All network requests intercepted.")
} finally {
  await browser.close()
}
