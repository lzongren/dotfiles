import { useId, useRef, useState } from 'react'
import type { AgentInsight, Session } from '../shared/types'
import { changeMark, displayTitle, heardAt, isFresh, laneOf, outcomeOf, type Lane } from '../insights'
import { useHold } from '../hold'
import { ago } from '../time'
import { Icon, StateIcon, toneOf, type Tone } from './Icon'

const SHELLS = ['zsh', 'bash', 'sh', 'fish', 'dash', 'ksh', 'tcsh', 'csh']

export function headline(session: Session): string {
  const title = (session.title || '').replace(/^[^\p{L}\p{N}]+/u, '').trim()
  return /^(claude code|codex)$/i.test(title) ? '' : title
}

export function sessionSummary(session: Session): { text: string; live: boolean } {
  const title = headline(session)
  if (title && !SHELLS.includes(session.cmd)) return { text: title, live: true }
  if (title) return { text: `last: ${title}`, live: false }
  return { text: [session.cmd, session.path].filter(Boolean).join(' · '), live: false }
}

export function Name({ name }: { name: string }) {
  const dated = /^(\d{3,4}_)(.+)$/.exec(name)
  return dated ? (
    <>
      <span className="name-prefix">{dated[1]}</span>
      {dated[2]}
    </>
  ) : (
    <>{name}</>
  )
}

const GROUPS: Array<{ lane: Lane; title: string }> = [
  { lane: 'blocked', title: 'Needs you' },
  { lane: 'working', title: 'Working' },
  { lane: 'ready', title: 'New since you looked' },
  { lane: 'recent', title: 'Recent' },
  { lane: 'parked', title: 'Idle over a week' },
]

export const LANE_NAMES: Record<Lane, string> = { blocked: 'Needs you', working: 'Working', ready: 'New', recent: 'Recent', parked: 'Idle' }

const STATES: Record<Tone, string> = { waiting: 'waiting', bell: 'bell', error: 'error', working: 'working', quiet: 'working, quiet', fresh: 'new', idle: '' }

function whyOf(tone: Tone, insight: AgentInsight | undefined): string {
  if (tone === 'waiting') return insight?.waitingFor ? insight.waitingFor.replace(/^./, (c) => c.toUpperCase()) : 'Waiting on you'
  if (tone === 'bell') return 'Bell rang'
  if (tone === 'error') return insight?.error ? `Error: ${insight.error}` : 'Error'
  return ''
}

export function verbOf(tone: Tone, insight: AgentInsight | undefined): string {
  const asked = insight?.waitingFor ?? ''
  if (tone === 'waiting') return /^permission/i.test(asked) ? 'Approve' : /^question/i.test(asked) ? 'Answer' : 'Reply'
  if (tone === 'error') return 'Fix'
  if (tone === 'bell') return 'Open'
  return ''
}

