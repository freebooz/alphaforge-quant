import {fileURLToPath, pathToFileURL} from 'node:url'
import {createRequire} from 'node:module'
import {readFileSync,writeFileSync,mkdirSync} from 'node:fs'
import {resolve} from 'node:path'
import assert from 'node:assert/strict'
const {chromium}=createRequire(new URL('../../../web/package.json',import.meta.url))('playwright-core')
process.chdir(fileURLToPath(new URL('.',import.meta.url)))
const read=name=>readFileSync(name,'utf8')
const paths=read('../../../web/src/Icon.vue').split('const paths:Record<string,string>=')[1].split(';')[0]
const css=read('layout.css').replace('navy.png','data:image/png;base64,'+readFileSync('navy.png').toString('base64'))
const html=`<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>AlphaForge Quant</title><style>${css}</style></head><body><div id="stage"></div><script>
const icons=${paths};
const series=${read('series.json')};
${read('elements.js')}
${read('pages.js')}
${read('shell.js')}
</script></body></html>`
writeFileSync('AlphaForge-UI.html',html)
mkdirSync('png',{recursive:true})
const browser=await chromium.launch({headless:true,args:['--disable-lcd-text'],...(process.env.AFQ_CHROME?{executablePath:process.env.AFQ_CHROME}:{channel:'chrome'})})
try{
 const preview=process.argv.includes('--preview')
 const page=await browser.newPage({viewport:{width:1600,height:1000},locale:'zh-CN',deviceScaleFactor:preview?1:1.5})
 const errors=[]
 page.on('pageerror',err=>errors.push(err.message))
 await page.goto(pathToFileURL(resolve('AlphaForge-UI.html')).href)
 assert.deepEqual(errors,[])
 const names=await page.evaluate(()=>titles.slice(0,pages.length))
 if(!preview)assert.equal(names.length,24)
 const numbers=process.argv.slice(2).filter(x=>/^\d+$/.test(x)).map(Number)
 let checked=0
 for(const width of [1600,390]){
   await page.setViewportSize({width,height:width===1600?1000:844})
   await page.locator('#jump').click()
   assert.equal(await page.locator('dialog a').count(),24)
   await page.locator('dialog a[href="#13"]').click()
   await page.waitForSelector('#stage[data-page="13"]')
   await page.keyboard.press('ArrowRight')
   await page.waitForSelector('#stage[data-page="14"]')
   for(const [i,name] of names.entries()){
     if(numbers.length&&!numbers.includes(i))continue
     await page.evaluate(i=>location.hash=i,i)
     await page.waitForSelector(`#stage[data-page="${i}"]`,{timeout:2500})
     const result=await page.evaluate(()=>{
       const issues=[]
       if(document.documentElement.scrollWidth>innerWidth+1)issues.push(['page overflow',document.documentElement.scrollWidth])
       if([...document.links].some(a=>!pages[Number(a.hash.slice(1))]))issues.push('unmapped page')
       for(const el of document.querySelectorAll('th,td')){
         const range=document.createRange()
         range.selectNodeContents(el)
         if(getComputedStyle(el).whiteSpace!=='nowrap'||range.getBoundingClientRect().height>32*Number(stage.style.zoom)||el.scrollWidth>el.clientWidth+1)issues.push(el.innerText)
       }
       if(innerWidth===1600)for(const el of document.querySelectorAll('.scroller,.content,.item,.stat,.step,.meter,.panelTop,nav,aside,header,.title,.milestone,.workspace')){
         if(el.scrollWidth>el.clientWidth+2||el.scrollHeight>el.clientHeight+2)issues.push([el.className,el.innerText.slice(0,24),el.scrollWidth-el.clientWidth,el.scrollHeight-el.clientHeight])
       }
       return {issues,count:document.querySelectorAll('th,td').length}
     })
     if(result.issues.length)errors.push({width,name,issues:result.issues})
     checked+=result.count
     const filename=String(i+1).padStart(2,'0')+'-'+name+'.png'
     if(width===1600)await page.screenshot({path:preview?'../../../.dev/afq-ui-'+i+'.png':'png/'+filename})
   }
 }
 console.log(JSON.stringify({screens:names.length,checked,errors},null,2))
 assert.equal(errors.length,0)
}finally{await browser.close()}
