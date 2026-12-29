// Read-only browser verification on an isolated instance with a completed audit.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const base=new URL(process.env.AFQ_URL||'http://127.0.0.1:8897')
assert(['127.0.0.1','localhost'].includes(base.hostname))
const browser=await chromium.launch(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})
try{
 for(const width of [1440,390]){
  const page=await browser.newPage({viewport:{width,height:940},locale:'zh-CN'})
  const errors=[]
  page.on('pageerror',e=>errors.push(e.message))
  page.setDefaultTimeout(30000)
  await page.goto(base.href+'#/backtest')
  const report=page.getByTestId('history-result')
  const click=label=>report.getByRole('button',{name:label,exact:true}).first().click()
  await report.waitFor()
  await page.getByRole('button',{name:'创建回测',exact:true}).click()
  const drawer=page.locator('dialog')
  await drawer.getByRole('button',{name:'最近 50 年'}).click()
  await drawer.getByRole('button',{name:'检查可用数据'}).click()
  await drawer.getByText(/扣除预热及隔离/).waitFor()
  await drawer.getByRole('button',{name:'关闭'}).click()
  await report.locator('canvas').first().waitFor()
  async function check(){
   const result=await page.locator('[data-testid] table:visible,dialog table:visible').evaluateAll(tables=>tables.map(t=>{
    let count=0
    const bad=[]
    for(const cell of t.querySelectorAll('th,td')){
     const lines=new Set()
     const walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT)
     while(walker.nextNode()){
      if(!walker.currentNode.textContent.trim())continue
      const range=document.createRange()
      range.selectNodeContents(walker.currentNode)
      const rects=Array.from(range.getClientRects()).filter(r=>r.width>0)
      if(rects.length>1)bad.push(cell.innerText)
      for(const r of rects)lines.add(Math.round((r.top+r.bottom)/2))
     }
     if(lines.size>1&&Math.max(...lines)-Math.min(...lines)>7)bad.push(cell.innerText)
     if(getComputedStyle(cell).whiteSpace!=='nowrap')bad.push('wrap '+cell.innerText)
     count++
    }
    return {count,bad,scroll:t.parentElement.scrollWidth>t.parentElement.clientWidth,overflow:getComputedStyle(t.parentElement).overflowX}
   }))
   assert(result.length>=2)
   for(const r of result){assert.deepEqual(r.bad,[]);if(r.scroll)assert.match(r.overflow,/auto|scroll/)}
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'global overflow')
   return result.reduce((n,x)=>n+x.count,0)
  }
  const summary=await check()
  await click('审核与反馈')
  await report.getByTestId('history-verdict').waitFor()
  await check()
  await click('滚动与压力')
  const stress=await check()
  await click('交易回放')
  await report.locator('svg[aria-label*="日线"]').waitFor()
  await click('下一成交')
  await report.getByRole('button',{name:'详情'}).first().waitFor()
  const replay=await check()
  await click('详情')
  await drawer.getByText('历史决策追溯').waitFor()
  await drawer.getByRole('button',{name:'关闭'}).click()
  await click('最大回撤')
  await report.locator('svg[aria-label*="日线"]').waitFor()
  assert.deepEqual(errors,[])
  console.log(JSON.stringify({width,summary,stress,replay,errors}))
  await page.close()
 }
}finally{await browser.close()}
