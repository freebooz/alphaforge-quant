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
try{
 for(const width of [1440,390,320]){
  const page=await browser.newPage({viewport:{width,height:920}})
  page.setDefaultTimeout(10000)
  let fail=false
  const errors=[],writes=[],periods=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.route('**/*',route=>{
   const req=route.request(),url=new URL(req.url())
   if(req.method()!=='GET'){writes.push(req.url());return route.abort()}
   if(url.origin!==base)return route.abort()
   const p=url.pathname
   if(p==='/health/ready')return route.fulfill({json:{ready:true,environment:'paper',live_trading:false,login_required:false}})
   if(p==='/api/v1/workbench')return route.fulfill({json:{role:'viewer'}})
   if(p.endsWith('/kpis/events'))return route.fulfill({contentType:'text/event-stream',body:'event: status\ndata: {}\n\n'})
   if(p.endsWith('/kpis/trends')){
    periods.push(url.searchParams.get('period'))
    return route.fulfill({json:{points:[{at:1,rate:2},{at:60001,rate:3}],step:1}})
   }
   if(p.endsWith('/center/kpis'))return route.fulfill(fail?{status:503,json:{detail:'offline'}}:{json:snapshot})
   if(p.startsWith('/api/'))return route.fulfill({json:{}})
   return route.continue()
  })
  await page.goto(base+'/#/data-center')
  await page.locator('.dc-metric').first().waitFor()
  assert.equal(await page.locator('.dc-metric').count(),8)
  assert.equal(await page.locator('.dc-gate').count(),6)
  assert.equal(await page.locator('.dc .module-grid a').count(),5)
  assert.match(await page.locator('[data-kpi=complete]').innerText(),/53.96%/)
  for(const card of await page.locator('.dc-metric').all()){
   await card.click()
   assert(await page.evaluate(()=>document.activeElement.id.startsWith('dc-')))
  }
  for(const range of ['15m','1h','24h','7d','30d']){
   await Promise.all([page.waitForResponse(r=>r.url().endsWith('period='+range)),page.getByLabel('趋势时间范围').selectOption(range)])
   assert(periods.includes(range))
  }
  for(const item of await page.locator('.dc details summary').all())await item.click()
  const layout=await page.evaluate(()=>{
   const cells=[...document.querySelectorAll('.dc th,.dc td')]
   const wrapped=cells.filter(c=>{const r=document.createRange();r.selectNodeContents(c);return r.getClientRects().length>1})
   return {width:innerWidth,overflow:document.documentElement.scrollWidth-innerWidth,cells:cells.length,wrapped:wrapped.length}
  })
  console.log(layout)
  assert(layout.cells>100&&layout.wrapped===0&&layout.overflow<=1)
  fail=true
  await page.getByRole('button',{name:'刷新',exact:true}).click()
  await page.locator('.dc [role=alert]').waitFor()
  assert.equal(await page.locator('.dc-metric').count(),8)
  fail=false
  await page.getByRole('button',{name:'刷新',exact:true}).click()
  await page.locator('.dc [role=alert]').waitFor({state:'hidden'})
  assert.deepEqual(errors,[])
  assert.deepEqual(writes,[])
  await page.close()
 }
}finally{await browser.close();server.httpServer.closeAllConnections();server.httpServer.close()}
