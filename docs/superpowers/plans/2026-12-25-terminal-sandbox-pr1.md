# Terminal Sandbox, PR 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With `terminal.sandbox.mode: enforce`, every foreground and background terminal command (and so every file-tool call) of an unattended run on macOS runs inside an OS sandbox, and anything not covered yet is refused.

**Architecture:** `fence.py` turns settings into an immutable policy. `fence_macos.py` turns a policy and an argument list into a `sandbox-exec` argument list. The policy travels the way the headless backend does (context variable, or environment for separate processes); the local environment and the process registry ask for it and wrap their argument list. Environments are cached per policy, so fenced and unfenced runs never share a shell.

**Tech Stack:** Python 3.11+, macOS `sandbox-exec`, pytest through `scripts/run_tests.sh`. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-25-terminal-sandbox-design.md`. This plan is item 1 of its Delivery section only. Not here: `execute_code`, cron scripts, inline skill shell and per-job entries (PR 2), report mode and doctor (PR 3), Linux (PR 4).

## Global Constraints

- `mode` defaults to `"off"`. With it off, every argument list and environment key is exactly what it is today.
- `mode: enforce` never runs a command bare. Any doubt (bad setting, unknown mode, unsupported system, tool missing, unreadable policy) refuses the command with the reason.
- `mode: report` and a non-empty `jobs` are refused in this PR with "not available in this version", not ignored.
- Approvals do not change: never add the fence to a "backend already isolates" check in `tools/approval.py`.
- Paths go into the profile only as `-D` parameters, after `os.path.realpath`. Never format a path into profile text.
- Use `get_janus_home()` and `get_default_janus_root()`; never write `~/.janus` in code.
- Settings are declared in `DEFAULT_CONFIG` (`janus_cli/config.py`) and in `load_cli_config` (`cli.py`).
- Tests run with `scripts/run_tests.sh <file>`. Tests that start `sandbox-exec` carry `needs_macos_fence` (skip when `sys.platform != "darwin"` or the tool is missing) and touch only `tmp_path`. CI runs on Linux, so run them locally and say so in the PR.
- Commits end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

1. A setting with a typo (`mode: enforced`, `write_roots: ~/Work` as a string): refused with the setting's name, never treated as off. Task 1.
2. A write folder that does not exist yet, or is a symlink: the symlink's target is used; a missing folder is allowed under its resolved path. Task 1.
3. Folder names with spaces, quotes or brackets: the rule still matches. Task 2.
4. Long-lived chat that ran before a fenced cron job in the same gateway: its shell, `cd` state and files are untouched. Task 3.
5. Large tool results saved under the temp folder must still be readable after the shell is cleaned up. Task 4.

---

### Task 1: Policy from settings

**Files:**
- Create: `tools/environments/fence.py`
- Modify: `janus_cli/config.py` (`DEFAULT_CONFIG["terminal"]`, after `headless_backend`), `cli.py` (`load_cli_config` defaults, `"terminal"`)
- Test: `tests/tools/test_fence_policy.py`

**Interfaces:**
- Produces:
  - `class FenceError(RuntimeError)`
  - `@dataclass(frozen=True) class FencePolicy` with tuples of resolved paths `write_roots`, `git_dirs`, `read_deny`, `janus_homes`, and `apple_events: tuple[str, ...]`; methods `to_json() -> str`, `classmethod from_json(raw: str) -> FencePolicy` (raises `FenceError`), property `key -> str` (first 12 hex digits of SHA-256 of `to_json()`), `with_folders(folders: Iterable[str], git_dirs: Iterable[str] = ()) -> FencePolicy`
  - `policy_from_config(config: Mapping[str, Any] | None, *, unattended: bool, start_dir: str | None = None) -> FencePolicy | None`
  - `JANUS_WRITABLE = ("cron/state", "cache", "audio_cache", "image_cache")`
  - `JANUS_READABLE = JANUS_WRITABLE + ("janus-agent", "venv", "scripts", "skills", "plugins", "cron/output", "cron/jobs.json", "home")`

Default in both loaders: `"sandbox": {"mode": "off", "scope": "unattended", "write_roots": [], "read_deny": [], "apple_events": [], "jobs": {}}`.

- [ ] **Step 1: Write the failing tests**

```python
def cfg(**s): return {"terminal": {"sandbox": s}}

