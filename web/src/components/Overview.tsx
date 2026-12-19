import { useEffect, useId, useRef, useState } from 'react'
import type { AgentInsight, Artifact, Session } from '../shared/types'
import {
  artifactName,
  changeMark,
  displayTitle,
  heardAt,
  isFresh,
  laneOf,
  ledger,
  modelName,
  outcomeOf,
  plain,
  projectOf,
  rankArtifacts,
  shownArtifacts,
  type Lane,
} from '../insights'
import { mmr, rarity, sharedRarest, similarity, topicsOf, words } from '../topics'
import { useHold } from '../hold'
import { ago } from '../time'
import { headline, LANE_NAMES, Name, verbOf } from './SessionList'
import { FileList, FilePreview, type FileRef } from './FilePreview'
import { Icon, StateIcon, toneOf, type Tone } from './Icon'

interface Row {
  session: Session
  insight?: AgentInsight
  lane: Lane
  fresh: boolean
}

const AUTO_SEEN_MS = 2000
const SHELF_PEEK = 3
const RELATED = 5
type Kind = 'needs' | 'working' | 'new' | 'recent' | 'parked'
interface Shelf {
  kind: Kind
  key: string
  label: string
  names: string[]
}
const SECTIONS: Array<{ kind: Exclude<Kind, 'parked'>; title: string; empty: string }> = [
  { kind: 'needs', title: 'Needs you', empty: 'Nothing needs you.' },
  { kind: 'working', title: 'Working', empty: 'No agent is working right now.' },
  { kind: 'new', title: 'New since you looked', empty: '' },
  { kind: 'recent', title: 'Recent, by topic', empty: '' },
]
const KINDS: Kind[] = [...SECTIONS.map((s) => s.kind), 'parked']
const KIND_OF: Record<Lane, Kind> = { blocked: 'needs', working: 'working', ready: 'new', recent: 'recent', parked: 'parked' }
const byChange = (dir: 1 | -1) => (a: Row, b: Row) => dir * (changeMark(a.session, a.insight) - changeMark(b.session, b.insight))
const shelfId = (s: Shelf) => `${s.kind}:${s.key}`

function statusOf(row: Row, now: number): { tone: Tone; label: string; line: string } {
  const { session, insight } = row
  const tone = toneOf(session, insight, row.fresh, now)
  if (tone === 'waiting') {
    const label = `Waiting on you${insight?.waitingFor ? `: ${insight.waitingFor}` : ''}`
    return { tone, label, line: label }
  }
  if (tone === 'bell') return { tone, label: 'Bell rang', line: 'Bell rang' }
  if (tone === 'error') {
    const label = insight?.error ? `Error: ${insight.error}` : 'Error'
    return { tone, label, line: label }
  }
  if (tone === 'quiet') return { tone, label: 'Working', line: `Quiet for ${ago(now, heardAt(session, insight))}` }
  if (tone === 'working') return { tone, label: 'Working', line: '' }
  if (tone === 'fresh') return { tone, label: 'New turn', line: '' }
  return { tone, label: insight ? 'Ready' : session.cmd || 'shell', line: '' }
}

function headlineOf(row: Row): string {
  const title = displayTitle(headline(row.session), row.insight)
  return title.length < 4 || title === row.session.name ? '' : title
}

