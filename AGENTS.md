# Janus Agent - Development Guide

Instructions for AI coding assistants and developers working on the janus-agent codebase.

**Never give up on the right solution.**

## Development Environment

```bash
# Prefer .venv; fall back to venv if that's what your checkout has.
source .venv/bin/activate   # or: source venv/bin/activate
```

`scripts/run_tests.sh` probes `.venv` first, then `venv`, then
`$HOME/.janus/janus-agent/venv` (for worktrees that share a venv with the
main checkout).

## Project Structure

File counts shift constantly — don't treat the tree below as exhaustive.
The canonical source is the filesystem. The notes call out the load-bearing
entry points you'll actually edit.

```
janus-agent/
├── run_agent.py          # AIAgent class — setup, public methods, forwarders (~5k LOC)
├── model_tools.py        # Tool orchestration, discover_builtin_tools(), handle_function_call()
├── toolsets.py           # Toolset definitions, _JANUS_CORE_TOOLS list
├── cli.py                # JanusCLI class — interactive CLI orchestrator (~17k LOC)
├── janus_state.py       # SessionDB — SQLite session store (FTS5 search)
├── janus_constants.py   # get_janus_home(), display_janus_home() — profile-aware paths
├── janus_logging.py     # setup_logging() — agent.log / errors.log / gateway.log (profile-aware)
├── batch_runner.py       # Parallel batch processing
├── agent/                # Agent internals (provider adapters, memory, caching, compression, etc.)
│   ├── conversation_loop.py  # The conversation loop itself (~6k LOC)
│   └── tool_executor.py      # Runs the tool calls of one turn
├── janus_cli/           # CLI subcommands, setup wizard, plugins loader, skin engine
├── tools/                # Tool implementations — auto-discovered via tools/registry.py
│   └── environments/     # Terminal backends (local, docker, ssh, modal, daytona, singularity)
├── gateway/              # Messaging gateway — runner.py (run.py only launches it) + session.py + platforms/
│   ├── platforms/        # Adapter per platform (telegram, discord, slack, whatsapp,
│   │                     #   homeassistant, signal, matrix, mattermost, email, sms,
│   │                     #   dingtalk, wecom, weixin, feishu, qqbot, bluebubbles,
│   │                     #   yuanbao, webhook, api_server, ...). See ADDING_A_PLATFORM.md.
│   └── builtin_hooks/    # Extension point for always-registered gateway hooks (none shipped)
├── plugins/              # Plugin system (see "Plugins" section below)
│   ├── memory/           # Memory-provider plugins (honcho, mem0, supermemory, ...)
│   ├── context_engine/   # Context-engine plugins
│   ├── model-providers/  # Inference backend plugins (openrouter, anthropic, gmi, ...)
│   ├── kanban/           # Multi-agent board dispatcher + worker plugin
│   ├── janus-achievements/  # Gamified achievement tracking
│   ├── observability/    # Metrics / traces / logs plugin
│   ├── image_gen/        # Image-generation providers
│   └── <others>/         # disk-cleanup, google_meet, platforms, spotify,
│                         #   strike-freedom-cockpit, ...
├── optional-skills/      # Heavier/niche skills shipped but NOT active by default
├── skills/               # Built-in skills bundled with the repo
├── ui-tui/               # Ink (React) terminal UI — `janus --tui`
│   └── src/              # entry.tsx, app.tsx, gatewayClient.ts + app/components/hooks/lib
├── tui_gateway/          # Python JSON-RPC backend for the TUI
├── acp_adapter/          # ACP server (VS Code / Zed / JetBrains integration)
├── cron/                 # Scheduler — jobs.py, scheduler.py
├── scripts/              # run_tests.sh, release.py, auxiliary scripts
├── website/              # Docusaurus docs site
└── tests/                # Pytest suite (about 1,500 files as of December 2026)
```

**User config:** `~/.janus/config.yaml` (settings), `~/.janus/.env` (API keys only).
**Logs:** `~/.janus/logs/` — `agent.log` (INFO+), `errors.log` (WARNING+),
`gateway.log` when running the gateway. Profile-aware via `get_janus_home()`.
Browse with `janus logs [--follow] [--level ...] [--session ...]`.

## TypeScript Style

Applies to TypeScript across Janus: desktop, TUI, website, and future TS packages.

- Prefer small nanostores over component state when state is shared, reused, or read by distant UI.
- Let each feature own its atoms. Chat state belongs near chat, shell state near shell, shared state in `src/store`.
- Components that render from an atom should use `useStore`. Non-rendering actions should read with `$atom.get()`.
- Do not pass state through three components when the leaf can subscribe to the atom.
- Keep persistence beside the atom that owns it.
- Keep route roots thin. They compose routes and shell; they should not become controllers.
- No monolithic hooks. A hook should own one narrow job.
- Prefer colocated action modules over hidden god hooks.
- If a callback is pure side effect, use the terse void form:
  `onState={st => void setGatewayState(st)}`.
- Async UI handlers should make intent explicit:
  `onClick={() => void save()}`.
- Prefer interfaces for public props and shared object shapes. Avoid `type X = { ... }` for object props.
- Extend React primitives for props: `React.ComponentProps<'button'>`, `React.ComponentProps<typeof Dialog>`, `Omit<...>`, `Pick<...>`.
- Table-driven beats condition ladders when mapping ids, routes, or views.
- `src/app` owns routes, pages, and page-specific components.
- `src/store` owns shared atoms.
- `src/lib` owns shared pure helpers.

## File Dependency Chain

```
tools/registry.py  (no deps — imported by all tool files)
       ↑
tools/*.py  (each calls registry.register() at import time)
       ↑
model_tools.py  (imports tools/registry + triggers tool discovery)
       ↑
run_agent.py, cli.py, batch_runner.py, environments/
```

---

## AIAgent Class (run_agent.py)

The real `AIAgent.__init__` takes ~60 parameters (credentials, routing, callbacks,
session context, budget, credential pool, etc.). The signature below is the
minimum subset you'll usually touch — read `run_agent.py` for the full list.

```python
class AIAgent:
    def __init__(self,
        base_url: str = None,
        api_key: str = None,
        provider: str = None,
        api_mode: str = None,              # "chat_completions" | "codex_responses" | ...
        model: str = "",                   # empty → resolved from config/provider later
        max_iterations: int = 90,          # tool-calling iterations (shared with subagents)
        enabled_toolsets: list = None,
        disabled_toolsets: list = None,
        quiet_mode: bool = False,
        save_trajectories: bool = False,
        platform: str = None,              # "cli", "telegram", etc.
        session_id: str = None,
        skip_context_files: bool = False,
        skip_memory: bool = False,
        credential_pool=None,
        # ... plus callbacks, thread/user/chat IDs, iteration_budget, fallback_model,
        # checkpoints config, prefill_messages, service_tier, reasoning_config, etc.
    ): ...

    def chat(self, message: str) -> str:
        """Simple interface — returns final response string."""

    def run_conversation(self, user_message: str, system_message: str = None,
                         conversation_history: list = None, task_id: str = None) -> dict:
        """Full interface — returns dict with final_response + messages."""
```

### Agent Loop

The core loop is inside `run_conversation()` — entirely synchronous, with
interrupt checks, budget tracking, and a one-turn grace call:

```python
while (api_call_count < self.max_iterations and self.iteration_budget.remaining > 0) \
        or self._budget_grace_call:
    if self._interrupt_requested: break
    response = client.chat.completions.create(model=model, messages=messages, tools=tool_schemas)
    if response.tool_calls:
        for tool_call in response.tool_calls:
            result = handle_function_call(tool_call.name, tool_call.args, task_id)
            messages.append(tool_result_message(result))
        api_call_count += 1
    else:
        return response.content
```

Messages follow OpenAI format: `{"role": "system/user/assistant/tool", ...}`.
Reasoning content is stored in `assistant_msg["reasoning"]`.

---

## CLI Architecture (cli.py)

- **Rich** for banner/panels, **prompt_toolkit** for input with autocomplete
- **KawaiiSpinner** (`agent/display.py`) — animated faces during API calls, `┊` activity feed for tool results
- `load_cli_config()` in cli.py merges hardcoded defaults + user config YAML
- **Skin engine** (`janus_cli/skin_engine.py`) — data-driven CLI theming; initialized from `display.skin` config key at startup; skins customize banner colors, spinner faces/verbs/wings, tool prefix, response box, branding text
- `process_command()` is a method on `JanusCLI` — dispatches on canonical command name resolved via `resolve_command()` from the central registry
- Skill slash commands: `agent/skill_commands.py` scans `~/.janus/skills/`, injects as **user message** (not system prompt) to preserve prompt caching

### Slash Command Registry (`janus_cli/commands.py`)

All slash commands are defined in a central `COMMAND_REGISTRY` list of `CommandDef` objects. Every downstream consumer derives from this registry automatically:

- **CLI** — `process_command()` resolves aliases via `resolve_command()`, dispatches on canonical name
- **Gateway** — `GATEWAY_KNOWN_COMMANDS` frozenset for hook emission, `resolve_command()` for dispatch
- **Gateway help** — `gateway_help_lines()` generates `/help` output
- **Telegram** — `telegram_bot_commands()` generates the BotCommand menu
- **Slack** — `slack_subcommand_map()` generates `/janus` subcommand routing
- **Autocomplete** — `COMMANDS` flat dict feeds `SlashCommandCompleter`
- **CLI help** — `COMMANDS_BY_CATEGORY` dict feeds `show_help()`

### Adding a Slash Command

