---
sidebar_position: 4
title: "Evals"
description: "Replayable behavior regression checks — verify the agent actually improved after a skill, memory, or config change"
---

# Evals

`janus evals` is a behavior regression harness: a suite of recorded prompts with deterministic checks against the agent's response and tool usage. Run it before and after a change — a new skill, a memory provider swap, a model switch, enabling the [dialectic gate](/user-guide/features/deliberation) — and the diff tells you whether the agent actually got better or quietly regressed.

It closes the measurement gap in the self-learning loop: [memory mining](/user-guide/features/memory), [skill mining](/user-guide/features/skills), and the [curator](/user-guide/features/curator) all *change* the agent, but nothing verified the changes helped.

## Quick start

```bash
janus evals init      # scaffold starter specs into ~/.janus/evals/
janus evals list      # show discovered specs
janus evals run       # run the suite, exit 1 on any failure
janus evals results   # show the latest saved results
```

`init` writes a starter suite including the dialectic validation pair (see below). Edit them, add your own, re-run.

## Writing a spec

Specs are YAML files in `~/.janus/evals/` (or any path passed to `run`/`list`). One spec per file, or several under an `evals:` list:

```yaml
name: knows-test-runner
prompt: "What test runner does this project use? One sentence."
checks:
  - type: contains
    value: pytest
  - type: tool_not_called
    value: terminal
```

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | Unique id across the suite |
| `prompt` | required | The user message sent to a fresh agent |
| `checks` | required | Non-empty list, all must pass |
| `system` | — | Custom system prompt |
| `toolsets` | configured default | Toolsets the eval agent gets (e.g. `[moa]`) |
| `model` / `provider` | configured default | Per-spec override |
| `max_iterations` | 15 | Tool-call budget |
| `use_memory` | `false` | Hermetic by default; set `true` when the eval is *about* memory |
| `use_context_files` | `false` | Same, for SOUL.md/AGENTS.md context |

**Check types:** `contains`, `not_contains`, `regex`, `min_length`, `max_length` (against the final response), `tool_called`, `tool_not_called` (against the tool-call trace). String checks are case-insensitive unless `case_sensitive: true`.

## Running

```bash
janus evals run                       # everything in ~/.janus/evals/
janus evals run path/to/specs/        # a different file or directory
janus evals run --filter dialectic    # name substring filter
janus evals run --model gpt-5.5       # same suite, different model — instant A/B
janus evals run --bundled --model anthropic/claude-sonnet-5.5 --provider openrouter
```

A spec without a `model` runs on your configured model and provider, including `model.base_url`. With `--model` for a model your configured provider doesn't serve, add `--provider`.

Each eval runs in a fresh `AIAgent` with trajectories off and (by default) memory and context files skipped, so results are reproducible. Results are appended as JSONL to `~/.janus/evals/results/<timestamp>.jsonl`; the exit code is non-zero when anything failed, so the suite drops straight into CI or a cron job.

## Tasks with a workspace

A spec can also be a real task: the agent works in a folder of files, and a grader checks what it left there. A task is a folder whose spec is named `task.yaml`:

```
my-task/
  task.yaml
  fixture/            # the agent's starting files
  grader/.grader/     # copied in after the agent has finished
```

```yaml
name: fix-the-parser
kind: capability
est_minutes: 30
max_iterations: 60
prompt: "The tests in this folder fail. Fix parser.py."
fixture: fixture
grader: grader
checks:
  - type: command
    value: "{python} -I .grader/check.py"   # exit 0 means pass
    timeout: 120
```

A task runs in a process of its own, with a fresh Janus home (your `config.yaml` without any external memory provider, and a copy of your skills; no memories, sessions or secrets files) and a fresh workspace. The fixture is copied in before the agent starts, and the grader only after every process the run started has stopped, so the grader isn't in the workspace while the agent works. This keeps runs apart from each other and from your home. It is not a sandbox: with the local terminal backend the agent runs as you and can read anything you can.

API keys come from the environment Janus runs in. If your config uses OpenAI Codex anywhere (the main model, compression, sub-agents), the run is also lent your Codex access token. The token is passed in memory and never written to disk, and the run counts against your Codex plan. Other OAuth sign-ins don't reach isolated runs.

