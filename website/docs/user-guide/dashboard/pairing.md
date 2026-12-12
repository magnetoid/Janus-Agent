---
title: "Pairing"
description: "Approve or remove the people who may talk to your Janus bot over messaging apps."
---
# Pairing

When someone you have not approved messages your bot, Janus can give them a one-time pairing code. Use this page to see those requests and to manage who is approved.

## What you see

- A **Clear pending** button at the top right.
- **Pending requests (n)**: one card per request with the platform, the user ID, the name if known, and how many minutes ago it was made. Each has an **Approve** button.
- **Approved users (n)**: one card per approved person with the platform, the user ID, and the name if known. Each has a **Revoke** button (an X).
- Empty states: "No pending pairing requests" and "No approved users".

## Common tasks

### Approve a request

1. The person messages your bot and receives a code of 8 letters and digits.
2. Find their request under **Pending requests**. Check the user ID and the name.
3. Select **Approve**. A message shows `Approved: "<name>"`.

You do not need their code here. If you would rather check it, ask them for it and run `janus pairing approve <platform> <code>` in a terminal.

### Remove someone's access

1. Under **Approved users**, select **Revoke** on their card.
2. In the **Revoke access** dialog, select **Revoke**.

### Clear all pending requests

1. Select **Clear pending**.
2. Confirm "Clear all pending pairing requests?".
3. A message shows how many were cleared.

## Good to know

- Pairing data is stored in `~/.janus/pairing/`. Codes are stored as hashes only.
- A code expires after 1 hour.
- Each platform holds at most 3 pending codes. Each person can ask once every 10 minutes.
- After 5 wrong codes on one platform, approving by code and new codes are blocked on that platform for 1 hour. **Approve** on this page still works.
- Revoking cannot be undone. The person must ask for a new code.
- **Clear pending** removes requests only. Approved users stay.
- The page loads once. Reload the page to see new requests.

:::warning Names can be faked
Anyone can pick any display name. If you are not sure who is asking, check the user ID or the code with the person first.
:::

## If something goes wrong

**"This request has expired or was already handled."** It is older than 1 hour, or someone approved it elsewhere. The list reloads by itself. If the person is not under **Approved users**, ask them to message the bot again.

**"Failed to load pairing requests".** The dashboard could not read the pairing files. Reload the page.

**A person never gets a code.** Their platform may be at its limit of 3 pending codes, or they asked less than 10 minutes ago. Use **Clear pending**, then ask them to try again.

## Related

- [Channels](./channels.md)
- [Security](../security.md)
- [Messaging overview](../messaging/index.md)
