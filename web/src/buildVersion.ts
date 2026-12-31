// An open tab keeps its import URLs even after the server replaces the build.
// Only compare entry URLs. A failed probe is not evidence of a new version.
let checking: Promise<boolean> | undefined
export function hasNewBuild(): Promise<boolean> {
  if (checking) return checking
  const selector = 'script[type="module"][src^="/assets/index-"]'
  const current = document.querySelector(selector)?.getAttribute('src')
  if (!current) return Promise.resolve(false)
  checking = fetch('/', { cache: 'no-store', signal: AbortSignal.timeout(5000) })
    .then(async response => {
      if (!response.ok) return false
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html')
      const next = doc.querySelector(selector)?.getAttribute('src')
      return !!next && next !== current
    })
    .catch(() => false)
    .finally(() => { checking = undefined })
  return checking
}
