import { onBeforeUnmount, onMounted, ref, shallowRef } from "vue"
import { onKpi } from "./workspaceActivity"
import type { Api, Ops } from "./research"

export type Cohort = {run_id:string;version:number;start:string;end:string;days:number;total:number;today:number;samples:number;mature_days:number}
export type Efficiency = {
  registered:number;passed:number
  reviews:Record<string,{passed:number;blocked:number;last_pass?:string}>
  windows:{days:number;done:number;failed:number;automatic:number}[]
  warnings:string[];mean_seconds:number|null;states:Record<string,number>;monitored_run?:string;drift_limit:number;window_days:number
}
export type Epoch = {
  at:string;step:number;fold:string;network:string;device:string;epoch:number;epochs:number;training:number;validation:number
  best:number;best_loss:number;resumed:number;checkpoint:boolean;wait:number;lr:number;seconds:number;samples_per_second:number
  remaining:number;memory_mb:number|null;gpu_mb:number|null
  train_samples?:number;validation_samples?:number;patience?:number
}
type Pace = {seconds:number;window:number;samples_per_second:number|null;remaining:number;early_stop:boolean}
export type Backlog = {
  next_day:string;deadline:string;through:string|null;pending:number;missing_days:number;received_days:number
  first_missing:string|null;state:string;missing:boolean;repair_blockers:string[]
  free_daily?:{source:string;note:string;start?:string;through?:string;expected?:number;rows?:number;checked_at?:string;next_check?:string}|null
  gpu_research?:{note:string;job?:string;state:string;through?:string}
}
export type Live = {
  backlog?:Backlog|null
  task?:{id:string;note:string;expired:boolean;started:string|null;updated:string;retries:number;training:boolean;epochs:Epoch[];pace:Pace|null}|null
  running:number;queued_since:string|null;recent:{done:number;failed:number}
  last_result:{id:string;state:'done'|'failed';at:string}|null
  counts:Record<string,number>;enabled:boolean;allowed:boolean;configured:boolean;note:string;triggers:string[]
  missing?:boolean;next_day?:string;fresh:number;every?:number;day?:string;alerts:string[];age:number|null;as_of:string
  device:Ops & {time:number|null;free_bytes:number|null}
}

export function duration(seconds?:number|null){
  if(seconds==null||!Number.isFinite(seconds))return "—"
  const n=Math.max(0,Math.round(seconds))
  return (n>=3600?Math.floor(n/3600)+"时":"")+(n>=60?Math.floor(n/60)%60+"分":"")+n%60+"秒"
}

// A single in-flight request per feed. Keep the last valid observation on outages.
export function useModelFeed<T>(api:Api,path:string,stream?:(v?:T)=>string|undefined){
  const value=shallowRef<T>(),error=ref("")
  let timer=0, failures=0, stopped=false, request:AbortController|undefined, queued=false
  async function subscribe(url:string,signal:AbortSignal,onEvent:()=>void){
    const response=await api<Response>(url,{signal,headers:{Accept:"text/event-stream"}})
    if(!response.body||!response.headers.get("content-type")?.includes("text/event-stream"))throw Error("训练推送暂不可用")
    const reader=response.body.pipeThrough(new TextDecoderStream()).getReader()
    let buffer="", received=false
    try{
      while(!signal.aborted){
        const part=await reader.read()
        if(part.done||signal.aborted)break
        const messages=(buffer+part.value).replaceAll("\r\n","\n").split("\n\n")
        buffer=messages.pop()||""
        for(const message of messages){
          const data=message.split("\n").find(line=>line.startsWith("data:"))
          if(!data)continue
          value.value=JSON.parse(data.slice(5)) as T
          received=true
          error.value=""; failures=0
          onEvent()
        }
      }
      if(!received || signal.aborted)throw Error("训练推送中断")
    }finally{reader.cancel().catch(()=>{})}
  }
  async function refresh(){
    if(stopped||document.hidden)return
    if(request){queued=true;return}
    queued=false
    window.clearTimeout(timer)
    request=new AbortController()
    let timeout=window.setTimeout(()=>request?.abort(),20000)
    // Recover from a broken stream with an authenticated snapshot first.
    const url=failures ? undefined : stream?.(value.value)
    try{
      if(url)await subscribe(url,request.signal,()=>{
        window.clearTimeout(timeout)
        timeout=window.setTimeout(()=>request?.abort(),12000)
      })
      else {
        const next=await api<T>(path,{signal:request.signal})
        if(request.signal.aborted)return
        value.value=next
      }
      error.value=""; failures=0
    }catch(e){
      if(document.hidden||stopped)return
      error.value=(value.value?"上次数据已过期 · ":"")+(url?"训练推送中断，正在重连":e instanceof Error?e.message:"状态暂不可用")
      failures++
    }finally{
      request=undefined
      window.clearTimeout(timeout)
      if(!stopped&&!document.hidden){
        if(failures)timer=window.setTimeout(refresh,Math.min(30000,1000*2**Math.min(failures,5)))
        else if(stream?.(value.value))timer=window.setTimeout(refresh,url?1000:0)
        else if(queued)void refresh()
      }
    }
  }
  function visibility(){if(document.hidden){window.clearTimeout(timer);request?.abort()}else refresh()}
  onKpi(stream?["training"]:["model_summary"],()=>{
    if(!failures && !(request && stream?.(value.value)))return refresh()
  })
  onMounted(()=>{refresh();document.addEventListener("visibilitychange",visibility)})
  onBeforeUnmount(()=>{stopped=true;window.clearTimeout(timer);request?.abort();document.removeEventListener("visibilitychange",visibility)})
  return {value,error,refresh}
}
