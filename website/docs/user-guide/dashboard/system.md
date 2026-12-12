---
title: "System"
description: "Check the host, update Janus, control the gateway, manage memory files, pooled keys, checkpoints and shell hooks, and run maintenance tasks."
---
# System

This page is the control panel for the machine and install Janus runs on. Use it to see host facts, update Janus, start or stop the gateway, run health checks, make a backup, and clean up.

## What you see

The page is a stack of sections. Tasks that run in the background open a live log at the top of the page. It shows the task name, a **running** badge, then **done** or `exit N`. Use the **Close log** button to hide it.

- **Host**: OS, architecture, host name, Python, the Janus version, CPU, memory, disk, uptime and load. A badge next to the version says **latest**, **N behind** or **update available**. Buttons: **Check for updates** and, when an update can be applied, **Update now**.
- **Skill curator**: a badge (**active**, **paused** or **disabled**), how often it runs, and when it last ran. Buttons: **Pause** or **Resume**, and **Run now**.
- **Gateway**: **running** or **stopped**, its state and process id. Buttons: **Start**, **Restart**, **Stop**.
- **Memory**: the external memory provider, a link **Change in Plugins**, the sizes of `MEMORY.md` and `USER.md`, and the reset buttons.
- **Credential pool**: a form to add a pooled API key, and the list of pooled keys.
- **Operations**: maintenance buttons, **Share debug report**, and **Restore from backup archive**.
- **Checkpoints**: how many entries there are, their size, and **Prune**.
- **Shell hooks**: the configured hooks and a **New hook** button.

## Common tasks

### Check for and install an update

1. Click **Check for updates**. The result shows as a message and as a badge.
2. If an update is available, click **Update now**.
3. Confirm "Update Janus?". The log shows `janus-update` as it runs.

The gateway restarts when the update ends. If the page shows a command instead of a button, run that command yourself. This happens for installs that cannot update in place, such as Docker.

### Start, stop or restart the gateway

1. Click **Start**, **Restart** or **Stop**.
2. Watch the log. The status refreshes after about 3 seconds.

**Start** is off while it runs. **Stop** is off while it is stopped.

### Pause the skill curator

Click **Pause**. Click **Resume** to turn it back on. **Run now** starts one review right away.

### Add a pooled API key

1. In **Credential pool**, enter the **Provider**, for example `openrouter`.
2. Enter the **API key**. The box hides what you type.
3. Optional: enter a **Label**. The default is "key #N".
4. Click **Add key**.

Keys for one provider are used in turn, so one key's limits do not stop you. To remove one, click **Remove credential** on its row and confirm.

### Run a health check

Click **Run doctor** for a general check, or **Security audit** for a security check. The results appear in the log.

### Make a backup

1. Click **Create backup**.
2. Read the log for the file name. The zip file goes to your home folder as `janus-backup-<date>.zip`.

### Share a debug report

1. Leave **Redact credential-shaped tokens before upload (recommended)** on.
2. Click **Generate share link**.
3. Copy the links with the copy button next to each one, or **Copy all**.

The report is uploaded to a public paste service and deleted after 6 hours.

### Restore a backup

1. Enter the path of the zip in **Restore from backup archive**. The file must be on the machine that runs the dashboard.
2. Click **Import**.
3. Read the dialog and click **Replace and restore**. Watch the log.

### Reset memory files

1. Click **Reset MEMORY.md**, **Reset USER.md** or **Reset all**.
2. Confirm "Reset memory". The message lists which files were deleted.

### Add a shell hook

1. Click **New hook**.
2. Choose the **Event**.
3. Enter the **Command (absolute path)**.
4. Optional: set a **Matcher (optional)** and a **Timeout (s)**.
5. Keep **Approve now** on if the hook should run. If you turn it off, the hook stays listed as **not approved** and does nothing.
6. Click **Create hook**.

To remove a hook, click **Remove hook** on its row and confirm.

### Prune checkpoints

Click **Prune** and confirm. See the notes below for what it removes.

## Good to know

- The other buttons start `janus` commands in the background: doctor, security audit, backup, import, skills update, prompt size, support dump and config migrate. They return at once. The log shows the result.
- **Update skills** updates skills from the hub. **Prompt size** shows how large the prompt is. **Support dump** collects system info. **Migrate config** updates `config.yaml` to the current format.
- Resetting memory deletes the files for the profile the dashboard runs as. An external memory provider is not touched. This cannot be undone.
- **Prune** on checkpoints removes entries for folders that no longer exist or that were not used for 7 days. Then it trims the rest to 500 MB. Newer rollback points are kept.
- A new hook is saved in `config.yaml` and takes effect after the next gateway or session restart. Shell hooks run any command on this machine. Only add scripts you trust.
- A backup holds your whole `~/.janus` folder, including keys in `.env`. Keep the zip safe.
- Debug share is the only task here that sends data off your machine. Check what **redacted** says on the result.
- The CPU, memory and disk lines need the `psutil` extra. Without it the page says so.

:::warning Restore can overwrite your setup
**Import** restores a zip into `~/.janus`. Files that exist are replaced, including `config.yaml` and the keys in `.env`, and this cannot be undone. Click **Create backup** first if you may want the current ones back. Restart the gateway afterwards.
:::

## If something goes wrong

**The page shows only a spinner.** Wait a moment, then reload. The page loads many parts at once. A part that fails to load stays empty.

**"Gateway start failed", "Update failed" or "... failed".** The task could not start. The reason follows the message.

**"Updates don't apply inside Docker".** Pull the new image instead.

**The log shows `exit 1`.** The task ran and failed. Read the lines in the log for the reason.

**"Archive not found".** The path you gave to **Restore from backup archive** is not a file on the machine that runs the dashboard.

**"Provider and API key required".** Fill in both boxes before you click **Add key**.

**"Command is required".** The hook needs a command.

**"Debug share failed".** The upload did not work, for example because you are offline. Try again later.

**"Some logs failed to upload".** The main report went up, but some logs did not. The names are listed.

**"Couldn't copy to clipboard".** The browser blocked it. Select the link and copy it by hand.

**A hook shows "not executable".** The file is missing or has no run permission.

## Related

- [Checkpoints and rollback](../checkpoints-and-rollback.md)
- [Hooks](../features/hooks.md)
- [Credential pools](../features/credential-pools.md)
- [Curator](../features/curator.md)
- [Security](../security.md)
