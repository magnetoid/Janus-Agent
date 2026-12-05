---
name: run-desktop-app
description: Build, launch, and verify the Electron desktop app in apps/desktop — full workspace install, complete the allow-scripts-blocked Electron binary, build the renderer, run the main-process and renderer tests, and launch it headlessly via playwright-core _electron with a screenshot in the light or dark look. Use when asked to run, build, screenshot, or verify the Janus desktop/GUI app.
---

# Run / verify the Janus desktop app (`apps/desktop`)

Verified recipe (2026-12-05, Electron 45.1.0, playwright-core 1.65.2, Node 26, macOS x64;
first written 2026-06-29 on Electron 40). The app is an Electron + Vite/React GUI whose main
process starts the Python backend. Follow the steps in order — the gotchas below are why
naive `npm start` fails.

## Gotchas this skill exists to skip

1. **Partial install masquerades as complete.** A fresh checkout often has only a root-level
   install (someone ran `npm install --workspaces=false` / `install:root`), so `apps/desktop`'s
   deps (`@tanstack/react-query`, `katex`, the `unified`/`hast` stack, `node-pty`, `electron`)
   are missing. `apps/desktop/scripts/assert-root-install.cjs` only checks for `vite`, so it
   **falsely reports OK**. Always do a full root install first.
2. **`allow-scripts` hardening blocks native installs.** npm is configured to block install
   scripts, so Electron's binary download and `node-pty`'s native build don't run. You must
   complete Electron manually (step 2). **`node-pty` is NOT required** — `electron/main.cjs`
   requires it in a try/catch and falls back to `null`, so the UI launches without it.
3. **This repo may be opened inside an IDE that is itself Electron** (Trae/VSCode set
   `ELECTRON_RUN_AS_NODE`, `ELECTRON_FORCE_IS_PACKAGED`, `ICUBE_*`, `VSCODE_*`). You MUST strip
   those before launching or Electron runs as headless Node / loads the packaged path. The
   driver in step 4 does this for you.
4. **`JANUS_DESKTOP_BOOT_FAKE=1` does not skip the backend.** It only paces the boot-progress
   steps. The main process still starts a real backend from this checkout's source. The driver
   points `JANUS_DESKTOP_USER_DATA_DIR` at a throwaway dir, so that backend's `JANUS_HOME` is
   `<that dir>/janus-home`, never `~/.janus`, and it is stopped when the app closes.
5. **Disk.** The full install is about 1 GB, plus about 350 MB for the Electron binary. Check
   free space first (`df -h`).

## 1. Install the workspace (from repo ROOT)

```bash
npm ci --ignore-scripts --no-audit --no-fund   # what CI's desktop job runs; full workspace link
```

`npm install` also works; never `install:root` / `--workspaces=false`.

## 2. Complete the Electron binary (allow-scripts blocked it)

```bash
node node_modules/electron/install.js || true
```

If `node_modules/electron/path.txt` is still missing, download the zip yourself (ask the user
first: about 125 MB) and check it against the checksum the npm package ships. The arch MUST
match `uname -m` (x64 ↔ x86_64, arm64 ↔ arm64):

```bash
V=$(node -p "require('./node_modules/electron/package.json').version")
ARCH=$( [ "$(uname -m)" = arm64 ] && echo arm64 || echo x64 )
ZIP=electron-v$V-darwin-$ARCH.zip
DL=$(mktemp -d)   # a fresh, empty directory for the download
curl -fsSL -o "$DL/$ZIP" "https://github.com/electron/electron/releases/download/v$V/$ZIP"
WANT=$(node -p "require('./node_modules/electron/checksums.json')['$ZIP']")
if [ "$(shasum -a 256 "$DL/$ZIP" | cut -d' ' -f1)" = "$WANT" ]; then
  rm -rf node_modules/electron/dist && mkdir -p node_modules/electron/dist
  unzip -q "$DL/$ZIP" -d node_modules/electron/dist
  printf 'Electron.app/Contents/MacOS/Electron' > node_modules/electron/path.txt
  node_modules/.bin/electron --version   # → v$V
else
  echo "checksum mismatch: not installing $ZIP"
fi
rm -rf "$DL"
```

A zip already in `~/Library/Caches/electron/` can be used the same way, after the same
checksum check.

## 3. Static checks + renderer build + tests (from `apps/desktop`)

```bash
cd apps/desktop
npm run type-check                          # tsc -b — must be clean
npm run lint                                # eslint; 0 errors (warnings exist); `npm run lint:fix` is safe
npx vite build                              # renderer bundle → dist/ (skips native-dep staging)
npm run test:desktop:platforms              # main-process unit tests (probes, hardening, IPC)
npx vitest run --environment jsdom --maxWorkers=2   # renderer tests (= `npm run test:ui`)
```

`--maxWorkers=2` keeps vitest from starving a busy laptop; CI runs `npm run test:ui`.
`npm run build` also works but runs `stage-native-deps.cjs`, which needs `node-pty` present;
`npx vite build` is the quickest path to a renderer bundle.

## 4. Launch headlessly + screenshot

```bash
# Install the driver dep in its own scratch dir (no browsers are downloaded):
#   npm install --ignore-scripts playwright-core
#   export PW_CORE=/abs/path/to/node_modules/playwright-core
# From the repo ROOT:
JANUS_ROOT="$PWD" SHOT=/tmp/janus-desktop.png \
  node .claude/skills/run-desktop-app/drive-electron.cjs
# The dark look (or MODE=system):
JANUS_ROOT="$PWD" SHOT=/tmp/janus-desktop-dark.png MODE=dark \
  node .claude/skills/run-desktop-app/drive-electron.cjs
```

The driver strips the IDE Electron env, uses a throwaway user-data dir, loads the built
`dist/index.html`, optionally sets the colour mode and reloads, waits, and writes a PNG. It
prints `TITLE`, `INFO` (URL, `mode`, page text) and how the screenshot was taken. **A rendered
window (title "Janus", the "Let's get you setup" onboarding card) = success. A blank frame =
failure to launch.** Then `Read` the PNG.

On Electron 45, Playwright's `page.screenshot()` with default options once hung for 30 s after
"fonts loaded". The driver turns animations off, and falls back to Electron's own
`webContents.capturePage()` if that fails too.

## What "working" looks like

- `type-check`: clean · `lint`: 0 errors · `vite build`: `✓ built`.
- `test:desktop:platforms`: all pass (107 on 2026-12-05) · vitest: all pass (424 tests in 64 files).
- Launch renders the onboarding card over the boot screen and stalls at "Waiting for Janus
  backend to become ready… 90%": the backend started from source does not get ready before the
  driver screenshots and closes the app. A real `janus desktop` connects past it.
- `MODE=dark` prints `"mode":"dark"` and the screenshot shows the dark look.
