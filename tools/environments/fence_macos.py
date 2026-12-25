"""Turn a ``FencePolicy`` into a macOS ``sandbox-exec`` profile.

The last matching rule wins, so the order below matters. Paths are passed as
parameters and never pasted into the text. Each closing rule has a test in
tests/tools/test_fence_macos.py that fails without it.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from functools import lru_cache

from tools.environments.fence import JANUS_READABLE, JANUS_WRITABLE, FencePolicy, is_inside

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Files Janus keeps in temp folders for its shells and scripts. An unfenced run
# executes its snapshot, so a fenced one must not reach it.
_JANUS_TEMP_FILES = r"/(janus-snap-|janus-cwd-|janus-fence-|janus_sandbox_|janus_rpc_)[^/]*(/|$)"
_SECRET_NAMES = r"/(\.env[^/]*|bws_cache\.json)$"


@lru_cache(maxsize=1)
def _user_dirs() -> tuple[str, ...]:
    found = []
    for name in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR"):
        try:
            done = subprocess.run(["/usr/bin/getconf", name], capture_output=True, text=True,
                                  timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0 and done.stdout.strip().startswith("/"):
            found.append(done.stdout.strip())
    return tuple(found)


def temp_dirs() -> list[str]:
    """Folders any program expects to write scratch files to."""
    return list(dict.fromkeys(
        os.path.realpath(d) for d in ("/tmp", tempfile.gettempdir(), *_user_dirs())))


def build(policy: FencePolicy, private_dir: str) -> tuple[str, dict[str, str]]:
    """The profile text and its parameters."""
    params = {"PRIVATE": os.path.realpath(private_dir)}

    def named(prefix: str, paths) -> list[str]:
        names = []
        for i, path in enumerate(paths):
            params[f"{prefix}_{i}"] = path
            names.append(f"{prefix}_{i}")
        return names

    def tree(name: str, below: str = "") -> str:
        if below:
            return f'(subpath (string-append (param "{name}") "/{below}"))'
        return f'(subpath (param "{name}"))'

    homes = named("HOME", policy.janus_homes)
    own = [r for r in policy.write_roots if any(is_inside(r, h) for h in policy.janus_homes)]
    roots = named("ROOT", [r for r in policy.write_roots if r not in own])
    owned = named("OWN", own)
    gits = named("GIT", policy.git_dirs)
    denied = named("DENY", policy.read_deny)
    temps = named("TMP", temp_dirs())

    out = ["(version 1)", "(allow default)", "(deny file-write*)"]
    out.append('(allow file-write* (subpath "/dev") '
               + " ".join(tree(n) for n in (*temps, *roots)) + ")")

    # Janus homes: close all of them, then open the listed parts.
    for home in homes:
        out.append(f"(deny file-write* {tree(home)})")
        out.append(f"(deny file-read-data file-read-xattr {tree(home)})")
    for home in homes:
        out.append("(allow file-write* " + " ".join(tree(home, p) for p in JANUS_WRITABLE) + ")")
        out.append(f'(allow file-read-data file-read-xattr (literal (param "{home}")) '
                   + " ".join(tree(home, p) for p in JANUS_READABLE) + ")")
    for name in owned:
        out.append(f"(allow file-write* file-read-data file-read-xattr {tree(name)})")
    for git in gits:
        out.append(f"(allow file-write* {tree(git)})")
        out.append(f'(deny file-write* {tree(git, "hooks")} '
                   f'(literal (string-append (param "{git}") "/config")))')
        # The same for submodules and for settings of a single worktree.
        out.append(f'(deny file-write* (require-all {tree(git)} (require-any '
                   f'{tree(git, "modules")} (literal (string-append (param "{git}") "/config.worktree")) '
                   f'{tree(git, "worktrees")}) (regex #"/(hooks(/|$)|config$|config\\.worktree$)")))')
    for home in homes:
        out.append(f'(deny file-read-data file-write* (require-all {tree(home)} '
                   f'(regex #"{_SECRET_NAMES}")))')
    for name in denied:
        out.append(f"(deny file-read-data file-read-xattr {tree(name)})")
    out.append(f'(deny file-write* file-read-data (regex #"{_JANUS_TEMP_FILES}"))')
    out.append(f'(allow file-write* file-read-data {tree("PRIVATE")})')

    # Nobody else may act for the command. launchd needs no rule: it refuses every
    # process that runs inside a profile (a test pins that).
    out.append("(deny appleevent-send)")
    for app in policy.apple_events:  # checked to be a plain bundle id
        out.append(f'(allow appleevent-send (appleevent-destination "{app}"))')
    out += [
        "(deny lsopen)",  # opening an app, a file or a link in another program
        "(deny user-preference-write)",
        "(deny network-outbound (remote unix-socket))",
        "(allow network-outbound"
        ' (remote unix-socket (path-literal "/private/var/run/mDNSResponder"))'
        ' (remote unix-socket (path-regex #"^/private/tmp/com\\.apple\\.launchd\\.[^/]+/Listeners$"))'
        f' (remote unix-socket {tree("PRIVATE")}))',
        # Set-uid programs cannot start in any profile. These two only read.
        '(allow process-exec* (literal "/bin/ps") (literal "/usr/bin/top") (with no-sandbox))',
    ]
    return "\n".join(out) + "\n", params


def argv(command: list[str], policy: FencePolicy, private_dir: str) -> list[str]:
    text, params = build(policy, private_dir)
    defines = [part for name, value in params.items() for part in ("-D", f"{name}={value}")]
    return [SANDBOX_EXEC, *defines, "-p", text, *command]
