/**
 * Pure theme → CSS translation. `applyTheme()` writes what this returns onto
 * :root; tests use it (and `renderedColors`) without a DOM.
 *
 * The constants mirror the fallbacks in styles.css (`:root` / `:root.dark`);
 * `css-vars.test.ts` keeps the two in step.
 */

import { mixHex, parseColor, readableOn, rgbToHex } from './color'
import { renderedModeFor } from './palette'
import { DEFAULT_TYPOGRAPHY } from './presets'
import type { DesktopTheme, DesktopThemeLook } from './types'

type Scheme = 'light' | 'dark'

export type SurfaceKey = 'chrome' | 'sidebar' | 'card' | 'elevated' | 'bubble'
export type RenderedSurface = 'background' | 'sidebar' | 'card' | 'popover' | 'bubble'

const SURFACE_KEYS: readonly SurfaceKey[] = ['chrome', 'sidebar', 'card', 'elevated', 'bubble']

export const LOOK_DEFAULTS: Required<DesktopThemeLook> = {
  pinSurfaces: false,
  accentTint: 1,
  radiusScalar: 0.2,
  backdrop: true,
  glass: true,
  arcRing: true,
  dimToolRows: true
}

export const resolveLook = (theme: DesktopTheme): Required<DesktopThemeLook> => ({ ...LOOK_DEFAULTS, ...theme.look })

/** Percent of each surface seed kept when blending with the neutral greys. */
export const LEGACY_MIXES: Record<Scheme, Record<SurfaceKey, number>> = {
  light: { chrome: 92, sidebar: 100, card: 22, elevated: 28, bubble: 0 },
  dark: { chrome: 74, sidebar: 100, card: 38, elevated: 46, bubble: 46 }
}

export const NEUTRALS: Record<Scheme, { chrome: string; sidebar: string; card: string }> = {
  light: { chrome: '#f3f3f3', sidebar: '#f3f3f3', card: '#fcfcfc' },
  dark: { chrome: '#0d0d0e', sidebar: '#0a0a0b', card: '#161618' }
}

/** Foreground alpha (percent) of each `--ui-text-*` tier. */
export const TEXT_TIER_ALPHA = { primary: 94, secondary: 74, tertiary: 54, quaternary: 36 } as const

export const TOOL_ROW_REST_OPACITY = 0.67

const PINNED_MIXES: Record<SurfaceKey, number> = { chrome: 100, sidebar: 100, card: 100, elevated: 100, bubble: 100 }

const surfaceMixes = (look: Required<DesktopThemeLook>, scheme: Scheme) =>
  look.pinSurfaces ? PINNED_MIXES : LEGACY_MIXES[scheme]

export interface ResolvedTypography {
  fontSans: string
  fontMono: string
  fontDisplay: string
  fontUrl?: string
}

/** A skin's fonts over the defaults — never another skin's. */
export function resolveTypography(theme: DesktopTheme): ResolvedTypography {
  const typo = { ...DEFAULT_TYPOGRAPHY, ...theme.typography }

  return { ...typo, fontDisplay: typo.fontDisplay ?? typo.fontSans }
}

export interface ThemeCss {
  colorScheme: Scheme
  vars: Record<string, string>
  data: { janusTheme: string; janusMode: string; janusGlass: 'on' | 'off'; janusArcRing: 'on' | 'off' }
  fontUrl?: string
}

