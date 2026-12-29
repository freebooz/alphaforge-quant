// Only execute on a disposable local verification server with its own ledger.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const root='http://127.0.0.1:18898'
if(process.env.AFQ_SIM_ISOLATED!=='1')throw Error('Requires a disposable simulation ledger')
const browser=await chromium.launch({channel:'chrome',headless:true})
try{
 const page=await browser.newPage({locale:'zh-CN',viewport:{width:1920,height:1080}})
 page.setDefaultTimeout(18000)
 const errors=[]
 page.on('pageerror',e=>errors.push(String(e)))
 page.on('response',r=>{if(r.status()>=400)errors.push(r.url()+' '+r.status())})
 const host=page.locator('.sim')
 const click=async name=>host.getByRole('button',{name,exact:true}).first().click()
 await page.goto(root+'/#/account')
 await click('新建模拟账户')
 const name='独立验证账户-'+'长名称'.repeat(13)+'-'+Date.now().toString().slice(-6)
 await host.getByLabel('账户名称').fill(name)
 await host.getByLabel('监控代码').fill('AAPL,MSFT,SPY')
 await click('创建并选择')
 await host.getByText('操作已记账').first().waitFor()
 await host.locator('summary').first().click()
 await click('追加')
 await host.getByText('$101,000.00',{exact:true}).first().waitFor()
 await click('核对账本')
 await click('委托')
 await host.locator('form select').first().selectOption('AAPL')
 await click('提交模拟委托')
 await host.getByText('实时监控额度不足',{exact:true}).first().waitFor()
 const check=async key=>{
  const r=await host.evaluate(el=>{
   const issues=[]
   let cells=0,rows=0
   if(document.documentElement.scrollWidth>innerWidth+1)issues.push('page overflow')
   for(const r of el.querySelectorAll('tr')){
    if(!r.getClientRects().length)continue
    rows++
    if(!r.closest('.scroll'))issues.push('missing scroll region')
    for(const c of r.cells){
     const range=document.createRange()
     range.selectNodeContents(c)
     const bands=new Set(Array.from(range.getClientRects()).filter(b=>b.width&&b.height).map(b=>Math.round((b.top+b.bottom)/8)))
     if(getComputedStyle(c).whiteSpace!=='nowrap'||Math.max(...bands)-Math.min(...bands)>2||c.scrollWidth>c.clientWidth+1)issues.push(c.textContent)
     cells++
    }
   }
   return {issues,cells,rows}
  })
  console.log(key,JSON.stringify(r))
  assert.deepEqual(r.issues,[])
  assert(r.rows>0)
 }
 for(const width of [1920,390]){
  await page.setViewportSize({width,height:width===1920?1080:844})
  for(const name of ['持仓','委托','行情与决策','净值与复盘','风险与执行','分录与追溯','账户对照','流水']){
   await click(name)
   if(name==='分录与追溯')await host.getByText('借贷分录 · 美元').waitFor()
   await check(width+' '+name)
  }
  await click('详情')
  await host.getByRole('dialog').waitFor()
  await check(width+' drawer')
  await click('关闭')
 }
 await page.reload()
 await host.getByText('$101,000.00',{exact:true}).first().waitFor()
 const account=host.getByLabel('切换模拟账户')
 await account.locator('option[value="replay-spy"]').waitFor({state:'attached'})
 {
  await account.selectOption("replay-spy")
  await host.getByText("入场记录").first().waitFor()
  await check('390 replay positions')
  await click('净值与复盘')
  await check('390 replay daily NAV')
  await click('流水')
  await check('390 replay ledger')
  await page.setViewportSize({width:1920,height:1080})
  await check('1920 replay ledger')
  await click('详情')
  await check('1920 replay drawer')
  await click('关闭')
  await account.selectOption('replay-ai')
  await host.getByText(/结算 T\+\d+ · ai\b/).first().waitFor()
  for(const width of [1920,390]){
   await page.setViewportSize({width,height:width===1920?1080:844})
   await click('风险与执行')
   await host.getByRole('img',{name:'账户与同期市场收益百分比'}).waitFor()
   await host.getByText(/当前服务性能/).click()
   await check(width+' AI risk')
   await click('分录与追溯')
   await host.getByText('借贷分录 · 美元').waitFor()
   await click('追溯成交')
   await host.getByRole('dialog').getByText('委托时间线').waitFor()
   await click('查看节点')
   await host.getByRole('dialog').getByText('节点记录').waitFor()
   await check(width+' AI trace drawer')
   await click('关闭')
   await host.locator('svg [role="button"]').first().press('Enter')
   await host.getByRole('dialog').waitFor()
   await check(width+' candle drawer')
   await click('关闭')
   await host.getByLabel('追溯代码').selectOption('AAPL')
   await host.getByText('借贷分录 · 美元').waitFor()
   await host.getByText('AAPL 预测、因子与实际结果').click()
   await check(width+' AAPL journal')
  }
 }
 assert.deepEqual(errors,[])
 console.log('simulation browser verified')
}finally{await browser.close()}
