---
title: "Webhooks"
description: "Create webhook subscriptions so outside services such as GitHub can trigger Janus, and turn them on or off."
---
# Webhooks

A webhook lets another service call Janus when something happens, for example a new GitHub issue. Janus checks the call, turns it into a prompt, and runs the agent or forwards the message. Use this page to create and manage these subscriptions.

## What you see

- A **New subscription** button at the top right. It is disabled while the webhook platform is off.
- A warning card, **Webhook platform disabled**, when the platform is not turned on.
- A list titled **Subscriptions (N)**. Each card shows the name, a badge for where it delivers, and the badges **deliver only** and **disabled** when they apply.
- The events it accepts as badges, or **(all)**. Below that, the webhook URL with a **Copy** icon.
- **Disable** or **Enable**, and a **Delete** icon, on each card.
- When there are none: **No webhook subscriptions yet.**

## Common tasks

### Create a subscription

1. Click **New subscription**.
2. Fill in **Name**. Use letters, digits, hyphens and underscores. Capitals become lowercase and spaces become hyphens.
3. Optionally fill in **Description** and **Events**. For **Events**, type event names separated by commas. Leave it empty to accept all events.
4. Choose **Deliver to**: **Log**, **Telegram**, **Discord**, **Slack**, **Email** or **GitHub comment**.
5. In **Prompt**, say what the agent should do. You can insert values from the incoming data with braces, for example `{issue.title}`. `{__raw__}` inserts the whole payload.
6. Click **Create**.
7. Copy the **Webhook URL** and the **Secret (shown once)** with the **Copy** icons. Then click **Done**.
8. In the other service, set the URL as the target and the secret as the signing secret.

### Forward a message without the agent

1. Tick **Skip the agent, deliver payload directly** next to **Deliver only**.
2. Choose a real target in **Deliver to**. **Log** does not work with this option.
3. Click **Create**. The prompt text is sent as the message, with no AI cost.

### Stop a webhook for a while

1. Click **Disable** on the card. The card dims and shows **disabled**.
2. Click **Enable** to turn it on again.

### Remove a webhook

1. Click the **Delete** icon.
2. Confirm in the **Delete webhook** dialog.

### Change a webhook

There is no edit button. Delete it and create it again. The URL stays the same if you use the same name, but the secret changes, so update the secret in the other service.

## Good to know

- Subscriptions are saved in `~/.janus/webhook_subscriptions.json`. The file is readable only by you, because it holds the secrets.
- Changes apply at once. The gateway reloads the file on each request, so you do not need a restart.
- Webhooks are received by the messaging gateway. If it is not running, nothing arrives.
- The secret is shown once. The page cannot show it again. If you lose it, delete the subscription and create a new one.
- A call must be signed with the secret. Janus accepts the GitHub, GitLab, Svix and Standard Webhooks signatures, and a generic `X-Webhook-Signature` header. Unsigned or wrongly signed calls are rejected.
- Event names come from the `X-GitHub-Event` or `X-GitLab-Event` header, or from `event_type` or `type` in the data. An event that is not in your list is ignored, not rejected.
- Each route accepts up to 30 calls a minute and bodies up to 1 MB by default.
- Payload values put into the prompt are marked as untrusted content so a crafted payload cannot give orders to the agent.
- The URL on the card uses `localhost` and the webhook port (8644 unless you changed it). An outside service needs a public address that reaches this port. Set that up yourself.
- This page lists only subscriptions made here or with `janus webhook subscribe`. Routes written by hand in `config.yaml` are not shown.

:::warning Keep the secret private
Anyone with the secret can send events to your agent. Do not paste it into chats or commit it to a repository.
:::

## If something goes wrong

**New subscription is disabled.** The webhook platform is off. Run `janus gateway setup` and enable the webhook platform, then reload this page.

**Webhook platform is not enabled.** The same cause, shown when you try to create one.

**Invalid name.** Use lowercase letters, digits, hyphens and underscores, and start with a letter or digit.

**Direct delivery requires a real target.** You ticked deliver only with **Log**. Pick another **Deliver to**.

**Name required.** Fill in **Name**.

**Failed to load webhooks.** The page could not reach the backend. Reload.

**The service says 401 Invalid signature.** The secret in the other service does not match. Paste the secret again.

**The service says 403 Route disabled.** Click **Enable** on the card.

**The service says 413 or 429.** The body is too large (413), or too many calls came in a minute (429).

**A call returns "ignored".** Its event name is not in **Events**. Add it or clear the field.

**Nothing arrives in Telegram, Discord, Slack or Email.** The target platform needs a home channel. This page cannot set a chat ID. Use `janus webhook subscribe` with `--deliver-chat-id`.

**GitHub comment does nothing.** That delivery needs a repository and a pull request number. This form cannot set them, so the comment is not posted.

## Related

- [Webhooks (setup guide)](../messaging/webhooks.md)
- [Channels](./channels.md)
- [Cron](./cron.md)
- [Logs](./logs.md)
- [Security](../security.md)
