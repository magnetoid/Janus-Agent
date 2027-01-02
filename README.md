<div align="center">

<img src="apps/desktop/public/janus.png" alt="Janus logo: a two-faced head, one side green, one side red" width="150">

# Janus Agent

**The open-source AI agent that learns from its own work.**<br>
It runs on your machine. Talk to it from a terminal, a browser or your phone.

[![Tests](https://github.com/magnetoid/Janus-Agent/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/magnetoid/Janus-Agent/actions/workflows/tests.yml)
[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11%E2%80%933.13-3776AB)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)

[Install](#install) · [What it does](#what-it-does) · [How it learns](#how-it-learns) · [Safety](#safety) · [Docs](#documentation) · [中文](README.zh-CN.md)

</div>

---

Janus is a personal agent with real tools: a shell, files, a browser, web search, code, schedules and your chat apps. It remembers you between conversations, turns failed tasks into lessons and good work into reusable skills, and can measure whether any of that helps.

- **Learns.** Lessons, skills and memory carry over from one session to the next.
- **Works while you are away.** Scheduled jobs and long-running goals, with results sent to the chat app you use.
- **Any model.** Bring a key from OpenRouter, Anthropic, OpenAI and others, or use a local endpoint.
- **Yours.** MIT licensed, self-hosted, with config, memory and skills in plain files.

## Install

**Linux, macOS, WSL2, Termux**

```bash
curl -fsSL https://raw.githubusercontent.com/magnetoid/Janus-Agent/main/scripts/install.sh | bash
```

**Windows (PowerShell)**

```powershell
iex (irm https://raw.githubusercontent.com/magnetoid/Janus-Agent/main/scripts/install.ps1)
```

Then start it. The first run offers a setup wizard for the model, messaging and learning.

```bash
janus
```

<details>
<summary>Read the script first, or pin a version</summary>

There are no numbered releases yet, so an exact commit is the way to install the same version again.

```bash
curl -fsSLo install.sh https://raw.githubusercontent.com/magnetoid/Janus-Agent/main/scripts/install.sh
less install.sh && bash install.sh

# Pin an exact commit
bash install.sh --commit <sha>
```

Dependencies are installed hash-verified from `uv.lock`, so a tampered package is rejected.

</details>

<details>
<summary>Install from a clone</summary>

```bash
git clone https://github.com/magnetoid/Janus-Agent.git janus
cd janus
./setup-janus.sh
```

The script installs uv, creates the virtual environment, installs the `.[all]` extra and links `janus` into `~/.local/bin`.

On Termux, use the smaller extra, because the full one pulls voice packages that do not run on Android:

```bash
uv venv .venv --python 3.11 && source .venv/bin/activate
uv pip install -e ".[termux]"
```

On Windows, in PowerShell:

```powershell
uv venv .venv --python 3.11
.\.venv\Scripts\Activate.ps1
uv pip install -e ".[all]"
```

</details>

<details>
<summary>Move from Hermes or OpenClaw</summary>

Janus imports your settings, memory, skills and keys, and leaves the old install as it is. `janus setup` also finds both and offers to do it.

```bash
janus migrate hermes --dry-run   # preview; run without the flag to import ~/.hermes
janus claw migrate               # import an OpenClaw install
```

</details>

## First steps

| Command | What it does |
| --- | --- |
| `janus` | Start a conversation in the terminal |
| `janus model` | Choose the provider and model |
| `janus learning enable` | Learn after each conversation, and measure it |
| `janus gateway setup` | Connect Telegram, Discord, Slack and others |
| `janus dashboard` | Open the web dashboard |
| `janus desktop` | Open the desktop app (the first start builds it) |
| `janus doctor` | Find and explain problems |
| `janus update` | Update to the latest version |

Inside a conversation, `/help` lists the commands. Most work the same in the terminal and in chat apps. Next: the [quickstart](website/docs/getting-started/quickstart.md).

## What it does

<table>
<tr>
<td width="50%" valign="top">

### Talks where you are

Terminal, web dashboard, desktop app and editors that speak ACP, such as Zed. One gateway process connects Telegram, Discord, Slack, WhatsApp, Signal, Matrix, Teams, email and [more](website/docs/user-guide/messaging/index.md). Voice messages work too.

</td>
<td width="50%" valign="top">

### Works on its own

[Scheduled jobs](website/docs/user-guide/features/cron.md) described in plain language, [goals](website/docs/user-guide/features/goals.md) that keep going across turns, and a [task board](website/docs/user-guide/features/kanban.md) for several agents.

</td>
</tr>
<tr>
<td valign="top">

### Uses real tools

About 85 built-in [tools](website/docs/user-guide/features/tools.md): shell, files, browser, web search, images, code. Add more with [MCP servers](website/docs/user-guide/features/mcp.md), [skills](website/docs/user-guide/features/skills.md) and [plugins](website/docs/user-guide/features/plugins.md).

</td>
<td valign="top">

### Splits big jobs

[Subagents](website/docs/user-guide/features/delegation.md) work in parallel, each with its own context, and report back. For long pipelines, Janus writes a [Python script](website/docs/user-guide/features/code-execution.md) that calls its tools in a single turn.

</td>
</tr>
<tr>
<td valign="top">

### Runs any model

OpenRouter, Anthropic, OpenAI, Gemini, xAI, DeepSeek, Kimi, MiniMax, Bedrock, Hugging Face, or your own endpoint. Set [fallbacks](website/docs/user-guide/features/fallback-providers.md), or let [routing](website/docs/user-guide/features/consensus.md) send easy work to cheaper models.

</td>
<td valign="top">

### Runs anywhere

A laptop, a small VPS or a container. Commands can run locally, in Docker, over SSH, or in Singularity, Modal or Daytona.

</td>
</tr>
</table>

## How it learns

```mermaid
flowchart LR
    A[Do the task] --> B{How did it go?}
    B -- failed --> C[Write a lesson]
    B -- worked --> D[Draft a skill]
    B --> E[Save facts to memory]
    C --> F[Recall it in the next similar task]
    D -- you review --> F
    E --> F
    F --> A
    F -.-> G[Evals measure the change]
```

Weekly clean-up of memory and skills is on from the start. Learning after every conversation costs some extra model calls, so you switch it on:

```bash
janus learning enable
```

| Part | What you get | Try it |
| --- | --- | --- |
| **Lessons** | A failed task becomes advice that comes back in the next similar one. Lessons that do not help sink. | automatic, once enabled |
| **Skills** | Work that went well becomes a skill draft for you to review. | `janus skills mine` |
| **Sleep** | Idle time is used to merge facts, retire contradictions and remove noise. | `janus sleep --now` |
| **Evals** | A pass rate over time, the longest task it does reliably, and a gate that fails when behavior gets worse. | `janus evals trend` |
| **Insights** | Where effort is wasted: failed and repeated calls, refused commands. | `janus insights --thinking` |

### Off until you want it

These change how Janus works or spend more, so each one is your choice.

| Feature | What it does | Switch it on |
| --- | --- | --- |
| [Checked work](website/docs/user-guide/features/checked-work.md) | Looks at evidence, such as the last test run, before it accepts "done". | `janus config set completion.mode enforce` |
| [Script library](website/docs/user-guide/features/script-library.md) | Keeps the scripts it writes, checks them and uses them again. | `janus config set scripts.library true` |
| [Curiosity mode](website/docs/user-guide/features/curiosity-mode.md) | Looks through what it knows and your folder before it starts. | `/curiosity on` |
| Self-improvement | Proposes changes to its own skills and prompts and tests them. Nothing is applied until the checks pass and you approve. It never edits core code. | `janus config set learning.self_improve.enabled true` |

The design and the research behind it are in the [roadmap](docs/agi-roadmap-2026.md).

## Safety

An agent with a shell can do damage, so decide how much room it gets.

- **Approval.** Commands that look dangerous wait for your yes.
- **Isolation.** Run commands in Docker or another backend. On macOS, a [sandbox](website/docs/user-guide/security.md#terminal-sandbox) can fence unattended jobs. It is off by default.
- **Spending caps.** There is no limit until you set one, for example `janus config set budget.daily_usd 5`. Once it is reached, no new scheduled or delegated work starts. With a subscription every call costs $0, so there use `budget.daily_tokens` instead.
- **Stop switch.** `janus autonomy freeze` stops unattended work.
- **Who may talk to it.** People who message the bot must be paired or allowed first.

Approval checks catch mistakes; they are not a wall. For untrusted input, use real isolation. The [security policy](SECURITY.md) says what is protected and what is not, and how to report a problem in private.

## Connect it to other things

| You want | Use |
| --- | --- |
| Janus behind any OpenAI-compatible frontend | [API server](website/docs/user-guide/features/api-server.md) |
| Janus inside your editor | [ACP](website/docs/user-guide/features/acp.md) |
| Janus for the signed-in users of your web app | [Portal mode](docs/portal-mode.md) |
| Janus as a member of a Blob team chat | [Blob guide](docs/blob.md) |
| Janus from Python code | [Python library](website/docs/guides/python-library.md) |

## Documentation

| Start | Use | Extend |
| --- | --- | --- |
| [Quickstart](website/docs/getting-started/quickstart.md) | [Terminal](website/docs/user-guide/cli.md) | [Architecture](website/docs/developer-guide/architecture.md) |
| [Installation](website/docs/getting-started/installation.md) | [Dashboard](website/docs/user-guide/dashboard/index.md) | [Build a plugin](website/docs/guides/build-a-janus-plugin.md) |
| [Configuration](website/docs/user-guide/configuration.md) | [Desktop app](website/docs/user-guide/desktop.md) | [Create a skill](website/docs/developer-guide/creating-skills.md) |
| [All settings](website/docs/reference/settings.md) | [Messaging](website/docs/user-guide/messaging/index.md) | [Add a tool](website/docs/developer-guide/adding-tools.md) |
| [Environment variables](website/docs/reference/environment-variables.md) | [Memory](website/docs/user-guide/features/memory.md) | [CLI commands](website/docs/reference/cli-commands.md) |
| [FAQ](website/docs/reference/faq.md) | [Security](website/docs/user-guide/security.md) | [Slash commands](website/docs/reference/slash-commands.md) |

## Contributing

Bug reports, fixes, skills and docs are welcome. Start with the [contributing guide](CONTRIBUTING.md).

```bash
git clone https://github.com/magnetoid/Janus-Agent.git janus
cd janus
./setup-janus.sh
scripts/run_tests.sh
```

Questions and ideas go to [Discussions](https://github.com/magnetoid/Janus-Agent/discussions), bugs to [Issues](https://github.com/magnetoid/Janus-Agent/issues). Shared skills live on the [Skills Hub](https://agentskills.io).

## Origins

Janus Agent began in June 2026 as a fork of [Hermes Agent](https://github.com/NousResearch/hermes-agent) 0.16 by Nous Research, under the MIT License. Cloud Industry develops it independently, with its own direction and roadmap.

Thank you to Nous Research and the open-source contributors who built that foundation.

## License

[MIT](LICENSE). Copyright Nous Research and Cloud Industry. Made by Cloud Industry.
