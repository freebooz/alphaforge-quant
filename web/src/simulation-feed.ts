import { onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import {mergeFrame,provideBus,type Frame,type Topic} from './simulation-bus'
import type { Api } from './research'

export type Decision = {
  id:string;at:number;seq:number;symbol:string;probability:number|null;expected:number|null
  model?:string;version?:number;horizon?:number;price?:number;cost?:number;held?:number;target?:number;fill?:number;order?:string;issued?:string;expires?:string
  delta:number;approved:boolean;reason:string;regime?:string;status?:string
}
export type Position = {
  qty:number;mark:number;floor:number;take:number;basis:number;locked:number;opened:number;entry:string
  high:number;low:number;marked:number
}
export type KPI = {
  account:string;revision:number;seq:number;asof:number;asof_day:string;day:string;mode:string;status:string;runtime:string
  level:string;permission:string;reason:string;system:string;simulation:boolean;stop:{frozen:boolean;reason:string}
  market:string;latest:number|null;stale:string[];ttl:number;watched:number;covered:number;prediction_coverage:number|null;unknown:number
  remaining_daily:number;daily_amount:number;drawdown_room:number;initial:number;net_deposits:number;covered_positions:number;streak:number
  blocked:string;gap10:number;outcome_seq:number;stop_loss:number;pending_loss:number;pending_buy:number;decision_at:number;last_inference_us:number
  attribution:{rows:{symbol:string;sector:string;realized:number;unrealized:number;dividends:number;change:number;total:number;today:number}[];
   total:number;today:number;change:number;dividends:number;realized:number;unassigned:number;day_gap:number;rotated:boolean;sectors:Record<string,number>}
  reasons:Record<string,number>;signals:Record<string,Record<string,any>>
  metrics:Record<string,number>;today_rate:number;max_dd:number;cash:number;credit:number;realized:number
  daily_use:number;frozen:number;position_count:number;position_limit:number;largest:number;top5:number
  daily_limit:number;single_limit:number;drawdown_limit:number
  last_review:string;model:string;version:number;strategy:string;last_decision:string
  costs:Record<string,number>;checks:Record<string,number>;latencies:number[];decision_us:number[]
  weights:Record<string,number>;sectors:Record<string,number>;active:number;partial:number
  closed:number;wins:number;win_rate:number|null;payoff:number|null;profit_factor:number|null;expectation:number|null
  comparison:{start:string;end:string;excess:number}|null
  checked?:number;started_at?:number;risk_event?:{at:number;reason:string;symbol:string}
  limits:{code:string;remaining:number;minimum:boolean;level:string;triggered?:number;label:string;value:number;limit:number;percent:boolean;use:number|null}[]
  execution:{opening:number;partial_orders:number;partial_rate:number;cancel_rate:number;risk_rate:number;reject_rate:number;turnover:number;counts:Record<string,number>;fill_rate:number|null;qty_rate:number|null;cost_rate:number|null
    finished:number;weighted_slip_bp:number|null;waiting_ms:number[];average_wait:number|null;by_symbol:Record<string,number>}
  recent:Decision[];funnel:Record<string,number>;latest_mark?:{at:number}
  positions:Record<string,Position>;orders:Record<string,Record<string,any>>;quotes:Record<string,Record<string,any>>
}

type Quality=Record<string,number|null>
export type Health={
  account:string;revision:number;generated:number;uptime:number;streams:Record<string,{connected:boolean;errors:number}>
  tasks:{kind:string;status:string;owner:string;reason:string;due:number;updated_at:string;attempts:number}[]
  scheduler?:{heartbeat:string;reason:string;paused:number;next_wake:string};last_success?:string
  failures:Record<string,number>;queues:Record<string,number>
  provider?:{calls:number;cost:number;held:number;limit:number;failures:number;remaining:number|null}
}
export type Period = Health & {
  generated:number;asof?:string;baseline?:string;samples:number;prior:boolean;continuous:boolean;model:string;version:number
  trades:{samples:number;win_rate:number;payoff:number;profit_factor:number;expectation:number;streak:number;closed:number;flat:number;sharpe:number;excess:number;start:string;end:string;asof?:string}
  profiles:{model:string;version:number;strategy:string;strategy_version:string;horizon:number;drift:{psi:number|null;reason?:string;through?:string;count?:number};metrics:Quality;segments:Record<string,Quality>}[]
  invalid_outcomes:number;settled:number
  reference?:{start:string;end:string;sessions:number;reasons:string[];paper:Quality;market:Quality;historical?:{start:string;end:string;metrics:Quality};shadows:{name:string;metrics:Quality;differences:string[]}[]}
  day:string;seq:number
  benchmark:boolean;curve:{day:string;exposure:number|null;cost:number|null;nav:number;profit:number;gain:number;drawdown:number;benchmark:number|null;excess:number|null}[]
  events:{kind:string;day:string;at:number;seq:number;symbol:string;reason:string;order:string;quantity?:number}[]
  quality:Record<string,Record<string,number|null>>;performance:Record<string,number>
  queues:Record<string,number>;portfolio:{samples:number;correlated:[string,string,number][];gap10:number;volatility:number|null}
}

export function useFeed(api:Api, uid:Ref<string>) {
  const bus=provideBus()
  const live=bus.live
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
      function update(v:KPI,topics:Topic[]){
        if(epoch!==generation||v.account!==id)return
        bus.publish(v,topics)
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
        let buffer='',last:Frame|undefined
        while(epoch===generation){
          const {done,value}=await reader.read()
          if(done)break
          buffer+=decoder.decode(value,{stream:true})
          const messages=buffer.split('\n\n')
          buffer=messages.pop()!
          for(const message of messages){
            if(epoch!==generation)return
            if(message.startsWith('event: expired')){bus.clear();throw Error('登录已失效')}
            if(!message.startsWith('data: '))throw Error('信号中断')
            const next=mergeFrame(last,JSON.parse(message.slice(6)),id)
            if(last===next)continue
            last=next
            update(last,last.topics)
            channel.value='实时推送'
          }
        }
        if(!last)throw Error('未收到快照')
        if(epoch===generation&&last.frame!==299)throw Error('连接提前结束')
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
          if(v.account!==id||!v.metrics||!v.limits||!v.positions||!v.attribution||!Number.isInteger(v.revision)||!Number.isInteger(v.seq))throw Error('备用快照无效')
          update(v,['snapshot','health'])
          channel.value='轮询备用'
        }catch{if(epoch===generation)channel.value='连接中断'}
      }finally{
        if(epoch===generation)retry=window.setTimeout(loop,delay)
      }
    }
    void loop()
  }
  watch(uid,()=>{bus.clear();channel.value='连接中';connect()},{flush:'sync'})
  onMounted(()=>{document.addEventListener('visibilitychange',connect);if(uid.value)connect()})
  onBeforeUnmount(()=>{stop();document.removeEventListener('visibilitychange',connect)})
  return {live,channel,stale,connect,bus}
}
