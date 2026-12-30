// Local, GET-only review of the served workspace or the candidate Vite build.
import {chromium} from 'playwright-core'
import {readFileSync,writeFileSync,mkdirSync,readdirSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
process.chdir(fileURLToPath(new URL('.',import.meta.url)))
const target='http://127.0.0.1:8888'
const health=await (await fetch(target+'/health/ready')).json()
assert(health.ready&&health.environment==='paper'&&health.live_trading===false)
const stage=process.argv[2]||'live'
assert(['before','preview','live'].includes(stage))
const v4=process.argv.includes('--v4')&&process.argv.includes('--details')
const folder=v4?'../docs/ui-review/v4/screenshots/details':'../.dev/ui-v3/'+stage
mkdirSync(folder,{recursive:true})
const read=f=>readFileSync('src/'+f,'utf8')
const files=readdirSync('src').filter(f=>/\.(vue|css|ts)$/.test(f))
const inventory=files.map(f=>{
 const s=read(f)
 return {file:f,lines:s.split('\n').length,dependencies:[...new Set([...s.matchAll(/['"]\.\/([\w.-]+)['"]/g)].map(m=>m[1]))],
  tables:(s.match(/<table\b/g)||[]).length,dialogs:/<dialog|<Drawer/.test(s),chart:/echarts|<svg|<canvas/.test(s),
  realtime:/onKpi|EventSource|WebSocket|useActivity/.test(s),controls:/<button|<select/.test(s)}
})
writeFileSync(folder+'/components.json',JSON.stringify(inventory,null,2))
const sources={'data-center':'DataCenterOverview',overview:'SystemOverview','model-center':'ModelCenterV5',factors:'FactorLab',samples:'TrainingReadiness',jobs:'TrainingSetup',forecast:'ModelPanel',models:'ModelPanel','validation-center':'ValidationDashboard',strategy:'StrategyCenter',portfolio:'StrategyContinuous',backtest:'HistoricalCenter',profit:'ProfitCenter',shadow:'ValidationPanel',admission:'DecisionReview',risk:'DecisionReview',plan:'AutomationPanel','system-center':'ModuleCenter',runtime:'RuntimeControl'}
const routes=[]
for(const [,group,items] of read('research.ts').matchAll(/label: "([^"]+)",\s*icon: "\w+",\s*items: \[([\s\S]*?)\]\s*,?\s*\}/g)){
 for(const [,id,label] of items.matchAll(/\["([\w-]+)", "([^"]+)"/g)){
  routes.push({group,id,label,file:(sources[id]||(group.includes('数据')?'Workbench':group.includes('模拟')?'SimulationCenter':'Operations'))+'.vue'})
 }
}
assert.equal(routes.length,32)
function tab(id,key,label){
 const main=routes.find(x=>x.id===id)
 routes.push({...main,id:id+'?tab='+key,label:main.label+' · '+label})
}
for(const [,id,body] of read('dataNav.ts').matchAll(/^ (\w+):\{(.+)\}/gm))
 for(const [,key,label] of body.matchAll(/(\w+):'([^']+)'/g))tab(id,key,label)
for(const [,key,label] of read('RuntimeControl.vue').split('const tabs=[')[1].split('] as const')[0].matchAll(/\['(\w+)','([^']+)'\]/g))tab('runtime',key,label)
tab('model-center','quality','模型评估')
tab('jobs','create','配置实验')
tab('strategy','runs','生成与调度')
tab('strategy','evolution','进化记录')
for(const key of ['audit','gaps','tasks','dataset']) tab('runtime','collect&operation='+key,key)
for(const key of ['trade-control','schedule'])routes.push({...routes.find(r=>r.id==='runtime'),id:key,alias:true})
const details=process.argv.includes('--details')
const screen=process.argv.includes('--sizes')
const candidate=stage==='preview'?await (await import('vite')).preview({preview:{host:'127.0.0.1',port:0,open:false,proxy:{'/api':target,'/health':target}}}):null
const base=candidate?'http://127.0.0.1:'+candidate.httpServer.address().port:target
const browser=await chromium.launch({channel:'chrome',headless:true})
const results=[],errors=[]
const page=await browser.newPage({locale:'zh-CN',viewport:{width:1440,height:900}})
page.setDefaultTimeout(12000)
let active=''
page.on('pageerror',e=>errors.push([active,e.message]))
page.on('response',r=>{if(r.status()>=400)errors.push([active,r.status(),new URL(r.url()).pathname])})
page.on('console',m=>{if(m.type()==='error')errors.push([active,m.text().slice(0,140)])})
await page.route('**/*',r=>{
 const req=r.request()
 if(req.method()!=='GET'||new URL(req.url()).origin!==base){errors.push([active,req.method(),new URL(req.url()).pathname]);return r.abort()}
 return r.continue()
})
function inspect(){
 const q=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetHeight)
 const main=document.querySelector('.dq-workspace')||document.querySelector('.af-portal')
 const cells=q('td,th')
 const rect=e=>e.getBoundingClientRect()
 const range=document.createRange()
 const bad=cells.filter(c=>{
  range.selectNodeContents(c)
  const lines=[...range.getClientRects()].filter(r=>r.height>0)
  return getComputedStyle(c).whiteSpace!=='nowrap'||c.querySelector('br')||lines.length&&Math.max(...lines.map(r=>r.top))-Math.min(...lines.map(r=>r.bottom))>1
 })
 const cards=q('.performance-grid .metric')
 let alignment=null
 if(document.fullscreenElement){
  const box=rect(document.fullscreenElement)
  alignment=Math.max(Math.abs(box.top),Math.abs(box.left),Math.abs(box.right-innerWidth),Math.abs(box.bottom-innerHeight))
 }else if(cards.length===4&&innerWidth>=1250){
  const [a,b,c,d,...k]=['.return-plot','.performance-grid','.drawdown-plot','.evidence-panel'].map(s=>rect(document.querySelector(s))).concat(cards.map(rect))
  alignment=Math.max(...[a.top-b.top,a.bottom-b.bottom,c.top-d.top,c.bottom-d.bottom,a.left-c.left,a.right-c.right,b.left-d.left,b.right-d.right,
   k[0].top-a.top,k[1].top-a.top,k[2].bottom-a.bottom,k[3].bottom-a.bottom,c.top-a.bottom-d.top+b.bottom,...k.flatMap(r=>[r.width-k[0].width,r.height-k[0].height])].map(Math.abs))
 }
 const rows=q('.dc-cards,.dc-gates,.sim-metrics,.sim-split,.overview-center-grid,.kpi-pair,.performance-grid,.module-grid,.rc-checks,.kpi-grid,.kpi-row,.training-grid')
 const unequal=[]
 for(const row of rows){
  if(getComputedStyle(row).display!=='grid')continue
  const boxes=[...row.children].filter(e=>e.offsetHeight).map(rect)
  for(const r of boxes)if(boxes.some(t=>t!==r&&Math.abs(t.top-r.top)<=1&&Math.abs(t.bottom-r.bottom)>1))unequal.push(row.className)
 }
 const overflow=q('button, .metric strong, .dc-metric strong, .sim-metric b, .dq-workspace > .wrap, .card, .kpi-grid, .overview-center, .validation-plot, .dq-footer').filter(e=>e.scrollWidth>e.clientWidth+2&&getComputedStyle(e).overflowX==='visible').map(e=>e.className+':'+e.innerText.slice(0,28))
 const style=s=>q(s)[0]?getComputedStyle(q(s)[0]).fontSize:null
 const menu=q('.dq-centers span,.dq-item span,.module-link strong,.rc-tab').map(e=>e.textContent.trim())
 return {menu,title:main.querySelector('h1,h2')?.textContent,content:main.innerText.length,cells:cells.length,wrapped:bad.length,examples:bad.slice(0,3).map(c=>c.innerText.slice(0,30)),charts:q('canvas').length,alignment,unequal:[...new Set(unequal)],overflow,
  horizontal:Math.max(main.scrollWidth-main.clientWidth,document.documentElement.scrollWidth-innerWidth),fonts:['.dq-centers span','.dq-item span','h1','h2','.important strong','td'].map(style),
  messages:q('[role=alert],.alert').map(e=>e.innerText.slice(0,70)).slice(0,3),timing:Math.round(performance.now())}
}
const home=['data-center','model-center','validation-center','trading-center','system-center','overview']
try{
 await page.goto(base+'/')
 await page.locator('.af-form button[type=submit]:enabled').waitFor()
 if(!v4)await page.screenshot({path:folder+'/entry.png'})
 assert.equal(health.login_required,false)
 await page.locator('.af-form button[type=submit]').click()
 await page.locator('.system-overview').waitFor()
 assert.equal(new URL(page.url()).hash,'#/overview')
 assert.equal(await page.locator('.dq-return,.mobile-home,.af-select').count(),0)
 if(details){
  const open=async(id)=>{
   active=id
   await page.goto(base+'/#/'+id)
   await page.locator('.dq-item[aria-current=page][data-page="'+id.split('?')[0]+'"]').waitFor({state:'attached'})
   await page.waitForTimeout(700)
  }
  async function capture(label){
   await page.waitForTimeout(350)
   const fileName='detail-'+results.length+'.png'
   const mask=page.locator('.dq-user,.dq-profile,input[type=password],input[name*=key],input[name*=token]')
   await page.screenshot({path:folder+'/'+fileName,animations:'disabled',mask:[mask],maskColor:'#06254B'})
   const result=await page.evaluate(inspect)
   if(v4){delete result.messages;delete result.examples}
   results.push({id:active,label,fileName,...result})
   writeFileSync(folder+'/details.json',JSON.stringify({results,errors},null,2))
  }
  for(const [id,selector] of [['factors','.fnav'],['model-center','.model-tabs'],['strategy','[aria-label="策略中心导航"]'],['profit','.tabs.row'],['runtime?tab=agents','[aria-label="迭代管理"]']]){
   await open(id)
   const buttons=page.locator(selector).first().locator('button[aria-pressed]')
   if(!(await buttons.count())){console.log('unavailable',id);continue}
   for(const button of await buttons.all()){
    const label=await button.innerText()
    await button.click()
    assert.equal(await button.getAttribute('aria-pressed'),'true')
    await capture(label)
   }
  }
  await open('data-center')
  for(const button of await page.locator('.dc .dc-tab').all()){
   await button.click()
   await capture(await button.innerText())
  }
  await open('validation-center')
  const plot=page.locator('.return-plot')
  await plot.locator('canvas').waitFor()
  await page.mouse.move(1,1)
  const read=()=>page.locator('.validation-plot canvas').evaluateAll(nodes=>nodes.map(n=>n.toDataURL()))
  const initial=await read()
  assert.equal(initial.length,2)
  await plot.locator('canvas').hover()
  await capture('收益和回撤十字线联动')
  assert((await read()).every((n,i)=>n!==initial[i]))
  await plot.getByRole('button',{name:'放大'}).click()
  await page.mouse.move(1,1)
  await capture('时间窗口同步缩放')
  assert((await read()).every((n,i)=>n!==initial[i]))
  await page.locator('.drawdown-plot').getByRole('button',{name:'缩小'}).click()
  await page.mouse.move(1,1)
  await page.waitForTimeout(400)
  assert.deepEqual((await read()).map((v,i)=>v===initial[i]),[true,true])
  const key=plot.locator('.series-key').last()
  await key.click()
  await capture('切换基准图例')
  assert.equal(await key.getAttribute('aria-pressed'),'false')
  await key.click()
  await plot.getByRole('button',{name:'全屏'}).click()
  await page.waitForFunction(()=>!!document.fullscreenElement)
  await capture('全屏图表')
  await plot.getByRole('button',{name:'退出全屏'}).click()
  await page.waitForFunction(()=>!document.fullscreenElement)
  await capture('退出全屏后面板复位')
  for(const button of await page.locator('.validation-kpis button.metric').all()){
   const label=await button.getAttribute('data-metric')
   await button.click()
   await page.locator('dialog.drawer[open]').first().waitFor()
   await capture('指标明细 '+label)
   await page.keyboard.press('Escape')
  }
  await open('browser')
  const query=page.getByLabel('检索数据集')
  await query.fill('bls')
  await query.press('Enter')
  await capture('数据集检索')
  const grid=page.locator('.db-view').first()
  await grid.locator('th button').first().click()
  await capture('数据集排序')
  await grid.locator('tbody a').first().click()
  await page.getByLabel('全量筛选').waitFor()
  await capture('数据集记录明细')
  const next=page.getByRole('button',{name:'下一页',exact:true}).first()
  if(await next.isEnabled()){await next.click();await capture('数据集分页')}
  const summary=page.locator('.db-view details summary').first()
  if(await summary.count()){
   await summary.click()
   const box=page.locator('.db-view input[type=checkbox]').last()
   await box.click()
   await capture('表格列选择')
   await box.click()
   const grip=await page.locator('.db-grip').first().boundingBox()
   if(grip){
    await page.mouse.move(grip.x+grip.width/2,grip.y+grip.height/2)
    await page.mouse.down()
    await page.mouse.move(grip.x+42,grip.y+grip.height/2)
    await page.mouse.up()
    await capture('调整列宽')
   }
  }
  if(v4){
  await open('runtime')
  const settings=page.locator('.rc-board').getByRole('button',{name:'设置',exact:true}).first()
  await settings.click()
  await page.locator('dialog.drawer[open]').waitFor()
  await capture('运行设置 · 只读检查')
  await page.keyboard.press('Escape')
  await page.locator('dialog.drawer[open]').waitFor({state:'detached'})
  await open('trading-center')
  const create=page.getByRole('button',{name:'新建模拟账户',exact:true})
  if(await create.count()){
   await create.click()
   await page.getByRole('button',{name:'创建并选择'}).waitFor()
   await capture('新建模拟账户表单 · 未提交')
  }
  await open('journal')
  const record=page.locator('td').getByRole('button',{name:'详情',exact:true}).first()
  if(await record.count()){
   await record.click()
   await page.locator('dialog.drawer[open]').first().waitFor()
   await capture('模拟账务流水明细')
   await page.keyboard.press('Escape')
  }
  await open('overview')
  await page.goBack()
  await page.locator('.dq-item[data-page="journal"][aria-current]').waitFor()
  await page.goForward()
  await page.locator('.system-overview').waitFor()
  await page.reload()
  await page.locator('.system-overview').waitFor()
  await capture('浏览器前进后退与刷新')
  }
 }
 if(!details)for(const route of routes){
  active=route.id
  if(screen&&!home.includes(active))continue
  const started=Date.now()
  await page.goto(base+'/#/'+active,{waitUntil:'domcontentloaded'})
  {
    await page.locator('.dq-item[aria-current=page][data-page="'+(route.alias?'runtime':active.split('?')[0])+'"]').waitFor({state:'attached'})
    if(active==='validation-center')await page.locator('[data-metric="net"]').waitFor()
  }
  await page.waitForTimeout(active.includes('?')?430:850)
  await page.evaluate(()=>{document.querySelector('.dq-workspace')?.scrollTo(0,0)})
  for(const [width,height] of screen?[[2560,1440],[1920,1080],[1680,945],[1600,900],[1440,900],[1366,768],[1024,768],[768,900],[390,844],[320,780]]:[[1440,900]]){
   await page.setViewportSize({width,height})
   if(screen)await page.waitForTimeout(480)
   const result=await page.evaluate(inspect)
   if(stage!=='before')assert.deepEqual(result.menu.filter(label=>[...label].length!==4),[],active+' menu')
   if(active==='validation-center'&&stage!=='before'&&width>=1366){
    const filterRows=await page.locator('.kpi-filters label').evaluateAll(nodes=>new Set(nodes.map(e=>Math.round(e.getBoundingClientRect().top))).size)
    assert(filterRows<=1,'default filter row at '+width)
    assert.equal(result.fonts[0],'16px')
    assert(parseFloat(result.fonts[2])>=28&&parseFloat(result.fonts[4])>=34)
    assert(result.alignment!==null&&result.alignment<=1)
   }
   const file=active.replace(/[?=&]/g,'-')+'-'+width+'.png'
   await page.screenshot({path:folder+'/'+file,animations:'disabled'})
   results.push({...route,review:stage==='before'?'基线':'公共主题与布局检查',width,height,fileName:file,...result,elapsed:Date.now()-started})
   if(result.wrapped||result.horizontal>1||result.overflow.length||result.alignment>1||result.unequal.length) console.log(active,width,result.wrapped,result.horizontal,result.overflow.slice(0,3),result.alignment,result.unequal)
   writeFileSync(folder+(screen?'/sizes.json':'/pages.json'),JSON.stringify({results,errors},null,2))
  }
 }
 console.log('screens',results.length,'errors',errors.length,errors.slice(0,5))
 if(stage!=='before')assert.deepEqual(results.filter(r=>r.wrapped||r.horizontal>1||r.alignment>1||!r.content||r.overflow.length||r.unequal.length)
   .map(r=>[r.id,r.label,r.width,r.overflow,r.unequal,r.alignment,r.wrapped]),[])
 assert.deepEqual(errors,[])
}finally{await browser.close();await candidate?.close()}
