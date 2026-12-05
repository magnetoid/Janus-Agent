import { describe, expect, it } from 'vitest'

import { COMPLETION_DRAWER_CLASS } from '../app/chat/composer/completion-drawer'
import STYLES from '../styles.css?raw'

import { LEGACY_MIXES, NEUTRALS, resolveTypography, TEXT_TIER_ALPHA, themeCssVars } from './css-vars'
import { deriveTheme, normalizeSkin } from './palette'
import { BUILTIN_THEME_LIST, classicTheme, DEFAULT_TYPOGRAPHY } from './presets'

const MODES = ['light', 'dark'] as const
const SURFACES = ['chrome', 'sidebar', 'card', 'elevated', 'bubble'] as const

const declared = (block: string, name: string) => new RegExp(`--${name}:\\s*([^;]+);`).exec(block)?.[1].trim()

describe('themeCssVars for skins without a look', () => {
  const cases = BUILTIN_THEME_LIST.filter(t => !t.look).flatMap(t => MODES.map(m => [t.name, m] as const))

  it.each(cases)('%s/%s emits today’s values', (name, mode) => {
    const css = themeCssVars(deriveTheme(name, mode), mode)
    const mixes = LEGACY_MIXES[css.colorScheme]

    for (const k of SURFACES) {
      expect(css.vars[`--theme-mix-${k}`]).toBe(`${mixes[k]}%`)
    }

    expect(css.vars['--theme-accent-tint']).toBe('1')
    expect(css.vars['--radius-scalar']).toBe('0.2')
    expect(css.vars['--tool-row-rest-opacity']).toBe('0.67')
    expect(css.vars['--dt-font-display']).toBe(css.vars['--dt-font-sans'])
    expect(css.data).toMatchObject({ janusGlass: 'on', janusArcRing: 'on' })
  })
})

describe('theme typography', () => {
  it('a skin never inherits another skin’s fonts', () => {
    for (const t of BUILTIN_THEME_LIST) {
      const typo = resolveTypography(t)

      expect(typo.fontUrl).toBe(t.typography?.fontUrl)
      expect(typo.fontMono).toBe(t.typography?.fontMono ?? DEFAULT_TYPOGRAPHY.fontMono)
      expect(typo.fontSans).toBe(t.typography?.fontSans ?? DEFAULT_TYPOGRAPHY.fontSans)
    }
  })
})

describe('styles.css fallbacks mirror the TS constants', () => {
  const [lightBlock, rest] = STYLES.split(':root.dark {')
  const darkBlock = rest.slice(0, rest.indexOf('}'))

  it('text tiers', () => {
    for (const [tier, pct] of Object.entries(TEXT_TIER_ALPHA)) {
      expect(STYLES).toContain(`--ui-text-${tier}: color-mix(in srgb, var(--ui-base) ${pct}%, transparent)`)
    }
  })

  it('light neutrals and mixes', () => {
    for (const k of ['chrome', 'sidebar', 'card'] as const) {
      expect(declared(lightBlock, `theme-neutral-${k}`)?.toLowerCase()).toBe(NEUTRALS.light[k])
    }

    for (const k of SURFACES) {
      expect(declared(lightBlock, `theme-mix-${k}`)).toBe(`${LEGACY_MIXES.light[k]}%`)
    }
  })

  it('dark neutrals and mixes', () => {
    for (const k of ['chrome', 'sidebar', 'card'] as const) {
      expect(declared(darkBlock, `theme-neutral-${k}`)?.toLowerCase()).toBe(NEUTRALS.dark[k])
    }

    // The dark block leaves the sidebar mix to the light default (100%).
    for (const k of ['chrome', 'card', 'elevated', 'bubble'] as const) {
      expect(declared(darkBlock, `theme-mix-${k}`)).toBe(`${LEGACY_MIXES.dark[k]}%`)
    }

    expect(LEGACY_MIXES.dark.sidebar).toBe(LEGACY_MIXES.light.sidebar)
  })
})

