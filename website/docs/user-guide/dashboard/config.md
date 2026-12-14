---
title: "Config"
description: "Edit your Janus settings as a form or as raw YAML, with search, reset, export and import."
---
# Config

This page edits `~/.janus/config.yaml` for the profile the dashboard is running as. Use it to change settings without opening the file. You can work in a form or in raw YAML.

## What you see

- The path of the config file at the top.
- Icon buttons: **Export config as JSON**, **Import config from JSON**, and a reset button (its name says what it resets, for example "Reset General to defaults").
- A **YAML** button that switches to raw YAML. In YAML mode it reads **Form** and takes you back.
- A **Save** button.
- A search box in the page header.
- A **Sections** list on the left with a count of fields next to each name. On a narrow screen it becomes a row you scroll sideways.
- The fields of the chosen section. Each field shows its name, its full key path such as `agent.max_turns`, and a short description.

Field types you will meet:

- A switch for on and off values.
- A drop-down list for fixed choices.
- A number box. If you clear it, the value becomes 0.
- A text box, or a larger text area for long text.
- A box for lists. Type values separated by commas.
- A framed group for nested settings, with one box per inner item.

## Common tasks

### Change one setting

1. Pick a section in **Sections**, or search for the setting.
2. Change the field.
3. Click **Save**. A message "Configuration saved" appears.

Nothing is written until you click **Save**.

### Find a setting

1. Type in the search box. It matches the key, the name, the section and the description.
2. Read the **Search Results**. They are grouped by section and show how many fields matched.
3. Click the **Clear** button in the box, or click a section, to leave search.

If nothing matches, the page says `No fields match "..."`.

### Turn on a feature that is off by default

Some features wait for you to switch them on. Two examples:

- **Reuse the scripts Janus writes.** In the **Scripts** section, switch on **Library**. See [Script library](../features/script-library.md).
- **Check that work is really done.** In the **Completion** section, set **Mode** to `advise` or `enforce`. See [Checked work](../features/checked-work.md).

Click **Save**, then start a new session.

### Reset a section to defaults

1. Open the section, or search so that only the fields you want are shown.
2. Click the reset button.
3. Confirm "Reset all ... settings to their defaults?".
4. Review the form and click **Save**.

Reset only changes the form. The file is not touched until you save. It only covers the section you see, or the search results if you are searching.

### Edit raw YAML

1. Click **YAML**.
2. Edit the text under **Raw YAML Configuration**.
3. Click **Save**. A message "YAML config saved" appears and the form reloads.

### Back up or move your settings

1. Click **Export config as JSON**. The browser downloads `janus-config.json`.
2. To load a file, click **Import config from JSON** and choose it.
3. Read the message that says the config was imported and needs review, check the form, and click **Save**.

## Good to know

- Saving writes the whole file again. Comments you typed into `config.yaml` are not kept.
- Import replaces everything in the form with the file's content. Nothing is saved until you click **Save**.
- The form switch and the YAML view are separate. Unsaved form changes are not in the YAML text, and the other way round. Save one before you switch.
- The field `model` shows only the model name. Other model settings (provider, base URL) are kept when you save. The field for context length uses 0 for "detect it automatically".
- A new session uses what you saved. A running CLI session keeps the values it started with.
- A running gateway reads some keys on the next message: `model.context_length` and `compression.*`. For other settings, restart the gateway or start a new session. This follows the notes in [Configuration](../configuration.md).
- Keys and tokens do not live here. Use [Keys](./env.md) for those.
- Sections shown in a fixed order come first. Any other sections follow in alphabetical order, with a plain capitalised name.

## If something goes wrong

**The page shows only a spinner.** The config or its schema could not be loaded. Reload the page. Check that the dashboard process is still running.

**"Failed to save" or "Failed to save YAML".** The server refused the change. The reason follows the message. For YAML, the text must be a mapping, and an error "Invalid YAML" points to the syntax problem.

**"Invalid JSON file".** The imported file is not valid JSON. Export a fresh file to see the right shape.

**"Failed to load raw config".** The YAML text could not be read. Switch back to **Form** and try again.

**Save says it worked but the file did not change.** If Janus runs in a managed setup such as Nix, the config is not writable from here. Change it through that system.

## Related

- [Configuration](../configuration.md)
- [More settings](../../reference/settings.md)
- [Keys](./env.md)
- [Models](./models.md)
- [Security](../security.md)
- [Profiles](./profiles.md)
