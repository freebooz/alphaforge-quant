// Run against the local, migrated instance after sealing a validation batch.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { chromium } from 'playwright-core'

const url = new URL(process.env.AFQ_URL || 'http://127.0.0.1:8888')
assert(['localhost','127.0.0.1'].includes(url.hostname))
const browser=await chromium.launch({headless:true,...(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})})
try{
 const page=await browser.newPage({locale:'zh-CN'})
 page.setDefaultTimeout(30000)
 const errors=[]
 page.on('pageerror',e=>errors.push(e.message))
 await page.goto(url.href+'#/profit')
 const center=page.locator('.profit-center')
 await center.locator('table tbody tr').first().waitFor()
 const api=await (await page.request.get(url.href+'api/v1/profit')).json()
 const latest=api.runs.find(r=>r.state==='done')
 assert(latest)
 const record=await (await page.request.get(url.href+'api/v1/profit/'+latest.id)).json()
 const sample=Object.values(record.results)[0]
 assert((await center.innerText()).includes((sample.metrics.net_return*100).toFixed(2)+'%'))
 const [download]=await Promise.all([page.waitForEvent('download'),center.getByRole('button',{name:'导出验证记录'}).click()])
 const exported=await readFile(await download.path(),'utf8')
 const canonical=await (await page.request.get(url.href+'api/v1/profit/'+latest.id+'/export')).json()
 assert(exported===canonical.document,'Downloaded JSON differs from the sealed export')
 assert.deepEqual(JSON.parse(exported),record)
 if(record.results.ai)await center.locator('.filters select').nth(1).selectOption('ai')
 const inspect=async()=>{
  const report=await center.evaluate(el=>{
   const cells=[...el.querySelectorAll('th,td')].filter(c=>c.offsetWidth)
   const bad=cells.filter(c=>{
    const range=document.createRange()
    range.selectNodeContents(c)
    const rects=[...range.getClientRects()].filter(r=>r.width)
    return new Set(rects.map(r=>Math.round((r.top+r.bottom)/8))).size>1||
      c.querySelector('br')||c.scrollWidth>c.clientWidth+1||getComputedStyle(c).whiteSpace!=='nowrap'
   })
   return {cells:cells.length,bad:bad.map(c=>c.innerText).slice(0,3),
     horizontal:[...el.querySelectorAll('.scroll')].filter(x=>x.scrollWidth>x.clientWidth).length,
     overflow:document.documentElement.scrollWidth-innerWidth}
  })
  assert.equal(report.overflow,0)
  assert.deepEqual(report.bad,[])
  return report
 }
 for(const width of [1440,390]){
  await page.setViewportSize({width,height:950})
  let checked=0
  for(let i=0;i<8;i++){
   await center.locator('.tabs button').nth(i).click()
   if(i===4&&Object.keys(record.results.ai?.crisis_probes||{}).length){
    assert((await center.innerText()).includes('危机前独立建仓'))
    for(const event of Object.keys(record.results.ai.crisis_probes))
     assert((await center.innerText()).includes(event))
    for(const symbol of Object.keys(record.results.ai.quarantined||{}))
     assert((await center.innerText()).includes(symbol))
   }
   const result=await inspect()
   assert(result.cells>0)
   checked+=result.cells
   if(i===6){
    await center.getByRole('button',{name:'检查九层证据'}).click()
    await page.locator('dialog[open]').waitFor()
    assert.equal(await page.locator('dialog[open] tbody tr').count(),9)
    const d=await inspect()
    assert(d.horizontal>0)
    checked+=d.cells
    await page.keyboard.press('Escape')
    await page.locator('dialog[open]').waitFor({state:'detached'})
   }
  }
  console.log({width,checked})
 }
 assert.deepEqual(errors,[])
}finally{ await browser.close() }
