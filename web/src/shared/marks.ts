import { isValidHost } from './validate.js'

export interface ArchiveMark {
  at: number
  on: boolean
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

const NAME = /^[^\u0000-\u001f\u007f:]{1,128}$/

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
  return { at: value.at, on: value.on }
}

export function parseMarks(raw: unknown): Marks | null {
  if (!record(raw)) return null
  const archive: Record<string, ArchiveMark> = {}
  if (raw.archive !== undefined) {
    if (!record(raw.archive) || Object.keys(raw.archive).length > MARKS_MAX) return null
    for (const [key, value] of Object.entries(raw.archive)) {
      const mark = archiveMark(value)
      if (mark && splitKey(key)) archive[key] = mark
    }
  }
  let seen: SeenMarks | null = null
  if (record(raw.seen) && stamp(raw.seen.since) && record(raw.seen.sessions)) {
    if (Object.keys(raw.seen.sessions).length > MARKS_MAX) return null
    const sessions: Record<string, number> = {}
    for (const [name, at] of Object.entries(raw.seen.sessions)) if (NAME.test(name) && stamp(at)) sessions[name] = at
    seen = { since: raw.seen.since, sessions }
  }
  return { archive, seen }
}

export function mergeMarks(base: Marks, incoming: Marks): Marks {
  const archive = { ...base.archive }
  for (const [key, mark] of Object.entries(incoming.archive)) if (!archive[key] || mark.at > archive[key].at) archive[key] = mark
  if (!base.seen || !incoming.seen) return { archive, seen: base.seen ?? incoming.seen }
  const sessions = { ...base.seen.sessions }
  for (const [name, at] of Object.entries(incoming.seen.sessions)) sessions[name] = Math.max(sessions[name] ?? 0, at)
  return { archive, seen: { since: Math.min(base.seen.since, incoming.seen.since), sessions } }
}

export function archivedLines(marks: Marks): string {
  return Object.entries(marks.archive)
    .filter(([, mark]) => mark.on)
    .map(([key]) => {
      const { host, name } = splitKey(key)!
      return `${host}\t${name}\t\n`
    })
    .join('')
}
