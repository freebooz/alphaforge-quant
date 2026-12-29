import assert from 'node:assert/strict';
import { chromium } from 'playwright-core';
const browser = await chromium.launch({channel:'chrome',headless:true});
const routes=['data-center','model-center','validation-center','trading-center','system-center'];
const results=[];
try {
 for (const width of [1440,390]) {
  const page=await browser.newPage({viewport:{width,height:900}});
  await page.route(/127\.0\.0\.1:5174\/(api\/v1|health\/ready)/,async route=>{const url=route.request().url().replace('127.0.0.1:5174','127.0.0.1:8888');try { const response=await page.request.fetch(url);await route.fulfill({response}); } catch {}});
  for (const id of routes) {
   await page.goto('http://127.0.0.1:5174/#/'+id);
   await page.locator('.module-center h1').waitFor({timeout:15000});
   const value=await page.evaluate(()=>({title:document.querySelector('.module-center h1')?.textContent,links:document.querySelectorAll('.module-grid>a').length,overflow:document.documentElement.scrollWidth>innerWidth+1,active:!!document.querySelector('aside .major[aria-current="page"]')}));
   assert.equal(value.overflow,false,id+' page overflow'); assert.equal(value.active,true,id+' active navigation'); assert.ok(value.links>=3,id+' links'); results.push({width,id,...value});
  }
  await page.goto('http://127.0.0.1:5174/#/sources');
  await page.locator('.scroll table').first().waitFor({timeout:15000});
  const tables=await page.evaluate(()=>[...document.querySelectorAll('table')].filter(t=>t.clientWidth).map(t=>({rows:[...t.rows].filter(r=>r.clientHeight).length,wrapped:[...t.rows].some(r=>[...r.cells].some(c=>c.clientHeight>Math.max(48,parseFloat(getComputedStyle(c).lineHeight)*2+12))),scroll:!!t.closest('.scroll')})));
  assert.ok(tables.some(t=>t.rows>1&&t.scroll&&!t.wrapped),'table rows stay single line'); results.push({width,id:'sources-tables',tables});
  await page.route('**/api/v1/center/coverage?**',r=>r.fulfill({json:{items:[{code:'EXAMPLE',name:'测试标的',identity_status:'测试数据'}]}}));
  await page.route('**/api/v1/center/detail?**',r=>r.fulfill({json:{membership:[],events:[],gaps:[]}}));
  await page.locator('.af-search [role=combobox]').fill('EXAMPLE');
  await page.locator('.af-search [role=option]').first().click();
  await page.locator('dialog.drawer[open]').waitFor();
  const drawerVisible=await page.locator('dialog.drawer[open]').isVisible(); assert.ok(drawerVisible); results.push({width,id:'drawer',visible:drawerVisible,overflow:await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1)});
  const drawerTable=await page.evaluate(()=>{const d=document.querySelector('dialog[open]');if(!d)return null;const box=document.createElement('div');box.className='scroll';box.innerHTML='<table><thead><tr><th>名称</th><th>数值</th></tr></thead><tbody><tr><td>'+('LONG_VALUE_'.repeat(40))+'</td><td>12345</td></tr></tbody></table>';d.append(box);const cell=box.querySelector('td');const result={nowrap:getComputedStyle(cell).whiteSpace==='nowrap',scrollable:box.scrollWidth>box.clientWidth&&['auto','scroll'].includes(getComputedStyle(box).overflowX),singleRow:cell.getBoundingClientRect().height<50};box.remove();return result});assert.ok(drawerTable?.nowrap&&drawerTable?.scrollable&&drawerTable?.singleRow,'drawer table is one line and scrollable');results.push({width,id:'drawer-table',...drawerTable});
  const longCheck=await page.evaluate(()=>{const box=document.querySelector('.wrap .scroll:has(tbody td)');const cell=box?.querySelector('tbody td');if(!box||!cell)return null;const original=cell.textContent;const before=cell.closest('tr').getBoundingClientRect().height;cell.textContent='LONG_VALUE_'.repeat(40);const result={sameRowHeight:Math.abs(cell.closest('tr').getBoundingClientRect().height-before)<2,scrollable:box.scrollWidth>box.clientWidth&&getComputedStyle(box).overflowX==='auto',nowrap:getComputedStyle(cell).whiteSpace==='nowrap'};cell.textContent=original;return result});assert.ok(longCheck?.sameRowHeight&&longCheck?.scrollable&&longCheck?.nowrap,'long table value stays on one scrollable line');results.push({width,id:'long-value',...longCheck}); await page.unrouteAll({behavior:'ignoreErrors'}); await page.close();
 }
 console.log(JSON.stringify(results));
} finally {await browser.close()}




