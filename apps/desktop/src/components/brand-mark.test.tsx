import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { BrandMark } from './brand-mark'

afterEach(cleanup)

describe('BrandMark', () => {
  it('shows the transparent Janus mark straight on the surface, with no tile behind it', () => {
    const { container } = render(<BrandMark />)
    const tile = container.firstElementChild as HTMLElement

    expect(container.querySelector('img[src$="janus.png"]')).not.toBeNull()
    expect(tile.className).not.toMatch(/\bbg-/)
  })
})
