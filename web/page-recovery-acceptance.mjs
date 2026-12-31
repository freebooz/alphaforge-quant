// Run after npm run build. All traffic is intercepted, including version probes.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'

const origin = 'http://127.0.0.1:41979'
const index = await readFile(new URL('./dist/index.html', import.meta.url), 'utf8')
const browser = await chromium.launch({ channel: 'chrome', headless: true })
try {
  const page = await browser.newPage({ serviceWorkers: 'block', viewport: { width: 1366, height: 768 } })
  page.setDefaultTimeout(6000)
  const failures = [], writes = [], requests = []
  let fault, updated = false, unavailable = false, probes = 0, documents = 0
  page.on('pageerror', e => failures.push(e.message))
  await page.route('**/*', async route => {
    const req = route.request()
    const { pathname, origin: site } = new URL(req.url())
    if (site !== origin || req.method() !== 'GET') {
      writes.push(req.method() + ' ' + pathname)
      return route.abort()
    }
    if (pathname === '/') {
      const probe = !req.isNavigationRequest()
      if (probe) probes++
      else documents++
      const body = probe && updated ? index.replace(/index-[\w-]+\.js/, 'index-next.js') : index
      return route.fulfill({ contentType: 'text/html', body })
    }
    if (/^\/assets\/[\w.-]+$/.test(pathname)) {
      if (fault?.test(pathname)) return route.fulfill({ status: 404, body: '' })
      return route.fulfill({ path: fileURLToPath(new URL('./dist' + pathname, import.meta.url)) })
    }
    if (pathname === '/health/ready') return route.fulfill({ json: {
      ready: true, environment: 'paper', login_required: false, live_trading: false
    } })
    const key = pathname.slice('/api/v1/'.length)
    requests.push(key)
    if (unavailable && ['snapshots', 'simulation', 'center/browser/versions'].includes(key))
      return route.fulfill({ status: 503, json: { detail: '测试服务暂不可用' } })
    const data = {
      workbench: { role: 'dev', version: '1.2.0', registry: [] }, jobs: [], history: { available: false },
      operations: { training_concurrency: 2 }, 'risk/global': { frozen: false }, snapshots: [], 'center/browser/versions': [],
      simulation: { accounts: [], models: [], coverage: { enabled: false }, global_stop: {}, now: 1 },
    }
    if (Object.hasOwn(data, key)) return route.fulfill({ json: data[key] })
    return route.fulfill({ status: 204 })
  })
  const open = async id => {
    await page.goto('about:blank')
    requests.length = 0
    await page.goto(origin + '/#/' + id)
  }
  const recovery = page.locator('.page-load-state[role=alert]').first()
  const cases = [
    ['data-center', /DataCenterOverview-.*\.js$/, '.dc-head', 'center/kpis'],
    ['browser', /Workbench-.*\.js$/, '.db-view', 'center/browser/catalog'],
    ['model-center', /ModelCenterV5-.*\.js$/, '.models-v5', 'model-center'],
    ['validation-center', /(IndependentCenter|ValidationDashboard)-.*\.js$/, '#validation-summary', 'validation-center/kpis'],
    ['trading-center', /SimulationCenter-.*\.js$/, '.sim-head', 'simulation'],
    ['data-center', /DataCenterOverview-.*\.css$/, '.dc-head', 'center/kpis'],
    ['snapshots', /App-.*\.js$/, '.db-view', 'snapshots'],
  ]
  for (const [id, pattern, selector, api] of cases) {
    updated = id !== 'snapshots'
    fault = pattern
    await open(id)
    await recovery.getByText(updated ? '工作台已更新' : '页面资源加载失败').waitFor()
    assert(!requests.includes(api))
    assert.equal(await page.locator(selector).count(), 0)
    for (const width of [1366, 390]) {
      await page.setViewportSize({ width, height: 768 })
      assert(await recovery.getByRole('button').evaluate(b => {
        const box = b.getBoundingClientRect()
        return box.width > 0 && box.left >= 0 && box.right <= innerWidth && b.scrollWidth <= b.clientWidth + 1
      }))
    }
    fault = undefined
    updated = false
    const prior = documents
    const fetched = page.waitForRequest(r => new URL(r.url()).pathname === '/api/v1/' + api)
    await recovery.getByRole('button', { name: '刷新页面' }).click()
    await fetched
    await page.locator(selector).first().waitFor()
    assert.equal(documents, prior + 1)
    assert.equal(await recovery.count(), 0)
    if (id === 'trading-center') await page.getByText(/尚无独立账户/).waitFor()
    console.log('recovered', id, String(pattern))
  }
  await page.getByText(/尚无已发布的快照/).waitFor()
  for (const [id, empty, retry] of [
    ['snapshots', /尚无已发布的快照/, '.db-view .alert button'],
    ['trading-center', /尚无独立账户/, '.sim-head .alert button'],
    ['prices?tab=events', /尚无可用的停复牌公告版本/, '.db-view .db-head button'],
  ]) {
    unavailable = true
    await open(id)
    await page.getByText(/测试服务暂不可用/).waitFor()
    assert.equal(await page.getByText(empty).count(), 0)
    unavailable = false
    await page.locator(retry).click()
    await page.getByText(empty).waitFor()
    assert.equal(await page.getByText(/测试服务暂不可用/).count(), 0)
  }
  updated = true
  const prior = documents
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await page.locator('.update-notice').getByText('工作台已更新').waitFor()
  await page.getByRole('button', { name: '稍后' }).click()
  assert.equal(await page.locator('.update-notice').count(), 0)
  assert.equal(documents, prior)
  assert(probes > 0)
  assert.deepEqual(writes, [])
  assert.deepEqual(failures, [])
  console.log('Page recovery, API retry, empty states and update notice passed')
} finally {
  await browser.close()
}
