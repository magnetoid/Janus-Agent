---
title: "Using the dashboard"
description: "What each dashboard page is for, where to start, and how to find your way around."
---
# Using the dashboard

The dashboard is the browser view of your Janus install. You can talk to the agent, read what it did, set up jobs and channels, and change settings, all without a terminal. This page shows you where to start. Every page also has its own guide.

## Get help on any page

- Click the **Help** button (a question mark) at the top right, or press `?`. The guide to the page you are on opens beside it.
- The guide follows you. Go to another page and the panel shows that page's guide.
- Type in the panel's search box to look through all of the documentation.
- Click **Open in Documentation** to read the same text at full width.
- Press `Esc` or the close button to close the panel.

The `?` key does nothing while you are typing in a field or in the chat terminal, so you can still type a question mark there.

## Your first ten minutes

1. **Add a key or sign in.** Open [Keys](./env.md) and add an API key, or sign in to a provider that supports it.
2. **Choose a model.** Open [Models](./models.md) and click **Change** next to **Main model**.
3. **Say hello.** Open [Chat](./chat.md) and send a message.
4. **Connect a messaging app, if you want one.** Open [Channels](./channels.md), fill in its details and restart the gateway.
5. **Give it something to do on its own.** Open [Cron](./cron.md) and create a job, for example a summary every morning.

## What each page is for

### Work and history

| Page | Use it to |
|------|-----------|
| [Chat](./chat.md) | Talk to Janus in the browser |
| [Sessions](./sessions.md) | Find, read, export and delete past conversations |
| [Analytics](./analytics.md) | See an estimate of token use and which skills are used (off until you turn it on) |
| [Logs](./logs.md) | Find out why something failed |

### Automation

| Page | Use it to |
|------|-----------|
| [Cron](./cron.md) | Run prompts on a timetable |
| [Skills](./skills.md) | Choose which skills and tools the agent has, and install more |
| [Learning](./learning.md) | See what Janus has learned, and set goals and interests |
| [Webhooks](./webhooks.md) | Let other services start a run |

### Connections

| Page | Use it to |
|------|-----------|
| [Channels](./channels.md) | Connect Telegram, Slack, Discord and other messaging apps |
| [Pairing](./pairing.md) | Decide who may talk to your bot |
| [MCP](./mcp.md) | Add tools from MCP servers |
| [Plugins](./plugins.md) | Install and manage plugins |

### Setup

| Page | Use it to |
|------|-----------|
| [Models](./models.md) | Choose the main model and the helper models |
| [Profiles](./profiles.md) | Keep separate setups side by side |
| [Config](./config.md) | Change any setting |
| [Keys](./env.md) | Store API keys and sign in to providers |
| [System](./system.md) | Update Janus, control the gateway, make a backup |

### Help

| Page | Use it to |
|------|-----------|
| [Documentation](./docs.md) | Read and search all the documentation |

Plugins can add pages of their own to the sidebar.

## Find your way around

- **Search box in the sidebar**, or `Cmd+K` on a Mac and `Ctrl+K` elsewhere: jump to any page, search the documentation, restart the gateway, update Janus, or change the theme.
- **Gateway status** at the bottom of the sidebar: shows whether the messaging gateway is running. The three dots next to it restart the gateway or update Janus. The log of that action opens on the Sessions page.
- **Light, dark or system look**, the theme, the font and the language: at the bottom of the sidebar.
- **On a phone or a narrow window** the sidebar is behind the menu button at the top left.

## Common questions

**Where do I change...?**

| I want to change | Go to |
|------------------|-------|
| The model for new chats | [Models](./models.md) |
| The model for this chat only | Type `/model` in [Chat](./chat.md) |
| An API key | [Keys](./env.md) |
| A bot token | [Channels](./channels.md) |
| Who may message the bot | [Pairing](./pairing.md), or the allowed users in [Channels](./channels.md) |
| How often a job runs | [Cron](./cron.md) |
| Which tools the agent has | [Skills](./skills.md), then **Toolsets** |
| The assistant's personality | [Profiles](./profiles.md), then **Edit SOUL.md** |
| Anything else | [Config](./config.md), and use the search box |

**I changed something and nothing happened.**
Most settings apply to new sessions, so start a new chat. Channel settings need a gateway restart. Each guide says which applies.

**Is it safe to open the dashboard to my network?**
The dashboard can read and change your keys. By default only your own computer can reach it. Read [Authentication](../features/web-dashboard.md#authentication-gated-mode) before you change that.

## If something goes wrong

**The browser cannot open the page.**
The dashboard is not running. Start it with `janus dashboard`.

**Pages load but every request fails.**
The dashboard was restarted and this tab still uses the old session. Reload the page.

**The help panel says there is no guide to show.**
This install was made from a package, which leaves the documentation out. A source checkout has it.

**Something else.**
Look in [Logs](./logs.md) with **errors** selected, or click **Run doctor** on [System](./system.md).

## Related

- [Run and secure the dashboard](../features/web-dashboard.md)
- [Extend the dashboard](../features/extending-the-dashboard.md)
- [Janus Desktop](../desktop.md)