1. Add a `CommandDef` entry to `COMMAND_REGISTRY` in `janus_cli/commands.py`:
```python
CommandDef("mycommand", "Description of what it does", "Session",
           aliases=("mc",), args_hint="[arg]"),
```
2. Add handler in `JanusCLI.process_command()` in `cli.py`:
```python
elif canonical == "mycommand":
    self._handle_mycommand(cmd_original)
```
3. If the command is available in the gateway, add a handler in `gateway/runner.py`:
```python
if canonical == "mycommand":
    return await self._handle_mycommand(event)
```
4. For persistent settings, use `save_config_value()` in `cli.py`

**CommandDef fields:**
- `name` — canonical name without slash (e.g. `"background"`)
- `description` — human-readable description
- `category` — one of `"Session"`, `"Configuration"`, `"Tools & Skills"`, `"Info"`, `"Exit"`
- `aliases` — tuple of alternative names (e.g. `("bg",)`)
- `args_hint` — argument placeholder shown in help (e.g. `"<prompt>"`, `"[name]"`)
- `cli_only` — only available in the interactive CLI
- `gateway_only` — only available in messaging platforms
- `gateway_config_gate` — config dotpath (e.g. `"display.tool_progress_command"`); when set on a `cli_only` command, the command becomes available in the gateway if the config value is truthy. `GATEWAY_KNOWN_COMMANDS` always includes config-gated commands so the gateway can dispatch them; help/menus only show them when the gate is open.

**Adding an alias** requires only adding it to the `aliases` tuple on the existing `CommandDef`. No other file changes needed — dispatch, help text, Telegram menu, Slack mapping, and autocomplete all update automatically.

---

## TUI Architecture (ui-tui + tui_gateway)

The TUI is a full replacement for the classic (prompt_toolkit) CLI, activated via `janus --tui` or `JANUS_TUI=1`.

### Process Model

```
janus --tui
  └─ Node (Ink)  ──stdio JSON-RPC──  Python (tui_gateway)
       │                                  └─ AIAgent + tools + sessions
       └─ renders transcript, composer, prompts, activity
```

TypeScript owns the screen. Python owns sessions, tools, model calls, and slash command logic.

### Transport

Newline-delimited JSON-RPC over stdio. Requests from Ink, events from Python. See `tui_gateway/server.py` for the full method/event catalog.

### Key Surfaces

| Surface | Ink component | Gateway method |
|---------|---------------|----------------|
| Chat streaming | `app.tsx` + `messageLine.tsx` | `prompt.submit` → `message.delta/complete` |
| Tool activity | `thinking.tsx` | `tool.start/progress/complete` |
| Approvals | `prompts.tsx` | `approval.respond` ← `approval.request` |
| Clarify/sudo/secret | `prompts.tsx`, `maskedPrompt.tsx` | `clarify/sudo/secret.respond` |
| Session picker | `sessionPicker.tsx` | `session.list/resume` |
| Slash commands | Local handler + fallthrough | `slash.exec` → `_SlashWorker`, `command.dispatch` |
| Completions | `useCompletion` hook | `complete.slash`, `complete.path` |
| Theming | `theme.ts` + `branding.tsx` | `gateway.ready` with skin data |

### Slash Command Flow

1. Built-in client commands (`/help`, `/quit`, `/clear`, `/resume`, `/copy`, `/paste`, etc.) handled locally in `app.tsx`
2. Everything else → `slash.exec` (runs in persistent `_SlashWorker` subprocess) → `command.dispatch` fallback

### Dev Commands

```bash
cd ui-tui
npm install       # first time
npm run dev       # watch mode (rebuilds janus-ink + tsx --watch)
npm start         # production
npm run build     # full build (janus-ink + tsc)
npm run type-check # typecheck only (tsc --noEmit)
npm run lint      # eslint
npm run fmt       # prettier
npm test          # vitest
```

### TUI in the Dashboard (`janus dashboard` → `/chat`)

The dashboard embeds the real `janus --tui` — **not** a rewrite.  See `janus_cli/pty_bridge.py` + the `@app.websocket("/api/pty")` endpoint in `janus_cli/web_server.py`.

