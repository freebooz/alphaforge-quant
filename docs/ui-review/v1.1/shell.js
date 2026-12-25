const stage=document.getElementById('stage')
const nav=(i)=>menu.findLast(g=>g[2]<=i)
const pad=i=>String(i).padStart(2,'0')
const jump=document.createElement('dialog')
jump.className='jump'
jump.setAttribute('aria-label','全部页面')
document.body.append(jump)
function showIndex(){
 jump.innerHTML='<div class="between"><h2>全部页面</h2><button aria-label="关闭">'+ic('close')+'</button></div>'+menu.map(([name,icon,start,...items])=>{
  if(!start)items=[name]
  return (start?'<h3>'+name+'</h3>':'')+items.map((title,n)=>`<a class="${stage.dataset.page==start+n?'on':''}" href="#${start+n}"><small>${pad(start+n+1)}</small>${title}</a>`).join('')
 }).join('')
 jump.showModal()
 jump.querySelector('.on').scrollIntoView({block:'nearest'})
}
jump.onclick=e=>{if(e.target.closest('button,a')||e.clientX<jump.getBoundingClientRect().left)jump.close()}
const op=(id,name,key)=>`<a class="op" href="#${id}" title="${name}" aria-label="${name}">${ic(key)}</a>`
function draw(){
 const id=Number(location.hash.slice(1)),i=pages[id]?id:0,p=pages[i],category=nav(i)
 const tools=`<div class="tools"><button title="全部页面" aria-label="全部页面" class="op" id="jump">${ic('grid')}</button>${op((i+23)%24,'上一页','left')}${op((i+1)%24,'下一页','right')}<button title="全屏" aria-label="全屏" class="op" id="fullscreen">${ic('full')}</button></div>`
 const side=`<aside>${logo}<nav>${menu.map(g=>{
 const [name,symbol,n,...items]=g,active=g===category
 return `<a class="major ${active?'on':''}" href="#${n}">${ic(symbol)}${name}${n?ic(active?'down':'right'):''}</a>`+(active?`<div class="subgroup">${items.map((k,j)=>`<a class="minor ${n+j===i?'on':''}" href="#${n+j}">${k}</a>`).join('')}</div>`:'')
 }).join('')}</nav><div class="asideFoot"><a href="#22">${ic('shield','ice')}仅模拟 · 实盘关闭</a><small>本机研究环境　/　USD</small></div></aside>`
 const standard=`<header><div class="row">${ic('panel','blue')}${category[0]}${ic('right','small')}<strong>${titles[i]}</strong></div><div class="row">${ic('calendar','small')}纽约 2026-12-25 <i class="sep"></i>美股 · 日线 <i class="sep"></i>${tag('研究员','blue')}${tools}</div></header>
 <div class="title between"><div><h1>${titles[i]}</h1><p>${p.context}</p></div><div class="row">${btn(0,'总览大屏','grid','secondary')}${btn(p.to,p.action)}</div></div>`
 const overview=`<header>${logo}<h1>量化研究总览</h1><div class="row">${tag('仅模拟 · 实盘关闭')}${tools}</div></header>
 <div class="title between"><div class="row"><strong>美股</strong>纽约 2026-12-25 <i class="sep"></i>快照截至 12-23 <i class="sep"></i><span class="sub">A 股未接入</span>${wait('3 项待处理')}</div><div class="row">${menu.slice(1).map(([n,s,k])=>`<a href="#${k}">${ic(s)}${n}</a>`).join('<i class="sep"></i>')}</div></div>`
 document.title='AlphaForge Quant · '+titles[i]
 stage.className=i?'':'overview'
 stage.innerHTML=`${i?side:''}<main>${i?standard:overview}<div class="workspace" style="grid-template-rows:${p.rows}">${p.summary}${p.middle}${p.bottom}</div><footer><span>${ic('layers','small')}AlphaForge Quant　/　V1.1 界面设计　·　示例数据</span><span>${category[0]}　／　${pad(i+1)}　·　24</span></footer></main>`
 document.getElementById('fullscreen').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen()
 document.getElementById('jump').onclick=showIndex
 document.querySelectorAll('.scroller').forEach(el=>{el.tabIndex=0})
 window.scrollTo(0,0)
 stage.dataset.page=i
}
function fit(){
 const compact=innerWidth<=1000
 stage.style.zoom=compact?1:Math.max(.62,Math.min(innerWidth/1600,innerHeight/1000))
 stage.style.marginTop=compact?'0':Math.max(0,(innerHeight/Number(stage.style.zoom)-1000)/2)+'px'
}
addEventListener('hashchange',draw)
addEventListener('resize',fit)
addEventListener('keydown',e=>{
 if(jump.open||e.target.closest('.scroller')||e.altKey||e.ctrlKey||e.metaKey)return
 if(['ArrowLeft','ArrowRight'].includes(e.key))location.hash=(Number(stage.dataset.page)+(e.key==='ArrowLeft'?23:1))%24
})
fit()
draw()

