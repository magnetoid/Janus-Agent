# Terminal Sandbox, PR 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Under `terminal.sandbox.mode: enforce`, `execute_code`, cron scripts and inline skill shell run inside the sandbox instead of being refused, and the owner can give one cron job its own settings.

**Architecture:** One context manager in `fence.py` wraps an argument list and environment for a single process; the three remaining places and `run_as_current` use it. A cron job's identity (id and fingerprint) goes into the existing policy decision, where its entry under `terminal.sandbox.jobs` is combined with the general settings. A test parses the repository and fails on a process start that is neither wrapped nor listed with a reason.

**Tech Stack:** Python 3.11+, macOS `sandbox-exec`, pytest through `scripts/run_tests.sh`. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-25-terminal-sandbox-design.md`, item 2 of Delivery. Not here: report mode, doctor and posture lines (PR 3), Linux (PR 4), any change to the live install.

## Global Constraints

- With `mode: "off"` and no `jobs`, every argument list and environment is exactly what it is today.
- Nothing runs bare under `enforce`. Any doubt raises `FenceError`, and the caller reports it as a failure, never as success.
- Approvals do not change: `check_execute_code_guard` still runs, with the same result.
- An entry in `jobs` can never open what the general settings may not: `/`, the home folder or the Janus home.
- `mode: report` stays refused, in `jobs` too.
- Never write `~/.janus` in code. Paths reach the profile only as `-D` parameters.
- Functions stay under 200 lines (`scripts/check_function_length.py`); no new entry in `scripts/long_functions.txt`.
- Tests that start `sandbox-exec` live in `tests/tools/test_fence_*.py` (the `tests-macos-sandbox` job runs exactly those) and skip elsewhere. Every other test must pass on Linux: stub `fence.fenced_argv`.
- Commits end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Decisions the spec leaves open

1. **A lapsed entry never loosens.** The spec says a changed job falls back to the general settings. If the general mode is `off` and the entry says `enforce`, that would let an agent leave the sandbox by editing its own prompt. So `mode: enforce` in an entry always counts; `mode: "off"`, `write_roots` and `apple_events` count only while the fingerprint matches.
2. **The fingerprint covers contents, not only names:** all files of the listed skills, and files in the scripts folder that the script names, directly or through another. An agent can change both without touching the job. Cost: improving such a skill lapses the entry, and the owner approves again.
3. **An exempted job carries the word `off`,** not an empty value. Empty means "nobody decided", and `scope: all` would then fence the job from the settings.
4. **Skills an exempted job opens on its own while running are not covered.** `mode: "off"` means the owner trusts that job fully; the documentation says so.

## Review Focus

1. A script that starts a helper which stays alive after the script ends or times out: the helper stays inside the sandbox, and the run ends when it does today. Task 3.
2. A script that failed because of the sandbox: the error says so, and the script library does not mark the script as broken. Task 3.
3. `execute_code` in project mode, with a virtual environment inside a folder the agent may write: the version probe of that Python runs inside the sandbox too. Task 2.
4. Docker as terminal backend with the sandbox on: subagent worktrees still work, now with `git` fenced on this machine. Task 1.
5. A job pinned to another profile: its script and skills are fingerprinted in that profile, the same way when the entry is written and when the job runs. Task 4.

---

### Task 1: One wrapper, and the skill shell

**Files:**
- Modify: `tools/environments/fence.py`, `agent/skill_preprocessing.py:63-100`, `tools/delegate_tool.py:2556-2560`, `tools/checkpoint_manager.py:299-305`
- Create: `tests/tools/fence_box.py` (moved from `tests/tools/test_fence_macos.py`)
- Test: `tests/tools/test_fence_scripts.py` (new, macOS), `tests/tools/test_fence_unattended.py`, `tests/tools/test_fence_carry.py`

**Interfaces:**
- Produces, in `fence.py`:
  - `host_policy(task_id: str | None = None) -> FencePolicy | None`: `_policy_here`, renamed; what runs on this machine whatever the terminal backend is.
  - `@contextmanager wrapped(argv: list[str], env: Mapping[str, str], policy: FencePolicy) -> Iterator[tuple[list[str], dict[str, str], str]]`: yields fenced argv, `env` plus `TMPDIR=<private>/tmp`, and the private folder; removes the folder on exit, also after an error.
  - `run_as_current(argv, *, policy=None, env=None, **kwargs)`: asks `host_policy()`, uses `wrapped`; under a policy a missing `env` still means `_make_run_env({})`. Without a policy it passes `env` through unchanged.
- `refusal()` stays until Task 3 removes its last caller.

- [ ] **Step 1: Write the failing tests**

```python
def test_skill_shell_runs_inside(policy_on, tmp_path):                         # macOS
    assert run_inline_shell("echo hi", tmp_path, 5) == "hi"
    assert "not permitted" in run_inline_shell(f"touch {policy_on.outside}/new", tmp_path, 5)
    assert not Path(policy_on.outside, "new").exists()

