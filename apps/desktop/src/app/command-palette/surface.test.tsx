import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { sectionLabelClass } from '@/components/ui/section-label'
import { setCommandPaletteOpen } from '@/store/command-palette'

import { CommandPalette } from './index'

// cmdk wires a ResizeObserver and scrolls the active item into view; jsdom has neither.
class TestResizeObserver {
  disconnect() {}
  observe() {}
  unobserve() {}
}

vi.stubGlobal('ResizeObserver', TestResizeObserver)
Element.prototype.scrollIntoView = vi.fn()

afterEach(() => {
  setCommandPaletteOpen(false)
  cleanup()
})

function openPalette() {
  setCommandPaletteOpen(true)
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <CommandPalette />
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('command palette surface', () => {
  it('sets its group headings in the shared section label, not a copy of its classes', () => {
    openPalette()

    const headings = [...document.querySelectorAll<HTMLElement>('[cmdk-group-heading]')]
    expect(headings.length).toBeGreaterThan(0)

    for (const heading of headings) {
      const label = heading.firstElementChild
      expect(label?.textContent).toBe(heading.textContent)

      for (const cls of sectionLabelClass.split(' ')) {
        expect(label?.className.split(' ')).toContain(cls)
      }
    }
  })

  it('paints its sticky group headings with the panel surface, not a different popover colour', () => {
    openPalette()

    const panel = document.querySelector<HTMLElement>('[role="dialog"]')!
    const panelSurface = panel.className.match(/(?:^|\s)bg-(\S+)/)?.[1]
    expect(panelSurface).toBeDefined()

    const groups = [...document.querySelectorAll<HTMLElement>('[cmdk-group]')]
    expect(groups.length).toBeGreaterThan(0)

    for (const group of groups) {
      expect(group.className).toContain(`**:[[cmdk-group-heading]]:bg-${panelSurface}`)
    }
  })
})