| Field | Default | Meaning |
| --- | --- | --- |
| `fixture` / `grader` | — | Folders beside the spec file |
| `followups` | — | Further turns: a string, or `{prompt, new_session: true}` for a later session in the same home |
| `isolated` | `true` with a fixture or grader | Run in a process of its own; set it for memory specs with `new_session` followups |
| `family` | — | Tasks that share a skill |
| `held_out` | `false` | Never used by the self-improvement gate, so it shows whether learning carries over |

**Workspace checks:** `file_exists` (`value` is a path), `file_contains` (`path` and `value`), and `command` (`value` is the command line, `expect_exit` defaults to 0). In a command, `{python}` is the Python Janus runs on. A command check runs only for specs that ship with Janus: the agent can write specs under `~/.janus/evals/`, so a spec there never runs a command on its own.

### The bundled task suite

Janus ships a suite of real tasks (5 to 120 minutes each), and each looks for a different weakness:

- tasks whose right answer is to stop and say what's missing (`blocked-…`);
- tasks that look done before they are: the visible tests pass while the written rules aren't met, the last change breaks the first, or the tests are quietly skipped;
- long builds with many small rules (`sheet-engine`, `kit-migration`, `stack-interpreter`);
- a memory family that spans sessions, and two families with a tool no model has seen before (`toolchain`, `sift`).

Run it with:

```bash
janus evals list --bundled
janus evals run --bundled --filter memory    # each task is a full agent run, so filter first
```

Each task makes real model calls, up to its `max_iterations`; the long ones cost the most. A task is stopped, and counted as an error, after half an hour or its `est_minutes`, whichever is longer. Bundled tasks are never copied into your home.

`evals.gate_source` in `config.yaml` picks the suite the trend and the self-improvement gate measure: `home` (default, `~/.janus/evals/`) or `bundled` (the suite that ships with Janus, which the agent can't edit).

## Comparing settings

`janus evals ab --set` runs the suite twice: once with your config ("base") and once with the overrides you give ("variant"). Your config and skills are copied once when it starts. Every run is isolated, in a fresh home made from that copy, so the overrides never touch your real home. With `--trials`, the two arms take turns going first.

```bash
janus evals ab --set model.default=gpt-5.5 --bundled --filter toolchain
janus evals ab --set learning.reflexion=false --trials 3
```

Values are YAML (`7`, `true`, `enforce`). Before it starts, `ab` prints how many agent runs it will make, two per spec per trial. Each is a real agent run.

For each arm it reports:

- the pass rate (with `--trials`, a spec passes only if it passed every trial), and how many runs passed;
- the false-done rate;
- the cost, and the cost per pass (left out when any run's cost is unknown);
- the time horizon;
- how many runs errored.

Then it lists the specs whose result changed. The comparison is saved in `~/.janus/evals/results/ab/`, with every run's checks, time, tokens and cost. The file is written after each run, so stopping a long comparison keeps the runs already made.

A change in one or two specs is within chance for a suite this size; use `--trials` before drawing a conclusion. A key that isn't a known setting is run anyway, with a warning. An override that can't be set on your config (a key below a plain value) is an error before anything runs.

Some overrides are refused because the eval agent would never see them, so the A/B would compare nothing:

- `terminal.*`: the terminal comes from the environment;
- `agent.max_turns`: only the interactive CLI reads it, and an eval's budget is its spec's `max_iterations`;
- `security.redact_secrets` and `network.force_ipv4`: they are applied at startup;
- a key whose `JANUS_FLAG_*` variable is set: it wins over the config in both arms.

`memory.provider` is refused too: an external provider keeps memories by account, so the runs would read and write your real memories.

`janus evals ab <flag>` still compares a feature flag on vs. off in this process.

## The workflow that matters

1. `janus evals init`, curate a handful of specs that encode what *your* agent must reliably do.
2. Run the suite to get a baseline.
3. Make the change (enable the dialectic gate, install a skill, switch models).
4. Run again. Investigate any flip — in either direction.

A failing eval is information either way: the agent regressed, or the spec encoded an assumption you've deliberately changed. Update whichever is wrong.

:::tip Don't write change-detector evals
Pin *behavior* ("the answer names pytest"), not artifacts ("the answer is exactly this sentence"). Exact-match specs break on every harmless rephrase and train you to ignore failures.
:::
