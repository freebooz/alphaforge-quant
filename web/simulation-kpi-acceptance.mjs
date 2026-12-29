import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'

if(process.env.AFQ_KPI_ISOLATED!=='1')throw Error('Requires the isolated simulation fixture')
const browser=await chromium.launch({channel:'chrome',headless:true})
const page=await browser.newPage({locale:'zh-CN',reducedMotion:'reduce',viewport:{width:1920,height:1080}})
const failures=[]
let fallback=false
page.setDefaultTimeout(10000)
page.on('pageerror',e=>failures.push(String(e)))
page.on('response',r=>{if(r.status()>=400)failures.push(r.url()+' '+r.status())})
page.on('request',r=>{
 if(r.url().includes('/kpi/stream')) {
  assert.equal(new URL(r.url()).search,'')
  assert.equal(r.headers().accept,'text/event-stream')
 }
})
await page.route('**/kpi/stream',route=>fallback?route.abort():route.continue())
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
  for(const row of document.querySelectorAll('.sim tr')){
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
 await page.goto('http://127.0.0.1:18911/#/trading-center')
 const select=page.getByLabel('切换模拟账户')
 await select.selectOption('a')
 await page.locator('.sim-state').getByText(/实时推送/).waitFor()
 assert.equal(await page.locator('.sim-metric').count(),16)
 const period=page.getByLabel('收益统计区间')
 await page.locator('.sim-dashboard canvas').first().waitFor()
 await check('desktop')
 await page.screenshot({path:'.dev/kpi/desktop.png'})
 await period.selectOption('60')
 await page.getByText(/区间绩效 · 24/).click()
 await page.getByText('夏普比率',{exact:false}).first().waitFor()
 await period.selectOption('today')
 await page.locator('.sim-dashboard canvas').first().waitFor()
 await page.getByText(/分时事件/).click()
 await page.setViewportSize({width:390,height:844})
 await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
 await page.screenshot({path:'.dev/kpi/mobile.png'})
 await check('mobile')
 await page.getByText('查看原因',{exact:true}).first().click()
 await page.getByRole('dialog',{name:'事件详情'}).waitFor()
 await check('drawer')
 await page.getByRole('button',{name:'关闭',exact:true}).last().click()
 fallback=true
 await select.selectOption('b')
 await page.locator('.sim-state').getByText(/轮询备用/).waitFor()
 assert.match(await page.locator('.sim-metric b').first().innerText(),/30,000/)
 assert.equal(await page.locator('.sim-dashboard table').count(),0)
 fallback=false
 await select.selectOption('a')
 await page.locator('.sim-state').getByText(/实时推送/).waitFor()
 await page.getByText('查看持仓',{exact:true}).click()
 await check('reconnected')
 await page.setViewportSize({width:320,height:690})
 await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
 await check('320px')
 assert.deepEqual(failures,[])
 console.log('simulation-kpi passed')
}catch(e){
 console.log(failures,(await page.locator('body').innerText()).slice(-1100))
 throw e
}finally{await browser.close()}
