# Desktop Claude Code–style look Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the Janus desktop app a warm, calm, Claude Code–style look as its default skin, keep the old look as `classic`, and restyle the shell, chat and overlays to match, in four PRs.

**Architecture:** Step 1 turns theme application into a pure function (`themeCssVars`) driven by a new optional `look` block on `DesktopTheme`, adds CSS hooks keyed to the variables and data attributes it emits, and swaps the `janus` palettes. Steps 2–4 change component classes once, through tokens, so every skin gets the new shapes in its own colours.

**Tech Stack:** Electron 45, React 19, Tailwind v4, Radix, vitest (jsdom), Playwright `_electron` for screenshots.

**Spec:** `docs/superpowers/specs/2026-12-05-desktop-claude-code-look-design.md`

All paths below are relative to `apps/desktop/` unless they start with `$WT` (the worktree root) or `$SCRATCH`:

```bash
SCRATCH=/private/tmp/claude-502/-Users-magnetoid-c-janus/34e7d845-fdee-4a3f-96b1-df2ebd189022/scratchpad
WT=$SCRATCH/wt-desk
```

## Global Constraints

- Restyle through tokens, theme fields and shared components (`src/components/ui/*`), following `DESIGN.md`; do not hard-code the new palette into feature components.
- The theme model stays backwards compatible: every new field is optional, and a skin that sets none of them renders exactly as it does today.
- Skins control colours, fonts, radius and effects; shapes and layout are the app's and change for every skin.
- No Anthropic or Claude logos, names, mascots, illustrations or licensed typefaces. The new skin loads no web font.
- Visible keyboard focus rings stay off (`styles.css:583-596`, `DESIGN.md` → Affordances).
- Every new or changed UI string (through `useI18n()`) goes into `en`, `ja`, `zh`, `zh-hant`. The English-only intro copy stays English-only.
- Keep the `data-slot` names `streaming.test.tsx` queries (`aui_thread-content`, `code-card`, `aui_thinking-disclosure`, `aui_reasoning-text`, `aui_todo-hoisted`, `aui_composer-clearance`), the pane-shell grid and the title-bar math.
- Out of scope: the 193 ad-hoc `text-[…rem]` sizes, raw Tailwind colour classes, terminal/ANSI/platform/profile/syntax colours, `web/`, the TUI, the CLI.
- Desktop CI green on every PR: `npm run type-check`, `npm run lint` (0 errors), `npm run test:ui`, `npm run test:desktop:platforms`, `npx vite build`.
- One PR per step, merged only on the user's word. Start each later step from `main` after the previous PR merges; if the user wants to go on before that, branch from the previous step's branch and rebase onto `main` after its squash-merge (AGENTS.md → stale-branch squash reverts).
- Screenshots never touch the real `~/.janus` (throwaway `JANUS_HOME`, no API keys) and are never committed.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.

**Full desktop check** (referenced by every PR task):

```bash
cd $WT/apps/desktop && npm run type-check && npm run lint && npx vitest run --environment jsdom --maxWorkers=2 && npm run test:desktop:platforms && npx vite build
```

Expected: tsc clean, eslint 0 errors, all vitest files pass, `node --test` all pass, `✓ built`.

## Review Focus

1. **Upgrading user whose stored skin is `janus` (or nothing, or a retired name).** They get the new look on first launch, Classic is selectable and persists, retired names still fall back to `janus`. Test: `normalizeSkin` cases in Task 4.
2. **Glass off over translucent surfaces.** With blur gone, the composer's 72% / 48% (scrolled-up) / 85% (focus) card layers would show transcript text through them. Expect opaque surfaces whenever `data-janus-glass='off'`. Test: CSS wiring test in Task 3 asserts the glass-off rule sets every `--composer-surface-alpha*` to `100%`.
3. **Windows and Linux fonts.** `ui-serif` and SF fonts don't exist there (and Chromium may not map `ui-serif` at all). The display stack must fall back to Georgia/serif and still render emoji. Test: the emoji-fallback test covers `fontDisplay` (Task 2), and Task 4 records which face Electron actually renders on macOS.
4. **Empty session → first message → back to a new session.** The composer must move from under the greeting to the bottom, and back, without overlapping the intro or the first message. Test: Task 7's screenshot sequence (empty, seeded transcript, new session again).
5. **Other skins in synthesized light mode** (Midnight, Ember, Mono, Cyberpunk, Slate have no hand-tuned light palette). Their rendered values must not move. Test: the "no `look` emits today's values" test in Task 2 runs every built-in skin in both modes.

---

## Task 0: Screenshot harness (scratch, not committed)

