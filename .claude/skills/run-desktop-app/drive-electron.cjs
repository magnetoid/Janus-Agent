#!/usr/bin/env node
/**
 * Launch apps/desktop's Electron app headlessly and screenshot it.
 *
 * Env:
 *   JANUS_ROOT  repo root (default: process.cwd())
 *   PW_CORE     path to a playwright-core install (default: normal node resolution)
 *   SHOT        output PNG path (default: /tmp/janus-desktop.png)
 *   MODE        light | dark | system: the colour mode to screenshot (default: the app's own, light)
 *
 * See SKILL.md (run-desktop-app) for the full recipe (install + electron binary first).
 */
const path = require('path');
const os = require('os');
const fs = require('fs');

const ROOT = process.env.JANUS_ROOT || process.cwd();
const DESKTOP = path.join(ROOT, 'apps/desktop');
const EXE = path.join(ROOT, 'node_modules/electron/dist/Electron.app/Contents/MacOS/Electron');
const SHOT = process.env.SHOT || path.join(os.tmpdir(), 'janus-desktop.png');
const MODE = process.env.MODE || '';
// Must match MODE_KEY in apps/desktop/src/themes/context.tsx.
const MODE_KEY = 'janus-desktop-mode-v1';

let electron;
try {
  ({ _electron: electron } = require(process.env.PW_CORE || 'playwright-core'));
} catch (e) {
  console.log('NO_PLAYWRIGHT: install playwright-core and set PW_CORE. ' + e.message);
  process.exit(3);
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

// Playwright's page.screenshot has hung on Electron 45 with default options.
// Try it with animations off and a short timeout, then fall back to Electron's
// own webContents.capturePage() from the main process.
async function screenshot(app, win) {
  try {
    await win.screenshot({ path: SHOT, animations: 'disabled', timeout: 15000 });
    return 'page.screenshot';
  } catch (e) {
    console.log('PAGE_SCREENSHOT_FAILED: ' + e.message.split('\n')[0]);
  }
  const b64 = await app.evaluate(async ({ BrowserWindow }) => {
    const [w] = BrowserWindow.getAllWindows();
    return (await w.webContents.capturePage()).toPNG().toString('base64');
  });
  fs.writeFileSync(SHOT, Buffer.from(b64, 'base64'));
  return 'webContents.capturePage';
}

(async () => {
  const env = { ...process.env };
  for (const k of Object.keys(env)) {
    if (k.startsWith('VSCODE_') || k.startsWith('ICUBE_')) delete env[k];
  }
  delete env.ELECTRON_RUN_AS_NODE;       // else Electron runs as headless Node — no window
  delete env.ELECTRON_FORCE_IS_PACKAGED; // else it loads the packaged path, not dist/
  delete env.ELECTRON_NO_ATTACH_CONSOLE;
  // Fake mode only paces the boot-progress steps. The main process still starts
  // a real backend from this checkout, and stops it when the app closes.
  env.JANUS_DESKTOP_BOOT_FAKE = '1';
  env.JANUS_DESKTOP_BOOT_FAKE_STEP_MS = '120';
  // Keep that backend's state in a throwaway dir. resolveJanusHome() in
  // electron/main.cjs reads JANUS_HOME before the user-data dir, so an
  // inherited JANUS_HOME would otherwise point it at the user's real home.
  const userData = fs.mkdtempSync(path.join(os.tmpdir(), 'janus-desktop-'));
  env.JANUS_DESKTOP_USER_DATA_DIR = userData;
  env.JANUS_HOME = path.join(userData, 'janus-home');
  // And never connect to a real remote backend.
  delete env.JANUS_DESKTOP_REMOTE_URL;
  delete env.JANUS_DESKTOP_REMOTE_TOKEN;

  let app;
  try {
    app = await electron.launch({ executablePath: EXE, args: ['.'], cwd: DESKTOP, env, timeout: 30000 });
  } catch (e) {
    console.log('LAUNCH_FAILED: ' + e.message);
    process.exit(2);
  }
  const logs = [];
  try {
    const win = await app.firstWindow({ timeout: 30000 });
    win.on('console', m => logs.push('[' + m.type() + '] ' + m.text()));
    win.on('pageerror', e => logs.push('[pageerror] ' + e.message));
    await win.waitForLoadState('domcontentloaded').catch(() => {});
    if (MODE) {
      await win.evaluate(([key, mode]) => localStorage.setItem(key, mode), [MODE_KEY, MODE]);
      await win.reload();
      await win.waitForLoadState('domcontentloaded').catch(() => {});
    }
    await sleep(5000);
    const title = await win.title().catch(() => '(no title)');
    const info = await win.evaluate(() => ({
      url: location.href,
      mode: document.documentElement.classList.contains('dark') ? 'dark' : 'light',
      nodes: document.querySelectorAll('*').length,
      text: document.body ? document.body.innerText.replace(/\s+/g, ' ').slice(0, 500) : '(no body)',
    })).catch(e => ({ err: e.message }));
    console.log('JANUS_HOME: ' + env.JANUS_HOME);
    console.log('TITLE: ' + title);
    console.log('INFO: ' + JSON.stringify(info));
    const via = await screenshot(app, win);
    console.log('CONSOLE(' + logs.length + '):\n' + logs.slice(0, 25).join('\n'));
    console.log('SCREENSHOT_SAVED (' + via + '): ' + SHOT);
  } catch (e) {
    console.log('DRIVE_ERROR: ' + e.message);
    console.log('CONSOLE(' + logs.length + '):\n' + logs.slice(0, 25).join('\n'));
  } finally {
    await app.close().catch(() => {});
  }
  process.exit(0);
})();