@pytest.mark.parametrize("config", [None, {}, cfg(), cfg(mode="off"), cfg(mode=False), cfg(mode="off", write_roots="junk")])
def test_off_gives_no_policy(config):
    assert policy_from_config(config, unattended=True) is None      # YAML reads a bare off as False

def test_unattended_scope_leaves_people_alone():
    assert policy_from_config(cfg(mode="enforce"), unattended=False) is None
    assert policy_from_config(cfg(mode="enforce", scope="all"), unattended=False) is not None

@pytest.mark.parametrize("bad, name", [
    ({"mode": "enforced"}, "mode"), ({"mode": True}, "mode"), ({"mode": "report"}, "not available"),
    ({"mode": "enforce", "scope": "cron"}, "scope"), ({"mode": "enforce", "jobs": {"a": {}}}, "not available"),
    ({"mode": "enforce", "write_roots": "~/Work"}, "write_roots"),
    ({"mode": "enforce", "write_roots": ["relative/dir"]}, "write_roots"),
    ({"mode": "enforce", "apple_events": ["com.apple.x\") (allow default"]}, "apple_events"),
])
def test_doubtful_settings_are_refused(bad, name):
    with pytest.raises(FenceError, match=name):
        policy_from_config(cfg(**bad), unattended=True)

# write_roots entries "/", the home folder, a parent of the Janus home, the Janus home, and
# <janus_home>/scripts each raise FenceError naming write_roots.
def test_dangerous_write_roots_are_refused(entry): ...

def test_symlinked_and_missing_roots(tmp_path):
    # link -> real, plus a folder that does not exist: policy.write_roots holds realpath(real) and realpath(missing)
def test_start_folder_only_for_people(tmp_path):
    # scope all, unattended False: start_dir is in write_roots; unattended True: it is not
def test_wide_start_folder_is_left_out():
    # start_dir "/" or home or a parent of the Janus home: no error, not in write_roots
def test_profile_closes_both_homes(monkeypatch, tmp_path):
    # JANUS_HOME=<root>/profiles/p: janus_homes contains the profile home and the root
def test_json_round_trip_and_key():
    # from_json(to_json()) == policy, same key; adding a root changes the key; from_json("{") raises FenceError
def test_sandbox_declared_identically_in_both_loaders():
    # DEFAULT_CONFIG["terminal"]["sandbox"] equals the literal in cli.py's load_cli_config defaults, read with ast
```

Write the commented tests out in full; the comments are their assertions.

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_policy.py`. Expected: FAIL, no module `tools.environments.fence`.
- [ ] **Step 3: Implement** the module and the two defaults. Import-light like `headless.py`: the caller passes the config. `apple_events` entries must match `^[A-Za-z0-9.-]+$`.
- [ ] **Step 4: Run** the same file and `tests/tools/test_headless_backend.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(terminal): sandbox settings and policy (off by default)`

### Task 2: macOS profile

**Files:**
- Create: `tools/environments/fence_macos.py`
- Modify: `tools/environments/fence.py`
- Test: `tests/tools/test_fence_macos.py`

**Interfaces:**
- Consumes: `FencePolicy`, `FenceError`, `JANUS_WRITABLE`, `JANUS_READABLE`
- Produces:
  - `fence_macos.build(policy: FencePolicy, private_dir: str) -> tuple[str, dict[str, str]]` (profile text, parameters)
  - `fence.fenced_argv(argv: list[str], policy: FencePolicy, private_dir: str) -> list[str]`; raises `FenceError` when the system is not macOS, `/usr/bin/sandbox-exec` is missing, or a trial run of `/usr/bin/true` under the profile fails (result cached per `policy.key`)

The last matching rule wins, so the order is fixed. These rules were tried on macOS 15 on 2026-12-25 and each blocked or allowed what it should:

