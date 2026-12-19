import { useEffect, useReducer, useRef, type MouseEvent } from 'react'

export function useHold() {
  const [, rerender] = useReducer((n: number) => n + 1, 0)
  const pointer = useRef(false)
  const released = useRef(false)
  const spot = useRef('')
  useEffect(() => {
    let away = false
    const blur = () => {
      away = true
    }
    const focus = () => {
      if (!away) return
      away = false
      released.current = true
      rerender()
    }
    window.addEventListener('blur', blur)
    window.addEventListener('focus', focus)
    return () => {
      window.removeEventListener('blur', blur)
      window.removeEventListener('focus', focus)
    }
  }, [])
  return {
    rerender,
    holding: (focused: boolean) => !released.current && (pointer.current || focused),
    drop: () => {
      pointer.current = false
    },
    events: {
      onMouseEnter: () => {
        pointer.current = true
        released.current = false
      },
      onMouseMove: (event: MouseEvent) => {
        const at = `${event.clientX},${event.clientY}`
        pointer.current = true
        if (at === spot.current) return
        spot.current = at
        released.current = false
      },
      onMouseLeave: () => {
        pointer.current = false
        rerender()
      },
      onKeyDown: () => {
        released.current = false
      },
    },
  }
}
