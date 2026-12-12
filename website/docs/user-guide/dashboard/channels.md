---
title: "Channels"
description: "Connect Janus to messaging apps such as Telegram, switch each one on or off, and restart the gateway."
---
# Channels

Use this page to connect Janus to the messaging apps you chat in. Each app has a card. You enter its credentials, turn it on, then restart the gateway so it connects.

## What you see

- A **Restart gateway** button at the top right.
- A yellow banner after you change something: "Changes are saved. Restart the gateway for them to take effect." It has a **Restart now** button.
- A grey note "The gateway is not running" when the gateway is stopped and nothing is waiting for a restart.
- A line such as "3 of 20 channels configured". It also says that credentials are written to `~/.janus/.env`.
- One card per channel with its name, a status badge, a short description, an on/off switch, **Test** and **Configure**.
- A red error line on a card when the gateway reported a problem for that channel.
- The Telegram card has an extra box with **Set up with QR**.

Status badges:

- **Connected**: the gateway is talking to the channel.
- **Restart to apply**: saved and enabled, but the running gateway has not picked it up yet.
- **Gateway stopped**: set up, but the gateway is not running.
- **Disconnected**: the gateway lost the connection.
- **Not configured**: a required field is still empty.
- **Disabled**: the switch is off.
- **Error**: the channel failed. Read the red line on the card.

## Common tasks

### Connect a channel with a token

1. Find the channel and select **Configure**.
2. Select **Setup guide** if you need help getting a token.
3. Fill in the fields. A star (*) marks required fields.
4. Select **Save & enable**.
5. Select **Restart now**.
6. Wait a few seconds. The badge should change to **Connected**.

### Connect a Telegram bot with a QR code

1. On the Telegram card, select **Set up with QR**.
2. Scan the QR code with your phone, or select **Open Telegram**.
3. Follow the steps in Telegram. The page shows **waiting** and a countdown.
4. When the badge says **Ready**, check the **Allowed users** list. Janus adds your Telegram user ID when it detects you (**owner detected**).
5. To add another person, type their numeric ID under **Telegram user ID** and select **Add**. Select an ID to remove it.
6. Select **Save and restart**.

### Turn a channel off or on

Use the switch on the card (its name is **Enable** and the channel). A restart is needed after each change.

### Check a channel

Select **Test**. A message appears at the bottom of the page.

### Restart the gateway

Select **Restart gateway** at the top, or **Restart now** in the banner.

## Good to know

- Credentials go to `~/.janus/.env`. The on/off state goes to `config.yaml`.
- Nothing connects until the gateway restarts.
- Fields you leave blank in **Configure** keep their old value. You cannot clear a saved value here.
- **Save & enable** turns the channel on. It needs at least one filled field.
- **Test** does not open a new connection. It only reads what the gateway last reported. It can tell you that the channel is disabled, incomplete, or that the gateway is stopped.
- The QR setup uses an online setup service. It expires when the countdown ends. Setup in progress is lost if the dashboard restarts.
- The QR flow needs at least one allowed user ID. Only those people can talk to the bot.
- These credentials are hidden on the [Keys](./env.md) page, because they are managed here.
- The page does not refresh by itself. After a restart it reloads the status once, about 4 seconds later.

## If something goes wrong

**"Nothing to save..."** All fields were blank. Fill in a field.

**"... is required".** A required field is empty and not yet saved. Fill it in.

**Test says "Missing required setup: ..."** The listed variables are empty. Select **Configure** and fill them.

**Test says "Gateway is not running. Restart the gateway to connect this platform."** Select **Restart gateway**, or run `janus gateway start`.

**Test says "Setup looks complete, but the gateway has not reported a connection yet."** Restart the gateway and test again.

**Badge stays on "Restart to apply" or shows "Error".** Restart the gateway. If it stays, read the red line on the card and the [Logs](./logs.md) page.

**"Telegram pairing expired. Start a new QR setup to try again."** The countdown ended. Select **Set up with QR** again.

**"Allowed Telegram user IDs must be numeric."** Enter digits only.

**"Telegram saved; restart failed: ..."** The token was saved, but the gateway did not restart. Use **Restart now**.

## Related

- [Messaging overview](../messaging/index.md)
- [Telegram](../messaging/telegram.md)
- [Pairing](./pairing.md)
- [Keys](./env.md)
- [Security](../security.md)
