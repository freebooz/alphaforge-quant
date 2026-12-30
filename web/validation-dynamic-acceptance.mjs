// Run against a disposable local AFQ_DEV_MODE=1 instance with an empty ledger.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'

const url=new URL(process.env.AFQ_URL||'http://127.0.0.1:8916')
assert.ok(['127.0.0.1','localhost'].includes(url.hostname))
const browser=await chromium.launch({channel:'chrome'})
try{
  for(const width of [1440,390]){
    const page=await browser.newPage({viewport:{width,height:900},locale:'zh-CN'})
    page.setDefaultTimeout(20000)
    await page.goto(url.href+'#/validation-center')
    const center=page.getByTestId('validation-kpis')
    await center.locator('[data-metric="tasks"]').waitFor()
    for(const title of ['当前执行','验证证据与结论','所选验证对象表现','异常与待办'])
      await center.getByRole('heading',{name:title}).waitFor()
    assert.equal(await center.locator('.metric').count(),17)
    assert.equal(await center.locator('[data-metric="evidence"] strong').innerText(),'暂无数据')
    let fail=false
    await page.route('**/validation-center/kpis?*',async route=>{
      if(fail){await route.fulfill({status:503,json:{detail:'测试接口中断'}});return}
      const response=await route.fetch()
      const snapshot=await response.json()
      snapshot.summary.running=1
      snapshot.summary.alert_count=1
      snapshot.tasks=[{id:'a'.repeat(32),state:'running',note:'长文本阶段说明'.repeat(16),elapsed:18,changed:snapshot.as_of,sid:'test'}]
      snapshot.alerts=[{id:'b'.repeat(32),env:'evidence',state:'INVALID_EVIDENCE',reason:'待核验原因'.repeat(16),day:'2026-01-01'}]
      await route.fulfill({response,json:snapshot})
    })
    await center.getByRole('button',{name:'刷新指标'}).click()
    await center.getByText('长文本阶段说明',{exact:false}).first().waitFor()
    const layout=await page.evaluate(()=>{
      const cells=[...document.querySelectorAll('.validation-kpis :is(th,td)')].filter(el=>el.clientHeight)
      const wrapped=cells.filter(el=>{
        const range=document.createRange();range.selectNodeContents(el)
        const rects=[...range.getClientRects()]
        return getComputedStyle(el).whiteSpace!=='nowrap'||el.querySelector('br')||
          (rects.length>0&&Math.max(...rects.map(r=>r.top))-Math.min(...rects.map(r=>r.top))>10)
      })
      return {wrapped:wrapped.length,viewportOverflow:document.documentElement.scrollWidth-innerWidth,
        scroll:[...document.querySelectorAll('.validation-kpis .scroll')].some(el=>el.scrollWidth>el.clientWidth)}
    })
    assert.equal(layout.wrapped,0,JSON.stringify(layout))
    assert.ok(layout.viewportOverflow<=1,JSON.stringify(layout))
    assert.ok(layout.scroll,JSON.stringify(layout))
    fail=true
    await center.getByRole('button',{name:'刷新指标'}).click()
    await center.getByText(/上次成功快照 · 已过期/).waitFor()
    await center.getByText('长文本阶段说明',{exact:false}).first().waitFor()
    fail=false
    await center.getByRole('button',{name:'重试'}).click()
    await center.getByText(/消息驱动 · 接口快照/).waitFor()
    console.log(width,'empty state, hierarchy, single-line tables, narrow layout and stale retry passed')
    await page.close()
  }
}finally{await browser.close()}
