---
title: "Sessions"
description: "Browse, search, rename, export and delete your past conversations, and jump back into one."
---
# Sessions

This page lists every conversation Janus has stored, from the terminal, the dashboard chat, messaging platforms and cron jobs. Use it to find an old conversation, read it, clean up, or continue it in Chat.

## What you see

- **Header:** a count of all sessions, and a **Prune old sessions** button.
- **Stats strip:** **Total**, **Active in store**, **Archived**, **Messages**, and one badge per source (for example `cli: 12`).
- **Alerts:** a red box if the gateway failed to start, or if a messaging platform shows **error** or **disconnected**.
- **Overview / History switch:** shown only when there are connected platforms or recent sessions. Overview is the default.
  - **Overview** shows the platforms card and the **Recent Sessions** card (the last 5 sessions that are not live). It refreshes every 5 seconds.
  - **History** shows the full list, 20 sessions per page, with a search box.
- **Session rows:** a checkbox, a source icon, the title, a **Live** badge while a session is running, the model, message and tool counts, and the time of last activity.

## Common tasks

### Find an old conversation

1. Open **History**.
2. Type in **Search message content...**. Results appear after a short pause.
3. Matches show a highlighted snippet. Words match by their start, so `nimb` finds `nimby`. Pasting a session ID also works.
4. Click **Clear** (or the X in the box) to leave the search.

Search only lists matches that are on the page you were viewing. See Good to know.

### Read a conversation

1. Click the row title. The messages open under the row.
2. Click a tool call line to see its arguments.
3. Click the row again to close it.

Tool output is limited to a scrolling box, so long output does not push the chat out of view. After a search, the first matching message is scrolled into view and marked **match**.

### Continue a conversation in Chat

1. Move the mouse over the row (or open it).
2. Click the play icon, **Resume in Chat**.

Chat opens and continues that conversation. If the session was compressed into a newer one, Chat picks up the newest part.

### Rename a session

1. Click the pencil icon, **Rename session**.
2. Type the new name in **Session title**.
3. Press Enter, or click **Save title**. Press Esc or click **Cancel rename** to stop.

### Export a session

Click the download icon, **Export session**. Your browser saves `session-<id>.json` with the session details and all its messages.

### Delete one or more sessions

1. To delete one session, click the trash icon, **Delete session**, then confirm.
2. To delete several, tick their checkboxes. Hold Shift and click a second checkbox to select the whole range between two rows.
3. In the selection bar, click **Select all on this page**, **Clear selection**, or **Delete N**, then confirm.

:::warning Deleting cannot be undone
The confirmation says it plainly: this permanently removes the conversation and all of its messages. A hand-picked selection also deletes sessions that are live or archived.
:::

### Remove empty sessions

When there are sessions with no messages, a **Delete empty (N)** button appears next to the search box. It removes only sessions that have no messages, have ended, and are not archived. It is hidden while you search.

### Prune old sessions

1. Click **Prune old sessions**.
2. Enter a number in **Older than (days)**. The default is 90.
3. Click **Prune**. A message tells you how many were removed.

## Good to know

- **Prune removes every ended session** that started more than N days ago, from any source. It also removes their saved transcript files from `~/.janus/sessions/`. Sessions that are still running are kept. The dialog text mentions archived sessions only, but the command does not check for that.
- **Use 1 or more days.** The box accepts 0, but the server refuses it and you see **Failed to prune sessions**.
- **Search and pages:** the search runs over all messages, but the list only shows matches that are on the current page of 20. While a search is active the page buttons are hidden. To look elsewhere, clear the search, go to that page, and search again.
- **Selections are cleared** when you change page, edit the search or switch between Overview and History.
- **Titles** must be unique and at most 100 characters. You cannot clear a title by saving an empty box; the edit is simply dropped.
- **Live** means the session has not ended and was active in the last 5 minutes.
- Deleting from the dashboard removes the session from the list and from search. Some saved transcript files on disk may stay until a later cleanup.
- The same data is available in the terminal with `janus sessions list`, `janus sessions export`, `janus sessions delete`, `janus sessions prune` and `janus sessions stats`.

## If something goes wrong

**No sessions yet**
There is nothing stored yet, so start a conversation. If you know sessions exist, the list request may have failed quietly. Reload the page.

**No sessions match your search**
Nothing on this page matched. Try fewer words, or search from another page (see Good to know).

**Failed to rename session**
The title may already be used by another session, or it is longer than 100 characters.

**Failed to delete session, Failed to delete selected sessions, Failed to delete empty sessions**
The server could not remove them. Reload and try again, then check [Logs](./logs.md).

**Failed to export session**
The download request was refused. Reload the page to refresh your login, then try again.

**Gateway failed to start, or a platform shows error or disconnected**
The alert shows the reason when there is one. See [Channels](./channels.md) and [Logs](./logs.md).

## Related

- [Chat](./chat.md)
- [Logs](./logs.md)
- [Sessions in the CLI](../sessions.md)
- [Dashboard overview](../features/web-dashboard.md)