- Browser loads `web/src/pages/ChatPage.tsx`, which mounts xterm.js's `Terminal` with the WebGL renderer, `@xterm/addon-fit` for container-driven resize, and `@xterm/addon-unicode11` for modern wide-character widths.
- `/api/pty?token=…` upgrades to a WebSocket; auth uses the same ephemeral `_SESSION_TOKEN` as REST, via query param (browsers can't set `Authorization` on WS upgrade).
- The server spawns whatever `janus --tui` would spawn, through `ptyprocess` (POSIX PTY — WSL works, native Windows does not).
- Frames: raw PTY bytes each direction; resize via `\x1b[RESIZE:<cols>;<rows>]` intercepted on the server and applied with `TIOCSWINSZ`.

**Do not re-implement the primary chat experience in React.** The main transcript, composer/input flow (including slash-command behavior), and PTY-backed terminal belong to the embedded `janus --tui` — anything new you add to Ink shows up in the dashboard automatically. If you find yourself rebuilding the transcript or composer for the dashboard, stop and extend Ink instead.

**Structured React UI around the TUI is allowed when it is not a second chat surface.** Sidebar widgets, inspectors, summaries, status panels, and similar supporting views (e.g. `ChatSidebar`, `ModelPickerDialog`, `ToolCall`) are fine when they complement the embedded TUI rather than replacing the transcript / composer / terminal. Keep their state independent of the PTY child's session and surface their failures non-destructively so the terminal pane keeps working unimpaired.

### Electron Desktop Chat App (`apps/desktop/`)

A **separate** chat surface from both the classic CLI and the dashboard's embedded TUI. It is an Electron + React + nanostore renderer (`@assistant-ui/react`) that talks to a `tui_gateway` backend over JSON-RPC (`requestGateway(method, params)`). It does NOT embed `janus --tui` — it has its own composer, transcript, and slash-command pipeline. Route desktop bugs to the `janus-desktop-app-work` skill, not `janus-dashboard-work`.

**Slash commands in the desktop app are curated client-side, then dispatched to the backend.** The pipeline:

- **Backend already provides everything.** `tui_gateway/server.py` `commands.catalog` (empty-query list) and `complete.slash` (typed-query completions) both include built-in commands, user `quick_commands`, AND skill-derived commands (`scan_skill_commands()` / `get_skill_commands()`). The desktop app does not need a new RPC to see skills.
- **The renderer curates via `apps/desktop/src/lib/desktop-slash-commands.ts`.** This is the load-bearing file. It holds `DESKTOP_COMMANDS` (the ~19 built-ins shown in the palette) plus block-lists for terminal-only / messaging-only / picker-owned / settings-owned / advanced commands that should NOT clutter the desktop popover.
  - `isDesktopSlashCommand(name)` — gates **execution**. Returns true for built-ins AND for any non-built-in (skill / quick command), so typed extension commands run.
  - `isDesktopSlashSuggestion(name)` — gates **discovery/completion**. Used by BOTH completion paths in `app/chat/composer/hooks/use-slash-completions.ts` (empty-query catalog filter + typed-query `complete.slash` filter) and by `filterDesktopCommandsCatalog`.
  - `isDesktopSlashExtensionCommand(name)` — true when the command is NOT a known Janus built-in (i.e. a skill or user quick command). Both suggestion and catalog-filter paths allow extensions through so skill commands surface in the palette. (Added when fixing "skill commands missing from the desktop slash palette" — the curated allow-list was silently dropping every skill/quick command from completions even though they executed fine when typed.)
- **Dispatch** lives in `app/session/hooks/use-prompt-actions.ts` (`runSlash`): built-ins that the desktop owns (`/skin`, `/help`, `/new`, …) are handled locally or via `commands.catalog`; everything else goes to `slash.exec`, falling back to `command.dispatch` (which the gateway resolves into skill / alias / exec directives). A skill command resolves to `{type: "skill", message}` and is submitted as a normal prompt.

**Rule:** the desktop slash palette's curation is about hiding noise (terminal-only / messaging-only built-ins), NOT about hiding user-activated extensions. Skill commands and `quick_commands` are extensions the backend surfaces — they belong in completions. If you tighten `desktop-slash-commands.ts`, keep `isDesktopSlashExtensionCommand` flowing into both the suggestion and catalog-filter paths. Tests: `apps/desktop/src/lib/desktop-slash-commands.test.ts` (run via the repo-root `vitest`, since `apps/desktop` resolves deps from the root workspace install).

---

## Adding New Tools

For most custom or local-only tools, do **not** edit Janus core. Use the plugin
route instead: create `~/.janus/plugins/<name>/plugin.yaml` and
`~/.janus/plugins/<name>/__init__.py`, then register tools with
`ctx.register_tool(...)`. Plugin toolsets are discovered automatically and can be
enabled or disabled without touching `tools/` or `toolsets.py`.

Use the built-in route below only when the user is explicitly contributing a new
core Janus tool that should ship in the base system.

Built-in/core tools require changes in **2 files**:

**1. Create `tools/your_tool.py`:**
```python
import json, os
from tools.registry import registry

def check_requirements() -> bool:
    return bool(os.getenv("EXAMPLE_API_KEY"))

def example_tool(param: str, task_id: str = None) -> str:
    return json.dumps({"success": True, "data": "..."})

registry.register(
    name="example_tool",
    toolset="example",
    schema={"name": "example_tool", "description": "...", "parameters": {...}},
    handler=lambda args, **kw: example_tool(param=args.get("param", ""), task_id=kw.get("task_id")),
    check_fn=check_requirements,
    requires_env=["EXAMPLE_API_KEY"],
)
```

**2. Add to `toolsets.py`** — either `_JANUS_CORE_TOOLS` (all platforms) or a new toolset. **This step is required:** auto-discovery imports the tool and registers its schema, but the tool is only *exposed to an agent* if its name appears in a toolset. `_JANUS_CORE_TOOLS` is not dead code — it's the default bundle every platform's base toolset inherits from.

Auto-discovery: any `tools/*.py` file with a top-level `registry.register()` call is imported automatically — no manual import list to maintain. Wiring into a toolset is still a deliberate, manual step.

The registry handles schema collection, dispatch, availability checking, and error wrapping. All handlers MUST return a JSON string.

**Path references in tool schemas**: If the schema description mentions file paths (e.g. default output directories), use `display_janus_home()` to make them profile-aware. The schema is generated at import time, which is after `_apply_profile_override()` sets `JANUS_HOME`.

**State files**: If a tool stores persistent state (caches, logs, checkpoints), use `get_janus_home()` for the base directory — never `Path.home() / ".janus"`. This ensures each profile gets its own state.

**Agent-level tools** (todo, memory): intercepted by `run_agent.py` before `handle_function_call()`. See `tools/todo_tool.py` for the pattern.

---

## Dependency Pinning Policy

Every PyPI dependency is pinned to an exact version (`==X.Y.Z`), in core and
in every extra. A range lets PyPI hand users a release nobody here has looked
at; with an exact pin, a new version reaches a user only through a change in
this repository.

The policy began as upper bounds after the litellm compromise (PR #2796,
#2810). It was tightened to exact pins on 2026-05-12, during the Mini
Shai-Hulud worm campaign: a poisoned `mistralai` release would have been
pulled in by any `>=X,<Y` range that covered it.

| Source type | Treatment | Example |
|---|---|---|
| PyPI package | `==exact` | `"httpx[socks]==0.28.1"` |
| Git URL | Commit SHA | `git+https://...@<40-char-sha>` |
| GitHub Actions | Commit SHA + comment | `uses: actions/checkout@<sha>  # v4` |
| CI-only pip | `==exact` | `pyyaml==6.0.2` |

**When adding a new dependency to `pyproject.toml`:**
1. Pin it to the exact version you tested: `"package==X.Y.Z"`.
2. No ranges: not `>=X.Y.Z`, and not `>=X.Y.Z,<next_major` either. Reviewers reject them.
3. Put it in core `dependencies` only if every Janus session uses it. Anything
   provider-specific goes in an extra and is lazy-installed through
   `tools/lazy_deps.py`.
4. Run `uv lock` to regenerate `uv.lock`; the diff should hold only what you added.

To move a pin, change the version in `pyproject.toml` and run `uv lock` in the
same commit.

Two platform-specific entries in core, `ptyprocess` and `pywinpty`, are still
ranges. They are the exception, not a model for new entries.

The same rule is written at the top of `dependencies` in `pyproject.toml` and
in `CONTRIBUTING.md` → "Dependency pinning policy". Keep the three in step:
automated reviewers quote this section.

Reference: #2810 (bounds pass), #9801 (SHA pinning + audit CI), the May 2026
exact-pin update.

---

## Adding Configuration

### config.yaml options:
1. Add to `DEFAULT_CONFIG` in `janus_cli/config.py`
2. Bump `_config_version` (check the current value at the top of `DEFAULT_CONFIG`)
   ONLY if you need to actively migrate/transform existing user config
   (renaming keys, changing structure). Adding a new key to an existing
   section is handled automatically by the deep-merge and does NOT require
   a version bump.

### Top-level `config.yaml` sections (non-exhaustive):

`model`, `agent`, `terminal`, `compression`, `display`, `stt`, `tts`,
`memory`, `security`, `delegation`, `smart_model_routing`, `checkpoints`,
`auxiliary`, `curator`, `skills`, `gateway`, `logging`, `cron`, `profiles`,
`plugins`, `honcho`.

`auxiliary` holds per-task overrides for side-LLM work (curator, vision,
embedding, title generation, session_search, etc.) — each task can pin
its own provider/model/base_url/max_tokens/reasoning_effort. See
`agent/auxiliary_client.py::_resolve_auto` for resolution order.

`curator` holds the background skill-maintenance config —
`enabled`, `interval_hours`, `min_idle_hours`, `stale_after_days`,
`archive_after_days`, `backup` (nested).

### .env variables (SECRETS ONLY — API keys, tokens, passwords):
1. Add to `OPTIONAL_ENV_VARS` in `janus_cli/config.py` with metadata:
```python
"NEW_API_KEY": {
    "description": "What it's for",
    "prompt": "Display name",
    "url": "https://...",
    "password": True,
    "category": "tool",  # provider, tool, messaging, setting
},
```

Non-secret settings (timeouts, thresholds, feature flags, paths, display
preferences) belong in `config.yaml`, not `.env`. If internal code needs an
env var mirror for backward compatibility, bridge it from `config.yaml` to
the env var in code (see `gateway_timeout`, `terminal.cwd` → `TERMINAL_CWD`).

### Config loaders (three paths — know which one you're in):

| Loader | Used by | Location |
|--------|---------|----------|
| `load_cli_config()` | CLI mode | `cli.py` — merges CLI-specific defaults + user YAML |
| `load_config()` | `janus tools`, `janus setup`, most CLI subcommands | `janus_cli/config.py` — merges `DEFAULT_CONFIG` + user YAML |
| Direct YAML load | Gateway runtime | `gateway/runner.py` + `gateway/config.py` — reads user YAML raw |

If you add a new key and the CLI sees it but the gateway doesn't (or vice
versa), you're on the wrong loader. Check `DEFAULT_CONFIG` coverage.

### Working directory:
- **CLI** — uses the process's current directory (`os.getcwd()`).
- **Messaging** — uses `terminal.cwd` from `config.yaml`. The gateway bridges this
  to the `TERMINAL_CWD` env var for child tools. **`MESSAGING_CWD` has been
  removed** — the config loader prints a deprecation warning if it's set in
  `.env`. Same for `TERMINAL_CWD` in `.env`; the canonical setting is
  `terminal.cwd` in `config.yaml`.

---

## Skin/Theme System

The skin engine (`janus_cli/skin_engine.py`) provides data-driven CLI visual customization. Skins are **pure data** — no code changes needed to add a new skin.

### Architecture

```
janus_cli/skin_engine.py    # SkinConfig dataclass, built-in skins, YAML loader
~/.janus/skins/*.yaml       # User-installed custom skins (drop-in)
```

- `init_skin_from_config()` — called at CLI startup, reads `display.skin` from config
- `get_active_skin()` — returns cached `SkinConfig` for the current skin
- `set_active_skin(name)` — switches skin at runtime (used by `/skin` command)
- `load_skin(name)` — loads from user skins first, then built-ins, then falls back to default
- Missing skin values inherit from the `default` skin automatically

### What skins customize

| Element | Skin Key | Used By |
|---------|----------|---------|
| Banner panel border | `colors.banner_border` | `banner.py` |
| Banner panel title | `colors.banner_title` | `banner.py` |
| Banner section headers | `colors.banner_accent` | `banner.py` |
| Banner dim text | `colors.banner_dim` | `banner.py` |
| Banner body text | `colors.banner_text` | `banner.py` |
| Response box border | `colors.response_border` | `cli.py` |
| Spinner faces (waiting) | `spinner.waiting_faces` | `display.py` |
| Spinner faces (thinking) | `spinner.thinking_faces` | `display.py` |
| Spinner verbs | `spinner.thinking_verbs` | `display.py` |
| Spinner wings (optional) | `spinner.wings` | `display.py` |
| Tool output prefix | `tool_prefix` | `display.py` |
| Per-tool emojis | `tool_emojis` | `display.py` → `get_tool_emoji()` |
| Agent name | `branding.agent_name` | `banner.py`, `cli.py` |
| Welcome message | `branding.welcome` | `cli.py` |
| Response box label | `branding.response_label` | `cli.py` |
| Prompt symbol | `branding.prompt_symbol` | `cli.py` |

### Built-in skins

- `default` — Classic Janus gold/kawaii (the current look)
- `ares` — Crimson/bronze war-god theme with custom spinner wings
- `mono` — Clean grayscale monochrome
- `slate` — Cool blue developer-focused theme

### Adding a built-in skin

Add to `_BUILTIN_SKINS` dict in `janus_cli/skin_engine.py`:

```python
"mytheme": {
    "name": "mytheme",
    "description": "Short description",
    "colors": { ... },
    "spinner": { ... },
    "branding": { ... },
    "tool_prefix": "┊",
},
```

### User skins (YAML)

Users create `~/.janus/skins/<name>.yaml`:

```yaml
name: cyberpunk
description: Neon-soaked terminal theme

colors:
  banner_border: "#FF00FF"
  banner_title: "#00FFFF"
  banner_accent: "#FF1493"

spinner:
  thinking_verbs: ["jacking in", "decrypting", "uploading"]
  wings:
    - ["⟨⚡", "⚡⟩"]

branding:
  agent_name: "Cyber Agent"
  response_label: " ⚡ Cyber "

tool_prefix: "▏"
```

Activate with `/skin cyberpunk` or `display.skin: cyberpunk` in config.yaml.

---

## Plugins

Janus has two plugin surfaces. Both live under `plugins/` in the repo so
repo-shipped plugins can be discovered alongside user-installed ones in
`~/.janus/plugins/` and pip-installed entry points.

### General plugins (`janus_cli/plugins.py` + `plugins/<name>/`)

`PluginManager` discovers plugins from `~/.janus/plugins/`, `./.janus/plugins/`,
and pip entry points. Each plugin exposes a `register(ctx)` function that
can:

- Register Python-callback lifecycle hooks:
  `pre_tool_call`, `post_tool_call`, `pre_llm_call`, `post_llm_call`,
  `on_session_start`, `on_session_end`
- Register new tools via `ctx.register_tool(...)`
- Register CLI subcommands via `ctx.register_cli_command(...)` — the
  plugin's argparse tree is wired into `janus` at startup so
  `janus <pluginname> <subcmd>` works with no change to `main.py`

Hooks are invoked from `model_tools.py` (pre/post tool) and `run_agent.py`
(lifecycle). **Discovery timing pitfall:** `discover_plugins()` only runs
as a side effect of importing `model_tools.py`. Code paths that read plugin
state without importing `model_tools.py` first must call `discover_plugins()`
explicitly (it's idempotent).

### Post-compaction and tool-progress hooks

- `MemoryProvider.on_post_compress(messages, old_session_id=, new_session_id=)`
  (default no-op; `MemoryManager` fans out with per-provider isolation) and
  the `post_compress` plugin hook both fire in
  `agent/conversation_compression.py` after session rotation, before the
  lock is released. Observers only — never mutate the transcript there.
- `tools/tool_progress.py`: the tool executor binds the agent per turn
  (`bind_agent`); tools call `report_progress(name, message, progress,
  total)` to emit `tool.progress` through `tool_progress_callback` and touch
  activity. Capture `current_sink()` on the calling thread before hopping
  to another event loop (the MCP handler does this and passes
  `progress_callback=` to `session.call_tool`). Progress callbacks must
  ignore unknown event types.

### Memory-provider plugins (`plugins/memory/<name>/`)

Separate discovery system for pluggable memory backends. Current built-in
providers include **honcho, mem0, supermemory, byterover, hindsight,
holographic, openviking, retaindb**.

Each provider implements the `MemoryProvider` ABC (see `agent/memory_provider.py`)
and is orchestrated by `agent/memory_manager.py`. Lifecycle hooks include
`sync_turn(turn_messages)`, `prefetch(query)`, `shutdown()`, and optional
`post_setup(janus_home, config)` for setup-wizard integration.

**CLI commands via `plugins/memory/<name>/cli.py`:** if a memory plugin
defines `register_cli(subparser)`, `discover_plugin_cli_commands()` finds
it at argparse setup time and wires it into `janus <plugin>`. The
framework only exposes CLI commands for the **currently active** memory
provider (read from `memory.provider` in config.yaml), so disabled
providers don't clutter `janus --help`.

**Rule (Teknium, May 2026):** plugins MUST NOT modify core files
(`run_agent.py`, `cli.py`, `gateway/runner.py`, `janus_cli/main.py`, etc.).
If a plugin needs a capability the framework doesn't expose, expand the
generic plugin surface (new hook, new ctx method) — never hardcode
plugin-specific logic into core. PR #5295 removed 95 lines of hardcoded
honcho argparse from `main.py` for exactly this reason.

**No new in-tree memory providers (policy, May 2026):** the set of
built-in memory providers under `plugins/memory/` is closed. New memory
backends must ship as **standalone plugin repos** that users install
into `~/.janus/plugins/` (or via pip entry points) — they implement
the same `MemoryProvider` ABC, register through the same discovery
path, and integrate via `janus memory setup` / `post_setup()` without
landing in this tree. PRs that add a new directory under
`plugins/memory/` will be closed with a pointer to publish the
provider as its own repo. Existing in-tree providers stay; bug fixes
to them are welcome.

### Model-provider plugins (`plugins/model-providers/<name>/`)

Every inference backend (openrouter, anthropic, gmi, deepseek, nvidia, …)
ships as a plugin here. Each plugin's `__init__.py` calls
`providers.register_provider(ProviderProfile(...))` at module load.
`providers/__init__.py._discover_providers()` is a **lazy, separate
discovery system** — scanned on first `get_provider_profile()` or
`list_providers()` call, NOT by the general PluginManager.

Scan order:
1. Bundled: `<repo>/plugins/model-providers/<name>/`
2. User: `$JANUS_HOME/plugins/model-providers/<name>/`
3. Legacy: `<repo>/providers/<name>.py` (back-compat)

User plugins of the same name override bundled ones — `register_provider()`
is last-writer-wins. This lets third parties swap out any built-in
profile without a repo patch.

The general PluginManager records `kind: model-provider` manifests but does
NOT import them (would double-instantiate `ProviderProfile`). Plugins
without an explicit `kind:` get auto-coerced via a source-text heuristic
(`register_provider` + `ProviderProfile` in `__init__.py`).

Full authoring guide: `website/docs/developer-guide/model-provider-plugin.md`.

### Dashboard / context-engine / image-gen plugin directories

`plugins/context_engine/`, `plugins/image_gen/`, etc. follow the same
pattern (ABC + orchestrator + per-plugin directory). Context engines
plug into `agent/context_engine.py`; image-gen providers into
`agent/image_gen_provider.py`. Reference / docs-companion plugins
(`example-dashboard`, `strike-freedom-cockpit`, `plugin-llm-example`,
`plugin-llm-async-example`) live in a separate `janus-example-plugins`
companion repo, not in this tree.

---

## Skills

Two parallel surfaces:

- **`skills/`** — built-in skills shipped and loadable by default.
  Organized by category directories (e.g. `skills/github/`, `skills/mlops/`).
- **`optional-skills/`** — heavier or niche skills shipped with the repo but
  NOT active by default. Installed explicitly via
  `janus skills install official/<category>/<skill>`. Adapter lives in
  `tools/skills_hub.py` (`OptionalSkillSource`). Categories include
  `autonomous-ai-agents`, `blockchain`, `communication`, `creative`,
  `devops`, `email`, `health`, `mcp`, `migration`, `mlops`, `productivity`,
  `research`, `security`, `web-development`.

When reviewing skill PRs, check which directory they target — heavy-dep or
niche skills belong in `optional-skills/`.

### SKILL.md frontmatter

Standard fields: `name`, `description`, `version`, `author`, `license`,
`platforms` (OS-gating list: `[macos]`, `[linux, macos]`, ...),
`metadata.janus.tags`, `metadata.janus.category`,
`metadata.janus.related_skills`, `metadata.janus.config` (config.yaml
settings the skill needs — stored under `skills.config.<key>`, prompted
during setup, injected at load time).

Top-level `tags:` and `category:` are also accepted and mirrored from
`metadata.janus.*` by the loader.

### Skill authoring standards (HARDLINE)

Every new or modernized skill — bundled, optional, or contributed —
must meet these standards before merge. Reviewers reject PRs that
violate them.

1. **`description` ≤ 60 characters, one sentence, ends with a period.**
   Long descriptions bloat skill listings and dilute the model's
   attention when many skills are loaded. State the capability, not
   the implementation. No marketing words ("powerful",
   "comprehensive", "seamless", "advanced"). Don't repeat the skill
   name. Verify with:
   ```python
   import re, pathlib
   m = re.search(r'^description: (.*)$',
                 pathlib.Path('skills/<cat>/<name>/SKILL.md').read_text(),
                 re.MULTILINE)
   assert len(m.group(1)) <= 60, len(m.group(1))
   ```

2. **Tools referenced in SKILL.md prose must be native Janus tools or
   MCP servers the skill explicitly expects.** When the skill needs a
   capability, point at the proper tool by name in backticks
   (`` `terminal` ``, `` `web_extract` ``, `` `read_file` ``,
   `` `patch` ``, `` `search_files` ``, `` `vision_analyze` ``,
   `` `browser_navigate` ``, `` `delegate_task` ``, etc.). Do NOT
   name shell utilities the agent already has wrapped — `grep` →
   `search_files`, `cat`/`head`/`tail` → `read_file`, `sed`/`awk` →
   `patch`, `find`/`ls` → `search_files target='files'`. If the skill
   depends on an MCP server, name the MCP server and document the
   expected setup in `## Prerequisites`. Anything else (third-party
   CLIs, shell pipelines, etc.) is fair game inside script files but
   should not be the headline interaction surface in the prose.

3. **`platforms:` gating audited against actual script imports.**
   Skills that use POSIX-only primitives (`fcntl`, `termios`,
   `os.setsid`, `os.kill(pid, 0)` for liveness, `/proc`, `/tmp`
   hardcoded, `signal.SIGKILL`, bash heredocs, `osascript`, `apt`,
   `systemctl`) must declare their supported platforms. Default
   posture: try to fix it cross-platform first — `tempfile.gettempdir`,
   `pathlib.Path`, `psutil.pid_exists`, Python-level filtering instead
   of `grep`. Gate to a narrower set only when the dependency is
   genuinely platform-bound.

4. **`author` credits the human contributor first.** For external
   contributions, the contributor's real name + GitHub handle goes
   first; "Janus Agent" is the secondary collaborator. If the
   contributor's commit shows "Janus Agent" as author (because they
   used Janus to draft the skill), replace it with their actual name
   — credit the human, not the tool.

5. **SKILL.md body uses the modern section order.** `# <Skill> Skill`
   title, 2-3 sentence intro stating what it does and doesn't do,
   `## When to Use`, `## Prerequisites`, `## How to Run`,
   `## Quick Reference`, `## Procedure`, `## Pitfalls`,
   `## Verification`. Target ~200 lines for a complex skill,
   ~100 lines for a simple one. Cut redundant intro fluff, marketing
   prose, and re-explanations of env vars already in
   `## Prerequisites`.

6. **Scripts go in `scripts/`, references in `references/`,
   templates in `templates/`.** Don't expect the model to inline-write
   parsers, XML walkers, or non-trivial logic every call — ship a
   helper script. Reference it from SKILL.md by path relative to the
   skill directory.

7. **Tests live at `tests/skills/test_<skill>_skill.py`** and use only
   stdlib + pytest + `unittest.mock`. No live network calls. Run via
   `scripts/run_tests.sh tests/skills/test_<skill>_skill.py -q`.

8. **`.env.example` additions are isolated to a clearly delimited
   block.** Don't touch the surrounding file — contributor-supplied
   `.env.example` versions are usually stale and edits outside the
   skill's own block must be dropped during salvage.

The full salvage / modernization checklist for external skill PRs
lives in the `janus-agent-dev` skill at
`references/new-skill-pr-salvage.md` — load it before polishing
contributor skill PRs.

---

## Toolsets

All toolsets are defined in `toolsets.py` as a single `TOOLSETS` dict.
Each platform's adapter picks a base toolset (e.g. Telegram uses
`"messaging"`); `_JANUS_CORE_TOOLS` is the default bundle most
platforms inherit from.

