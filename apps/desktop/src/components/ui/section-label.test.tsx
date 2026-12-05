import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { SidebarPanelLabel } from '@/app/shell/sidebar-label'

import { dropdownMenuSectionLabel } from './dropdown-menu'
import { sectionLabelClass } from './section-label'

afterEach(cleanup)

describe('section labels', () => {
  it('are quiet sentence case: no capitals, no letter-spacing, tertiary text', () => {
    expect(sectionLabelClass).not.toMatch(/\buppercase\b|tracking-/)
    expect(sectionLabelClass).toContain('text-(--ui-text-tertiary)')
  })

  it('are shared by menu section labels and the sidebar panel labels', () => {
    expect(dropdownMenuSectionLabel).toContain(sectionLabelClass)

    render(<SidebarPanelLabel>Sessions</SidebarPanelLabel>)
    const label = screen.getByText('Sessions').parentElement!

    for (const cls of sectionLabelClass.split(' ')) {
      expect(label.className).toContain(cls)
    }
  })
})