def test_skill_shell_sees_no_keys(policy_on, monkeypatch, tmp_path):           # macOS
    monkeypatch.setenv("OPENAI_API_KEY", "k-123")
    assert "k-123" not in run_inline_shell("env", tmp_path, 5)

def test_skill_shell_refused_when_the_fence_cannot_start(policy_on, monkeypatch):
    # fenced_argv raises FenceError("no"); subprocess.run -> pytest.fail
    assert run_inline_shell("echo hi", None, 5) == "[inline-shell error: no]"

def test_own_git_is_fenced_with_docker_too(configure, monkeypatch):
    # TERMINAL_ENV=docker, carried policy; fenced_argv recorded
    run_as_current(["git", "status"]); assert recorded == [["git", "status"]]

def test_wrapped_removes_its_folder(monkeypatch):                              # also when the body raises
```

`policy_on` carries the policy of the `box` fixture in `test_fence_macos.py` and yields that box. Move `Box`, `box` and `needs_macos_fence` to `tests/tools/fence_box.py` so Tasks 1 to 3 share them. `outside` is a temporary folder the policy does not open; no test touches the real home folder.

In `test_fence_carry.py` run the existing worktree test with `TERMINAL_ENV` `local` and `docker`: in both, `create` gets the policy and the checkout becomes the child's own folder.

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_scripts.py tests/tools/test_fence_carry.py tests/tools/test_fence_unattended.py`. Expected: the new tests fail (snippets are refused; `git` with Docker is not fenced).
- [ ] **Step 3: Implement.** `run_inline_shell` calls `run_as_current` with today's arguments and turns `FenceError` into its error marker. `delegate_tool` asks `host_policy`, because `git worktree add` now runs fenced with Docker too and needs the checkout as an own folder. `checkpoint_manager` replaces `refusal("git")` with a check that `host_policy()` is not `None` or raises.
- [ ] **Step 4: Run the same command.** Expected: all pass. Delete the old "skill shell is refused" tests.
- [ ] **Step 5: Commit** `feat(sandbox): skill shell and Janus's own git run inside the fence`

### Task 2: `execute_code`

**Files:**
- Modify: `tools/code_execution_tool.py` (`execute_code`, `_is_usable_python`)
- Test: `tests/tools/test_fence_execute_code.py` (new, macOS), `tests/tools/test_fence_unattended.py`

**Interfaces:**
- Consumes: `host_policy(task_id)`, `make_private_dir()`, `fenced_argv()`, `run_as_current()`, `blocked_hint(policy, output, returncode)`.
- Produces: `_staging(policy: FencePolicy | None) -> tuple[str, str | None]`: the staging folder and the socket path. Without a policy the two paths of today; with one, `<private>` and `<private>/rpc.sock`.

- [ ] **Step 1: Write the failing tests**

