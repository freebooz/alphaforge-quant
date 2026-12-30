import {computed, inject, onBeforeUnmount, provide, ref, shallowRef, watch, type InjectionKey, type Ref} from 'vue'
import {attention, type Center, type Runtime} from './runtime'
import type {Ops} from './research'

export const units:Record<string,string[]> = {
  data:['data'],model:['factor','training'],chart:['strategy','backtest','profit'],
  wallet:['simulation'],panel:['evolution']
}
type Entry={key:string;at:string;state:string;name:string;note:string}
export type Snapshot=Runtime & {
  validation_revision?:Record<string,string|null>;kpi_revisions?:Record<string,string>;activity:Entry[]; collection:Record<string,number>;scheduler:string|null;trend_bucket:number|null
  resources:Runtime['resources'] & Ops & {time:number|null;cpu_utilization:number|null}
}
type Status='连接中'|'已连接'|'重连中'|'已挂起'
type Activity={snapshot:Ref<Snapshot|undefined>;status:Ref<Status>;connect:()=>void}
const key:InjectionKey<Activity>=Symbol('workspace activity')
export function useActivity(){return inject(key)!}

// One authenticated subscription across the portal, all routes and control panel.
// Timers only supervise the transport. A healthy stream never triggers a timer fetch.
export function provideActivity(role:Ref<string|undefined>, token:()=>string, expire:()=>void){
  const snapshot=shallowRef<Snapshot>(),status=ref<Status>('连接中')
  let current:AbortController|undefined, retry=0, failures=0
  function stop(){
    clearTimeout(retry)
    current?.abort()
    current=undefined
  }
  async function connect(){
    stop()
    if(!role.value||document.hidden){status.value='已挂起';return}
    status.value=snapshot.value||failures?'重连中':'连接中'
    const request=current=new AbortController()
    const bearer=token()
    const deadline=()=>window.setTimeout(()=>request.abort(),18000)
    let timeout=deadline()
    try{
      const res=await fetch('/api/v1/runtime/events',{cache:'no-store',signal:request.signal,
        headers:{Accept:'text/event-stream',...(bearer?{Authorization:'Bearer '+bearer}:{})}})
      if(current!==request)return
      if(res.status===401){expire();return}
      if(!res.ok||!res.body||!res.headers.get('content-type')?.includes('text/event-stream'))throw Error()
      const reader=res.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer=''
      while(current===request){
        const part=await reader.read()
        if(current!==request||part.done)break
        const packets=(buffer+part.value).replaceAll('\r\n','\n').split('\n\n')
        buffer=packets.pop()!
        for(const packet of packets){
          const lines=packet.split('\n')
          if(lines.includes('event: expired')){expire();return}
          if(lines.includes('event: unavailable'))throw Error()
          if(!lines.includes('event: runtime'))continue
          const data=JSON.parse(lines.find(line=>line.startsWith('data:'))!.slice(5)) as Snapshot
          if(!data.observed||!Array.isArray(data.centers)||!Array.isArray(data.activity)||!data.resources||!data.trading)throw Error()
          if(!snapshot.value||data.observed>=snapshot.value.observed)snapshot.value=data
          failures=0
          status.value='已连接'
          clearTimeout(timeout)
          timeout=deadline()
        }
      }
    }catch{/* Keep the last reading clearly marked stale until the next snapshot. */}
    finally{
      clearTimeout(timeout)
      request.abort()
      if(current===request){
        current=undefined
        status.value='重连中'
        retry=window.setTimeout(connect,Math.min(30000,1000*2**Math.min(5,failures++)))
      }
    }
  }
  watch(role,()=>{
    stop();snapshot.value=undefined;failures=0
    if(role.value)void connect()
  },{flush:'sync'})
  document.addEventListener('visibilitychange',connect)
  onBeforeUnmount(()=>{stop();document.removeEventListener('visibilitychange',connect)})
  const feed={snapshot,status,connect}
  provide(key,feed)
  return feed
}

export function members(s:Snapshot|undefined,icon:string){
  return s?.centers.filter(c=>!units[icon]||units[icon].includes(c.key))||[]
}
export function primary(rows:Center[]){
  return rows.find(attention)??rows.find(c=>c.running)??rows.find(c=>c.waiting)??
    rows.find(c=>!c.permitted)??rows.slice().sort((a,b)=>(b.stamp||'').localeCompare(a.stamp||''))[0]
}
export function summary(s:Snapshot,icon:string){
  const rows=members(s,icon)
  const running=rows.reduce((n,c)=>n+c.running,0),waiting=rows.reduce((n,c)=>n+c.waiting,0)
  if(icon==='wallet')return '账户 '+s.trading.accounts.length+' · 监控 '+running
  if(icon==='panel')return s.scheduler?'调度心跳 '+clock(s.scheduler):'任务 '+running+' · 排队 '+waiting
  if(icon==='data')return '运行 '+running+' · 待处理 '+waiting+' · 受限 '+(s.collection.locked||0)
  return '运行 '+running+' · 排队 '+waiting
}
export const clock=(value:string|number)=>new Date(value).toLocaleTimeString('zh-CN',{hour12:false})

// Domain invalidation excludes resource samples and timestamps from unrelated queues.
export function changes(...keys:string[]){
  const {snapshot,status}=useActivity()
  return computed(()=>{
    const s=snapshot.value
    if(!s||status.value!=='已连接')return ''
    if(s.kpi_revisions)return keys.map(k=>s.kpi_revisions![k]||'').join('|')
    return JSON.stringify([s.version,s.centers.filter(c=>keys.includes(c.key)),
      s.activity.filter(e=>keys.includes(e.key)),keys.includes('data')&&[s.collection,s.trend_bucket],
      keys.includes('simulation')&&s.trading,keys.includes('evolution')&&s.scheduler])
  })
}

export type Topic='data'|'training'|'factor'|'strategy'|'profit'|'backtest'|'simulation'|'evolution'
  |'ai'|'model_quality'|'model_summary'|'model_readiness'

// Subscribers own their initial load. Vue disposes the subscription with the view.
// A burst while a refresh is running requires just one trailing refresh.
export function onKpi(topics:Topic[], read:()=>unknown){
  let pending=false,reading=false,disposed=false
  const revision=changes(...topics)
  const consume=async()=>{
    if(disposed||!revision.value||document.hidden)return
    if(reading){pending=true;return}
    reading=true
    try{await read()}
    finally{
      reading=false
      if(pending){pending=false;void consume()}
    }
  }
  const unsubscribe=watch(revision,consume,{flush:'post'})
  onBeforeUnmount(()=>{disposed=true;unsubscribe()})
}
