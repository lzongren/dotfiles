import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ThemePicker } from '../../src/components/ThemePicker'
import { Experimental } from '../../src/experiments'

function Page() {
  return (
    <>
      <ThemePicker />
      <Experimental>
        <p>flagged feature</p>
      </Experimental>
    </>
  )
}

async function renderPage() {
  const view = render(<Page />)
  await act(async () => {
    await Promise.resolve()
  })
  return view
}

const toggle = () => screen.getByRole('button', { name: 'Theme' })
const open = () => {
  if (toggle().getAttribute('aria-expanded') !== 'true') fireEvent.click(toggle())
}
const experiments = () => screen.getByRole('switch', { name: /Experiments/ })

beforeEach(() => {
  localStorage.clear()
  vi.stubGlobal(
    'fetch',
    async () => new Response(JSON.stringify({ ghostty: null }), { status: 200, headers: { 'Content-Type': 'application/json' } }),
  )
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('Experiments switch', () => {
  it('sits with the themes, is off by default, and keeps flagged features hidden', async () => {
    await renderPage()
    open()
    expect(experiments()).not.toBeChecked()
    expect(screen.queryByText('flagged feature')).not.toBeInTheDocument()
    expect(screen.queryByText('Experiments on')).not.toBeInTheDocument()
    expect(toggle()).toHaveAttribute('title', 'Theme: Sunset')
  })

  it('shows flagged features at once when turned on, says so in the top bar, and hides them again when off', async () => {
    await renderPage()
    open()
    fireEvent.click(experiments())
    expect(experiments()).toBeChecked()
    expect(screen.getByText('flagged feature')).toBeInTheDocument()
    expect(screen.getByText('Experiments on')).toBeInTheDocument()
    expect(toggle()).toHaveAttribute('title', 'Theme: Sunset · Experiments on')
    fireEvent.click(experiments())
    expect(screen.queryByText('flagged feature')).not.toBeInTheDocument()
    expect(screen.queryByText('Experiments on')).not.toBeInTheDocument()
  })

  it('stays on after a reload', async () => {
    const first = await renderPage()
    open()
    fireEvent.click(experiments())
    first.unmount()
    await renderPage()
    expect(screen.getByText('flagged feature')).toBeInTheDocument()
    open()
    expect(experiments()).toBeChecked()
  })

  it('follows a change made in another tab', async () => {
    await renderPage()
    act(() => {
      localStorage.setItem('devbox.experiments', 'on')
      window.dispatchEvent(new StorageEvent('storage', { key: 'devbox.experiments' }))
    })
    expect(screen.getByText('flagged feature')).toBeInTheDocument()
  })
})