```python
def test_tools_answer_through_the_private_socket(policy_on):     # macOS; patch _rpc_server_loop's dispatcher to answer "pong"
    assert "pong" in result("from janus_tools import read_file; print(read_file('x'))")["output"]

def test_code_cannot_write_outside(policy_on):                   # macOS; status "error", hint in the output, file absent
def test_code_cannot_read_janus_secrets(policy_on, janus_home):  # macOS; .env unreadable, scripts/ readable
def test_child_processes_are_inside(policy_on):                  # macOS; subprocess.run(["touch", outside]) fails
def test_timeout_ends_the_code_and_removes_the_folder(policy_on): # macOS; timeout 1
def test_project_python_probe_is_fenced(policy_on, monkeypatch): # recorded argv holds the version check
def test_refused_when_the_fence_cannot_start(policy_on):         # tool_error naming the reason; Popen -> pytest.fail
def test_guard_still_decides(policy_on, monkeypatch):            # guard says no -> its message, nothing started
def test_unchanged_when_off(monkeypatch):                        # Popen gets [python, script.py], socket /tmp/janus_rpc_*
```

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_execute_code.py`. Expected: fails with "does not cover it in this version".
- [ ] **Step 3: Implement.** Ask for the policy where `refusal` is asked today, so a `FenceError` is returned before the guard. Set `TMPDIR` in `child_env` to `<private>/tmp`. Wrap the argument list right before `Popen`. Add `blocked_hint` to `output` and `error` of a failed run. The existing `finally` removes the staging folder. Cache `_is_usable_python` per policy key.
- [ ] **Step 4: Run** the same file and `scripts/run_tests.sh tests/tools/test_code_execution*.py`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(sandbox): execute_code runs inside the fence`

### Task 3: Cron scripts

**Files:**
- Modify: `cron/scheduler.py` (`_run_script_file`, `_run_job_impl`), `tools/environments/fence.py` (remove `refusal`)
- Test: `tests/tools/test_fence_scripts.py`, `tests/tools/test_fence_unattended.py`

**Interfaces:**
- Consumes: `run_as_current(argv, env=run_env, ...)`, `host_policy()`, `blocked_hint`.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("name, text", [("a.py", "print('hi')"), ("a.sh", "echo hi")])
def test_script_runs_inside(policy_on, scripts, name, text):                   # macOS: (True, "hi")
def test_script_cannot_write_outside_or_change_itself(policy_on, scripts):     # macOS: (False, ... hint ...)
def test_script_writes_in_a_write_root_and_cron_state(policy_on, scripts):     # macOS
def test_helper_left_behind_stays_inside(policy_on, scripts, tmp_path):        # macOS: `(sleep 1; touch OUTSIDE) &`, file absent after 3 s
def test_failure_by_the_fence_does_not_mark_the_script(policy_on, scripts):    # script_runs.record not called when the hint applies
def test_no_agent_job_reports_a_blocked_script_as_failed(configure):           # run(): ok is False, error holds the hint
@pytest.mark.parametrize("backend", ["local", "docker"])
def test_script_gets_the_policy_with_any_backend(configure, backend):          # fenced_argv recorded
def test_script_is_not_started_when_the_fence_cannot_start(configure):         # ok False, reason named, subprocess.run -> pytest.fail
def test_argv_and_env_are_unchanged_when_off(configure):                       # recorded, equal to today's
```

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_scripts.py tests/tools/test_fence_unattended.py`. Expected: fails; jobs with a script are refused.
- [ ] **Step 3: Implement.** Remove the refusal from `_run_job_impl` and replace `subprocess.run` by `run_as_current`. Its generic `except` already turns a `FenceError` into a failed run; add an own branch with the text "the terminal sandbox could not be applied". Remove `refusal` and its tests.
- [ ] **Step 4: Run** the same files plus `tests/cron/`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(sandbox): cron scripts run inside the fence`

### Task 4: Settings for one job

**Files:**
- Create: `cron/sandbox_jobs.py`
- Modify: `tools/environments/fence.py` (`policy_from_config`, `unattended_value`, `value_for_run`, `host_policy`), `cron/scheduler.py` (`_sandbox_value` and its two callers), `janus_cli/main.py` (`_apply_headless_terminal_backend`)
- Test: `tests/tools/test_fence_policy.py`, `tests/cron/test_sandbox_jobs.py` (new), `tests/tools/test_fence_unattended.py`

**Interfaces:**
- Produces, in `fence.py`:
  - `EXEMPT = "off"`: the carried value of a job the owner exempted
  - `@dataclass(frozen=True) class JobRef: id: str; fingerprint: str | None`
  - keyword `job: JobRef | None = None` on `policy_from_config`, `unattended_value`, `value_for_run`
  - `entry_state(config, job: JobRef) -> str | None`: `None` (no entry), `"approved"` or `"lapsed"`
- Produces, in `cron/sandbox_jobs.py`:
  - `fingerprint(job: Mapping[str, Any], home: Path) -> str | None`: SHA-256 hex; `None` when a listed skill or the script cannot be found
  - `job_ref(job, home) -> JobRef`

Entry format in `config.yaml`:

```yaml
jobs:
  b1946ac92492:
    mode: "off"        # optional: off | enforce
    write_roots: []    # added to the general ones
    apple_events: []   # added to the general ones
    approved: "<fingerprint>"
