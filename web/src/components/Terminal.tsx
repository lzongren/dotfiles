import { useEffect, useImperativeHandle, useRef, useState, type ReactNode, type Ref } from 'react'
import { Terminal as XTerm } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebglAddon } from '@xterm/addon-webgl'
import '@xterm/xterm/css/xterm.css'
import { onTerminalLook, TERMINAL_OPTIONS, terminalLook } from '../theme'
import { EXPIRED, SERVER_DOWN } from '../api'
import { getToken } from '../token'

type Status = 'connecting' | 'connected' | 'closed' | 'rejected'

const REJECT_CODES = [4401, 4403, 4404, 1011]
const REJECTED: Record<number, string> = {
  4401: EXPIRED,
  4404: 'no such session · it may have ended',
  1011: "couldn't start ssh on this laptop",
}
const UNREACHABLE = "can't reach the host"
const SSH_LOST = 'ssh lost the connection to the host'
const RETRY_REASONS: Record<string, string> = {
  'session list unavailable': UNREACHABLE,
  'terminal limit reached': 'too many terminals open · close one',
  'client limit reached': 'too many dashboard tabs connected',
}
const CHUNK = 16 * 1024
const SSH_FAILED = 255
const MAX_RETRIES = 6
const HEALTHY_MS = 5000
const QUEUE_MAX = 64 * 1024
const COPIED_MS = 1500
const BLOCKED_MS = 5000
const MISS_DELAY_MS = 1500
const SGR_MOUSE = /\x1b\[<(\d+);(\d+;\d+)M/
const SGR_LEFT = 0
const SGR_MODIFIERS = 4 | 8 | 16
const SGR_MOTION = 32
const ESC_GUARD_MS = 400
const CONTROLS = /[\x00-\x08\x0b-\x1f\x7f-\x9f]/g

export interface TerminalHandle {
  focus: (guardEsc?: boolean) => void
  paste: (text: string) => boolean
  input: (text: string) => void
}

function leftButtonCell(data: string): { cell: string; moved: boolean } | null {
  const match = SGR_MOUSE.exec(data)
  if (!match) return null
  const button = Number(match[1]) & ~SGR_MODIFIERS
  return button === SGR_LEFT || button === SGR_MOTION ? { cell: match[2], moved: button === SGR_MOTION } : null
}
const decoder = new TextDecoder()

export function clipboardText(data: string): string | null {
  const split = data.indexOf(';')
  if (split < 0) return null
  const target = data.slice(0, split)
  const payload = data.slice(split + 1)
  if (!/^[cpqs0-7]*$/.test(target) || (target && !/[cs]/.test(target)) || !payload || payload === '?') return null
  try {
    return decoder.decode(Uint8Array.from(atob(payload), (c) => c.charCodeAt(0))) || null
  } catch {
    return null
  }
}

export function TerminalPane({
  name,
  active,
  focusSignal = 0,
  lead,
  reconnectSignal = 0,
  tools,
  side,
  onSide,
  onRevive,
  ref,
}: {
  name: string
  active: boolean
  focusSignal?: number
  lead?: ReactNode
  reconnectSignal?: number
  tools?: ReactNode
  side?: ReactNode
  onSide?: () => void
  onRevive?: () => Promise<string | null>
  ref?: Ref<TerminalHandle>
}) {
  const [reviving, setReviving] = useState(false)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const termRef = useRef<XTerm | null>(null)
  const escUntil = useRef(0)
  const onSideRef = useRef(onSide)
  onSideRef.current = onSide
  const reconnectRef = useRef<() => void>(() => undefined)
  const gaveUpRef = useRef(false)
  const revivableRef = useRef(false)
  const focusRef = useRef<() => void>(() => undefined)
  const activeRef = useRef(active)
  activeRef.current = active
  const [status, setStatus] = useState<Status>('connecting')
  const [why, setWhy] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [copyNote, setCopyNote] = useState('')

  useEffect(() => {
    const term = new XTerm({ ...TERMINAL_OPTIONS, ...terminalLook() })
    const fit = new FitAddon()
    term.loadAddon(fit)
    if (containerRef.current) term.open(containerRef.current)
    focusRef.current = () => term.focus()
    termRef.current = term
    term.attachCustomKeyEventHandler((event) => {
      if (event.key === 'Escape' && Date.now() < escUntil.current) return false
      if (event.key !== 'F6' || !onSideRef.current) return true
      event.preventDefault()
      if (event.type === 'keydown') onSideRef.current()
      return false
    })
    try {
      const webgl = new WebglAddon()
      webgl.onContextLoss(() => webgl.dispose())
      term.loadAddon(webgl)
    } catch {
      void 0
    }
    try {
      fit.fit()
    } catch {
      void 0
    }

    const encoder = new TextEncoder()
    let ws: WebSocket | null = null
    let ready = false
    let queued: string[] = []
    let queuedBytes = 0
    let retry = 0
    let retryTimer: number | null = null
    let healthyTimer: number | null = null
    let lastExit: number | null = null
    let resumeWhenVisible = false
    let disposed = false

    const sendInput = (data: string) => {
      if (!ws) return
      if (!ready || ws.readyState !== WebSocket.OPEN) {
        if (queuedBytes + data.length <= QUEUE_MAX) {
          queued.push(data)
          queuedBytes += data.length
        }
        return
      }
      const bytes = encoder.encode(data)
      for (let i = 0; i < bytes.length; i += CHUNK) ws.send(bytes.subarray(i, i + CHUNK))
    }
    const sendResize = () => {
      if (ws && ready && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ t: 'resize', cols: term.cols, rows: term.rows }))
      }
    }

    const resizeSub = term.onResize(sendResize)
    let copiedTimer: number | null = null
    const flash = (note: string) => {
      if (disposed) return
      setCopyNote(note)
      if (copiedTimer !== null) window.clearTimeout(copiedTimer)
      copiedTimer = window.setTimeout(() => setCopyNote(''), note === 'copied' ? COPIED_MS : BLOCKED_MS)
    }
    const container = containerRef.current
    const mac = String(navigator.platform).startsWith('Mac')
    const fallback = mac ? '⌥-drag, then ⌘C' : 'shift-drag, then ctrl-insert'
    let pressed: { from?: string; to?: string } | null = null
    let missTimer: number | null = null
    let missShown = false
    const cancelMiss = () => {
      if (missTimer !== null) window.clearTimeout(missTimer)
      missTimer = null
    }
    const press = (event: MouseEvent) => {
      if (event.button !== 0) return
      cancelMiss()
      const onRows = event.target instanceof Element && event.target.closest('.xterm-screen') !== null && container?.contains(event.target) === true
      const forced = mac ? event.altKey && term.options.macOptionClickForcesSelection : event.shiftKey
      pressed = onRows && !forced && term.modes.mouseTrackingMode !== 'none' ? {} : null
    }
    const release = (event: MouseEvent) => {
      if (event.button !== 0) return
      const drag = pressed
      pressed = null
      if (missShown || !ready || !drag?.from || !drag.to || drag.to === drag.from) return
      cancelMiss()
      missTimer = window.setTimeout(() => {
        if (!activeRef.current) return
        missShown = true
        flash(`nothing copied: ${fallback}`)
      }, MISS_DELAY_MS)
    }
    const forget = () => {
      pressed = null
      cancelMiss()
    }
    const track = (event: MouseEvent) => {
      if (pressed && (event.buttons & 1) === 0) forget()
    }
    window.addEventListener('mousedown', press, true)
    window.addEventListener('mouseup', release, true)
    window.addEventListener('mousemove', track, true)
    window.addEventListener('blur', forget)
    window.addEventListener('contextmenu', forget, true)
    const dataSub = term.onData((data) => {
      const report = pressed ? leftButtonCell(data) : null
      if (pressed && report) {
        if (report.moved) pressed.to = report.cell
        else pressed.from ??= report.cell
      }
      sendInput(data)
    })
    const blocked = () => flash(`copy blocked: ${fallback}`)
    const clipSub = term.parser.registerOscHandler(52, (data) => {
      const text = clipboardText(data)
      if (text === null || !activeRef.current || !document.hasFocus()) return true
      forget()
      if (!navigator.clipboard) blocked()
      else void navigator.clipboard.writeText(text).then(() => flash('copied'), blocked)
      return true
    })

    let fitTimer: number | null = null
    const refit = () => {
      if (fitTimer !== null) window.clearTimeout(fitTimer)
      fitTimer = window.setTimeout(() => {
        if (containerRef.current?.closest('[data-resizing]')) return refit()
        try {
          fit.fit()
        } catch {
          void 0
        }
      }, 150)
    }
    const observer = new ResizeObserver(refit)
    if (containerRef.current) observer.observe(containerRef.current)
    const stopLook = onTerminalLook(() => {
      Object.assign(term.options, terminalLook())
      try {
        fit.fit()
      } catch {
        void 0
      }
    })

    const scheduleRetry = (reason: string) => {
      setWhy(reason)
      if (retry >= MAX_RETRIES) {
        gaveUpRef.current = true
        setStatus('closed')
        return
      }
      if (document.visibilityState === 'hidden') {
        resumeWhenVisible = true
        setStatus('closed')
        return
      }
      setStatus('connecting')
      const delay = Math.min(8000, 500 * 2 ** retry)
      retry += 1
      setAttempt(retry)
      retryTimer = window.setTimeout(connect, delay)
    }

    function connect() {
      retryTimer = null
      ready = false
      lastExit = null
      gaveUpRef.current = false
      revivableRef.current = false
      setAttempt(retry)
      setStatus('connecting')
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      const params = new URLSearchParams({
        token: getToken() ?? '',
        session: name,
        cols: String(term.cols),
        rows: String(term.rows),
      })
      const socket = new WebSocket(`${proto}://${window.location.host}/ws/terminal?${params.toString()}`)
      socket.binaryType = 'arraybuffer'
      ws = socket
      socket.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
        if (typeof event.data !== 'string') {
          term.write(new Uint8Array(event.data))
          return
        }
        let msg: { t?: string; code?: number; msg?: string }
        try {
          msg = JSON.parse(event.data) as typeof msg
        } catch {
          return
        }
        if (msg.t === 'ready') {
          ready = true
          setStatus('connected')
          setWhy('')
          setAttempt(0)
          const focused = document.activeElement
          if (activeRef.current && (focused === null || focused === document.body || containerRef.current?.contains(focused))) {
            term.focus()
          }
          healthyTimer = window.setTimeout(() => {
            retry = 0
          }, HEALTHY_MS)
          sendResize()
          const pending = queued
          queued = []
          queuedBytes = 0
          for (const data of pending) sendInput(data)
        } else if (msg.t === 'exit') {
          lastExit = msg.code ?? 0
          term.writeln(lastExit === SSH_FAILED ? `\r\n[${SSH_LOST}]` : `\r\n[session ended (exit ${lastExit})]`)
        } else if (msg.t === 'error') {
          term.writeln(`\r\n[${msg.msg ?? 'error'}]`)
        }
      }
      socket.onclose = (event: CloseEvent) => {
        if (ws === socket) ws = null
        ready = false
        cancelMiss()
        queued = []
        queuedBytes = 0
        if (healthyTimer !== null) window.clearTimeout(healthyTimer)
        healthyTimer = null
        if (disposed) return
        revivableRef.current = event.code === 4401 || event.code === 1001
        if (REJECT_CODES.includes(event.code)) {
          setWhy(REJECTED[event.code] ?? 'attach rejected')
          setStatus('rejected')
          return
        }
        if (event.code === 1001 || (event.code === 1000 && lastExit !== SSH_FAILED)) {
          setWhy(event.code === 1001 ? SERVER_DOWN : 'session ended')
          setStatus('closed')
          return
        }
        scheduleRetry(lastExit === SSH_FAILED ? SSH_LOST : (RETRY_REASONS[event.reason ?? ''] ?? 'connection dropped'))
      }
    }

    const onVisibility = () => {
      if (document.visibilityState === 'visible' && resumeWhenVisible) {
        resumeWhenVisible = false
        retry = 0
        connect()
      }
    }
    document.addEventListener('visibilitychange', onVisibility)

    reconnectRef.current = () => {
      if (retryTimer !== null) window.clearTimeout(retryTimer)
      resumeWhenVisible = false
      retry = 0
      connect()
    }
    connect()

    return () => {
      disposed = true
      if (retryTimer !== null) window.clearTimeout(retryTimer)
      if (healthyTimer !== null) window.clearTimeout(healthyTimer)
      if (fitTimer !== null) window.clearTimeout(fitTimer)
      if (copiedTimer !== null) window.clearTimeout(copiedTimer)
      cancelMiss()
      setCopyNote('')
      document.removeEventListener('visibilitychange', onVisibility)
      observer.disconnect()
      window.removeEventListener('mousedown', press, true)
      window.removeEventListener('mouseup', release, true)
      window.removeEventListener('mousemove', track, true)
      window.removeEventListener('blur', forget)
      window.removeEventListener('contextmenu', forget, true)
      stopLook()
      ws?.close()
      dataSub.dispose()
      resizeSub.dispose()
      clipSub.dispose()
      termRef.current = null
      term.dispose()
    }
  }, [name])

  useImperativeHandle(
    ref,
    () => ({
      focus: (guardEsc = false) => {
        if (guardEsc) escUntil.current = Date.now() + ESC_GUARD_MS
        termRef.current?.focus()
      },
      paste: (text) => {
        const term = termRef.current
        if (!term?.modes.bracketedPasteMode) return false
        term.paste(text.replace(CONTROLS, ''))
        return true
      },
      input: (text) => termRef.current?.input(text),
    }),
    [],
  )

  useEffect(() => {
    if (active) focusRef.current()
  }, [active, focusSignal])

  useEffect(() => {
    if (reconnectSignal > 0 && (gaveUpRef.current || revivableRef.current)) reconnectRef.current()
  }, [reconnectSignal])

  const ended = Boolean(onRevive) && ((status === 'closed' && why === 'session ended') || (status === 'rejected' && why === REJECTED[4404]))
  const reconnect = () => {
    if (!ended || !onRevive) return reconnectRef.current()
    setReviving(true)
    void onRevive().then((problem) => {
      setReviving(false)
      if (problem === null) return reconnectRef.current()
      setWhy(problem)
      setStatus('rejected')
    })
  }
  const label = reviving
    ? 'starting it again…'
    : ended
      ? `${why} · reconnect starts it again`
      : status === 'connecting'
      ? attempt > 0
        ? `reconnecting (${attempt}/${MAX_RETRIES}) · ${why}`
        : 'connecting…'
      : status === 'connected'
        ? 'connected'
        : gaveUpRef.current
          ? `disconnected · ${why}${why === UNREACHABLE || why === SSH_LOST ? ' · check your VPN or proxy sign-in' : ''}`
          : why || status

  return (
    <div className="terminal" data-active={active}>
      <div className="terminal-bar">
        <span className="terminal-name" title={name}>
          {lead ?? name}
        </span>
        <span className={`terminal-status terminal-status-${status}`} aria-live="polite">
          {label}
        </span>
        <span className="terminal-copied" role="status">
          {copyNote}
        </span>
        {(status === 'closed' || status === 'rejected') && !reviving ? (
          <button type="button" onClick={reconnect}>
            reconnect
          </button>
        ) : null}
        {tools}
      </div>
      <div className="terminal-body">
        <div ref={containerRef} className="terminal-screen" />
        {side}
      </div>
    </div>
  )
}