describe('look switches have CSS behind them', () => {
  it('every switch themeCssVars can turn off is wired in styles.css', () => {
    expect(STYLES).toContain('--font-display: var(--dt-font-display, var(--dt-font-sans))')
    expect(STYLES).toMatch(/:root\[data-janus-glass='off'\][^{]*\{[^}]*--composer-surface-alpha:\s*100%/)
    expect(STYLES).toMatch(/:root\[data-janus-glass='off'\][^{]*\*[^{]*\{[^}]*backdrop-filter:\s*none !important/)
    expect(STYLES).toContain(":root[data-janus-arc-ring='off'] .arc-border")
    expect(STYLES).toMatch(/opacity:\s*var\(--tool-row-rest-opacity, 0\.67\)/)

    const knobs = [...STYLES.matchAll(/--theme-(?:fill|stroke|row|control)-[\w-]+-accent-mix:\s*([^;]+);/g)]

    expect(knobs.length).toBeGreaterThan(0)

    for (const m of knobs) {
      expect(m[1]).toContain('var(--theme-accent-tint, 1)')
    }
  })

  it('glass off makes every composer layer opaque', () => {
    const rule = /:root\[data-janus-glass='off'\]\s*\{([^}]*)\}/.exec(STYLES)?.[1] ?? ''

    for (const v of ['--composer-surface-alpha', '--composer-surface-alpha-scrolled', '--composer-surface-alpha-focus']) {
      expect(rule).toMatch(new RegExp(`${v}:\\s*100%`))
    }
  })

  it('glass off keeps the focused composer on its resting card surface', () => {
    // The focus rule wins over the composer's own focus class (!important), so
    // it must take the glass-off surface, not the user-bubble colour.
    const focus = /\[data-slot='composer-root'\]:focus-within[^{]*\{([^}]*)\}/.exec(STYLES)?.[1] ?? ''
    const rule = /:root\[data-janus-glass='off'\]\s*\{([^}]*)\}/.exec(STYLES)?.[1] ?? ''

    expect(focus).toMatch(/background:\s*var\(--composer-focus-surface, var\(--ui-chat-bubble-background\)\)/)
    expect(rule).toMatch(
      /--composer-focus-surface:\s*color-mix\(in srgb, var\(--dt-card\) var\(--composer-surface-alpha-focus\), transparent\)/
    )
  })

  it('scrollbar thumbs follow the accent tint instead of the raw accent', () => {
    const scrollbarRules = [...STYLES.matchAll(/[^{}]*scrollbar[^{}]*\{([^}]*)\}/g)].map(m => m[1])

    expect(scrollbarRules.length).toBeGreaterThan(0)

    for (const body of scrollbarRules) {
      expect(body).not.toContain('var(--dt-midground)')
    }

    expect(STYLES).toMatch(
      /--ui-scrollbar-base:\s*color-mix\(in srgb, var\(--dt-midground\) calc\(100% \* var\(--theme-accent-tint, 1\)\), var\(--ui-base\)\)/
    )
  })

  it('glass off gives sticky bars an opaque surface', () => {
    const rule = /:root\[data-janus-glass='off'\]\s*\{([^}]*)\}/.exec(STYLES)?.[1] ?? ''

    expect(STYLES).toMatch(/--sticky-bar-surface:\s*transparent/)
    expect(rule).toMatch(/--sticky-bar-surface:\s*var\(--dt-background\)/)
  })

  it('no surface relies on blur alone to separate it from what scrolls under it', () => {
    // With glass off, backdrop-filter is gone; a transparent blurred bar would
    // show content straight through. Use --sticky-bar-surface instead.
    const sources = import.meta.glob<string>(['../**/*.tsx', '!../**/*.test.tsx'], {
      eager: true,
      import: 'default',
      query: '?raw'
    })

    const offenders = Object.entries(sources).flatMap(([file, src]) =>
      [...src.matchAll(/(["'`])([^"'`\n]*)\1/g)]
        .map(m => m[2])
        .filter(cls => /\bbackdrop-blur/.test(cls) && /\bbg-transparent\b/.test(cls))
        .map(cls => `${file}: ${cls}`)
    )

    expect(Object.keys(sources).length).toBeGreaterThan(50)
    expect(offenders).toEqual([])
  })
})

describe('conversation text size', () => {
  const rem = (name: string) => parseFloat(declared(STYLES, name) ?? 'NaN')

  it('the transcript reads larger than UI chrome', () => {
    // Spec: conversation text 13px -> 14px, UI chrome keeps its size.
    expect(rem('transcript-font-size')).toBeGreaterThan(rem('conversation-text-font-size'))
  })

  it('transcript surfaces use the transcript size', () => {
    for (const slot of ['aui_assistant-message-content', 'aui_user-message-root', 'composer-rich-input']) {
      const rules = [...STYLES.matchAll(new RegExp(`\\[data-slot='${slot}'\\][^{]*\\{([^}]*)\\}`, 'g'))]
        .map(m => m[1])
        .join('\n')

      expect(rules, slot).toMatch(/font-size:\s*var\(--transcript-font-size\)/)
    }

    const transcript = import.meta.glob<string>(
      ['../components/assistant-ui/thread.tsx', '../components/assistant-ui/markdown-text.tsx'],
      { eager: true, import: 'default', query: '?raw' }
    )

    expect(Object.keys(transcript)).toHaveLength(2)

    for (const [file, src] of Object.entries(transcript)) {
      expect(src, file).not.toContain('--conversation-text-font-size')
    }
  })
})

describe('tool rows', () => {
  it('an open row is exempt from the transparent scaffolding rule', () => {
    // Tool rows are forced transparent with !important; without the exemption
    // an open row's fill never paints.
    const selectors = [...STYLES.matchAll(/([^{}]*)\{\s*background:\s*transparent\s*!important;\s*\}/g)]
      .map(m => m[1])
      .filter(sel => sel.includes("[data-slot='tool-block']"))

    expect(selectors.length).toBeGreaterThan(0)

    for (const sel of selectors) {
      expect(sel).not.toMatch(/\[data-slot='tool-block'\](?!:not\(\[data-open\]\))/)
    }
  })
})

describe('empty session composer', () => {
  const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const body = (selector: string) => new RegExp(`${escape(selector)}\\s*\\{([^}]*)\\}`).exec(STYLES)?.[1] ?? ''
  const EMPTY = "[data-slot='composer-root'][data-empty-session]"

  it('sits mid-pane and drops the docked fade', () => {
    expect(body(EMPTY)).toMatch(/top:[^;]*var\(--empty-composer-top/)
    expect(body(EMPTY)).toMatch(/bottom:\s*auto/)
    expect(body(`${EMPTY} > .pointer-events-none`)).toMatch(/display:\s*none/)
  })

  it('rides up instead of pushing its controls out of the pane', () => {
    // A long draft or a stack of attachments grows the composer downward.
    // The greeting above it follows the same clamped edge.
    expect(body(EMPTY)).toMatch(/top:\s*var\(--empty-composer-top-fit\)/)
    expect(declared(STYLES, 'empty-composer-top-fit')).toMatch(/^min\([^;]*var\(--composer-measured-height\)/)
  })

  it('caps upward drawers to the room above it', () => {
    // Slash and @ drawers open upward; mid-pane there is only ~55% of the
    // pane above the composer, and the pane clips.
    expect(body(EMPTY)).toMatch(/--completion-drawer-max:[^;]*cqh/)
    expect(body("[data-slot='chat-pane']")).toMatch(/container-type:\s*size/)
    expect(COMPLETION_DRAWER_CLASS).toContain('var(--completion-drawer-max')
  })
})

describe('the janus look', () => {
  it.each(MODES)('janus/%s pins surfaces and turns the effects off', mode => {
    const css = themeCssVars(deriveTheme('janus', mode), mode)

    for (const k of SURFACES) {
      expect(css.vars[`--theme-mix-${k}`]).toBe('100%')
    }

    expect(css.vars['--theme-accent-tint']).toBe('0')
    expect(css.vars['--tool-row-rest-opacity']).toBe('1')
    expect(Number(css.vars['--radius-scalar'])).toBeGreaterThan(0.2)
    expect(css.vars['--dt-font-display']).toContain('Georgia')
    expect(css.data).toMatchObject({ janusGlass: 'off', janusArcRing: 'off' })
    expect(css.fontUrl).toBeUndefined()
  })

  it('classic keeps the old janus palette', () => {
    expect(classicTheme.colors.primary).toBe('#0053FD')
    expect(classicTheme.colors.background).toBe('#F8FAFF')
    expect(classicTheme.darkColors?.background).toBe('#0D2F86')
    expect(classicTheme.look).toBeUndefined()
  })
})

describe('normalizeSkin', () => {
  it('keeps built-ins, including classic', () => {
    expect(normalizeSkin('classic')).toBe('classic')
    expect(normalizeSkin('midnight')).toBe('midnight')
  })

  it.each(['default', 'gold', null, undefined, 'nope'])('sends %s to janus', name => {
    expect(normalizeSkin(name)).toBe('janus')
  })
})
