# Desktop app: a Claude Code–style look

Date: 2026-12-05 · Area: `apps/desktop` (Electron + React renderer) · Status: draft for approval

## Intent

The user wants the Janus desktop app to be "similarly designed as Claude Code design", in both light and dark. They first asked for a dark mode "like Claude dark", then for the whole app. They did not say why; this doc takes the request at face value: Janus desktop should look and feel like Claude Code's desktop app, while staying Janus.

What "Claude Code–style" means here:

- **Warm neutrals.** Ivory paper in light, warm charcoal in dark. No blue or navy cast anywhere, no texture or imagery behind the content.
- **One accent, used sparingly.** A muted clay orange for the primary action (send), the existing focus glow on the composer and text inputs, and live state. Everything else, hovers and hairlines included, is neutral.
- **Typography carries the hierarchy.** A serif for the few display moments (the empty-state greeting, page titles); system sans for the UI; mono for code, paths and tool arguments.
- **Content first.** The transcript in a centered reading column; a quiet sidebar; a large rounded composer that holds its own controls; tool calls as compact one-line rows that expand.
- **Calm chrome.** Hairline borders, few shadows, no glass or blur, no oversized wordmark, no animated gradients.

## Goals

1. The default skin gets hand-tuned light and dark palettes in the style above.
2. The theme model can express that look (final surface colours, neutral hovers, radius, serif display face, effects off) without hard-coding it into components.
3. The shell (sidebar, title bar, status bar), the chat (empty state, transcript, tool rows, composer) and settings/overlays restyled to match, in that order.
4. Every step ships on its own, in both looks, with before/after screenshots.

## Non-goals

- Moving features or changing the information architecture (that was approach C). Messaging, Artifacts, Agents, Cron, the status bar, the model picker's place in the status bar, and the right rail all stay where they are.
- Behaviour changes, new features, new settings. The sticky user message, collapsible tool rows and the composer's queue/voice/attachments keep working as they do. Visible keyboard focus rings stay off (the global reset in `styles.css:583-596` and `DESIGN.md` → Affordances stays); bringing them back is a separate decision.
- A sweep of the renderer's ad-hoc font sizes (193 `text-[…rem]` classes) or raw Tailwind colour classes. Only the surfaces this work restyles get touched.
- Content colours with their own meaning: the terminal's solarized palette, ANSI colours (`lib/ansi.ts`), messaging-platform brand colours (`platform-icon.tsx`), profile colour hashes, syntax highlighting themes.
- The web dashboard (`web/`), the TUI and the CLI skins. They keep their own looks; aligning them is a separate decision.
- Windows- or Linux-specific chrome beyond what the tokens give for free.

## Anti-goals (would make this a failure even if it works)

- **Looking like an Anthropic product.** Janus keeps its own name and mark (`BrandMark`). No Anthropic or Claude logos, names, mascots or illustrations, and none of Anthropic's licensed typefaces. The look is "in the style of", built from system fonts and our own palette values.
- **Breaking other skins.** Midnight, Ember, Mono, Cyberpunk, Slate, Classic and user skins keep loading and keep their own colours, fonts, radius and effects in both looks. Every new theme field is optional and defaults to today's behaviour.
- **Losing contrast.** Text and controls must stay readable in both looks. No test checks desktop skin contrast today, so step 1 adds one.
- **Bundling or fetching fonts.** No new font downloads; the new skin must not load a web font at runtime.

## How the app is styled today (what the design has to work with)

From a map of `apps/desktop/src` (paths relative to `apps/desktop/`):

