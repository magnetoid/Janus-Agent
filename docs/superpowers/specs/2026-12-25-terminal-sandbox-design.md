# OS sandbox for local commands: design

Status: approved 2026-12-25.

## Why

Janus runs unattended on its owner's machine: 23 enabled cron jobs plus chat.
With no Docker daemon running, `terminal.headless_backend: auto` falls back to
`local`, so every command runs as the owner with full access to the disk. The
guards that protect `.env`, `auth.json` and SSH keys live in the file tools and
say themselves that they are not a security boundary: `cat ~/.janus/.env` in the
terminal passes them. A web page or an email that carries hostile instructions
needs only one successful command.

The owner chose to put a fence around each command, not around all of Janus.

## What the live jobs need

Measured over 30 days of cron sessions (6,008 terminal calls):

| Need | Seen | Consequence |
|---|---|---|
| Internet (`curl`, Python) | about 2,200 calls | network stays open |
| `ssh`, mostly to run Docker on a server | 750 calls, 281 runs | SSH keys stay readable |
| Reminders and Calendar through `osascript` | about 70 calls | Apple Events need an allowlist |
| Mail through `himalaya`, keychain | 146 and 28 calls | keychain service stays reachable |
| Writes outside the job's folder, mostly `~/Janus-Work` and `~/Documents` | often | configurable write folders |
| Files under the Janus home | `cron/output`, `cron/state`, `skills`, `scripts`, `janus-agent` | readable parts are listed, the rest is closed |

## Goals

- A command cannot create, change, move or delete a file outside its allowed
  folders.
- A command cannot read Janus's secrets, including backups of them.
- A command cannot step outside the fence by asking another program to act for
  it (Apple Events, `launchd`, opening an app, `cron`, the Docker socket).
- The owner can see what the fence would block on the real jobs before it
  blocks anything.
- Off by default. With the setting off, nothing changes.

## Non-goals

- Limiting the network. Data can still be sent out.
- Limiting what a command does on a server reached through `ssh`.
- MCP servers, plugins, hooks, and the helper programs Janus starts itself: the
  browser tool, command-based speech tools, the Codex and Copilot runtimes. They
  run inside or beside the Janus process. Whole-process wrapping (SECURITY.md
  2.2) remains the answer for those.
- Windows. There the setting is refused with a clear message.
- Replacing Docker. Container and remote backends are unchanged.

## Anti-goals (a failure even if it "works")

- A command that runs unprotected because the fence could not start.
- Fewer approval prompts because a command is fenced. Approvals stay as they are.
- A fence the agent can widen, through its config, its cron tool or its files.
- Turning it on breaks a job and the job reports success.

## Approaches

1. **Fence around each command (chosen by the owner).** Janus wraps every local
   process it starts for the model. No new package on macOS, can cover only
   unattended runs, leaves MCP and plugins out.
2. **All of Janus inside a fence.** Covers MCP and plugins, but Janus itself must
   read its keys and write its home, so commands could too.
3. **Anthropic's `sandbox-runtime`.** Adds a network filter per domain, at the
   cost of a Node dependency. Can be revisited if a network filter is wanted.

## Settings

In `config.yaml`, declared in both config loaders:

```yaml
terminal:
  sandbox:
    mode: "off"          # off | report | enforce
    scope: unattended    # unattended | all
    write_roots: []      # folders a command may write to
    read_deny: []        # extra files or folders that must not be read
    apple_events: []     # app bundle ids a command may control
    jobs: {}             # per cron job id: mode, write_roots, apple_events, approved
```

- `unattended` means what it means for `headless_backend`: cron jobs, kanban
  workers and one-shot runs without a terminal. `all` adds chat, CLI and TUI.
- It fences commands only when the effective backend is `local`. Cron scripts and
  skill snippets always run on this machine, so they are fenced with any backend.
- `jobs` lives in `config.yaml`, not in the job, because the agent can edit jobs
  with its cron tool, while `config.yaml` is closed to it. A job's lists are added
  to the general ones; its `mode` replaces the general one.
- An entry in `jobs` is valid only for the job as the owner saw it. The owner
  writes it with `janus sandbox allow JOB ...`, which stores a fingerprint of the
  job's settings, script and skills (see "Decided in the second pull request"). If
  any of them changes, the entry opens nothing any more, the general settings
  apply (but a `mode: enforce` in the entry stays), and the owner gets one message. Otherwise the agent could put new instructions into
  an exempted job.
- For a job that runs under another profile, both configurations are read and the
  stricter result wins.
- An unknown value for `mode` is an error that refuses the command, not `off`.

## The policy

One platform-neutral description, computed per command, turned into a macOS
profile or Linux arguments. All paths are resolved through symlinks first and
passed as parameters, never pasted into the profile text.

**Writing** is closed, except:

- `write_roots`;
- in a session a person started, its starting folder. It is fixed at the start;
  `cd` does not move it. A cron job's `workdir` is **not** writable by itself,
  because the agent can change it: it must lie inside a `write_roots` folder;
