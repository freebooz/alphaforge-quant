// Instrument only the disposable test bundle. No chart registry is exposed in the application build.
import {createRequire} from 'node:module'
import {resolve,join} from 'node:path'
import {writeFileSync,readFileSync,mkdirSync} from 'node:fs'
import {pathToFileURL} from 'node:url'
import assert from 'node:assert/strict'
const require=createRequire(resolve('web/package.json'))
const {chromium}=require('playwright-core')
const {build}=await import(pathToFileURL(require.resolve('vite')))
const root=resolve('web'),dir=resolve('.dev/v4-chart-test'),origin='http://127.0.0.1:8888'
const out='docs/ui-review/v4'
const h=await (await fetch(origin+'/health/ready')).json()
assert(h.ready&&!h.login_required&&h.environment==='paper'&&!h.live_trading)
await build({root,logLevel:'error',build:{outDir:dir,emptyOutDir:false},plugins:[{
 name:'measure-echarts',enforce:'pre',transform(code,id){
  if(id.endsWith('/src/main.ts'))return code+'\nimport {getInstanceByDom} from "echarts/core";window.chartAt=getInstanceByDom'
 }
}]})
const browser=await chromium.launch({channel:'chrome',headless:true})
const p=await browser.newPage({locale:'zh-CN',reducedMotion:'reduce'})
const measurements=[],errors=[]
p.on('pageerror',e=>errors.push(e.name))
p.setDefaultTimeout(20000)
await p.route('**/*',r=>{
 const u=new URL(r.request().url())
 if(u.origin!==origin||r.request().method()!=='GET'){errors.push('blocked');return r.abort()}
 return /^\/(health|api)\//.test(u.pathname)?r.continue():r.fulfill({path:join(dir,u.pathname==='/'?'index.html':u.pathname)})
})
try{
 const response=p.waitForResponse(r=>r.ok()&&r.url().includes('/validation-center/kpis?'))
 await p.goto(origin+'/#/validation-center')
 await p.locator('.drawdown-plot canvas').waitFor()
 const {detail:{curve}}=await (await response).json()
 assert(curve.length)
 const compare=async (scale=1)=>p.evaluate(({curve,scale})=>{
  const nodes=[...document.querySelectorAll('.validation-plot .validation-chart')]
  const [a,b]=nodes.map(n=>window.chartAt(n))
  const A=a.getOption(),B=b.getOption()
  const [left,right]=nodes.map(n=>n.getBoundingClientRect().left)
  let error=0,misaligned=0,priceDiff=0
  const match=(a,b)=>{if(a==null||b==null)return a==b?0:1;return Math.abs(a-b)}
  for(const [i,v] of curve.entries()){
   if([A,B].some(o=>o.xAxis[0].data[i]!==v.day))misaligned++
   const x=a.convertToPixel({xAxisIndex:0},v.day),y=b.convertToPixel({xAxisIndex:0},v.day)
   if(!Number.isFinite(x+y))misaligned++
   else error=Math.max(error,Math.abs(x+left-y-right))
   priceDiff=Math.max(priceDiff,match(A.series[0].data[i],(v.nav-1)*100),match(B.series[0].data[i],-100*v.drawdown))
   if(A.series[1])priceDiff=Math.max(priceDiff,match(A.series[1].data[i],v.benchmark==null?null:(v.benchmark-1)*100))
  }
  const colors=[...A.series,...B.series].map(s=>s.color)
  const zoom=[A,B].map(o=>o.dataZoom[0].end-o.dataZoom[0].start)
  const labels=b.getZr().storage.getDisplayList().filter(x=>x.type==='tspan').map(x=>x.style.text)
  const trough=Math.min(...B.series[0].data).toFixed(2)+'%'
  return {width:innerWidth,height:innerHeight,scale,points:curve.length,error,misaligned,priceDiff,colors,zoom,extreme:labels.includes(trough),charts:nodes.length}
 },{curve,scale})
 for(const [w,h] of [[2560,1440],[1920,1080],[1680,945],[1600,900],[1440,900],[1366,768]])for(const scale of [1,1.1,1.25]){
  await p.setViewportSize({width:Math.round(w/scale),height:Math.round(h/scale)})
  await p.waitForTimeout(250)
  measurements.push(await compare(scale))
 }
 await p.setViewportSize({width:1920,height:1080})
 await p.waitForTimeout(350)
 const plot=p.locator('.return-plot')
 await plot.getByRole('button',{name:'放大'}).click()
 await p.waitForTimeout(300)
 const zoomIn=await compare()
 await p.locator('.drawdown-plot').getByRole('button',{name:'缩小'}).click()
 await p.waitForTimeout(300)
 const restored=await compare()
 const summary={measurements,zoomIn,restored,errors}
 writeFileSync(out+'/axis.json',JSON.stringify(summary,null,1))
 console.log('Samples',measurements.length,'data',restored,'zoom',zoomIn.zoom,'errors',errors)
 assert.deepEqual(errors,[])
 for(const v of [...measurements,restored,zoomIn]){
  assert(v.error<=1&&!v.misaligned&&v.priceDiff<1e-8&&v.charts===2,JSON.stringify(v))
  assert.deepEqual(v.colors.map(s=>s.toLowerCase()),['#28d5ff','#ffe29a','#ffa91f'])
 }
 assert(zoomIn.zoom[0]===zoomIn.zoom[1]&&zoomIn.zoom[0]<100)
 assert(restored.zoom.every(x=>x===100)&&restored.extreme)
}finally{await browser.close()}