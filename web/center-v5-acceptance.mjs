// Read-only acceptance on a migrated local instance with sealed market data.
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'

const base=new URL(process.env.AFQ_URL||'http://127.0.0.1:8888')
assert(['127.0.0.1','localhost'].includes(base.hostname))
const browser=await chromium.launch({headless:true,...(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})})
try {
 const page=await browser.newPage({locale:'zh-CN'})
 const errors=[]
 page.on('pageerror',e=>errors.push(e.message))
 page.on('response',r=>{if(r.status()>=400&&r.url().includes('/api/v1/'))errors.push([r.url(),r.status()])})
 page.setDefaultTimeout(65000)
 async function inspect(root,tag){
  const state=await root.evaluate(el=>{
   const cells=[...el.querySelectorAll('th,td')].filter(t=>t.offsetWidth)
   const bad=cells.filter(cell=>{
    const walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT)
    const bounds=[]
    for(let node=walker.nextNode();node;node=walker.nextNode()){
     if(!node.textContent.trim())continue
     const range=document.createRange()
     range.selectNodeContents(node)
     bounds.push(...[...range.getClientRects()].filter(x=>x.width&&x.height))
    }
    return cell.querySelector('br')||getComputedStyle(cell).whiteSpace!=='nowrap'||
      (bounds.length&&Math.min(...bounds.map(b=>b.bottom))<=Math.max(...bounds.map(b=>b.top)))||
      (cell.scrollWidth>cell.clientWidth+1&&!cell.title&&!cell.querySelector('[title]'))
   })
   return {cells:cells.length,bad:bad.slice(0,3).map(t=>t.innerText),overflow:document.documentElement.scrollWidth-innerWidth,
    scroll:[...el.querySelectorAll('.scroll')].filter(t=>t.scrollWidth>t.clientWidth).length}
  })
  console.log(tag,state)
  assert.deepEqual(state.bad,[])
  assert(state.overflow<=1)
  return state
 }
 await page.goto(base.href+'#/sources')
 const root=page.getByTestId('center')
 const check=root.getByTestId('center-governance')
 await root.getByRole('button',{name:'业务准入与需求'}).click()
 await check.locator('table tbody tr').first().waitFor()
 for(const width of [1440,375]){
  await page.setViewportSize({width,height:900})
  const run=await inspect(check,'center-'+width)
  assert(run.cells>60)
  if(width===375)assert(run.scroll>0)
 }
 await check.locator('select').selectOption('risk')
 await check.getByText(/风险控制准入/).waitFor()
 await check.locator('select:enabled').waitFor()
 assert((await check.innerText()).includes('98 分'))
 await root.getByRole('button',{name:'证券覆盖'}).click()
 await root.locator('tbody tr button').first().click()
 await root.getByText(/历史指数成分区间/).waitFor()
 await inspect(root,'coverage-detail')
 await page.goto(base.href+'#/factors')
 const lab=page.locator('.flab')
 await lab.getByText(/已核对研究摘要/).waitFor()
 for(const name of ['因子总览','因子管理','分析验证','因子组合','自主进化']){
  await lab.locator('.fnav').getByText(name,{exact:true}).click()
  for(const width of [1440,375]){
   await page.setViewportSize({width,height:900})
   await inspect(lab,name+'-'+width)
  }
 }
 assert.deepEqual(errors,[])
}finally{await browser.close()}
