---
title: "Pairing"
description: "Approve or remove the people who may talk to your Janus bot over messaging apps."
---
# Pairing

When someone you have not approved messages your bot, Janus can give them a one-time pairing code. Use this page to see those requests and to manage who is approved.

## What you see

- A **Clear pending** button at the top right.
- **Pending requests (n)**: one card per request with the platform, a short code, the user ID, the name if known, and how many minutes ago it was made. Each has an **Approve** button.
- **Approved users (n)**: one card per approved person with the platform, the user ID, and the name if known. Each has a **Revoke** button (an X).
- Empty states: "No pending pairing requests" and "No approved users".

## Common tasks

### Approve a request

1. The person messages your bot and receives a code of 8 letters and digits.
2. Find their request under **Pending requests**.
3. Select **Approve**. A message shows `Approved: "<name>"`.

If **Approve** fails, run `janus pairing approve <platform> <code>` with the code the person received. See "If something goes wrong".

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
- After 5 wrong codes on one platform, approval is blocked on that platform for 1 hour.
- Revoking cannot be undone. The person must ask for a new code.
- **Clear pending** removes requests only. Approved users stay.
- The page loads once. Reload the page to see new requests.
- The code on a pending card is a short fingerprint (8 characters of a hash), not the code the person received.

:::warning Wrong approvals lock the platform
Every failed approval counts toward the lockout. Do not press **Approve** again and again if it fails.
:::

## If something goes wrong

**"Code '...' not found or expired for platform '...'".** The code is wrong or older than 1 hour. Ask the person to message the bot again. If **Approve** fails on a card whose request is new, use the CLI command above with the real code.

**"Platform '...' is locked out after too many failed approvals."** Wait 1 hour. Approval is blocked for that platform until then.

**"Failed to load pairing requests".** The dashboard could not read the pairing files. Reload the page.

**Approve is greyed out.** The request has no code to send. Use the CLI.

**A person never gets a code.** Their platform may be at its limit of 3 pending codes, or they asked less than 10 minutes ago. Use **Clear pending**, then ask them to try again.

## Related

- [Channels](./channels.md)
- [Security](../security.md)
- [Messaging overview](../messaging/index.md)