Current toolset keys: `browser`, `clarify`, `code_execution`, `cronjob`,
`debugging`, `delegation`, `discord`, `discord_admin`, `feishu_doc`,
`feishu_drive`, `file`, `homeassistant`, `image_gen`, `kanban`, `memory`,
`messaging`, `moa`, `rl`, `safe`, `search`, `session_search`, `skills`,
`spotify`, `terminal`, `todo`, `tts`, `video`, `vision`, `web`, `yuanbao`.

Enable/disable per platform via `janus tools` (the curses UI) or the
`tools.<platform>.enabled` / `tools.<platform>.disabled` lists in
`config.yaml`.

---

## Delegation (`delegate_task`)

`tools/delegate_tool.py` spawns a subagent with an isolated
context + terminal session. Synchronous: the parent waits for the
child's summary before continuing its own loop — if the parent is
interrupted, the child is cancelled.

Two shapes:

- **Single:** pass `goal` (+ optional `context`, `toolsets`).
- **Batch (parallel):** pass `tasks: [...]` — each gets its own subagent
  running concurrently. Concurrency is capped by
  `delegation.max_concurrent_children` (default 3).

Roles:

- `role="leaf"` (default) — focused worker. Cannot call `delegate_task`,
  `clarify`, `memory`, `send_message`, `execute_code`.
