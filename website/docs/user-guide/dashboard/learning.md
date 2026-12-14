---
title: "Learning"
description: "See how well the self-learning loop works, set long-term goals and interests, and control the weekly memory consolidation."
---
# Learning

This page shows what Janus has learned from your sessions and lets you steer it. Use it to check that learning is healthy, to add goals and topics for Janus to follow, and to pause the background memory cleanup called sleep.

## What you see

The page title is **Self-Learning**. It has these cards, from top to bottom:

- **Outcome reinforcement**: **Sessions**, **Success** (all time) and **Recent (20)**. Below, **Skills by success rate** lists up to 10 skills with their success rate and uses.
- **Continual-learning health**: **Forward transfer**, **Backward transfer**, **Forgetting** and **Skill diversity**, a one-line summary, and any warnings. Shown when data exists.
- **Learning curve (eval pass-rate)**: the latest pass rate over your eval runs, with what was **learned** and what **regressed**. Shown only after eval runs exist.
- **Consensus routing**: an on/off switch, the model for each tier (**cheap**, **mid**, **smart**), and whether the ensemble is on.
- **ACE playbook (loop self-tuning)**: an on/off switch, how many guidance entries exist, and a count per scope.
- **Tool failures and repeats (30 days)**: failed and repeated tool calls over the last 30 days.
- **Aspirations**: long-term goals. A box with an **Add** button, then your goals with a status badge and a trash icon.
- **Interests (proactively researched)**: topics to keep up with, with an **Add** button and a trash icon per row.
- **Skill graph (verifiable-reward promotion)**: skills Janus made itself, as `L<level> · name`, with a verdict (**promotable**, **refine** or **stable**) and a success rate.
- **Sleep consolidation**: **active** or **paused**, the last run time, and a **Pause** or **Resume** button.

## Common tasks

### Check whether learning is healthy

1. Read the summary line in **Continual-learning health**.
2. Green plus values mean improving. Red or a warning means look closer, for example "forgetting detected".
3. If it says "Insufficient data", wait. The numbers need more sessions.

### Add a long-term goal

1. Type the goal in **A long-term goal Janus should hold…**.
2. Press Enter or click **Add**. It appears with the status **active**.

### Add a topic to keep up with

1. Type a field, such as graphic design, in **A field to keep up with…**.
2. Press Enter or click **Add**.

### Remove a goal or an interest

1. Click the trash icon at the end of the row. There is no confirmation.

### Pause or resume sleep

1. In **Sleep consolidation**, click **Pause** to stop automatic runs. Click **Resume** to allow them again.

### Turn consensus routing or the playbook on or off

1. Use the switch on the card. Start a new session afterwards.

### Find repeated failures

1. In **Tool failures and repeats (30 days)**, look at tools with many failures. A warning colour means more than 10 percent failed.
2. **Commands refused before they ran** lists commands that were blocked.
3. **Cron jobs that repeat an earlier run's failure** lists scheduled jobs that fail the same way again. Fix those in [Cron](./cron.md).

## Good to know

- Outcome tracking is off by default. Until `learning.track_outcomes` is true in `~/.janus/config.yaml`, **Sessions** stays at 0 and the metrics stay empty. Turn it on with `janus config set learning.track_outcomes true`.
- Outcomes are stored in `~/.janus/learning/outcomes.json`. Aspirations are in `~/.janus/aspirations.json`. Interests are in `~/.janus/interests.json`.
- The switches write `consensus.enabled` and `learning.playbook.enabled` to `~/.janus/config.yaml`.
- Sleep runs by itself at most once a week, and only after Janus has been idle for about 2 hours. It merges what recent sessions taught, removes low value memory entries (logged, never silently lost) and writes cross-session lessons. You can run it by hand with `janus sleep --now`.
- Pausing sleep only stops automatic runs. It does not delete anything.
- A goal added on this page is only saved. It gets no roadmap and no weekly check-in. To get both, add it in a terminal with `janus aspire set "<goal>"`. In the same way, `janus interest add "<field>"` schedules the periodic research job. See [Scheduled tasks](../features/cron.md).
- Interest research only proposes findings and asks first. It does not change your memory on its own.
- To have a command, such as a project's tests, decide whether work succeeded, see [Checked work](../features/checked-work.md).
- The page does not refresh itself. Reload to see new numbers.
- The tool failure report covers the last 30 days and reads every tool result, so it loads after the rest of the page.

## If something goes wrong

**Sessions is 0 and nothing else fills in.** Outcome tracking is off. See the first note in Good to know.

**Report unavailable.** The tool failure report could not be built. Reload the page. If it keeps failing, check [Logs](./logs.md).

**The page shows zeros and no cards.** Part of the data failed to load. Reload the page.

**A switch flips back or nothing changes.** The setting could not be written to `config.yaml`. Check the file is writable.

**No agent-created skills yet.** The skill graph only lists skills Janus wrote itself. It stays empty until it has made some.

**The last run shows `never`.** Sleep has not run yet. It waits for the weekly interval and for idle time.

## Related

- [Skills](./skills.md)
- [Playbook](../features/playbook.md)
- [Consensus](../features/consensus.md)
- [Memory](../features/memory.md)
- [Evals](../features/evals.md)
- [Checked work](../features/checked-work.md)
- [Script library](../features/script-library.md)
