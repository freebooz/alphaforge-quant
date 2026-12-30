import {computed,inject,provide,onBeforeUnmount,shallowRef,type InjectionKey} from 'vue'
import type {KPI} from './simulation-feed'

export type Topic='snapshot'|'account'|'clock'|'market'|'execution'|'holdings'|'forecast'|'risk'|'curve'|'health'|'statistics'|'broker'
export type Frame=KPI & {frame:number;full:boolean;topics:Topic[];base_seq:number|null;base_revision:number|null}
type Listener=(item:KPI,topics:ReadonlySet<Topic>)=>void
const key:InjectionKey<ReturnType<typeof createBus>>=Symbol('Simulation account stream')

export function mergeFrame(last:Frame|undefined,change:Partial<Frame>,uid:string){
 if(change.account!==uid||!Number.isInteger(change.frame)||!Number.isInteger(change.revision)||!Number.isInteger(change.seq)||!Array.isArray(change.topics))
  throw Error('消息格式或账户不匹配')
 if(change.full){
  if(last||change.frame!==0||!change.metrics||!change.limits||!change.positions||!change.attribution)throw Error('首次快照缺失')
  return change as Frame
 }
 if(!last)throw Error('等待完整快照')
 if(change.frame===last.frame&&change.seq===last.seq&&change.revision===last.revision)return last
 if(change.frame!==last.frame+1||change.base_revision!==last.revision||change.base_seq!==last.seq||Number(change.seq)<last.seq||Number(change.revision)<last.revision)
   throw Error('消息不连续，重新同步')
 return {...last,...change}
}

function createBus(){
 const snapshot=shallowRef<KPI>()
 const subscribers=new Map<Listener,Set<Topic>>()
 const bus={
  live:computed(()=>snapshot.value),
  clear(){snapshot.value=undefined},
  on(keys:Topic[],fn:Listener){
   subscribers.set(fn,new Set(keys))
   onBeforeUnmount(()=>subscribers.delete(fn))
  },
  publish(item:KPI,topics:Topic[]){
   const previous=snapshot.value
   if(previous&&(item.account!==previous.account||item.revision<previous.revision||item.seq<previous.seq))
    throw Error('账户变更或版本倒退，等待重新同步')
   // Every view reads this same negotiated version, including fallback snapshots.
   snapshot.value=item
   const seen=new Set(topics)
   for(const [fn,keys] of subscribers)if(topics.some(t=>keys.has(t)))fn(item,seen)
  }
 }
 return bus
}
export function provideBus(){
 const bus=createBus()
 provide(key,bus)
 return bus
}
export function useSimulationBus(){
 const bus=inject(key)
 if(!bus)throw Error('未连接模拟账户消息总线')
 return bus
}