- **There is a style guide, `DESIGN.md`:** tokens over literals, flat over boxed, one `Button`, overlays on `shadow-overlay` + `--stroke-overlay`. This restyle follows it and updates it where the new skin changes a rule (radius, serif display, accent use).
- **Skins only set seeds.** `applyTheme()` (`src/themes/context.tsx:162-232`) writes a skin's `background`, `sidebarBackground`, `card`, `popover` and `userBubble` as seeds. `src/styles.css:135-150` then blends each seed with hard-coded cool greys (`--theme-neutral-*`, e.g. `#f3f3f3`, `#0d0d0e`) by percentages fixed per mode in `mixesFor()` (`context.tsx:154-160`). In light, a card seed is only 22% of the final card colour and the user-bubble seed 0%. A skin cannot pin its surfaces today.
- **Hovers and hairlines are tinted with the accent.** Fills and strokes (`--ui-bg-primary…`, `--ui-stroke-*`, row and control hovers) mix in `--ui-accent` (the skin's `midground`) at 3–24%. With a clay accent, every hover and hairline would turn orange.
- **Text tiers are alpha steps of the foreground:** `--ui-text-primary/secondary/tertiary/quaternary` = foreground at 94/74/54/36% (`styles.css:198-201`); muted text is the tertiary tier. The preset field `mutedForeground` is never applied.
- **Radius is global and set by the backdrop.** `--radius-scalar` is 0.6 in CSS, but `components/Backdrop.tsx:57-65` overwrites it to 0.2 at runtime through a leva control. Turning the backdrop off would silently change every radius.
- **No serif exists.** `--font-display` is the sans stack (`styles.css:37`), used once (`components/chat/intro.tsx:169`). The `janus` skin loads Courier Prime from Google Fonts as its mono.
- **Effects:** the statue backdrop (`Backdrop.tsx`, mounted at `app/chat/index.tsx:329`), a noise layer, 24 `backdrop-blur` sites plus a global slot rule (`styles.css:607-615`), the animated `.arc-border` ring on working sessions (`session-row.tsx:114`, `clarify-tool.tsx:169`), `.quest-glow` and the streaming code-card glow.
- **The chat column is already centered** at `--composer-width` = 48.75rem (`thread-virtualizer.tsx:153,161`). The user message is a sticky, full-width bubble clamped to two lines (`thread.tsx:702-719`). The assistant has no bubble. Conversation text is 13px.
- **Tool rows are already one-line and collapsible** (`DisclosureRow`, `components/chat/disclosure-row.tsx`, via `tool-fallback.tsx`). Open, a row becomes a bordered box; tool and thinking blocks sit at 0.67 opacity until hovered.
- **The composer** (`app/chat/composer/index.tsx`, root at :1442-1573; buttons in `controls.tsx`) is an absolutely positioned `rounded-2xl` box on a 72% card layer with `backdrop-blur`, `menu | input | controls` inside, and a round `bg-foreground` send button. **The model picker is not in it**; it lives in the status bar (`shell/model-menu-panel.tsx`).
- **Tests that pin structure:** `streaming.test.tsx` queries `data-slot`s (`aui_thread-content`, `code-card`, `aui_thinking-disclosure`, `aui_reasoning-text`, `aui_todo-hoisted`, `aui_composer-clearance`); `pane-shell.test.tsx` asserts the grid columns; `titlebar.test.ts` the title-bar math. No snapshot tests; ESLint has no class rules.

## Approaches considered

| | What | Trade-off |
|---|---|---|
| A | New look only: a Claude Code–style palette as the default skin, plus type and spacing tweaks. 1 PR. | Fast and low-risk, but composer, messages and tool rows keep their current shapes, and the seed/mix pipeline above would blend the palette with cool greys: reads as "Claude colours", not Claude Code. |
| **B (chosen)** | New look plus a restyle of the main surfaces in four steps, each its own PR. | More work, but each step ships on its own and is checked in both looks; matches how the dashboard redesign went (#105–#109). |
| C | Rebuild the layout to mirror Claude Code exactly. | Closest copy, but means moving features in a ~69k-line renderer, and Janus has surfaces Claude Code has no place for. |

The user chose **B**.

## Design

**What a skin controls, and what is the app's.** A skin controls colours, fonts, radius and effects (backdrop, noise, glass blur, animated rings, the resting opacity of tool rows). Shapes and layout are the app's and change for every skin: the empty state, the composer's shape and send button, tool rows, sidebar and status-bar treatment, and the conversation text size. Steps 2–4 therefore restyle components once, through tokens, and every skin gets the new shapes in its own colours. *(My call: skins in this app are data, not layouts; keeping two shapes per component would double steps 2–4 for little gain.)*

### Step 1 — Foundation: theme model, skin and tokens

- **The `janus` skin gets the new look; the old one becomes `classic`.** The default skin keeps its name (`DEFAULT_SKIN_NAME = 'janus'`) and gets new `colors` + `darkColors`. Today's blue/navy palettes, Courier Prime, radius and effects move to a new built-in skin, `classic` (label "Classic"), the same name the CLI uses for its old look. Installs that stored `janus` or nothing get the new look; anyone who prefers the old colours and effects picks Classic in Settings → Appearance or the ⌘K palette. Classic gets the new shapes from steps 2–4 like every skin, so it is the old palette, not the old layout. *(My call: mirrors the CLI and the dashboard, where the old look stayed one switch away.)*
- **Theme model: optional fields, defaults = today.** `src/themes/types.ts` gains optional fields so a skin can:
  - pin its final surface colours (or set its own mix knobs and neutrals) instead of the fixed `mixesFor()` blend with cool greys;
  - keep fills, hovers and hairlines neutral instead of accent-tinted;
  - set its radius scalar (the runtime override moves out of `Backdrop.tsx`, so radius no longer depends on the backdrop being mounted);
  - set a display font (`--font-display`);
  - turn the statue backdrop, the noise layer, glass blur and the animated rings off.

  A skin that sets none of them renders exactly as it does today. The switches must be fields any user skin can set, not CSS keyed off the name `janus`. The exact shape is the builder's.
- **Palette (my call, a starting point to tune on screen).** These are the colours as rendered, after any blending:

  | Token | Light | Dark |
  |---|---|---|
  | background | warm ivory `#FAF9F5` | warm charcoal `#262624` |
  | sidebar | `#F3F1EA` | `#1F1E1C` |
  | card / popover | `#FFFFFF` | `#30302D` |
  | foreground | `#1F1E1B` | `#F1EFE8` |
  | border | `#E6E3DA` | `#3A3935` |
  | accent (send, focus, live) | clay `#C2613F` | clay `#D4825F` |
  | text/icon on accent | white | the dark background `#262624` |
  | user bubble | `#EFEDE6` | `#33322F` |

  Muted text stays the tertiary alpha tier of the foreground. A first check of these values against the current tiers: primary and secondary text ≥ 6.4:1 on every surface; muted (tertiary) 3.5–5.1:1; accent on surfaces 3.5–5.7:1. White on the dark-mode clay is only 2.9:1, which is why dark mode puts the background colour on the send button instead. Values are in the same family as Claude Code's, not copies of Anthropic's brand values.
- **Type.** Sans: the system UI stack (SF Pro on macOS). Serif display: `ui-serif` (New York on macOS), then `Georgia`, `serif`. Mono: the system mono stack, no Courier Prime. Conversation text goes from 13px to 14px; UI chrome stays at its current sizes. *(My call: a reading column wants a slightly larger body size; tunable.)*
- **Radius, borders, shadows.** A rounder radius scalar for the new skin (controls medium, composer and cards larger), 1px hairline borders, one soft shadow level for floating surfaces (the existing `shadow-overlay`). Other skins keep 0.2.
- **`DESIGN.md`** is updated in this step for the rules the new skin changes: per-skin radius, the serif display face, and "the accent only for primary action, focus and live state".

### Step 2 — Shell

- **Sidebar** (`app/chat/sidebar/index.tsx`, `session-row.tsx`). Sidebar surface token; quieter nav items (muted until hover/active); "New session" as the one emphasised row; session rows plain with the active one tinted neutrally; no heavy separators. A working session shows a calm accent indicator instead of the animated `.arc-border` ring, in skins that turn the rings off.
- **Title bar** (`shell/titlebar.ts`, `titlebar-controls.tsx`, `ChatHeader`). Muted icons, consistent hit areas, no borders. Title-bar position math unchanged.
- **Status bar** (`shell/statusbar-controls.tsx`). Same content and same model picker, quieter: muted text, hairline top border, the accent only for live or warning state.

### Step 3 — Chat

- **Empty state.** The "JANUS AGENT" wordmark (`components/chat/intro.tsx`) gives way to an intro headline set in the serif display face, with the body copy beneath. The headlines already exist (`intro-copy.jsonl` and `FALLBACK_COPY`) but are not shown today. Like the body copy, they are English-only personality copy, not UI strings, and stay English-only. *(My call: translating about 75 headlines in 15 personality voices into three more languages is its own job.)* On an empty session the composer sits under the greeting, then docks at the bottom once the session has messages. *(The one layout change in B; it mirrors how Claude Code opens a new session. The composer is absolutely positioned today, so the builder moves it; the `aui_composer-clearance` slot stays.)*
- **Transcript.** Keeps the existing centered 48.75rem column. Assistant text without a bubble. The user message stays sticky, full width and clamped as it is today, restyled as a soft neutral bubble with a hairline. *(My call: right-aligning it would change how the sticky header behaves, which B rules out.)*
- **Tool calls.** The existing `DisclosureRow` rows, restyled: icon, tool name, the key argument in mono, status. Open, they show input and output on a neutral surface without a heavy box. The 0.67-opacity resting state goes in skins that want calm chrome. Errors use the destructive token, not a coloured card.
- **Composer.** One large rounded box with a hairline border, an opaque surface (no blur) and a soft accent focus ring. The menu, attachments, dictation and voice stay inside where they are; the send button becomes a round accent button. The model picker stays in the status bar.
- **Code blocks and markdown** (`code-card.tsx`, `markdown-text.tsx`). Neutral surfaces, mono text, no coloured frames. Syntax-highlighting themes stay; the builder checks they read well on the warm surfaces.

### Step 4 — Settings and overlays

On the same tokens, with serif page titles and the accent only for the primary action:

- Settings (`app/settings/*`, `overlays/overlay-view.tsx`, `overlay-split-layout.tsx`).
- Dialogs, popovers, menus and the command palette (`components/ui/dialog.tsx`, `popover.tsx`, `dropdown-menu.tsx`, `context-menu.tsx`, `app/command-palette/index.tsx`).
- Toasts (`components/notifications.tsx`).
- Boot screens: onboarding "Let's get you setup" (`desktop-onboarding-overlay.tsx`), "Connecting" (`gateway-connecting-overlay.tsx`), install, boot-failure and page-loader overlays.

## How each step is checked

- `npm run type-check`, `npm run lint` (0 errors), `vitest` (`--maxWorkers=2` locally), `test:desktop:platforms`, `npx vite build`, all in `apps/desktop`.
- **A new contrast test** in `src/themes/presets.test.ts`, for every built-in skin in both looks. It checks the colours as rendered, so it has to apply the same blending and alpha tiers the CSS does, not just compare preset seeds. Floors: primary and secondary text ≥ 4.5:1 on background, sidebar, cards and the user bubble; muted (tertiary) text, the accent on surfaces, and the icon on the accent ≥ 3:1. The quaternary tier (placeholders, disabled) is exempt. *(My call on the floors and the exemption.)* It asserts the relationships, not the values, so palette tuning does not break it. Skins that fail today are listed as known exceptions, not silently loosened.
- **Other skins unchanged.** A test that a skin with none of the new fields produces the same CSS variables as before, and before/after screenshots of at least one other skin in both looks.
- **Structure kept:** the `data-slot` names `streaming.test.tsx` queries, the pane-shell grid and the title-bar math.
- **Screenshots** of the real app in light and dark, before and after, for each step. They are shown to the user in the session and kept out of git (no PNGs committed). The PR body lists what was captured, and the user can drag them into the PR if they want them there. Recipe: the `run-desktop-app` skill's driver, with the checkout's `.venv` available so the backend starts (`JANUS_HOME` in a throwaway dir; no API keys passed through). The onboarding card can be hidden in the screenshot script to show the shell behind it.
- Step 3's screenshots need a transcript with messages and tool calls. *Left to the builder:* seed a throwaway session store, or mock the gateway; either way it never touches the user's real `~/.janus`.

## Constraints

- Restyle through tokens, theme fields and shared components (`src/components/ui/*`), following `DESIGN.md`; do not hard-code the new palette into feature components.
- The theme model stays backwards compatible: user skins and the other built-ins keep loading and keep their look.
- Every new or changed UI string (through `useI18n()`) goes into all four locales (`en`, `ja`, `zh`, `zh-hant`). The English-only intro copy stays as it is (see step 3).
- Desktop CI (`desktop` job in `.github/workflows/tests.yml`) green on every step.
- One PR per step, merged only on the user's word.

## Left to the builder

- Exact palette values after on-screen tuning, within the family above, as long as the contrast test passes.
- Exact radius, spacing and size numbers.
- The shape of the new theme fields, and how the glass blur is switched off across the 24 `backdrop-blur` sites (a token, a root attribute driven by a theme field, or replacing the classes).
- Which hard-coded colours on the restyled surfaces need moving onto tokens.
- Whether the Electron window's fixed `backgroundColor: '#f7f7f7'` and `vibrancy: 'sidebar'` (`electron/main.cjs:4630-4632`) should follow the skin, to avoid a light flash before a dark first paint.
- How to get a populated transcript for screenshots (see above).
