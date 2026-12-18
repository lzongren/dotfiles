import { useSyncExternalStore, type ReactNode } from 'react'

const KEY = 'devbox.experiments'
const CHANGED = 'devbox-experiments'

export function experimentsOn(): boolean {
  try {
    return localStorage.getItem(KEY) === 'on'
  } catch {
    return false
  }
}

export function setExperiments(on: boolean): void {
  try {
    if (on) localStorage.setItem(KEY, 'on')
    else localStorage.removeItem(KEY)
  } catch {
    void 0
  }
  window.dispatchEvent(new Event(CHANGED))
}

function subscribe(changed: () => void): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === KEY) changed()
  }
  window.addEventListener(CHANGED, changed)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(CHANGED, changed)
    window.removeEventListener('storage', onStorage)
  }
}

export function useExperiments(): boolean {
  return useSyncExternalStore(subscribe, experimentsOn, () => false)
}

export function Experimental({ children }: { children: ReactNode }) {
  return useExperiments() ? children : null
}
