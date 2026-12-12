---
title: "Skills"
description: "Turn skills on and off, set up toolsets and their API keys, and find or install new skills from the skill hub."
---
# Skills

Skills are instruction packs the agent can load for a task. Toolsets are groups of tools, such as web search or the browser. Use this page to choose which ones the agent may use, to add API keys a toolset needs, and to install new skills.

## What you see

- A left panel with three views: **All** (your skills), **Toolsets** and **Browse hub**. The number in brackets is the count.
- Under **All**, a **Categories** list. Skills with no category are under **General**. This list is hidden on narrow screens.
- A search box in the page header with the placeholder **Search...**. Next to the title, a count such as **12/40 enabled**.
- In the skills list: one row per skill with an on/off switch, the name and a short description. Skills are sorted by name.
- In **Toolsets**: one card per toolset with an **Active** or **Inactive** badge, its tools, and a **Configure** button.
- In **Browse hub**: a search bar, **Search** and **Update all** buttons, a **Connected hubs** line, and featured skills.

## Common tasks

### Turn a skill off or on

1. Open **All**.
2. Flip the switch on the skill's row. A message confirms the change.

### Find a skill

1. Type in the search box. It matches name, description and category.
2. The page shows **N results**. If nothing matches you see **No skills match your search or filter.**
3. Click **Clear** (the X) or **All** to go back.

### Show one category

1. Click a name under **Categories**. Click it again to show all.

### Turn a toolset on or off

1. Open **Toolsets** and click **Configure** on the card.
2. Use the **Enable toolset** switch at the top of the panel.

### Add an API key for a toolset

1. Click **Configure** on the toolset card.
2. Find the provider you want. Type the key in its field. Fields are masked.
3. Click **Save keys**. The field then shows **Saved**. A blank field keeps the saved value.
4. If the provider is not marked **Selected**, click **Select**.
5. Use **Get a key** to open the provider's page.

### Run a one-time backend install

1. In **Configure**, find a provider that says it needs a one-time install.
2. Click **Run setup**. A log shows below. It can take a few minutes and runs on this computer.

### Install a skill from the hub

1. Open **Browse hub**.
2. Type a search and press Enter or click **Search**. Or pick one of the featured skills.
3. Click **Details** to open the skill. Use **Read SKILL.md** to read it.
4. Click **Security scan**. The result shows a verdict (**Safe**, **Caution** or **Dangerous**), the findings, and whether install is allowed, needs confirmation or is blocked.
5. Click **Install**. A log box shows progress and a **running** or **done** badge. Click the X to dismiss it.

### Update installed hub skills

1. Open **Browse hub** and click **Update all**.

## Good to know

- The switch on a skill writes `skills.disabled` in `~/.janus/config.yaml`. Sessions that are already running keep the skills they started with. Start a new session to see the change.
- Long skills can load in parts to save tokens. Turn on `skills.outline.enabled` on the [Config](./config.md) page, then start a new session. See [Outlines for long skills](../features/skills.md#outlines-for-long-skills).
- The toolset switch changes the toolsets for the CLI and desktop app only (`platform_toolsets.cli`). It does not change messaging platforms. The text **Disabled for CLI** refers to this.
- API keys are saved in `~/.janus/.env`. You can only save keys that belong to that toolset.
- **Setup needed** on a card means the toolset is on but has no key yet.
- Skill sources have a trust label: **trusted**, **builtin** or **community**. A third-party skill can change how the agent behaves and run commands. Read it and scan it first.
- A search returns at most 20 results. The hub search has a 30 second limit. Sources that were too slow are listed as **timed out**.
- **GitHub (rate-limited)** means GitHub is throttling requests. Set `GITHUB_TOKEN` to raise the limit. See [Keys](./env.md).

:::warning Third-party skills
A hub skill is code and instructions from someone else. A **Safe** verdict lowers the risk but does not remove it. Read **SKILL.md** before you install.
:::

## If something goes wrong

**The page shows the loading toast and an empty list.** The skills or toolsets could not be loaded. Reload the page.

**No skills found. Skills are loaded from ~/.janus/skills/** There are no skills installed. Install one from **Browse hub**.

**Failed to toggle &lt;name&gt;.** The setting could not be saved. Try again.

**Typing in the search box while on Toolsets shows skills.** Search always lists skills. To find a toolset, scroll the **Toolsets** view with the search box empty.

**Install log says "Installation cancelled", or the skill is not marked installed.** The install runs without a person to confirm it, so the confirmation step is cancelled. Install from a terminal instead: `janus skills install <identifier> --yes`.

**Install blocked.** The scan policy refused the skill. The log gives the reason. Do not force it unless you trust the author.

**Hub search failed or Preview failed.** The hub could not be reached. Check your connection and try again.

**Connected hubs shows an outlined Janus Index.** The central index is not reachable. Results fall back to live sources, so they may be fewer.

## Related

- [Skills](../features/skills.md)
- [Tools and toolsets](../features/tools.md)
- [Learning](./learning.md)
- [Keys](./env.md)
- [Security](../security.md)
