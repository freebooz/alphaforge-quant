const { chromium } = require('../web/node_modules/playwright-core')
;(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage({ acceptDownloads: true })
    await page.goto('https://www.tdx.com.cn/article/vipdata.html', {waitUntil:'domcontentloaded'})
    const link = page.locator("a[href*='hsjday.zip']")
    await link.waitFor()
    const [file] = await Promise.all([page.waitForEvent('download',{timeout:60000}),link.click()])
    await file.saveAs('.dev/cn-open/hsjday.part')
  } finally { await browser.close() }
})().catch(e=>{console.error(e.message);process.exitCode=1})
