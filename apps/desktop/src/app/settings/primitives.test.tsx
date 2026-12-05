import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { Info } from '@/lib/icons'

import { SectionHeading } from './primitives'

afterEach(cleanup)

describe('settings SectionHeading', () => {
  it('sets the section title in the serif display face', () => {
    render(<SectionHeading icon={Info} title="Updates" />)

    expect(screen.getByText('Updates').className).toContain('font-display')
  })
})
