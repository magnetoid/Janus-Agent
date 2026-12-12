---
title: "Plugins"
description: "Install, enable, update and remove Janus plugins, and choose the memory provider and context engine."
---
# Plugins

Plugins add tools, memory backends and dashboard pages to Janus. Use this page to install one from Git, switch it on or off, keep it up to date, or pick which memory provider and context engine Janus uses.

## What you see

- An icon button next to the title, **Rescan dashboard extensions**.
- **Runtime provider plugins**: two lists, **Memory provider** and **Context engine**, and a **Save** button.
- **Install from GitHub / Git URL**: a **Git URL or owner/repo** box, two switches (**Force reinstall (delete existing folder first)** and **Enable after install**), and **Install**.
- **Installed plugins**: one card per plugin. See below.
- **Dashboard-only extensions (no agent plugin.yaml match)**: shown only when such extensions exist. Each has an **Open** link.

A plugin card shows:

- The name, **Source** (bundled, user or git), the version, and a status badge: enabled, disabled or inactive.
- **Auth required**, with a command to run, when a tool of the plugin needs to sign in.
- The description, and "Dashboard slots" if it adds some.
- "No dashboard tab" when it has no page.
- Buttons: **Enable** or **Disable**, **Open**, **Git pull**, **Hide from sidebar** or **Show in sidebar**, and a trash icon to remove.

Which buttons appear depends on the plugin. Bundled plugins cannot be updated or removed here.

## Common tasks

### Install a plugin

1. Enter `owner/repo` or a full `https://` or `git@` URL.
2. Leave **Enable after install** on if you want to use it now.
3. Select **Install**.
4. If a message lists missing keys, add them on the [Keys](./env.md) page.

### Turn a plugin on or off

Select **Enable** or **Disable** on its card.

### Update a plugin

Select **Git pull**. It shows only for plugins installed from Git.

### Remove a plugin

1. Select the trash icon on the card.
2. In the "Remove this plugin from ~/.janus/plugins/?" dialog, select **Delete**.

### Choose the memory provider or context engine

1. Pick a **Memory provider**. "(built-in / default)" is the standard one.
2. Pick a **Context engine**. The default is **compressor**.
3. Select **Save**. A new session is needed.

### Hide a plugin page from the sidebar

Select **Hide from sidebar**. Use **Show in sidebar** to bring it back.

### Pick up files you added by hand

Select **Rescan dashboard extensions**. A toast shows how many were found.

## Good to know

- Plugins run code on your computer with your permissions. Install only plugins you trust.
- User and Git plugins live in `~/.janus/plugins/`. Only these can be removed here. Removing deletes the folder and cannot be undone.
- **Force reinstall** deletes the existing folder first.
- Provider choices are saved to `config.yaml` (`memory.provider` and `context.engine`) and apply to new sessions.
- Enable, disable and hide are saved to `config.yaml`. The page does not say when a running session sees an enable or disable, so start a new session to be sure.
- An **inactive** plugin is neither enabled nor disabled yet.
- Hiding only removes the sidebar entry. The plugin keeps working.

## If something goes wrong

**"Use owner/repo shorthand or a full https:// or git@ clone URL."** The Git URL box was empty or not valid.

**"Insecure URL scheme; prefer https:// or git@ ..."** You used `http://` or `file://`. The install still ran. Prefer `https://`.

**"Set these in Keys before the plugin can run:"** The plugin needs environment variables. Add them on [Keys](./env.md).

**"Plugin '...' already exists."** Turn on **Force reinstall** and install again, or use **Git pull**.

**"git is not installed or not in PATH."** Install Git, then try again.

**"Git clone timed out after 60 seconds."** The download was too slow. Try again.

**"Git clone failed".** The message shows Git's reason. Check the address and your access to the repository.

**"Auth required" on a card.** Run the command shown on the card in a terminal.

**"Bundled plugins cannot be removed from the dashboard."** Use **Disable** instead.

**A new dashboard page is missing from the sidebar.** Select **Rescan dashboard extensions**.

## Related

- [Plugins](../features/plugins.md)
- [Built-in plugins](../features/built-in-plugins.md)
- [Memory providers](../features/memory-providers.md)
- [Keys](./env.md)
