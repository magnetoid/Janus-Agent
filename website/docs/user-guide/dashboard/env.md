---
title: "Keys"
description: "Add, replace, reveal and remove API keys and secrets in your .env file, and sign in to OAuth providers."
---
# Keys

This page manages the secrets in `~/.janus/.env`: API keys, tokens and a few service settings. It also lets you sign in to providers that use OAuth. Use it when you add a provider or a tool, or when a key has changed.

## What you see

- A line with the file name and a note that changes are saved to disk right away.
- A **Hide Advanced** button (it reads **Show Advanced** after you click it). Advanced keys are shown by default.
- Quick links in the page header: **OAuth**, **Providers**, and then **Tools**, **Gateway** and **Settings** when those parts have keys.
- **Provider Logins (OAuth)**: one row per provider, with a refresh button named **Refresh**.
- **LLM Providers**: a count such as "1 of 12 providers configured". Each provider is a row you can open. It shows how many keys are set, a **Get key** link, and the number of keys.
- Boxes for the other keys. On this page two of them carry the titles **Keys** (tool keys) and **Config** (service settings). Their jump links say **Tools** and **Settings**.
- A **Gateway** box for settings that apply to the whole gateway. Messaging platform credentials are not here. Set those on [Channels](./channels.md).

Each key row shows its name, a short description, and a **Get key** link when the provider has one. A key that is set shows a **Set** badge and a masked value. Tool keys also show which tools use them.

## Common tasks

### Add a key

1. Open the provider row, or find the key in its box.
2. Click **Set** next to the key.
3. Paste the value. The box says "Enter value...".
4. Click **Save**.

A message such as "OPENROUTER_API_KEY saved" appears. **Save** stays off until you type something.

### Replace a key

1. Click **Replace** on the key.
2. Paste the new value. The box shows the old value masked.
3. Click **Save**, or **Cancel** to keep the old one.

### Check the stored value

1. Click the eye button. Its name is "Reveal KEY_NAME".
2. Read the value, then click the button again ("Hide KEY_NAME") to hide it.

### Remove a key

1. Click **Clear** on the key.
2. In the dialog "Clear this key?", confirm.

The key is removed from `.env`.

### Sign in to an OAuth provider

1. In **Provider Logins (OAuth)**, click **Login** on the provider.
2. A new browser tab opens. Follow the steps in the window.
   - For **Browser login (PKCE)**: sign in, click Authorize, copy the code, paste it into the box and click **Submit code**.
   - For **Device code**: enter the code shown in the window on the page that opened. The window waits and closes by itself.
3. When the window says it is connected and closing, the provider shows a **Connected** badge.

The window shows a countdown, "Session expires in ...". Click **Re-open auth page** or **Re-open verification page** if you closed the tab.

### Disconnect an OAuth provider

1. Click **Disconnect** on a connected provider.
2. Confirm. The stored tokens are removed and you must sign in again to use it.

## Good to know

- Saving and clearing write to `~/.janus/.env` at once. There is no separate Save for the page.
- A running gateway re-reads `.env` before it handles each message, so new keys work without a restart. Start a new CLI session if a running one does not see a change.
- Newlines are removed from values. Non-ASCII characters in keys and tokens are stripped.
- Some names cannot be saved here, such as `PATH`, `LD_PRELOAD`, `PYTHONPATH` and Janus location settings.
- Reveal needs the dashboard session token. You can reveal at most 5 values in 30 seconds, and each reveal is written to the log.
- Providers that use an outside tool (**External CLI**) cannot be started or disconnected here. A not-connected row shows the command to copy.
- A **Disconnect** on Anthropic only removes Janus's own tokens. It does not touch Claude Code's files in `~/.claude`.

:::warning Keys are shown in clear text
**Reveal** and the edit box show the real value on screen. Do not reveal keys while sharing your screen. Anyone who can open the dashboard can read them. See [Security](../security.md).
:::

## If something goes wrong

**The page shows only a spinner.** The key list could not be loaded. Reload the page.

**"Failed to save KEY".** The server refused the value. The reason follows. A denied name or invalid name gives a clear message.

**"Failed to remove KEY".** The key was not in `.env`, so there was nothing to remove.

**"Failed to reveal KEY" or "Too many reveal requests".** The key is missing, the session token is wrong, or you passed the limit of 5 in 30 seconds. Wait a moment and try again.

**"Failed to load providers".** The OAuth list could not be loaded. Click **Refresh**.

**"No OAuth-capable providers detected."** There is nothing to list.

**"Session expired. Click Retry to start a new login."** The login took too long. Click **Retry**.

**"Login failed."** The provider refused the login. The window shows the reason when there is one. Click **Retry** or **Close**.

**Saved the key but the model is not available.** Open [Models](./models.md) and check that the provider is listed. Some providers also need a base URL.

## Related

- [Secrets](../secrets/index.md)
- [Security](../security.md)
- [Models](./models.md)
- [Config](./config.md)
- [Profiles](./profiles.md)
