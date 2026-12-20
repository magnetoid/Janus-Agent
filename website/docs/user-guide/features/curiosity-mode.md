---
title: "Curiosity mode"
description: "Before a task, let Janus look through what it already knows and your working folder for anything that helps."
---
# Curiosity mode

With curiosity mode on, Janus looks around a task before it starts work. It searches what it already knows and the folder it works in, keeps only what would help, and adds a short note to your message. The note says where each finding came from and that it should be checked before Janus relies on it.

Curiosity mode is off by default.

## Turn it on

In a conversation:

```
/curiosity on
```

It stays on for that conversation, even after the context is compressed and after a restart. `/new` starts with the default again. `/curiosity off` turns it off, and `/curiosity status` shows how many looks ran and how many notes were added.

To start every new conversation with it on, set `curiosity.enabled: true` in `config.yaml`.

## Where it looks

1. **What Janus knows:** journal entries, lessons it hasn't shown in this conversation yet, the steps of skills that match the task, and past sessions about the same thing. Your memory and user profile are already in the prompt, so it skips those.
2. **The working folder:** file names and lines that match the task, and matching git commit subjects. It does not look in your home folder, the filesystem root or the Janus home, and does nothing when commands run on a remote backend. It never opens files that look like secrets (`.env`, keys, `auth.json`, credentials), skips binary and very large files, and stops after 2,000 files.

Short or trivial messages ("thanks", "ok") get no look.

## What it costs

Each look makes one call to the `auxiliary.curiosity` model to pick what helps. The cost is counted with the session's other costs. A look has 12 seconds (`curiosity.start_timeout_s`); a look that runs out, fails or is interrupted adds nothing.

Every look is logged in `learning/curiosity.jsonl` under the Janus home, with what each ring found, what was kept, and whether the turn's check later passed.
