const KEY = 'devbox-web-token'
const CHANNEL = 'devbox-web-token'

let memoryToken: string | null = null

function adopt(token: string): void {
  memoryToken = token
  sessionStorage.setItem(KEY, token)
}

export function initToken(): void {
  const match = /^#t=(.+)$/.exec(window.location.hash)
  if (match) {
    adopt(match[1])
    history.replaceState(null, '', window.location.pathname + window.location.search)
    if (typeof BroadcastChannel === 'function') {
      const channel = new BroadcastChannel(CHANNEL)
      channel.postMessage(match[1])
      channel.close()
    }
  }
}

export function getToken(): string | null {
  return memoryToken ?? sessionStorage.getItem(KEY)
}

async function accepted(token: string): Promise<boolean> {
  try {
    const res = await fetch('/api/health', { headers: { Authorization: `Bearer ${token}` }, cache: 'no-store' })
    return res.ok
  } catch {
    return false
  }
}

export function onFreshToken(fresh: () => void): () => void {
  if (typeof BroadcastChannel !== 'function') return () => undefined
  const channel = new BroadcastChannel(CHANNEL)
  channel.onmessage = (event: MessageEvent) => {
    const candidate: unknown = event.data
    if (typeof candidate !== 'string' || candidate === '' || candidate.length > 256 || candidate === getToken()) return
    void accepted(candidate).then((ok) => {
      if (!ok || candidate === getToken()) return
      adopt(candidate)
      fresh()
    })
  }
  return () => channel.close()
}