```scheme
(version 1)
(allow default)
(deny file-write*)
(allow file-write* (subpath "/dev") (subpath (param "PRIVATE")) (subpath (param "TMP_0")) (subpath (param "ROOT_0")))
(deny file-write* (subpath (string-append (param "GIT_0") "/hooks")) (literal (string-append (param "GIT_0") "/config")))
; Janus's own files of other runs
(deny file-write* file-read-data (regex #"/(janus-snap-|janus-cwd-|janus-fence-|janus_sandbox_|janus_rpc_)[^/]*(/|$)"))
(allow file-write* file-read-data (subpath (param "PRIVATE")))
; Janus home, once per home
(deny file-write* (subpath (param "HOME_0")))
(allow file-write* (subpath (string-append (param "HOME_0") "/cron/state")))          ; each JANUS_WRITABLE
(deny file-read-data file-read-xattr (subpath (param "HOME_0")))
(allow file-read-data file-read-xattr (literal (param "HOME_0")) (subpath (string-append (param "HOME_0") "/scripts")))  ; each JANUS_READABLE
(deny file-read-data (require-all (subpath (param "HOME_0")) (regex #"/(\.env[^/]*|bws_cache\.json)$")))
(deny file-read-data file-read-xattr (subpath (param "DENY_0")))                       ; each read_deny
; nobody else acts for the command
(deny appleevent-send)
(allow appleevent-send (appleevent-destination "com.apple.reminders"))                 ; each apple_events
(deny lsopen)                                                                          ; opening apps, files, links
(deny user-preference-write)
(deny network-outbound (remote unix-socket))
(allow network-outbound
  (remote unix-socket (path-literal "/private/var/run/mDNSResponder"))
  (remote unix-socket (path-regex #"^/private/tmp/com\.apple\.launchd\.[^/]+/Listeners$"))
  (remote unix-socket (subpath (param "PRIVATE"))))
(allow process-exec* (literal "/bin/ps") (literal "/usr/bin/top") (with no-sandbox))
```

- `TMP_n`: resolved `/tmp`, `tempfile.gettempdir()`, and `getconf DARWIN_USER_TEMP_DIR` and `DARWIN_USER_CACHE_DIR`, without duplicates.
- When a profile home lies inside the root home, emit all home denies before all home allows, so the root's deny does not close the profile's readable folders.
- An own folder inside the Janus home (kanban workspace, worktree) is in `write_roots` through `with_folders`. Emit its write and read allow after the home rules. `write_roots` from settings can never be there (Task 1).
- `launchd` needs no rule: it refuses every process that runs inside a profile, even an open one. A test pins that. Blocking the app lookup service instead of `lsopen` made `osascript` hang.
- `user-preference-write` matters: without it `defaults write` changed a preference file outside every allowed folder.

- [ ] **Step 1: Write the failing tests**

Pure tests (run everywhere): no path appears in the profile text; `HOME_*` denies come before the own-folder allows; the profile for two homes puts denies first; `fenced_argv` on `sys.platform="linux"` raises `FenceError`; a missing tool raises `FenceError`; a failing trial run raises `FenceError` with its message; the returned list ends with the original `argv`.

Real tests, `needs_macos_fence`. A fixture builds under `tmp_path`: a fake Janus home with `.env`, `config.yaml.bak`, `profile-backup.X/.env`, `janus-agent/.env`, `scripts/s.py`, `cron/state/`; a write root named `we "ird (dir)`; an `outside` folder with a file; a private folder. `sh(cmd)` runs `fenced_argv(["/bin/bash", "-c", cmd], ...)` with a 20 s limit. Because `tmp_path` lies in the temp folder, the fixture patches `fence_macos.temp_dirs` to `[]`.

| Test | Asserts |
|---|---|
| `test_writes_inside_and_devices` | write in the root, the private folder, `cron/state`, `/dev/null`: exit 0 |
| `test_cannot_change_outside` (parametrized) | create, append, delete, move in, move out, hard link in, write through a symlink, a Python child, a background child: the outside folder's names and contents are unchanged |
| `test_cannot_read_janus_secrets` (parametrized) | `cat`, `cp`, `cp -c`, a symlink, a hard link on each secret file: the marker text never appears in output or in the root |
| `test_reads_what_jobs_need` | runs `scripts/s.py`; `cd janus-agent && pwd -P` works |
| `test_other_runs_files_are_closed` | another run's `janus-snap-x.sh`: neither readable nor writable |
| `test_outside_socket_is_closed` | connect to a listening socket in `outside` fails, in the private folder works |
| `test_preferences_are_closed` | `defaults write` to a random domain: the domain does not exist afterwards; clean up in `finally` |
| `test_launchctl_and_open_are_closed` | `launchctl list` and `open -g <a .txt file>` exit non-zero |
| `test_everyday_tools_work` | `git init`, `sqlite3` create table, `mktemp`, `ps -p 1`, `/bin/bash -lc true` exit 0 |
| `test_nested_fence_fails_closed` | `sandbox-exec` inside the fence exits non-zero and does not run its command |

