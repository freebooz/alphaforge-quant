// Default: GET-only integration check. --layout: offline rendering with explicitly synthetic test data.
import assert from 'node:assert/strict'
import {fileURLToPath} from 'node:url'
import {chromium} from 'playwright-core'

const layout = process.argv.includes('--layout')
const root = new URL(process.env.AFQ_AUTONOMOUS_URL || 'http://127.0.0.1:18898')
assert(['localhost','127.0.0.1','[::1]'].includes(root.hostname))

async function mountLayout(page) {
  const {build} = await import('vite')
  const {default:vue} = await import('@vitejs/plugin-vue')
  const fixture = 'autonomous-layout.js'
  const entry = `
    import {createApp} from 'vue'
    import Panel from '/src/AutonomousPanel.vue'
    import '/src/theme.css'
    import '/src/validation.css'
    import '/src/terminal.css'
    import '/src/workspace.css'
    const long = '仅供离线布局测试，长任务及工作区标识'.repeat(10)
    const task = {id:'layout-only',iteration_id:long,priority:'P1',owner:'AGENT_A',status:'WAITING_FOR_AUTH',objective:long,reason:long,attempts:0}
    const snapshot = {
      scheduler:{state:'STOPPED',reason:long},tasks:[task],
      agents:['AGENT_A','AGENT_B'].map(agent_id=>({agent_id,status:'IDLE',workspace:long,session_id:long})),
      evaluation:{current_level:'UNASSESSED',engineering:{items:[{name:long,status:'PENDING'}]},dual_agent:{automatic_wakeup_verified:false},
        observations:{accounts:[{account:long,mode:'replay',cash_cents:1234567890123}],
          strategies:[{code:long}],profit_watch:[{run_id:long}],forward_cohorts:[{run_id:long}]},
        investment_capability:{},autonomous_operation:{},self_evolution:{},pending_validation:[long]},
      evidence:[{id:'test',digest:long,kind:'layout'}],events:[{id:long,kind:'layout',detail:long}],
      releases:[{id:long,reason:long,status:'RELEASED'}],models:[{id:long,kind:'layout'}],resources:{},
      budget:[{account:'AGENT_A',daily_tokens:12345678901234,remaining_usd:0},
        {account:'AGENT_B',daily_runs:37,max_runs:null,remaining_usd:0},
        {account:'INVESTMENT_AI',daily_runs:0,max_runs:0,remaining_usd:0}],
      budget_history:[{account:'AGENT_A',tokens:12345678901234}],
    }
    window.sent = []
    async function api(path,options) {
      if (path === 'autonomous') return snapshot
      if (path === 'autonomous/evidence/test') return {long}
      if (path === 'autonomous/control' && options?.method === 'POST') {
        const request = JSON.parse(options.body)
        window.sent.push(request)
        snapshot.scheduler.state = request.action === 'pause' ? 'PAUSED' : 'RUNNING'
        return {message:'离线布局测试'}
      }
      throw Error('Unexpected fixture operation')
    }
    createApp(Panel,{api,editable:true}).mount('.wrap')
  `
  const {output} = await build({
    root:fileURLToPath(new URL('.',import.meta.url)),configFile:false,logLevel:'error',
    plugins:[vue(),{name:'layout-entry',resolveId:id=>id===fixture ? id : null,load:id=>id===fixture ? entry : null}],
    build:{write:false,rollupOptions:{input:fixture,output:{format:'iife'}}},
  })
  await page.setContent('<div class="terminal"><main><div class="wrap"></div></main></div>')
  for (const f of output.filter(f=>f.fileName.endsWith('.css'))) await page.addStyleTag({content:f.source})
  await page.addScriptTag({content:output.find(f=>f.isEntry).code})
}

async function verifyTables(scope, label) {
  const report = await scope.evaluate(el => {
    const errors = []
    let cells=0
    if (document.documentElement.scrollWidth > innerWidth+1 || el.scrollWidth > el.clientWidth+1) errors.push('page overflow')
    for (const cell of el.querySelectorAll('td,th')) {
      if (!cell.getClientRects().length) continue
      cells++
      const range = document.createRange()
      range.selectNodeContents(cell)
      const centers = [...range.getClientRects()].filter(r=>r.width && r.height).map(r=>(r.top+r.bottom)/2)
      const region = cell.closest('.scroll')
      if (!region || !['auto','scroll'].includes(getComputedStyle(region).overflowX) ||
        getComputedStyle(cell).whiteSpace !== 'nowrap' || cell.querySelector('br') ||
        cell.scrollWidth > cell.clientWidth+1 || Math.max(...centers)-Math.min(...centers)>8) {
        errors.push(cell.cellIndex)
      }
    }
    return {cells,errors}
  })
  assert.deepEqual(report.errors,[],label)
  if (layout) assert(report.cells > 0,label)
  return report.cells
}

const browser = await chromium.launch({channel:process.env.AFQ_BROWSER || 'chrome',headless:true})
try {
  const page = await browser.newPage({locale:'zh-CN'})
  page.setDefaultTimeout(18000)
  const errors=[]
  page.on('pageerror',e=>errors.push(e.name))
  if (layout) await mountLayout(page)
  else {
    await page.route('**/api/**',route => {
      const req = route.request()
      if (req.method() === 'GET' && new URL(req.url()).origin === root.origin) return route.continue()
      errors.push(req.method())
      return route.abort()
    })
    await page.goto(root.origin+'/#/resources')
  }
  const panel = page.locator('.autonomous')
  const click = name=>panel.getByRole('button',{name,exact:true}).first().click()
  await panel.getByText(/调度器 ·/).waitFor()
  for (const width of [1680,390]) {
    let count=0
    await page.setViewportSize({width,height:900})
    if (await panel.getByText('执行详情').count()) {
      await click('执行详情')
      const drawer = panel.getByRole('dialog')
      await drawer.waitFor()
      count += await verifyTables(drawer,'执行详情')
      await click('关闭')
    }
    for (const name of ['迭代队列','目标验收','验收证据','版本与进化','费用与资源','调度事件']) {
      await click(name)
      count += await verifyTables(panel,name)
      if (layout && name === '费用与资源') {
        assert.equal(await panel.getByText('不限次数',{exact:true}).count(),1)
        assert.equal(await panel.locator('tr').filter({hasText:'不限次数'}).getByText('37',{exact:true}).count(),1)
        assert(await panel.getByText('未知',{exact:true}).count() > 0)
        assert(await panel.getByText('12345678901234',{exact:true}).count() > 0)
      }
      if (name === '验收证据' && await panel.getByText('查看证据').count()) {
        await click('查看证据')
        await panel.getByRole('dialog').locator('pre').waitFor()
        await click('关闭')
      }
    }
    assert(count > 0)
    console.log(layout ? 'Offline synthetic layout' : 'Read-only integration',width,count,'single-line cells')
  }
  if (layout) {
    page.on('dialog',d=>d.accept())
    await click('启动迭代')
    await click('暂停迭代')
    await click('恢复迭代')
    await click('健康检查')
    await click('立即评估')
    await click('迭代队列')
    await click('停止任务')
    await click('版本与进化')
    await click('恢复上一稳定版本')
    assert.deepEqual(await page.evaluate(()=>window.sent),[
      {action:'start'},{action:'pause'},{action:'resume'},{action:'health'},{action:'evaluate'},
      {action:'cancel',task_id:'layout-only'},{action:'rollback'},
    ])
  }
  assert.deepEqual(errors,[])
} finally {
  await browser.close()
}
