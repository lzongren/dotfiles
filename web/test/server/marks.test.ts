import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { createApp, type App } from '../../server/index.js'
import { archivedLines, MARKS_MAX, mergeMarks, parseMarks, readMarks, recordText } from '../../src/shared/marks.js'

const stubsDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../stubs')

describe('archive and seen marks', () => {
  it('keeps the newest archive or restore per session, the latest seen per name and the earliest first visit', () => {
    const a = parseMarks({ archive: { 'h:copy': { at: 100, on: true }, 'h:fix': { at: 300, on: false } }, seen: { since: 50, sessions: { copy: 10, fix: 40 } } })!
    const b = parseMarks({ archive: { 'h:copy': { at: 200, on: false }, 'h:fix': { at: 250, on: true }, 'h:ci': { at: 5, on: true } }, seen: { since: 70, sessions: { copy: 30, fix: 20, ci: 9 } } })!
    const merged = mergeMarks(a, b)
    expect(merged.archive).toEqual({ 'h:copy': { at: 200, on: false }, 'h:fix': { at: 300, on: false }, 'h:ci': { at: 5, on: true } })
    expect(merged.seen).toEqual({ since: 50, sessions: { copy: 30, fix: 40, ci: 9 } })
    expect(mergeMarks(b, a)).toEqual({ archive: { 'h:copy': { at: 200, on: false }, 'h:fix': { at: 300, on: false }, 'h:ci': { at: 5, on: true } }, seen: { since: 50, sessions: { copy: 30, fix: 40, ci: 9 } } })
  })

  it("reads the browser's old archive map of times as archived entries", () => {
    expect(parseMarks({ archive: { 'h:copy': 1700000000000 } })).toEqual({ archive: { 'h:copy': { at: 1700000000000, on: true } }, seen: null })
  })

  it('drops keys and names that could break a line in a terminal or a file', () => {
    const marks = parseMarks({
      archive: { 'h:ok': { at: 1, on: true }, 'h:bad\tname': { at: 1, on: true }, 'h:esc\u001b[31m': { at: 1, on: true }, nohost: { at: 1, on: true }, 'h:neg': { at: -1, on: true }, 'h:str': { at: '1', on: true } },
      seen: { since: 1, sessions: { ok: 2, 'bad\nname': 3, nan: Number.NaN } },
    })
    expect(Object.keys(marks!.archive)).toEqual(['h:ok'])
    expect(marks!.seen).toEqual({ since: 1, sessions: { ok: 2 } })
  })

  it('drops names with C1 controls or direction overrides, which could spoof text in a menu', () => {
    const bad = ['x\u0085y', 'x\u009b', 'cop\u202ey', 'a\u200fb', 'a\u2066b', 'a\u202ab']
    const marks = parseMarks({
      archive: Object.fromEntries([...bad, 'ok-name'].map((name) => [`h:${name}`, { at: 1, on: true }])),
      seen: { since: 1, sessions: Object.fromEntries([...bad, 'ok-name'].map((name) => [name, 2])) },
    })!
    expect(Object.keys(marks.archive)).toEqual(['h:ok-name'])
    expect(Object.keys(marks.seen!.sessions)).toEqual(['ok-name'])
  })

  it("keeps an archived session's last result, PRs and artifact count, and drops values that are not plain", () => {
    const marks = parseMarks({
      archive: {
        'h:ci': { at: 1, on: true, result: 'PR #201 opened', prs: ['PR #201'], artifacts: 1 },
        'h:fix': { at: 1, on: true, result: 'stopped\u001b[2J', prs: ['PR #184', 'rm -rf', 7], artifacts: -2 },
      },
    })!
    expect(marks.archive['h:ci']).toEqual({ at: 1, on: true, result: 'PR #201 opened', prs: ['PR #201'], artifacts: 1 })
    expect(marks.archive['h:fix']).toEqual({ at: 1, on: true, prs: ['PR #184'] })
  })

  it('keeps a result only when it is an outcome the dashboard writes, so it cannot carry menu bar syntax', () => {
    const results = ['stopped', 'PR #201 opened', 'PR #12, #13 opened', 'stopped | bash=/bin/sh param1=-c', 'PR #1 opened | terminal=false', 'PR #1 opened\u202e', 'shipped', 'PR #x opened']
    const marks = parseMarks({ archive: Object.fromEntries(results.map((result, i) => [`h:s${i}`, { at: 1, on: true, result }])) })!
    expect(Object.values(marks.archive).map((mark) => mark.result ?? null)).toEqual(['stopped', 'PR #201 opened', 'PR #12, #13 opened', null, null, null, null, null])
  })

  it('reads a record as one line, naming each PR once', () => {
    expect(recordText({ at: 1, on: true, result: 'PR #201 opened', prs: ['PR #201', 'PR #20'], artifacts: 3 })).toBe('PR #201 opened · PR #20 · 3 artifacts')
    expect(recordText({ at: 1, on: true, result: 'stopped', prs: [], artifacts: 1 })).toBe('stopped · 1 artifact')
    expect(recordText({ at: 1, on: true, result: 'stopped', artifacts: 0 })).toBe('stopped')
    expect(recordText({ at: 1, on: true })).toBe('')
  })

  it('writes the record after the host and name for the shell surfaces', () => {
    const marks = parseMarks({ archive: { 'h:ci': { at: 1, on: true, result: 'PR #201 opened', prs: ['PR #201'], artifacts: 1 }, 'h:old': { at: 1, on: false, result: 'stopped' } } })!
    expect(archivedLines(marks)).toBe('h\tci\tPR #201 opened · 1 artifact\n')
  })

  it('keeps at most MARKS_MAX of each map, dropping restored rows first, then the oldest', () => {
    const archive = Object.fromEntries(Array.from({ length: MARKS_MAX }, (_, i) => [`h:a${i}`, { at: 1000 + i, on: true }]))
    const restored = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`h:r${i}`, { at: 900000 + i, on: false }]))
    const sessions = Object.fromEntries(Array.from({ length: MARKS_MAX }, (_, i) => [`s${i}`, 1000 + i]))
    const merged = mergeMarks(
      { archive: { ...restored, ...archive }, seen: { since: 1, sessions } },
      { archive: { 'h:new': { at: 999999, on: true } }, seen: { since: 1, sessions: { fresh: 999999 } } },
    )
    expect(Object.keys(merged.archive)).toHaveLength(MARKS_MAX)
    expect(merged.archive['h:new']).toEqual({ at: 999999, on: true })
    expect(Object.keys(merged.archive).filter((key) => key.startsWith('h:r'))).toEqual([])
    expect(merged.archive['h:a0']).toBeUndefined()
    expect(merged.archive['h:a1']).toEqual({ at: 1001, on: true })
    expect(Object.keys(merged.seen!.sessions)).toHaveLength(MARKS_MAX)
    expect(merged.seen!.sessions.fresh).toBe(999999)
    expect(merged.seen!.sessions.s0).toBeUndefined()
  })

  it('reads a stored map over the limit as its newest MARKS_MAX entries, while a request over the limit is still refused', () => {
    const raw = { archive: Object.fromEntries(Array.from({ length: MARKS_MAX + 10 }, (_, i) => [`h:a${i}`, { at: 1 + i, on: true }])) }
    expect(parseMarks(raw)).toBeNull()
    const read = readMarks(raw)!
    expect(Object.keys(read.archive)).toHaveLength(MARKS_MAX)
    expect(read.archive['h:a0']).toBeUndefined()
    expect(read.archive[`h:a${MARKS_MAX + 9}`]).toEqual({ at: MARKS_MAX + 10, on: true })
  })

  it('refuses a body that is not marks', () => {
    expect(parseMarks(null)).toBeNull()
    expect(parseMarks([])).toBeNull()
    expect(parseMarks({ archive: [] })).toBeNull()
  })
})

