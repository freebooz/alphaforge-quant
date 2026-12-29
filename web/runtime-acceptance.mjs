// Only run against the isolated local test server created by the UI fixture.
import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'
const base=new URL(process.env.AFQ_URL)
assert(base.hostname==='127.0.0.1' && process.env.AFQ_RUNTIME_TEST==='isolated')
const browser=await chromium.launch({headless:true,...(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})})
try {
 const page=await browser.newPage({locale:'zh-CN'})
 const errors=[]
 page.on('pageerror', e=>errors.push(e.message))
 page.on('response',r=>{if(r.status()>=400 && r.url().includes('/api/v1/'))errors.push([r.url(),r.status()])})
 page.setDefaultTimeout(20000)
 const by=(role,name)=>page.getByRole(role,{name,exact:true})
 const click=name=>by('button',name).click()
 const open=async id=>{await page.goto(base+'#/'+id);await page.locator(id==='overview'?'.system-overview':['runtime','schedule','trade-control'].includes(id)?'.rc-board':'.terminal-bar .trail').waitFor()}
 async function inspect(selector){
  const result=await page.locator(selector).evaluate(el=>{
   const cells=[...el.querySelectorAll('th,td')]
   const bad=cells.filter(cell=>{
    const walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT)
    const ys=[]
    for(let node=walker.nextNode();node;node=walker.nextNode()){
     if(!node.textContent.trim())continue
     const range=document.createRange()
     range.selectNodeContents(node)
     for(const rect of range.getClientRects())if(rect.width)ys.push(rect.y+rect.height/2)
    }
    return Math.max(...ys)-Math.min(...ys)>8
   })
   const root=document.documentElement
   return {bad:bad.map(c=>c.innerText),cells:cells.length,overflow:root.scrollWidth-root.clientWidth}
  })
  console.log(selector,result)
  assert(result.cells>0&&result.overflow<=1)
  assert.deepEqual(result.bad,[])
 }
 await open('runtime')
 await page.locator('[role=switch][data-unit=factor]').waitFor()
 await page.locator('[role=switch][data-unit=factor]').click()
 await page.locator('[role=switch][aria-checked=false]').waitFor()
 await click('暂停系统')
 await click('恢复运行')
 await page.getByText('调度已启用',{exact:true}).waitFor()
 assert.equal(await page.locator('[role=switch][data-unit=factor]').getAttribute('aria-checked'),'false')
 await click('操作记录')
 await inspect('.rc-board')
 await click('中心总览')
 await page.locator('[role=switch][data-unit=factor]').waitFor()
 for(const width of [1440,390,320]){
  await page.setViewportSize({width,height:850})
  await inspect('.rc-board')
  if(process.env.AFQ_RUNTIME_PREVIEW)await page.screenshot({path:process.env.AFQ_RUNTIME_PREVIEW+'-'+width+'.png'})
  await page.locator('.rc-board button.link').first().click()
  await page.locator('.rc-drawer input').first().waitFor()
  await page.locator('dialog').evaluate(el=>Promise.all(el.getAnimations({subtree:true}).map(a=>a.finished)))
  assert(await page.locator('.rc-drawer').evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1))
  await page.keyboard.press('Escape')
  await page.locator('.rc-drawer').waitFor({state:'detached'})
 }
 await page.locator('.rc-board button.link').first().click()
 await page.locator('.rc-drawer input').first().fill('22')
 await page.locator('.rc-drawer input').nth(1).fill('4')
 await click('保存调度设置')
 await page.locator('.rc-drawer').waitFor({state:'detached'})
 await open('schedule')
 await page.getByRole('table',{name:'自动调度设置'}).waitFor()
 await inspect('.rc-board')
 await page.getByText('22:00 – 04:00',{exact:true}).waitFor()
 await open('trade-control')
 await click('执行交易预检')
 await page.getByText(/预检结果 · 未通过/).waitFor()
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0)
 await click('预览平仓计划')
 await page.getByText('当前无持仓。').waitFor()
 await click('紧急停止')
 await page.locator('.rc-gate.frozen').waitFor()
 await open('overview')
 assert.equal(await page.locator('button,input,select,summary,.rc-board,.rc-bar').count(),0)
 await page.locator('.market-bar a[href="#/runtime"]').click()
 await page.locator('[role=switch][data-unit=simulation]').waitFor()
 await inspect('.rc-board')
 assert.equal(await page.locator('.rc-board h1').innerText(),'控制面板')
 const sections=[
  ['运行依赖','.rc-board .rc-checks'],['资源监控','.rc-board .facts'],['异常中心','.rc-board .rc-tabs + p,.rc-board .rc-tabs + .scroll'],
  ['操作记录','table[aria-label="运行与交易操作记录"]'],['中心总览','[data-unit=factor]'],
  ['自动调度','table[aria-label="自动调度设置"]'],['交易控制','.rc-trading'],['双 Agent','.autonomous .controls'],
  ['数据采集','.hub form'],['账户监控','.sim'],['模型训练','.training-form'],['风险控制','.rc-stage input[placeholder="填写原因后选择操作"]'],
  ['组合管理','.rc-stage .wf-flow'],['模拟计划','.auto'],['因子挖掘','.fnav, .rc-stage .fparams'],['策略调度','.strategy-center form']
 ]
 assert.equal(await page.locator('.rc-tabs button').count(),sections.length)
 for(const [name,selector] of sections){
  await page.locator('.rc-tabs').getByRole('button',{name,exact:true}).click()
  await page.locator('.rc-tabs button[aria-pressed=true]').filter({hasText:name}).waitFor()
  await page.locator(selector).first().waitFor()
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1), name+' panel overflows')
 }
 console.log('Verified',sections.length,'control panel sections')
 // Walk every registered destination, including center landing pages.
 await page.setViewportSize({width:1440,height:920})
 await click('全部页面')
 const routes=await page.locator('.page-index a').evaluateAll(nodes=>nodes.map(n=>n.hash.slice(2)))
 await page.keyboard.press('Escape')
 await page.locator('.page-index').waitFor({state:'detached'})
 assert.equal(new Set(routes).size,31)
 assert(routes.includes('portfolio'))
 for(const width of [1440,390]){
 await page.setViewportSize({width,height:920})
 for(const id of routes){
  await open(id)
  await page.waitForFunction(id=>location.hash==='#/'+id && (id==='overview'||document.querySelector('.terminal-bar .trail')),id)
  if(['runtime','schedule','trade-control'].includes(id))await page.locator('.rc-stage h1').waitFor()
  else if(id.endsWith('-center'))await page.locator('.module-center h1, .model-heading h1, .sim .top h2, [data-testid=validation-dashboard] h1').first().waitFor()
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))))
  await page.waitForFunction(id=>id==='runtime'?!!document.querySelector('.rc-board'):!document.querySelector('.rc-board'),id)
  if(id!=='runtime')assert.equal(await page.locator('.rc-bar,.rc-stage,.rc-switch,.autonomous .controls').count(),0,id)
  const bad=await page.evaluate(()=>{
   const root=getComputedStyle(document.documentElement)
   const canvas=root.getPropertyValue('--canvas').trim()
   const mismatches=[]
   if(canvas!=='#020e22'||getComputedStyle(document.body).backgroundColor!=='rgb(2, 14, 34)')mismatches.push('canvas')
   for(const el of document.querySelectorAll('.card,.scroll th,input,select,.terminal-bar,.rc-bar')){
    if(!el.offsetWidth) continue
    const style=getComputedStyle(el)
    const rgb=style.backgroundColor.match(/[0-9.]+/g)?.map(Number)
    if(rgb && (rgb[3]??1)>0.5 && rgb[0]>150 && rgb[1]>150 && rgb[2]>150)
     mismatches.push([el.className,style.backgroundColor])
   }
   return mismatches
  })
  assert.deepEqual(bad,[],id)
 }
 console.log('Unified palette verified on', routes.length, 'pages at',width)
 }
 // Exercise the read-only rendering policy independently of the development fixture's role.
 const bench=await (await page.request.get(new URL('/api/v1/workbench',base).href)).json()
 const writes=[]
 await page.route('**/api/v1/**',route=>{
  const req=route.request()
  if(req.method()!=='GET'){writes.push(req.url());return route.abort()}
  if(req.url().endsWith('/workbench'))return route.fulfill({json:{...bench,role:'viewer'}})
  return route.continue()
 })
 await page.goto(base+'#/runtime')
 await page.reload()
 await page.locator('.rc-board').getByText('当前身份仅可查看运行配置').waitFor()
 assert.equal(await page.locator('.rc-bar .rc-danger,.rc-board [role=switch]:enabled,.rc-config select').count(),0)
 for(const [name,container,mutation] of [
  ['交易控制','.rc-trading','执行交易预检'],['账户监控','.sim','启动账户监控'],
  ['风险控制','.rc-stage .badge','解除全局冻结'],['双 Agent','.autonomous','立即评估'],
  ['模型训练','.training-form','启动实验'],['数据采集','.hub','暂停采集']
 ]){
  await page.locator('.rc-tabs').getByRole('button',{name,exact:true}).click()
  await page.locator(container).first().waitFor()
  assert.equal(await by('button',mutation).count(),0,mutation)
 }
 assert.deepEqual(writes,[])
 assert.deepEqual(errors,[])
 console.log('Viewer role renders read-only controls. Runtime UI passed')
}finally{await browser.close()}
