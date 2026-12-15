---
title: "Cron"
description: "Create, edit, pause and run scheduled jobs that run a prompt on a timetable and can send the result to a chat."
---
# Cron

Use this page to make Janus do something on a timetable, such as a morning summary or a check every hour. Each job runs a prompt in its own session and can send the result to a messaging channel.

## What you see

- A **New job** button at the top right, and a count of jobs next to the page title.
- A profile filter (only when you have more than one profile). It starts on **All profiles**.
- The list of jobs. Each row shows the name (or the prompt, if the job has no name), a short description of the schedule, **Last run** and **Next run** times, and where the result goes.
- A badge when a job needs attention: **Paused**, **Off**, **Last run failed** or **Completed**. A healthy job has no badge. A job whose last run failed but that still has a schedule shows only the red error line, not a badge.
- A red error line under the job when the last run failed.
- Four icon buttons per row: **Pause** (or **Resume**), **Run now**, **Edit job** and **Delete**. On a mouse they appear when you hover over the row.
- An empty state, **No scheduled jobs yet**, with a **New job** button.

The list reloads by itself every 30 seconds while the tab is visible, and again when you return to the tab.

## Common tasks

### Run a job every weekday morning

1. Click **New job**.
2. Type what the agent should do in **Prompt**. Make it self-contained, because each run starts fresh.
3. Set **Schedule** to **Weekly**.
4. Turn on **Mon** to **Fri**, and set **Time of day**.
5. Check the line **Sends as** under the schedule. It shows the exact schedule Janus will store.
6. Click **Create**.

### Run a job every few minutes or hours

1. Click **New job** and fill in **Prompt**.
2. Choose **Every interval**.
3. Set **Every** to a number and **Unit** to **minutes**, **hours** or **days**.
4. Click **Create**.

### Run a job once

1. Choose **Once** and pick a date and time in **Run at**.
2. Click **Create**. The job runs once and is then removed from the list.

### Use a schedule the builder does not cover

1. Choose **Custom (cron expression)**.
2. Type a five-field expression in **Cron expression**: minute, hour, day, month, weekday. For example `0 9 * * *` is every day at 09:00.

### Send the result to a chat

1. In the **Deliver to** menu, pick a platform.
2. If an entry says **set a home channel first**, that platform is connected but has no channel to post to. Set its home channel first, then pick it.
3. **Local** only saves the result on this computer.

### Test a job now

1. Click the **Run now** icon on the row.
2. The job runs on the next scheduler tick, which is within about a minute. This also un-pauses a paused job.

### Pause or resume a job

1. Click **Pause** on the row. The badge changes to **Paused** and the next run time disappears.
2. Click **Resume** to start it again. The next run is counted from now.

### Change a job

1. Click **Edit job**.
2. Change **Name (optional)**, **Prompt**, **Schedule (cron expression)** or **Deliver to**.
3. Click **Save**.

In the edit dialog the schedule is a plain text box. Type any form Janus accepts: `every 30m`, `0 9 * * *`, or a timestamp like `2026-12-31T09:00:00`. If you leave the schedule as it is, the next run does not move.

### Delete a job

1. Click **Delete** on the row.
2. Confirm in the **Delete scheduled job?** dialog.

## Good to know

- Jobs only run while a scheduler is running. That is the messaging gateway, or the Janus desktop app. If the gateway is stopped, jobs wait and nothing runs. See [Scheduled tasks](../features/cron.md).
- Jobs are stored per profile in `~/.janus/cron/jobs.json` (a profile has its own folder). Each run's output is saved as a file under `~/.janus/cron/output/<job id>/`.
- When you create a job, **Profile** appears only if you have more than one profile. The job is saved in the profile you choose.
- Changes to a job apply at the next tick. You do not need to restart anything.
- A one-off job (**Once**, or a delay like `30m`) is removed after it runs. It does not stay in the list as completed.
- A job that is a little late still runs. A one-off job has two minutes of grace. A recurring job that was missed by too much is skipped to its next slot.
- A long skill attached to a job can be sent as an outline to save tokens. The job opens the sections it needs. See [Outlines for long skills](../features/skills.md#outlines-for-long-skills).
- A job can run a script from `~/.janus/scripts/`. That is also where the [script library](../features/script-library.md) keeps the scripts Janus saves, so check for jobs before you delete a file there.
- Some jobs do not need the model, only a script. Find them in the terminal with `janus cron suggest`. See [Script-only cron jobs](../../guides/cron-script-only.md#let-janus-write-the-script-for-a-job-you-have).
- Delete cannot be undone. It also deletes the job's saved output files.
- The list shows the times in your browser's time zone. Hover over a time for the full date.

:::warning Delete removes saved output
Deleting a job removes its entry and the output folder `~/.janus/cron/output/<job id>/`. Copy any results you need first.
:::

## If something goes wrong

**Create stays disabled.** **Prompt** is empty, or the schedule is incomplete. The **Sends as** line shows **(incomplete)**. Fill in the missing field, for example **Run at** for a one-off job.

**Could not load scheduled jobs.** The dashboard could not reach the backend. The message under it says why. Click **Retry**.

**Failed to save with an "Invalid schedule" message.** Janus could not read the schedule text. Use one of the forms shown above.

**Failed to save: cron expressions require croniter.** The Python package `croniter` is missing. Cron expressions need it. The simple **Every interval** schedule does not.

**A red error line under a job.** This is the error from the last run. Fix the cause, then click **Run now** to try again. A recurring job keeps its schedule after a failed run.

**The badge Last run failed.** Janus could not work out the next run time, usually because `croniter` is missing. The job stays in the list but will not run until this is fixed.

**Nothing arrives in the chat.** Check that the platform is connected and has a home channel. A job set to **Local** never sends a message.

## Related

- [Scheduled tasks](../features/cron.md)
- [Sessions](./sessions.md)
- [Channels](./channels.md)
- [Profiles](./profiles.md)
