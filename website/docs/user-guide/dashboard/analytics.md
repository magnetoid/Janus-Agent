---
title: "Analytics"
description: "A local estimate of token use, sessions and skill use over the last 7, 30 or 90 days."
---
# Analytics

This page charts how much Janus has been used over a period. Use it to spot busy days, see which models you use most, and see which skills the agent loads. The numbers are a rough local estimate, not a bill.

## What you see

- **Off by default.** Until you turn it on, the page is not in the sidebar, and its address (`/analytics`) shows a card titled **Token analytics hidden**. See the first task below.
- **Period switch:** **7d**, **30d** or **90d** (default 30d), and a refresh button, **Refresh**, next to the page title.
- **Totals:** **Total Tokens**, **Input**, **Output**, **Total Sessions** (with the average per day), and **API Calls**.
- **Daily Token Usage:** a bar per day, split into input and output. Hover a bar to see that day's **Input**, **Output** and **Total**.
- **Daily Breakdown:** a table with **Date**, **Sessions**, **Input** and **Output**.
- **Per-Model Breakdown:** a table with **Model**, **Sessions** and **Tokens** (input / output).
- **Top Skills:** a table with **Skill**, **Agent Loaded**, **Agent Managed**, **Total** and **Last Used**.

Token numbers are shortened: `1.5K` is 1,500 and `2.3M` is 2,300,000.

## Common tasks

### Turn the analytics on

1. Open [Config](./config.md).
2. Find `dashboard.show_token_analytics` and set it to `true`.
3. Save, then reload the browser tab. **Analytics** appears in the sidebar.

### Change the time range

Click **7d**, **30d** or **90d**. The page loads the new range at once.

### Sort a table

Click a column heading. Click it again to flip between high to low and low to high. Rows with no value always go last.

### Refresh the numbers

Click **Refresh**. The page does not update by itself.

### See which skills the agent uses

Read **Top Skills**. **Agent Loaded** counts how often the agent opened a skill. **Agent Managed** counts how often it created or changed one. Both are the agent's own actions, not yours. The table starts sorted by **Total**.

## Good to know

- **These are lower-bound estimates.** They count only successful answers from the main agent that report usage. They leave out helper calls (context compression, titles, vision, session search, web extract, smart approvals, MCP routing, plugin calls), retries, and fallback attempts. Cache writes are missing too. On some models the real bill can be many times larger. Use your provider's dashboard for real usage and cost.
- **Days follow when a session started.** A long session that began yesterday counts fully on yesterday's bar.
- **Sessions per day** is the total divided by the period length (7, 30 or 90), not by the days that had activity.
- **API Calls** falls back to the sum of the daily session counts when the server sends no call count.
- The page reads the setting each time it opens. No restart is needed.
- The setting is stored in `~/.janus/config.yaml`.

## If something goes wrong

**Token analytics hidden**
This is the default. Turn it on as described above.

**No usage data for this period**
There are no sessions in the chosen range. Start a session, or pick a longer period. The page also says **Start a session to see analytics here**.

**A red error message in the middle of the page**
The server could not return the data. Click **Refresh**. If it keeps failing, check [Logs](./logs.md).

**The setting is true but the page still says hidden**
Reload the page, because it reads your configuration when it opens. If it still says hidden, the dashboard may be using a different profile than the one you edited. See [Profiles](./profiles.md).

## Related

- [Sessions](./sessions.md)
- [Config](./config.md)
- [Logs](./logs.md)
- [Profiles](./profiles.md)