**Files:**
- Create: `$SCRATCH/desk-diag/seed-transcript.py`
- Create: `$SCRATCH/desk-diag/shots.cjs`

**Interfaces:**
- Produces: `python seed-transcript.py <janus_home>`, which creates one session titled `Design sample`. `shots.cjs`, driven by env `OUT` (dir), `LABEL` (filename prefix), `SKINS` (comma list, default `janus`), `MODES` (default `light,dark`), `SEED=1` (open the seeded session), `VIEWS` (comma list of `empty`, `session`, `settings`, `palette`; default `empty`). It writes `$OUT/$LABEL-<skin>-<mode>-<view>.png`.

- [ ] **Step 1: Write `seed-transcript.py`.** Run it with `$WT/.venv/bin/python -I` (the `.venv` symlink in `$WT`), with `JANUS_HOME` set to the argument before importing `janus_state`.
  - Call `SessionDB(Path(home) / 'state.db')`, then `create_session(sid, source='tui', model='sample-model')` and `set_session_title(sid, 'Design sample')`.
  - Append these messages, in order:
    1. A user message.
    2. An assistant message with markdown (a heading, a list, inline code and a fenced `python` block).
    3. An assistant message with `tool_calls=[{'id': 'call_1', 'type': 'function', 'function': {'name': 'terminal', 'arguments': '{"command": "ls -la"}'}}]`.
    4. A `role='tool'` message with `tool_call_id='call_1'` and `tool_name='terminal'`, holding a few lines of output.
    5. A second tool call and result whose content is a JSON error.
    6. A final assistant paragraph.
- [ ] **Step 2: Write `shots.cjs`** from `$SCRATCH/desk-diag/shell2.cjs`, keeping its env stripping, throwaway `JANUS_HOME`, ready-wait loop and onboarding-hiding. Add these changes:
  - Run the seed script into `JANUS_HOME` before launch when `SEED=1`.
  - For each skin and mode, set `janus-desktop-theme-v2` and `janus-desktop-mode-v1` in localStorage, reload and wait 6 s.
  - Per view:
    - `session`: click the text `Design sample` in the sidebar.
    - `settings`: press `Meta+,`.
    - `palette`: press `Meta+K`.
    - `empty`: take the screenshot as is.
  - Screenshot with `animations: 'disabled', timeout: 15000`.
- [ ] **Step 3: Take the "before" set.**

```bash
cd $WT/apps/desktop && npx vite build
JANUS_ROOT=$WT PW_CORE=$SCRATCH/pw/node_modules/playwright-core OUT=$SCRATCH/desk-shots/before LABEL=before \
  SKINS=janus,midnight SEED=1 VIEWS=empty,session,settings,palette node $SCRATCH/desk-diag/shots.cjs
```

Expected: 16 PNGs. Open two of them to confirm the session view shows the transcript with tool rows.

---

## Step 1 PR — Foundation (branch `feat/desktop-claude-code-look`)

### Task 1: Colour math module

**Files:**
- Create: `src/themes/color.ts`
- Modify: `src/themes/context.tsx` (remove `hexToRgb`, `rgbToHex`, `mix`, `readableOn`; import them)
- Test: `src/themes/color.test.ts`

**Interfaces:**
- Produces:
  - `type Rgb = [number, number, number]`
  - `hexToRgb(hex: string): Rgb | null`, `rgbToHex(rgb: Rgb): string`, `mix(a: string, b: string, amount: number): string` and `readableOn(hex: string): string`, moved unchanged
  - `parseColor(value: string): Rgb | null`: accepts `#rrggbb` and `color-mix(in srgb, #hex N%, #hex)`; returns null for anything else, including `transparent`
  - `mixHex(a: string, b: string, aPercent: number): string`: CSS `color-mix(in srgb, a aPercent%, b)`
  - `blendOver(fg: string, bg: string, alpha: number): string`: `alpha` is in 0–1
  - `contrastRatio(a: string, b: string): number`: WCAG 2.x

- [ ] **Step 1: Write the failing test**

```ts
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
```

- [ ] **Step 2: Run it and confirm it fails.** Run `cd $WT/apps/desktop && npx vitest run --environment jsdom src/themes/color.test.ts`. Expected: FAIL (cannot resolve `./color`).
- [ ] **Step 3: Implement `src/themes/color.ts`** with the signatures above, and repoint `context.tsx` at it.
- [ ] **Step 4: Run it and confirm it passes**, along with `npm run type-check`.
- [ ] **Step 5: Commit** (`refactor(desktop): move theme colour math into themes/color.ts`).

