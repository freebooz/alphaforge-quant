// Run on a local, isolated paper instance with a sealed study and an open shadow window.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const url = new URL(process.env.AFQ_URL||'http://127.0.0.1:8916')
assert.ok(['127.0.0.1','localhost'].includes(url.hostname))
const browser=await chromium.launch(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})
async function layout(page){
  const state=await page.evaluate(()=>{
    const wrap=[]
    for(const cell of document.querySelectorAll('.validation-kpis :is(td,th)')){
      if(!cell.clientHeight)continue
      const range=document.createRange()
      range.selectNodeContents(cell)
      const rects=Array.from(range.getClientRects())
      if(getComputedStyle(cell).whiteSpace!=='nowrap'||cell.querySelector('br')||
        cell.scrollWidth>cell.clientWidth+1||rects.length&&Math.max(...rects.map(r=>r.top))-Math.min(...rects.map(r=>r.top))>10)
        wrap.push(cell.innerText.slice(0,30))
    }
    return {overflow:document.documentElement.scrollWidth-innerWidth,wrap,
      scroll:Array.from(document.querySelectorAll('.validation-kpis .scroll')).some(el=>el.scrollWidth>el.clientWidth&&getComputedStyle(el).overflowX==='auto'),
      clipped:[...document.querySelectorAll('.validation-kpis button.metric')].filter(v=>v.scrollWidth>v.clientWidth+1).map(v=>v.textContent)}
  })
  assert.ok(state.overflow<=1, JSON.stringify(state))
  assert.deepEqual(state.wrap,[])
  assert.deepEqual(state.clipped,[])
  assert.ok(state.scroll)
}
try {
  for(const width of [1440,390]){
    const page=await browser.newPage({viewport:{width,height:970},locale:'zh-CN'})
    const errors=[]
    page.on('pageerror',e=>errors.push(e.message))
    page.setDefaultTimeout(15000)
    await page.goto(url.href+'#/validation-center')
    const panel=page.getByTestId('validation-kpis')
    const change=async(label,value)=>{
      const done=page.waitForResponse(r=>r.url().includes('/validation-center/kpis?')&&r.ok())
      await panel.getByLabel(label,{exact:false}).first().selectOption(value)
      await done
      await panel.locator('.kpi-grid[aria-busy=true]').first().waitFor({state:'detached'})
      assert.equal(await panel.locator('.kpi-grid[aria-busy=false]').count(),3)
    }
    await panel.locator('[data-metric="net"]').waitFor()
    if(await panel.getByLabel('验证环境').inputValue()!=='validation')await change('验证环境','validation')
    assert.equal(await panel.locator('.metric[data-emphasis]').count(),17)
    for(const heading of ['当前执行','验证证据与结论','所选验证对象表现','异常与待办'])
      await panel.getByRole('heading',{name:heading}).waitFor()
    for(const id of ['paused','failed','lastSuccess','evidence','forwardEvidence'])
      await panel.locator('[data-metric="'+id+'"]').waitFor()
    await panel.locator('.validation-chart canvas').first().waitFor()
    assert.equal(await panel.locator('.validation-chart canvas').count(),3)
    if(process.env.AFQ_KPI_SCREEN)await page.screenshot({path:process.env.AFQ_KPI_SCREEN+width+'.png'})
    await panel.getByText('市场环境、稳健性与策略相关性').click()
    await layout(page)
    for(const id of ['oos','net','risk','excess','robust']){
      await panel.locator('[data-metric="'+id+'"]').click()
      await panel.locator('dialog[open] table tbody td').first().waitFor()
      await layout(page)
      await page.keyboard.press('Escape')
    }
    await change('统计窗口','60')
    await change('对照基准','adaptive')
    await panel.getByLabel('图表口径').selectOption('excess')
    await change('验证环境','forward')
    await panel.locator('[data-metric="net"] strong').getByText('封存中').waitFor()
    assert.equal(await panel.locator('canvas').count(),0)
    await panel.getByLabel('筛选验证阶段').selectOption('forward')
    await layout(page)
    await change('验证环境','rehearsal')
    await change('统计窗口','60')
    await panel.locator('[data-metric="net"] strong').getByText('样本不足').waitFor()
    await change('统计窗口','20')
    await panel.locator('canvas').first().waitFor()
    await page.route('**/validation-center/kpis?*',route=>route.fulfill({status:503,json:{detail:'测试响应不可用'}}))
    await panel.getByRole('button',{name:'刷新指标'}).click()
    await panel.getByText(/上次成功快照/).waitFor()
    assert.deepEqual(errors,[])
    console.log(width,'cards, curves, evidence, filters, sealing, stale state and single-line tables passed')
    await page.close()
  }
} finally {await browser.close()}
