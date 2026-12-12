---
title: "MCP"
description: "Add MCP servers that give Janus extra tools, test them, and install ready-made ones from the catalog."
---
# MCP

MCP servers give Janus extra tools, such as access to a database or a web service. Use this page to add a server, check that it works, turn it off, or install one from the catalog.

## What you see

- An **Add Server** button at the top right.
- **Your MCP servers (n)**: one card per server. Each shows the name, a transport badge (**http** or **stdio**), a **disabled** badge when it is off, the URL or command, and the number of env vars.
- Three buttons on each card: **Enable** or **Disable**, **Test connection** (a lightning icon) and **Delete** (a trash icon).
- After a test, the card lists the tool names, "Connected" with no tools, or a red error.
- **Catalog (n)**: ready-made servers with a name, transport, source (for example **official**), a description, and **Install**. Installed ones show **Installed**.
- Yellow lines under a catalog entry are warnings about that entry.
- Empty states: "No MCP servers configured." and "No catalog entries available."

## Common tasks

### Add a server by URL

1. Select **Add Server**.
2. Enter a **Name**, for example `my-server`.
3. Leave **Transport** on **HTTP/SSE** and enter the **URL**.
4. Add **Environment (KEY=VALUE per line)** if needed.
5. Select **Add**.

### Add a server that runs a command

1. Select **Add Server** and enter a **Name**.
2. Set **Transport** to **stdio**.
3. Enter the **Command**, for example `npx`.
4. Enter **Args** separated by spaces or commas, for example `-y @modelcontextprotocol/server-foo`.
5. Add environment lines such as `API_KEY=secret`, one per line.
6. Select **Add**.

### Check that a server works

Select **Test connection** on its card. Janus connects, lists the tools, and disconnects. A toast shows the number of tools.

### Install a server from the catalog

1. Find it under **Catalog** and select **Install**.
2. If it needs keys, fill in the fields in the **Install** dialog (a star marks required ones) and select **Install**.
3. Entries that must be downloaded show "Installing in background…". Reload the page later to see **Installed**.

### Turn a server off or on

Select **Disable** or **Enable**. The server stays in your config.

### Remove a server

1. Select **Delete**.
2. Confirm in the **Remove MCP server** dialog.

## Good to know

- Servers are saved in the `mcp_servers` section of `~/.janus/config.yaml`.
- Enable and disable take effect on the next gateway restart. New servers and catalog installs load in a new Janus session. A running session does not change.
- Environment values you type in **Add Server** are stored in `config.yaml` as plain text. Cards show them hidden.
- Catalog keys are saved in `~/.janus/.env`.
- **Delete** removes the entry from config at once and cannot be undone. Add it again to bring it back.
- A test waits up to 30 seconds.
- This form has no option for OAuth or headers. Use `janus mcp add` with `--auth` for that. For tool selection use `janus mcp configure <name>`.

## If something goes wrong

**"Name required", "URL required" or "Command required".** Fill in the missing field.

**"Server '...' already exists".** Pick a different name, or delete the old one.

**Test shows a red error.** The server did not start or answer within 30 seconds. Check the URL, the command, and the keys, then test again.

**"Connected" with no tools.** The server runs but offers no tools.

**"Failed to install: ...".** Read the message. Missing keys and network errors are the usual causes.

**"... required" while installing.** A required key in the install dialog is empty.

**Catalog is empty.** The bundled catalog could not be read. Check the [Logs](./logs.md) page.

## Related

- [MCP features](../features/mcp.md)
- [Keys](./env.md)
- [Config](./config.md)
- [Security](../security.md)
