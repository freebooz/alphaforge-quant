import { groups, pages, type Page } from "./research"

// Each group's first route opens its landing page. Keep names and ordering in research.ts.
export const overview = groups[0]
export const centers = groups.slice(1)
export const centerPages = new Set<Page>(centers.map(group => group.items[0][0]))
export const shortcuts = [overview.items[0], pages.find(([id]) => id === "runtime")!] as const

const icons: Partial<Record<Page,string>> = {
  "data-center":"data",browser:"layers",market:"trend", sources:"drive", prices:"calendar", quality:"check", snapshots:"box",
  factors:"flask", samples:"layers", jobs:"cpu", models:"box", forecast:"trend",
  strategy:"target", portfolio:"layers", backtest:"chart", profit:"bars", shadow:"clock", admission:"check",
  account:"layers", plan:"calendar", signals:"signal", journal:"file", risk:"shield",
  runtime:"bolt", resources:"cpu", audit:"file", settings:"settings"
}
export function pageIcon(id: Page) {
  return icons[id] ?? groups.find(group => group.items[0][0] === id)?.icon ?? "grid"
}

// The original portal passed local section names as query parameters. Hashes use the remote IDs.
const aliases: Partial<Record<string, Page>> = {
  overview:"data-center", research:"factors", datasets:"model-center", workbench:"strategy",
  validation:"validation-center", paper:"trading-center", attribution:"account",
  dashboard:"overview", platform:"system-center", stock:"market", universes:"market",
  strategies:"strategy", portfolios:"portfolio", rebalance:"plan", training:"jobs",
  predictions:"forecast", evaluation:"models", observation:"shadow", oos:"backtest",
  robustness:"validation-center", assessment:"admission", policies:"risk", preflight:"risk",
  intervention:"risk", versions:"snapshots"
}
export function legacyPage(value: string) {
  return Object.hasOwn(aliases,value) ? aliases[value] : pages.find(([id])=>id===value)?.[0]
}