```

Rules:
- Unknown keys, a wrong type or `mode: report` in any entry raise `FenceError` naming `terminal.sandbox.jobs.<id>`, for every run. `write_roots` get the same checks as the general ones. An entry without `approved` counts as lapsed. An entry for a job that no longer exists is ignored.
- `unattended_value` returns `EXEMPT` when no policy results and either an approved entry removed one or the inherited value is `EXEMPT`. Otherwise as today: an inherited policy is never widened, and with two configurations the stricter wins.
- `host_policy` returns `None` for `EXEMPT` without reading the settings. A child process with `EXEMPT` still hides its keys (`_child_env`).
- `value_for_run` checks for an unreadable `config.yaml` also when the value is `EXEMPT`.
- `janus cron run|tick` checks the settings at the start and exits on an error, as now, but no longer exports a policy: each job gets its own. An exported one would narrow every entry away.
- Fingerprint input, as sorted JSON: `prompt`, `workdir`, `profile`, `no_agent`, `context_from`, script path, skill names (through `_normalize_skill_list`; a bundle counts with its file and members), and the SHA-256 of each file. Files: the script; every file in the scripts folder whose stem appears as a whole word in a file already included, repeated until nothing is added; all files of each listed skill, except `__pycache__`. Everything is looked up with the Janus home set to `home`, the job's own (`_job_profile_home`, else the scheduler's).

- [ ] **Step 1: Write the failing tests**

```python
A = JobRef("a", "f1")
def test_approved_entry_adds_to_the_general_lists():       # roots ("/w/x", "/w/a"), apps ("com.x", "com.a")
def test_approved_off_gives_no_policy():                   # policy_from_config(...) is None
def test_other_jobs_are_untouched():                       # JobRef("b", "f1") -> general policy
@pytest.mark.parametrize("fp", ["f2", None])
def test_lapsed_entry_opens_nothing(fp):                   # mode off + roots: general policy, exactly
@pytest.mark.parametrize("fp", ["f1", "f2", None])
def test_enforce_in_an_entry_always_counts(fp):            # general mode "off", entry mode "enforce"
@pytest.mark.parametrize("bad", [{"mode": "report"}, {"mode": "of"}, {"roots": []}, {"write_roots": ["~"]}, "off"])
def test_bad_entry_refuses_every_run(bad):                 # match r"terminal\.sandbox\.jobs\.a", also for job b

def test_exempt_is_carried_as_a_word(configure):           # value "off"; host_policy() None also with scope: all
def test_inherited_policy_beats_an_exemption(monkeypatch)
def test_the_other_profiles_settings_still_count()         # exempt in one configuration, enforce in the other -> policy
def test_exempt_script_runs_bare(configure, monkeypatch)   # argv has no sandbox-exec
def test_cron_tick_respects_an_entry(monkeypatch)          # main exports nothing; the job gets EXEMPT