function layout(rows: Row[]): { shelves: Shelf[]; related: Map<string, string[]> } {
  const pick = (lane: Lane, sort: (a: Row, b: Row) => number) =>
    rows.filter((r) => r.lane === lane).sort((a, b) => sort(a, b) || a.session.name.localeCompare(b.session.name))
  const names = (list: Row[]) => list.map((r) => r.session.name)
  const tokens = new Map(
    rows.map((r) => {
      const name = words(r.session.name)
      const tagged = new Set([...name, ...words(projectOf(r.session.path))])
      return [r, { name, tagged, titled: new Set([...tagged, ...words(displayTitle(headline(r.session), r.insight))]) }]
    }),
  )
  const none = { name: new Set<string>(), tagged: new Set<string>(), titled: new Set<string>() }
  const tok = (r: Row) => tokens.get(r) ?? none
  const corpus = rows.map((r) => tok(r).name)
  const kin = sharedRarest(rows.map((r) => tok(r).tagged))
  const weight = rarity(rows.map((r) => tok(r).titled))
  const ready = pick('ready', byChange(-1))
  const picks = mmr(
    ready,
    (_, i) => 1 - i / ready.length,
    (a, b) => Math.max(kin(tok(a).tagged, tok(b).tagged), similarity(tok(a).titled, tok(b).titled, weight)),
  )
  const shelves = (kind: Kind, lane: Lane) =>
    topicsOf(pick(lane, byChange(-1)), (r) => tok(r).name, corpus, 'Ungrouped').map((t) => ({
      kind,
      key: t.key,
      label: t.label,
      names: names(t.items),
    }))
  const related = new Map<string, string[]>()
  for (const t of topicsOf([...rows].sort(byChange(-1)), (r) => tok(r).name, corpus)) {
    if (t.key) for (const r of t.items) related.set(r.session.name, names(t.items.filter((o) => o !== r)).slice(0, RELATED))
  }
  return {
    shelves: [
      { kind: 'needs', key: 'blocked', label: '', names: names(pick('blocked', byChange(1))) },
      { kind: 'working', key: '', label: '', names: names(pick('working', byChange(1))) },
      { kind: 'new', key: '', label: '', names: names(picks) },
      ...shelves('recent', 'recent'),
      ...shelves('parked', 'parked'),
    ],
    related,
  }
}

function hold(held: Shelf[], live: Shelf[]): Shelf[] {
  const exists = new Set(live.flatMap((s) => s.names))
  const placed = new Set(held.flatMap((s) => s.names))
  const arrived = (s: Shelf | undefined) => (s ? s.names.filter((n) => !placed.has(n)) : [])
  const kept = held.map((s) => ({
    ...s,
    names: [...s.names.filter((n) => exists.has(n)), ...arrived(live.find((l) => shelfId(l) === shelfId(s)))],
  }))
  const added = live.filter((l) => !held.some((s) => shelfId(s) === shelfId(l))).map((l) => ({ ...l, names: arrived(l) }))
  return [...kept, ...added]
    .filter((s) => s.names.length > 0 || s.kind === 'needs' || s.kind === 'working')
    .sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind) || Number(a.key === '') - Number(b.key === ''))
}

