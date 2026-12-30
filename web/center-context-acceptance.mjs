// Read-only drill for a populated local paper workspace. Pass --preview to test web/dist.
import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'
import {existsSync} from 'node:fs'

const origin='http://127.0.0.1:8888'
const preview=process.argv.includes('--preview')
const b=await chromium.launch({headless:true,channel:'chrome'})
try{
 const page=await b.newPage({locale:'zh-CN',viewport:{width:1440,height:900}})
 page.setDefaultTimeout(12000)
 const errors=[],calls=[]
 page.on('pageerror',e=>errors.push(e.message))
 await page.route('**/*',r=>{
  const u=new URL(r.request().url())
  if(u.origin!==origin||r.request().method()!=='GET')return r.abort()
  if(u.pathname.startsWith('/api/'))calls.push(u.pathname)
  if(preview&&(u.pathname==='/'||/^\/assets\/[\w.-]+$/.test(u.pathname))){
   const file='dist'+(u.pathname==='/'?'/index.html':u.pathname)
   if(existsSync(file))return r.fulfill({path:file})
  }
  return r.continue()
 })
 const read=async path=>(await page.request.get(origin+'/api/v1/'+path)).json()
 const ready=await (await page.request.get(origin+'/health/ready')).json()
 assert(ready.ready&&ready.environment==='paper'&&!ready.live_trading)
 const forward=(await read('validation-center/kpis')).objects.filter(o=>o.env==='forward')
 const accounts=(await read('simulation')).accounts.filter(a=>a.status!=='ARCHIVED')
 assert(forward.length>=2&&accounts.length>=2,'需要两条独立验证记录和两个模拟账户')
 const go=async path=>page.goto(origin+'/#/'+path)
 const select=label=>page.getByLabel(label,{exact:true}).first()
 const waitChoice=async (label,id)=>page.waitForFunction(([k,v])=>[...document.querySelectorAll('select')].some(s=>s.getAttribute('aria-label')===k&&s.value===v),[label,id])
 const first=forward[0].id
 await go('validation-center')
 await select('搜索策略').fill(first)
 await page.locator('.lifecycle-table tbody tr a').first().click()
 await waitChoice('选择实验',first)
 assert.equal(page.url(),origin+'/#/shadow?run='+first)
 await page.waitForFunction(()=>document.querySelector('main')?.innerText.includes('影子观察'))
 assert(calls.includes('/api/v1/paper/'+first+'/ledger'))
 assert(calls.filter(x=>x.includes('/paper/')).every(x=>x.includes(first)))
 await page.reload()
 await waitChoice('选择实验',first)
 await select('选择实验').selectOption(forward[1].id)
 await page.waitForURL('**/shadow?run='+forward[1].id)
 await waitChoice('选择实验',forward[1].id)
 await go('shadow?run=wrong')
 await page.getByText(/实验编号无效/).first().waitFor()
 assert.equal(await select('选择实验').count(),0)
 await go('shadow?run='+first)
 await waitChoice('选择实验',first)
 console.log('Pinned experiment, reload, change and invalid link passed')
 const id=accounts[1].id
 await go('trading-center')
 await select('切换模拟账户').selectOption(id)
 await page.locator('.sim-nav a[href="#/risk?account='+id+'"]').click()
 await waitChoice('切换模拟账户',id)
 await page.locator('.sim-head').getByText(id,{exact:true}).waitFor()
 assert(calls.includes('/api/v1/simulation/accounts/'+id))
 for(const width of [1440,390,320]){
  await page.setViewportSize({width,height:844})
  await page.waitForTimeout(400)
  const result=await page.evaluate(()=>{
   const cells=[...document.querySelectorAll('main :is(th,td)')].filter(c=>c.offsetHeight)
   const wrap=cells.filter(c=>{
    const r=document.createRange()
    r.selectNodeContents(c)
    const boxes=[...r.getClientRects()].filter(k=>k.height&&k.width)
    return getComputedStyle(c).whiteSpace!=='nowrap'||c.querySelector('br')||
      Math.min(...boxes.map(k=>k.bottom))<=Math.max(...boxes.map(k=>k.top))
   })
   return [document.documentElement.scrollWidth-innerWidth,cells.length,wrap.map(c=>c.innerText.slice(0,30))]
  })
  console.log('risk layout',width,result)
  assert.equal(result[0],0)
  assert.equal(result[2].length,0)
 }
 await page.getByText('前往本账户监控与处置').click()
 await waitChoice('切换模拟账户',id)
 await go('risk?account=wrong')
 await page.getByText(/指定模拟账户不可用/).waitFor()
 assert.equal(await page.locator('.sim-ledger').count(),0)
 await go('risk?account='+id)
 await waitChoice('切换模拟账户',id)
 await select('切换模拟账户').selectOption(accounts[0].id)
 await page.locator('.sim-head').getByText(accounts[0].id,{exact:true}).waitFor()
 await page.locator('.sim-nav a[href*="journal"]').click()
 await waitChoice('切换模拟账户',accounts[0].id)
 assert.deepEqual(errors,[])
 console.log('Risk, account control, invalid account and journal passed')
}finally{await b.close()}
