import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Intro } from './intro'

describe('Intro', () => {
  it('shows a serif headline and no wordmark', () => {
    render(<Intro personality="nonexistent-personality" seed={0} />)

    const heading = screen.getByRole('heading', { level: 1 })

    expect(heading.className).toContain('font-display')
    expect(heading.textContent?.length).toBeGreaterThan(0)
    expect(screen.queryByText('JANUS AGENT')).toBeNull()
  })
})
