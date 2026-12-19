import { beforeEach, describe, expect, it, vi } from 'vitest'

const tick = () => new Promise((resolve) => setTimeout(resolve, 20))

async function loadToken() {
  return await import('../../src/token')
}

const health = vi.fn(async (_url: string, init?: RequestInit) => {
  const auth = (init?.headers as Record<string, string> | undefined)?.Authorization
  return new Response('{}', { status: auth === 'Bearer dead00' ? 401 : 200 })
})

beforeEach(() => {
  vi.resetModules()
  sessionStorage.clear()
  history.replaceState(null, '', '/')
  health.mockClear()
  vi.stubGlobal('fetch', health)
})

describe('initToken', () => {
  it('moves the fragment token into sessionStorage and strips the hash', async () => {
    window.location.hash = '#t=deadbeef01'
    const { initToken, getToken } = await loadToken()
    initToken()
    expect(sessionStorage.getItem('devbox-web-token')).toBe('deadbeef01')
    expect(window.location.hash).toBe('')
    expect(window.location.href).not.toContain('#')
    expect(getToken()).toBe('deadbeef01')
  })

  it('keeps the token in memory after sessionStorage is cleared', async () => {
    window.location.hash = '#t=deadbeef01'
    const { initToken, getToken } = await loadToken()
    initToken()
    sessionStorage.clear()
    expect(getToken()).toBe('deadbeef01')
  })

  it('ignores an absent fragment', async () => {
    const { initToken, getToken } = await loadToken()
    initToken()
    expect(getToken()).toBeNull()
    expect(sessionStorage.getItem('devbox-web-token')).toBeNull()
  })

  it('ignores an empty fragment token', async () => {
    window.location.hash = '#t='
    const { initToken, getToken } = await loadToken()
    initToken()
    expect(getToken()).toBeNull()
  })
})

describe('getToken', () => {
  it('falls back to sessionStorage when nothing was parsed this load', async () => {
    sessionStorage.setItem('devbox-web-token', 'cafe42')
    const { getToken } = await loadToken()
    expect(getToken()).toBe('cafe42')
  })
})

describe('a fresh link in another tab', () => {
  it('is announced to the other tabs when a tab opens with one', async () => {
    const heard: unknown[] = []
    const listener = new BroadcastChannel('devbox-web-token')
    listener.onmessage = (event: MessageEvent) => heard.push(event.data)
    window.location.hash = '#t=feed01'
    const { initToken } = await loadToken()
    initToken()
    await tick()
    listener.close()
    expect(heard).toEqual(['feed01'])
  })

  it('is taken up by a tab that listens, which then checks again', async () => {
    sessionStorage.setItem('devbox-web-token', 'stale')
    const { getToken, onFreshToken } = await loadToken()
    const fresh = vi.fn()
    const stop = onFreshToken(fresh)
    const sender = new BroadcastChannel('devbox-web-token')
    sender.postMessage('beef02')
    sender.postMessage('')
    sender.postMessage(42)
    sender.close()
    await tick()
    stop()
    expect(fresh).toHaveBeenCalledTimes(1)
    expect(getToken()).toBe('beef02')
    expect(sessionStorage.getItem('devbox-web-token')).toBe('beef02')
  })

  it('is taken up only once the server accepts it, so a dead link from an old tab cannot break this one', async () => {
    sessionStorage.setItem('devbox-web-token', 'good01')
    const { getToken, onFreshToken } = await loadToken()
    const fresh = vi.fn()
    const stop = onFreshToken(fresh)
    const sender = new BroadcastChannel('devbox-web-token')
    sender.postMessage('dead00')
    sender.close()
    await tick()
    stop()
    expect(health).toHaveBeenCalledWith('/api/health', expect.objectContaining({ headers: { Authorization: 'Bearer dead00' } }))
    expect(fresh).not.toHaveBeenCalled()
    expect(getToken()).toBe('good01')
    expect(sessionStorage.getItem('devbox-web-token')).toBe('good01')
  })
})
