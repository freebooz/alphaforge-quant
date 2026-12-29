// Run via python -m tests.runtime_browser --portfolio against temporary SQLite only.
import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'

const {AFQ_URL,AFQ_UI_BOOK:book,AFQ_UI_STUDY:study,AFQ_UI_OTHER:other}=process.env
const base=new URL(AFQ_URL)
assert.equal(base.hostname,'127.0.0.1')
assert.equal(process.env.AFQ_RUNTIME_TEST,'isolated')
for(const id of [book,study,other])assert.match(id,/^[0-9a-f]{32}$/)
const browser=await chromium.launch({headless:true,...(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})})
try {
 for(const width of [1440,390,320]){
  const page=await browser.newPage({viewport:{width,height:920},locale:'zh-CN'})
  page.setDefaultTimeout(16000)
  const errors=[],writes=[]
  let offline=false,viewer=false
  page.on('pageerror',e=>errors.push(e.message))
  await page.route('**/*',async route=>{
   const request=route.request(),url=new URL(request.url())
   if(url.origin!==base.origin)return route.abort()
   if(request.method()!=='GET'){writes.push(url.pathname);return route.abort()}
   if(offline&&url.pathname.endsWith('/portfolio-context'))return route.fulfill({status:503,json:{detail:'隔离测试离线'}})
   if(viewer&&url.pathname.endsWith('/workbench')){
    const response=await route.fetch()
    return route.fulfill({response,json:{...await response.json(),role:'viewer'}})
   }
   return route.continue()
  })
  const panel=page.locator('.wf-stack')
  const graph=panel.locator('.wf-chart')
  const select=name=>panel.getByRole('combobox',{name})
  const btn=name=>panel.getByRole('button',{name,exact:true})
  const waitReady=async()=>{
   await panel.locator('[data-mode=rehearsal] button:enabled').filter({hasText:'启动历史演练'}).waitFor()
    .catch(async error=>{throw new Error(error.message+' '+await panel.innerText())})
   assert(await btn('启动历史演练').isEnabled())
  }
  const check=async section=>{
   const result=await panel.evaluate(el=>{
    const cells=[...el.querySelectorAll('td,th')]
    const issues=cells.filter(cell=>{
     const lines=[],walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT)
     while(walker.nextNode()){
      if(!walker.currentNode.textContent.trim())continue
      const range=document.createRange()
      range.selectNodeContents(walker.currentNode)
      for(const r of range.getClientRects())if(r.width)lines.push((r.top+r.bottom)/2)
     }
     return !cell.closest('.scroll')||getComputedStyle(cell).whiteSpace!=='nowrap'||Math.max(...lines)-Math.min(...lines)>7
    })
    const bar=document.querySelector('.terminal-bar')
    const trail=bar.querySelector('.trail'),tools=bar.querySelector('.tools')
    const collision=trail.scrollWidth>trail.clientWidth+1||trail.getBoundingClientRect().right>tools.getBoundingClientRect().left
    return {collision,overflow:document.documentElement.scrollWidth-innerWidth,cells:cells.length,broken:issues.length,
     scroll:[...el.querySelectorAll('.scroll')].some(z=>z.scrollWidth>z.clientWidth),
     invalid:/undefined|NaN|Infinity/.test(el.innerText)}
   })
   console.log({width,section,...result})
   assert(result.overflow<=1&&!result.broken&&!result.invalid&&!result.collision)
   if(section==='daily')assert(result.cells>30&&(width>500||result.scroll))
  }
  await page.goto(base+'#/portfolio?book='+book)
  await graph.waitFor().catch(async error=>{throw new Error(error.message+' '+(await page.locator('body').innerText()).slice(0,550))})
  assert.equal(await select('封存研究').inputValue(),study)
  assert.equal(await select('连续组合').inputValue(),book)
  assert.equal(await page.getByLabel('选择实验').count(),0)
  assert.equal(await select('交易日').locator('option').count(),183)
  await check('daily')
  if(process.env.AFQ_UI_CAPTURE)await page.screenshot({path:'.dev/afq-book-'+width+'.png'})
  const first=await select('交易日').locator('option').nth(1).innerText()
  await select('交易日').selectOption('1')
  await panel.getByText('组合日结 · '+first,{exact:true}).waitFor()
  assert((await graph.getAttribute('aria-label')).includes(first))
  assert.equal((await graph.locator('path').getAttribute('d')).includes('L'),false)
  await select('封存研究').selectOption(other)
  await panel.getByText(/选定研究尚未关联/).waitFor()
  assert.equal(await graph.count(),0)
  await select('连续组合').selectOption(book)
  await graph.waitFor()
  assert.equal(await select('封存研究').inputValue(),study)
  await panel.getByRole('link',{name:'控制面板 · 组合管理'}).click()
  await btn('查看已登记组合').waitFor()
  assert(await btn('登记前瞻与自动进化').isDisabled())
  await panel.locator('[data-mode=observe]').getByText(/paper/).waitFor()
  await check('controls')
  if(process.env.AFQ_UI_CAPTURE)await page.screenshot({path:'.dev/afq-controls-'+width+'.png'})
  await select('封存研究').selectOption(other)
  await waitReady()
  offline=true
  await btn('刷新组合').click()
  await panel.getByText(/隔离测试离线/).waitFor()
  assert(await btn('启动历史演练').isDisabled())
  offline=false
  await btn('刷新组合').click()
  await panel.getByRole('alert').waitFor({state:'hidden'})
  await waitReady()
  await page.goto(base+'#/runtime?tab=strategy')
  const schedule=page.locator('.strategy-center')
  const submit=schedule.getByRole('button',{name:'启动研究',exact:true})
  await submit.waitFor()
  assert.equal(await schedule.getByRole('combobox',{name:'计算设备'}).inputValue(),'cuda')
  await schedule.getByRole('spinbutton',{name:'每代候选'}).fill('16')
  await schedule.getByRole('spinbutton',{name:'最大代数'}).fill('4')
  assert(await submit.isDisabled())
  await schedule.getByText(/含续研的总候选预算不能超过 48/).waitFor()
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1))
  await page.goto(base+'#/runtime?tab=portfolio&book='+book)
  await btn('查看已登记组合').waitFor()
  viewer=true
  await page.reload()
  await panel.getByText(/当前为只读身份/).waitFor()
  assert.equal(await btn('登记前瞻与自动进化').count(),0)
  await page.goto(base+'#/portfolio?study='+other+'&book='+book)
  await panel.getByText(/组合与研究编号不匹配/).waitFor()
  assert.equal(await graph.count(),0)
  await page.goto(base+'#/portfolio?book=invalid')
  await panel.getByText(/链接中的研究或组合编号无效/).waitFor()
  assert.equal(await graph.count(),0)
  await page.unrouteAll({behavior:'wait'})
  assert.deepEqual({writes,errors},{writes:[],errors:[]})
  await page.close()
 }
} finally {await browser.close()}
