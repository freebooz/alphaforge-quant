// A separate read-only contract check. It never imports the app or seeds a market/account.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'

const server=new URL(process.env.AFQ_URL||'http://127.0.0.1:8888')
assert(['localhost','127.0.0.1'].includes(server.hostname))
const api='/api/v1/center/kpis'
const health=await (await fetch(new URL('/health/ready',server))).json()
assert.equal(health.ready,true)
assert.equal(health.environment,'paper')
assert.equal(health.live_trading,false)

const widths=[1920,1680,1440,1366,1280,1024,768,390,320]
const number=n=>n.toLocaleString('zh-CN',{maximumFractionDigits:2})
const pct=n=>(100*n).toFixed(2)+'%'
const render=({value:v,unit:u})=>v==null?'待核验':u==='%'?pct(v):u==='日'?v:number(v)+' '+u
const browser=await chromium.launch({headless:true,channel:'chrome'})
// Optionally check the candidate dist against GET-only local data before deployment.
const candidate=process.argv.includes('--preview')?await (await import('vite')).preview({
 preview:{host:'127.0.0.1',port:0,open:false,proxy:{'/api':server.origin,'/health':server.origin}}
}):null
const base=candidate?new URL('http://127.0.0.1:'+candidate.httpServer.address().port):server
console.log(candidate?'candidate preview':'served application')
try{
 const page=await browser.newPage({locale:'zh-CN',viewport:{width:1920,height:1000}})
 page.setDefaultTimeout(26000)
 const errors=[],writes=[],streams=[],responses=[]
 page.on('pageerror',err=>errors.push(err.message))
 page.on('console',msg=>{if(msg.type()==='error'){
  const resource=msg.location().url
  errors.push([msg.text().slice(0,180),resource?new URL(resource,base).pathname:'unknown'])
 }})
 page.on('requestfailed',r=>{
  const failure=r.failure()?.errorText
  if(failure!=='net::ERR_ABORTED')console.log('Request error',new URL(r.url()).pathname,failure)
 })
 await page.route('**/*',route=>{
  const req=route.request(),url=new URL(req.url())
  if(req.method()!=='GET'||url.origin!==base.origin){writes.push([req.method(),url.pathname]);return route.abort()}
  if(url.pathname.endsWith('/events'))streams.push(url.pathname)
  return route.continue()
 })
 page.on('response',res=>{
  const path=new URL(res.url()).pathname
  if(res.status()>=400)errors.push([path,res.status()])
  if([api,api+'/summary'].includes(path))responses.push(res)
 })
 const pathIs=path=>res=>new URL(res.url()).pathname===path
 async function load(route,path){
  const wait=page.waitForResponse(pathIs(path))
  await page.goto(base.href+'#/'+route)
  return (await wait).json()
 }
 const first=await load('data-center',api)
 const cards=page.locator('.dc-metric')
 await cards.first().waitFor()
 assert.equal(await cards.count(),12)
 assert.equal(await page.locator('.dc-gate').count(),6)
 assert.equal(first.windows.length,11)
 assert.equal(new Set(first.feed.symbols.map(r=>r.symbol)).size,first.feed.target)
 assert.equal(first.uses.filter(r=>r.status==='可用').length,first.admitted)
 const yr=first.windows.find(r=>r.years===1)
 if(yr.expected)assert.equal(first.metrics.complete.value,yr.observed/yr.expected)
 const t=first.tasks.today
 assert.equal(first.metrics.success.value,t.finished?t.succeeded/t.finished:null)
 if(first.flow.batches!==first.flow.measured)assert.equal(first.metrics.added.value,null)
 if(!first.feed.regular||!first.feed.connected)assert.equal(first.metrics.fresh.value,null)
 for(const [id,m] of Object.entries(first.metrics)){
  assert.equal(await page.locator('[data-kpi="'+id+'"] strong').innerText(),render(m),id)
 }
 // The initial SSE handshake can arrive inside the two-second server cache window.
 // Require a newer snapshot within the dashboard expiry period, never accept regression.
 let next=first
 const deadline=Date.now()+12000
 for(let n=0;n<4&&Date.parse(next.as_of)===Date.parse(first.as_of);n++){
  const remaining=deadline-Date.now()
  assert(remaining>0,'KPI refresh exceeded expiry')
  next=await (await page.waitForResponse(pathIs(api),{timeout:remaining})).json()
  assert(Date.parse(next.as_of)>=Date.parse(first.as_of),'Out of order KPI response')
 }
 assert(Date.parse(next.as_of)>Date.parse(first.as_of),'KPI cache did not advance')
 assert(Date.parse(next.as_of)-Date.parse(first.as_of)<=12000,'KPI snapshot stale')
 await page.locator('.dc-tools').filter({hasText:'共享事件推送'}).first().waitFor()
 assert.equal(streams.filter(s=>s.endsWith('/runtime/events')).length,1)
 assert(!streams.some(s=>s.endsWith('/kpis/events')))
 console.log({first:first.as_of,second:next.as_of,streams:[...streams]})
 for(const details of await page.locator('.dc details').all()){
  if(!await details.evaluate(n=>n.open))await details.locator('summary').first().click()
 }
 for(const width of widths){
  await page.setViewportSize({width,height:950})
  const layout=await page.evaluate(async()=>{
   await document.fonts.ready
   await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))
   const cells=[...document.querySelectorAll('.dc th,.dc td')].filter(el=>el.offsetWidth)
   const multiline=cells.filter(el=>{
    const r=document.createRange()
    r.selectNodeContents(el)
    const a=[...r.getClientRects()].filter(t=>t.width&&t.height).map(t=>t.top+t.height/2)
    return a.length&&Math.max(...a)-Math.min(...a)>6
   })
   const clipped=[...document.querySelectorAll('.dc-metric strong')].filter(e=>e.scrollWidth>e.clientWidth+1)
   const cards=[...document.querySelectorAll('.dc-metric')]
   const columns=new Set(cards.map(n=>n.getBoundingClientRect().left)).size
   return {width:innerWidth,columns,overflow:document.documentElement.scrollWidth-innerWidth,
           cells:cells.length,wrapped:multiline.length,clipped:clipped.length}
  })
  console.log(layout)
  assert(layout.cells>100&&!layout.wrapped&&!layout.clipped&&layout.overflow<=1)
  if(width>=1440)assert.equal(layout.columns,4)
 }
 const s=await load('overview',api+'/summary')
 const overview=page.locator('.system-overview [data-center="data-center"]')
 await overview.locator('dd').first().waitFor()
 const v=id=>s.metrics[id].value
 const format=(id,fn,empty='—')=>v(id)==null?empty:fn(v(id))
 const expected=[s.feed.status,format('fresh',pct,'待核验'),format('rate',number,'暂无样本'),
   format('added',number,'待核验'),format('complete',pct),format('score',number),
   s.admitted+' / '+s.businesses,String(s.tasks.blocked)]
 await page.waitForFunction(()=>document.querySelector('.system-overview [data-center="data-center"] dd')?.textContent!=='—')
 assert.deepEqual((await overview.locator('dd').allTextContents()).map(v=>v.trim()),expected)
 assert.equal(await page.locator('main.overview button,main.overview input,main.overview select,.rc-bar').count(),0)
 // Check actual detail cells and controls. No action that changes state is clicked.
 await page.goto(base.href+'#/sources?tab=providers')
 const hub=page.getByTestId('center')
 await hub.getByRole('button',{name:'证券覆盖',exact:true}).click()
 await hub.locator('tbody tr button').first().click()
 const dialog=page.locator('dialog.drawer[open]')
 await dialog.getByText(/历史指数成分区间/).waitFor()
 let checked=0
 for(const width of widths){
  await page.setViewportSize({width,height:950})
  const result=await dialog.evaluate(async el=>{
   await Promise.all(el.getAnimations().map(a=>a.finished.catch(()=>{})))
   await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))
   const cells=[...el.querySelectorAll('td,th')].filter(c=>c.offsetWidth)
   const bad=cells.filter(c=>{
    const r=document.createRange()
    r.selectNodeContents(c)
    const ys=[...r.getClientRects()].filter(b=>b.width&&b.height).map(b=>b.top+b.height/2)
    return ys.length&&Math.max(...ys)-Math.min(...ys)>6
   })
   const rect=el.querySelector('.drawer-close').getBoundingClientRect()
   return {cells:cells.length,bad:bad.length,overflow:document.documentElement.scrollWidth-innerWidth,visible:rect.x>=0&&rect.right<=innerWidth+1}
  })
  assert(result.cells>0&&!result.bad&&result.overflow<=1&&result.visible,JSON.stringify({width,result}))
  checked+=result.cells
 }
 await dialog.getByRole('button',{name:'关闭',exact:true}).click()
 console.log('Drawer cells checked',checked)
 await hub.getByRole('button',{name:'业务准入与需求',exact:true}).click()
 await hub.getByTestId('center-governance').waitFor()
 assert.equal(await hub.getByRole('button',{name:'巡检分区并同步需求'}).count(),0)
 await page.goto(base.href+'#/quality?tab=gaps')
 await page.locator('main tbody tr td').first().waitFor()
 assert.equal(await page.getByRole('button',{name:'申请补采'}).count(),0)
 await page.getByRole('link',{name:'控制面板 · 历史补采'}).click()
 const controls=page.getByTestId('center')
 await controls.getByRole('button',{name:'申请补采'}).first().waitFor()
 await controls.getByRole('button',{name:'分区巡检',exact:true}).click()
 await controls.getByRole('button',{name:'巡检分区并同步需求'}).waitFor()
 await controls.getByRole('button',{name:'任务复核',exact:true}).click()
 await controls.getByText('需关注的采集任务',{exact:true}).waitFor()
 assert.deepEqual(writes,[])
 assert.deepEqual(errors,[])
 console.log({readings:responses.length,overview:expected,writes,errors})
}finally{
 await browser.close()
 candidate?.httpServer.closeAllConnections()
 candidate?.httpServer.close()
}
