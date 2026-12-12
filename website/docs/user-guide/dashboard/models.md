---
title: "Models"
description: "Choose the main model and the helper models Janus uses, and see which models you used lately."
---
# Models

Use this page to choose the model Janus talks to, to set cheaper models for background jobs, and to see which models you have used in recent days.

## What you see

- Next to the title: a period switch (**7d**, **30d**, **90d**) and a **Refresh** icon button.
- **Model Settings** (with "applies to new sessions"):
  - **Main model**: the provider and model now in your config, with a **Change** button.
  - **Auxiliary tasks**: a summary such as "11 tasks · all auto" or "2 overrides · 9 auto", with a **Configure** button.
- A summary box: **Models Used** and **Total Sessions** for the period. If token analytics are on, also **Total Tokens**, **Input**, **Output** and **Est. Cost**.
- One card per model used in the period, ranked by token use (#1, #2, ...). A card shows:
  - The model name and provider.
  - A **main** badge if it is your main model, and an **aux** badge with the task name if a helper task uses it.
  - Context size ("ctx") and maximum output ("out") when known.
  - Session count, and the time it was last used.
  - Badges for **Tools**, **Vision**, **Reasoning** and the model family when known.
  - A **Use as** menu.
- With token analytics on, a card also shows a bar of Cache Read, Reasoning, Input and Output tokens, sessions, avg/session, API calls, tool calls and cost.
- Empty state: "No model usage data for this period" and "Start a session to see model data here".

## Common tasks

### Change the main model

1. In **Model Settings**, select **Change** next to **Main model**.
2. Pick a provider on the left.
3. Pick a model on the right. Type in **Filter providers and models…** to narrow both lists.
4. Select **Switch**. Double-clicking a model also switches.

### Make a model from the list your main model

1. On its card, open **Use as**.
2. Select **Main model**.

### Use a cheaper model for one helper job

1. Select **Configure** next to **Auxiliary tasks**.
2. Find the task, for example **Vision** or **Compression**, and select **Change**.
3. Pick a provider and model, then select **Switch**.

The same can be done from a card: **Use as**, then the task name. Choose **All auxiliary tasks** to set every task at once.

### Go back to automatic helpers

1. In **Auxiliary tasks**, select **Reset all to auto**.
2. Confirm **Reset all**.

### Show token and cost numbers

Turn on `dashboard.show_token_analytics` on the [Config](./config.md) page.

## Good to know

- Changes are written to `~/.janus/config.yaml` and apply to **new** sessions. A chat that is already running keeps its model. To change a running chat, use `/model` inside it.
- **auto** means "use the main model" for that helper task.
- Helper tasks: Vision, Web Extract, Compression, Skills Hub, Approval, MCP, Title Gen, Triage Specifier, Kanban Decomposer, Profile Describer and Curator.
- Helper settings stay as they are when you change the main model. If a helper is set to another provider, it keeps using it until you reset it.
- Choosing a new main model removes a manual context size override.
- Only models used in the chosen period appear as cards. To pick any model, use **Change**.
- The lists show up to 50 models per provider. Providers without a key may show a warning.
- Token and cost numbers are off by default. They leave out helper calls and retries, so they will not match your provider bill.
- Card numbers come from your local session history.

## If something goes wrong

**"no authenticated providers".** No provider has a key yet. Add one on the [Keys](./env.md) page.

**A warning at the top of the model list.** The provider is missing credentials. Add them, then try again.

**"no models match your filter" or "no models listed for this provider".** Clear the filter or pick another provider.

**"Missing provider/model" under Use as.** The card has no provider. Use **Change** instead.

**A red error under the cards.** The usage data could not load. Select **Refresh**.

**The Switch button is greyed out.** Pick both a provider and a model.

**"Failed to save model assignment".** The config file could not be written. Check the [Logs](./logs.md) page.

## Related

- [Configuring models](../configuring-models.md)
- [Keys](./env.md)
- [Analytics](./analytics.md)
- [Fallback providers](../features/fallback-providers.md)
- [Config](./config.md)
