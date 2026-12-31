import { inject, type InjectionKey, type Ref } from 'vue'

export type Coverage={market:string;feeds:{symbol:string;checked:string;note:string}[];symbols:number;bars:number;first_day:string|null;last_day:string|null;examples:string[];partitions:number;archives:number;evaluations:number}
export const coverageKey:InjectionKey<Ref<Coverage|undefined>>=Symbol('marketCoverage')
const profiles = {
  CN:{code:'CN',exchanges:['XSHG','XSHE'],label:'A股',currency:'CNY',zone:'Asia/Shanghai',time:'北京',symbol:'600000',benchmark:'510300',prefix:'¥'},
  HK:{code:'HK',exchanges:['XHKG'],label:'港股',currency:'HKD',zone:'Asia/Hong_Kong',time:'香港',symbol:'00700',benchmark:'02800',prefix:'HK$'},
  US:{code:'US',exchanges:['XNYS'],label:'美股',currency:'USD',zone:'America/New_York',time:'美东',symbol:'AAPL',benchmark:'SPY',prefix:'$'}
}
export function useMarket(){
  const key=inject<Ref<string>>('selectedMarket')?.value
  return profiles[key as keyof typeof profiles] || profiles.US
}
