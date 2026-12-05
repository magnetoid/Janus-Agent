import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { sectionLabelClass } from '@/components/ui/section-label'

import { ContextMenu } from './context-menu'
import type { ChatBarState } from './types'

afterEach(cleanup)

describe('composer + menu', () => {
  it('heads its attach section with the shared sentence-case section label', () => {
    const state = { tools: { enabled: true, label: 'Add context' } } as unknown as ChatBarState

    render(<ContextMenu onInsertText={() => undefined} onOpenUrlDialog={() => undefined} state={state} />)
    fireEvent.keyDown(screen.getByRole('button', { name: 'Add context' }), { key: 'Enter' })

    const label = screen.getByText('Attach')
    expect(label.className).toContain(sectionLabelClass)
    expect(label.className).not.toMatch(/\buppercase\b|tracking-/)
  })
})