describe('marks API', () => {
  let app: App
  let root: string
  let stateDir: string

  const start = () => createApp({ port: 0, bin: stubsDir, stateDir, distRoot: path.join(root, 'dist'), version: '0' })

  beforeAll(async () => {
    root = mkdtempSync(path.join(tmpdir(), 'devbox-web-marks.'))
    mkdirSync(path.join(root, 'dist'))
    writeFileSync(path.join(root, 'dist/index.html'), '<html></html>')
    stateDir = path.join(root, 'state')
    app = await start()
  })

  afterAll(async () => {
    await app.close()
    rmSync(root, { recursive: true, force: true })
  })

  const call = (init: { method?: string; body?: unknown; origin?: string; token?: string | null } = {}) =>
    fetch(`${app.url.split('#')[0]}api/marks`, {
      method: init.method ?? 'GET',
      headers: {
        ...(init.token === null ? {} : { Authorization: `Bearer ${init.token ?? app.token}` }),
        ...(init.body === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...(init.origin ? { Origin: init.origin } : {}),
      },
      ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
    })

  it('starts empty', async () => {
    const res = await call()
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ archive: {}, seen: null })
  })

  it('round-trips an archive and seen state, so a second browser reads the same', async () => {
    const posted = await call({ method: 'POST', body: { archive: { 'stub-host:copy': 1700000000000 }, seen: { since: 1699990000, sessions: { copy: 1699999000 } } } })
    expect(posted.status).toBe(200)
    const expected = { archive: { 'stub-host:copy': { at: 1700000000000, on: true } }, seen: { since: 1699990000, sessions: { copy: 1699999000 } } }
    expect(await posted.json()).toEqual(expected)
    const other = await call({ method: 'POST', body: { archive: {}, seen: { since: 1699999999, sessions: {} } } })
    expect(await other.json()).toEqual(expected)
    expect(await (await call()).json()).toEqual(expected)
  })

  it('applies a restore from another browser and keeps it over an older archive', async () => {
    await call({ method: 'POST', body: { archive: { 'stub-host:copy': { at: 1700000001000, on: false } } } })
    const stale = await call({ method: 'POST', body: { archive: { 'stub-host:copy': 1700000000000 } } })
    expect((await stale.json()).archive).toEqual({ 'stub-host:copy': { at: 1700000001000, on: false } })
  })

  it('stores the state as private files in the state dir that outlive a restart', async () => {
    await call({ method: 'POST', body: { archive: { 'stub-host:ci': { at: 1700000002000, on: true } } } })
    for (const name of ['marks.json', 'archived.tsv']) expect(statSync(path.join(stateDir, name)).mode & 0o777).toBe(0o600)
    await app.close()
    expect(existsSync(path.join(stateDir, 'marks.json'))).toBe(true)
    app = await start()
    expect((await (await call()).json()).archive['stub-host:ci']).toEqual({ at: 1700000002000, on: true })
  })

  it('lists only archived sessions, one host and name per line, for the shell surfaces', async () => {
    expect(readFileSync(path.join(stateDir, 'archived.tsv'), 'utf8')).toBe('stub-host\tci\t\n')
  })

  it('writes no menu bar syntax into the shell file, whatever a token holder posts', async () => {
    await call({ method: 'POST', body: { archive: { 'stub-host:menu': { at: 1700000003000, on: true, result: 'stopped | bash=/usr/bin/true terminal=false' } } } })
    const lines = readFileSync(path.join(stateDir, 'archived.tsv'), 'utf8')
    expect(lines).toContain('stub-host\tmenu\t\n')
    expect(lines).not.toContain('|')
  })

  it('reads a damaged state file as empty instead of failing', async () => {
    writeFileSync(path.join(stateDir, 'marks.json'), '{nope', { mode: 0o600 })
    expect(await (await call()).json()).toEqual({ archive: {}, seen: null })
  })

  it('sits behind the token and the Origin check, and refuses a body that is not marks', async () => {
    expect((await call({ token: null })).status).toBe(401)
    expect((await call({ method: 'POST', body: {}, token: 'f'.repeat(64) })).status).toBe(401)
    expect((await call({ method: 'POST', body: { archive: {} }, origin: 'http://evil.example' })).status).toBe(403)
    expect((await call({ method: 'POST', body: [] })).status).toBe(400)
    expect((await call({ method: 'PUT', body: {} })).status).toBe(404)
  })
})

