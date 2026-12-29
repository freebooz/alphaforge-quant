import { onBeforeUnmount, onMounted, shallowRef, ref, watch, type Ref } from 'vue'
import type { Api } from './research'

export type Decision = {
  id:string;at:number;seq:number;symbol:string;probability:number|null;expected:number|null
  delta:number;approved:boolean;reason:string;regime?:string;status?:string
}
export type Position = {
  qty:number;mark:number;floor:number;take:number;basis:number;locked:number;opened:number;entry:string
  high:number;low:number;marked:number
}
export type KPI = {
  account:string;revision:number;seq:number;asof:number;asof_day:string;day:string;mode:string;status:string;runtime:string
  level:string;permission:string;reason:string;system:string;simulation:boolean;stop:{frozen:boolean;reason:string}
  market:string;latest:number|null;stale:string[];ttl:number;watched:number;covered:number;unknown:number
  metrics:Record<string,number>;today_rate:number;max_dd:number;cash:number;credit:number;realized:number
  daily_use:number;frozen:number;position_count:number;position_limit:number;largest:number;top5:number
  daily_limit:number;single_limit:number;drawdown_limit:number
  last_review:string;model:string;version:number;strategy:string;last_decision:string
  costs:Record<string,number>;checks:Record<string,number>;latencies:number[];decision_us:number[]
  weights:Record<string,number>;sectors:Record<string,number>;active:number;partial:number
  closed:number;wins:number;win_rate:number|null;payoff:number|null;profit_factor:number|null;expectation:number|null
  comparison:{start:string;end:string;excess:number}|null
  checked?:number;started_at?:number;risk_event?:{at:number;reason:string;symbol:string}
  limits:{label:string;value:number;limit:number;percent:boolean;use:number|null}[]
  execution:{counts:Record<string,number>;fill_rate:number|null;qty_rate:number|null;cost_rate:number|null
    finished:number;weighted_slip_bp:number|null;waiting_ms:number[];average_wait:number|null;by_symbol:Record<string,number>}
  recent:Decision[];funnel:Record<string,number>;latest_mark?:{at:number}
  positions:Record<string,Position>;orders:Record<string,Record<string,any>>;quotes:Record<string,Record<string,any>>
}

export type Period = {
  account:string;revision:number;day:string;seq:number;uptime:number;streams:Record<string,{connected:boolean;errors:number}>
  benchmark:boolean;curve:{day:string;nav:number;profit:number;gain:number;drawdown:number;benchmark:number|null;excess:number|null}[]
  events:{kind:string;at:number;seq:number;symbol:string;reason:string;order:string;quantity?:number}[]
  quality:Record<string,Record<string,number|null>>;performance:Record<string,number>
  queues:Record<string,number>;portfolio:{samples:number;correlated:[string,string,number][];gap10:number;volatility:number|null}
  provider?:{calls:number;cost:number;held:number;limit:number}
}

export function useFeed(api:Api, uid:Ref<string>) {
  const live=shallowRef<KPI>()
  const channel=ref('连接中')
  const stale=ref(true)
  let controller:AbortController|undefined, retry=0, timeout=0, generation=0
  function stop(){
    generation++
    controller?.abort()
    window.clearTimeout(retry)
    window.clearTimeout(timeout)
    stale.value=true
  }
  function connect(){
    stop()
    const id=uid.value, epoch=generation
    if(!id||document.hidden)return
    const url='simulation/accounts/'+encodeURIComponent(id)+'/kpi'
    const loop=async()=>{
      if(generation!==epoch)return
      const ac=new AbortController()
      controller=ac
      function watchdog(){
        clearTimeout(timeout)
        timeout=window.setTimeout(()=>{ac.abort();stale.value=true},8000)
      }
      function update(v:KPI){
        if(epoch!==generation||v.account!==id)return
        if(live.value&&v.revision<live.value.revision)throw Error('版本倒退')
        live.value=v
        stale.value=false
        watchdog()
      }
      let delay=200
      try{
        watchdog()
        const stream=await api<Response>(url+'/stream',{signal:ac.signal,headers:{Accept:'text/event-stream'}})
        if(generation!==epoch)return
        if(!stream.body)throw Error('无法读取实时数据')
        const reader=stream.body.getReader()
        const decoder=new TextDecoder()
        let buffer='',last:KPI|undefined
        while(epoch===generation){
          const {done,value}=await reader.read()
          if(done)break
          buffer+=decoder.decode(value,{stream:true})
          const messages=buffer.split('\n\n')
          buffer=messages.pop()!
          for(const message of messages){
            if(!message.startsWith('data: '))throw Error('行情通道中断')
            const change=JSON.parse(message.slice(6))
            if(!last&&!change.full)throw Error('首帧不完整')
            last=change.full?change:{...last,...change}
            if(!last||last.account!==id)throw Error('账户不匹配')
            if(generation!==epoch)return
            update(last)
            channel.value='实时推送'
          }
        }
        if(!last)throw Error('未收到快照')
      }catch{
        ac.abort()
        if(epoch!==generation)return
        stale.value=true
        channel.value='重新连接'
        delay=3000
        const fallback=new AbortController()
        controller=fallback
        clearTimeout(timeout)
        timeout=window.setTimeout(()=>fallback.abort(),6000)
        try{
          const v=await api<KPI>(url,{signal:fallback.signal})
          if(epoch!==generation)return
          update(v)
          channel.value='轮询备用'
        }catch{if(epoch===generation)channel.value='连接中断'}
      }finally{
        if(epoch===generation)retry=window.setTimeout(loop,delay)
      }
    }
    void loop()
  }
  watch(uid,()=>{live.value=undefined;channel.value='连接中';connect()},{flush:'sync'})
  onMounted(()=>{document.addEventListener('visibilitychange',connect);if(uid.value)connect()})
  onBeforeUnmount(()=>{stop();document.removeEventListener('visibilitychange',connect)})
  return {live,channel,stale,connect}
}
