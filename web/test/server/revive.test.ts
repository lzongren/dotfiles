import { spawnSync } from 'node:child_process'
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { createApp, type App } from '../../server/index.js'
import { AGENT_COMMANDS, reviveScript } from '../../server/revive.js'

const here = path.dirname(fileURLToPath(import.meta.url))
const stubsDir = path.resolve(here, '../stubs')

describe('the script that starts an ended session again on the host', () => {
  let dir: string
  beforeAll(() => {
    dir = mkdtempSync(path.join(tmpdir(), 'devbox-revive.'))
    mkdirSync(path.join(dir, 'bin'))
    mkdirSync(path.join(dir, 'work dir'))
    writeFileSync(path.join(dir, 'bin/tmux'), `#!/bin/sh\nprintf '%s\\n' "$@" >>"${dir}/argv"; echo -- >>"${dir}/argv"\ncase "$1" in\n  list-sessions) exit \${LIST:-0} ;;\n  has-session) exit \${HAS:-1} ;;\nesac\n`)
    chmodSync(path.join(dir, 'bin/tmux'), 0o755)
  })
  afterAll(() => rmSync(dir, { recursive: true, force: true }))

  const run = (name: string, folder: string, agent: 'cc' | 'codex' | 'shell', env: Record<string, string> = {}) => {
    rmSync(path.join(dir, 'argv'), { force: true })
    const out = spawnSync('python3', ['-I', '-'], { input: reviveScript(name, folder, agent), env: { ...process.env, PATH: `${dir}/bin:${process.env.PATH}`, ...env }, encoding: 'utf8' })
    const calls = (() => {
      try {
        return readFileSync(path.join(dir, 'argv'), 'utf8').split('--\n').filter(Boolean).map((c) => c.trimEnd().split('\n'))
      } catch {
        return []
      }
    })()
    return { out: out.stdout.trim(), calls }
  }

  it('starts the session in its folder with the agent picking up its last conversation, passing every value as its own argument', () => {
    const { out, calls } = run("1124_x; rm -rf ~", path.join(dir, 'work dir'), 'cc')
    expect(out).toBe('created')
    expect(calls.at(-1)).toEqual(['new-session', '-d', '-s', "1124_x; rm -rf ~", '-c', path.join(dir, 'work dir'), AGENT_COMMANDS.cc])
  })

  it('leaves a session that exists alone, and starts a shell session with no command', () => {
    expect(run('api', path.join(dir, 'work dir'), 'cc', { HAS: '0' })).toEqual({ out: 'exists', calls: [['list-sessions'], ['has-session', '-t', '=api']] })
    expect(run('sh', path.join(dir, 'work dir'), 'shell').calls.at(-1)).toEqual(['new-session', '-d', '-s', 'sh', '-c', path.join(dir, 'work dir')])
  })

  it("doesn't start tmux when it isn't running, so the host's saved sessions can still be restored, and doesn't start a session in a folder that is gone", () => {
    expect(run('api', path.join(dir, 'work dir'), 'cc', { LIST: '1' })).toEqual({ out: 'noserver', calls: [['list-sessions']] })
    expect(run('api', path.join(dir, 'missing'), 'cc').out).toBe('gone')
  })

  it('runs the same agent commands as devbox --cc and --codex', () => {
    const devbox = readFileSync(path.resolve(here, '../../../bin/devbox'), 'utf8')
    expect(devbox).toContain(`printf '%s' '${AGENT_COMMANDS.cc}'`)
    expect(devbox).toContain(`printf '%s' '${AGENT_COMMANDS.codex}'`)
  })
})

describe('POST /api/sessions/revive', () => {
  let app: App
  let root: string
  const savedPath = process.env.PATH

  beforeAll(async () => {
    root = mkdtempSync(path.join(tmpdir(), 'devbox-web-revive.'))
    mkdirSync(path.join(root, 'dist'))
    mkdirSync(path.join(root, 'probe'))
    writeFileSync(path.join(root, 'dist/index.html'), '<html></html>')
    writeFileSync(path.join(root, 'probe/agent-probe.py'), 'print("probe body")\n')
    process.env.PATH = `${path.join(stubsDir, 'ssh-bin')}:${savedPath}`
    app = await createApp({ port: 0, bin: stubsDir, stateDir: path.join(root, 'state'), distRoot: path.join(root, 'dist'), version: '0' })
  })

  afterAll(async () => {
    await app.close()
    process.env.PATH = savedPath
    delete process.env.SSH_STUB_REVIVE
    rmSync(root, { recursive: true, force: true })
  })

  const post = (body: object, auth = true) =>
    fetch(`${app.url.split('#')[0]}api/sessions/revive`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Origin: app.url.split('/#')[0], ...(auth ? { Authorization: `Bearer ${app.token}` } : {}) },
      body: JSON.stringify(body),
    })
  const ok = { name: '1124_x', path: '/home/me/work/1124_x', agent: 'cc' }

  it('starts an ended session again and says whether it had to', async () => {
    process.env.SSH_STUB_REVIVE = 'created'
    expect([(await post(ok)).status, await (await post(ok)).json()]).toEqual([201, { name: '1124_x', state: 'created' }])
    process.env.SSH_STUB_REVIVE = 'exists'
    expect((await post(ok)).status).toBe(200)
  })

  it('says why it could not', async () => {
    process.env.SSH_STUB_REVIVE = 'gone'
    expect(await (await post(ok)).json()).toMatchObject({ error: 'folder_gone' })
    process.env.SSH_STUB_REVIVE = 'noserver'
    const res = await post(ok)
    expect([res.status, ((await res.json()) as { message: string }).message]).toEqual([409, "tmux isn't running on the host · restore your sessions there first"])
  })

  it('takes only a session name, an absolute one-line path and a known agent, and needs the token', async () => {
    for (const bad of [{ ...ok, name: 'a b' }, { ...ok, path: 'work/x' }, { ...ok, path: '/x\ny' }, { ...ok, agent: 'vim' }]) expect((await post(bad)).status).toBe(400)
    expect((await post(ok, false)).status).toBe(401)
  })
})