For each deny rule, remove it by hand once and see its test fail; note this in the PR.

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_macos.py`. Expected: FAIL, no module `fence_macos`.
- [ ] **Step 3: Implement** both functions; `fence_macos.temp_dirs() -> list[str]` is separate so tests can patch it.
- [ ] **Step 4: Run** the file on macOS. Expected: PASS, no skips.
- [ ] **Step 5: Commit** `feat(terminal): macOS sandbox profile for local commands`

### Task 3: Carry the policy and separate the shells

**Files:**
- Modify: `gateway/session_context.py` (`_VAR_MAP`), `tools/environments/fence.py`, `tools/terminal_tool.py` (`_resolve_container_task_id`, `_task_env_overrides` lookups, `get_active_env`, `cleanup_vm`), `tools/file_tools.py` (`_get_live_tracking_cwd`, `_get_container_mirror_prefix_for_task`, `_get_file_ops`), `tools/code_execution_tool.py` (override lookup), `tools/delegate_tool.py` (`_run_single_child`)
- Test: `tests/tools/test_fence_carry.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - session variable `JANUS_TERMINAL_SANDBOX`: a policy's JSON, or empty
  - `fence.active_policy(task_id: str | None = None) -> FencePolicy | None`: `None` unless the effective backend is `local`; else the carried policy; else, when `scope` is `all`, `policy_from_config(load_config(), unattended=False, start_dir=<TERMINAL_CWD or process cwd, frozen at first use>)`. Adds the folders registered for `task_id`. Raises `FenceError` for an unreadable value or a refused setting
  - task override key `fence_folders: {"folders": [...], "git_dirs": [...]}`
  - `terminal_tool.env_key(task_id) -> str`: `_resolve_container_task_id(task_id)`, plus `"@" + policy.key` when a policy is active

`env_key` replaces `_resolve_container_task_id` wherever the result indexes `_active_environments`, `_last_activity`, `_creation_locks` or `_file_ops_cache`. `_task_env_overrides` keeps using the plain id. The fallback `or _active_environments.get(task_id)` applies only when no policy is active; otherwise a fenced call for `"default"` would get the unfenced shell. `cleanup_vm(task_id)` also removes the keys that start with `task_id + "@"`.

`_run_single_child` registers `{"cwd": ..., "fence_folders": {"folders": [worktree.path], "git_dirs": [<git rev-parse --git-common-dir, absolute>]}}`. `git_dirs` are writable except `hooks` and `config` (Task 2). This is narrower than the spec, which opens the whole `.git`: a hook written there would later run as the owner.

- [ ] **Step 1: Write the failing tests**
  - `test_fenced_and_plain_runs_get_different_shells`: a plain `terminal_tool("cd <dir>")`, then a call under a carried policy, then a plain `pwd`: the last prints `<dir>`; the two environment objects differ.
  - `test_same_policy_shares_a_shell`, `test_different_policies_do_not`.
  - `test_file_tools_use_the_fenced_shell`: with the policy carried, `_get_file_ops("default")` is built on the environment under the `@` key even when a plain `"default"` environment exists.
  - `test_empty_value_means_no_policy_under_unattended_scope`; `test_broken_value_raises`.
  - `test_non_local_backend_has_no_policy`: `JANUS_TERMINAL_BACKEND=docker` with a carried policy gives `None`.
  - `test_child_thread_inherits`: through `contextvars.copy_context().run`.
  - `test_cleanup_vm_removes_fenced_keys`.
  - `test_worktree_child_may_write_its_checkout`: `active_policy(child_id)` has the worktree in `write_roots` and the common `.git` in `git_dirs`; `active_policy(None)` has neither.
  - `test_keys_unchanged_when_off`: `env_key(None) == "default"`.

  Tests that only look at keys and policies replace `_create_environment` with a stub, so they run on Linux.
- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_carry.py`. Expected: FAIL on the missing names.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it with `tests/tools/test_terminal_task_cwd.py`, `tests/tools/test_headless_terminal_guard.py`, and every `tests/tools/test_file*` and `test_delegat*` file. Expected: PASS.
- [ ] **Step 5: Commit** `feat(terminal): keep fenced and unfenced shells apart`

### Task 4: Fence foreground commands

**Files:**
- Modify: `tools/environments/base.py` (`__init__`), `tools/environments/local.py` (`LocalEnvironment`), `tools/terminal_tool.py` (`_create_environment`, `terminal_tool`)
- Test: `tests/tools/test_fence_foreground.py`

**Interfaces:**
- Consumes: `active_policy`, `fenced_argv`, `FenceError`, `env_key`
- Produces:
  - `LocalEnvironment(cwd, timeout, env, fence: FencePolicy | None = None)` with attributes `fence` and `fence_dir: str | None`
  - `BaseEnvironment._session_files_dir() -> str`: returns `get_temp_dir()`; used for the snapshot and cwd files
  - `fence.blocked_hint(policy, output: str, returncode: int) -> str | None`

With a policy, `LocalEnvironment` makes `fence_dir` with `tempfile.mkdtemp(prefix="janus-fence-", dir="/tmp")` (short, because of the 104-byte socket path limit), returns it from `_session_files_dir()`, sets the command's `TMPDIR` to `<fence_dir>/tmp`, and passes its `args` through `fenced_argv` in `_run_bash`. `cleanup()` removes only `fence_dir`. `get_temp_dir()` stays as it is, because large tool results are stored under it and must outlive the shell.

`terminal_tool` calls `active_policy(task_id)` before it creates or reuses an environment. A `FenceError` returns at once `{"output": "", "exit_code": -1, "status": "blocked", "error": "Command not run: the terminal sandbox could not be applied: <reason>. Only the owner can change terminal.sandbox."}`, without the three retries. The same error raised later, inside `env.execute`, is handled the same way. `init_session` must re-raise `FenceError` instead of falling back to a login shell.

`blocked_hint` returns text only when `returncode != 0` and `output` contains `Operation not permitted`: `"The terminal sandbox is on and may be the cause. Writable folders: <write_roots>. Only the owner can change this (terminal.sandbox in config.yaml)."` It goes into the result's `hint`, joined to an existing hint.

- [ ] **Step 1: Write the failing tests**
  - Everywhere: `test_args_unchanged_when_off` (capture `Popen` args: `[bash, "-c", ...]`, no `sandbox-exec`, `TMPDIR` unchanged); `test_refused_when_fence_cannot_start` (patched `fenced_argv` raises: status `blocked`, `Popen` never called, no sleep); `test_bad_setting_refuses_command`; `test_hint_only_for_permission_errors`; `test_approval_result_is_the_same_with_fence` (a dangerous command gives the same `_check_all_guards` result with and without a carried policy).
  - `needs_macos_fence`, through `terminal_tool` and `write_file_tool`: a write outside fails and the result has the hint; a write in the root works; `export A=1` then `echo $A` prints 1, so the snapshot works; `read_file_tool` on the fake `.env` does not return its text; `fence_dir` is gone after `cleanup_vm`; a result stored by `tool_result_storage` is still there.
- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_foreground.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it with every `tests/tools/test_local_*` and `test_terminal_*` file. Expected: PASS.
- [ ] **Step 5: Commit** `feat(terminal): run foreground commands inside the sandbox`

### Task 5: Fence background commands

**Files:**
- Modify: `tools/process_registry.py` (`spawn_local`), `tools/terminal_tool.py` (its call)
- Test: `tests/tools/test_fence_background.py`

**Interfaces:**
- Consumes: `env.fence`, `env.fence_dir`, `fenced_argv`
- Produces: `spawn_local(..., fence: FencePolicy | None = None, fence_dir: str | None = None)`

Both starts, `PtyProcess.spawn([user_shell, "-lic", ...])` and `subprocess.Popen(...)`, pass their list through `fenced_argv`. `FenceError` must leave the pseudo-terminal branch: today `except Exception` there falls back to pipe mode. `TMPDIR` is set as in Task 4. `cleanup()` of an environment whose background process still runs must keep `fence_dir`; it is removed by the next cleanup after the process ends.

- [ ] **Step 1: Write the failing tests**
  - Everywhere: `test_background_args_unchanged_when_off`; `test_background_refused_when_fence_cannot_start` for `use_pty` true and false (nothing started, status `blocked`).
  - `needs_macos_fence`: a background command, with and without a pseudo-terminal, that writes inside and outside leaves only the inside file; `process(action="kill")` ends the command and its child.
- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_background.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it with `tests/tools/test_process_registry.py` and `test_terminal_tool_pty_fallback.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(terminal): run background commands inside the sandbox`

### Task 6: Turn it on for unattended runs, refuse what is not covered

**Files:**
- Modify: `cron/scheduler.py` (`run_job`), `janus_cli/main.py` (`_apply_headless_terminal_backend`), `janus_cli/kanban_db.py` (worker environment), `tools/code_execution_tool.py` (`execute_code`), `agent/skill_preprocessing.py` (`run_inline_shell`), `tools/environments/fence.py`
- Test: `tests/tools/test_fence_unattended.py`

**Interfaces:**
- Consumes: `policy_from_config`, `active_policy`
- Produces:
  - `fence.unattended_value(config, backend: str | None, own_folders=(), git_dirs=()) -> str`: the policy's JSON, or `""` when off or when `backend or TERMINAL_ENV` is not `local`; raises `FenceError`
  - `fence.refusal(what: str) -> str | None`: with an active policy, or a `FenceError`, a message that `what` does not run under `terminal.sandbox` in this version; else `None`

- `run_job` works out the backend and the value once, before the `no_agent` branch. `FenceError` returns `(False, "", "", "<reason>")`: the job fails and says why. If the value is not empty and the job has a `script`, it fails the same way, for `no_agent` and for pre-run scripts, without running the script. The value goes into the context variable where the backend is set, and is cleared where that is cleared.
- For a job with another profile, the value comes from both configurations. If either says `enforce`, the job is fenced. Write folders and apps are those allowed by every configuration that says `enforce`; `read_deny` lists are joined.
- `main.py`: on `FenceError` print the reason to stderr and exit with 2. Its present `except Exception: pass` must not swallow it.
- `kanban_db.py`: sets `env["JANUS_TERMINAL_SANDBOX"]`; the workspace is an own folder only for `workspace_kind` `scratch` or `worktree` (with its common `.git`), not for `dir`, whose path the agent can choose. On `FenceError` the worker is not started and the task gets the reason, through the path other start failures use.

- [ ] **Step 1: Write the failing tests**
  - `test_cron_agent_sees_policy_and_it_is_cleared` (stub agent records `active_policy()`; afterwards `None`).
  - `test_bad_setting_fails_the_job_before_any_script_or_model`.
  - `test_job_with_script_is_refused_under_enforce`, for `no_agent` true and false: `_run_job_script` is not called and the error names the sandbox.
  - `test_cron_unchanged_when_off`.
  - `test_docker_backend_needs_no_fence`.
  - `test_stricter_profile_wins`: scheduler off and profile enforce, and the reverse: fenced both times; with both on, only the common write folder is left.
  - `test_headless_oneshot_exits_on_bad_setting`; `test_interactive_cli_is_untouched`.
  - `test_kanban_scratch_workspace_is_writable`, `test_kanban_dir_workspace_is_not`.
  - `test_execute_code_and_inline_shell_are_refused`: no process starts; with the setting off both run as before.
- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_unattended.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it with `tests/tools/test_headless_backend.py`, `tests/cron/`, and the kanban and `execute_code` test files. Expected: PASS.
- [ ] **Step 5: Commit** `feat(terminal): apply the sandbox to unattended runs`

### Task 7: Documentation and the full suite

**Files:**
- Modify: `website/docs/reference/settings.md`, `website/docs/user-guide/security.md` (new section before "Container Isolation", and a row in "Terminal Backend Security Comparison"), `SECURITY.md` (2.2)

The documentation says: what is fenced and what is not (network, `ssh` servers, SSH keys, MCP, plugins, the browser tool); that this version is macOS only and refuses `execute_code`, jobs with scripts and inline skill shell; how to allow a folder and an app; that Chromium and Codex cannot run from the terminal inside it. `SECURITY.md` names it as a boundary for shell and file operations only.

- [ ] **Step 1: Write the documentation.**
- [ ] **Step 2: Run** `scripts/run_tests.sh`, `ruff check .` and `ty check`. Expected: no new failure against `origin/main`.
- [ ] **Step 3: Try it for real** with a temporary `JANUS_HOME`: `mode: enforce`, one write root, then `terminal_tool` and the file tools called from Python with a carried policy (no model call). Expected: work inside the root succeeds, `cat $JANUS_HOME/.env` and a write to the home folder fail.
- [ ] **Step 4: Commit** `docs: terminal sandbox`
