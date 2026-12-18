import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { createApp, type App } from '../../server/index.js'
import { archivedLines, mergeMarks, parseMarks, recordText } from '../../src/shared/marks.js'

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
