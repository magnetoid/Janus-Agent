import { describe, expect, it } from 'vitest'

import { blendOver, contrastRatio, mixHex, parseColor } from './color'

describe('color math', () => {
  it('parses hex and two-hex color-mix, rejects the rest', () => {
    expect(parseColor('#ffffff')).toEqual([255, 255, 255])
    expect(parseColor('color-mix(in srgb, #0053FD 6%, #FFFFFF)')).toEqual(parseColor(mixHex('#0053FD', '#FFFFFF', 6)))
    expect(parseColor('color-mix(in srgb, #0053FD 22%, transparent)')).toBeNull()
  })

  it('mixHex follows CSS color-mix percentages', () => {
    expect(mixHex('#000000', '#ffffff', 25)).toBe('#bfbfbf')
  })

  it('blendOver returns the ends at alpha 1 and 0', () => {
    expect(blendOver('#123456', '#abcdef', 1)).toBe('#123456')
    expect(blendOver('#123456', '#abcdef', 0)).toBe('#abcdef')
  })

  it('contrastRatio matches WCAG reference points', () => {
    expect(contrastRatio('#000000', '#ffffff')).toBeCloseTo(21, 1)
    expect(contrastRatio('#767676', '#ffffff')).toBeCloseTo(4.54, 2)
    expect(contrastRatio('#777777', '#777777')).toBeCloseTo(1, 5)
  })
})
