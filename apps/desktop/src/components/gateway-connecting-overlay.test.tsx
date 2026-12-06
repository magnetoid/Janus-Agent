import { cleanup, render, screen } from '@testing-library/react'
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { I18nProvider } from '@/i18n'
import { $desktopBoot } from '@/store/boot'
import { $desktopOnboarding } from '@/store/onboarding'
import { setGatewayState } from '@/store/session'

import { BootFailureOverlay } from './boot-failure-overlay'
import { GatewayConnectingOverlay } from './gateway-connecting-overlay'

// Repro for the "remote gateway → stuck on CONNECTING, no way to settings"
// report. The connecting overlay (z-1200, full-screen, pointer-events on) is
// shown whenever `gatewayState !== 'open' && !boot.error`. The ONLY escape
// hatch — BootFailureOverlay, which has "Use local gateway" / "Sign in" /
// "Retry" — only renders when `boot.error` is set.
//
// useGatewayBoot only calls failDesktopBoot() (which sets boot.error) when the
// INITIAL boot() throws. After the first successful connect (bootCompleted),
// any later socket drop goes through scheduleReconnect(), which loops FOREVER
// against the dead remote and never sets boot.error. So gatewayState sits at
// 'closed'/'error' with boot.error null → CONNECTING forever, recovery overlay
// never appears, settings unreachable.

function resetStores() {
  setGatewayState('idle')
  $desktopBoot.set({
    error: null,
    fakeMode: false,
    message: 'ready',
    phase: 'renderer.ready',
    progress: 100,
    running: false,
    timestamp: Date.now(),
    visible: false
  })
  $desktopOnboarding.set({
    configured: true,
    flow: { status: 'idle' },
    mode: 'oauth',
    providers: null,
    reason: null,
    requested: false,
    firstRunSkipped: false,
    manual: false
  })
}

beforeEach(resetStores)
afterEach(cleanup)

// The connecting overlay renders "Connecting" in one label span; match the
// innermost node with that text (its wrappers match too) so the recovery overlay's "Lost connection…" copy doesn't
// read as a false positive.
const connectingLabel = () => screen.queryAllByText((_, el) => (el?.textContent?.trim() ?? '') === 'Connecting').at(-1)
const isConnectingShown = () => Boolean(connectingLabel())

const isRecoveryShown = () =>
  Boolean(screen.queryByText(/use local gateway/i) || screen.queryByText(/retry/i) || screen.queryByText(/sign in/i))

describe('connecting overlay vs recovery surface', () => {
  it('hard initial-boot failure surfaces the recovery overlay (the working path)', () => {
    // failDesktopBoot() ran: error set, gateway never opened.
    $desktopBoot.set({ ...$desktopBoot.get(), error: 'Janus backend did not become ready', running: false, visible: true })
    setGatewayState('error')

    render(
      <>
        <GatewayConnectingOverlay />
        <BootFailureOverlay />
      </>
    )

    expect(isRecoveryShown()).toBe(true)
    // Connecting overlay bows out when boot.error is set.
    expect(isConnectingShown()).toBe(false)
  })

  it('REPRO: remote socket drops AFTER a successful boot → stuck on CONNECTING, no recovery, no settings', () => {
    // 1. Initial boot succeeded: gateway opened, boot completed (no error).
    setGatewayState('open')

    const { rerender } = render(
      <>
        <GatewayConnectingOverlay />
        <BootFailureOverlay />
      </>
    )

    expect(isConnectingShown()).toBe(false)

    // 2. The remote VPS socket drops (sleep/wake, remote restart, network).
    //    bootCompleted is true, so useGatewayBoot routes this through
    //    scheduleReconnect() — boot.error stays NULL.
    setGatewayState('closed')
    rerender(
      <>
        <GatewayConnectingOverlay />
        <BootFailureOverlay />
      </>
    )

    // The connecting overlay reappears and latches...
    expect(isConnectingShown()).toBe(true)
    // ...with NO recovery surface, because boot.error was never set.
    expect(isRecoveryShown()).toBe(false)

    // 3. Reconnect loops forever against the dead remote: gatewayState bounces
    //    closed → error → closed, boot.error never gets set. The user is
    //    pinned on CONNECTING with no path to Settings indefinitely.
    setGatewayState('error')
    rerender(
      <>
        <GatewayConnectingOverlay />
        <BootFailureOverlay />
      </>
    )
    expect($desktopBoot.get().error).toBeNull()
    expect(isConnectingShown()).toBe(true)
    expect(isRecoveryShown()).toBe(false)
  })

  it('FIX: once the prolonged reconnect raises a recoverable boot error, the recovery overlay takes over', () => {
    // Mirrors what useGatewayBoot.scheduleReconnect() now does after ~45s of
    // failed post-boot reconnects: it calls failDesktopBoot(), flipping the UI
    // from the dead-end CONNECTING overlay to the recovery surface.
    setGatewayState('error')
    $desktopBoot.set({
      ...$desktopBoot.get(),
      error: 'Lost connection to the Janus gateway and could not reconnect.',
      running: false,
      visible: true
    })

    render(
      <>
        <GatewayConnectingOverlay />
        <BootFailureOverlay />
      </>
    )

    // Escape hatch is now reachable; the connecting overlay bows out.
    expect(isRecoveryShown()).toBe(true)
    expect(screen.getByText(/use local gateway/i)).toBeTruthy()
    expect(isConnectingShown()).toBe(false)
  })
})

