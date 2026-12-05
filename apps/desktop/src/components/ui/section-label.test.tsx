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

  it('no label in the app is set in letter-spaced capitals any more', () => {
    // Codes, badges and table column headers may stay in capitals; everything
    // else that labels a group of rows uses sectionLabelClass.
    const allowed: Record<string, RegExp> = {
      '../../app/artifacts/index.tsx': /^border-b .* bg-\(--ui-bg-quinary\) /, // table column headers
      '../chat/compact-markdown.tsx': /^px-2 py-1 text-left /, // markdown table headers
      '../model-picker.tsx': /^shrink-0 rounded-sm px-1 py-0\.5 / // "Free" price badge
    }

    const sources = import.meta.glob<string>(['../../**/*.{ts,tsx}', '!../../**/*.test.{ts,tsx}'], {
      eager: true,
      import: 'default',
      query: '?raw'
    })

    const offenders = Object.entries(sources).flatMap(([file, src]) =>
      [...src.matchAll(/(["'`])([^"'`\n]*)\1/g)]
        .map(m => m[2])
        .filter(cls => /\buppercase\b/.test(cls) && /\btracking-/.test(cls))
        .filter(cls => !allowed[file]?.test(cls))
        .map(cls => `${file}: ${cls}`)
    )

    expect(Object.keys(sources).length).toBeGreaterThan(100)
    expect(offenders).toEqual([])
  })
})