- `role="orchestrator"` — retains `delegate_task` so it can spawn its
  own workers. Gated by `delegation.orchestrator_enabled` (default true)
  and bounded by `delegation.max_spawn_depth` (default 1 = no nesting).

Key config knobs (under `delegation:` in `config.yaml`):
`max_concurrent_children`, `max_spawn_depth`, `child_timeout_seconds`,
`orchestrator_enabled`, `subagent_auto_approve`, `inherit_mcp_toolsets`,
`max_iterations`.

Synchronicity rule: by default delegate_task blocks the parent turn and
is **not** durable. For work that must outlive the turn use
`delegate_task(background=true)` (below), `cronjob`, or
`terminal(background=True, notify_on_complete=True)`.

### Background delegation (`background=true`)

Off by default (`delegation.background.enabled: false`); bounded by
`delegation.background.max_running` (default 3) per process, and by the
same autonomy freeze / spend caps as foreground spawns.

- `tools/delegate_tool.py::_start_background_children` builds the
  children exactly as the foreground path does, then hands them to
  `agent/background_delegation.py::BackgroundDelegationManager`, which
  records a row in `SessionDB.delegations` **before** starting a daemon
  thread (with the parent's `contextvars` copied so gateway routing still
  resolves in the child's tools) and returns the handle at once:
  `{"background": true, "delegations": [{id, child_session_id, goal, status}]}`.
- Background children are removed from `parent._active_children` on
  purpose: a parent interrupt, `/new` or gateway cache eviction must not
  kill them. `stop_child` / `janus delegations stop` does. They also skip
  the `_last_resolved_tool_names` restore in `_run_single_child` (set
  `_delegate_saved_tool_names = None`) so a finishing child never clobbers
  the global from a stray thread.
- The child's transcript streams to its own session row
  (`sessions.parent_session_id`), which is what `janus delegations attach`
  prints. Background children get `_flush_db_each_iteration = True`, which
  makes `conversation_loop` call `_flush_messages_to_session_db` after every
  tool iteration (the default agent only persists at turn start/exit), so
  `attach --follow` and a crash both see the iterations that already ran.
- `_run_single_child` (and the foreground batch pool) submit the child's
  `run_conversation` under `contextvars.copy_context().run`: executor
  threads start with an empty context, and `JANUS_SESSION_*` routing plus
  the runtime-cwd override are ContextVars, not `os.environ`.
- On completion the manager writes the outcome to the row and emits a
  `delegation_complete` event. With no sink it goes on
  `tools.process_registry.completion_queue`, which the CLI and TUI already
  drain into the live session (`format_process_notification` renders
  `delegation_*` types). The gateway registers a sink at start-up
  (`GatewayRunner._register_background_delegation_sink`) and injects an
  internal `MessageEvent` routed by the stored route / session key, via the
  same `_inject_watch_notification` path background processes use.
- `janus delegations stop <id>` from another process sets
  `delegations.stop_requested`; the owning manager polls that flag and
  interrupts the child. In-process stops interrupt directly.
- A restart cannot resume a half-run child. `reconcile_orphans` marks rows
  whose worker pid is dead as `orphaned`; with `announce=True` (gateway
  start-up, in-process managers) it also emits `delegation_orphaned` once
  for every orphaned row whose `delivered_at` is still empty and marks it
  delivered. `janus delegations list` reconciles with `announce=False`
  because that process cannot reach the parent: it only flips the status
  and keeps showing the row in the default listing until a surface that
  can announce it has done so.
- Never put a `delegations` row in a state the manager cannot settle:
  `finish_delegation` is first-writer-wins so a late failure cannot
  overwrite a recorded result.

Profiles (`delegation.profiles.<name>`, selected with
`delegate_task(profile=...)` or per task in `tasks`): each may set
`provider` / `model` / `base_url` / `api_key` / `api_mode`, `toolsets`,
`max_iterations`, `budget_usd` and `role`. Precedence is explicit call
argument > profile > global `delegation.*`. A profile that names any of
`model` / `provider` / `base_url` replaces the global credential set whole
(so a global `base_url` never shadows a profile's `provider`) and skips
Track D routing; a caps-only profile keeps the global model. All profile
names are resolved before any child is built. `budget_usd` is stored on
the child as `_session_cost_limit_usd_override`; the loop's turn-boundary
cost gate uses the tighter of it and `budget.session_cost_usd`. CLI:
`janus_cli/delegation_profiles.py` (`janus delegation profiles
list|add|remove`; `add` with no name is a guided picker).

---

## Backups (`janus backup` / `janus import`)

`janus_cli/backup.py`. Full backups zip the Janus home (SQLite files via
`sqlite3.backup()`, sidecars skipped). Optional, all defaulting from the
top-level `backup:` config section (read with `read_raw_config()` so an empty
home is not given a config.yaml): `--encrypt age|gpg` + `--recipient` builds
the plaintext zip in a temp dir and writes only the encrypted file to the
destination; `--exclude-secrets` drops `.env` / `auth.json`; `--keep N`
prunes only `janus-backup-*` archives, after `testzip()` verification.
`janus import` decrypts `.zip.age` (needs `--identity`) / `.zip.gpg` to a
temp file and then runs the normal import. The tools are shelled out to;
never pip-installed.

---

## Local models (`janus model --local`)

`janus_cli/local_models.py`: `detect_hardware()` → `usable_memory_gb()`
(Apple Silicon 70% of RAM, NVIDIA 90% of VRAM, else 50% of RAM) →
`pick_model()` from the small `CATALOG` (largest first). Ollama present →
`ollama pull` then `_save()` writes `model.provider: custom`, `base_url`
`http://localhost:11434/v1`, `default`, and a `custom_providers` entry;
llama.cpp only → same with `:8080/v1` plus the printed `llama-server -hf`
command. Never installs anything without `--install` (Homebrew on macOS
only); `--dry-run` writes nothing. Probes (`_which`, `_run`,
`_ollama_reachable`, `detect_hardware`) are module functions so tests patch
them.

---

## A2A server (`gateway/platforms/a2a.py`)

Off unless `API_SERVER_A2A` (or the adapter's `extra["a2a"]`) is truthy.
`APIServerAdapter._register_a2a_routes()` adds the public agent card
(`/.well-known/agent-card.json` + legacy `agent.json`) and bearer-authed
`POST /a2a` (JSON-RPC: `message/send`|`SendMessage`, `tasks/get`|`GetTask`,
`tasks/cancel`|`CancelTask`). `contextId` = Janus session id; tasks are
synchronous and kept in a 256-entry in-memory `TaskStore`; agent failures
return a `failed` task, never a 500. No streaming/push yet. Bot-to-bot DMs
are intentionally not built (kanban covers intra-Janus coordination).

---

## Curator (skill lifecycle)

Background skill-maintenance system that tracks usage on agent-created
skills and auto-archives stale ones. Users never lose skills; archives
go to `~/.janus/skills/.archive/` and are restorable.

- **Core:** `agent/curator.py` (review loop, auto-transitions, LLM review
  prompt) + `agent/curator_backup.py` (pre-run tar.gz snapshots).
- **CLI:** `janus_cli/curator.py` wires `janus curator <verb>` where
  verbs are: `status`, `run`, `pause`, `resume`, `pin`, `unpin`,
  `archive`, `restore`, `prune`, `backup`, `rollback`.
- **Telemetry:** `tools/skill_usage.py` owns the sidecar
  `~/.janus/skills/.usage.json` — per-skill `use_count`, `view_count`,
  `patch_count`, `last_activity_at`, `state` (active / stale /
  archived), `pinned`.

Invariants:
- Curator only touches skills with `created_by: "agent"` provenance —
  bundled + hub-installed skills are off-limits.
- Never deletes; max destructive action is archive.
- Pinned skills are exempt from every auto-transition and from the
  LLM review pass.
- `skill_manage(action="delete")` refuses pinned skills; patch/edit/
  write_file/remove_file go through so the agent can keep improving
  pinned skills.

Config section (`curator:` in `config.yaml`):
`enabled`, `interval_hours`, `min_idle_hours`, `stale_after_days`,
`archive_after_days`, `backup.*`.

Full user-facing docs: `website/docs/user-guide/features/curator.md`.


Per-skill history (`agent/skill_versions.py`, `skills.versions.enabled`,
default off): `skill_manage` calls `record_version()` before
edit/patch/delete/write_file/remove_file, and `self_improve` before an
in-place promotion. Copies go to `skills/.versions/<name>/<id>/` (excluded
from discovery via `EXCLUDED_SKILL_DIRS`); beyond `max_versions` they move
to `.archive/`, never deleted. `restore_version()` records the current
state first and refuses pinned skills without `force`. CLI:
`janus skills history|diff|undo` (`janus_cli/skills_versions_cli.py`).
`record_version` never raises — history must not block a mutation.
---

## Evals (`janus evals`)

Behavior regression harness: YAML specs (prompt + deterministic checks
against the final response and tool-call trace) run through a fresh
`AIAgent`, hermetic by default (`skip_memory` / `skip_context_files`).

- **Core:** `agent/evals.py` — spec loading, check evaluation
  (`contains`, `not_contains`, `regex`, `min_length`, `max_length`,
  `tool_called`, `tool_not_called`), runner with injectable
  `agent_runner` for tests, JSONL results under
  `$JANUS_HOME/evals/results/`.
- **CLI:** `janus_cli/evals.py` wires `janus evals run|list|init|results`
  (the curator `register_cli` pattern). `run --filter <substr>`,
  `run --model <m>` for cross-model A/B.
- Specs live in `$JANUS_HOME/evals/*.yaml`; `init` scaffolds a starter
  suite including the dialectic validation pair.
- Don't write change-detector evals (exact-match snapshots) — same rule
  as tests (see "Don't write change-detector tests").

Full user-facing docs: `website/docs/user-guide/features/evals.md`.

---

## Dialectic deliberation (`agent/deliberation.py`)

Two-headed adversarial reasoning — advocate vs skeptic/opponent, arbiter
rules on the stronger ARGUMENT (never the majority). Design doc:
`plans/dialectic-learning-gate.md`.

Three entry points, all with injectable `llm_caller`, all "never raises":

- `deliberate(question, context)` — backs the `deliberate` tool (`moa`
  toolset, default-off). Verdict includes `frame_dependent` — when both
  framings are honestly valid the answer states both frames.
- `red_team_claims(claims)` — batched admission gate for mined
  facts/skills. **Batching invariant:** all claims in ONE advocate +
  ONE skeptic + ONE arbiter call (3 calls per session-end mine, never
  per-claim).
- `quorum_classify(question, transcript)` — charitable + strict judges;
  only agreement yields a label, disagreement is `None` (contested).

Integration (gated by `learning.dialectic.*`, master switch default
**false**): `memory_miner` (rejected facts never reach the store, kept in
`result["red_team"]`), `skill_miner` (rejected proposals still written as
drafts but flagged with the objection), `outcome_tracker.classify_session`
(quorum replaces the single judge).

Invariants:
- Infrastructure errors **fail open** to single-witness behavior; a real
  arbiter rejection is never overridden.
- Nothing is silently destroyed — rejections carry the skeptic's
  objection.
- Per-stance model pinning via `auxiliary.dialectic_advocate` /
  `dialectic_skeptic` / `dialectic_arbiter` (registered in `_AUX_TASKS`).
- Runs post-session only — never touches the live conversation's prompt
  cache.

Full user-facing docs: `website/docs/user-guide/features/deliberation.md`.

---

## Self-learning loop

A post-session, best-effort, **config-gated (default off)**, injectable-`llm_caller`
pipeline that turns sessions into durable improvement. Every module never raises
into the agent loop and routes paths through `get_janus_home()`. Fired at session
end by `agent/auto_mine.py` and consolidated offline by `agent/sleep.py`.

- **Reward signal** — `agent/outcome_tracker.py`: `classify_session` →
  `record_outcome` (per-session success/fail attributed to skills/persona, in
  `learning/outcomes.json`). Also the continual-learning metrics
  `learning_metrics()` (forward/backward transfer, forgetting, skill-diversity
  trend = collapse early-warning). Gated by `learning.track_outcomes`.
- **Reflexion write-back** — `agent/lessons.py`: a classified *failure* distills
  one transferable lesson keyed to task type (`learning/lessons.json`), recalled
  by the `recall_lessons` tool. Wired into `auto_mine` (`learning.reflexion`).
- **Mining** — `agent/memory_miner.py` (durable facts) and `agent/skill_miner.py`
  (draft skills, **quarantined** under `skills/.drafts/` for review). Both carry
  the dialectic red-team admission gate.
- **Flush before compaction** — `agent/memory_flush.py`, called from
  `conversation_compression` just before `context_compressor.compress()`
  when `memory.flush_before_compaction` is on (default off). Runs
  `mine_session_memory` on messages not flushed yet (fingerprints kept on
  the agent as `_memory_flush_seen`; prior `[CONTEXT COMPACTION]` summaries
  skipped) into a fresh disk-loaded `MemoryStore`, so the live prompt
  snapshot is untouched. Returns errors instead of raising; skipped when
  frozen or memory is off.
- **Provenance + lint** — `agent/memory_provenance.py` (`memory.provenance`,
  default off): `MemoryStore.add/replace/remove` call `record()`; callers set
  `provenance_context(source, session_id=, untrusted=)` (the agent's memory
  tool intercepts use `turn_has_untrusted(messages)`; the miner tags
  `miner`, untrusted if the transcript held `<untrusted-content>`). Sidecar
  `memories/provenance.db`; never in the prompt; never raises.
  `agent/memory_lint.py` + `janus memory lint` are read-only (contradiction via
  `memory_gardener.find_stale`, duplicates, unknown/untrusted origin, stale).
- **Consolidation** — `agent/sleep.py` `run_sleep_cycle`: graduate → reconcile
  (`memory_gardener.py`) → prune by salience → synthesize cross-session lessons →
  **ACE playbook curation** (below). `maybe_run_sleep` is the schedule gate
  (`sleep.*`), wired into the gateway cron like `maybe_run_curator`.
- **Skill graph** — `agent/skill_graph.py`: verifiable-reward promotion
  (`assess_promotability` = self-test pass **and** success-rate ≥ threshold).
- **Eval spine** — `agent/eval_trend.py` (longitudinal pass-rate curve +
  `compare_feature` A/B), `agent/eval_miner.py` (failure → quarantined
  regression-pin eval in `evals/.drafts/`). Gated by `evals.trend.*` /
  `evals.autopin`; `maybe_run_trend` runs on the gateway cron.

### ACE playbook (`agent/playbook.py`) — the loop tunes its OWN prompts

The one place Janus edits its learning machinery. `for_scope(scope)` /
`augment_system(base, scope)` prepend a small curated guidance block to the
loop's step system prompts (currently `memory_miner` + `lessons`). Guidance is
distilled from recent activity (`propose`, the Generator), admitted ONLY through
`deliberation.red_team_claims` (the Reflector — **fails closed**: no entry
without a passing verdict), and merged/deduped/pruned by score (`curate` +
`prune`, the Curator — never collapsed into a lossy summary). `run_curation`
runs in the sleep cycle. **Capped** (`learning.playbook.max_entries`),
**default-off** (`learning.playbook.enabled`). Inspect: `janus learning playbook`.

## Consensus / smart model routing (`agent/model_routing.py`)

Routes each task to the right-cost model. `agent/task_complexity.py`
`classify_complexity` is a **free local heuristic** (no token cost — spending a
token to classify would defeat the savings; `complexity_mode: "model"` escalates
only the ambiguous `mid` band). `model_routing.route()` maps band → tier
(`consensus.model_tiers` cheap/mid/smart) → model; for hard tasks with the
ensemble on it pulls strong members from the model-strengths KB
(`agent/model_strengths.py`) for the `mixture_of_agents` tool. Surfaced as the
`consensus` tool (`tools/consensus_tool.py`, check_fn-gated on
`consensus.enabled`), the `janus consensus` CLI (`janus_cli/consensus.py`), and a
`janus setup` section. **Cache-safe by design**: routing decides at task entry (a
tool call or a delegated subtask), never mid-conversation.

---

## Cron (scheduled jobs)

`cron/jobs.py` (job store) + `cron/scheduler.py` (tick loop). Agents
schedule jobs via the `cronjob` tool; users via `janus cron <verb>`
(`list`, `add`, `edit`, `pause`, `resume`, `run`, `remove`) or the
`/cron` slash command.

Supported schedule formats:
- Duration: `"30m"`, `"2h"`, `"1d"`
- "every" phrase: `"every 2h"`, `"every monday 9am"`
- 5-field cron expression: `"0 9 * * *"`
- ISO timestamp (one-shot): `"2026-06-01T09:00:00Z"`

Per-job fields include `skills` (load specific skills), `model` /
`provider` overrides, `script` (pre-run data-collection script whose
stdout is injected into the prompt; `no_agent=True` turns the script
into the entire job), `context_from` (chain job A's last output into
job B's prompt), `workdir` (run in a specific directory with its
`AGENTS.md`/`CLAUDE.md` loaded), and multi-platform delivery.

Hardening invariants:
- **3-minute hard interrupt** on cron sessions — runaway agent loops
  cannot monopolize the scheduler.
- Catchup window: half the job's period, clamped to 120s–2h.
- Grace window: 120s for one-shot jobs whose fire time was missed.
- `janus cron suggest` (`cron/to_script.py`) finds jobs whose runs did only
  what a script can do, drafts the script in one model call, and switches a job
  to `no_agent` only after a trial that worked and the user's yes
- File lock at `~/.janus/cron/.tick.lock` prevents duplicate ticks
  across processes.
- Cron sessions pass `skip_memory=True` by default; memory providers
  intentionally do not run during cron.

Cron deliveries are **not** mirrored into the target gateway session —
they land in their own cron session with a header/footer frame so the
main conversation's message-role alternation stays intact.

---

## Kanban (multi-agent work queue)

Durable SQLite-backed board that lets multiple profiles / workers
collaborate on shared tasks. Users drive it via `janus kanban <verb>`;
workers spawned by the dispatcher drive it via a dedicated `kanban_*`
toolset so their schema footprint is zero when they're not inside a
kanban task.

- **CLI:** `janus_cli/kanban.py` wires `janus kanban` with verbs
  `init`, `create`, `list` (alias `ls`), `show`, `assign`, `link`,
  `unlink`, `comment`, `complete`, `block`, `unblock`, `archive`,
  `tail`, plus less-commonly-used `watch`, `stats`, `runs`, `log`,
  `assignees`, `heartbeat`, `notify-*`, `dispatch`, `daemon`, `gc`.
- **Worker/orchestrator toolset:** `tools/kanban_tools.py` exposes
  `kanban_show`, `kanban_complete`, `kanban_block`, `kanban_heartbeat`,
  `kanban_comment`, `kanban_create`, `kanban_link`; profiles that
  explicitly enable the `kanban` toolset outside a dispatcher-spawned
  task also get `kanban_list` and `kanban_unblock` for board routing.
- **Dispatcher:** long-lived loop that (default every 60s) reclaims
  stale claims, promotes ready tasks, atomically claims, and spawns
  assigned profiles. Runs **inside the gateway** by default via
  `kanban.dispatch_in_gateway: true`.
- **Plugin assets:** `plugins/kanban/dashboard/` (web UI). The standalone
  dispatcher daemon and its systemd unit were retired; the gateway is the
  only dispatcher.

Isolation model:
- **Board** is the hard boundary — workers are spawned with
  `JANUS_KANBAN_BOARD` pinned in their env so they can't see other
  boards.
- **Tenant** is a soft namespace *within* a board — one specialist
  fleet can serve multiple businesses with workspace-path + memory-key
  isolation.
- After `kanban.failure_limit` consecutive non-success attempts on the
  same task (default: 2), the dispatcher auto-blocks it to prevent spin
  loops.

Full user-facing docs: `website/docs/user-guide/features/kanban.md`.

---

## Important Policies

### Prompt Caching Must Not Break

Janus-Agent ensures caching remains valid throughout a conversation. **Do NOT implement changes that would:**
- Alter past context mid-conversation
- Change toolsets mid-conversation
- Reload memories or rebuild system prompts mid-conversation

Cache-breaking forces dramatically higher costs. The ONLY time we alter context is during context compression.

Slash commands that mutate system-prompt state (skills, tools, memory, etc.)
must be **cache-aware**: default to deferred invalidation (change takes
effect next session), with an opt-in `--now` flag for immediate
invalidation. See `/skills install --now` for the canonical pattern.

### Untrusted External Content Must Stay Fenced

Content from outside the trust envelope — extracted web pages, webhook
payload values — is wrapped in `<untrusted-content>` fences
(`agent/untrusted_content.py`) before it reaches the model, with embedded
fence tags and `<memory-context>` impersonation stripped first. When adding
a new ingress surface (platform adapter, fetch tool), fence content-shaped
external values the same way; when rendering text for *delivery to humans*
(deliver_only routes, delivery metadata), pass literal values — fences are
for the model only. This is a heuristic mitigation, not a security boundary
(see `SECURITY.md` §2.2), but it must not regress silently. Toggle:
`security.fence_untrusted_content`.

### Background Process Notifications (Gateway)

When `terminal(background=true, notify_on_complete=true)` is used, the gateway runs a watcher that
detects process completion and triggers a new agent turn. Control verbosity of background process
messages with `display.background_process_notifications`
in config.yaml (or `JANUS_BACKGROUND_NOTIFICATIONS` env var):

- `all` — running-output updates + final message (default)
- `result` — only the final completion message
- `error` — only the final message when exit code != 0
- `off` — no watcher messages at all

---

## Profiles: Multi-Instance Support

Janus supports **profiles** — multiple fully isolated instances, each with its own
`JANUS_HOME` directory (config, API keys, memory, sessions, skills, gateway, etc.).

The core mechanism: `_apply_profile_override()` in `janus_cli/main.py` sets
`JANUS_HOME` before any module imports. All `get_janus_home()` references
automatically scope to the active profile.

### Rules for profile-safe code

1. **Use `get_janus_home()` for all JANUS_HOME paths.** Import from `janus_constants`.
   NEVER hardcode `~/.janus` or `Path.home() / ".janus"` in code that reads/writes state.
   ```python
   # GOOD
   from janus_constants import get_janus_home
   config_path = get_janus_home() / "config.yaml"

   # BAD — breaks profiles
   config_path = Path.home() / ".janus" / "config.yaml"
   ```

2. **Use `display_janus_home()` for user-facing messages.** Import from `janus_constants`.
   This returns `~/.janus` for default or `~/.janus/profiles/<name>` for profiles.
   ```python
   # GOOD
   from janus_constants import display_janus_home
   print(f"Config saved to {display_janus_home()}/config.yaml")

   # BAD — shows wrong path for profiles
   print("Config saved to ~/.janus/config.yaml")
   ```

3. **Module-level constants are fine** — they cache `get_janus_home()` at import time,
   which is AFTER `_apply_profile_override()` sets the env var. Just use `get_janus_home()`,
   not `Path.home() / ".janus"`.

4. **Tests that mock `Path.home()` must also set `JANUS_HOME`** — since code now uses
   `get_janus_home()` (reads env var), not `Path.home() / ".janus"`:
   ```python
   with patch.object(Path, "home", return_value=tmp_path), \
        patch.dict(os.environ, {"JANUS_HOME": str(tmp_path / ".janus")}):
       ...
   ```

5. **Gateway platform adapters should use token locks** — if the adapter connects with
   a unique credential (bot token, API key), call `acquire_scoped_lock()` from
   `gateway.status` in the `connect()`/`start()` method and `release_scoped_lock()` in
   `disconnect()`/`stop()`. This prevents two profiles from using the same credential.
   See `gateway/platforms/telegram.py` for the canonical pattern.

6. **Profile operations are HOME-anchored, not JANUS_HOME-anchored** — `_get_profiles_root()`
   returns `Path.home() / ".janus" / "profiles"`, NOT `get_janus_home() / "profiles"`.
   This is intentional — it lets `janus -p coder profile list` see all profiles regardless
   of which one is active.

### Delivery-obligation ledger (Gateway)

`gateway/delivery_ledger.py` makes outbound replies durable. The **adapter** (not the runner) sends the final reply of a turn, in `BasePlatformAdapter._process_message_background` → `_send_with_retry`; that call site records an obligation row in `state.db` (`delivery_obligations`, status `sending`) *before* the send and settles it afterwards — `delivered`, or `pending` with a backoff from `BACKOFF_SCHEDULE_S` (30 s → 30 min, `MAX_ATTEMPTS` = 8, then `abandoned`). `cron/scheduler._deliver_result` does the same per target. `GatewayRunner._delivery_replay_watcher` calls `DeliveryLedger.replay_once(self.adapters)` every 15 s: it claims due rows atomically (plus `sending` rows a dead process left behind for longer than `STALE_SENDING_S`), sends them through the connected adapter with `metadata["replayed"] = True`, and leaves rows alone whose platform is not connected yet. Delivery is therefore at-least-once; a reply older than `MAX_AGE_S` (24 h) is abandoned rather than replayed. The runner injects the ledger with `adapter.set_delivery_ledger(...)` next to `set_message_handler` (both the start-up and reconnect wiring blocks) and shares it with the cron thread via `cron.scheduler.set_delivery_ledger`. Storage primitives are on `SessionDB` (`create_obligation`, `claim_due_obligations`, `settle_obligation_*`, `release_obligation`); policy stays in the ledger module. Streaming replies are not journaled — the stream consumer confirms delivery itself. `janus gateway obligations [--replay]` inspects the ledger; `gateway.delivery_ledger: false` turns journaling off. The ledger must never break a live send: every public method swallows its own storage errors.

## Known Pitfalls

### A context-sensitive config default MUST be a sentinel, never a literal
`load_config()` deep-merges `DEFAULT_CONFIG` into every result, and `save_config()`
writes the **full merged config** back to disk. So a resolver written as
"explicit value wins, otherwise decide by context" is **dead code** if the
default is a plain `True`/`False` — `cfg_get(..., default=None)` reads the
merged-in literal as an explicit user choice and the context branch never runs.
Ship the default as a sentinel (`"auto"`) that the resolver checks for, and add
a `migrate_config()` step to reclaim the literal already materialized in
existing users' `config.yaml`; otherwise the fix only reaches fresh installs.

This bit `skills.guard_agent_created` (gap G5): the headless-defaults-ON guard
shipped and never once fired. Every test stubbed `load_config` with a dict that
*omitted* the key — the one shape production never produces — so nothing caught
it. **When testing a config resolver, exercise the real `load_config` at least
once.** See `tools/skill_manager_tool.py::_guard_agent_created_enabled` and
`tests/tools/test_skill_guard_headless.py`.

### DO NOT hardcode `~/.janus` paths
Use `get_janus_home()` from `janus_constants` for code paths. Use `display_janus_home()`
for user-facing print/log messages. Hardcoding `~/.janus` breaks profiles — each profile
has its own `JANUS_HOME` directory. This was the source of 5 bugs fixed in PR #3575.

### DO NOT introduce new `simple_term_menu` usage
Existing call sites in `janus_cli/main.py` remain for legacy fallback only;
the preferred UI is curses (stdlib) because `simple_term_menu` has
ghost-duplication rendering bugs in tmux/iTerm2 with arrow keys. New
interactive menus must use `janus_cli/curses_ui.py` — see
`janus_cli/tools_config.py` for the canonical pattern.

### DO NOT use `\033[K` (ANSI erase-to-EOL) in spinner/display code
Leaks as literal `?[K` text under `prompt_toolkit`'s `patch_stdout`. Use space-padding: `f"\r{line}{' ' * pad}"`.

### `_last_resolved_tool_names` is a process-global in `model_tools.py`
`_run_single_child()` in `delegate_tool.py` saves and restores this global around subagent execution. If you add new code that reads this global, be aware it may be temporarily stale during child agent runs.

### DO NOT hardcode cross-tool references in schema descriptions
Tool schema descriptions must not mention tools from other toolsets by name (e.g., `browser_navigate` saying "prefer web_search"). Those tools may be unavailable (missing API keys, disabled toolset), causing the model to hallucinate calls to non-existent tools. If a cross-reference is needed, add it dynamically in `get_tool_definitions()` in `model_tools.py` — see the `browser_navigate` / `execute_code` post-processing blocks for the pattern.

### Gateway approvals are scoped to the request and the requester

`tools/approval.py::_await_gateway_decision` stamps every pending approval
with `request_id`, `command_hash` and `requester` (`JANUS_SESSION_USER_ID`).
`resolve_gateway_approval(session_key, choice, resolve_all, *, approver,
request_id)` only resolves entries the approver may answer: a `request_id`
pins one prompt (stale ids resolve nothing), and under
`approvals.gateway_approver: requester` (default) a known approver must
match a known requester. Adapters must call `can_resolve_gateway_approval`
**before** consuming a click (popping state, editing the message) and pass
`approver` + `request_id` to resolve; the runner forwards `request_id` to
`send_exec_approval` in `metadata["approval_request_id"]`. Pass no
`approver` only when the platform cannot map the clicker to the same id
space as `SessionSource.user_id` (QQ today), or has no per-user principal
at all (the API server's single bearer key, the single-user TUI) —
`tests/gateway/test_approval_binding_adapters.py` fails for any other
caller that leaves it out. Default `approvals.mode` is `smart`;
cron/headless keep their deny defaults.

### The gateway has TWO message guards — both must bypass approval/control commands
When an agent is running, messages pass through two sequential guards:
(1) **base adapter** (`gateway/platforms/base.py`) queues messages in
`_pending_messages` when `session_key in self._active_sessions`, and
(2) **gateway runner** (`gateway/runner.py`) intercepts `/stop`, `/new`,
`/queue`, `/status`, `/approve`, `/deny` before they reach
`running_agent.interrupt()`. Any new command that must reach the runner
while the agent is blocked (e.g. approval prompts) MUST bypass BOTH
guards and be dispatched inline, not via `_process_message_background()`
(which races session lifecycle).

### Squash merges from stale branches silently revert recent fixes
Before squash-merging a PR, ensure the branch is up to date with `main`
(`git fetch origin main && git reset --hard origin/main` in the worktree,
then re-apply the PR's commits). A stale branch's version of an unrelated
file will silently overwrite recent fixes on main when squashed. Verify
with `git diff HEAD~1..HEAD` after merging — unexpected deletions are a
red flag.

### Don't wire in dead code without E2E validation
Unused code that was never shipped was dead for a reason. Before wiring an
unused module into a live code path, E2E test the real resolution chain
with actual imports (not mocks) against a temp `JANUS_HOME`.

### Tests must not write to `~/.janus/`
The `_isolate_janus_home` autouse fixture in `tests/conftest.py` redirects `JANUS_HOME` to a temp dir. Never hardcode `~/.janus/` paths in tests.

**Profile tests**: When testing profile features, also mock `Path.home()` so that
`_get_profiles_root()` and `_get_default_janus_home()` resolve within the temp dir.
Use the pattern from `tests/janus_cli/test_profiles.py`:
```python
@pytest.fixture
def profile_env(tmp_path, monkeypatch):
    home = tmp_path / ".janus"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("JANUS_HOME", str(home))
    return home
```

---

## Testing

**ALWAYS use `scripts/run_tests.sh`** — do not call `pytest` directly. The script enforces
hermetic environment parity with CI (unset credential vars, TZ=UTC, LANG=C.UTF-8,
per-file subprocess isolation). Direct `pytest` on a 16+ core developer machine with API keys 
set diverges from CI in ways that have caused multiple "works locally, fails in CI" incidents (and the reverse).

```bash
scripts/run_tests.sh                                  # full suite, CI-parity
scripts/run_tests.sh tests/gateway/                   # one directory
scripts/run_tests.sh tests/agent/test_foo.py          # one test file
scripts/run_tests.sh -- -v --tb=long                  # pass-through pytest flags
scripts/run_tests.sh tests/foo.py -- -k "test_x"      # filter tests in a file
```

### Per-file isolation

Every test file runs in a freshly-spawned Python subprocess via `scripts/run_tests_parallel.py`. This means module-level dicts/sets and ContextVars from one file cannot leak into the next.

Implementation notes:

- Per-file spawn overhead is small enough that parallelizing by file is efficient.
- `--file-timeout` (default 600s) caps each file. Hangs are killed and surfaced as a failure report.

### Why the wrapper (and why the old "just call pytest" doesn't work)

Five real sources of local-vs-CI drift the script closes:

| | Without wrapper | With wrapper |
|---|---|---|
| Provider API keys | Whatever is in your env | All `*_API_KEY`/`*_TOKEN`/etc. unset |
| HOME / `~/.janus/` | Your real config+auth.json | Temp dir per test |
| Timezone | Local TZ (PDT etc.) | UTC |
| Locale | Whatever is set | C.UTF-8 |
| Isolation | Shared Python process / xdist | Subprocess per test file |

`tests/conftest.py` also enforces points 1-4 as an autouse fixture so ANY pytest
invocation (including IDE integrations) gets hermetic behavior — but the wrapper
is belt-and-suspenders.

### Running without the wrapper (only if you must)

If you can't use the wrapper (e.g. inside an IDE that shells pytest directly to run a single test),
at minimum activate the venv. 

```bash
source .venv/bin/activate   # or: source venv/bin/activate
python -m pytest tests/agent/test_foo.py::test_x -q
```

Always run the full suite before pushing changes.

### Don't write change-detector tests

A test is a **change-detector** if it fails whenever data that is **expected
to change** gets updated — model catalogs, config version numbers,
enumeration counts, hardcoded lists of provider models. These tests add no
behavioral coverage; they just guarantee that routine source updates break
CI and cost engineering time to "fix."

**Do not write:**

```python
# catalog snapshot — breaks every model release
assert "gemini-2.5-pro" in _PROVIDER_MODELS["gemini"]
assert "MiniMax-M2.7" in models

# config version literal — breaks every schema bump
assert DEFAULT_CONFIG["_config_version"] == 21

# enumeration count — breaks every time a skill/provider is added
assert len(_PROVIDER_MODELS["huggingface"]) == 8
```

**Do write:**

```python
# behavior: does the catalog plumbing work at all?
assert "gemini" in _PROVIDER_MODELS
assert len(_PROVIDER_MODELS["gemini"]) >= 1

# behavior: does migration bump the user's version to current latest?
assert raw["_config_version"] == DEFAULT_CONFIG["_config_version"]

# invariant: no plan-only model leaks into the legacy list
assert not (set(moonshot_models) & coding_plan_only_models)

# invariant: every model in the catalog has a context-length entry
for m in _PROVIDER_MODELS["huggingface"]:
    assert m.lower() in DEFAULT_CONTEXT_LENGTHS_LOWER
```

The rule: if the test reads like a snapshot of current data, delete it. If
it reads like a contract about how two pieces of data must relate, keep it.
When a PR adds a new provider/model and you want a test, make the test
assert the relationship (e.g. "catalog entries all have context lengths"),
not the specific names.

Reviewers should reject new change-detector tests; authors should convert
them into invariants before re-requesting review.
