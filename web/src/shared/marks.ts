import { isValidHost } from './validate.js'

export interface ArchiveMark {
  at: number
  on: boolean
  result?: string
  prs?: string[]
  artifacts?: number
}

export interface SeenMarks {
  since: number
  sessions: Record<string, number>
}

export interface Marks {
  archive: Record<string, ArchiveMark>
  seen: SeenMarks | null
}

export const MARKS_MAX = 5000

const NAME = /^[^\u0000-\u001f\u007f-\u009f\u200e\u200f\u202a-\u202e\u2066-\u2069:]{1,128}$/
const RESULT = /^(stopped|PR #\d{1,9}(, #\d{1,9}){0,19} opened)$/
const PR = /^PR #\d{1,9}$/

function stamp(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function splitKey(key: string): { host: string; name: string } | null {
  const i = key.lastIndexOf(':')
  const host = key.slice(0, i)
  const name = key.slice(i + 1)
  return i > 0 && isValidHost(host) && NAME.test(name) ? { host, name } : null
}

function archiveMark(value: unknown): ArchiveMark | null {
  if (stamp(value)) return { at: value, on: true }
  if (!record(value) || !stamp(value.at) || typeof value.on !== 'boolean') return null
  const mark: ArchiveMark = { at: value.at, on: value.on }
  if (typeof value.result === 'string' && RESULT.test(value.result)) mark.result = value.result
  const prs = Array.isArray(value.prs) ? value.prs.filter((pr): pr is string => typeof pr === 'string' && PR.test(pr)).slice(0, 20) : []
  if (prs.length) mark.prs = prs
  if (Number.isInteger(value.artifacts) && (value.artifacts as number) >= 0 && (value.artifacts as number) <= 100000) mark.artifacts = value.artifacts as number
  return mark
}

export function recordText(mark: ArchiveMark): string {
  const result = mark.result ?? ''
  const prs = (mark.prs ?? []).filter((pr) => !new RegExp(`#${pr.slice(4)}\\b`).test(result))
  const count = mark.artifacts ? `${mark.artifacts} artifact${mark.artifacts === 1 ? '' : 's'}` : ''
  return [result, ...prs, count].filter(Boolean).join(' · ')
}

export function parseMarks(raw: unknown, limit = MARKS_MAX): Marks | null {
  if (!record(raw)) return null
  const archive: Record<string, ArchiveMark> = {}
  if (raw.archive !== undefined) {
    if (!record(raw.archive) || Object.keys(raw.archive).length > limit) return null
    for (const [key, value] of Object.entries(raw.archive)) {
      const mark = archiveMark(value)
      if (mark && splitKey(key)) archive[key] = mark
    }
  }
  let seen: SeenMarks | null = null
  if (record(raw.seen) && stamp(raw.seen.since) && record(raw.seen.sessions)) {
    if (Object.keys(raw.seen.sessions).length > limit) return null
    const sessions: Record<string, number> = {}
    for (const [name, at] of Object.entries(raw.seen.sessions)) if (NAME.test(name) && stamp(at)) sessions[name] = at
    seen = { since: raw.seen.since, sessions }
  }
  return { archive, seen }
}

export function capMarks(marks: Marks): Marks {
  const keys = Object.keys(marks.archive)
  const archive =
    keys.length <= MARKS_MAX
      ? marks.archive
      : Object.fromEntries(
          Object.entries(marks.archive)
            .sort(([, a], [, b]) => Number(b.on) - Number(a.on) || b.at - a.at)
            .slice(0, MARKS_MAX),
        )
  if (!marks.seen || Object.keys(marks.seen.sessions).length <= MARKS_MAX) return { archive, seen: marks.seen }
  const sessions = Object.fromEntries(
    Object.entries(marks.seen.sessions)
      .sort(([, a], [, b]) => b - a)
      .slice(0, MARKS_MAX),
  )
  return { archive, seen: { since: marks.seen.since, sessions } }
}

export function readMarks(raw: unknown): Marks | null {
  const marks = parseMarks(raw, Infinity)
  return marks && capMarks(marks)
}

export function mergeMarks(base: Marks, incoming: Marks): Marks {
  const archive = { ...base.archive }
  for (const [key, mark] of Object.entries(incoming.archive)) if (!archive[key] || mark.at > archive[key].at) archive[key] = mark
  if (!base.seen || !incoming.seen) return capMarks({ archive, seen: base.seen ?? incoming.seen })
  const sessions = { ...base.seen.sessions }
  for (const [name, at] of Object.entries(incoming.seen.sessions)) sessions[name] = Math.max(sessions[name] ?? 0, at)
  return capMarks({ archive, seen: { since: Math.min(base.seen.since, incoming.seen.since), sessions } })
}

export function archivedLines(marks: Marks): string {
  return Object.entries(marks.archive)
    .filter(([, mark]) => mark.on)
    .map(([key, mark]) => {
      const { host, name } = splitKey(key)!
      return `${host}\t${name}\t${recordText(mark)}\n`
    })
    .join('')
}
