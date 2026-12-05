import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { $desktopOnboarding, type DesktopOnboardingState, type OnboardingContext } from '@/store/onboarding'
import type { OAuthProvider } from '@/types/janus'

import { ConfirmingModelPanel, ConnectedLabel, Header, Picker } from './desktop-onboarding-overlay'

function provider(id: string, name = id): OAuthProvider {
  return {
    cli_command: `janus login ${id}`,
    docs_url: `https://example.com/${id}`,
    flow: 'pkce',
    id,
    name,
    status: { logged_in: false }
  }
}

function setProviders(providers: OAuthProvider[]) {
  $desktopOnboarding.set({
    configured: false,
    flow: { status: 'idle' },
    mode: 'oauth',
    providers,
    reason: null,
    requested: false,
    firstRunSkipped: false,
    manual: false
  } satisfies DesktopOnboardingState)
}

const ctx: OnboardingContext = { requestGateway: async () => undefined as never }

afterEach(() => {
  cleanup()

  try {
    window.localStorage.clear()
  } catch {
    // jsdom localStorage should always be present; ignore if not.
  }

  $desktopOnboarding.set({
    configured: null,
    flow: { status: 'idle' },
    mode: 'oauth',
    providers: null,
    reason: null,
    requested: false,
    firstRunSkipped: false,
    manual: false
  })
})

describe('onboarding Picker', () => {
  it('lists every provider directly, plus the API-key row', () => {
    setProviders([provider('anthropic', 'Anthropic Claude'), provider('openai-codex', 'OpenAI Codex / ChatGPT')])
    render(<Picker ctx={ctx} />)

    expect(screen.getByText('Anthropic API Key')).toBeTruthy()
    expect(screen.getByText('OpenAI OAuth (ChatGPT)')).toBeTruthy()
    expect(screen.getByText('OpenRouter')).toBeTruthy()
  })

  it('offers "choose later" on first run and persists the skip', () => {
    setProviders([provider('openai-codex', 'OpenAI Codex / ChatGPT')])
    render(<Picker ctx={ctx} />)

    const skip = screen.getByRole('button', { name: "I'll choose a provider later" })

    fireEvent.click(skip)

    expect($desktopOnboarding.get().firstRunSkipped).toBe(true)
    expect(window.localStorage.getItem('janus-onboarding-skipped-v1')).toBe('1')
  })

  it('hides "choose later" in manual (add-provider) mode', () => {
    setProviders([provider('openai-codex', 'OpenAI Codex / ChatGPT')])
    $desktopOnboarding.set({ ...$desktopOnboarding.get(), manual: true })
    render(<Picker ctx={ctx} />)

    expect(screen.queryByRole('button', { name: "I'll choose a provider later" })).toBeNull()
  })
})

describe('onboarding Header', () => {
  it('sets the title in the serif display face, without the heavy weight', () => {
    render(<Header />)

    const title = screen.getByRole('heading', { level: 2 })
    expect(title.className).toContain('font-display')
    expect(title.className).not.toContain('font-semibold')
  })
})

describe('onboarding connected screen', () => {
  afterEach(() => vi.useRealTimers())

  it('shows the connected line as steady serif text in its own case', () => {
    vi.useFakeTimers()
    render(<ConnectedLabel text="Anthropic connected" />)

    for (let i = 0; i < 10; i++) {
      act(() => vi.advanceTimersByTime(100))
      expect(screen.queryByText('Anthropic connected')).not.toBeNull()
    }

    const label = screen.getByText('Anthropic connected')
    expect(label.className).toContain('font-display')
    expect(label.className).not.toMatch(/\buppercase\b|tracking-|font-mono/)
  })

  it('makes Begin a plain primary button and keeps the model readable while leaving', () => {
    vi.useFakeTimers()

    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ConfirmingModelPanel
          flow={{ currentModel: 'model-x', label: 'Anthropic', providerSlug: 'anthropic', saving: false, status: 'confirming_model' }}
          leaving
          onBegin={() => undefined}
        />
      </QueryClientProvider>
    )
    act(() => vi.advanceTimersByTime(500))

    const begin = screen.getByRole('button', { name: 'Begin' })
    expect(begin.getAttribute('data-slot')).toBe('button')
    expect(begin.textContent).toBe('Begin')
    expect(screen.queryByText('model-x')).not.toBeNull()
    expect(screen.getByText('Default model').className).not.toMatch(/\buppercase\b|tracking-|font-mono/)
  })
})