export function SessionList({
  sessions,
  insights = new Map(),
  now,
  seenAt = () => Infinity,
  active,
  onAttach,
  archived = new Set(),
  returned = new Set(),
  records = new Map(),
  onArchive,
}: {
  sessions: Session[]
  insights?: Map<string, AgentInsight>
  now: number
  seenAt?: (name: string) => number
  active: string | null
  onAttach: (name: string) => void
  archived?: Set<string>
  returned?: Set<string>
  records?: Map<string, string>
  onArchive?: (name: string, on: boolean) => void
}) {
  const id = useId()
  const [parkedOpen, setParkedOpen] = useState(false)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [menu, setMenu] = useState<{ name: string; x: number; y: number } | null>(null)
  const navRef = useRef<HTMLElement | null>(null)
  const hold = useHold()
  const held = useRef<Array<{ name: string; lane: Lane }>>([])

  if (sessions.length === 0) {
    hold.drop()
    held.current = []
    return <p className="empty">No sessions yet. Type a name above to start one.</p>
  }

  const byName = new Map(sessions.map((s) => [s.name, s]))
  const lanes = new Map(sessions.map((s) => [s.name, laneOf(s, insights.get(s.name), seenAt(s.name), now)]))
  const mark = (s: Session) => changeMark(s, insights.get(s.name))
  const order: Record<Lane, (a: Session, b: Session) => number> = {
    blocked: (a, b) => mark(a) - mark(b),
    working: (a, b) => mark(a) - mark(b),
    ready: (a, b) => mark(b) - mark(a),
    recent: (a, b) => mark(b) - mark(a),
    parked: (a, b) => mark(b) - mark(a),
  }
  const live = new Map(
    GROUPS.map(({ lane }) => [
      lane,
      sessions
        .filter((s) => !archived.has(s.name) && lanes.get(s.name) === lane)
        .sort((a, b) => order[lane](a, b) || a.name.localeCompare(b.name))
        .map((s) => s.name),
    ]),
  )
  const focused = document.activeElement?.closest('.session') ?? null
  const holding = hold.holding(focused !== null && (navRef.current?.contains(focused) ?? false))
  if (!holding) held.current = [...live].flatMap(([lane, names]) => names.map((name) => ({ name, lane })))
  const placedNames = new Set(held.current.map((p) => p.name))
  const placed = (lane: Lane) =>
    holding
      ? [
          ...held.current.filter((p) => p.lane === lane && byName.has(p.name) && !archived.has(p.name)).map((p) => p.name),
          ...(live.get(lane) ?? []).filter((n) => !placedNames.has(n)),
        ]
      : (live.get(lane) ?? [])
  const stored = sessions.filter((s) => archived.has(s.name)).sort((a, b) => mark(b) - mark(a)).map((s) => s.name)
  const needing = stored.filter((n) => lanes.get(n) === 'blocked').length
  const ringing = sessions
    .filter((s) => s.bell && !archived.has(s.name))
    .map((s) => s.name)
    .sort()

  const row = (name: string, restore = false, from?: Lane) => {
    const s = byName.get(name)
    if (!s) return null
    const to = from && lanes.get(s.name) !== from ? lanes.get(s.name) : undefined
    const insight = insights.get(s.name)
    const title = insight ? displayTitle(headline(s), insight) : ''
    const info = title ? { text: title, live: true } : sessionSummary(s)
    const tone = toneOf(s, insight, isFresh(s, insight, seenAt(s.name)), now)
    const why = whyOf(tone, insight)
    const verb = verbOf(tone, insight)
    const bell = s.bell && tone !== 'bell'
    const record = restore ? records.get(s.name) : undefined
    const live = outcomeOf(insight, lanes.get(s.name) ?? 'recent')
    const outcome = record?.split(' · ').includes(live) ? '' : live
    const age = <span className="session-idle">{tone === 'quiet' ? `quiet ${ago(now, heardAt(s, insight))}` : ago(now, changeMark(s, insight))}</span>
    return (
      <li key={s.name} className={restore ? 'session-stored' : undefined}>
        <button
          type="button"
          className="session"
          data-tone={tone}
          aria-current={s.name === active ? 'true' : undefined}
          aria-disabled={s.attachable ? undefined : 'true'}
          title={s.attachable ? [s.name, why, info.text, s.path, s.attached ? `attached in ${s.clients > 1 ? `${s.clients} terminals` : 'a terminal'}` : ''].filter(Boolean).join('\n') : 'this name cannot be used from the web'}
          onClick={() => {
            if (s.attachable) onAttach(s.name)
          }}
          onContextMenu={(event) => {
            if (!onArchive) return
            event.preventDefault()
            const box = event.currentTarget.getBoundingClientRect()
            setMenu({ name: s.name, x: event.clientX || box.left + 16, y: event.clientY || box.bottom })
          }}
        >
          <StateIcon tone={tone} />
          <span className="session-name">
            <Name name={s.name} />
          </span>
          {to ? <span className="session-moved">→ {LANE_NAMES[to]}</span> : null}
          {why ? null : (
            <span className="session-title" aria-hidden="true">
              {info.text}
            </span>
          )}
          {outcome ? (
            <span className="session-outcome" data-outcome={outcome === 'stopped' ? 'stopped' : 'pr'} aria-hidden="true">
              {outcome}
            </span>
          ) : null}
          {returned.has(s.name) ? (
            <span className="session-outcome" data-outcome="stopped" aria-hidden="true">
              archived
            </span>
          ) : null}
          {bell ? (
            <span className="session-bell">
              <Icon name="bell" size={14} />
            </span>
          ) : null}
          {verb ? (
            <span className="session-chip">
              <span className="session-verb" aria-hidden="true">
                {verb}
              </span>
              {age}
            </span>
          ) : (
            age
          )}
          {why ? (
            <span className="session-why">
              {why}
              {info.live ? (
                <span className="session-why-title" aria-hidden="true">
                  {info.text}
                </span>
              ) : null}
            </span>
          ) : null}
          {record ? (
            <span className="session-record" aria-hidden="true">
              {record}
            </span>
          ) : null}
          <span className="visually-hidden">
            {STATES[tone] && !why ? `, ${STATES[tone]}` : ''}
            {outcome ? `, ${outcome}` : ''}
            {returned.has(s.name) ? ', archived' : ''}
            {bell ? ', bell' : ''}
            {s.attached ? ', attached' : ''}, {info.text}
            {record ? `, archived: ${record}` : ''}
          </span>
        </button>
        {restore && onArchive ? (
          <button type="button" className="session-restore" aria-label={`Restore ${s.name}`} onClick={() => onArchive(s.name, false)}>
            Restore
          </button>
        ) : null}
      </li>
    )
  }

  return (
    <nav
      ref={navRef}
      aria-label="sessions"
      {...hold.events}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) hold.rerender()
      }}
    >
      <div aria-live="polite" className="visually-hidden">
        {ringing.length > 0 ? `${ringing.join(', ')} needs attention` : ''}
      </div>
      {GROUPS.map(({ lane, title }) => {
        const names = placed(lane)
        const total = live.get(lane)?.length ?? 0
        if (names.length === 0 && total === 0 && lane !== 'blocked') return null
        const open = lane !== 'parked' || parkedOpen
        const label = names.length || total ? (
          <>
            {title} <span className="session-count">{total}</span>
          </>
        ) : (
          'Nothing needs you'
        )
        return (
          <div key={lane} className="session-group" data-lane={lane} role="group" aria-labelledby={`${id}-${lane}`}>
            <h2 id={`${id}-${lane}`} className="session-group-head">
              {lane === 'parked' ? (
                <button type="button" aria-expanded={open} onClick={() => setParkedOpen(!open)}>
                  <Icon name="next" size={14} />
                  {label}
                </button>
              ) : (
                label
              )}
            </h2>
            {names.some((n) => open || n === active) ? (
              <ul className="session-list">{(open ? names : names.filter((n) => n === active)).map((n) => row(n, false, lane))}</ul>
            ) : null}
          </div>
        )
      })}
      {archived.size ? (
        <div className="session-group" data-lane="archived" role="group" aria-labelledby={`${id}-archived`}>
          <h2 id={`${id}-archived`} className="session-group-head">
            <button type="button" aria-expanded={archiveOpen} onClick={() => setArchiveOpen(!archiveOpen)}>
              <Icon name="next" size={14} />
              Archived <span className="session-count">{archived.size}</span>
              {needing ? <span className="session-count-alert">{` · ${needing} need${needing === 1 ? 's' : ''} you`}</span> : null}
            </button>
          </h2>
          {archiveOpen ? <ul className="session-list">{stored.map((n) => row(n, true))}</ul> : null}
        </div>
      ) : null}
      {menu && onArchive ? (
        <div className="session-menu" role="menu" aria-label={`${menu.name} actions`} style={{ left: menu.x, top: menu.y }}>
          <button
            type="button"
            role="menuitem"
            autoFocus
            onClick={() => {
              onArchive(menu.name, !archived.has(menu.name))
              setMenu(null)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Escape') setMenu(null)
            }}
            onBlur={() => setMenu(null)}
          >
            {archived.has(menu.name) ? 'Restore' : 'Archive'} {menu.name}
          </button>
        </div>
      ) : null}
    </nav>
  )
}