describe('connecting overlay brand', () => {
  it('shows the Janus mark above CONNECTING while the app starts', () => {
    setGatewayState('connecting')

    const { container } = render(<GatewayConnectingOverlay />)

    expect(isConnectingShown()).toBe(true)
    expect(container.querySelector('img[src$="janus.png"]')).not.toBeNull()
  })
})

describe('connecting overlay label', () => {
  afterEach(() => vi.useRealTimers())

  it('is a steady serif word in the secondary text colour, with the accent cursor', () => {
    vi.useFakeTimers()
    setGatewayState('connecting')

    const { container } = render(<GatewayConnectingOverlay />)

    // Long enough for the old decode loop to scramble and re-resolve twice.
    for (let i = 0; i < 20; i++) {
      act(() => vi.advanceTimersByTime(100))
      expect(connectingLabel()?.textContent?.trim()).toBe('Connecting')
    }

    const label = connectingLabel()!
    expect(label.className).toContain('font-display')
    expect(label.className).toContain('text-(--ui-text-secondary)')
    expect(label.className).not.toMatch(/\buppercase\b|tracking-|font-mono|--theme-primary/)
    // The cursor paints in currentColor, so without its own colour it would
    // inherit the label's grey; it carries the accent, as on the onboarding card.
    const cursor = container.querySelector('.dither')
    expect(cursor).not.toBeNull()
    expect(cursor!.className).toContain('text-primary')
  })
})

describe('connecting overlay for screen readers', () => {
  it('is a status region that reads the word, not the cursor', () => {
    setGatewayState('connecting')

    render(<GatewayConnectingOverlay />)

    const status = screen.getByRole('status')
    expect(status.textContent?.trim()).toBe('Connecting')
    expect(status.querySelector('[aria-hidden="true"]')).not.toBeNull()
  })
})

describe('connecting overlay language', () => {
  it('says "connecting" in the display language', () => {
    setGatewayState('connecting')

    render(
      <I18nProvider configClient={null} initialLocale="ja">
        <GatewayConnectingOverlay />
      </I18nProvider>
    )

    expect(screen.getByText('接続中')).toBeTruthy()
    expect(isConnectingShown()).toBe(false)
  })
})

describe('boot failure title', () => {
  it('uses the serif display face, like the other boot screen titles', () => {
    $desktopBoot.set({ ...$desktopBoot.get(), error: 'Janus backend did not become ready', running: false, visible: true })
    setGatewayState('error')

    render(<BootFailureOverlay />)

    const title = screen.getByRole('heading', { level: 2 })
    expect(title.className).toContain('font-display')
    expect(title.className).not.toContain('font-semibold')
  })
})
