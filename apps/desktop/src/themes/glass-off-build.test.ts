import { transform } from 'lightningcss'
import { describe, expect, it } from 'vitest'

import STYLES from '../styles.css?raw'

// The production build minifies styles.css with lightningcss (through
// @tailwindcss/vite), using these browser targets. A rule can read right in
// the source and still lose a declaration there, so this runs the glass-off
// rule through the same minifier.
const TAILWIND_BUILD_TARGETS = { chrome: 7274496, firefox: 8388608, ios_saf: (16 << 16) | 1024, safari: (16 << 16) | 1024 }

function minified(css: string): string {
  const { code } = transform({ code: new TextEncoder().encode(css), filename: 'styles.css', minify: true, targets: TAILWIND_BUILD_TARGETS })

  return new TextDecoder().decode(code)
}

describe('glass off after the production CSS minifier', () => {
  it('still clears the standard backdrop-filter that Chromium applies', () => {
    const rule = STYLES.match(/:root\[data-janus-glass='off'\] \*,[^{]*\{[^}]*\}/)?.[0]
    expect(rule).toBeDefined()

    const out = minified(rule!)
    expect(out).toMatch(/(^|[;{])backdrop-filter:none!important/)
  })
})