export function themeCssVars(theme: DesktopTheme, mode: Scheme): ThemeCss {
  const c = theme.colors
  const look = resolveLook(theme)
  const typo = resolveTypography(theme)
  const colorScheme = renderedModeFor(c, mode)
  const isDark = colorScheme === 'dark'
  const midground = c.midground ?? c.ring
  const skinName = theme.name.endsWith(`-${mode}`) ? theme.name.slice(0, -mode.length - 1) : theme.name
  const mixes = surfaceMixes(look, colorScheme)

  // Brand seeds feed every glass + shadcn token via `color-mix()` in styles.css.
  const seeds: Record<string, string> = {
    '--theme-foreground': c.foreground,
    '--theme-primary': c.primary,
    '--theme-secondary': c.secondary,
    '--theme-accent-soft': c.accent,
    '--theme-midground': midground,
    '--theme-warm': c.primary,
    '--theme-background-seed': c.background,
    '--theme-sidebar-seed': c.sidebarBackground ?? c.background,
    '--theme-card-seed': c.card,
    '--theme-elevated-seed': c.popover,
    '--theme-bubble-seed': c.userBubble ?? c.popover
  }

  // Set inline so active-skin values survive the boot-time paint.
  const mixVars = Object.fromEntries(SURFACE_KEYS.map(k => [`--theme-mix-${k}`, `${mixes[k]}%`]))

  // shadcn/Tailwind tokens that aren't derived from the seed chain.
  const palette: Record<string, string> = {
    '--dt-primary-foreground': c.primaryForeground,
    '--dt-secondary-foreground': c.secondaryForeground,
    '--dt-accent-foreground': c.accentForeground,
    '--dt-border': c.border,
    '--dt-input': c.input,
    '--dt-ring': c.ring,
    '--dt-muted': c.muted,
    '--dt-midground-foreground': c.midgroundForeground ?? readableOn(midground),
    '--dt-composer-ring': c.composerRing ?? midground,
    '--dt-destructive': c.destructive,
    '--dt-destructive-foreground': c.destructiveForeground,
    '--dt-sidebar-border': c.sidebarBorder ?? c.border,
    '--dt-user-bubble-border': c.userBubbleBorder ?? c.border,
    '--dt-font-sans': typo.fontSans,
    '--dt-font-mono': typo.fontMono,
    '--noise-opacity-mul': isDark ? 'calc(0.04 / 0.21)' : 'calc(0.34 / 0.21)'
  }

  const lookVars: Record<string, string> = {
    '--dt-font-display': typo.fontDisplay,
    '--theme-accent-tint': String(look.accentTint),
    '--radius-scalar': String(look.radiusScalar),
    '--tool-row-rest-opacity': String(look.dimToolRows ? TOOL_ROW_REST_OPACITY : 1)
  }

  return {
    colorScheme,
    vars: { ...seeds, ...mixVars, ...palette, ...lookVars },
    data: {
      janusTheme: skinName,
      janusMode: colorScheme,
      janusGlass: look.glass ? 'on' : 'off',
      janusArcRing: look.arcRing ? 'on' : 'off'
    },
    fontUrl: typo.fontUrl
  }
}

export interface RenderedColors {
  isDark: boolean
  foreground: string
  primary: string
  primaryForeground: string
  surfaces: Record<RenderedSurface, string>
}

/** The opaque colours a skin actually paints, after the styles.css blends. */
export function renderedColors(theme: DesktopTheme, mode: Scheme): RenderedColors {
  const c = theme.colors
  const scheme = renderedModeFor(c, mode)
  const mixes = surfaceMixes(resolveLook(theme), scheme)
  const n = NEUTRALS[scheme]

  const hex = (token: string, value: string) => {
    const rgb = parseColor(value)

    if (!rgb) {
      throw new Error(`${theme.name}: unparseable ${token} "${value}"`)
    }

    return rgbToHex(rgb)
  }

  const surface = (token: string, seed: string, neutral: string, pct: number) => mixHex(hex(token, seed), neutral, pct)

  return {
    isDark: scheme === 'dark',
    foreground: hex('foreground', c.foreground),
    primary: hex('primary', c.primary),
    primaryForeground: hex('primaryForeground', c.primaryForeground),
    surfaces: {
      background: surface('background', c.background, n.chrome, mixes.chrome),
      sidebar: surface('sidebarBackground', c.sidebarBackground ?? c.background, n.sidebar, mixes.sidebar),
      card: surface('card', c.card, n.card, mixes.card),
      popover: surface('popover', c.popover, n.card, mixes.elevated),
      bubble: surface('userBubble', c.userBubble ?? c.popover, n.card, mixes.bubble)
    }
  }
}
