// Run against a local build. Only GET requests are allowed, including during recovery.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const base=new URL(process.env.AFQ_URL||'http://127.0.0.1:5174')
assert.equal(base.hostname,'127.0.0.1')
const browser=await chromium.launch({channel:'chrome',headless:true})
try{
 for(const width of [1920,1680,1440,1366,1280,1024,768,390,320]){
  const page=await browser.newPage({viewport:{width,height:920}})
  page.setDefaultTimeout(20000)
  const errors=[],writes=[],requests=[]
  let fail=false,rows=123
  page.on('pageerror',e=>errors.push(e.message))
  const response=await page.request.get(new URL('/api/v1/runtime',base).href)
  assert(response.ok())
  const runtime=await response.json()
  for(const c of runtime.centers)if(['training','factor'].includes(c.key)){
   c.enabled=false;c.permitted=false;c.state='已关闭';c.note='此前已完成的旧任务'
  }
  await page.route('**/*',async route=>{
   const req=route.request(),url=new URL(req.url())
   if(req.method()!=='GET'){writes.push(req.url());return route.abort()}
   if(url.origin!==base.origin)return route.abort()
   if(!url.pathname.startsWith('/api/v1/'))return route.continue()
   const path=url.pathname.slice(8)
   requests.push(path)
   if(path==='runtime')return route.fulfill({json:runtime})
   if(path==='center/kpis/summary'&&fail)return route.fulfill({status:503,json:{detail:'offline'}})
   if(path==='center/kpis/summary')return route.fulfill({json:{as_of:new Date().toISOString(),admitted:0,businesses:6,feed:{status:'等待连接'},tasks:{states:{running:1},blocked:2},metrics:{added:{value:rows},fresh:{value:0.125},complete:{value:0.9959}}}})
   if(path==='simulation')return route.fulfill({json:{accounts:['A','B','shadow','replay'].map(id=>({id,name:id+'模拟账户'.repeat(12),mode:id.length===1?'manual':id,status:'NORMAL'}))}})
   if(path.startsWith('simulation/accounts/'))return route.fulfill({json:{
    book:{id:path.slice(-1),mode:'manual',seq:9,chain:'chain',fills:1,cash:900000,realized:0},
    metrics:{nav:1000000,market:100000,available:900000,unrealized:12345,cost:120,pnl:path.endsWith('A')?12345:-9876,today:120,net_return:0.0123}
   }})
   if(path==='autonomous')return route.fulfill({json:{
    scheduler:{state:'RUNNING'},agents:[],evaluation:{evaluation_time:'2026-12-29T08:00:00Z',observations:{
     account_errors:fail?['A']:[],account_faults:[],accounts:['A','B'].map(account=>({
      account,mode:'manual',chain:account==='A'?'chain':'earlier',seq:9,cash_cents:900000,pnl_cents:account==='A'?12345:-9876,fills:1,
      reconciliation:{nav_cents:1000000,market_cents:100000,available_cents:rows===456?899999:900000,realized_cents:0,unrealized_cents:12345,execution_cost_cents:120,retained_marks:0}
     }))
    }}
   }})
   return route.continue()
  })
  // Both the initial GET and the event stream must describe the same fixture.
  await page.addInitScript(()=>{
   const original=window.fetch.bind(window)
   window.fetch=(url,options)=>{
    if(!String(url).endsWith('/runtime/events'))return original(url,options)
    const body=new ReadableStream({start(controller){
     window.publishRuntime=data=>controller.enqueue(new TextEncoder().encode('event: runtime\ndata: '+JSON.stringify({...data,observed:new Date().toISOString()})+'\n\n'))
     options.signal.addEventListener('abort',()=>controller.close())
    }})
    return Promise.resolve(new Response(body,{headers:{'Content-Type':'text/event-stream'}}))
   }
  })
  const publish=revision=>page.evaluate(data=>window.publishRuntime(data),{
   ...runtime,activity:[],collection:{},kpi_revisions:{data:revision,evolution:revision,simulation:revision,training:'A',factor:'A'}
  })
  await page.clock.install()
  await page.goto(base+'#/overview')
  await page.waitForFunction(()=>!!window.publishRuntime)
  await publish('initial')
  const cards=page.locator('.overview-center')
  try{await cards.first().waitFor()}
  catch(e){console.error({width,errors,requests,body:(await page.locator('body').innerText()).slice(0,400)});throw e}
  // Workspace navigation lives outside the overview. No action may appear in the overview itself.
  assert.equal(await page.locator('main.overview').count(),1)
  assert.equal(await page.locator('main.overview button,main.overview input,main.overview textarea,main.overview select,.system-overview summary,[role=switch],.rc-bar,.rc-stage').count(),0)
  assert.equal(await page.getByRole('button',{name:/^(启动|暂停|停止|保存|重试|补采|授权|修改配置|刷新|立即重连)/}).count(),0)
  assert.deepEqual((await cards.locator('h3').allTextContents()).map(name=>name.trim()),['数据管理中心','模型研发中心','策略研究与验证中心','模拟交易中心','系统运维中心'])
  const trading=page.locator('[data-center=trading-center]')
  const data=page.locator('[data-center=data-center]')
  await data.getByText('123',{exact:true}).waitFor()
  await data.getByText('12.50%',{exact:true}).waitFor()
  await data.getByText('99.59%',{exact:true}).waitFor()
  await trading.getByText('$123.45',{exact:true}).waitFor()
  await trading.getByText('-$98.76',{exact:true}).waitFor()
  await trading.getByText('逐笔核对相符',{exact:true}).waitFor()
  assert.equal(await trading.getByText('待核对',{exact:true}).count(),1)
  assert.equal(await trading.getByText('$9,000.00',{exact:true}).count(),2)
  assert(!requests.some(p=>/evaluations|paper\/|shadow|replay/.test(p)))
  await page.waitForFunction(()=>[...document.querySelectorAll('.overview-center')].every(c=>c.getAttribute('aria-busy')==='false'))
  assert.equal(await page.locator('[data-center=model-center] .center-state').innerText(),'已关闭')
  assert(!(await page.locator('[data-center=model-center]').innerText()).includes('此前已完成的旧任务'))
  const layout=await page.evaluate(()=>{
   const cells=[...document.querySelectorAll('table :is(td,th)')]
   const broken=cells.filter(c=>{
    const range=document.createRange()
    range.selectNodeContents(c)
    const lines=[...range.getClientRects()].filter(r=>r.width&&r.height).map(r=>r.y+r.height/2)
    return getComputedStyle(c).whiteSpace!=='nowrap'||Math.max(...lines)-Math.min(...lines)>8||c.scrollWidth>c.clientWidth+1
   })
   const box=document.querySelector('.overview-center .scroll')
   return {overflow:document.documentElement.scrollWidth-innerWidth,broken:broken.length,cells:cells.length,scroll:box.scrollWidth>box.clientWidth&&getComputedStyle(box).overflowX==='auto'}
  })
  assert(layout.overflow<=1&&layout.cells>10&&!layout.broken&&layout.scroll,JSON.stringify(layout))
  const reads=()=>requests.filter(p=>p==='center/kpis/summary').length
  const before=reads()
  await page.clock.fastForward(6500)
  await publish('initial')
  await page.evaluate(()=>new Promise(resolve=>setTimeout(resolve,150)))
  assert.equal(reads(),before,'unchanged messages must not refresh the dashboard')
  fail=true
  await publish('failure')
  await data.getByText('数据受限',{exact:true}).waitFor()
  await trading.getByText('核对异常',{exact:true}).waitFor()
  assert.equal(await data.getByText('123',{exact:true}).count(),1)
  await data.getByText('数据过期',{exact:true}).waitFor()
  assert(await trading.getByText('$123.45',{exact:true}).isVisible())
  fail=false;rows=456
  await publish('recovered')
  await data.getByText('456',{exact:true}).waitFor()
  await trading.getByText('待核对',{exact:true}).nth(1).waitFor()
  assert.equal(await trading.getByText('逐笔核对相符',{exact:true}).count(),0)
  assert.deepEqual(writes,[])
  assert.deepEqual(errors,[])
  console.log({width,...layout,autoRecovery:true,centers:await cards.count(),writes:writes.length})
  await page.waitForFunction(()=>[...document.querySelectorAll('.overview-center')].every(c=>c.getAttribute('aria-busy')==='false'))
  await page.close()
 }
}finally{await browser.close()}
