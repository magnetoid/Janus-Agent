const assert = require('node:assert/strict')
const path = require('node:path')
const test = require('node:test')

const DESKTOP_DIR = path.join(__dirname, '..')
const pkg = require(path.join(DESKTOP_DIR, 'package.json'))

// electron-builder packages `build.electronVersion`, while `npm run dev`,
// `janus desktop` and the tests run the installed `electron` package. Dependabot
// bumps only the dependency, so the two drifted once (dev on 45, installers on
// an unsupported 40). Bump them together.
test('installers ship the same Electron that dev, janus desktop and the tests run', () => {
  const installed = require(require.resolve('electron/package.json', { paths: [DESKTOP_DIR] })).version

  assert.equal(
    pkg.build.electronVersion,
    installed,
    `build.electronVersion (${pkg.build.electronVersion}) must match the installed electron (${installed})`
  )
})
