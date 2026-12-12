---
title: "Chat"
description: "Talk to Janus in the browser, using the same terminal interface as janus --tui."
---
# Chat

Chat runs the Janus terminal interface inside your browser. Use it when you want a normal conversation with the agent without leaving the dashboard.

## What you see

- **The terminal:** the large dark area. It is the real `janus --tui` interface, so what you type there, including slash commands, works as it does in the terminal.
- **Copy last response:** a small button in the bottom right corner of the terminal. On very narrow screens only its icon shows.
- **Side panel (wide screens):**
  - **model:** the model new chats start with (see Change the model), with a small status badge (**idle**, **connecting**, **live**, **closed** or **error**).
  - **tools:** the tool calls the agent is making, each with its status. It shows the latest 20. Until the agent uses a tool it says **no tool calls yet**.
- **On narrow screens** (under 1024 px) the side panel is hidden. Use the **Model & tools** button in the page header to slide it in, and **Close model and tools** to hide it.

## Common tasks

### Start a conversation

1. Open Chat. The terminal starts by itself.
2. Click inside the terminal and type your message.
3. Press Enter.

### Continue an older conversation

1. Open [Sessions](./sessions.md).
2. Open the row's actions and click **Resume in Chat**.

Chat restarts the terminal and continues that session. Opening `/chat?resume=<session id>` does the same.

### Change the model

To change the model of the chat you are in, type `/model` in the terminal.

To change it for new chats, use the side panel:

1. Wait until the badge in the side panel says **live**. The model name is a button only then.
2. Click the model name. The **Switch Model** window opens.
3. Type in **Filter providers and models...**. The left column lists providers you are signed in to. The right column lists their models.
4. Click a provider, then a model. Double-click a model to switch at once.
5. Tick **Persist globally (otherwise this session only)**. Without it the change has no effect on your chats, because the side panel has a session of its own.
6. Click **Switch**. **Cancel** or Esc closes the window.

In the terminal, `/model <model> --provider <provider>` does the same without the window. Add `--global` to make it your default.

### Copy text

- **Copy the last answer:** click **Copy last response**. The button says **copied** for a moment. It types `/copy` for you, so it copies the answer as Markdown.
- **Copy selected text:** select it with the mouse, then press Cmd+C on macOS or Ctrl+Shift+C elsewhere. Without a selection, those keys go to the terminal.
- **Paste:** Cmd+V on macOS, Ctrl+Shift+V elsewhere.
- **Select when the app grabs the mouse:** hold Option (macOS) or Alt and drag. Right-click selects the word under the pointer.
- Plain Ctrl+C is not copy. It goes to the terminal as an interrupt.

### Scroll back

Use the mouse wheel. The terminal keeps the last 5000 lines.

## Good to know

- **The chat lives as long as the page.** Moving to other dashboard pages keeps it running. Reloading the browser tab starts a fresh chat, and the old terminal process ends.
- **The side panel has its own connection and its own session.** If it fails, the terminal keeps working. The model it names is not always the one the terminal uses.
- **Persist globally** writes the model to your configuration as the default for new sessions. See [Models](./models.md).
- **Mouse reports are blocked.** The browser chat does not pass mouse clicks to the terminal app, so wheel scrolling stays smooth. Keyboard input and paste work normally.
- **Windows:** the embedded terminal needs a POSIX terminal. On native Windows it shows a message to use WSL2. The rest of the dashboard works. See [Windows WSL quickstart](../windows-wsl-quickstart.md).
- **Gated dashboards:** if you sign in to the dashboard with a login, the chat uses a short-lived ticket instead of the page token. You do not need to do anything.

## If something goes wrong

**Session token unavailable. Open this page through `janus dashboard`, not directly.**
The page was opened without the dashboard's token. Start the dashboard with `janus dashboard` and open the link it prints.

**Auth failed. Reload the page to refresh the session token.**
Your login or token is out of date. Reload the page. The message can include a reason in parentheses.

**Refused: request host/origin doesn't match the dashboard.**
You reached the dashboard under a different host name than the server expects. Use the address `janus dashboard` printed.

**Refused: your client isn't permitted (server bound to localhost only).**
The server only accepts connections from the same computer. See [Security](../security.md).

**Embedded chat is disabled on this server (start it with --tui).**
The server refused the chat connection.

**Chat unavailable: ... or Chat failed to start: ...**
The terminal process could not start. A common cause is that Node.js or npm is missing, or the terminal interface is not built. Read the red text in the terminal, and check [Logs](./logs.md).

**[session ended (code N)]**
The connection closed. Reload the page to start again.

**events feed disconnected, tool calls may not appear**
The side panel lost its tool feed. Click **reconnect**. This also clears the tool list.

**events feed rejected (4401 or 4403), reload the page**
Same cause as the auth messages above. Reload.

**The model badge says error or closed**
Click **reconnect** in the red box under the model card. The model name button stays off until the badge says **live**.

**A red credential warning in the side panel**
The current provider has no usable credentials. Add them in [Keys](./env.md).

## Related

- [Sessions](./sessions.md)
- [Models](./models.md)
- [Terminal UI](../tui.md)
- [Slash commands](../../reference/slash-commands.md)
- [Logs](./logs.md)