- a folder Janus itself made for the run: the kanban workspace, or a subagent's
  worktree with the `.git` folder it belongs to, except its `hooks` and `config`,
  because a hook written there would later run as the owner;
- temporary folders (`/tmp`, the user's own temp folder) and the usual devices,
  but not Janus's own files there (see "Shared shells");
- inside the Janus home: `cron/state`, `cache`, `audio_cache`, `image_cache`.

If the starting folder is the home folder, `/`, or a parent of the Janus home, it
is not made writable; only the other entries are. A `write_roots` entry like that,
or one inside the Janus home, is refused as a configuration error. So nothing else
in the Janus home can ever be opened for writing by a setting.

`scripts`, `skills` and `plugins` are readable but not writable, because later,
unfenced runs execute what is in them. The skill tool works inside the Janus
process and is not affected. A fenced run cannot save into the script library; it
keeps its scripts in its own work folder. `janus` commands that need `config.yaml`
do not work inside the fence; the agent has tools for the same things.

**Reading** stays open, except:

- the Janus home is closed. Readable parts: `janus-agent`, `venv`, `scripts`,
  `skills`, `plugins`, `cron/output`, `cron/state`, `cron/jobs.json`, `cache`
  (without `cache/bws_cache.json`), `audio_cache`, `image_cache`, the run's own
  kanban or worktree folder, and `home` when Janus uses it as the commands' `HOME`
  (it holds tool settings, as the real home does). Closing by
  default is deliberate: the live home holds old copies of `.env` and of the
  config under names no list would guess. With profiles, the same applies to
  the active profile and to the root home;
- `read_deny`.

SSH keys stay readable because `ssh` needs them. This is a known gap.

**Asking others to act** is closed: Apple Events except to `apple_events`,
`launchd` control, opening apps, `crontab`, `at`, changing app preferences
(`defaults write` got past the write rules in a probe). Local sockets are closed except
those the system, `ssh-agent` and the run itself need, so a command cannot use
Docker or a `tmux` server that runs outside the fence.

Protected entries win over allowed ones, whatever the settings say. The agent's
own fence is applied last, so a command cannot loosen it.

### Added after the review of the first pull request

- An open folder, and every folder between it and another open one, cannot be
  deleted, renamed or replaced by a link. Otherwise a command could point it
  somewhere else, and the next run would trust the new place. Folders Janus made
  are resolved once, when they are made.
- `read_deny` also closes writing, and in a `.git` folder `commondir`, whole
  submodule folders and the entries of other worktrees are closed too.
- Programs Janus itself starts in a folder a fenced run can write get the same
  fence: `git` for subagent worktrees, for history lookups and for `@diff`. The
  fence of a checkout is kept in its owner file, so a later process uses it as
  well. Language servers are not started.
- macOS shows the starting environment of a process to every program of the same
  user, and no profile rule stops that. Processes started for cron and kanban
  therefore get their keys through an unnamed file instead. Keys exported in a
  shell, or given to an MCP server, stay visible. This is a known gap.
- A misspelled setting name, or a `config.yaml` that cannot be read and mentions
  the sandbox, refuses the run.

### Decided in the second pull request

- A lapsed entry never loosens. `mode: enforce` in an entry always counts; the
  rest of it counts only while the fingerprint matches. Otherwise an agent could
  leave the sandbox by changing its own job.
- The fingerprint covers every field of the job except its name, schedule and run
  state, so a field added later counts by itself. It also covers contents: all
  files of the listed skills and bundles, the files of the scripts folder that the
  script names, directly or through another, every module beside those, `SOUL.md`,
  and the instruction file of the job's folder. What cannot be found, or found
  twice, cannot be approved.
- It is compared again after the job's script ran and after the skills were
  loaded. A job that changed in between does not run.
- The message about a lapsed entry goes to the owner's home channel, because the
  agent can change where a job delivers.
- A script that fails inside the sandbox is never marked as broken.
- Janus starts its own Python with `-P`, so that no module is taken from the
  current folder.
- An exempted job carries the word `off`. An empty value means that nobody
  decided, and `scope: all` would then fence the job.
- Skills an exempted job opens on its own while running are not covered.
  `mode: "off"` means that the owner trusts the job fully.
- `janus sandbox allow` and `revoke` need a terminal and an answer. An agent's
  terminal has to ask the owner before it may start them.

## Shared shells

Today chat and cron jobs in the gateway mostly share one local shell environment,
and every command first loads a snapshot file from the temporary folder. A fenced
command could write into that file and have chat run it later without a fence. So:

- a fenced run never shares an environment with a run that has another policy;
- its snapshot and working files live in a private folder of its own;
- the fence closes the snapshot and staging files of all other runs, in temporary
  folders too.

This is part of the first pull request, and has its own test.

## Where it is applied

One function takes the argument list and returns the fenced one. Every place
that starts a local process for the model uses it:

- foreground commands and the shell snapshot (`tools/environments/local.py`);
  the file tools run through here, so they are covered;
- background commands, with and without a pseudo-terminal
  (`tools/process_registry.py`);
- `execute_code` (`tools/code_execution_tool.py`), which also needs its private
  socket and staging folder;
- cron scripts (`cron/scheduler.py`), both before a run and `no_agent`.

- inline shell in skills (`agent/skill_preprocessing.py`, off by default).

A test goes through the whole repository, not only these files. A process start
either uses the function or is on a list of exceptions with a reason.

The run's fence is decided once, at the start, by one helper that the three places
that choose the headless backend call (`cron/scheduler.py`, `janus_cli/main.py`,
`janus_cli/kanban_db.py`). Cron decides it before its scripts run, which is earlier
than the backend is chosen today. Those places now swallow an error and continue;
for the fence, an error refuses the run. It is carried as the backend is: a context
variable for cron, the environment for separate processes. Subagents inherit it.

## Report mode

macOS can allow an action and record it. A probe on this machine confirmed that
the record carries a tag we choose, sees child processes, and did not lose any of
60 quick writes. So in `report` mode the profile allows what it can, records what
`enforce` would have denied, and tags it with the run's id.

Report mode is not free of side effects. macOS refuses two things inside any
profile, even one that allows everything: programs with elevated rights and a
second sandbox. `ps` and `top` only read, so they get an exception in both modes.
`sudo`, `crontab`, and programs with their own sandbox (Chromium, Codex) fail in
report mode as well. Before the live trial, the jobs' past commands are searched
for these, and such jobs start with `mode: "off"`.

Report mode protects nothing, so if the fence cannot start there, the command runs
as today and the run is recorded as "unknown".

- After a run, Janus reads the system log once for that tag, in the background.
  One read took about 12 seconds, so it is never done per command and never
  delays the job's delivery. Reading needs an administrator account; without one,
  report mode says so.
- Findings are kept per job as path (or app) and count, without contents or
  command text. If the log could not be read, that is recorded as "unknown",
  never as "nothing found".
- `janus sandbox report [--job ID]` shows them, grouped by folder, with the
  `write_roots` or `apple_events` line that would allow each. It suggests nothing
  for protected entries.

Linux has no such record, so `report` is refused there with an explanation.

## When something is blocked

- In `enforce`, a command that hits the fence fails with the system's "Operation
  not permitted". Janus adds one line to the tool result: the sandbox is on, which
  folders are writable, and that only the owner can change that. It is added only
  when the command failed and its output has that error, so it can be a wrong guess
  and is worded as a possibility.
- If the fence cannot start (tool missing, profile rejected, already inside
  another sandbox), the command is refused with the reason. Never run bare.
- Programs that start their own sandbox, such as Chromium and Codex, cannot do so
  inside this one. They fail under `enforce`. The owner can set that one job to
  `mode: "off"`.
- Programs with elevated rights, such as `sudo`, do not start inside the fence.

`janus doctor` and the security posture check show the mode and whether the fence
starts on this machine.

## Cost

A fenced command took about 18 ms longer to start (5 ms to 23 ms, median of 20).
At 6,000 commands a month that is under two minutes.

## Testing

- Policy: pure tests on paths, symlinks, odd names (spaces, quotes, brackets),
  profiles, refused roots, precedence of protected entries.
- Real macOS tests, skipped elsewhere: writing, deleting, moving out, reading
  through a symlink, a hard link, a Python child, a background child; and that
  `git`, `sqlite3`, temp files and a login shell work. Only on temporary folders.
- Under `enforce`, each entry point refuses to run when the fence cannot start.
- With `mode: "off"` the argument list is exactly what it is today.
- Approval results are the same with the fence on and off.

## Delivery

One pull request each, no stacking:

1. Policy, macOS profile, settings, separate shells, foreground and background
   commands, `enforce`.
2. `execute_code`, cron scripts, inline skill shell; per-job entries with
   `janus sandbox allow`; the test that finds unfenced process starts.
3. Report mode, `janus sandbox report`, doctor and posture lines.
4. Linux through `bubblewrap`.

User documentation goes with each.

Turning it on for the live jobs is separate, each step with the owner's OK:
`report` for at least a week, so the weekly jobs run once; fill in the folders;
`enforce` for one harmless job; then the rest.

## What remains open after this

The fence protects the owner's machine and Janus's secrets. It does not protect
the servers. A hostile command can still read SSH keys and files elsewhere in the
home folder, send them out, use the owner's `ssh` and keychain access, call
services on this machine's network ports, and leave a file in a writable folder
that the owner later runs. A network filter and holding outgoing actions after
reading untrusted content are the next steps for that.

## Left to the builder

Names of functions and files, the storage format of findings, the exact profile
rules (each rule needs a test that fails without it), and whether the log is read
after the run or followed during it.