@pytest.mark.parametrize("change", [...])                  # prompt, workdir, profile, no_agent, context_from, script name,
def test_fingerprint_changes_with(change):                 # script text, a named helper, its helper, a skill's file, a new skill file
def test_fingerprint_ignores_the_rest():                   # name, schedule, last_run_at, _outcome_markers, an unnamed script, __pycache__
def test_missing_skill_gives_no_fingerprint():
def test_profile_job_is_read_in_its_profile(tmp_path):     # same value from the scheduler and from the job's own process
```

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_fence_policy.py tests/cron/test_sandbox_jobs.py tests/tools/test_fence_unattended.py`. Expected: fails on the missing names.
- [ ] **Step 3: Implement** in that order: policy, carrying, fingerprint, scheduler, main.
- [ ] **Step 4: Run** the same files plus `tests/tools/test_fence_*.py` and `tests/cron/`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(sandbox): per-job settings that count only for the job the owner saw`

### Task 5: `janus sandbox`

**Files:**
- Create: `janus_cli/sandbox.py`
- Modify: `janus_cli/main.py` (`_register_sandbox_command`, `_BUILTIN_SUBCOMMANDS`), `tools/approval.py` (`DANGEROUS_PATTERNS`)
- Test: `tests/janus_cli/test_sandbox_command.py` (new), `tests/tools/test_approval.py`

**Interfaces:**
- Consumes: `resolve_job_ref`, `fingerprint`, `entry_state`, `policy_from_config`, `_read_config_for_update`, `atomic_yaml_write`.
- Produces:
  - `janus sandbox allow JOB [--mode off|enforce] [--write-root PATH]... [--apple-event ID]...`
  - `janus sandbox list`: general mode, then each entry with its job name, `approved` / `changed since you approved it` / `job no longer exists`, and what it opens
  - `janus sandbox revoke JOB`

Behaviour of `allow`: without options it renews the approval and keeps the lists; with options it replaces those given. It prints the job's name, prompt, script and the helpers it counted, folder, profile, skills, and what will be open, then asks `[y/N]`. It writes only the `jobs` entry, after `policy_from_config` accepted the new settings. For `--mode off` it says that the job then has full access to this computer.

`allow` and `revoke` need a terminal on stdin and stop when `JANUS_TERMINAL_SANDBOX` is set; there is no `--yes`. The agent's terminal tool asks for approval for `janus sandbox allow|revoke` and for `config set terminal.sandbox…`, also through `python -m janus_cli.main`.

- [ ] **Step 1: Write the failing tests**

```python
def test_allow_writes_only_the_entry(config_file, answer_yes):      # every other key of the file is unchanged
def test_allow_shows_what_it_covers(capsys, answer_yes):            # prompt, script and helper names in the output
def test_anything_but_yes_changes_nothing(config_file):
def test_allow_again_renews_and_keeps_the_lists(config_file, answer_yes)
def test_refused_without_a_terminal(config_file):                   # exit code 2, file unchanged; same for revoke
def test_refused_inside_a_sandboxed_run(monkeypatch, config_file)
def test_too_wide_folder_is_refused(config_file, answer_yes):       # --write-root ~ ; file unchanged
def test_missing_skill_cannot_be_approved(answer_yes):              # names the skill
def test_unknown_and_ambiguous_job(capsys)
def test_list_names_changed_and_deleted_jobs(capsys)
@pytest.mark.parametrize("command", ["janus sandbox allow x --mode off", "janus -p work sandbox revoke x",
    "python -m janus_cli.main sandbox allow x", "janus config set terminal.sandbox.mode off"])
def test_agent_needs_approval(command):                             # detect_dangerous_command
def test_agent_may_list():                                          # "janus sandbox list" is not dangerous
```

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/janus_cli/test_sandbox_command.py`. Expected: fails, module missing.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it plus `tests/tools/test_approval.py`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(sandbox): janus sandbox allow, list and revoke`

### Task 6: One message when an entry stops counting

**Files:**
- Modify: `cron/sandbox_jobs.py`, `cron/scheduler.py` (`_process_job` in `tick`: one call before `run_job`)
- Test: `tests/cron/test_sandbox_jobs.py`

**Interfaces:**
- Produces: `tell_if_lapsed(job, home, deliver: Callable[[str], str | None]) -> None`; never raises. Memory of what was told: `cron/sandbox_notices.json` in the cron storage folder, job id to fingerprint. The sandbox closes that file to jobs; `cron/state` would be open to them.

Text: `⚠️ Cron job 'NAME' has changed since you approved its sandbox settings, so they no longer count. Check the job, then run: janus sandbox allow ID`

- [ ] **Step 1: Write the failing tests**

```python
def test_told_once_per_change():            # two runs, one message; another change, a second message
def test_approving_again_resets_it()
def test_failed_delivery_is_tried_again():  # deliver returns an error text -> not remembered
def test_silent_job_is_told_too():          # final response [SILENT], message still delivered
def test_trouble_never_stops_the_job():     # unwritable folder -> run_job still called
```

- [ ] **Step 2: Run** `scripts/run_tests.sh tests/cron/test_sandbox_jobs.py`. Expected: fails.
- [ ] **Step 3: Implement**, with `_deliver_result` as `deliver`.
- [ ] **Step 4: Run** it and `tests/cron/`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(sandbox): tell the owner once when a job's settings lapse`

