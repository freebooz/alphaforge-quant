export type Bar=Record<string,any>
type N=number|null
const valid=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)
const round=(v:number)=>Number(v.toFixed(5))
export function adjusted(rows:Bar[],mode:string){
 if(mode==='source'||!rows.length)return rows
 const isVendor=rows[0].source!=null
 let factors:number[]=[]
 if(isVendor){
  if(rows.some(r=>r.source!=='yahoo'||!(r.close>0&&r.adj_close>0)))return []
  factors=rows.map(r=>r.adj_close/r.close)
 }else{
  if(rows.some(r=>!(r.close>0&&r.split>0&&valid(r.dividend)&&r.dividend>=0)))return []
  let scale=1
  factors=rows.map((r,i)=>{if(i>0)scale*=r.split*(1+r.dividend/r.close);return scale})
 }
 const anchor=mode==='front'?factors[factors.length-1]:factors[0]
 if(!valid(anchor)||anchor<=0)return []
 return rows.map((r,i)=>{
  const out={...r}
  for(const k of ['open','close','high','low'])out[k]=valid(r[k])?r[k]*factors[i]/anchor:null
  return out
 })
}
function periodKey(day:string,unit:string){
 const d=new Date(day+'T00:00:00Z')
 if(unit==='week'){d.setUTCDate(d.getUTCDate()-(d.getUTCDay()+6)%7);return d.toISOString().slice(0,10)}
 if(unit==='quarter')return day.slice(0,4)+'Q'+Math.floor(d.getUTCMonth()/3)
 return day.slice(0,unit==='year'?4:7)
}
export function aggregate(rows:Bar[],unit:string){
 if(unit==='day')return rows
 const groups=new Map<string,Bar[]>()
 for(const r of rows){
  const id=periodKey(r.date,unit)
  if(!groups.has(id))groups.set(id,[])
  groups.get(id)!.push(r)
 }
 return Array.from(groups.values(),a=>{
  const end=a[a.length-1],out:Bar={date:end.date,symbol:end.symbol}
  for(const k of ['open','close','high','low','volume']){
   const values=a.map(r=>r[k])
   out[k]=!values.every(valid)?null:k==='open'?values[0]:k==='close'?end.close:k==='high'?Math.max(...values):k==='low'?Math.min(...values):values.reduce((x,y)=>x+y,0)
  }
  return out
 })
}
function windowed(arr:N[],n:number,fn:(a:number[])=>number){
 return arr.map((_,i)=>{
  if(i<n-1)return null
  const a=arr.slice(i+1-n,i+1)
  return a.every(valid)?round(fn(a)):null
 })
}
const avg=(a:number[])=>a.reduce((s,v)=>s+v,0)/a.length
const dev=(a:number[])=>{const mean=avg(a);return Math.sqrt(avg(a.map(v=>(v-mean)**2)))}
function ema(a:N[],n:number){
 let prior:N=null
 return a.map((v):N=>{
  if(!valid(v)){prior=null;return null}
  prior=prior==null?v:(2*v+(n-1)*prior)/(n+1)
  return round(prior)
 })
}
export function indicator(rows:Bar[],name:string):Record<string,N[]>{
 const values=rows.map(r=>valid(r.close)?r.close:null)
 const returns=values.map((v,i)=>{const prior=values[i-1];return valid(v)&&valid(prior)&&v>0&&prior>0?v/prior-1:null})
 if(name==='MA')return Object.fromEntries([5,10,20,30,60,120,250].map(n=>['MA'+n,windowed(values,n,avg)]))
 if(name==='EMA')return {EMA12:ema(values,12),EMA26:ema(values,26)}
 if(name==='BOLL')return {中轨:windowed(values,20,avg),上轨:windowed(values,20,a=>avg(a)+2*dev(a)),下轨:windowed(values,20,a=>avg(a)-2*dev(a))}
 if(name==='MACD'){
  const slow=ema(values,26),dif=ema(values,12).map((v,i)=>v==null?null:round(v-slow[i]!)),dea=ema(dif,9)
  return {DIF:dif,DEA:dea,MACD:dif.map((v,i)=>v==null?null:round(2*(v-dea[i]!)))}
 }
 if(name==='RSI'){
  const changes=values.map((v,i)=>{const prior=values[i-1];return valid(v)&&valid(prior)&&v>0&&prior>0?v-prior:null})
  return {RSI14:windowed(changes,14,a=>{const sum=avg(a.map(Math.abs));return sum?100*avg(a.map(x=>Math.max(x,0)))/sum:50})}
 }
 if(name==='ATR')return {ATR14:windowed(rows.map((r,i)=>{const prior=values[i-1];return valid(r.high)&&valid(r.low)&&valid(prior)?Math.max(r.high-r.low,Math.abs(r.high-prior),Math.abs(r.low-prior)):null}),14,avg)}
 if(name==='KDJ'){
  let k=50,d=50
  const data=rows.map((r,i)=>{
   const group=rows.slice(Math.max(0,i-8),i+1)
   if(group.length<9||!group.every(v=>valid(v.high)&&valid(v.low)&&valid(v.close))){k=d=50;return [null,null,null]}
   const hi=Math.max(...group.map(v=>v.high)),lo=Math.min(...group.map(v=>v.low))
   k=(2*k+(hi===lo?50:(r.close-lo)/(hi-lo)*100))/3;d=(2*d+k)/3
   return [round(k),round(d),round(3*k-2*d)]
  })
  return Object.fromEntries(['K','D','J'].map((k,i)=>[k,data.map(a=>a[i])]))
 }
 if(name==='volatility')return {'20期波动率 %':windowed(returns,20,a=>dev(a)*100)}
 return {}
}
export function performance(rows:Bar[],metric:string){
 let peak=0,base=0
 const raw=rows.map(r=>r.close as N)
 if(metric==='volume')return rows.map(r=>r.volume)
 if(metric==='price')return raw
 if(metric==='volatility')return indicator(rows,'volatility')['20期波动率 %']
 return raw.map(v=>{
  if(!valid(v)||v<=0)return null
  if(!base)base=v
  peak=Math.max(peak,v)
  return metric==='norm'?round(100*v/base):round(100*(v/(metric==='drawdown'?peak:base)-1))
 })
}
export function correlation(group:Bar[][]){
 const maps=group.map(rows=>new Map(rows.map(r=>[r.date,r.close])))
 const dates=group[0].map(r=>r.date).filter(d=>maps.every(m=>m.get(d)>0))
 const ret=maps.map(m=>dates.slice(1).map((day,i)=>m.get(day)/m.get(dates[i])-1))
 return ret.map((a,i)=>Object.fromEntries([['symbol',group[i][0].symbol],...ret.map((b,j)=>{
  const ma=avg(a),mb=avg(b),den=dev(a)*dev(b)
  return [group[j][0].symbol,a.length>1&&den?round(avg(a.map((v,l)=>(v-ma)*(b[l]-mb)))/den):null]
 })]))
}
