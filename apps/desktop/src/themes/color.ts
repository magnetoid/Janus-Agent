/**
 * Colour math for desktop themes: hex parsing, sRGB mixing (matching CSS
 * `color-mix(in srgb, …)`), alpha blending and WCAG contrast.
 */

export type Rgb = [number, number, number]

export function hexToRgb(hex: string): Rgb | null {
  const clean = hex.trim().replace(/^#/, '')

  if (!/^[0-9a-f]{6}$/i.test(clean)) {
    return null
  }

  return [0, 2, 4].map(i => parseInt(clean.slice(i, i + 2), 16)) as Rgb
}

export const rgbToHex = ([r, g, b]: Rgb) =>
  `#${[r, g, b].map(n => Math.round(n).toString(16).padStart(2, '0')).join('')}`

/** Moves `a` toward `b` by `amount` (0–1). Non-hex input returns `a`. */
export function mix(a: string, b: string, amount: number): string {
  const ar = hexToRgb(a)
  const br = hexToRgb(b)

  return ar && br
    ? rgbToHex([ar[0] + (br[0] - ar[0]) * amount, ar[1] + (br[1] - ar[1]) * amount, ar[2] + (br[2] - ar[2]) * amount])
    : a
}

export function relativeLuminance([r, g, b]: Rgb): number {
  const [lr, lg, lb] = [r, g, b].map(v => {
    const c = v / 255

    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })

  return 0.2126 * lr + 0.7152 * lg + 0.0722 * lb
}

export function readableOn(hex: string): string {
  const rgb = hexToRgb(hex)

  if (!rgb) {
    return '#ffffff'
  }

  return relativeLuminance(rgb) > 0.58 ? '#161616' : '#ffffff'
}

const COLOR_MIX_RE = /^color-mix\(\s*in\s+srgb\s*,\s*(#[0-9a-f]{6})\s+([\d.]+)%\s*,\s*(#[0-9a-f]{6})\s*\)$/i

/** CSS `color-mix(in srgb, a aPercent%, b)` for two hex colours. */
export function mixHex(a: string, b: string, aPercent: number): string {
  return mix(b, a, aPercent / 100)
}

/** Parses `#rrggbb` or `color-mix(in srgb, #hex N%, #hex)`; anything else is null. */
export function parseColor(value: string): Rgb | null {
  const hex = hexToRgb(value)

  if (hex) {
    return hex
  }

  const m = COLOR_MIX_RE.exec(value.trim())

  return m ? hexToRgb(mixHex(m[1], m[3], Number(m[2]))) : null
}

/** `fg` at `alpha` (0–1) composited over an opaque `bg`. */
export function blendOver(fg: string, bg: string, alpha: number): string {
  return mix(bg, fg, alpha)
}

/** WCAG 2.x contrast ratio between two opaque colours. */
export function contrastRatio(a: string, b: string): number {
  const ar = parseColor(a)
  const br = parseColor(b)

  if (!ar || !br) {
    throw new Error(`contrastRatio: unparseable colour ${ar ? b : a}`)
  }

  const [hi, lo] = [relativeLuminance(ar), relativeLuminance(br)].sort((x, y) => y - x)

  return (hi + 0.05) / (lo + 0.05)
}