### Task 2: Theme `look`, pure CSS-variable generation, no font inheritance

**Files:**
- Modify: `src/themes/types.ts`
- Create: `src/themes/palette.ts`. Move `synthLightColors`, `getBaseColors`, `deriveTheme`, `renderedModeFor`, `normalizeSkin` and `RETIRED_SKINS` here from `context.tsx`, and export them. `context.tsx` keeps re-exporting `getBaseColors`.
- Create: `src/themes/css-vars.ts`
- Modify: `src/themes/context.tsx`. `applyTheme` becomes: compute `themeCssVars(theme, mode)`, set `color-scheme`, `root.dataset.*`, `.dark`, every var, `setTitleBarTheme`, and inject `fontUrl`. Nothing else changes.
- Modify: `src/themes/presets.ts`. Add `CLASSIC_TYPOGRAPHY` (today's janus typography: Courier Prime mono plus its Google Fonts URL). Set `janusTheme.typography = CLASSIC_TYPOGRAPHY` and `monoTheme.typography = CLASSIC_TYPOGRAPHY`; Mono inherits Courier Prime today, so this keeps it.
- Test: `src/themes/css-vars.test.ts`, `src/themes/presets.test.ts` (extend the emoji test to `fontDisplay`)

**Interfaces:**
- Produces, in `types.ts`:
  ```ts
  export interface DesktopThemeLook {
    pinSurfaces?: boolean   // surfaces render as their seeds, no blend with app greys. Default false
    accentTint?: number     // 0–1 multiplier on accent tint in fills/hovers/hairlines. Default 1
    radiusScalar?: number   // multiplier for every --radius-* token. Default 0.2
    backdrop?: boolean      // statue image behind the chat. Default true
    glass?: boolean         // backdrop-filter blur on floating surfaces. Default true
    arcRing?: boolean       // animated ring on working sessions. Default true
    dimToolRows?: boolean   // tool/thinking rows rest at 0.67 opacity. Default true
  }
  // DesktopThemeTypography gains: fontDisplay?: string
  // DesktopTheme gains: look?: DesktopThemeLook
  ```
  There is no `noise` field: `--noise-opacity-mul` has no consumer in the renderer, so there is no noise layer to turn off. Keep writing it exactly as today.
- Produces, in `css-vars.ts`:
  - `type SurfaceKey = 'chrome' | 'sidebar' | 'card' | 'elevated' | 'bubble'`
  - `LOOK_DEFAULTS: Required<DesktopThemeLook>` and `resolveLook(theme: DesktopTheme): Required<DesktopThemeLook>`
  - `LEGACY_MIXES: Record<'light' | 'dark', Record<SurfaceKey, number>>`, set to `light {chrome 92, sidebar 100, card 22, elevated 28, bubble 0}` and `dark {chrome 74, sidebar 100, card 38, elevated 46, bubble 46}`
  - `NEUTRALS: Record<'light' | 'dark', { chrome: string; sidebar: string; card: string }>`, set to `light #f3f3f3 / #f3f3f3 / #fcfcfc` and `dark #0d0d0e / #0a0a0b / #161618`
  - `TEXT_TIER_ALPHA = { primary: 94, secondary: 74, tertiary: 54, quaternary: 36 }` and `TOOL_ROW_REST_OPACITY = 0.67`
  - `resolveTypography(theme): { fontSans: string; fontMono: string; fontDisplay: string; fontUrl?: string }`, which is `{ ...DEFAULT_TYPOGRAPHY, ...theme.typography }` with `fontDisplay` defaulting to `fontSans`. There is no inheritance from `janusTheme`.
  - `interface ThemeCss { colorScheme: 'light' | 'dark'; vars: Record<string, string>; data: { janusTheme: string; janusMode: string; janusGlass: 'on' | 'off'; janusArcRing: 'on' | 'off' }; fontUrl?: string }`
  - `themeCssVars(theme: DesktopTheme, mode: 'light' | 'dark'): ThemeCss`. It emits today's seeds and palette vars, plus:
    - the `--theme-mix-*` vars: `100%` for every surface when `pinSurfaces` is set, otherwise `LEGACY_MIXES`
    - `--theme-accent-tint`
    - `--radius-scalar`
    - `--dt-font-display`
    - `--tool-row-rest-opacity`: `TOOL_ROW_REST_OPACITY` when `dimToolRows` is set, else `1`
  - `renderedColors(theme, mode): { isDark: boolean; foreground: string; primary: string; primaryForeground: string; surfaces: Record<'background' | 'sidebar' | 'card' | 'popover' | 'bubble', string> }`. Each surface is `mixHex(seed, neutral, mix)` using the same seeds, neutrals and mixes `themeCssVars` emits:
    - background = chrome
    - popover = elevated with the card neutral
    - bubble = the `userBubble ?? popover` seed with the card neutral

    It throws `Error('<skin>/<mode>: unparseable <token> "<value>"')` when a seed can't be parsed.

- [ ] **Step 1: Write the failing tests** in `css-vars.test.ts`:

```ts
const MODES = ['light', 'dark'] as const
const cases = BUILTIN_THEME_LIST.filter(t => !t.look).flatMap(t => MODES.map(m => [t.name, m] as const))

it.each(cases)('%s/%s without a look emits today’s values', (name, mode) => {
  const css = themeCssVars(deriveTheme(name, mode), mode)
  const mixes = LEGACY_MIXES[css.colorScheme]
  for (const k of ['chrome', 'sidebar', 'card', 'elevated', 'bubble'] as const) {
    expect(css.vars[`--theme-mix-${k}`]).toBe(`${mixes[k]}%`)
  }
  expect(css.vars['--theme-accent-tint']).toBe('1')
  expect(css.vars['--radius-scalar']).toBe('0.2')
  expect(css.vars['--tool-row-rest-opacity']).toBe('0.67')
  expect(css.vars['--dt-font-display']).toBe(css.vars['--dt-font-sans'])
  expect(css.data).toMatchObject({ janusGlass: 'on', janusArcRing: 'on' })
})

it('a skin never inherits another skin’s fonts', () => {
  for (const t of BUILTIN_THEME_LIST) {
    const typo = resolveTypography(t)
    expect(typo.fontUrl).toBe(t.typography?.fontUrl)
    expect(typo.fontMono).toBe(t.typography?.fontMono ?? DEFAULT_TYPOGRAPHY.fontMono)
  }
})

it('styles.css fallbacks mirror the TS constants', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8')
  for (const [tier, pct] of Object.entries(TEXT_TIER_ALPHA)) {
    expect(css).toContain(`--ui-text-${tier}: color-mix(in srgb, var(--ui-base) ${pct}%, transparent)`)
  }
  // :root block holds the light neutrals and mixes, :root.dark the dark ones
  // (split the file at ':root.dark {' and check each half).
})
```

  Write the `:root` / `:root.dark` half of the last test in full: check `--theme-neutral-chrome|sidebar|card` against `NEUTRALS` and `--theme-mix-chrome|card|elevated|bubble` against `LEGACY_MIXES` in each half. Extend `presets.test.ts`'s stack list with `[`${theme.name}.fontDisplay`, theme.typography?.fontDisplay]`.
- [ ] **Step 2: Run them and confirm they fail.** Run `npx vitest run --environment jsdom src/themes/`. Expected: FAIL on the missing `./css-vars`.
- [ ] **Step 3: Implement** `types.ts`, `palette.ts`, `css-vars.ts`, the slimmer `applyTheme`, and the `CLASSIC_TYPOGRAPHY` change.
- [ ] **Step 4: Run `src/themes/` and `npm run type-check`.** Expected: PASS.
- [ ] **Step 5: Commit** (`refactor(desktop): derive theme CSS from a pure themeCssVars with an optional look`).

### Task 3: CSS hooks for the look, and radius out of the backdrop

**Files:**
- Modify: `src/styles.css`
- Modify: `src/components/Backdrop.tsx`. Remove the `UI / Shape` leva control and its `--radius-scalar` effect (lines 57–65).
- Modify: `src/app/chat/index.tsx:329`. Render `<Backdrop />` only when `resolveLook(useTheme().theme).backdrop`.
- Modify: `src/app/chat/composer/index.tsx:1510-1520`. Use the three alpha variables below instead of the literal 72%, 48% and 85%.
- Test: `src/themes/css-vars.test.ts` (add the CSS wiring test)

**Interfaces:**
- Consumes: `themeCssVars` vars and data from Task 2.
- Produces, in CSS:
  - `--font-display: var(--dt-font-display, var(--dt-font-sans))` in `@theme inline`.
  - `--radius-scalar: 0.2` in `:root`; today's runtime value moves into the CSS default.
  - Every `--theme-(fill|stroke|row|control)-*-accent-mix: N%` becomes `calc(N% * var(--theme-accent-tint, 1))`. So do the literal accent percentages in `--ui-bg-card`, `--ui-sash-hover-border` and `--ui-sash-hover-background`.
  - `--composer-surface-alpha: 72%`, `--composer-surface-alpha-scrolled: 48%` and `--composer-surface-alpha-focus: 85%` in `:root`.
  - `:root[data-janus-glass='off']`:
    - sets all three composer alphas to `100%`;
    - sets `backdrop-filter: none !important; -webkit-backdrop-filter: none !important` on `*`, `*::before` and `*::after` beneath it.
  - `:root[data-janus-arc-ring='off'] .arc-border`:
    - no animation, and its `::before` hidden;
    - a static `box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--ui-accent) 45%, transparent)`.
  - The tool and thinking rest rule (`styles.css:1067`) uses `opacity: var(--tool-row-rest-opacity, 0.67)`.

- [ ] **Step 1: Write the failing test**

```ts
it('every switch themeCssVars can turn off has CSS behind it', () => {
  const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8')
  expect(css).toContain("--font-display: var(--dt-font-display, var(--dt-font-sans))")
  expect(css).toMatch(/:root\[data-janus-glass='off'\][^{]*\{[^}]*--composer-surface-alpha:\s*100%/)
  expect(css).toMatch(/:root\[data-janus-glass='off'\][^{]*\*[^{]*\{[^}]*backdrop-filter:\s*none !important/)
  expect(css).toContain(":root[data-janus-arc-ring='off'] .arc-border")
  expect(css).toMatch(/opacity:\s*var\(--tool-row-rest-opacity, 0\.67\)/)
  for (const m of css.matchAll(/--theme-(?:fill|stroke|row|control)-[\w-]+-accent-mix:\s*([^;]+);/g)) {
    expect(m[1]).toContain('var(--theme-accent-tint, 1)')
  }
})
```

- [ ] **Step 2: Run it and confirm it fails.**
- [ ] **Step 3: Make the CSS, Backdrop, chat index, composer and `applyTheme` changes.**
- [ ] **Step 4: Run `src/themes/` and `npm run type-check`.** Expected: PASS. No skin sets `look` yet, so this task must not change any pixel.
- [ ] **Step 5: Prove nothing moved.** Rebuild with `npx vite build`, run `shots.cjs` with `OUT=$SCRATCH/desk-shots/t3 LABEL=t3 SKINS=janus,midnight SEED=1 VIEWS=empty,session`, and compare against the matching "before" PNGs. Expected: the same image, apart from live content such as times.
- [ ] **Step 6: Commit** (`feat(desktop): CSS hooks for per-skin surfaces, accent tint, radius and effects`).

### Task 4: `classic` skin, the new `janus`, contrast floors, DESIGN.md

**Files:**
- Modify: `src/themes/presets.ts`
- Modify: `DESIGN.md` (sections: Stroke & color tokens, Buttons notes on radius, Iconography & brand; add a short "Skins and the look" section)
- Test: `src/themes/contrast.test.ts` (create) and `src/themes/css-vars.test.ts` (add janus and `normalizeSkin` cases)

**Interfaces:**
- Consumes: `renderedColors`, `TEXT_TIER_ALPHA` (Task 2), `contrastRatio` and `blendOver` (Task 1).
- Produces:
  - `classicTheme`: today's `janusTheme` object with `name: 'classic'`, `label: 'Classic'` and `description: 'Glass neutrals with blue accents'`, and no `look`.
  - `BUILTIN_THEMES` order: `janus`, `classic`, `midnight`, `ember`, `mono`, `cyberpunk`, `slate`.
  - The new `janusTheme`, with label `Janus` and description `Warm neutrals with a clay accent`.
  - `SERIF_DISPLAY = 'ui-serif, Georgia, "Times New Roman", serif, ' + EMOJI_FALLBACK`.

  New `janusTheme` values (starting points; tune on screen without breaking the contrast test):

  | field | light `colors` | dark `darkColors` |
  |---|---|---|
  | background | `#FAF9F5` | `#262624` |
  | foreground / cardForeground / popoverForeground / accentForeground | `#1F1E1B` | `#F1EFE8` |
  | card / popover | `#FFFFFF` | `#30302D` |
  | muted | `#F0EEE7` | `#2C2B29` |
  | mutedForeground | `#6F6C64` | `#A6A39A` |
  | primary / ring / midground / composerRing | `#B5583A` | `#D4825F` |
  | primaryForeground | `#FFFFFF` | `#262624` |
  | secondary | `#F0EEE7` | `#33322F` |
  | secondaryForeground | `#3D3A34` | `#D9D6CE` |
  | accent | `#ECE9E1` | `#3A3935` |
  | border / sidebarBorder | `#E6E3DA` | `#3A3935` |
  | input / userBubbleBorder | `#DEDAD0` | `#45433F` |
  | destructive / destructiveForeground | `#B42318` / `#FFFFFF` | `#E5675A` / `#1F1E1C` |
  | sidebarBackground | `#F3F1EA` | `#1F1E1C` |
  | userBubble | `#EFEDE6` | `#33322F` |

  - `typography: { fontSans: SYSTEM_SANS, fontMono: SYSTEM_MONO, fontDisplay: SERIF_DISPLAY }`, with no `fontUrl`.
  - `look: { pinSurfaces: true, accentTint: 0, radiusScalar: 0.6, backdrop: false, glass: false, arcRing: false, dimToolRows: false }`.
  - The light primary is `#B5583A`, darker than the spec's starting `#C2613F`. White on `#C2613F` is 4.14:1, and the `Button` `default` variant puts text labels on `primary`, so on-accent is held to 4.5:1. White on `#B5583A` is 4.75:1, and the colour sits at 4.2–4.5:1 on the light surfaces.

- [ ] **Step 1: Write the failing tests**

```ts
// contrast.test.ts
const MODES = ['light', 'dark'] as const
const TEXT_FLOORS = [['primary', 4.5], ['secondary', 4.5], ['tertiary', 3]] as const

function failures(): string[] {
  const out: string[] = []
  for (const t of BUILTIN_THEME_LIST) {
    for (const mode of MODES) {
      const r = renderedColors(deriveTheme(t.name, mode), mode)
      for (const s of ['background', 'sidebar', 'card', 'bubble'] as const) {
        for (const [tier, floor] of TEXT_FLOORS) {
          const text = blendOver(r.foreground, r.surfaces[s], TEXT_TIER_ALPHA[tier] / 100)
          if (contrastRatio(text, r.surfaces[s]) < floor) out.push(`${t.name}/${mode}/text-${tier}/${s}`)
        }
      }
      for (const s of ['background', 'sidebar', 'card'] as const) {
        if (contrastRatio(r.primary, r.surfaces[s]) < 3) out.push(`${t.name}/${mode}/accent/${s}`)
      }
      if (contrastRatio(r.primaryForeground, r.primary) < 4.5) out.push(`${t.name}/${mode}/on-accent`)
    }
  }
  return out
}

// Skins that already miss a floor. Filled from the first run (Step 3); never add janus.
const KNOWN_EXCEPTIONS = new Set<string>([])

it('the default skin meets every floor', () => expect(failures().filter(f => f.startsWith('janus/'))).toEqual([]))
it('other skins add no new failures', () => expect(failures().filter(f => !KNOWN_EXCEPTIONS.has(f))).toEqual([]))
it('every known exception still fails', () => {
  const now = new Set(failures())
  expect([...KNOWN_EXCEPTIONS].filter(k => !now.has(k))).toEqual([])
})
```

  Add to `css-vars.test.ts`:
  - `normalizeSkin('classic') === 'classic'`
  - `normalizeSkin('default') === 'janus'`, and the same for `'gold'`, `null` and `'nope'`
  - for janus in both modes: every `--theme-mix-*` is `'100%'`, `--theme-accent-tint` is `'0'`, `data.janusGlass === 'off'`, `data.janusArcRing === 'off'`, `--tool-row-rest-opacity` is `'1'`, `Number(--radius-scalar) > 0.2`, `--dt-font-display` contains `'Georgia'`, and `fontUrl` is undefined
  - `classicTheme.colors` deep-equals the old janus light palette values, spot-checking `primary === '#0053FD'` and `background === '#F8FAFF'`
- [ ] **Step 2: Run them and confirm they fail.** Expected: the janus assertions fail.
- [ ] **Step 3: Implement the presets.** Run `contrast.test.ts` once and paste every non-janus failure key into `KNOWN_EXCEPTIONS`. If a janus key fails, tune that janus value instead.
- [ ] **Step 4: Run `src/themes/` and confirm all pass.**
- [ ] **Step 5: Update `DESIGN.md`.**
  - Skins set colours, fonts, radius and effects through `look`, while shapes are the app's.
  - The accent is only for the primary action, the composer and input focus glow, and live state.
  - `font-display` is the serif for greetings and page titles.
  - Radius comes from the skin's `radiusScalar`. Text buttons stay square only where the scalar is 0.2.
- [ ] **Step 6: Screenshots.**
  - Run `shots.cjs` with `OUT=$SCRATCH/desk-shots/step1 LABEL=after SKINS=janus,classic,midnight SEED=1 VIEWS=empty,session,settings,palette`.
  - Classic must match the "before" janus shots; midnight must match its "before" shots.
  - Record which serif face renders: in the driver, `getComputedStyle(document.querySelector('[data-slot=aui_intro] p')).fontFamily`, plus a visual check.
  - Send the after shots to the user with `SendUserFile`.
- [ ] **Step 7: Run the full desktop check.** Expected: all green.
- [ ] **Step 8: Commit** (`feat(desktop): warm Claude Code-style janus skin; old look kept as classic`). Push and open the PR: title `feat(desktop): Claude Code-style look, step 1 — skin and tokens`. The body covers what changed, what to look at, the screenshots taken (not attached), and the merge note "merge only on the user's word".

---

## Step 2 PR — Shell (branch `feat/desktop-look-2-shell`)

### Task 5: Sidebar, title bar, status bar

**Files:**
- Modify: `src/app/chat/sidebar/index.tsx:98-113,603-611`
- Modify: `src/app/shell/statusbar-controls.tsx:57` and `src/app/shell/hooks/use-statusbar-items.tsx`
- Modify: `src/app/shell/titlebar.ts:18-25`

**Interfaces:**
- Consumes: tokens only. `--ui-accent` is neutral-tinted hovers for janus via `--theme-accent-tint: 0`.

- [ ] **Step 1: Sidebar nav.**
  - The `new-session` item's icon becomes Codicon `add`, and its button gets `text-foreground` (the one emphasised row); the others stay `text-(--ui-text-secondary)`.
  - The active nav state drops `border-(--ui-stroke-tertiary)` and `hover:border-(--ui-stroke-tertiary)!`, keeping only the fill.
- [ ] **Step 2: Sidebar labels.** Check `shell/sidebar-label.tsx`. If it uses uppercase, letter-spacing or an accent colour, switch to sentence case in `text-(--ui-text-tertiary)` at the current size. Otherwise leave it.
- [ ] **Step 3: Status bar.** In `use-statusbar-items.tsx`, any item coloured with `--theme-primary`, `text-primary` or `text-midground` that is not a live or warning state gets `text-(--ui-text-tertiary)`. Live and warning states keep the accent.
- [ ] **Step 4: Title bar.** Drop the `titlebarHeaderShadowClass` gradient from where it is applied; the hairline `border-b` stays. Icons stay `titlebarButtonClass`.
- [ ] **Step 5: Run the full desktop check.** `titlebar.test.ts` and `pane-shell.test.tsx` must pass unchanged.
- [ ] **Step 6: Screenshots.** `SKINS=janus,classic`, `VIEWS=empty,session`; working-session rows show the static ring in janus and the animated ring in classic. Send them to the user.
- [ ] **Step 7: Commit, push, open the PR** (`feat(desktop): Claude Code-style look, step 2 — shell`).

---

## Step 3 PR — Chat (branch `feat/desktop-look-3-chat`)

### Task 6: Serif greeting replaces the wordmark

**Files:**
- Modify: `src/components/chat/intro.tsx:148-178`. Remove `WORDMARK` and the fit-text paragraph.
- Test: `src/components/chat/intro.test.tsx` (create)

**Interfaces:**
- Produces: `Intro` renders `<h1 className="font-display …">{copy.headline}</h1>` followed by the existing body `<p>`; `data-slot="aui_intro"` stays.

- [ ] **Step 1: Write the failing test**

```tsx
it('shows a serif headline and no wordmark', () => {
  render(<Intro personality="nonexistent-personality" seed={0} />)
  const heading = screen.getByRole('heading', { level: 1 })
  expect(heading.className).toContain('font-display')
  expect(heading.textContent?.length).toBeGreaterThan(0)
  expect(screen.queryByText('JANUS AGENT')).toBeNull()
})
```

- [ ] **Step 2: Run it and confirm it fails.** Run `npx vitest run --environment jsdom src/components/chat/intro.test.tsx`.
- [ ] **Step 3: Implement.** Use the headline at about `1.75rem` with a normal weight, `text-foreground` and `tracking-tight`. The body keeps `text-muted-foreground`.
- [ ] **Step 4: Run it and confirm it passes.**
- [ ] **Step 5: Commit** (`feat(desktop): serif greeting on the empty session`).

### Task 7: Composer under the greeting on an empty session; accent send button

**Files:**
- Modify: `src/app/chat/index.tsx:195,358`. Pass `emptySession={showIntro}` to `ChatBar`.
- Modify: `src/app/chat/composer/index.tsx`. Add the `emptySession?: boolean` prop and put `data-empty-session` on `ComposerPrimitive.Root` (line 1442).
- Modify: `src/components/assistant-ui/thread.tsx:152-158`. The empty placeholder's bottom padding becomes `calc(100% - var(--empty-composer-top) + 1.5rem)` when the composer is centred.
- Modify: `src/styles.css`. Add `--empty-composer-top: 55%`, and a `[data-slot='composer-root'][data-empty-session]` rule (`bottom: auto; top: var(--empty-composer-top)`) that also hides the fade layer. `[data-slot='composer-rich-input']` uses `font-size: var(--conversation-text-font-size)`.
- Modify: `src/app/chat/composer/controls.tsx:21-25`. `PRIMARY_ICON_BTN` changes from `bg-foreground text-background hover:bg-foreground/90 disabled:bg-foreground/30 disabled:text-background` to the `primary` / `primary-foreground` equivalents. Update the comment above it.

**Interfaces:**
- Produces: `ChatBar` prop `emptySession?: boolean` (default false) and the CSS var `--empty-composer-top`.

- [ ] **Step 1: Implement the prop, attribute, CSS and send-button change.**
- [ ] **Step 2: Run the full desktop check.** `streaming.test.tsx` must still find `aui_composer-clearance`.
- [ ] **Step 3: Screenshot sequence for Review Focus #4.**
  - Capture `VIEWS=empty,session` in janus and classic, both modes.
  - In one run: start empty, open `Design sample`, then press `Meta+N` and screenshot again.
  - Expected: the composer sits under the greeting when empty, docks at the bottom in the session, and returns under the greeting for the new session, with no overlap.
- [ ] **Step 4: Commit** (`feat(desktop): centre the composer on an empty session; accent send button`).

### Task 8: Transcript text size and calmer tool rows

**Files:**
- Modify: `src/styles.css:282-286`: `--conversation-text-font-size: 0.875rem`, `--conversation-line-height: 1.375rem`
- Modify: `src/components/assistant-ui/tool-fallback.tsx:291-298`. Open rows swap the `rounded-[0.625rem] border` box and the header's `border-b` for `rounded-lg bg-(--ui-bg-quinary)` with the header padding kept.
- Modify: `src/components/assistant-ui/thread.tsx:716`. Remove the dead `standalone-glass` class.

- [ ] **Step 1: Make the changes.** Keep `data-slot="tool-block"`.
- [ ] **Step 2: Run the full desktop check.**
- [ ] **Step 3: Screenshots.** Session view in janus and classic, both modes. Open one tool row by clicking it in the driver before the shot. Check that the shiki code block reads well on warm surfaces; if it doesn't, note it in the PR and leave the themes alone (out of scope).
- [ ] **Step 4: Commit, push, open the PR** (`feat(desktop): Claude Code-style look, step 3 — chat`). Send the screenshots to the user.

---

## Step 4 PR — Settings and overlays (branch `feat/desktop-look-4-overlays`)

### Task 9: Serif titles and calm boot screens

**Files:**
- Modify: `src/app/settings/primitives.tsx:25` (`SectionHeading`). The title gets `font-display`.
- Modify: `src/components/desktop-onboarding-overlay.tsx:399`. The `Header` `h2` gets `font-display` and drops `font-semibold`.
- Modify: `src/components/gateway-connecting-overlay.tsx:159-181`. Drop `uppercase` and `tracking-[0.4em]`, use `font-display` for the label, and change `text-(--theme-primary)` to `text-(--ui-text-secondary)`. The dither cursor keeps the accent.

- [ ] **Step 1: Make the changes.** Don't change strings, so no locale edits are needed. If a string has to change, edit all four locales.
- [ ] **Step 2: Run the full desktop check.**
- [ ] **Step 3: Commit** (`feat(desktop): serif titles and calmer boot screens`).

### Task 10: Overlay surfaces check and PR

**Files:**
- Modify only if a screenshot shows a problem: `src/components/ui/dialog.tsx`, `popover.tsx`, `dropdown-menu.tsx`, `context-menu.tsx`, `src/app/command-palette/index.tsx`, `src/components/notifications.tsx`, `src/app/overlays/overlay-view.tsx`

- [ ] **Step 1: Screenshots.** `VIEWS=settings,palette` in janus and classic, both modes. Also capture the onboarding card unhidden: add `KEEP_ONBOARDING=1` support to `shots.cjs`. Expected in janus: opaque surfaces, hairline borders, one soft shadow, no blur, serif titles.
- [ ] **Step 2: Fix any overlay that is still translucent or tinted in janus**, using tokens only. Re-run the full desktop check.
- [ ] **Step 3: Commit, push, open the PR** (`feat(desktop): Claude Code-style look, step 4 — settings and overlays`). Send the screenshots to the user.
