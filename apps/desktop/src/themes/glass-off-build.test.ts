import { transform } from 'lightningcss'
import { describe, expect, it } from 'vitest'

import STYLES from '../styles.css?raw'

// The production build minifies styles.css with lightningcss (through
// @tailwindcss/vite), using these browser targets. A rule can read right in
// the source and still lose a declaration there: of a backdrop-filter and
// -webkit-backdrop-filter pair, lightningcss keeps only the last one, so with
// the -webkit- copy last, Chromium (which reads the standard property) gets no
// blur at all. These tests run the rules through the same minifier.
const TAILWIND_BUILD_TARGETS = { chrome: 7274496, firefox: 8388608, ios_saf: (16 << 16) | 1024, safari: (16 << 16) | 1024 }

function minified(css: string): string {
  const { code } = transform({
    code: new TextEncoder().encode(css),
    errorRecovery: true,
    filename: 'styles.css',
    minify: true,
    targets: TAILWIND_BUILD_TARGETS
  })

  return new TextDecoder().decode(code)
}

// Innermost `selector { declarations }` blocks that set a backdrop-filter.
function backdropFilterRules(css: string): string[] {
  return (css.match(/[^{}]+\{[^{}]*backdrop-filter[^{}]*\}/g) ?? []).map(rule => rule.trim())
}

describe('backdrop-filter after the production CSS minifier', () => {
  it('still clears the standard backdrop-filter when glass is off', () => {
    const rule = STYLES.match(/:root\[data-janus-glass='off'\] \*,[^{]*\{[^}]*\}/)?.[0]
    expect(rule).toBeDefined()

    const out = minified(rule!)
    expect(out).toMatch(/(^|[;{])backdrop-filter:none!important/)
  })

  it('keeps the standard property in every rule that sets one', () => {
    const rules = backdropFilterRules(STYLES)
    expect(rules.length).toBeGreaterThan(0)

    for (const rule of rules) {
      expect(minified(rule), rule).toMatch(/(^|[;{])backdrop-filter:/)
    }
  })
})
