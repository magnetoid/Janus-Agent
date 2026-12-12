---
title: "Logs"
description: "Read the Janus log files and filter them by level and component, with optional live refresh."
---
# Logs

This page shows the end of Janus's log files. Use it to find out why something failed, for example a gateway that will not connect or a job that did not run.

## What you see

- **File:** which log to read: **agent**, **errors** or **gateway**.
- **Level:** **all**, **DEBUG**, **INFO**, **WARNING** or **ERROR**.
- **Component:** **all**, **gateway**, **agent**, **tools**, **cli** or **cron**.
- **Lines:** how many lines to load: **50**, **100**, **200** or **500**.
- **Refresh** (next to the page title) and the **Auto-refresh** switch (top right). While the switch is on, a **Live** badge shows.
- **The log box:** titled with the file name, for example `agent.log`. Lines are colored: red for errors, yellow for warnings, dim for debug.

## Common tasks

### Find out why something failed

1. Choose **errors** in **File**. It holds only warnings and errors, so it is the quickest place to look.
2. Look at the newest lines at the bottom. The page scrolls there for you.
3. If the cause is not clear, switch to **agent** for the full story around that time.

### See only one part of the system

1. Pick a **Component**. For example, **gateway** shows messaging and plugin lines, **tools** shows tool lines, and **cron** shows scheduled job lines.
2. Pick a **Level** to hide noise. The level is a minimum: **WARNING** shows warnings and errors.

### Watch the log live

Turn on **Auto-refresh**. The page reloads the log every 5 seconds. Turn it off when you want to read in peace.

### Read more history

Pick **500** in **Lines**.

## Good to know

- **Where the files are:** `~/.janus/logs/` as `agent.log`, `errors.log` and `gateway.log`. The same files are available in the terminal with `janus logs`, `janus logs errors` and `janus logs gateway`. Add `--level`, `--component` or `-f` to filter or follow.
- **What each file holds:** `agent.log` is the main log (INFO and above). `errors.log` is WARNING and above. `gateway.log` has gateway events only, and it exists only after the gateway has run.
- **The newest lines only.** The server returns at most 500 lines. With a level or component filter, it looks through the latest few thousand lines and keeps the matches. Older matches are not shown.
- **Lines with no level** (for example the lines of an error trace) are kept when you filter by level.
- **Colors come from words.** A line is red if it contains ERROR, CRITICAL or FATAL anywhere, even inside a message.
- **Auto-refresh jumps to the bottom.** Every reload scrolls to the newest line, so turn it off if you are reading older lines.
- **The page is read only.** You cannot clear or download logs here.
- Log files rotate when they get large, so the oldest lines are removed over time.

## If something goes wrong

**No log lines found**
The file does not exist yet or nothing matches your filters. Set **Level** and **Component** to **all**, and try the **agent** file. `gateway.log` appears only after the gateway has run.

**A red message above the log box**
The server refused the request or could not read the file. Click **Refresh**. If it stays, check that the dashboard is still running.

**I see old lines but not the newest**
Turn on **Auto-refresh**, or click **Refresh**. The page does not follow the file by itself.

**The gui or desktop log is missing from the list**
The page offers only **agent**, **errors** and **gateway**. Use `janus logs gui` or `janus logs desktop` in the terminal for those.

## Related

- [Sessions](./sessions.md)
- [Channels](./channels.md)
- [Cron](./cron.md)
- [System](./system.md)
- [Web dashboard](../features/web-dashboard.md)
