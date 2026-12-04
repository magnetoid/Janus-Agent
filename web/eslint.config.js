import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    rules: {
      // `_`-prefixed identifiers are intentionally unused (e.g. props destructured
      // only to strip them from a DOM spread).
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' },
      ],
      // shadcn pattern: components co-export their `cva` variants (a constant).
      'react-refresh/only-export-components': ['error', { allowConstantExport: true }],
      // React Compiler advice, kept visible as warnings like ui-tui and
      // apps/desktop do, so CI can gate on errors today. Each fires on
      // working code that predates these rules (mostly `setLoading(true)`
      // before a fetch in an effect); rewrite those sites page by page,
      // then turn these back into errors. The other compiler rules stay errors.
      'react-hooks/set-state-in-effect': 'warn',
      'react-hooks/refs': 'warn',
      'react-hooks/static-components': 'warn',
      'react-hooks/preserve-manual-memoization': 'warn',
    },
  },
])
