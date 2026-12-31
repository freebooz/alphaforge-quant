// Serve the compiled app locally, with an isolated read-only test backend.
import {preview} from 'vite'
import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'

const server=await preview({preview:{host:'127.0.0.1',port:0,open:false}})
const base='http://127.0.0.1:'+server.httpServer.address().port
const browser=await chromium.launch({channel:'chrome',headless:true})
const timestamp=new Date().toISOString()
const snapshot={
 as_of:timestamp,assessed:timestamp,enabled:true,configured:true,open:2,valid:6313779,total:6314430,checked:100,
 stock:{target:1607,covered:1540,pools:[{name:'归档代码',target:1607,covered:1540}]},
 feed:{regular:true,connected:true,status:'覆盖不足',enabled:true,feed:'IEX',alert:true,selected:2,target:3,confirmed:1,received:1,fresh:1,
  held:0,held_fresh:0,latency:[4,211,360],commit:[10,120,900],samples:35,age_limit_ms:15000,
  unplanned:['M'],missing:['A'],unconfirmed:['A'],halted:[],held_missing:[],ratio:1/3},
 uses:['factor','training','backtest','validation','paper','risk'].map(key=>({key,status:'禁止使用',minimum:95,required:1,ok:0,reasons:['长时间范围数据缺失'.repeat(22)]})),
 flow:{added:3,revised:4,duplicates:5,rejected:6,rate:13.5,rx:23,bytes_s:100},
 tasks:{states:{running:1},problems:[{key_id:'bars/TEST'.repeat(40),state:'retry',message:'检查失败'.repeat(75)}],backfill:{planned:201,done:98},blocked:1},
 archive:{actions:3,unusual:1,gaps:1},
 windows:[1,5,10,20,30,50].map(years=>({years,days:12604,complete:2,unknown_days:1,observed:3407237,priced:6312168,records:6313779,expected:6314430,latest:'2026-01-23'})),
 quality:{grade:'C',score:91,points:{accuracy:11},veto:[]},weights:{accuracy:20},readiness:0,
 providers:[{provider:'provider'.repeat(32),ready:true,limit:800,used:51,current:1,tasks:2,ok:1}],
 incidents:{counts:{repair:1},items:[{id:'a',part_id:'b',stream:'x'.repeat(130),state:'repair',reason:'待复验'}],effects:[],notices:[{kind:'revalidation',target:'q'.repeat(140)}]}}
