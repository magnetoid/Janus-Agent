import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { ChatBarFallback } from './index'

afterEach(cleanup)

// The Suspense fallback must sit where the real composer will, or the first
// load paints at the bottom and then jumps to the middle.
describe('ChatBarFallback', () => {
  it('marks an empty session so it sits mid-pane', () => {
    const { container } = render(<ChatBarFallback emptySession />)

    expect(container.querySelector("[data-slot='composer-root']")?.hasAttribute('data-empty-session')).toBe(true)
  })

  it('stays docked otherwise', () => {
    const { container } = render(<ChatBarFallback />)

    expect(container.querySelector("[data-slot='composer-root']")?.hasAttribute('data-empty-session')).toBe(false)
  })
})