### Task 7: No unfenced process start goes unnoticed

**Files:**
- Create: `tests/tools/test_process_starts.py`, `tests/tools/process_starts.txt`

The test parses every tracked `.py` file outside `tests/`, `website/`, `docs/` and `evals/`. It finds `subprocess.*`, also under another name or imported directly, `os.system`, `os.popen`, `os.exec*`, `os.spawn*`, `os.posix_spawn*`, `asyncio.create_subprocess_*`, `pty.*`, `PtyProcess` spawns and `StdioServerParameters`. Each must be in a function that also calls `fenced_argv`, `wrapped` or `run_as_current`, or be covered by a line in the list.

List format: `path[::function]<TAB>reason`. A folder is allowed only for `scripts/`, `skills/`, `optional-skills/` (the terminal tool starts those, already fenced), `plugins/` (a non-goal) and `tools/environments/` files of remote backends. Files the agent's own tools use (`tools/`, `agent/`, `cron/`, `janus_cli/kanban_db.py`) are listed per function. An unused line fails the test.

- [ ] **Step 1: Write the test** with `test_every_process_start_is_fenced_or_explained`, `test_no_unused_lines`, `test_every_line_has_a_reason`, and `test_the_finder_sees` over small source texts for each form above.
- [ ] **Step 2: Run** `scripts/run_tests.sh tests/tools/test_process_starts.py`. Expected: fails, printing `path:line function` for each start.
- [ ] **Step 3: Go through the output.** Read each start in the per-function group. When the agent decides what runs, or in which folder a program reads its own settings, fence it with `run_as_current` and a test in the style of Task 1. Otherwise write the reason. Known reasons: evals run only checks shipped with Janus or started by the owner; the checkpoint store has its own `git` settings; the scheduler and kanban start Janus itself, which carries the policy; language servers are not started under a policy.
- [ ] **Step 4: Run it again.** Expected: pass. Then add `subprocess.run(["true"])` to a function in `tools/`, see it fail, and remove it.
- [ ] **Step 5: Commit** `test(sandbox): every process start is fenced or explained`

### Task 8: Documentation and the whole check

**Files:**
- Modify: `website/docs/user-guide/security.md` ("Terminal sandbox"), `website/docs/user-guide/features/cron.md` (scripts), `website/docs/reference/cli-commands.md` (`janus sandbox`), `docs/superpowers/specs/2026-12-25-terminal-sandbox-design.md`

- [ ] **Step 1: User documentation.** Remove "Not available under the sandbox in this version". Add what a script may do, the `jobs` settings with the three commands, what lapses an entry, that `mode: "off"` trusts the job fully including skills it opens itself, and that a script needing a file in the closed Janus home must keep it elsewhere.
- [ ] **Step 2: Spec.** Add decisions 1 to 4 under "Added after the review of the first pull request" as "Decided in the second pull request", and correct the sentence on lapsed entries in "Settings".
- [ ] **Step 3: Whole check.** `ruff check .`, `scripts/check_function_length.py`, `scripts/check_type_errors.py`, then the full suite with `scripts/run_tests.sh`. Expected: all clean.
- [ ] **Step 4: A real trial in a scratch home,** never the live one: `mode: enforce`; a `no_agent` job whose script writes inside and outside a write folder; `janus sandbox allow`; change the prompt; run again. Expected: outside write refused, then allowed for the approved job, then refused again with one message. No model is called.
- [ ] **Step 5: Commit** `docs(sandbox): scripts and per-job settings`