snapshot.partitions=[{stream:'test',kind:'归档',checks:{},provider:'local'}]
snapshot.feed.symbols=[{symbol:'TEST',name:'长证券名称'.repeat(40),reasons:['持仓','委托'],valid:false,status:'待核验'}]
snapshot.admitted=0
snapshot.scheduled=true
snapshot.metrics=Object.fromEntries(Object.entries({covered:1540,valid:6313779,added:3,rate:13.5,fresh:1/3,lag:211,complete:0.5396,last_day:'2026-01-23',score:91,readiness:0,success:null,issues:2}).map(([id,value])=>[id,{id,value,name:id,unit:['complete','readiness','fresh','success'].includes(id)?'%':id==='last_day'?'日':'条',calculated_at:timestamp,status:'已统计'}]))
try{
 for(const width of [1920,1680,1440,1366,1280,1024,768,390,320]){
  const page=await browser.newPage({viewport:{width,height:920}})
  page.setDefaultTimeout(10000)
  let fail=false,events=0,requests=0,old=false,slow=false
  snapshot.metrics.added.value=3
  const errors=[],writes=[],periods=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.route('**/*',route=>{
   const req=route.request(),url=new URL(req.url())
   if(req.method()!=='GET'){writes.push(req.url());return route.abort()}
   if(url.origin!==base)return route.abort()
   const p=url.pathname
   if(p==='/health/ready')return route.fulfill({json:{ready:true,environment:'paper',live_trading:false,login_required:false}})
   if(p==='/api/v1/workbench')return route.fulfill({json:{role:'dev'}})
   if(p.endsWith('/kpis/events'))events++
   if(p.endsWith('/kpis/events'))return route.fulfill({contentType:'text/event-stream',body:'event: status\ndata: {}\n\n'})
   if(p.endsWith('/kpis/trends')){
    periods.push(url.searchParams.get('period'))
    return route.fulfill({json:{points:[{at:1,rate:2},{at:60001,rate:3}],step:1}})
   }
   if(p.endsWith('/center/kpis')){
    requests++
    if(slow)return new Promise(resolve=>setTimeout(()=>resolve(route.abort().catch(()=>{})),9900))
    if(old)return route.fulfill({json:{...snapshot,as_of:timestamp,metrics:{...snapshot.metrics,added:{...snapshot.metrics.added,value:999999}}}})
    snapshot.as_of=new Date().toISOString()
   }
   if(p.endsWith('/center/kpis'))return route.fulfill(fail?{status:503,json:{detail:'offline'}}:{json:snapshot})
   if(p.startsWith('/api/'))return route.fulfill({json:{}})
   return route.continue()
  })
  await page.goto(base+'/#/data-center')
  await page.locator('.dc-metric').first().waitFor()
  assert.equal(await page.locator('.dc-metric').count(),12)
  assert.deepEqual(await page.locator('[data-tier="1"]').evaluateAll(ns=>ns.map(n=>n.dataset.kpi)),
    ['covered','valid','rate','fresh','complete','score','readiness','issues'])
  assert.deepEqual(await page.locator('[data-tier="1"] .dc-title').evaluateAll(ns=>ns.map(n=>n.firstChild.textContent.trim())),
    ['有效覆盖证券','有效数据总量','实时采集速度','实时行情状态','历史数据完整率','数据质量评分','业务数据可用率','待处理异常'])
  const colors=await page.locator('.dc-metric').evaluateAll(ns=>Object.fromEntries(ns.map(n=>
    [n.dataset.kpi,getComputedStyle(n.querySelector('strong')).color])))
  assert.equal(colors.readiness,'rgb(255, 120, 103)')
  assert.equal(colors.fresh,colors.readiness)
  assert.equal(colors.complete,'rgb(255, 208, 68)')
  assert.equal(colors.success,'rgb(179, 191, 210)')
  assert.equal(await page.locator('.access-table tbody tr').count(),6)
  assert.equal(await page.locator('.dc-gate').count(),6)
  assert.equal(await page.locator('.dc .module-grid a').count(),6)
  assert.match(await page.locator('[data-kpi=complete]').innerText(),/53.96%/)
  const tabs=['kpi','history','uses','volume','issues','inventory']
  const selectTab=async id=>{
   await page.locator('#tab-'+id).click()
   assert.deepEqual(await page.locator('.dc-panel:visible').evaluateAll(ns=>ns.map(n=>n.id)),['panel-'+id])
   assert.equal(await page.locator('#tab-'+id).getAttribute('aria-selected'),'true')
  }
  for(const id of tabs)await selectTab(id)
  await page.keyboard.press('Home')
  await page.locator('#panel-kpi').waitFor()
  for(const card of await page.locator('.dc-metric').all()){
   await card.click()
   assert(await page.evaluate(()=>document.activeElement.id.startsWith('dc-')))
   await selectTab('kpi')
  }
  for(const range of ['15m','1h','24h','7d','30d']){
   await Promise.all([page.waitForResponse(r=>r.url().endsWith('period='+range)),page.getByLabel('趋势时间范围').selectOption(range)])
   assert(periods.includes(range))
  }
  const layout={width,overflow:0,cells:0,wrapped:0}
  for(const id of tabs){
  await selectTab(id)
  for(const item of await page.locator('.dc-panel:visible details summary').all())await item.click()
  const part=await page.evaluate(()=>{
   const cells=[...document.querySelectorAll('.dc-panel:not([style*="display: none"]) :is(th,td)')]
   // Inline icons and buttons contribute separate rectangles on the same line.
   const wrapped=cells.filter(c=>{
    const walker=document.createTreeWalker(c,NodeFilter.SHOW_TEXT)
    const range=document.createRange()
    let top=-Infinity,bottom=Infinity
    while(walker.nextNode()){
     if(!walker.currentNode.textContent.trim())continue
     range.selectNodeContents(walker.currentNode)
     for(const rect of range.getClientRects()){
      if(!rect.width||!rect.height)continue
      top=Math.max(top,rect.top)
      bottom=Math.min(bottom,rect.bottom)
     }
    }
    return c.querySelector('br')||top>=bottom
   })
   return {width:innerWidth,overflow:document.documentElement.scrollWidth-innerWidth,cells:cells.length,wrapped:wrapped.length}
  })
  layout.cells+=part.cells
  layout.wrapped+=part.wrapped
  layout.overflow=Math.max(layout.overflow,part.overflow)
  }
  await selectTab('kpi')
  const truncated=await page.locator('.dc-metric strong').evaluateAll(nodes=>nodes.some(n=>n.scrollWidth>n.clientWidth+1))
  assert(!truncated)
  console.log(layout)
  if(width===1440){
   snapshot.metrics.added.value=9321
   await page.locator('[data-kpi=added] strong').filter({hasText:'9,321'}).waitFor()
   assert(events>=2&&requests<12)
  }
  assert(layout.cells>100&&layout.wrapped===0&&layout.overflow<=1)
  fail=true
  await page.getByRole('button',{name:'刷新',exact:true}).click()
  await page.locator('.dc [role=alert]').waitFor()
  assert.equal(await page.locator('.dc-metric').count(),12)
  fail=false
  if(width!==1440)await page.getByRole('button',{name:'刷新',exact:true}).click()
  await page.locator('.dc [role=alert]').waitFor({state:'hidden'})
  if(width===1440){
   const retry=page.getByRole('button',{name:'刷新',exact:true})
   const alert=page.locator('.dc [role=alert]')
   old=true
   await retry.click()
   await alert.waitFor()
   assert.match(await page.locator('[data-kpi=added] strong').innerText(),/9,321/)
   old=false
   await retry.click()
   await alert.waitFor({state:'hidden'})
   slow=true
   await retry.click()
   await alert.waitFor({timeout:17000})
   assert.match(await page.locator('[data-kpi=added] strong').innerText(),/9,321/)
   slow=false
   snapshot.metrics.added.value=9322
   await page.locator('[data-kpi=added] strong').filter({hasText:'9,322'}).waitFor({timeout:22000})
   await alert.waitFor({state:'hidden'})
   console.log('Old response rejected, timeout retained previous snapshot, automatic recovery passed')
  }
  assert.deepEqual(errors,[])
  assert.deepEqual(writes,[])
  await page.close()
 }
}finally{await browser.close();server.httpServer.closeAllConnections();server.httpServer.close()}
