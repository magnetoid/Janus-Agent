---
title: "Script Library"
description: "Let Janus keep the scripts it writes, find them again in later sessions, and check them when they are saved."
---
# Script Library

Janus often writes a short Python program to do a job, runs it once and loses it. The next day it writes the same program again. With the script library on, Janus saves such programs as files and looks at the saved ones before it writes new code.

The script library is off by default and works only when commands run on this computer (the `local` terminal backend).

## Turn it on

```bash
janus config set scripts.library true
```

Or in the [dashboard](../dashboard/config.md): open **Config**, choose the **Scripts** section, switch on **Library** and click **Save**.

Start a new session afterwards. A running session keeps the list it started with.

## What changes

**When a session starts**, Janus sees a list of the saved scripts: the newest 12, each with its path and its own one-line description.

**When Janus types a long program straight into the terminal** (more than 8 lines of Python), it is told to save the program as a file if the job will come up again. It is told at most twice per session.

**When Janus saves a script in the library**, the script is checked and Janus is told what to fix:

| Check | Why |
|---|---|
| It parses | A script with a syntax error cannot run. Python files are parsed, shell files are read with `bash -n`. |
| Its first docstring line (Python) or comment line (shell) says what it does | This is the description in the list. Plain words, at most 100 characters. |
| It has `--help` | Janus can then see which inputs it takes without reading the code. |

The check only reads the script. It never runs it, so a script that passes can still do the wrong thing.

**When a saved script fails**, the list marks it for later sessions, with the date, the exit code and, for Python, the kind of error: "last run failed on ... : fix it before you rely on it". The mark goes away when the script runs without an error or when its file changes.

Runs by Janus in the terminal and runs by scheduled jobs both count. Some runs are ignored because they do not say clearly whether the script works: runs in the background, runs with `--help`, runs that hit a time limit or got the wrong arguments (exit code 2), and commands that send the output to a file or to another program.

## Where the scripts are

In the `scripts` folder of your Janus home, `~/.janus/scripts/` by default. Each [profile](../profiles.md) has its own folder. Only `.py` and `.sh` files directly in that folder are listed, not files in subfolders.

It is the same folder [scheduled jobs](./cron.md) run their scripts from. Before you change or delete a script there, check that no job uses it.

## Add your own script

Put a file in the folder. It is listed from the next session on. This one passes all the checks:

```python
"""List the largest files in a folder."""
import argparse
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("folder", type=Path)
parser.add_argument("--count", type=int, default=10)
args = parser.parse_args()

files = [p for p in args.folder.rglob("*") if p.is_file()]
for path in sorted(files, key=lambda p: p.stat().st_size, reverse=True)[: args.count]:
    print(path.stat().st_size, path)
```

The check runs when Janus saves a script, not when you copy one in yourself. A script without `--help` is still listed, with a note that Janus must read it first.

## Good to know

- Keep passwords and keys out of scripts. Read them from the environment instead.
- A description that looks like a secret or like an instruction to the model is left out of the list. The script is still listed by its path.
- To remove a script from the library, delete or move the file.
- To use a saved script in a scheduled job without a model, see [Script-only cron jobs](../../guides/cron-script-only.md). `janus cron suggest` lists the jobs where that may work and can write the script.

## If something goes wrong

**Janus does not mention my script.** Check that `scripts.library` is on, that the file is directly in the folder and ends in `.py` or `.sh`, and that you started a new session. Only the 12 newest scripts are listed.

**A script is listed without a description.** Its first line is missing, is longer than 100 characters, or has characters that are not allowed, such as quotes or backticks. Use one short, plain sentence.

**Nothing happens at all.** Commands may be running in a container or on another computer. Check `terminal.backend`. Scheduled jobs can use a different backend, see `terminal.headless_backend` in [More settings](../../reference/settings.md#terminal-and-tool-output).

## Related

- [Scheduled tasks](./cron.md)
- [Skills](./skills.md)
- [Code execution](./code-execution.md)
- [More settings](../../reference/settings.md)