function Card({
  row,
  now,
  selected,
  tabbable,
  usual,
  dense,
  moved,
  onSelect,
  onOpen,
  onSeen,
}: {
  row: Row
  now: number
  selected: boolean
  tabbable: boolean
  usual: string
  dense: boolean
  moved?: Lane
  onSelect: () => void
  onOpen: () => void
  onSeen: () => void
}) {
  const id = useId()
  const { session, insight } = row
  const status = statusOf(row, now)
  const title = headlineOf(row)
  const notable = rankArtifacts(insight?.artifacts ?? [], insight?.summary).filter((a) => a.key || a.said)
  const shown = notable.slice(0, 2)
  const model = insight?.model ? modelName(insight.model) : ''
  const tasks = insight?.tasks
  const head = (
    <>
      <StateIcon tone={status.tone} />
      <span id={`${id}-name`} className="card-name">
        <Name name={session.name} />
      </span>
    </>
  )
  const age = <span className="card-age">{ago(now, changeMark(row.session, row.insight))}</span>
  const verb = verbOf(status.tone, insight)
  const hidden = <span id={`${id}-state`} className="visually-hidden">{status.label}</span>
  const going = moved ? (
    <span id={`${id}-moved`} className="card-moved">
      → {LANE_NAMES[moved]}
    </span>
  ) : null
  const outcome = outcomeOf(insight, row.lane)
  const ended = outcome ? (
    <span id={`${id}-outcome`} className="card-outcome" data-outcome={outcome === 'stopped' ? 'stopped' : 'pr'}>
      {outcome}
    </span>
  ) : null
  const also = `${moved ? ` ${id}-moved` : ''}${outcome ? ` ${id}-outcome` : ''}`
  if (dense) {
    return (
      <li className="tile" data-tone={status.tone}>
        <button
          type="button"
          className="card card-row"
          data-session={session.name}
          aria-pressed={selected}
          aria-labelledby={`${id}-name${also}`}
          aria-describedby={`${id}-state ${id}-line`}
          tabIndex={tabbable ? 0 : -1}
          onClick={onSelect}
        >
          {head}
          {going}
          <span id={`${id}-line`} className="card-line">
            {title || plain(insight?.summary ?? '')}
          </span>
          {ended}
          {age}
          {hidden}
        </button>
      </li>
    )
  }
  const keep = (event: { preventDefault: () => void }) => event.preventDefault()
  return (
    <li className="tile" data-tone={status.tone}>
      <button
        type="button"
        className="card"
        data-session={session.name}
        aria-pressed={selected}
        aria-labelledby={`${title ? `${id}-title` : `${id}-name`}${also}`}
        aria-describedby={insight?.summary ? `${id}-state ${id}-summary` : `${id}-state`}
        tabIndex={tabbable ? 0 : -1}
        onClick={onSelect}
      >
        <span className="card-head">
          {head}
          {going}
          {ended}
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
        </span>
        {status.line ? (
          <span id={`${id}-state`} className="card-status">
            {status.line}
          </span>
        ) : (
          hidden
        )}
        {title ? (
          <span id={`${id}-title`} className="card-title">
            {title}
          </span>
        ) : null}
        {insight?.summary ? (
          <span id={`${id}-summary`} className="card-summary">
            {plain(insight.summary)}
          </span>
        ) : null}
        {tasks || shown.length || (model && model !== usual) ? (
          <span className="card-meta">
            {tasks ? (
              <span className="card-tasks">
                <span className="meter" aria-hidden="true">
                  <span style={{ width: `${(100 * tasks.done) / Math.max(1, tasks.total)}%` }} />
                </span>
                {tasks.done}/{tasks.total}
              </span>
            ) : null}
            {shown.map((a) => (
              <span key={a.url} className="pill">
                {artifactName(a)}
              </span>
            ))}
            {notable.length > shown.length ? <span>+{notable.length - shown.length}</span> : null}
            {model && model !== usual ? <span>{model}</span> : null}
          </span>
        ) : null}
      </button>
      <span className="card-actions">
        <button
          type="button"
          tabIndex={-1}
          title="Open terminal (Enter)"
          aria-label={`Open ${session.name}`}
          disabled={!session.attachable}
          onMouseDown={keep}
          onClick={onOpen}
        >
          <Icon name="terminal" />
        </button>
        {row.fresh ? (
          <button type="button" tabIndex={-1} title="Mark seen (e)" aria-label={`Mark ${session.name} seen`} onMouseDown={keep} onClick={onSeen}>
            <Icon name="eye" />
          </button>
        ) : null}
      </span>
    </li>
  )
}

export function ArtifactList({
  artifacts,
  now,
}: {
  artifacts: Array<Artifact & { session?: string; key?: boolean }>
  now: number
}) {
  return (
    <ul className="artifact-list">
      {artifacts.map((a) => (
        <li key={`${a.session ?? ''}${a.url}`}>
          <a href={a.url} target="_blank" rel="noreferrer noopener">
            <Icon name="pr" size={14} />
            {artifactName(a)}
            {a.key ? (
              <span className="artifact-key" title="named in the summary">
                {' '}
                ★
              </span>
            ) : null}
            <span className="visually-hidden">{a.key ? ' (named in the summary)' : ''} (opens in a new tab)</span>
          </a>
          {a.action ? <span className="artifact-note">{a.action}</span> : null}
          {a.hits > 1 ? <span className="artifact-note">×{a.hits}</span> : null}
          {a.session ? <span className="artifact-session">{a.session}</span> : null}
          <span className="artifact-note">{ago(now, a.session ? a.first : a.at)}</span>
        </li>
      ))}
    </ul>
  )
}

