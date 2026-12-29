import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
const origin=process.env.AFQ_MODEL_DB==='postgres'?'http://127.0.0.1:18900':'http://127.0.0.1:18899'
if(process.env.AFQ_MODEL_ISOLATED!=='1')throw Error('Requires isolated model fixtures')
const browser=await chromium.launch({channel:'chrome',headless:true})
try{
 const page=await browser.newPage({locale:'zh-CN',reducedMotion:'reduce'})
 const failures=[]
 const timeID=/^\d{8}-\d{6}-\d{3}(?:-[0-9a-f]{4})?$/
 page.setDefaultTimeout(25000)
 page.on('pageerror',e=>failures.push(String(e)))
 page.on('response',r=>{if(r.status()>=400)failures.push(r.url()+' '+r.status())})
 async function check(key){
  const info=await page.evaluate(()=>{
   const issues=[]
   if(document.documentElement.scrollWidth>innerWidth+1)issues.push('page overflow')
   for(const item of document.querySelectorAll('aside .major')){
    if(item.getClientRects().length&&item.scrollWidth>item.clientWidth+1)issues.push('clipped navigation '+item.innerText)
   }
   let cells=0
   const ranges=new Set()
   for(const row of document.querySelectorAll('tr')){
    if(!row.getClientRects().length)continue
    const wrapper=row.closest('.scroll')
    if(!wrapper)issues.push('no scroll container '+row.textContent.slice(0,20))
    else if(wrapper.scrollWidth>wrapper.clientWidth)ranges.add(wrapper)
    for(const cell of row.cells){
     cells++
     const range=document.createRange()
     range.selectNodeContents(cell)
     const lines=[...range.getClientRects()].filter(r=>r.height&&r.width).map(r=>(r.bottom+r.top)/2)
     if(getComputedStyle(cell).whiteSpace!=='nowrap'||Math.max(...lines)-Math.min(...lines)>8||cell.scrollWidth>cell.clientWidth+1)
       issues.push(cell.textContent.slice(0,60))
    }
   }
   for(const box of ranges){
     box.scrollLeft=box.scrollWidth
     if(!box.scrollLeft)issues.push('unreachable')
     box.scrollLeft=0
   }
   return {cells,scrolls:ranges.size,issues}
  })
  console.log(key,JSON.stringify(info))
  assert(info.cells>0)
  assert.deepEqual(info.issues,[])
  if(process.env.AFQ_MODEL_CAPTURE==='1')await page.screenshot({path:'.dev/model5/'+key.replace(' ','-')+'.png'})
 }
 for(const width of [1920,390]){
  await page.setViewportSize({width,height:width===390?844:1080})
  await page.goto(origin+'/#/model-center')
  await page.getByText(/合成验收样本/).first().waitFor()
  await page.getByRole('img',{name:'多周期预测质量趋势'}).waitFor()
  assert.equal(await page.locator('.model-workspace .kpi-row > *').count(),12)
  await page.locator('summary').filter({hasText:'整卡 GPU 利用率'}).first().waitFor()
  if(process.env.AFQ_MODEL_KPI_CAPTURE==='1')await page.screenshot({path:'.dev/kpi-ui-'+width+'.png'})
  await page.getByRole('table',{name:'八周期验证概览'}).getByRole('button',{name:'5 日',exact:true}).click()
  assert.equal(await page.getByLabel('预测周期').inputValue(),'5')
  await page.getByLabel('统计窗口').selectOption('20')
  await page.locator('.quality-meta').getByText(/20 个决策日/).waitFor()
  await page.getByLabel('市场状态').selectOption('1')
  await page.getByRole('table',{name:'八周期验证概览'}).waitFor()
  await page.getByLabel('市场状态').selectOption('-1')
  await page.getByLabel('预测周期').selectOption('20')
  await page.getByRole('button',{name:'模型对比',exact:true}).click()
  await page.getByLabel('验证范围').selectOption('incremental')
  await page.getByRole('table',{name:'配对模型比较'}).waitFor()
  await check('compare '+width)
  await page.getByRole('button',{name:'前瞻核验',exact:true}).click()
  await page.getByText(/没有符合到期及来源要求的样本/).first().waitFor()
  await page.getByRole('button',{name:'质量核验',exact:true}).click()
  await page.getByRole('img',{name:'多周期预测质量趋势'}).waitFor()
  const number=(await page.locator('.model-line span').first().innerText()).replace(/^实验 /,'')
  assert.match(number,timeID)
  assert.match(await page.getByRole('table',{name:'八周期验证概览'}).innerText(),/Rank IC（秩信息系数）/)
  assert.equal(await page.locator('.models-v5').evaluate(el=>getComputedStyle(el).borderTopWidth),'0px')
  if(process.env.AFQ_MODEL_CAPTURE==='1')await page.screenshot({path:'.dev/model5/center-'+width+'.png'})
  await page.locator('.model-diagnostics summary').first().click()
  await page.locator('.model-diagnostics summary').last().click()
  assert.equal(await page.locator('table[aria-label="八周期验证概览"] tbody tr').count(),8)
  await check('metrics '+width)
  await page.getByRole('button',{name:'时序训练',exact:true}).click()
  await page.getByRole('table',{name:'时序架构筛选'}).waitFor()
  await page.getByRole('table',{name:'时序架构筛选'}).getByText('GRU（门控循环单元）').waitFor()
  await page.getByRole('table',{name:'市场分组权重'}).getByText('LightGBM（轻量梯度提升树）').waitFor()
  await check('selection '+width)
  await page.getByRole('button',{name:'混合分析',exact:true}).click()
  await page.getByRole('table',{name:'混合模型独立对照'}).waitFor()
  await check('hybrid '+width)
  await page.getByRole('button',{name:'版本演进',exact:true}).click()
  await page.getByRole('table',{name:'模型演进记录'}).waitFor()
  await page.getByRole('table',{name:'模型演进记录'}).getByRole('button',{name:number}).waitFor()
  await check('history '+width)
  await page.goto(origin+'/#/forecast')
  const table=page.getByRole('table',{name:'多周期股票预测'})
  await table.waitFor()
  await page.locator('[aria-label="逐股预测"] select').nth(1).selectOption('250')
  await page.getByText(/计算 250 日收益/).first().waitFor()
  await check('forecast '+width)
  await table.getByRole('button',{name:'TESTA'}).click()
  await page.getByRole('dialog').getByRole('img',{name:'预测与到期实际收益'}).waitFor()
  await page.getByRole('dialog').getByText('return_1（1 日收益）',{exact:true}).waitFor()
  await check('drawer '+width)
  await page.getByRole('button',{name:'关闭',exact:true}).last().click()
  await page.goto(origin+'/#/jobs')
  await page.locator('.record-no').filter({hasText:number}).first().waitFor()
  assert.equal(await page.getByLabel('选择实验').first().locator('option:checked').innerText(),number)
  assert.match(await page.locator('.title small').first().innerText(),/实验快照 \d{8}-\d{6}-\d{3}/)
  await check('jobs '+width)
  await page.getByRole('link',{name:'控制面板 · 模型训练',exact:true}).click()
  await page.getByLabel('时序候选').first().waitFor()
  const labels=await page.getByLabel('时序候选').first().locator('option').allTextContents()
  assert.equal(labels.filter(v=>v.includes('（')&&v.endsWith('）')).length,9)
  assert.equal(await page.getByLabel('时序候选').inputValue(),width===1920?'auto':'patch')
  await page.getByLabel('时序候选').selectOption('patch')
  await page.getByText(/至少需要 2100 个交易日/).first().waitFor()
  await page.goto(origin+'/#/samples')
  await page.getByLabel('样本与标签概况').waitFor()
  await check('samples '+width)
  await page.goto(origin+'/#/models')
  await page.getByText('fold-1（第 1 折）',{exact:true}).first().waitFor()
  await check('versions '+width)
 }
 // Replay the isolated worker's first epoch, then let the real idle SSE
 // snapshot finish the task. No training jobs are submitted by this test.
 const jobs=await (await page.request.get(origin+'/api/v1/jobs')).json()
 const job=jobs.find(j=>j.state==='done')
 const {epochs}=await (await page.request.get(origin+'/api/v1/model-center/training/'+job.id+'/metrics')).json()
 if(epochs.length){
   const url='**/api/v1/model-center/training/live'
   const activeSnapshot=async route=>{
     const response=await route.fetch()
     const live=await response.json()
     Object.assign(live.device,{collector:'rust',gpu_utilization:0,gpu_available:false,
       gpu_name:'Test GPU',gpu_free_mb:512,gpu_total_mb:4096})
     live.task={id:job.id,note:'合成测试 · 训练中',training:true,started:live.as_of,retries:0,epochs:epochs.slice(0,1)}
     live.counts.running=1
     await route.fulfill({response,json:live})
   }
   await page.route(url,activeSnapshot)
   const stream=page.waitForResponse(r=>r.url().endsWith('/training/events')&&r.status()===200)
   await page.goto(origin+'/#/jobs')
   const chart=page.getByRole('img',{name:'实时训练收敛曲线'})
   await chart.waitFor()
   await page.getByText(/整卡 GPU 利用率 0\.00%/).first().waitFor()
   await page.getByText(/Test GPU · CUDA 训练不可用/).first().waitFor()
   await page.getByLabel('训练曲线').selectOption('资源')
   await page.getByRole('img',{name:'实时训练资源曲线'}).waitFor()
   await page.unroute(url)
   await stream
   await page.locator('.training-chart').waitFor({state:'detached'})
   // Lose the stream once and verify fallback to the authenticated snapshot.
   await page.route(url,activeSnapshot,{times:1})
   await page.route('**/api/v1/model-center/training/events',route=>route.abort(),{times:1})
   await page.reload()
   await page.locator('.training-chart').waitFor()
   await page.getByText(/上次数据已过期/).first().waitFor()
   await page.locator('.training-chart').waitFor({state:'detached'})
   assert.equal(await page.getByText(/上次数据已过期/).count(),0)
 }
 assert.deepEqual(failures,[])
} finally{await browser.close()}
