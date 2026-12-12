---
title: "Profiles"
description: "Create, edit, switch and delete separate Janus setups, each with its own config, keys, memory and skills."
---
# Profiles

A profile is a separate Janus setup with its own config, keys, memories, sessions and skills. Use this page to create profiles, change their model, description or personality, and pick which one the command line uses next.

## What you see

- A **Create** button in the page header.
- A banner with **Active profile** and its name. If the dashboard runs as a different profile, that name appears next to it in brackets.
- A heading **Profiles** with the number of profiles.
- One card per profile. Each card shows:
  - The name and badges: **active**, **default**, **alias**, **env** (the profile has its own `.env` file), and a distribution name with version if the profile came from one.
  - **Gateway running** or **Gateway stopped**.
  - The description, or "No description". A **review** badge means the text was auto-generated and not yet confirmed by you.
  - **Model** (with provider), **Skills** (a count), and the folder path.
  - An **Actions** button (three dots) with the menu for that profile.

If there are none, the page says "No profiles found."

## Common tasks

### Create a profile

1. Click **Create**.
2. Enter a **Name**. Use lowercase letters, digits, `_` and `-`. It must start with a letter or digit and can be up to 64 characters. You cannot use `default`.
3. Optional: write a **Description (optional)**.
4. Optional: pick a **Model (optional)**. The default choice is "Inherit from clone / default".
5. Open the options under **Advanced options** if you need them (see below).
6. Click **Create**.

The new profile appears in the list. If it could not save the model, a message says so and you can set the model later with **Change model**.

The options:

- **Clone config from default profile** is on by default. It copies `config.yaml`, `.env`, `SOUL.md`, your skills and the two memory files `MEMORY.md` and `USER.md`.
- **Clone everything (memories, sessions, skills, state)** copies the whole default profile. It turns off the option above.
- **Don't seed bundled skills** makes an empty profile. It is only available when neither clone option is on.

### Switch the active profile

1. Click **Actions** on the card.
2. Click **Set as active**. The item is hidden on the profile that is already active.

A message "Active profile set" confirms it. This changes the profile the command line and new gateways use. It does not move the dashboard you are looking at.

### Change a profile's model

1. Click **Actions**, then **Change model**.
2. Pick a model from the list. Each entry shows the provider and the model.
3. Click **Save**.

The list only has models from providers that have a key. If the list is empty, add a key on the [Keys](./env.md) page first.

### Edit the description

1. Click **Actions**, then **Edit description**.
2. Type a description, or click **Auto-generate** to have Janus write one.
3. Click **Save**.

The description says what the profile is good at. Janus uses it to route [kanban](../features/kanban.md) tasks by role. Saving an empty text clears it. A description you save yourself loses the **review** badge.

### Edit the personality (SOUL.md)

1. Click **Actions**, then **Edit SOUL.md**.
2. Change the text. It is the profile's personality and system prompt.
3. Click **Save**.

### Copy the setup command

Click **Actions**, then **Copy CLI command**. It copies `janus setup` for the default profile, or `<name> setup` for another one. Run it in a terminal to set up that profile.

### Rename a profile

1. Click **Actions**, then **Rename**.
2. Type the new name and click **Save**, or press Enter. **Cancel** or Escape backs out.

### Delete a profile

1. Click **Actions**, then **Delete**.
2. Read the dialog "Delete profile?" and confirm.

## Good to know

- The default profile cannot be renamed or deleted. Those menu items are not shown for it.
- Deleting is permanent. It removes config, keys, memories, sessions, skills and cron jobs of that profile.
- If the profile's gateway is running, the delete dialog warns that it will be stopped. Renaming a profile with a running gateway also stops that gateway.
- **Set as active** does not retarget a running dashboard or gateway. It only affects what starts next.
- Changing a model writes to that profile's own `config.yaml`. A session that is already running keeps its model; start a new session to use the change.
- Creating a named profile also tries to add a command with the profile's name, such as `coder`, in `~/.local/bin`. If that name is already taken, no command is made and the **alias** badge is missing.
- The **env** badge only shows that a `.env` file exists. The keys inside are not shown here.

## If something goes wrong

**"Name is required" or "Invalid profile name".** The name is empty or breaks the rule above. Use lowercase letters, digits, `_` and `-`.

**A message says the profile already exists.** Pick another name.

**"Could not generate description".** Auto-generate failed. The reason follows the message, for example no model is set up for the helper. Write the description by hand, or fix the helper model in [Config](./config.md) and try again.

**"Could not copy".** The browser blocked the clipboard. The command is shown in the message, so copy it from there.

**The model list is empty.** No provider has a key yet. Add one on [Keys](./env.md) or sign in there.

## Related

- [Profiles (concepts and CLI)](../profiles.md)
- [Multi-profile gateways](../multi-profile-gateways.md)
- [Models](./models.md)
- [Keys](./env.md)
- [Config](./config.md)
