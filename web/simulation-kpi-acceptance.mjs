import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'

if(process.env.AFQ_KPI_ISOLATED!=='1')throw Error('Requires the isolated simulation fixture')
const browser=await chromium.launch({channel:'chrome',headless:true})
const page=await browser.newPage({locale:'zh-CN',reducedMotion:'reduce',viewport:{width:1920,height:1080}})
const failures=[]
let fallback=false,corrupt=false,repairs=0,reads=0,health=0,histories=0
page.setDefaultTimeout(18000)
page.on('pageerror',e=>failures.push(String(e)))
page.on('response',r=>{if(r.status()>=400)failures.push(r.url()+' '+r.status())})
page.on('request',r=>{
 if(r.url().includes('/kpi/stream')) {
  assert.equal(new URL(r.url()).search,'')
  assert.equal(r.headers().accept,'text/event-stream')
 }
})
page.on('request',request=>{
 if(request.url().endsWith('/accounts/a/kpi'))reads++
 if(request.url().endsWith('/accounts/a/kpi/health'))health++
 if(request.url().includes('/accounts/a/kpi/history?'))histories++
 if(corrupt&&request.url().endsWith('/accounts/b/kpi'))repairs++
})
await page.route('**/kpi/stream',async route=>{
 if(fallback)return route.abort()
 if(!corrupt)return route.continue()
 const response=await page.request.get(route.request().url().replace(/\/stream$/,''))
 const k=await response.json()
 const base={account:k.account,base_revision:k.revision,base_seq:k.seq,seq:k.seq,revision:k.revision,topics:['account'],full:false}
 const first={...k,frame:0,full:true,topics:['snapshot']}
 const frames=[first,{...base,frame:1},{...base,frame:1},{...base,frame:3,metrics:{...k.metrics,nav:123}}]
 await route.fulfill({contentType:'text/event-stream',body:frames.map(v=>'data: '+JSON.stringify(v)+'\n\n').join('')})
})
const port=Number(process.env.AFQ_KPI_PORT)
assert.ok(Number.isInteger(port)&&port>0&&port<=65535&&port!==8888,'isolated local port required')
const baseURL='http://127.0.0.1:'+port
const cash=(v,signed=false)=>(v<0?'−':v>0&&signed?'+':'')+'$'+(Math.abs(v)/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})
const pct=v=>v==null?'—':(v*100).toFixed(2)+'%'
async function verifyCards(stage){
 const k=await page.request.get(baseURL+'/api/v1/simulation/accounts/a/kpi').then(r=>r.json())
 await page.locator('.sim-dashboard[data-revision="'+k.revision+'"][data-seq="'+k.seq+'"]').waitFor()
 const m=k.metrics
 const actual=await page.locator('.sim-metric b').evaluateAll(nodes=>nodes.map(el=>[el.innerText,getComputedStyle(el).color]))
 assert.deepEqual(actual.map(v=>v[0]),[cash(m.nav),cash(m.today,true),cash(m.pnl,true),cash(m.available),cash(m.market),pct(m.current_dd),pct(k.daily_use),k.level])
 const colors=actual.map(v=>v[1])
 assert.equal(colors[0],'rgb(136, 223, 255)')
 if(m.today)assert.equal(colors[1],m.today>0?'rgb(65, 235, 190)':'rgb(255, 144, 155)')
 if(m.pnl)assert.equal(colors[2],m.pnl>0?'rgb(65, 235, 190)':'rgb(255, 144, 155)')
 assert.equal(colors[6],k.daily_use>=1?'rgb(255, 144, 155)':k.daily_use>=.8?'rgb(255, 209, 121)':k.daily_use>=.6?'rgb(135, 202, 255)':'rgb(65, 235, 190)')
 assert.equal(colors[7],k.level==='正常'?'rgb(65, 235, 190)':k.level==='预警'?'rgb(255, 209, 121)':'rgb(255, 144, 155)')
 console.log(stage,'8/8 cards',k.revision,k.level,pct(k.daily_use),colors[6])
 return k
}
async function check(label){
 const data=await page.evaluate(()=>{
  const issues=[]
  if(document.documentElement.scrollWidth>innerWidth+1){
   issues.push('page overflow '+document.documentElement.scrollWidth)
   for(const el of document.querySelectorAll('body *')){
    const rect=el.getBoundingClientRect()
    if(rect.right>innerWidth+1&&!el.closest('.scroll')&&issues.length<10)
     issues.push([el.tagName,el.className,Math.round(rect.left),Math.round(rect.right)])
   }
  }
  let cells=0
  for(const row of document.querySelectorAll('.sim tr,dialog[open] tr')){
   if(!row.getClientRects().length)continue
   if(!row.closest('.scroll'))issues.push('no scroll')
   for(const cell of row.cells){
    cells++
    const range=document.createRange()
    range.selectNodeContents(cell)
    const lines=[...range.getClientRects()].filter(r=>r.height&&r.width).map(r=>(r.bottom+r.top)/2)
    if(getComputedStyle(cell).whiteSpace!=='nowrap'||Math.max(...lines)-Math.min(...lines)>8||cell.scrollWidth>cell.clientWidth+1)
      issues.push(cell.textContent.slice(0,40))
   }
  }
  for(const key of document.querySelectorAll('.sim-metric b,.sim-metric>span')){
   if(key.scrollWidth>key.clientWidth+1)issues.push('card overflow '+key.innerText)
  }
  return {issues,cells}
 })
 console.log(label,JSON.stringify(data))
 assert(data.cells>0)
 assert.deepEqual(data.issues,[])
}
try{
 await page.goto(baseURL+'/#/trading-center')
 const select=page.getByLabel('切换模拟账户')
 await select.selectOption('a')
 await page.locator('.sim-state').getByText(/实时推送/).waitFor()
 assert.equal(await page.locator('.sim-metric').count(),8)
 const period=page.getByLabel('收益统计区间')
 await page.locator('.sim-dashboard canvas').first().waitFor()
 await page.getByText(/区间绩效 · 20/).waitFor()
 await check('desktop')
 await verifyCards('initial')
 const firstHistory=histories
 await page.screenshot({path:'.dev/kpi5/desktop.png'})
 const nav=page.locator('.sim-metric b').first()
 const original=await nav.innerText()
 const daily=page.locator('.sim-metric b').nth(1)
 const originalColor=await daily.evaluate(e=>getComputedStyle(e).color)
 const before=Date.now()
 const response=await page.request.post(baseURL+'/__test__/tick')
 assert.equal(response.status(),200)
 await page.waitForFunction(v=>document.querySelector('.sim-metric b').innerText!==v,original)
 console.log('Account update',Date.now()-before,'ms')
 assert.notEqual(await daily.evaluate(e=>getComputedStyle(e).color),originalColor)
 await verifyCards('market')
 await page.locator('.sim-summary[data-version="2"]').waitFor()
 assert.ok(histories>firstHistory,'outcome must invalidate history')
 assert.equal(reads,0,'live SSE may not depend on REST polling')
 const data=await page.request.get(baseURL+'/api/v1/simulation/accounts/a/kpi').then(r=>r.json())
 assert.equal((await nav.innerText()).replaceAll(',',''),'$'+(data.metrics.nav/100).toFixed(2))
 for(const name of ['当日执行质量','预测到期与投资贡献','收益归因','自主任务与系统健康','运行与对账','回测、模拟交易']){
  await page.locator('.sim-dashboard summary').filter({hasText:name}).first().click()
 }
 await page.getByText(/窗口核验 1/).waitFor()
 await page.locator('table[aria-label="绩效对照"]').waitFor()
 for(const width of [2560,1920,1440,1366,1280,1024,768,390,320]){
  await page.setViewportSize({width,height:900})
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
  await check(width+'px')
 }
 await period.selectOption('60')
 await page.getByText(/区间绩效 · 24/).click()
 await page.getByText('夏普比率',{exact:false}).first().waitFor()
 await period.selectOption('today')
 await page.locator('.sim-dashboard canvas').first().waitFor()
 await page.getByText(/分时事件/).click()
 await page.setViewportSize({width:390,height:844})
 await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
 await page.screenshot({path:'.dev/kpi5/mobile.png'})
 await check('mobile')
 await page.getByText('查看原因',{exact:true}).first().click()
 await page.getByRole('dialog',{name:'模拟交易记录'}).waitFor()
 await check('drawer')
 await page.getByRole('dialog',{name:'模拟交易记录'}).getByRole('button',{name:'关闭',exact:true}).click()
 corrupt=true
 await select.selectOption('b')
 await page.locator('.sim-state').getByText(/轮询备用/).waitFor()
 assert.ok(repairs>=1,'missing frame must request a new snapshot')
 assert.match(await page.locator('.sim-metric b').first().innerText(),/30,000/)
 corrupt=false
 await select.selectOption('a')
 await page.locator('.sim-state').getByText(/实时推送/).waitFor()
 fallback=true
 await select.selectOption('b')
 await page.locator('.sim-state').getByText(/轮询备用/).waitFor()
 assert.match(await page.locator('.sim-metric b').first().innerText(),/30,000/)
 assert.equal(await page.locator('.sim-dashboard table[aria-label="最近决策"]').count(),0)
 fallback=false
 await select.selectOption('a')
 await page.locator('.sim-state').getByText(/实时推送/).waitFor()
 await page.getByText('查看持仓',{exact:true}).click()
 await check('reconnected')
 await page.setViewportSize({width:320,height:690})
 await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
 await check('320px')
 const healthy=health
 const snapshots=reads
 for(const step of [1,2,3]){
  assert.ok((await page.request.post(baseURL+'/__test__/drawdown/'+step)).ok())
  const k=await verifyCards('drawdown '+step)
  if(step===1)assert.ok(k.daily_use>=.8&&k.daily_use<1)
  if(step===2)assert.ok(k.daily_use>=1)
 }
 await page.locator('.sim-summary[data-version="5"]').waitFor()
 assert.equal(reads,snapshots,'market updates must not fetch full snapshots')
 const deadline=Date.now()+10000
 while(health===healthy&&Date.now()<deadline)await page.waitForTimeout(200)
 assert.ok(health>healthy,'no independent health heartbeat')
 await check('risk')
 assert.deepEqual(failures,[])
 console.log('simulation-kpi passed')
}catch(e){
 await page.screenshot({path:'.dev/kpi5/failure.png'})
 console.log(failures,(await page.locator('body').innerText()).slice(-1100))
 throw e
}finally{await browser.close()}
