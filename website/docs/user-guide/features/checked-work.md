---
title: "Checked Work"
description: "Have Janus prove that work is done: which command must pass, what happens when it does not, and how to confirm it per folder."
---
# Checked Work

A model can say "done" when the tests still fail. With checked work on, Janus looks at what really happened in the turn, such as the last test run, before it accepts the answer.

It is off by default.

## Turn it on

```bash
janus config set completion.mode enforce
```

| Mode | What happens when the work does not pass |
|---|---|
| `off` | Nothing is checked. |
| `advise` | You see a warning: "The work may not be done", with the reason. |
| `enforce` | Janus is sent back to fix it, once by default. If it still does not pass, you see the warning. |

`completion.max_verify_rounds` sets how often Janus may be sent back. Each round uses more model calls.

With only the mode on, Janus reacts to plain signs of trouble, such as a last test run that failed. To decide yourself what "done" means, name a command.

## Say what "done" means

### One command for everything

```bash
janus config set completion.done_when "make test"
```

Every turn that does work must then pass this command, in whatever folder it runs. For several commands, write a list in `~/.janus/config.yaml`:

```yaml
completion:
  mode: enforce
  done_when:
    - make test
    - make lint
```

:::warning
Do not type a list in `janus config set`. It is saved as one piece of text, and that is not a command that can pass.
:::

### The folder's own test command

Different projects have different tests. Janus can remember which test command works in each folder and use that one.

1. Turn on the two settings it needs:

   ```bash
   janus config set agent.environment_card true
   janus config set completion.done_when_from_env true
   ```

2. Go to the project and look at what Janus knows:

   ```bash
   cd ~/projects/shop
   janus done-when
   ```

   In a new project it answers "No test command is known for this directory yet".

3. Name the command, or confirm the one it shows:

   ```bash
   janus done-when confirm make test   # name one
   janus done-when confirm             # confirm the one shown
   ```

4. Start Janus in that folder and work as usual. Work there now counts as done when `make test` passes after the last change.

To take the confirmation back, run `janus done-when forget` in the same folder.

If you confirm nothing, Janus uses the test command that worked there most often in your terminal sessions. It is sent to run that command too, but what comes out does not count as a success it can learn from. Confirming makes the command yours, and then it counts.

`completion.done_when` wins: when it is set, the folder's own command is not used.

## Which commands can be confirmed

One plain command that runs tests, for example `make test`, `pytest -q`, `npm test`, `cargo test`, `go test ./...` or `scripts/run_tests.sh`. It may have at most 6 words. Pipes, quotes and several commands in one line are refused, because their result does not say clearly whether the tests passed:

```text
$ janus done-when confirm "pytest | tail"
Not confirmed: not one plain test command: 'pytest | tail'
```

If your tests need a longer command, put it in a script such as `run_tests.sh` and confirm that.

## In the dashboard

Open [Config](../dashboard/config.md). **Mode**, **Done When** and **Done When From Env** are in the **Completion** section, and **Environment Card** is in the **Agent** section. **Done When** takes commands separated by commas. Click **Save** and start a new session.

Confirming a folder's command works only in the terminal, with `janus done-when`.

## Good to know

- The check looks at the commands Janus ran. It does not run your tests by itself.
- A change after the last test run means the tests have to run again.
- A turn that only answers a question is not checked.
- The folder's own command works only when commands run on this computer (the `local` terminal backend), and not directly in your home folder.

## If something goes wrong

**"Not in use: turn on ..."** The command is saved, but the settings it names are off. Turn them on as shown above.

**Nothing is checked.** `completion.mode` is `off`. `janus done-when` does not show this, so look at the setting.

**Janus keeps being sent back for a test that is expected to fail.** Set `completion.mode` to `advise`, or name a command that leaves that test out.

## Related

- [Goals](./goals.md)
- [Evals](./evals.md)
- [CLI commands](../../reference/cli-commands.md)
- [More settings](../../reference/settings.md#checking-the-work)
