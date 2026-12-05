import { describe, expect, it } from 'vitest'

import { blendOver, contrastRatio } from './color'
import { renderedColors, TEXT_TIER_ALPHA } from './css-vars'
import { deriveTheme } from './palette'
import { BUILTIN_THEME_LIST } from './presets'

const MODES = ['light', 'dark'] as const

const TEXT_FLOORS = [
  ['primary', 4.5],
  ['secondary', 4.5],
  ['tertiary', 3]
] as const

/** Every `<skin>/<mode>/<check>[/<surface>]` that misses its floor, as rendered. */
function failures(): string[] {
  const out: string[] = []

  for (const t of BUILTIN_THEME_LIST) {
    for (const mode of MODES) {
      const r = renderedColors(deriveTheme(t.name, mode), mode)

      for (const s of ['background', 'sidebar', 'card', 'bubble'] as const) {
        for (const [tier, floor] of TEXT_FLOORS) {
          const text = blendOver(r.foreground, r.surfaces[s], TEXT_TIER_ALPHA[tier] / 100)

          if (contrastRatio(text, r.surfaces[s]) < floor) {
            out.push(`${t.name}/${mode}/text-${tier}/${s}`)
          }
        }
      }

      for (const s of ['background', 'sidebar', 'card'] as const) {
        if (contrastRatio(r.primary, r.surfaces[s]) < 3) {
          out.push(`${t.name}/${mode}/accent/${s}`)
        }
      }

      // The Button `default` variant puts text labels on `primary`, so 4.5.
      if (contrastRatio(r.primaryForeground, r.primary) < 4.5) {
        out.push(`${t.name}/${mode}/on-accent`)
      }
    }
  }

  return out
}

// Skins that already missed a floor when this test was added — all in the
// light palettes synthesized for dark-only skins (`synthLightColors`). Never
// add janus; remove an entry once its skin is fixed (the last test enforces it).
const KNOWN_EXCEPTIONS = new Set<string>([
  'midnight/light/on-accent',
  'ember/light/accent/sidebar',
  'ember/light/on-accent',
  'mono/light/accent/background',
  'mono/light/accent/sidebar',
  'mono/light/accent/card',
  'mono/light/on-accent',
  'cyberpunk/light/accent/background',
  'cyberpunk/light/accent/sidebar',
  'cyberpunk/light/accent/card',
  'slate/light/accent/background',
  'slate/light/accent/sidebar',
  'slate/light/accent/card',
  'slate/light/on-accent'
])

describe('skin contrast floors', () => {
  it('the default skin meets every floor', () => {
    expect(failures().filter(f => f.startsWith('janus/'))).toEqual([])
  })

  it('other skins add no new failures', () => {
    expect(failures().filter(f => !KNOWN_EXCEPTIONS.has(f))).toEqual([])
  })

  it('every known exception still fails', () => {
    const now = new Set(failures())

    expect([...KNOWN_EXCEPTIONS].filter(k => !now.has(k))).toEqual([])
  })
})