function Detail({
  row,
  now,
  related,
  onOpen,
  onSeen,
  onArchive,
  onPick,
  onRelated,
}: {
  row: Row
  now: number
  related: Row[]
  onOpen: () => void
  onSeen: () => void
  onArchive?: () => void
  onPick: (file: FileRef) => void
  onRelated: (name: string) => void
}) {
  const { session, insight } = row
  const status = statusOf(row, now)
  const tasks = insight?.tasks
  const shown = shownArtifacts(insight)
  const files = insight?.files ?? []
  return (
    <article className="detail-body" aria-label={`${session.name} details`}>
      <header className="detail-head">
        <p className="detail-state" data-tone={status.tone}>
          <StateIcon tone={status.tone} />
          <span>
            {status.label} <span className="when">· {ago(now, changeMark(session, insight))} ago</span>
          </span>
        </p>
        <h2>{displayTitle(headline(session), insight) || session.name}</h2>
        <p className="detail-sub">
          {session.name} · {session.path}
          {insight?.branch ? ` · ${insight.branch}` : ''}
        </p>
        <div className="detail-actions">
          <button type="button" className="primary" onClick={onOpen} disabled={!session.attachable}>
            <Icon name="terminal" />
            Open terminal
            <kbd aria-hidden="true">↵</kbd>
          </button>
          {onArchive ? (
            <button
              type="button"
              title="Archive (#)"
              aria-label={`Archive ${session.name}`}
              onClick={(event) => {
                if (event.detail <= 1) onArchive()
              }}
            >
              <Icon name="archive" />
              Archive
              <kbd aria-hidden="true">#</kbd>
            </button>
          ) : null}
          {row.fresh ? (
            <button type="button" onClick={onSeen}>
              <Icon name="eye" />
              Mark seen
              <kbd aria-hidden="true">e</kbd>
            </button>
          ) : null}
        </div>
      </header>
      {insight?.summary ? (
        <section className="fact">
          <h3>Where it stands</h3>
          <p>
            {plain(insight.summary)}
            {insight.summaryAt ? <span className="when"> · {ago(now, insight.summaryAt)} ago</span> : null}
          </p>
        </section>
      ) : null}
      {tasks ? (
        <section className="fact">
          <h3>Tasks</h3>
          <p>
            <progress max={tasks.total} value={tasks.done} aria-label={`${tasks.done} of ${tasks.total} tasks done`} /> {tasks.done}/{tasks.total}
            {tasks.current ? <span className="when"> · now: {tasks.current}</span> : null}
          </p>
        </section>
      ) : null}
      {insight && insight.artifacts.length > 0 ? (
        <section className="fact">
          <h3>Artifacts</h3>
          <ArtifactList artifacts={shown} now={now} />
          {insight.artifacts.length > shown.length ? <p className="lane-empty">{insight.artifacts.length - shown.length} more not shown</p> : null}
        </section>
      ) : null}
      {insight?.ask && insight.ask !== insight.firstAsk ? (
        <section className="fact">
          <h3>Latest ask</h3>
          <p>
            {insight.ask}
            {insight.askAt ? <span className="when"> · {ago(now, insight.askAt)} ago</span> : null}
          </p>
        </section>
      ) : null}
      {insight?.firstAsk ? (
        <details className="fact">
          <summary>
            <Icon name="next" size={14} />
            Goal
          </summary>
          <p>{insight.firstAsk}</p>
        </details>
      ) : null}
      {files.length ? (
        <section className="fact">
          <h3>
            Files <span className="lane-count">{files.length}</span>
          </h3>
          <FileList files={files.map((f) => ({ ...f, session: session.name, cwd: session.path }))} now={now} onPick={onPick} />
        </section>
      ) : null}
      {related.length ? (
        <section className="fact">
          <h3>Same topic</h3>
          <ul className="related">
            {related.map((r) => (
              <li key={r.session.name}>
                <button type="button" onClick={() => onRelated(r.session.name)}>
                  <StateIcon tone={statusOf(r, now).tone} />
                  <span className="card-name">
                    <Name name={r.session.name} />
                  </span>
                  <span className="card-age">{ago(now, changeMark(r.session, r.insight))}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <p className="detail-foot">
        {insight ? [insight.agent, insight.model && modelName(insight.model)].filter(Boolean).join(' · ') : session.cmd}
        {insight?.commits ? ` · ${insight.commits} commit${insight.commits === 1 ? '' : 's'}` : ''}
      </p>
    </article>
  )
}

function noticeText(notice: { name: string; archived: boolean }): string {
  return notice.archived ? `Archived ${notice.name}. Restore it with Undo here or from Archived in the sidebar.` : `Restored ${notice.name}.`
}

export function ignoredTarget(target: EventTarget | null): boolean {
  return (
    document.querySelector('dialog[open]') !== null ||
    (target instanceof Element && target.closest('input, textarea, select, [contenteditable], .terminals, a, summary, .detail-actions, .theme-picker') !== null)
  )
}

export function Overview({
  sessions,
  insights,
  now,
  seenAt,
  visible = true,
  onOpen,
  onSeen,
  onArchive,
  onRestore,
  onDock,
}: {
  sessions: Session[]
  insights: Map<string, AgentInsight>
  now: number
  seenAt: (name: string) => number
  visible?: boolean
  onOpen: (name: string) => void
  onSeen: (names: string[]) => void
  onArchive?: (name: string) => void
  onRestore?: (name: string) => void
  onDock?: (file: FileRef) => void
}) {
  const id = useId()
  const [selected, setSelected] = useState<string | null>(null)
  const [parkedOpen, setParkedOpen] = useState(false)
  const [opened, setOpened] = useState<Set<string>>(() => new Set())
  const [preview, setPreview] = useState<FileRef | null>(null)
  const [notice, setNotice] = useState<{ name: string; archived: boolean; gone: boolean; selected: string | null } | null>(null)
  const pin = useHold()
  const lanesRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLElement | null>(null)
  const held = useRef<Shelf[] | null>(null)
  const refocus = useRef<string | null>(null)
  const undoRef = useRef<HTMLButtonElement | null>(null)
  const focusUndo = useRef(false)
  const keys = useRef<(event: KeyboardEvent) => void>(() => undefined)

  const rows = new Map<string, Row>(
    sessions.map((session) => {
      const insight = insights.get(session.name)
      const seen = seenAt(session.name)
      return [
        session.name,
        { session, insight, lane: laneOf(session, insight, seen, now), fresh: isFresh(session, insight, seen) },
      ]
    }),
  )
  const { shelves: live, related } = layout([...rows.values()])
  const holding = pin.holding(lanesRef.current?.contains(document.activeElement) ?? false)
  const placed = holding && held.current ? hold(held.current, live) : live
  if (!holding) held.current = live
  const shown = placed
    .filter((s) => s.kind !== 'parked' || parkedOpen)
    .map((s) => ({ ...s, rows: s.names.map((n) => rows.get(n)).filter((r): r is Row => r !== undefined) }))
  const of = (kind: Kind) => shown.filter((s) => s.kind === kind)
  const sum = (list: Shelf[], kind: Kind) => list.filter((s) => s.kind === kind).reduce((n, s) => n + s.names.length, 0)
  const count = (kind: Kind) => sum(live, kind)
  const shows = (kind: Kind) => count(kind) > 0 || sum(placed, kind) > 0
  const order = shown.flatMap((s) => s.rows.map((r) => r.session.name))
  const current = selected === null ? null : (rows.get(selected) ?? null)
  const tabStop = current && order.includes(current.session.name) ? current.session.name : order[0]
  const readyNames = of('new')
    .flatMap((s) => s.rows)
    .filter((r) => r.fresh)
    .map((r) => r.session.name)

  const focusCard = (name: string) => {
    const card = lanesRef.current?.querySelector<HTMLElement>(`.card[data-session="${CSS.escape(name)}"]`)
    card?.focus({ preventScroll: true })
    card?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }
  const archive = (name: string, fromKey: boolean) => {
    if (!onArchive) return
    const index = order.indexOf(name)
    onArchive(name)
    setNotice({ name, archived: true, gone: false, selected })
    setSelected(null)
    if (fromKey) refocus.current = index < 0 ? null : (order[index + 1] ?? order[index - 1] ?? null)
    focusUndo.current = !fromKey
  }
  const undo = () => {
    if (!notice || !onRestore) return
    onRestore(notice.name)
    setNotice({ ...notice, archived: false })
    refocus.current = notice.name
    setSelected(notice.selected)
  }
  const listed = notice !== null && rows.has(notice.name)
  useEffect(() => {
    if (!notice?.archived) return
    if (!listed && !notice.gone) setNotice({ ...notice, gone: true })
    else if (listed && notice.gone) setNotice(null)
  }, [notice, listed])
  useEffect(() => {
    if (focusUndo.current) {
      focusUndo.current = false
      undoRef.current?.focus()
    }
    if (refocus.current === null) return
    const name = refocus.current
    refocus.current = null
    focusCard(name)
  })

  const currentName = current?.session.name
  const currentFresh = current?.fresh === true
  useEffect(() => {
    if (detailRef.current) detailRef.current.scrollTop = 0
  }, [currentName])
  useEffect(() => {
    if (!visible || !currentFresh || currentName === undefined) return
    const timer = setTimeout(() => onSeen([currentName]), AUTO_SEEN_MS)
    return () => clearTimeout(timer)
  }, [visible, currentName, currentFresh, onSeen])

  keys.current = (event: KeyboardEvent) => {
    if (!visible || event.metaKey || event.ctrlKey || (event.altKey && event.key !== '#') || ignoredTarget(event.target)) return
    const focused = event.target instanceof Element ? event.target.closest<HTMLElement>('.card') : null
    const onCard = focused !== null
    const from = focused?.dataset.session ?? selected
    const index = from === null || from === undefined ? -1 : order.indexOf(from)
    const target = onCard && from ? rows.get(from) : current
    const arrows = !event.shiftKey && (onCard || event.target === document.body)
    const step = event.key === 'j' || (arrows && event.key === 'ArrowRight') ? 1 : event.key === 'k' || (arrows && event.key === 'ArrowLeft') ? -1 : 0
    if (step !== 0) {
      const next = order[Math.min(order.length - 1, Math.max(0, index + step))]
      if (!next || (onCard && next === from)) return
      if (next === selected) focusCard(next)
      else {
        refocus.current = next
        setSelected(next)
      }
    } else if (event.key === 'Enter' && !event.repeat && target?.session.attachable) {
      if (!onCard && event.target !== document.body) return
      onOpen(target.session.name)
    } else if (event.key === 'e' && target) {
      refocus.current = target.session.name
      onSeen([target.session.name])
    } else if (event.key === '#' && !event.repeat && target && onArchive) {
      if (!onCard && event.target !== document.body && !(event.target instanceof Node && detailRef.current?.contains(event.target))) return
      archive(target.session.name, true)
    } else {
      return
    }
    event.preventDefault()
  }
  useEffect(() => {
    const listener = (event: KeyboardEvent) => keys.current(event)
    document.addEventListener('keydown', listener)
    return () => document.removeEventListener('keydown', listener)
  }, [])

  const models = [...rows.values()].flatMap((r) => (r.insight?.model ? [modelName(r.insight.model)] : []))
  const tally = new Map<string, number>()
  for (const m of models) tally.set(m, (tally.get(m) ?? 0) + 1)
  const usual = [...tally].sort((a, b) => b[1] - a[1])[0]?.[0] ?? ''
  const card = (row: Row, kind: Kind, dense = false) => (
    <Card
      key={row.session.name}
      row={row}
      now={now}
      selected={row.session.name === selected}
      tabbable={row.session.name === tabStop}
      usual={usual}
      dense={dense}
      moved={KIND_OF[row.lane] === kind ? undefined : row.lane}
      onSelect={() => setSelected(row.session.name)}
      onOpen={() => onOpen(row.session.name)}
      onSeen={() => onSeen([row.session.name])}
    />
  )
  const shelf = (kind: Kind) =>
    of(kind).map((s) => {
      const heading = `${id}-${kind}-${s.key || 'other'}`
      const dense = kind === 'parked' || s.key === ''
      const all = opened.has(shelfId(s))
      return (
        <div key={shelfId(s)} className="group">
          <div className="group-head">
            <h3 id={heading} className="group-title">
              {s.label} <span className="lane-count">{s.rows.length}</span>
            </h3>
            {!dense && s.rows.length > SHELF_PEEK ? (
              <button
                type="button"
                className="lane-action"
                aria-expanded={all}
                onClick={() =>
                  setOpened((prev) => {
                    const next = new Set(prev)
                    if (all) next.delete(shelfId(s))
                    else next.add(shelfId(s))
                    return next
                  })
                }
              >
                {all ? 'Show less' : `See all ${s.rows.length}`}
              </button>
            ) : null}
          </div>
          <ul className={dense ? 'rows' : all ? 'cards' : 'cards shelf'} aria-labelledby={heading}>
            {s.rows.map((r) => card(r, kind, dense))}
          </ul>
        </div>
      )
    })
  const artifacts = ledger([...rows.values()].map((r) => ({ name: r.session.name, artifacts: r.insight?.artifacts ?? [] }))).slice(0, 6)
  const recentFiles = [...rows.values()]
    .flatMap((r) => (r.insight?.files ?? []).map((f) => ({ ...f, session: r.session.name, cwd: r.session.path, label: r.session.name })))
    .filter((f) => !f.gone)
    .sort((a, b) => b.at - a.at)
    .slice(0, 8)
  const working = count('working')

  return (
    <section className="overview" aria-label="overview">
      <div
        ref={lanesRef}
        className="lanes"
        {...pin.events}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) pin.rerender()
        }}
      >
        {SECTIONS.map(({ kind, title, empty }) =>
          (kind === 'recent' || kind === 'new') && !shows(kind) ? null : (
            <section key={kind} className={`lane lane-${kind}`} aria-labelledby={`lane-${kind}`}>
              <div className="lane-head">
                <h2 id={`lane-${kind}`} className="lane-title">
                  {title} <span className="lane-count">{count(kind)}</span>
                </h2>
                {kind === 'new' && readyNames.length > 1 ? (
                  <button type="button" className="lane-action" onClick={() => onSeen(readyNames)}>
                    <Icon name="eye" />
                    Mark all seen
                  </button>
                ) : null}
              </div>
              {!shows(kind) ? (
                <p className="lane-empty">
                  {empty}
                  {kind === 'needs' && working > 0 ? ` ${working} agent${working === 1 ? '' : 's'} working.` : ''}
                </p>
              ) : null}
              {kind === 'recent' ? shelf('recent') : <ul className="cards">{of(kind).flatMap((s) => s.rows).map((r) => card(r, kind))}</ul>}
            </section>
          ),
        )}
        {shows('parked') ? (
          <section className="lane lane-parked" aria-labelledby="lane-parked">
            <details open={parkedOpen} onToggle={(e) => setParkedOpen(e.currentTarget.open)}>
              <summary className="parked-toggle">
                <Icon name="next" />
                <h2 id="lane-parked" className="lane-title">
                  Idle over a week <span className="lane-count">{count('parked')}</span>
                </h2>
              </summary>
              {shelf('parked')}
            </details>
          </section>
        ) : null}
      </div>
      <aside ref={detailRef} className="detail" aria-label="session details">
        {current ? (
          <Detail
            row={current}
            now={now}
            onOpen={() => onOpen(current.session.name)}
            onSeen={() => onSeen([current.session.name])}
            onArchive={onArchive ? () => archive(current.session.name, false) : undefined}
            onPick={setPreview}
            related={(related.get(current.session.name) ?? []).flatMap((n) => rows.get(n) ?? [])}
            onRelated={(name) => {
              if (order.includes(name)) refocus.current = name
              else if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
              setSelected(name)
            }}
          />
        ) : (
          <div className="detail-body">
            {notice?.archived && onRestore ? (
              <p className="archive-note">
                <span>{noticeText(notice)}</span>
                <button type="button" className="lane-action" ref={undoRef} aria-label={`Undo archive ${notice.name}`} onClick={undo}>
                  Undo
                </button>
              </p>
            ) : null}
            <h2 className="detail-title">Latest artifacts</h2>
            {selected !== null ? <p className="lane-empty">{selected} has ended.</p> : null}
            {artifacts.length > 0 ? (
              <ArtifactList artifacts={artifacts} now={now} />
            ) : (
              <p className="lane-empty">No pull requests or reviews seen yet.</p>
            )}
            {recentFiles.length > 0 ? (
              <>
                <h2 className="detail-title">Recent files</h2>
                <FileList files={recentFiles} now={now} onPick={setPreview} />
              </>
            ) : null}
            <p className="hint">
              Select a session to see where it stands.{' '}
              <span className="keys">
                <kbd>j</kbd>/<kbd>k</kbd>
              </span>{' '}
              or{' '}
              <span className="keys">
                <kbd>←</kbd>/<kbd>→</kbd>
              </span>{' '}
              move, <kbd>Enter</kbd> opens, <kbd>e</kbd> marks seen, <kbd>#</kbd> archives.
            </p>
          </div>
        )}
      </aside>
      {onArchive ? (
        <p className="visually-hidden" role="status">
          {notice ? noticeText(notice) : ''}
        </p>
      ) : null}
      {preview ? (
        <FilePreview
          key={`${preview.session}${preview.path}`}
          file={preview}
          files={rows.get(preview.session)?.insight?.files ?? []}
          onClose={() => setPreview(null)}
          onDock={
            onDock && rows.get(preview.session)?.session.attachable
              ? (file) => {
                  setPreview(null)
                  onDock(file)
                }
              : undefined
          }
        />
      ) : null}
    </section>
  )
}
