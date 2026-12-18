import { act, fireEvent, render, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from 'vitest'

vi.mock('../../src/components/Terminal', () => ({
  TerminalPane: ({ name, side, onRevive }: { name: string; side?: ReactNode; onRevive?: () => Promise<string | null> }) => (
    <div data-testid={`term-${name}`}>
      {side}
      <button type="button" onClick={() => void onRevive?.().then((problem) => document.body.setAttribute('data-revived', problem ?? 'ok'))}>
        revive {name}
      </button>
    </div>
  ),
}))

vi.mock('../../src/components/WorkspacePalette', () => ({
  WorkspacePalette: ({ onOpen }: { onOpen: (name: string) => void }) => (
    <button type="button" data-testid="palette" onClick={() => onOpen('from-palette')}>
      palette
    </button>
  ),
}))

import { App } from '../../src/App'
import { initToken } from '../../src/token'
import type { AgentInsight, Session, SessionsResponse } from '../../src/shared/types'
import { mergeMarks, parseMarks, type Marks } from '../../src/shared/marks'

const NOW_EPOCH = 1800000000
const realTimeout = globalThis.setTimeout

function session(overrides: Partial<Session>): Session {
  return {
    name: 'main',
    attached: false,
    clients: 0,
    activityEpoch: NOW_EPOCH - 30,
    bell: false,
    cmd: 'zsh',
    title: '',
    path: '/home/me',
    attachable: true,
    ...overrides,
  }
}

const ROWS: Session[] = [
  session({ name: 'cc-demo', activityEpoch: NOW_EPOCH - 10, title: '✳ Fix the flaky retry test', cmd: 'claude' }),
  session({ name: 'api', activityEpoch: NOW_EPOCH - 20 }),
  session({ name: 'main', activityEpoch: NOW_EPOCH - 40 }),
]

function response(body: object, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function okBody(sessions: Session[]): SessionsResponse {
  return { host: 'stub-host', fetchedAt: Date.now(), sessions }
}

type FetchMock = Mock<(url: string, init: RequestInit) => Promise<Response>>

let fetchMock: FetchMock
let insightsMock: FetchMock
let marksMock: FetchMock

function marksServer(start: Marks = { archive: {}, seen: null }) {
  const box = { marks: start, posts: [] as Marks[] }
  marksMock.mockImplementation(async (_url, init) => {
    if (init?.method === 'POST') {
      const incoming = parseMarks(JSON.parse(String(init.body)))!
      box.posts.push(incoming)
      box.marks = mergeMarks(box.marks, incoming)
    }
    return response(box.marks)
  })
  return box
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: false })
  vi.setSystemTime(NOW_EPOCH * 1000)
  sessionStorage.setItem('devbox-web-token', 'tok')
  history.replaceState(null, '', '/#t=tok')
  initToken()
  localStorage.clear()
  fetchMock = vi.fn()
  insightsMock = vi.fn(async () => response({ fetchedAt: Date.now(), agents: [] }))
  marksMock = vi.fn(async () => response({ error: 'not_found', message: 'no such endpoint' }, 404))
  vi.stubGlobal('fetch', async (url: string, init: RequestInit) =>
    url === '/api/theme'
      ? response({ ghostty: null })
      : url === '/api/notes'
        ? response({ days: [] })
        : url.startsWith('/api/notes/')
          ? response({ day: url.slice(11), text: '' })
          : url === '/api/insights'
            ? insightsMock(url, init)
            : url === '/api/marks'
              ? marksMock(url, init)
              : fetchMock(url, init),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
  sessionStorage.clear()
})

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
}

const sidebar = () => within(screen.getByRole('navigation', { name: 'sessions' }))
const status = Object.assign(() => screen.getByRole('region', { name: 'connection status' }), {
  query: () => screen.queryByRole('region', { name: 'connection status' }),
})

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

