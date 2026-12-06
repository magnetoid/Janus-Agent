import { cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { ConnectedLabel } from '@/components/desktop-onboarding-overlay'
import { GatewayConnectingOverlay } from '@/components/gateway-connecting-overlay'
import { $desktopBoot } from '@/store/boot'
import { setGatewayState } from '@/store/session'

import STYLES from '../../styles.css?raw'

beforeEach(() => {
  $desktopBoot.set({ ...$desktopBoot.get(), error: null })
  setGatewayState('connecting')
})

afterEach(() => {
  cleanup()
  setGatewayState('idle')
})

describe('the boot screens blinking cursor', () => {
  it('is one shared element on the connecting and the connected screens', () => {
    for (const screen of [<GatewayConnectingOverlay key="a" />, <ConnectedLabel key="b" text="Anthropic connected" />]) {
      const { container, unmount } = render(screen)
      const cursor = container.querySelector('[data-slot="blink-cursor"]')

      expect(cursor).not.toBeNull()
      expect(cursor!.getAttribute('aria-hidden')).toBe('true')
      expect(cursor!.className).toContain('blink-cursor')
      expect(cursor!.className).toContain('text-primary')
      // The blink comes from the stylesheet, not keyframes each screen injects.
      expect(container.querySelector('style')).toBeNull()
      expect((cursor as HTMLElement).style.animation).toBe('')

      unmount()
    }
  })

  it('blinks from the stylesheet and holds still under reduced motion', () => {
    expect(STYLES).toMatch(/\.blink-cursor\s*\{[^}]*animation:\s*blink-cursor\b/)
    expect(STYLES).toMatch(/@keyframes blink-cursor\b/)

    const reduced = [...STYLES.matchAll(/@media \(prefers-reduced-motion: reduce\)\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)]
      .map(m => m[1])
      .join('\n')

    expect(reduced).toMatch(/\.blink-cursor\s*\{[^}]*animation:\s*none/)
  })
})
