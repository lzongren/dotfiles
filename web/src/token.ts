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

export function onFreshToken(fresh: () => void): () => void {
  if (typeof BroadcastChannel !== 'function') return () => undefined
  const channel = new BroadcastChannel(CHANNEL)
  channel.onmessage = (event: MessageEvent) => {
    if (typeof event.data !== 'string' || event.data === '' || event.data.length > 256 || event.data === getToken()) return
    adopt(event.data)
    fresh()
  }
  return () => channel.close()
}
