const menu=[
 ['总览大屏','grid',0],
 ['数据中心','data',1,'市场与证券','数据源与采集','行情与事件','时序数据治理','数据快照'],
 ['模型训练中心','model',6,'因子库','样本与标签','训练任务','模型版本','预测与核验'],
 ['策略验证中心','chart',11,'策略配置','历史回测','盈利能力验证','影子观察','策略准入与回退'],
 ['交易中心','wallet',16,'模拟账户','自动交易计划','信号与委托','成交与对账','风险控制'],
 ['系统管理','settings',21,'任务与资源','权限与审计','系统设置与运维']
]
const titles=menu.flatMap((g,i)=>i?g.slice(3):[g[0]])
Object.assign(icons,{
 settings:'M4 6h7m4 0h5M4 12h2m4 0h10M4 18h10m4 0h2M11 4h4v4h-4zM6 10h4v4H6zM14 16h4v4h-4z',
 clock:'M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20M12 6v6l4 3',
 left:'M15 5l-7 7 7 7',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
 target:'M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20m0 5a5 5 0 1 0 0 10 5 5 0 1 0 0-10m0 5 9-9',
 cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
 calendar:'M3 5h18v16H3zM3 10h18M8 3v4m8-4v4M7 14h2m3 0h2M7 17h2'
})
const ic=(key,c='')=>`<svg class="ic ${c}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round"><path d="${icons[key]}"/></svg>`
const logo=`<a href="#0" class="brand"><svg viewBox="0 0 50 44"><defs><linearGradient id="brand" x2="0.8" y2="1"><stop stop-color="#82f8ff"/><stop offset="1" stop-color="#1476ff"/></linearGradient></defs><path d="M1 41 22 3h11L13 41Z" fill="#4ddaff"/><path d="m34 8 16 33H17l6-10h11l-6-12Z" fill="url(#brand)"/></svg><b>AlphaForge<small>QUANT</small></b></a>`
const tag=(label,color='ice')=>`<span class="tag ${color}">${label}</span>`
const link=(to,label=titles[to])=>`<a class="link" href="#${to}">${label} ${ic('arrow','small')}</a>`
const btn=(to,label=titles[to],key='arrow',type='primary')=>`<a class="${type}" href="#${to}">${ic(key)}${label}</a>`
const notice=(text,c='blue')=>`<div class="notice ${c}">${ic(c==='mint'?'check':c==='blue'?'help':'warn')}<span>${text}</span></div>`
const grid=(left,right,ratio='1.8fr 1fr')=>`<div class="grid" style="grid-template-columns:${ratio}">${left}${right}</div>`
const panel=(title,body,extra='')=>`<section class="panel"><div class="panelTop"><h2>${title}</h2>${extra.startsWith('<')?extra:`<span class="sub">${extra}</span>`}</div><div class="content">${body}</div></section>`
const list=(...items)=>`<div class="list">${items.map(([k,v,c='',icon])=>`<div class="item"><span>${icon?ic(icon,c):''}${k}</span><b class="${c}">${v}</b></div>`).join('')}</div>`
const steps=(...items)=>`<div class="steps">${items.map(([k,v,msg,c='mint'])=>`<div class="milestone ${c}">${ic(c==='mint'?'check':c==='red'?'warn':'clock')}<div><b>${k}</b><small>${v}</small></div><span>${msg}</span></div>`).join('')}</div>`
const flow=(...items)=>`<div class="flow">${items.map(([k,v,s,c='ice'])=>`<div class="step ${c}">${ic(k)}<b>${v}</b><small>${s}</small></div>`).join(ic('arrow','blue'))}</div>`
const stats=(...items)=>`<div class="stats">${items.map(([k,v,h,icon='layers',c=''])=>`<div class="stat"><span class="label">${k}</span><b class="${c}">${v}</b><small>${h}</small>${Array.isArray(icon)?spark(icon,c):ic(icon)}</div>`).join('')}</div>`
const num=(v,u)=>v+`<i>${u}</i>`
const meters=(...rows)=>`<div class="meters">${rows.map(([k,v,t,c='ice'])=>`<div class="meter"><span>${k}</span><div class="track"><i class="${c}" style="width:${v}%"></i></div><b class="${c}">${t}</b></div>`).join('')}</div>`
const ring=(value,label,segments,detail)=>`<div class="split"><div class="ring" style="background:conic-gradient(${segments})"><div class="center"><b>${value}</b><small>${label}</small></div></div>${detail}</div>`
function table(title,columns,rows,extra=''){
 const cols=columns.split('|')
 const cells=(r,el)=>r.map((s,i)=>`<${el} class="${cols[i][0]==='>'?'num':''}">${s}</${el}>`).join('')
 return panel(title,`<div class="scroller"><table><thead><tr>${cells(cols.map(k=>k.replace(/^>/,'')),'th')}</tr></thead><tbody>${rows.map(r=>`<tr>${cells(Array.isArray(r)?r:r.split('|'),'td')}</tr>`).join('')}</tbody></table></div>`,extra)
}
const palette=['#42ecff','#388aff','#c5deff','#ffa696','#54ebc7']
const legend=(...names)=>`<div class="legend">${names.map((k,i)=>`<span><i style="background:${palette[i]}"></i>${k}</span>`).join('')}</div>`
const points=(a,w,h,x,y,lo=Math.min(...a),hi=Math.max(...a))=>a.map((v,i)=>[(x+w*i/(a.length-1)).toFixed(1),(y+h*(hi-v)/(hi-lo||1)).toFixed(1)].join(',')).join(' ')
function spark(a,c){
 const line=points(a,80,28,2,4)
 return `<svg viewBox="0 0 84 36" class="spark ${c||'ice'}"><polygon points="2,36 ${line} 82,36" fill="currentColor" opacity=".09"/><polyline points="${line}" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>`
}
const chart=(inner,w=780,h=240)=>`<svg viewBox="0 0 ${w} ${h}" class="chart" preserveAspectRatio="none" fill="#afc7e8" font-size="14" font-family="Segoe UI, Microsoft YaHei">${inner}</svg>`
const line=(x,y,z,t,c='#24456c',d='')=>`<line x1="${x}" y1="${y}" x2="${z}" y2="${t}" stroke="${c}" stroke-dasharray="${d}"/>`
const textAt=(x,y,s,anchor='middle',color='#b8cdeb',size=14)=>`<text x="${x}" y="${y}" fill="${color}" font-size="${size}" text-anchor="${anchor}">${s}</text>`
const box=(x,y,w,h,c,r=1)=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${c}"/>`
function equity(w=790){
 let area='',s='',x=52,y=12,h=200,b=w-x-14
 for(let i=0;i<=5;i++)s+=line(x,y+i*40,w-14,y+i*40,'#2a4a73','4 4')+textAt(x-9,17+i*40,(180-i*20)+'k','end')
 for(let i=0;i<7;i++){
   const p=x+b*i/6
   s+=line(p,10,p,212,'#1a395b','4 5')+textAt(p,235,series.dates[Math.round(i*(series.dates.length-1)/6)].slice(0,7),i===0?'start':i===6?'end':'middle')
 }
 for (const i of [2,1,0]){
   const data=series[['ensemble','equal','spy'][i]],pts=points(data,b,h,x,y,80000,180000)
   if(!i)area=`<defs><linearGradient id="fade" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#00baff" stop-opacity=".31"/><stop offset="1" stop-color="#008aff" stop-opacity="0"/></linearGradient></defs><polygon points="${x},212 ${pts} ${x+b},212" fill="url(#fade)"/>`
   s+=`<polyline points="${pts}" fill="none" stroke="${palette[i]}" stroke-linejoin="round" stroke-width="${[2.5,2,1.5][i]}" stroke-dasharray="${i===2?'5 4':''}"/>`
 }
 return legend('融合策略','同池等权','SPY 持有')+chart(area+s,w)
}
function candles(){
 const a=series.candles,lo=Math.floor(Math.min(...a.map(d=>d[3]))/10)*10,hi=Math.ceil(Math.max(...a.map(d=>d[2]))/10)*10
 const y=v=>12+145*(hi-v)/(hi-lo)
 let s=''
 for(let i=lo;i<=hi;i+=10)s+=line(45,y(i),778,y(i),'#24466a','3 4')+textAt(36,y(i)+4,i,'end')
 a.forEach(([d,o,h,l,c,v],i)=>{
   const x=52+i*11.3,clr=c>=o?'#45e8d6':'#ff948e'
   s+=line(x,y(h),x,y(l),clr)+box(x-3.6,Math.min(y(c),y(o)),7.2,Math.max(.9,Math.abs(y(c)-y(o))),clr)+box(x-3.6,212-v/3500000,7.2,v/3500000,clr+'90')
   if(i%10===0)s+=textAt(x,235,d.slice(5))
 })
 return '<div class="legend"><span>AAPL　342.43 USD</span><span class="mint">上涨</span><span class="red">下跌</span><span>下图为成交量</span></div>'+chart(s)
}
function costs(){
 let s=''
 for(let i=-6;i<=6;i+=3)s+=line(54,111-i*15,765,111-i*15,i?'#23426c':'#89abc7',i?'4 4':'')+textAt(42,116-i*15,i,'end')
 ;[5.39,3.47,-4.01,.28].forEach((v,i)=>{
   const x=146+i*172,c=v>0?palette[0]:palette[3]
   s+=box(x-34,Math.min(111-v*15,111),68,Math.abs(v*15),c,3)+textAt(x,111-v*15+(v<0?21:-9),(v>0?'+':'')+v.toFixed(2),'middle',c,17)+textAt(x,230,['零成本','基础成本','两倍成本','三倍成本'][i])
 })
 return chart(s)
}
function splits(){
 let s=''
 for(let i=0;i<4;i++){
   let x=92,y=12+i*50
   s+=textAt(4,y+18,['第 1 折','第 2 折','第 3 折','历史模拟'][i],'start')
   for(const [j,w] of [280+86*i,43,24,86-(i===3?43:0)].entries()){
     s+=box(x,y,w,25,palette[j],3)
     if(!j)s+=textAt(x+12,y+18,[2960,3212,3464,3716][i]+' 日','start','#012246')
     x+=w+7
   }
 }
 return legend('训练期（压缩显示）','验证','校准','测试')+chart(s,780,214)
}