describe('marks store limits', () => {
  let app: App
  let root: string
  let stateDir: string

  beforeAll(async () => {
    root = mkdtempSync(path.join(tmpdir(), 'devbox-web-marks-cap.'))
    mkdirSync(path.join(root, 'dist'))
    writeFileSync(path.join(root, 'dist/index.html'), '<html></html>')
    stateDir = path.join(root, 'state')
    mkdirSync(stateDir, { mode: 0o700 })
    app = await createApp({ port: 0, bin: stubsDir, stateDir, distRoot: path.join(root, 'dist'), version: '0' })
  })

  afterAll(async () => {
    await app.close()
    rmSync(root, { recursive: true, force: true })
  })

  const call = (body?: unknown) =>
    fetch(`${app.url.split('#')[0]}api/marks`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { Authorization: `Bearer ${app.token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    })
  const file = () => path.join(stateDir, 'marks.json')

  it('reads a stored file over the limit as its newest entries, and a new archive keeps them', async () => {
    const archive = Object.fromEntries(Array.from({ length: MARKS_MAX + 100 }, (_, i) => [`stub-host:a${i}`, { at: 1700000000000 + i, on: true }]))
    writeFileSync(file(), JSON.stringify({ archive, seen: { since: 1, sessions: { a1: 5 } } }), { mode: 0o600 })
    const read = await (await call()).json()
    expect(Object.keys(read.archive)).toHaveLength(MARKS_MAX)
    expect(read.seen).toEqual({ since: 1, sessions: { a1: 5 } })
    const posted = await call({ archive: { 'stub-host:alpha': { at: 1800000000000, on: true } } })
    expect(posted.status).toBe(200)
    const stored = JSON.parse(readFileSync(file(), 'utf8'))
    expect(Object.keys(stored.archive)).toHaveLength(MARKS_MAX)
    expect(stored.archive['stub-host:alpha']).toEqual({ at: 1800000000000, on: true })
    expect(stored.archive[`stub-host:a${MARKS_MAX + 99}`]).toBeDefined()
    expect(stored.seen).toEqual({ since: 1, sessions: { a1: 5 } })
  })

  it('moves a damaged file aside, private, before it saves over it', async () => {
    writeFileSync(file(), '{nope', { mode: 0o600 })
    expect((await call({ archive: { 'stub-host:beta': { at: 1800000001000, on: true } } })).status).toBe(200)
    const aside = path.join(stateDir, 'marks.json.damaged')
    expect(readFileSync(aside, 'utf8')).toBe('{nope')
    expect(statSync(aside).mode & 0o777).toBe(0o600)
    expect(JSON.parse(readFileSync(file(), 'utf8')).archive).toEqual({ 'stub-host:beta': { at: 1800000001000, on: true } })
  })
})
