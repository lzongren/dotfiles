import { get as httpGet } from 'node:http'
import { existsSync, lstatSync, mkdtempSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, type App } from '../../server/index.js'

const stubsDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../stubs')
const DAY = 24 * 3600 * 1000

function status(app: App, token: string): Promise<number> {
  return new Promise((resolve, reject) => {
    const req = httpGet(
      { host: '127.0.0.1', port: app.port, path: '/api/sessions', headers: { Host: `127.0.0.1:${app.port}`, Authorization: `Bearer ${token}` } },
      (res) => {
        res.resume()
        res.on('end', () => resolve(res.statusCode ?? 0))
      },
    )
    req.on('error', reject)
  })
}

describe('a link that survives a restart', () => {
  let root: string
  let stateDir: string
  let apps: App[]
  const tokenFile = () => path.join(stateDir, 'token.json')
  const start = async () => {
    const app = await createApp({ port: 0, bin: stubsDir, stateDir, distRoot: path.join(root, 'dist'), version: '0' })
    apps.push(app)
    return app
  }
  const restart = async (app: App) => {
    await app.close()
    return start()
  }

  beforeEach(() => {
    root = mkdtempSync(path.join(tmpdir(), 'devbox-kept-token.'))
    stateDir = path.join(root, 'state')
    apps = []
  })

  afterEach(async () => {
    vi.restoreAllMocks()
    for (const app of apps) await app.close()
    rmSync(root, { recursive: true, force: true })
  })

  it('accepts the token from before the restart, so an open tab keeps working', async () => {
    const first = await start()
    const before = first.token
    expect(await status(first, before)).toBe(200)
    const second = await restart(first)
    expect(second.token).toBe(before)
    expect(await status(second, before)).toBe(200)
    expect(await status(second, 'f'.repeat(64))).toBe(401)
  })

  it('keeps the token in a 0600 file inside a 0700 state dir it creates', async () => {
    const app = await start()
    expect(statSync(stateDir).mode & 0o777).toBe(0o700)
    expect(statSync(tokenFile()).mode & 0o777).toBe(0o600)
    expect((JSON.parse(readFileSync(tokenFile(), 'utf8')) as { token: string }).token).toBe(app.token)
    await app.close()
    expect(existsSync(tokenFile())).toBe(true)
    expect(existsSync(path.join(stateDir, 'state.json'))).toBe(false)
  })

  it('mints a fresh token once the kept one is 30 days old', async () => {
    const first = await start()
    const minted = (JSON.parse(readFileSync(tokenFile(), 'utf8')) as { minted: number }).minted
    await first.close()
    vi.spyOn(Date, 'now').mockReturnValue(minted + 29 * DAY)
    const still = await start()
    expect(still.token).toBe(first.token)
    await still.close()
    vi.spyOn(Date, 'now').mockReturnValue(minted + 30 * DAY)
    const rotated = await start()
    expect(rotated.token).not.toBe(first.token)
    expect(rotated.token).toMatch(/^[0-9a-f]{64}$/)
    expect(await status(rotated, first.token)).toBe(401)
  })

  it.each([
    ['readable by others', (token: string) => writeFileSync(path.join(stateDir, 'token.json'), JSON.stringify({ token, minted: Date.now() }), { mode: 0o644 })],
    ['not a token', () => writeFileSync(path.join(stateDir, 'token.json'), JSON.stringify({ token: 'short', minted: Date.now() }), { mode: 0o600 })],
    ['damaged', () => writeFileSync(path.join(stateDir, 'token.json'), '{nope', { mode: 0o600 })],
    ['minted in the future', (token: string) => writeFileSync(path.join(stateDir, 'token.json'), JSON.stringify({ token, minted: Date.now() + DAY }), { mode: 0o600 })],
    [
      'a symlink',
      (token: string) => {
        const elsewhere = path.join(root, 'elsewhere.json')
        writeFileSync(elsewhere, JSON.stringify({ token, minted: Date.now() }), { mode: 0o600 })
        symlinkSync(elsewhere, path.join(stateDir, 'token.json'))
      },
    ],
  ])('replaces a kept token file that is %s with a fresh 0600 one', async (_label, plant) => {
    const first = await start()
    await first.close()
    rmSync(tokenFile())
    plant(first.token)
    const fresh = await start()
    expect(fresh.token).not.toBe(first.token)
    expect(fresh.token).toMatch(/^[0-9a-f]{64}$/)
    expect(lstatSync(tokenFile()).isFile()).toBe(true)
    expect(statSync(tokenFile()).mode & 0o777).toBe(0o600)
  })

  it('never prints the token while starting or stopping', async () => {
    const lines: string[] = []
    for (const method of ['log', 'info', 'warn', 'error'] as const) {
      vi.spyOn(console, method).mockImplementation((...args: unknown[]) => void lines.push(args.map(String).join(' ')))
    }
    const first = await start()
    const second = await restart(first)
    await second.close()
    expect(lines.join('\n')).not.toContain(first.token)
  })
})
