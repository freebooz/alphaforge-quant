// Run against a local isolated database with weekly ledger verification completed.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const base=new URL(process.env.AFQ_URL||'http://127.0.0.1:8897')
assert(['localhost','127.0.0.1'].includes(base.hostname))
const browser=await chromium.launch(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})
try {
 for (const width of [1440,390]){
  const page=await browser.newPage({viewport:{width,height:960},locale:'zh-CN'})
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  await page.goto(base.href+'#/validation-center')
  const panel=page.getByTestId('independent')
  const data=await (await page.request.get(base.href+'api/v1/profit/independent')).json()
  assert.equal(data.live_trading,false)
  assert.deepEqual(data.milestones,[30,90,252])
  await panel.getByRole('button',{name:'逐账户复算明细'}).click()
  await panel.locator('dialog[open] tbody tr').first().waitFor()
  assert.equal(await panel.locator('dialog tbody tr').count(),Object.keys(data.audit.strategies).length)
  await panel.getByRole('columnheader',{name:'零回收情景收益'}).waitFor()
  for (const [name,r] of Object.entries(data.audit.strategies)) {
   if (r.zero_recovery_return==null) continue
   const row=panel.locator('dialog tbody tr').filter({has:page.getByRole('cell',{name:data.names[name]||name,exact:true})})
   assert.equal(await row.locator('td').nth(6).innerText(),(100*r.zero_recovery_return).toFixed(2)+'%')
  }
  const stats=await panel.evaluate(el=>{
   const cells=[...el.querySelectorAll('th,td')]
   return {cells:cells.length,overflow:document.documentElement.scrollWidth-innerWidth,
    errors:cells.filter(c=>{
     const range=document.createRange()
     range.selectNodeContents(c)
     return getComputedStyle(c).whiteSpace!=='nowrap'||range.getClientRects().length>1||
       c.scrollWidth>c.clientWidth+1||c.querySelector('br')
    }).map(c=>c.innerText),
    scroll:[...el.querySelectorAll('.scroll')].filter(x=>x.scrollWidth>x.clientWidth&&getComputedStyle(x).overflowX==='auto').length}
  })
  assert.equal(stats.overflow,0)
  assert.deepEqual(stats.errors,[])
  assert(stats.scroll>0)
  await page.keyboard.press('Escape')
  // Browser-only fixture for forward rows that must not exist in a fresh account.
  await page.route('**/api/v1/profit/independent',route=>route.fulfill({json:{...data,
   candidates:[{run:'ui-only'.repeat(8),version:3,required:252,sessions:252,periods:7,
    first:'2025-01-02',last:'2026-01-02',state:'SUSPENDED',executable:false,reason:'用于检查窄屏完整展示的长文本'.repeat(12),
    observed:{net_return:-.092,max_drawdown:.14,sharpe:-.2},excess:{low:-.24,high:.02},economic_net:-.11,
    paper:{account:'test-only-account',days:30,day:'2026-03-16',recent_fills:17,receipt:{nav:1234567},
      windows:{'30':{net:-.02,drawdown:.07,cost_usd:655.04}}}}]}}))
  await panel.getByRole('button',{name:'刷新状态'}).click()
  await panel.getByText('test-only-account').waitFor()
  assert.equal(await panel.evaluate(el=>document.documentElement.scrollWidth-innerWidth),0)
  assert.equal(await panel.locator('th,td').evaluateAll(nodes=>nodes.filter(n=>{
   const range=document.createRange()
   range.selectNodeContents(n)
   return getComputedStyle(n).whiteSpace!=='nowrap'||range.getClientRects().length>1||n.scrollWidth>n.clientWidth+1
  }).length),0)
  await page.goto(base.href+'#/backtest')
  const history=page.getByTestId('history-result')
  await history.getByRole('button',{name:'交易回放'}).click()
  await history.getByRole('button',{name:'下一成交'}).click()
  await history.getByRole('button',{name:'详情'}).first().waitFor()
  await history.getByRole('button',{name:'下一事件'}).click()
  assert.equal(await history.getByRole('button',{name:'详情'}).count(),1)
  await history.getByRole('button',{name:'显示全天事件'}).click()
  assert.deepEqual(errors,[])
  console.log({width,...stats})
  await page.close()
 }
} finally {await browser.close()}
