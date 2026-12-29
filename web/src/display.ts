import { computed, inject, provide, type InjectionKey, type Ref } from "vue"
import type { Job } from "./research"

const clock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
})

// Stable across browsers. Database keys and request values never use display numbers.
export function timeNo(id?: string | null, stamp?: string | number | null) {
  if (!id) return "—"
  const date = new Date(stamp ?? NaN)
  if (!Number.isFinite(date.valueOf())) return id.slice(0, 8)
  const p = Object.fromEntries(clock.formatToParts(date).map(v => [v.type, v.value]))
  return p.year + p.month + p.day + "-" + p.hour + p.minute + p.second + "-" +
    String(date.getUTCMilliseconds()).padStart(3, "0")
}

type NumberOf = (id?: string | null, stamp?: string | number | null) => string
const numbers: InjectionKey<NumberOf> = Symbol("experiment numbers")
export function provideNumbers(jobs: Ref<Job[]>) {
  const index = computed(() => {
    const result = new Map<string, string>()
    const seen = new Map<string, number>()
    for (const j of jobs.value) {
      const key = timeNo(j.id, j.created_at)
      seen.set(key, (seen.get(key) || 0) + 1)
    }
    for (const j of jobs.value) {
      const key = timeNo(j.id, j.created_at)
      const label = seen.get(key)! > 1 ? key + "-" + j.id.slice(0, 4) : key
      result.set(j.id, label)
      if (j.run_id) result.set(j.run_id, label)
    }
    return result
  })
  const label: NumberOf = (id,stamp) => id ? index.value.get(id) ?? timeNo(id,stamp) : "—"
  provide(numbers, label)
  return label
}

export const useNumber = () => inject(numbers, timeNo)

const terms: Record<string, [string, string]> = {
  gru:["GRU","门控循环单元"], lstm:["LSTM","长短期记忆网络"], rnn:["RNN","循环神经网络"],
  cnn:["CNN","因果卷积神经网络"], mlp:["MLP","多层感知机"], tcn:["TCN","时序卷积网络"],
  attention_lstm:["Attention LSTM","注意力长短期记忆网络"],
  cnn_lstm:["CNN + LSTM","卷积与长短期记忆网络"],
  transformer:["Transformer","自注意力网络"], patch:["Patch Transformer","分块自注意力网络"],
  linear:["Linear","线性模型"], lightgbm:["LightGBM","轻量梯度提升树"],
  ridge:["Ridge","岭回归"], lasso:["Lasso","套索回归"], elastic_net:["Elastic Net","弹性网络回归"],
  ols:["OLS","普通最小二乘回归"], rolling:["Rolling","滚动基准"], sequence:["Sequence","时序网络"],
  ensemble:["Ensemble","融合模型"], incremental:["Incremental","增量候选"],
  calibration:["calibration","概率校准"], direction:["direction","方向判断"],
  economics:["economics","经济收益"], error:["error","预测误差"], risk:["risk","风险控制"],
  "rust + python":["Rust + Python","计算引擎与训练程序"],
  cpu:["CPU","中央处理器"], cuda:["CUDA","显卡并行计算"], auto:["Auto","自动择优"],
  earnings:["EARNINGS","财报"], news:["NEWS","新闻"], macro:["MACRO","宏观经济"],
  regulatory:["REGULATORY","监管"], corporate:["CORPORATE","公司行动"], other:["OTHER","其他"],
  positive:["POSITIVE","正面"], negative:["NEGATIVE","负面"], neutral:["NEUTRAL","中性"],
  unknown:["UNKNOWN","未知"], completed:["COMPLETED","已完成"], failed:["FAILED","失败"],
  reserved:["RESERVED","已预留"], insufficient:["INSUFFICIENT","证据不足"],
  incomplete:["INCOMPLETE","未完成"], refused:["REFUSED","已拒绝"],
  "daily-path-v5":["daily-path-v5","八周期日线"], "daily-path-v4":["daily-path-v4","六周期日线"]
}
export function term(key?: string | null) {
  if (!key) return "—"
  const fold = /^fold-(\d+)$/.exec(key)
  if (fold) return key + "（第 " + fold[1] + " 折）"
  const pair = terms[key.toLowerCase()]
  return Array.isArray(pair) ? pair[0] + "（" + pair[1] + "）" : key
}

export function decisionText(text: string) {
  return text.replace(/\bfold-\d+\b(?!（)/g, key => term(key))
}

const factors: Record<string, string> = {
  dollar_volume:"成交额", volume_ratio:"量比", avg_amount:"平均成交额", illiquidity:"非流动性",
  slope:"趋势斜率", momentum_skip:"跳期动量", downside:"下行波动", rsi14:"14 日相对强弱指数",
  atr14:"14 日平均真实波幅", channel:"通道位置", drawdown:"回撤", market_return:"市场收益",
  market_vol:"市场波动", breadth:"市场广度", gap_reversal:"跳空反转", acceleration:"动量加速度",
  macd_relative:"相对指数平滑异同移动平均线", turnover_change:"成交额变化", worst_drawdown:"最大回撤",
  prior_week:"上周收益", prior_month:"上月收益", beta_60:"60 日市场贝塔", relative_20:"20 日相对收益",
  universe_return_5:"5 日收益排名", universe_vol_20:"20 日波动排名", universe_dollar_volume:"成交额排名"
}
const periods: Record<string,string> = {return:"收益",ma:"均线偏离",vol:"波动率"}
export function factorName(key?: string | null) {
  if (!key) return "—"
  const m = /^(return|ma|vol)_(\d+)$/.exec(key)
  const zh = m ? m[2] + " 日" + periods[m[1]] : factors[key]
  return typeof zh === "string" ? key + "（" + zh + "）" : key
}
