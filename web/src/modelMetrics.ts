import { onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue"
import { changes } from "./workspaceActivity"
import type { Api } from "./research"

export type Cohort = {run_id:string;version:number;start:string;end:string;days:number;total:number;today:number;samples:number;mature_days:number}
export type Efficiency = {
  reviews:Record<string,{passed:number;blocked:number;last_pass?:string}>
  windows:{days:number;done:number;failed:number;automatic:number}[]
  warnings:string[];mean_seconds:number|null;states:Record<string,number>;monitored_run?:string;drift_limit:number;window_days:number
}
export type Epoch = {
  at:string;step:number;fold:string;network:string;device:string;epoch:number;epochs:number;training:number;validation:number
  best:number;best_loss:number;resumed:number;checkpoint:boolean;wait:number;lr:number;seconds:number;samples_per_second:number
  remaining:number;memory_mb:number|null;gpu_mb:number|null
}
export type Live = {
  task?:{id:string;note:string;expired:boolean;started:string;updated:string;retries:number;training:boolean;epochs:Epoch[]}
  counts:Record<string,number>;enabled:boolean;allowed:boolean;configured:boolean;note:string;triggers:string[]
  fresh:number;every?:number;day?:string;alerts:string[];age:number|null;as_of:string
  device:{train_device?:string;training_concurrency:number;memory_mb:number|null;max_memory_mb:number;cpu_cores:number|null;cpu_limit:number;
    collector?:string|null;gpu_available:boolean|null;gpu_name?:string|null;gpu_total_mb?:number|null;gpu_free_mb?:number|null;gpu_utilization?:number|null}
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
    let buffer=""
    try{
      while(!signal.aborted){
        const part=await reader.read()
        if(part.done||signal.aborted)break
        buffer+=part.value
        const messages=buffer.replaceAll("\r\n","\n").split("\n\n")
        buffer=messages.pop()||""
        for(const message of messages){
          const data=message.split("\n").find(line=>line.startsWith("data:"))
          if(!data)continue
          value.value=JSON.parse(data.slice(5)) as T
          error.value=""; failures=0
          onEvent()
        }
      }
    }finally{reader.cancel().catch(()=>{})}
  }
  async function refresh(){
    if(stopped||document.hidden)return
    if(request){queued=true;return}
    queued=false
    window.clearTimeout(timer)
    request=new AbortController()
    let timeout=window.setTimeout(()=>request?.abort(),20000)
    const url=stream?.(value.value)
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
        if(stream?.(value.value))timer=window.setTimeout(refresh,url?Math.min(30000,1000*2**Math.min(failures,5)):0)
        else if(queued)void refresh()
      }
    }
  }
  function visibility(){if(document.hidden){window.clearTimeout(timer);request?.abort()}else refresh()}
  watch(changes("training","factor","data"),next=>{if(next)void refresh()})
  onMounted(()=>{refresh();document.addEventListener("visibilitychange",visibility)})
  onBeforeUnmount(()=>{stopped=true;window.clearTimeout(timer);request?.abort();document.removeEventListener("visibilitychange",visibility)})
  return {value,error,refresh}
}
