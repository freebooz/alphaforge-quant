export type Equity = {
  code: string; name: string; exchange: string; kind: string
  first: string; last: string; rows: number; full: number; gaps: number
  delisted: boolean; listed: string | null; conflict: boolean
}
export type EquityList = {
  items: Equity[]; total: number
  summary: null | {
    snapshot: string; instruments: number; first: string; last: string
    rows: number; full: number; gaps: number
  }
}
export type EquitySelection = { item: Equity; snapshot: string }
export const count = (n: number) => n.toLocaleString("zh-CN")
export const venue = (code: string) => !code || code === "UNKNOWN" ? "市场待核实" : code
export const securityName = (s: Equity) => !s.name || s.name === s.code ? "名称待核实" : s.name
