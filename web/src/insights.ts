import type { SeenMarks } from './shared/marks'
import type { AgentInsight, Artifact, Session } from './shared/types'

export type Lane = 'blocked' | 'ready' | 'working' | 'recent' | 'parked'

const KEY = 'devbox.seen'
const PARK_AFTER = 7 * 86400
export const QUIET_AFTER = 600
const FIRST_VISIT_LOOKBACK = 12 * 3600

export function changeMark(session: Session, insight: AgentInsight | undefined): number {
  if (!insight) return session.activityEpoch
  return insight.turnAt ?? insight.since ?? session.activityEpoch
}

export function heardAt(session: Session, insight: AgentInsight | undefined): number {
  return Math.max(session.activityEpoch, changeMark(session, insight))
}

export function isFresh(session: Session, insight: AgentInsight | undefined, seenAt: number): boolean {
  if (insight && insight.state !== 'unknown')
    return (insight.state === 'ready' || insight.state === 'error') && changeMark(session, insight) > seenAt
  return session.bell && session.activityEpoch > seenAt
}

const ASKS_YOU = /\b(?:blocked|waiting|stuck) (?:on|for) (?:you|your)\b|\bneeds? (?:you|your)\b|\b(?:allow|approve) `?Bash\(|\/goal clear/i

export function asksYou(insight: AgentInsight | undefined, nowMs: number): boolean {
  if (!insight?.summary || insight.state === 'waiting') return false
  const said = insight.summaryAt ?? insight.turnAt ?? 0
  return Math.floor(nowMs / 1000) - (insight.turnAt ?? said) < PARK_AFTER && (insight.askAt ?? 0) <= said && ASKS_YOU.test(insight.summary)
}

export function laneOf(session: Session, insight: AgentInsight | undefined, seenAt: number, nowMs: number): Lane {
  if (insight?.state === 'waiting' || asksYou(insight, nowMs)) return 'blocked'
  if (insight?.state === 'working') return 'working'
  if (Math.floor(nowMs / 1000) - changeMark(session, insight) >= PARK_AFTER) return 'parked'
  if (insight?.state === 'error') return 'blocked'
  if (!isFresh(session, insight, seenAt)) return 'recent'
  return insight?.state === 'ready' ? 'ready' : 'blocked'
}

interface Stored {
  since: number
  sessions: Record<string, number>
}

let memory: Stored | null = null

function read(nowMs: number): Stored {
  if (memory) return memory
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? 'null') as Stored | null
    if (raw && typeof raw.since === 'number' && raw.sessions && typeof raw.sessions === 'object') return raw
  } catch {
    void 0
  }
  const fresh = { since: Math.floor(nowMs / 1000) - FIRST_VISIT_LOOKBACK, sessions: {} }
  write(fresh)
  return fresh
}

function write(stored: Stored): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(stored))
    memory = null
  } catch {
    memory = stored
  }
}

export function loadSeen(nowMs: number): { seenAt(name: string): number } {
  const stored = read(nowMs)
  return { seenAt: (name) => stored.sessions[name] ?? stored.since }
}

export function markSeen(names: string[], mark: (name: string) => number, nowMs: number): void {
  const stored = read(nowMs)
  for (const name of names) stored.sessions[name] = Math.max(stored.sessions[name] ?? 0, mark(name))
  write(stored)
}

export function seenMarks(nowMs: number): SeenMarks {
  const stored = read(nowMs)
  return { since: stored.since, sessions: { ...stored.sessions } }
}

export function adoptSeen(seen: SeenMarks): void {
  write({ since: seen.since, sessions: { ...seen.sessions } })
}

export function projectOf(path: string): string {
  const home = /^(?:\/local)?\/home\/[^/]+|^\/Users\/[^/]+/.exec(path)
  if (!home) return `/${path.split('/').filter(Boolean)[0] ?? ''}`
  return path.slice(home[0].length).split('/').filter(Boolean)[0] ?? '~'
}

export function artifactName(artifact: Pick<Artifact, 'label' | 'url'>): string {
  const pull = /\/pull\/(\d+)/.exec(artifact.url)
  if (pull) return `PR #${pull[1]}`
  const last = artifact.url.split(/[/?#]/).filter(Boolean).pop() ?? artifact.label
  return /^\d+$/.test(last) ? `${artifact.label} ${last}` : last
}

export function outcomeOf(insight: AgentInsight | undefined, lane: Lane): string {
  if (insight?.state !== 'ready' || (lane !== 'ready' && lane !== 'recent')) return ''
  const start = insight.askAt
  const opened = insight.artifacts
    .filter((a) => start !== undefined && a.action === 'created' && a.first >= start && /\/pull\/\d+/.test(a.url))
    .sort((a, b) => a.first - b.first)
    .map((a) => artifactName(a).replace(/^PR /, ''))
  return opened.length ? `PR ${opened.join(', ')} opened` : 'stopped'
}

function named(summary: string, artifact: Artifact): boolean {
  const pull = /\/pull\/(\d+)/.exec(artifact.url)
  if (pull) return new RegExp(`(?:PR\\s*#?|#)${pull[1]}\\b`).test(summary)
  return summary.includes(artifactName(artifact)) || summary.includes(artifact.url)
}

export function rankArtifacts(artifacts: Artifact[], summary = ''): Array<Artifact & { key: boolean }> {
  return artifacts
    .map((a) => ({ ...a, key: named(summary, a) }))
    .sort((a, b) => Number(b.key) - Number(a.key) || Number(b.said) - Number(a.said) || b.hits - a.hits || b.at - a.at)
}

const ARTIFACTS_SHOWN = 15

export function shownArtifacts(insight: AgentInsight | undefined): Array<Artifact & { key: boolean }> {
  return rankArtifacts(insight?.artifacts ?? [], insight?.summary).slice(0, ARTIFACTS_SHOWN)
}

export function openableCount(insight: AgentInsight): number {
  return Math.min(insight.artifacts.length, ARTIFACTS_SHOWN) + (insight.files ?? []).filter((f) => !f.gone).length
}

export function displayTitle(paneHeadline: string, insight: AgentInsight | undefined): string {
  const hosts = (text: string) =>
    text.replace(/https?:\/\/([^/\s,;)]+)([^\s,;)]*)/g, (_, host: string, path: string) => {
      const parts = path.split(/[?#]/)[0].split('/').filter(Boolean)
      const last = parts.at(-1) ?? ''
      return last && last.length <= 16 ? `${host}/${parts.length > 1 ? '…/' : ''}${last}` : host
    })
  if (insight?.title) return hosts(insight.title)
  if (paneHeadline) return hosts(paneHeadline)
  const ask = [insight?.firstAsk, insight?.ask]
    .map((text) => hosts((text ?? '').replace(/^\/[\w:-]+\s*/, '')).trim())
    .find((text) => text !== '') ?? ''
  return ask.length > 80 ? `${ask.slice(0, 79)}…` : ask
}

export function ledger(
  rows: Array<{ name: string; artifacts: Artifact[] }>,
  limit = 12,
  perSession = 3,
): Array<Artifact & { session: string }> {
  return rows
    .flatMap((r) =>
      r.artifacts
        .filter((a) => a.said)
        .sort((a, b) => b.first - a.first)
        .slice(0, perSession)
        .map((a) => ({ ...a, session: r.name })),
    )
    .sort((a, b) => b.first - a.first)
    .slice(0, limit)
}

export function plain(text: string): string {
  const bare = /^\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+$/gm
  const table = /\|\s*:?-{3,}:?\s*\|/.test(text) || /^\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+$/m.test(text)
  const flat = table ? text.replace(bare, ' ').replace(/(\|\s*:?-{3,}:?\s*)+\|?/g, ' ').replace(/\s*\|\s*/g, ' ') : text
  return flat
    .split(/(`[^`]+`)/)
    .map((part, i) => (i % 2 ? part.slice(1, -1) : part.replace(/\*\*(.+?)\*\*/g, '$1')))
    .join('')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

export function modelName(model: string): string {
  return model.replace(/^claude-/, '').replace(/-\d{8}$/, '')
}