describe('App', () => {
  it('shows a loading state before the first response', () => {
    fetchMock.mockImplementation(() => new Promise(() => undefined))
    render(<App />)
    expect(screen.getByText('Loading sessions…')).toBeInTheDocument()
  })

  it('lays out a sidebar of sessions beside the overview', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    expect(screen.getByRole('heading', { name: /devbox/ })).toHaveTextContent('stub-host')
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
    expect(screen.getByRole('region', { name: 'overview' })).toBeVisible()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/sessions',
      expect.objectContaining({ headers: { Authorization: 'Bearer tok' } }),
    )
  })

  it('opens a terminal tab from the sidebar and marks that session current', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    fireEvent.click(sidebar().getByRole('button', { name: /cc-demo/ }))
    expect(screen.getByTestId('term-cc-demo')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'cc-demo' })).toHaveAttribute('aria-selected', 'true')
    expect(sidebar().getByRole('button', { name: /cc-demo/ })).toHaveAttribute('aria-current', 'true')
  })

  it('opening from the palette opens a terminal tab', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    fireEvent.click(screen.getByTestId('palette'))
    expect(screen.getByTestId('term-from-palette')).toBeInTheDocument()
  })

  it('closing the active tab activates its neighbour instead of showing nothing', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    fireEvent.click(sidebar().getByRole('button', { name: /cc-demo/ }))
    fireEvent.click(sidebar().getByRole('button', { name: /api/ }))
    fireEvent.click(sidebar().getByRole('button', { name: /main/ }))
    fireEvent.click(screen.getByTitle('Close main'))
    expect(screen.getByRole('tab', { name: 'api' })).toHaveAttribute('aria-selected', 'true')
    fireEvent.click(screen.getByTitle('Close cc-demo'))
    expect(screen.getByRole('tab', { name: 'api' })).toHaveAttribute('aria-selected', 'true')
    fireEvent.click(screen.getByTitle('Close api'))
    expect(screen.queryByRole('tab')).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'overview' })).toBeVisible()
  })

  it('shows what each agent is doing and opens a session from its details', async () => {
    const waiting: AgentInsight = {
      session: 'cc-demo',
      agent: 'claude',
      state: 'waiting',
      waitingFor: 'permission prompt',
      since: NOW_EPOCH - 120,
      title: 'Fix flaky retry test',
      summary: 'Fix is up as PR 31; waiting on CI.',
      artifacts: [
        { label: 'PR', url: 'https://github.com/o/r/pull/31', at: NOW_EPOCH - 200, first: NOW_EPOCH - 300, hits: 2, said: true, action: 'created' },
      ],
      commits: 1,
    }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    render(<App />)
    await flush()
    expect(sidebar().getByRole('button', { name: /cc-demo/ })).toHaveTextContent('Permission prompt')
    const needs = within(screen.getByRole('region', { name: /Needs you/ }))
    fireEvent.click(needs.getByRole('button', { name: /Fix flaky retry test/ }))
    const details = within(screen.getByRole('article', { name: 'cc-demo details' }))
    expect(details.getByText('Fix is up as PR 31; waiting on CI.', { exact: false })).toBeInTheDocument()
    expect(details.getByRole('link', { name: /^PR #31/ })).toHaveAttribute('href', 'https://github.com/o/r/pull/31')
    fireEvent.click(details.getByRole('button', { name: 'Open terminal' }))
    expect(screen.getByTestId('term-cc-demo')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'overview', hidden: true })).not.toBeVisible()
  })

  it('opens a file from the overview beside its terminal', async () => {
    const ready: AgentInsight = {
      session: 'cc-demo',
      agent: 'claude',
      state: 'ready',
      title: 'Fix flaky retry test',
      artifacts: [],
      commits: 0,
      files: [{ path: '/home/me/plan.md', action: 'created', at: NOW_EPOCH - 60, count: 1, gone: false }],
    }
    fetchMock.mockImplementation(async (url: string) =>
      url.startsWith('/api/file')
        ? response({ path: '/home/me/plan.md', size: 6, mtime: NOW_EPOCH - 60, kind: 'text', text: '# Plan', truncated: false })
        : response(okBody(ROWS)),
    )
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [ready] }))
    render(<App />)
    await flush()
    fireEvent.click(within(screen.getByRole('complementary', { name: 'session details' })).getByRole('button', { name: 'plan.md' }))
    await flush()
    fireEvent.click(within(screen.getByRole('dialog', { name: 'plan.md' })).getByRole('button', { name: 'Open beside terminal' }))
    await flush()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('tab', { selected: true })).toHaveTextContent('cc-demo')
    expect(within(screen.getByTestId('term-cc-demo')).getByRole('complementary', { name: 'plan.md' })).toBeInTheDocument()
  })

  it('counts a turn that finished while you watched it in the terminal as seen', async () => {
    const turn = (turnAt: number): AgentInsight => ({ session: 'cc-demo', agent: 'claude', state: 'ready', turnAt, title: 'Fix it', artifacts: [], commits: 0 })
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementationOnce(async () => response({ fetchedAt: Date.now(), agents: [turn(NOW_EPOCH - 60)] }))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [turn(NOW_EPOCH - 5)] }))
    render(<App />)
    await flush()
    expect(within(screen.getByRole('region', { name: /New since you looked/ })).getByRole('button', { name: 'Fix it stopped' })).toBeInTheDocument()
    fireEvent.click(sidebar().getByRole('button', { name: /cc-demo/ }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15100)
    })
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }))
    expect(screen.queryByRole('region', { name: /New since you looked/ })).toBeNull()
  })

  it('keeps the overview usable when agent details fail, and says so', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ error: 'insights_failed', message: 'python3 is not installed on the remote host' }, 500))
    render(<App />)
    await flush()
    expect(status()).toHaveTextContent('Agent details unavailable')
    expect(status()).toHaveTextContent('Needs you and Working may be missing some')
    expect(status()).toHaveTextContent('Last error: python3 is not installed on the remote host')
    expect(status()).toHaveTextContent('Retrying in 15s')
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
  })

  it('says agent details are out of date while it still shows the last ones', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix it', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementationOnce(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    insightsMock.mockImplementation(async () => response({ error: 'insights_failed', message: 'agent probe failed' }, 500))
    render(<App />)
    await flush()
    expect(status.query()).toBeNull()
    await advance(15100)
    expect(status()).toHaveTextContent('Agent details as of 15s ago')
    expect(status()).toHaveTextContent('The last update failed.')
    expect(within(screen.getByRole('region', { name: /Needs you/ })).getByRole('button', { name: 'Fix it' })).toBeInTheDocument()
  })

  it('stops showing agent states it has not confirmed for a minute', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix it', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementationOnce(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    insightsMock.mockImplementation(async () => response({ error: 'insights_failed', message: 'agent probe failed' }, 500))
    render(<App />)
    await flush()
    const blocked = () => within(screen.getByRole('region', { name: /Needs you/ })).queryByRole('button', { name: 'Fix it' })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15100)
    })
    expect(blocked()).toBeInTheDocument()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60000)
    })
    expect(blocked()).toBeNull()
  })

  it('resizes the sidebar from the keyboard, remembers the width, and resets on double-click', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    const handle = screen.getByRole('separator', { name: 'Resize sessions sidebar' })
    const width = () => document.querySelector<HTMLElement>('.app')?.style.getPropertyValue('--sidebar-w')
    expect(handle).toHaveAttribute('aria-valuenow', '320')
    fireEvent.keyDown(handle, { key: 'ArrowRight' })
    expect(width()).toBe('336px')
    expect(localStorage.getItem('devbox.sidebar')).toBe('336')
    fireEvent.doubleClick(handle)
    expect(handle).toHaveAttribute('aria-valuenow', '320')
  })

  it('archives a session from the sidebar so it leaves the overview and the tab count, and keeps it archived after a reload', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    const { unmount } = render(<App />)
    await flush()
    expect(document.title).toBe('(1!) stub-host · devbox')
    fireEvent.contextMenu(sidebar().getByRole('button', { name: /^cc-demo/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Archive cc-demo' }))
    await flush()
    expect(document.title).toBe('stub-host · devbox')
    expect(screen.getByRole('region', { name: 'overview' })).not.toHaveTextContent('Fix flaky retry test')
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toHaveTextContent('1 needs you')
    unmount()
    render(<App />)
    await flush()
    expect(sidebar().queryByRole('button', { name: /^cc-demo/ })).toBeNull()
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
  })

  it("imports this browser's archive and seen maps into the server the first time it reaches it", async () => {
    const box = marksServer()
    localStorage.setItem('devbox.archived', JSON.stringify({ 'stub-host:api': NOW_EPOCH * 1000 - 5000 }))
    localStorage.setItem('devbox.seen', JSON.stringify({ since: NOW_EPOCH - 9000, sessions: { main: NOW_EPOCH - 100 } }))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    expect(box.marks).toEqual({ archive: { 'stub-host:api': { at: NOW_EPOCH * 1000 - 5000, on: true } }, seen: { since: NOW_EPOCH - 9000, sessions: { main: NOW_EPOCH - 100 } } })
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
  })

  it('keeps and sends the newest entries when this browser holds more than the server takes', async () => {
    const box = marksServer()
    const old = Object.fromEntries(Array.from({ length: 5010 }, (_, i) => [`stub-host:gone${i}`, { at: 1000 + i, on: false }]))
    localStorage.setItem('devbox.archived', JSON.stringify({ ...old, 'stub-host:api': { at: NOW_EPOCH * 1000 - 5000, on: true } }))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    expect(box.posts).toHaveLength(1)
    expect(Object.keys(box.posts[0].archive)).toHaveLength(5000)
    expect(box.marks.archive['stub-host:api']).toEqual({ at: NOW_EPOCH * 1000 - 5000, on: true })
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
  })

  it('shows what another browser archived and restored, with nothing in this browser', async () => {
    const box = marksServer({ archive: { 'stub-host:api': { at: NOW_EPOCH * 1000 - 5000, on: true } }, seen: { since: NOW_EPOCH - 9000, sessions: {} } })
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    expect(sidebar().queryByRole('button', { name: /^api/ })).toBeNull()
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
    box.marks = mergeMarks(box.marks, { archive: { 'stub-host:api': { at: NOW_EPOCH * 1000, on: false }, 'stub-host:main': { at: NOW_EPOCH * 1000, on: true } }, seen: null })
    await advance(5000)
    expect(sidebar().getByRole('button', { name: /^api/ })).toBeInTheDocument()
    expect(sidebar().queryByRole('button', { name: /^main/ })).toBeNull()
  })

  it('shares what you have seen, so a second browser does not show it as new', async () => {
    const done: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'ready', turnAt: NOW_EPOCH - 60, title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    marksServer({ archive: {}, seen: { since: NOW_EPOCH - 9000, sessions: { 'cc-demo': NOW_EPOCH - 60 } } })
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [done] }))
    render(<App />)
    await flush()
    await flush()
    expect(sidebar().queryByRole('group', { name: /^New since you looked/ })).toBeNull()
    expect(document.title).toBe('stub-host · devbox')
  })

  it('keeps archiving in this browser while the server call fails, and hands it over once the server answers', async () => {
    marksMock.mockImplementation(async () => response({ error: 'internal', message: 'down' }, 500))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    const { unmount } = render(<App />)
    await flush()
    fireEvent.contextMenu(sidebar().getByRole('button', { name: /^api/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Archive api' }))
    await flush()
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
    unmount()
    render(<App />)
    await flush()
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
    const box = marksServer()
    await advance(5000)
    expect(box.marks.archive['stub-host:api']).toMatchObject({ on: true })
  })

  it('brings an archived session back to Needs you, the Overview and the title when it blocks after you archived it', async () => {
    const done: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'ready', turnAt: NOW_EPOCH - 60, title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [done] }))
    render(<App />)
    await flush()
    fireEvent.contextMenu(sidebar().getByRole('button', { name: /^cc-demo/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Archive cc-demo' }))
    await flush()
    expect(sidebar().queryByRole('button', { name: /^cc-demo/ })).toBeNull()
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [{ ...done, state: 'waiting', waitingFor: 'question', turnAt: NOW_EPOCH + 5 }] }))
    await advance(15000)
    const needs = within(sidebar().getByRole('group', { name: /^Needs you 1/ }))
    expect(needs.getByRole('button', { name: /^cc-demo/ })).toHaveAccessibleName(expect.stringContaining('archived'))
    expect(needs.getByText('archived')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'overview' })).toHaveTextContent('Fix flaky retry test')
    expect(document.title).toBe('(1!) stub-host · devbox')
  })

  it('records how an archived session ended, its PRs and its artifact count, on its Archived row and on the server', async () => {
    const box = marksServer()
    const pr = { label: 'PR #201', url: 'https://git.example/acme/ci/pull/201', at: NOW_EPOCH - 60, first: NOW_EPOCH - 60, hits: 1, said: true, action: 'created' as const }
    const issue = { label: 'ISSUE', url: 'https://git.example/acme/ci/issues/9', at: NOW_EPOCH - 60, first: NOW_EPOCH - 60, hits: 1, said: true }
    const done: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'ready', askAt: NOW_EPOCH - 600, turnAt: NOW_EPOCH - 60, title: 'Flaky e2e', artifacts: [pr, issue], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [done] }))
    render(<App />)
    await flush()
    fireEvent.contextMenu(sidebar().getByRole('button', { name: /^cc-demo/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Archive cc-demo' }))
    await flush()
    expect(box.marks.archive['stub-host:cc-demo']).toMatchObject({ on: true, result: 'PR #201 opened', prs: ['PR #201'], artifacts: 2 })
    fireEvent.click(sidebar().getByRole('button', { name: /^Archived 1/ }))
    const row = within(sidebar().getByRole('group', { name: /^Archived 1/ })).getByRole('button', { name: /^cc-demo/ })
    expect(row).toHaveTextContent('PR #201 opened · 2 artifacts')
    expect(row).toHaveAccessibleName(expect.stringContaining('archived: PR #201 opened · 2 artifacts'))
  })

  it('archives a session from its details pane and restores it from the Archived group without a right-click', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    render(<App />)
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'Fix flaky retry test' }))
    fireEvent.click(screen.getByRole('button', { name: 'Archive cc-demo' }))
    await flush()
    expect(screen.getByRole('region', { name: 'overview' })).not.toHaveTextContent('Fix flaky retry test')
    expect(document.title).toBe('stub-host · devbox')
    fireEvent.click(sidebar().getByRole('button', { name: /^Archived 1/ }))
    fireEvent.click(sidebar().getByRole('button', { name: 'Restore cc-demo' }))
    await flush()
    expect(sidebar().queryByRole('button', { name: /^Archived/ })).toBeNull()
    expect(screen.getByRole('region', { name: 'overview' })).toHaveTextContent('Fix flaky retry test')
  })

  it('closes the terminal tab of a session you archive', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    render(<App />)
    await flush()
    fireEvent.click(sidebar().getByRole('button', { name: /cc-demo/ }))
    fireEvent.click(sidebar().getByRole('button', { name: /api/ }))
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }))
    fireEvent.click(screen.getByRole('button', { name: 'Fix flaky retry test' }))
    fireEvent.click(screen.getByRole('button', { name: 'Archive cc-demo' }))
    await flush()
    expect(screen.queryByRole('tab', { name: 'cc-demo' })).toBeNull()
    expect(screen.getByRole('tab', { name: 'api' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'overview' })).toBeVisible()
  })

  it('brings an archived session back with Undo in the details pane', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix flaky retry test', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    render(<App />)
    await flush()
    fireEvent.click(screen.getByRole('button', { name: 'Fix flaky retry test' }))
    fireEvent.click(screen.getByRole('button', { name: 'Archive cc-demo' }))
    await flush()
    expect(sidebar().getByRole('button', { name: /^Archived 1/ })).toBeInTheDocument()
    fireEvent.click(within(screen.getByRole('complementary', { name: 'session details' })).getByRole('button', { name: 'Undo archive cc-demo' }))
    await flush()
    expect(sidebar().queryByRole('button', { name: /^Archived/ })).toBeNull()
    expect(screen.getByRole('article', { name: 'cc-demo details' })).toBeInTheDocument()
  })

  it('counts what wants you in the tab title and badges the icon', async () => {
    const link = document.createElement('link')
    link.rel = 'icon'
    link.href = '/favicon.svg'
    document.head.append(link)
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', artifacts: [], commits: 0 }
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    render(<App />)
    await flush()
    expect(document.title).toBe('(1!) stub-host · devbox')
    expect(link.getAttribute('href')).toBe('/favicon-alert.svg')
    fireEvent.click(sidebar().getByRole('button', { name: /api/ }))
    expect(document.title).toBe('(1!) api · devbox')
    link.remove()
  })

  it('splits the title into blocked and new, and shows the alert icon only while something is blocked', async () => {
    const link = document.createElement('link')
    link.rel = 'icon'
    link.href = '/favicon.svg'
    document.head.append(link)
    const done = (name: string): AgentInsight => ({ session: name, agent: 'claude', state: 'ready', turnAt: NOW_EPOCH - 30, artifacts: [], commits: 0 })
    let agents: AgentInsight[] = [{ session: 'cc-demo', agent: 'claude', state: 'waiting', artifacts: [], commits: 0 }, done('api'), done('main')]
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents }))
    render(<App />)
    await flush()
    expect(document.title).toBe('(1!) 2 new · stub-host · devbox')
    expect(link.getAttribute('href')).toBe('/favicon-alert.svg')
    agents = [done('cc-demo'), done('api'), done('main')]
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15100)
    })
    expect(document.title).toBe('3 new · stub-host · devbox')
    expect(link.getAttribute('href')).toBe('/favicon.svg')
    link.remove()
  })

  it('counts a session that just blocked in the title and the Overview tab while the pointer holds the sidebar still', async () => {
    const at = (state: AgentInsight['state']): AgentInsight => ({ session: 'cc-demo', agent: 'claude', state, since: NOW_EPOCH - 60, artifacts: [], commits: 0 })
    let agents = [at('working')]
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents }))
    render(<App />)
    await flush()
    fireEvent.click(sidebar().getByRole('button', { name: /^api/ }))
    const nav = screen.getByRole('navigation', { name: 'sessions' })
    fireEvent.mouseEnter(nav)
    fireEvent.mouseMove(nav, { clientX: 30, clientY: 40 })
    expect(document.title).toBe('api · devbox')
    agents = [at('waiting')]
    await advance(15100)
    expect(sidebar().getByRole('heading', { name: /^Needs you/ })).toHaveTextContent('Needs you 1')
    expect(within(sidebar().getByRole('group', { name: /^Working/ })).getByRole('button', { name: /^cc-demo → Needs you/ })).toBeInTheDocument()
    expect(document.title).toBe('(1!) api · devbox')
    expect(screen.getByRole('tab', { name: /Overview/ })).toHaveAccessibleDescription('1 needs you')
  })

  it("starts a session that ended again in the folder and with the agent it last had, even after it left the session list", async () => {
    const posts: Array<{ url: string; body: unknown }> = []
    let rows = ROWS
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posts.push({ url, body: JSON.parse(String(init.body)) })
        return response({ name: 'cc-demo', state: 'created' }, 201)
      }
      return response(okBody(rows))
    })
    insightsMock.mockImplementation(async () => response({ fetchedAt: Date.now(), agents: [{ session: 'cc-demo', agent: 'claude', state: 'ready', artifacts: [], commits: 0 }] }))
    render(<App />)
    await flush()
    fireEvent.click(sidebar().getByRole('button', { name: /^cc-demo/ }))
    rows = ROWS.filter((r) => r.name !== 'cc-demo')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    expect(sidebar().queryByRole('button', { name: /^cc-demo/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'revive cc-demo' }))
    await flush()
    expect(posts).toEqual([{ url: '/api/sessions/revive', body: { name: 'cc-demo', path: '/home/me', agent: 'cc' } }])
    expect(document.body.getAttribute('data-revived')).toBe('ok')
    document.body.removeAttribute('data-revived')
  })

  it('polls agent details every 15 seconds', async () => {
    fetchMock.mockImplementation(async () => response(okBody([])))
    render(<App />)
    await flush()
    expect(insightsMock).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15100)
    })
    expect(insightsMock).toHaveBeenCalledTimes(2)
  })

  it('polls every 5 seconds and refetches on window focus', async () => {
    fetchMock.mockImplementation(async () => response(okBody([])))
    render(<App />)
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5100)
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await act(async () => {
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(fetchMock).toHaveBeenCalledTimes(3)
  })

  it('says the link expired on 401, stops polling, and checks again only when asked', async () => {
    fetchMock.mockImplementation(async () => response({ error: 'unauthorized', message: 'bad token' }, 401))
    render(<App />)
    await flush()
    expect(status()).toHaveTextContent("This tab's link has expired")
    expect(status()).toHaveTextContent('Run devbox web for a fresh tab')
    expect(status()).toHaveTextContent('Waiting for a fresh link from devbox web.')
    expect(status()).not.toHaveTextContent('Not retrying on its own.')
    await advance(60000)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    fireEvent.click(within(status()).getByRole('button', { name: 'Check again' }))
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('takes a fresh link pasted into the same tab without a reload', async () => {
    fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
      (init.headers as Record<string, string>).Authorization === 'Bearer fresh'
        ? response(okBody(ROWS))
        : response({ error: 'unauthorized', message: 'bad token' }, 401),
    )
    render(<App />)
    await flush()
    expect(status()).toHaveTextContent("This tab's link has expired")
    await act(async () => {
      history.replaceState(null, '', '/#t=fresh')
      window.dispatchEvent(new HashChangeEvent('hashchange'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
    expect(status()).toHaveTextContent('Back in touch with stub-host.')
    expect(window.location.hash).toBe('')
  })

  it('gives an expired tab one command to copy, and keeps the paste-a-link way', async () => {
    const writeText = vi.fn(async () => undefined)
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
    fetchMock.mockImplementation(async () => response({ error: 'unauthorized', message: 'bad token' }, 401))
    render(<App />)
    await flush()
    expect(within(status()).getByText('devbox web', { selector: '.conn-cmd code' })).toBeInTheDocument()
    expect(status()).toHaveTextContent('devbox web url')
    fireEvent.click(within(status()).getByRole('button', { name: 'Copy devbox web' }))
    await flush()
    expect(writeText).toHaveBeenCalledWith('devbox web')
    expect(status()).toHaveTextContent('Copied')
  })

  it('gives a tab whose server stopped the same command to copy', async () => {
    fetchMock.mockImplementation(() => Promise.reject(new TypeError('fetch failed')))
    render(<App />)
    await flush()
    expect(within(status()).getByRole('button', { name: 'Copy devbox web' })).toBeInTheDocument()
  })

  it('comes back by itself when devbox web opens a fresh tab with a new link', async () => {
    fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
      (init.headers as Record<string, string>).Authorization === 'Bearer fresh'
        ? response(okBody(ROWS))
        : response({ error: 'unauthorized', message: 'bad token' }, 401),
    )
    render(<App />)
    await flush()
    expect(status()).toHaveTextContent("This tab's link has expired")
    const other = new BroadcastChannel('devbox-web-token')
    other.postMessage('fresh')
    other.close()
    await act(async () => {
      await new Promise((resolve) => realTimeout(resolve, 20))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
    expect(status()).toHaveTextContent('Back in touch with stub-host.')
  })

  it('keeps working when an old tab announces a link the server no longer takes', async () => {
    fetchMock.mockImplementation(async (_url: string, init: RequestInit) =>
      (init.headers as Record<string, string>).Authorization === 'Bearer tok'
        ? response(okBody(ROWS))
        : response({ error: 'unauthorized', message: 'bad token' }, 401),
    )
    render(<App />)
    await flush()
    const other = new BroadcastChannel('devbox-web-token')
    other.postMessage('old-link')
    other.close()
    await act(async () => {
      await new Promise((resolve) => realTimeout(resolve, 20))
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(sessionStorage.getItem('devbox-web-token')).toBe('tok')
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
    expect(screen.queryByText("This tab's link has expired")).toBeNull()
  })

  it('keeps stale sessions marked with their age and the retry countdown when the host drops, then says it is back', async () => {
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementationOnce(async () => response({ error: 'remote_unreachable', message: 'devbox timed out' }, 502))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    await advance(5000)
    expect(status()).toHaveTextContent("Can't reach stub-host")
    expect(status()).toHaveTextContent('Showing sessions as of 5s ago.')
    expect(status()).toHaveTextContent('Retrying in 5s.')
    expect(status()).toHaveTextContent('check your VPN or proxy sign-in')
    expect(status()).toHaveTextContent('Last error: devbox timed out')
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
    await advance(2000)
    expect(status()).toHaveTextContent('Showing sessions as of 7s ago.')
    expect(status()).toHaveTextContent('Retrying in 3s.')
    await advance(3000)
    expect(status()).toHaveTextContent('Back in touch with stub-host.')
    await advance(6000)
    expect(status.query()).toBeNull()
  })

  it('retries at once from the status line', async () => {
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    render(<App />)
    await flush()
    await advance(5500)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    fireEvent.click(within(status()).getByRole('button', { name: 'Retry now' }))
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(status()).toHaveTextContent('Retrying in 5s.')
  })

  it('never stacks requests on a host that does not answer, and says it is waiting only once a refresh is well past its usual time', async () => {
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementation(() => new Promise(() => undefined))
    render(<App />)
    await flush()
    await advance(5000)
    expect(status.query()).toBeNull()
    await advance(9000)
    expect(status.query()).toBeNull()
    await advance(1000)
    expect(status()).toHaveTextContent('Waiting on stub-host')
    expect(status()).toHaveTextContent('Showing sessions as of 15s ago; the refresh has had no answer for 10s.')
    expect(status().closest('.sidebar')).not.toBeNull()
    expect(status().closest('.workspace')).toBeNull()
    await advance(30000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('says it is waiting on the host when the first load is slow', async () => {
    fetchMock.mockImplementation(() => new Promise(() => undefined))
    render(<App />)
    await flush()
    expect(screen.getByText('Loading sessions…')).toBeInTheDocument()
    await advance(4000)
    expect(status()).toHaveTextContent('Waiting on your dev host')
    expect(status()).toHaveTextContent('No answer yet (4s).')
  })

  it('runs a refresh asked for mid-request once that request returns, instead of dropping it', async () => {
    let answer: (r: Response) => void = () => undefined
    fetchMock.mockImplementationOnce(async () => response(okBody([])))
    fetchMock.mockImplementationOnce(() => new Promise<Response>((resolve) => (answer = resolve)))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    await advance(5000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await act(async () => {
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await act(async () => {
      answer(response(okBody([])))
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(sidebar().getAllByRole('button')).toHaveLength(3)
  })

  it('says agent details are still loading when they are slow to arrive', async () => {
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(() => new Promise(() => undefined))
    render(<App />)
    await flush()
    expect(status.query()).toBeNull()
    await advance(3000)
    expect(status()).toHaveTextContent('Loading agent details…')
    expect(status()).toHaveTextContent('Tiles show sessions only until they arrive.')
  })

  it('keeps the last agent states while the whole host is unreachable', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix it', artifacts: [], commits: 0 }
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    insightsMock.mockImplementationOnce(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    insightsMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    render(<App />)
    await flush()
    await advance(90000)
    expect(status()).toHaveTextContent("Can't reach stub-host")
    expect(status()).not.toHaveTextContent('Agent details')
    expect(within(screen.getByRole('region', { name: /Needs you/ })).getByRole('button', { name: 'Fix it' })).toBeInTheDocument()
  })

  it('says the agent details it still shows are old, not missing, while they refresh after the host is back', async () => {
    const waiting: AgentInsight = { session: 'cc-demo', agent: 'claude', state: 'waiting', title: 'Fix it', artifacts: [], commits: 0 }
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    insightsMock.mockImplementationOnce(async () => response({ fetchedAt: Date.now(), agents: [waiting] }))
    insightsMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    render(<App />)
    await flush()
    await advance(90000)
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    insightsMock.mockImplementation(() => new Promise(() => {}))
    await advance(10000)
    expect(status()).toHaveTextContent('Agent details as of')
    expect(status()).not.toHaveTextContent('unavailable')
    expect(within(screen.getByRole('region', { name: /Needs you/ })).getByRole('button', { name: 'Fix it' })).toBeInTheDocument()
  })

  it('refreshes agent details as soon as the host is back', async () => {
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementationOnce(async () => response({ error: 'remote_unreachable', message: 'x' }, 502))
    fetchMock.mockImplementation(async () => response(okBody(ROWS)))
    render(<App />)
    await flush()
    expect(insightsMock).toHaveBeenCalledTimes(1)
    await advance(10000)
    expect(insightsMock).toHaveBeenCalledTimes(2)
  })

  it('blames the dashboard server, not the host, when the local fetch fails', async () => {
    fetchMock.mockImplementationOnce(async () => response(okBody(ROWS)))
    fetchMock.mockImplementation(() => Promise.reject(new TypeError('fetch failed')))
    render(<App />)
    await flush()
    await advance(5000)
    expect(status()).toHaveTextContent("The dashboard server isn't answering")
    expect(status()).toHaveTextContent('Run devbox web in a terminal')
    expect(status()).not.toHaveTextContent('VPN')
  })

  it('shows the probe error itself for a non-502 server failure', async () => {
    fetchMock.mockImplementation(async () => response({ error: 'internal', message: 'session probe failed' }, 500))
    render(<App />)
    await flush()
    expect(status()).toHaveTextContent("Couldn't read the session list")
    expect(status()).toHaveTextContent('Last error: session probe failed')
  })

  it('explains an unreachable host before any data, with the retry timing and a retry button', async () => {
    fetchMock.mockImplementation(async () => response({ error: 'remote_unreachable', message: 'ssh failed' }, 502))
    render(<App />)
    await flush()
    expect(screen.getByRole('heading', { name: "Can't reach your dev host" })).toBeInTheDocument()
    expect(status()).toHaveTextContent('No sessions loaded yet.')
    expect(status()).toHaveTextContent('Retrying in 5s.')
    expect(status()).toHaveTextContent('Last error: ssh failed')
    expect(screen.getByRole('status')).toHaveTextContent("Can't reach your dev host.")
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
    await advance(15000)
    expect(status()).toHaveTextContent('Failing for 15s.')
    fireEvent.click(within(status()).getByRole('button', { name: 'Retry now' }))
    await flush()
    expect(fetchMock).toHaveBeenCalledTimes(5)
  })

  it('shows the dashboard-server hint when the local fetch fails before any data', async () => {
    fetchMock.mockImplementation(() => Promise.reject(new TypeError('fetch failed')))
    render(<App />)
    await flush()
    expect(screen.getByRole('heading', { name: "The dashboard server isn't answering" })).toBeInTheDocument()
    expect(status()).toHaveTextContent('Run devbox web in a terminal')
  })
})
