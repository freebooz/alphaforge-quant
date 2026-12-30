// Run with node scripts/ui-v4.mjs before|preview|after|responsive [route ...] from the project root.
// Local paper backend only. All app writes and external resources are blocked.
import {createRequire} from 'node:module'
import {readFileSync as read, writeFileSync as write, mkdirSync, readdirSync, existsSync} from 'node:fs'
import {resolve,join} from 'node:path'
import {createHash} from 'node:crypto'
import assert from 'node:assert/strict'
const require=createRequire(resolve('web/package.json'))
const {chromium}=require('playwright-core')
const [stage,...filter]=process.argv.slice(2)
assert(['before','preview','after','responsive','probe'].includes(stage))
const local=['preview','probe'].includes(stage), multi=['responsive','probe'].includes(stage)
const dist=local&&existsSync('.dev/ui-v4/active')?join('.dev/ui-v4',read('.dev/ui-v4/active','utf8').trim(),'dist'):'web/dist'
const out=local?'.dev/ui-v4':'docs/ui-review/v4', folder=out+'/screenshots/'+stage
mkdirSync(folder,{recursive:true})
const src=f=>read('web/src/'+f,'utf8')
function save(name,obj){
 const body=JSON.stringify(obj,null,1)
 for(let attempt=0;;attempt++){
  try{return write(out+'/'+name+'.json',body)}
  catch(err){
   if(attempt>=8||!['UNKNOWN','EPERM','EBUSY'].includes(err.code))throw err
   Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,150)
  }
 }
}
const scan=readdirSync('web/src',{recursive:true}).filter(f=>/\.(vue|css|ts)$/.test(f)).map(file=>{
 const s=src(file), uses=[...new Set(Array.from(s.matchAll(/["']\.\/([\w./-]+)["']/g),m=>m[1]))]
 return {file,uses,hash:createHash('sha256').update(s).digest('hex'),tables:(s.match(/<table\b/g)||[]).length,
 dialogs:Array.from(s.matchAll(/<(Drawer|dialog|Teleport)\b[^>]*|(?:window\.)?(confirm|prompt)\(/g),m=>[m[1]||m[2],s.slice(0,m.index).split('\n').length]),
 charts:/echarts|<canvas|<svg/.test(s), tabs:/tab|aria-pressed|<details/.test(s),live:/EventSource|WebSocket|onKpi|subscribe|useActivity/.test(s),
 forms:/<input|<form|<select/.test(s), api:/\bapi[<(]|fetch\(/.test(s)}
})
save('components-'+stage,scan)
const groups=Array.from(src('research.ts').matchAll(/label: "([^"]+)",\s*icon: "(\w+)",\s*items: \[([\s\S]*?)\]\s*,?\s*\}/g))
const sources={overview:'SystemOverview','data-center':'DataCenterOverview',browser:'DataBrowser',prices:'MarketData',market:'MarketInventory',quality:'DataStatus',sources:'DataStatus',snapshots:'SnapshotTools','model-center':'ModelCenterV5',factors:'FactorLab',samples:'TrainingReadiness',jobs:'TrainingSetup',forecast:'ModelPanel',models:'ModelPanel','validation-center':'ValidationDashboard',strategy:'StrategyCenter',portfolio:'StrategyContinuous',backtest:'HistoricalCenter',profit:'ProfitCenter',shadow:'ValidationPanel',admission:'DecisionReview',risk:'DecisionReview',plan:'AutomationPanel','system-center':'ModuleCenter',runtime:'RuntimeControl'}
const routes=[{id:'',group:'portal',name:'应用入口',file:'Portal.vue'},{id:'centers',group:'portal',name:'工作区选择',file:'Portal.vue'}]
if(src("Portal.vue").includes('location.hash.split("?")[0] === "#/centers"')){
 Object.assign(routes[1],{alias:true,name:'工作区选择兼容入口',redirect:'overview'})
}
for(const [,center,group,items] of groups) for(const [,id,name] of items.matchAll(/\["([\w-]+)", "([^"]+)"/g))
 routes.push({id,name,center,group,file:(sources[id]||(group==='wallet'?'SimulationCenter':'Operations'))+'.vue'})
const add=(p,k,n)=>{const r=routes.find(r=>r.id===p);routes.push({...r,id:p+'?tab='+k,name:r.name+' · '+n})}
for(const [,p,s] of src('dataNav.ts').matchAll(/^ (\w+):\{(.+)\}/gm))for(const [,k,n] of s.matchAll(/(\w+):'([^']+)'/g))add(p,k,n)
for(const [,k,n] of src('RuntimeControl.vue').split('const tabs=[')[1].split('] as const')[0].matchAll(/\['(\w+)','([^']+)'\]/g))add('runtime',k,n)
for(const a of [['model-center','quality','实验评估'],['jobs','create','配置实验'],['strategy','runs','生成与调度'],['strategy','evolution','进化记录']])add(...a)
for(const k of ['audit','gaps','tasks','dataset'])add('runtime','collect&operation='+k,k)
for(const id of ['trade-control','schedule'])routes.push({...routes.find(r=>r.id==='runtime'),id,name:id==='schedule'?'自动调度兼容入口':'交易控制兼容入口',alias:true})
save('routes',routes)
const origin='http://127.0.0.1:8888'
const health=await(await fetch(origin+'/health/ready')).json()
assert(health.ready&&!health.login_required&&health.environment==='paper'&&health.live_trading===false)
const b=await chromium.launch({channel:'chrome',headless:true})
const current=out+'/'+stage+'.json'
const rows=filter.length&&existsSync(current)?JSON.parse(read(current,'utf8')):[]
const sizes=[[1920,1080],[1680,945],[1600,900],[1440,900],[1366,768],[2560,1440],[1093,614],[390,844]]
function inspect(){
 const arr=s=>[...document.querySelectorAll(s)].filter(e=>e.offsetHeight&&e.offsetWidth)
 const main=document.querySelector('.dq-workspace,.af-portal')||document.body
 const style=getComputedStyle,box=e=>e.getBoundingClientRect(),sig=e=>[e.localName,e.classList[0],e.parentElement?.classList[0]].filter(Boolean).join('.')
 const cells=arr('td,th'),bad=[],clipped=[],range=document.createRange()
 for(const c of cells){
   range.selectNodeContents(c)
   const lines=[...range.getClientRects()].filter(r=>r.height>4&&r.width>0)
   if(style(c).whiteSpace!=='nowrap'||c.querySelector('br')||lines.length&&Math.max(...lines.map(r=>r.top))-Math.min(...lines.map(r=>r.bottom))>1)bad.push(sig(c))
   if(c.scrollWidth>c.clientWidth+2 && !c.title&&!c.querySelector('[title]') && /hidden|clip/.test(style(c).overflowX))clipped.push(sig(c))
 }
 const overflow=arr('button,.card,section,.metric strong,.dc-metric strong,.sim-metric b,.kpi-row strong,.dq-footer,.wrap,.top,.row,.db-tabs,.facts,.facts b, .dq-centers span,.af-menu span,h1,h2,h3').filter(e=>e.scrollWidth>e.clientWidth+2&&style(e).overflowX==='visible').map(sig)
 const unequal=[]
 for(const row of arr('.dc-cards,.dc-gates,.sim-metrics,.sim-split,.overview-center-grid,.performance-grid,.module-grid,.rc-checks,.af-tiles,.kpi-grid,.kpi-row,.training-grid')){
  if(style(row).display!=='grid')continue
  const rs=[...row.children].filter(e=>e.offsetHeight).map(box)
  for(const r of rs)if(rs.some(t=>Math.abs(t.top-r.top)<=1&&Math.abs(t.bottom-r.bottom)>1))unequal.push(sig(row))
 }
 let alignment,footGap
 const panels=['.return-plot','.drawdown-plot','.evidence-panel',...Array(4).fill('.performance-grid .metric')]
 const [a,c,d,...k]=arr(panels.join(',')).length===7?[...panels.slice(0,3).map(s=>box(document.querySelector(s))),...arr(panels[3]).map(box)]:[]
 if(a&&k[0].left>a.left+5&&k[1].left>k[0].left){
  alignment=Math.max(...[a.left-c.left,a.right-c.right,k[0].left-d.left,k[1].right-d.right,a.top-k[0].top,a.top-k[1].top,a.bottom-k[2].bottom,a.bottom-k[3].bottom,c.top-d.top,c.bottom-d.bottom,...k.flatMap(t=>[t.width-k[0].width,t.height-k[0].height])].map(Math.abs))
  footGap=Math.round(box(document.querySelector('.dq-footer')).top-c.bottom)
 }
 const colors={},font={},seen=new Set()
 const rgb=s=>s.match(/[\d.]+/g)?.map(Number)
 const lum=a=>a.slice(0,3).reduce((n,c,i)=>n+[.2126,.7152,.0722][i]*(c<=10?c/3294.6:((c/255+.055)/1.055)**2.4),0)
 for(const e of arr('h1,h2,h3,.dq-item,.dq-centers span,button,td,th,.alert,small,strong,b,input,select,label,.dq-footer,.af-pop,summary,.tag,.warn,.danger,.bad,.pill')){
  if(e.matches(':disabled')||!e.innerText&&!e.matches('input,select'))continue
  const s=style(e),name=sig(e)
  if(rgb(s.color)?.[3]===0&&!e.value)continue // collapsed icon-only search
  const key=name+s.color+s.backgroundColor
  if(seen.has(key))continue
  seen.add(key)
  let bg=[0,0,0],weight=1
  for(let el=e;el&&weight>.001;el=el.parentElement){
   const col=rgb(style(el).backgroundColor),alpha=col[3]??1
   bg=bg.map((x,i)=>x+weight*col[i]*alpha);weight*=1-alpha
  }
  if(weight>.01)continue
  const x=lum(rgb(s.color)),y=lum(bg),ratio=+((Math.max(x,y)+.05)/(Math.min(x,y)+.05)).toFixed(2)
  if(!colors[name]||ratio<colors[name][0])colors[name]=[ratio,s.color,bg.map(Math.round).join(',')]
  font[name]=s.fontSize
 }
 const unique=a=>[...new Set(a)]
 return {chars:main.innerText.length,headings:unique(arr('h1,h2,h3,summary').map(e=>e.textContent.trim()).filter(t=>t.length<27&&!/[0-9]{5}|[A-Za-z0-9]{12}/.test(t))).slice(0,10),
  tables:arr('table').length,cells:cells.length,wrapped:bad.length,bad:unique(bad),clipped:unique(clipped),charts:arr('canvas').length,
  horizontal:Math.max(main.scrollWidth-main.clientWidth,document.documentElement.scrollWidth-innerWidth),overflow:unique(overflow),unequal:unique(unequal),
  alignment,footGap,colors,font}
}
const selected=routes.filter(r=>!filter.length||filter.includes(r.id))
console.log('Audit',stage,selected.length,'of',routes.length,'files',scan.length)
try{
 const p=await b.newPage({viewport:{width:1920,height:1080},locale:'zh-CN',reducedMotion:'reduce',serviceWorkers:'block'})
 p.setDefaultTimeout(13000)
 let errors=[]
 p.on('pageerror',e=>errors.push(e.name))
 p.on('console',m=>{if(m.type()==='error')errors.push('console error')})
 p.on('response',r=>{if(r.status()>=400)errors.push('HTTP '+r.status())})
 await p.route('**/*',r=>{
  const request=r.request(),url=new URL(request.url())
  if(request.method()!=='GET'||url.origin!==origin){errors.push('blocked '+request.method());return r.abort()}
  if(local&&!/^\/(api|health)\//.test(url.pathname))return r.fulfill({path:join(dist,url.pathname==='/'?'index.html':url.pathname)})
  return r.continue()
 })
 await p.goto(origin+'/')
 await p.locator('.af-form button[type=submit]:enabled').waitFor()
 for(const route of selected){
  const {id,group}=route, key=id.split('?')[0], start=Date.now()
  errors=[]
  try{
   await p.setViewportSize({width:1920,height:1080})
   if(id && await p.locator('.af-form').count()){
    await p.locator('.af-form button[type=submit]:enabled').click()
    await p.locator('.dq-workspace').waitFor()
   }
   if(id.includes('operation='))await p.goto(origin+'/#/runtime?tab=centers')
   if(id)await p.goto(origin+'/#/'+id,{waitUntil:'domcontentloaded'})
   const selector=!id?'.af-form':id==='centers'&&!route.alias?'.af-center':'.dq-item[aria-current=page][data-page="'+(route.redirect||(route.alias?'runtime':key))+'"]'
   await p.locator(selector).first().waitFor({state:'attached'})
   if(key==='validation-center')await p.locator('[data-metric="net"]').waitFor()
   await p.waitForTimeout(id.includes('?')?610:1050)
   const ms=Date.now()-start
   for(const [width,height] of multi?sizes:[[1920,1080]]){
    await p.setViewportSize({width,height})
    await p.evaluate(()=>document.querySelector('.dq-workspace')?.scrollTo(0,0))
    await p.waitForTimeout(multi?380:120)
    const result=await p.evaluate(inspect)
    if(width<=660&&id){
     result.navVisible=await p.evaluate(()=>{
      const nav=document.querySelector('.dq-centers')
      if(!nav)return null
      const {left,right}=nav.getBoundingClientRect(), active=nav.querySelector('[aria-current]')?.getBoundingClientRect()
      return !!active&&active.left>=left-1&&active.right<=right+1
     })
    }
    const file=group+'/'+(id||'login').replace(/[?=&]/g,'-')+'-'+width+'.png'
    const masks=p.locator('.dq-user,.af-identity,input[type=password],input[autocomplete=username],.dq-profile,[name*=token],input[name*=key]')
    await p.mouse.move(0,0)
    await p.screenshot({path:folder+'/'+file,animations:'disabled',mask:[masks],maskColor:'#06254B'})
    const n=rows.findIndex(x=>x.id===id&&x.width===width)
    const row={id,width,height,file,ms,...result,errors:errors.slice()}
    if(n===-1)rows.push(row);else rows[n]=row
    if(result.wrapped||result.horizontal>1||result.overflow.length||result.unequal.length||result.alignment>1||errors.length)console.log(id,width,result.wrapped,result.horizontal,result.overflow.slice(0,4),result.unequal,result.alignment,errors.slice(0,2))
   }
  }catch(e){console.error('blocked',id,e.message.slice(0,130));rows.push({id,errors:[e.name]})}
  save(stage,rows)
 }
 console.log('Captured',rows.length,'errors',rows.filter(x=>x.errors.length).length)
}finally{await b.close()}
