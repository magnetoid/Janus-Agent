"""Turn a ``FencePolicy`` into a macOS ``sandbox-exec`` profile.

The last matching rule wins, so the order below matters. Paths are passed as
parameters and never pasted into the text. Closing rules have tests that fail
without them, in tests/tools/test_fence_macos.py and test_fence_escapes.py.
``mode: report`` uses the same rules, except that a closed action is recorded and
allowed, so it reports exactly what ``enforce`` blocks.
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
# Files in a .git folder that make git run something or look elsewhere. Any case:
# macOS opens "Hooks" for "hooks".
_GIT_NAMES = (r"/([hH][oO][oO][kK][sS](/|$)|[cC][oO][nN][fF][iI][gG](\.[wW][oO][rR][kK][tT][rR][eE][eE])?$"
              r"|[cC][oO][mM][mM][oO][nN][dD][iI][rR]$)")
# Programs macOS stops inside any profile, even one that allows everything:
# those with elevated rights, app control, launchd, and a second sandbox (Codex).
# A policy that only reports starts them outside; what they do is not recorded.
_OUTSIDE = ('(deny process-exec* (file-mode #o4000) (literal "/usr/bin/osascript") '
            f'(literal "/bin/launchctl") (literal "{SANDBOX_EXEC}") (with no-sandbox))')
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


def _parents_inside(path: str, writable: list[str]) -> list[str]:
    """*path* and the folders above it that a command could otherwise rename."""
    found = [path]
    while (path := os.path.dirname(path)) != "/" and any(is_inside(path, w) for w in writable):
        found.append(path)
    return found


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
    roots = named("ROOT", policy.write_roots)
    owned = named("OWN", policy.own_folders)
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
        out.append(f'(deny file-write* (require-all {tree(git)} (regex #"{_GIT_NAMES}") '
                   # A branch may have such a name.
                   f'(require-not (require-any {tree(git, "refs")} {tree(git, "logs")}))))')
        # A submodule's folder could be moved away, changed and moved back.
        out.append(f'(deny file-write-unlink (require-all {tree(git, "modules")} '
                   '(vnode-type DIRECTORY)))')
        # Of the linked worktrees only the run's own, named like its folder.
        out.append(f'(deny file-write* (require-all {tree(git, "worktrees")} '
                   f'(require-not (literal (string-append (param "{git}") "/worktrees")))))')
        for i, path in enumerate(policy.own_folders):
            params[f"WT_{i}"] = "/worktrees/" + os.path.basename(path)
            mine = f'(string-append (param "{git}") (param "WT_{i}"))'
            out.append(f"(allow file-write* (subpath {mine}))")
            out.append(f'(deny file-write* (literal (string-append {mine} "/config.worktree")))')
    for home in homes:
        out.append(f'(deny file-read-data file-write* (require-all {tree(home)} '
                   f'(regex #"{_SECRET_NAMES}")))')
    for name in denied:
        out.append(f"(deny file-write* file-read-data file-read-xattr {tree(name)})")
    out.append(f'(deny file-write* file-read-data (regex #"{_JANUS_TEMP_FILES}"))')
    out.append(f'(allow file-write* file-read-data {tree("PRIVATE")})')

    # The folders named above stay what they are. A command that could rename one,
    # or put a link in its place, would choose what the next run may write.
    opened = [f"{home}/{part}" for home in policy.janus_homes for part in JANUS_WRITABLE]
    writable = [params["PRIVATE"], *temp_dirs(), *policy.write_roots, *policy.own_folders,
                *policy.git_dirs, *opened]
    fixed = [*writable, *policy.read_deny, *policy.janus_homes,
             *(f"{git}/{name}" for git in policy.git_dirs for name in ("modules", "worktrees"))]
    pins = " ".join(f'(literal (param "{name}"))' for name in named("PIN", dict.fromkeys(
        parent for path in fixed for parent in _parents_inside(path, writable))))
    out.append(f"(deny file-write-unlink {pins})")
    out.append(f"(deny file-write-create (require-all (vnode-type SYMLINK) (require-any {pins})))")

    # Nobody else may act for the command. launchd needs no rule: it refuses every
    # process that runs inside a profile (a test pins that).
    out.append("(deny appleevent-send)")
    for app in policy.apple_events:  # checked to be a plain bundle id
        out.append(f'(allow appleevent-send (appleevent-destination "{app}"))')
    out += [
        "(deny lsopen)",  # opening an app, a file or a link in another program
        "(deny user-preference-write)",
        # A shortcut may contain a shell script, and would run it outside.
        '(deny mach-lookup (global-name-regex #"^com\\.apple\\.(shortcuts|siri\\.VoiceShortcuts|WorkflowKit)"))',
        # The memory of other processes, for a debugger. Not covered by a test: that
        # needs a Mac with developer mode on.
        "(deny mach-priv-task-port)",
        "(deny network-outbound (remote unix-socket))",
        "(allow network-outbound"
        ' (remote unix-socket (path-literal "/private/var/run/mDNSResponder"))'
        ' (remote unix-socket (path-regex #"^/private/tmp/com\\.apple\\.launchd\\.[^/]+/Listeners$"))'
        f' (remote unix-socket {tree("PRIVATE")}))',
        # Set-uid programs cannot start in any profile. These two only read.
        # Keep this line last: a policy that reports puts another one before it.
        '(allow process-exec* (literal "/bin/ps") (literal "/usr/bin/top") (with no-sandbox))',
    ]
    if policy.report:
        out = [_recorded(rule, policy.report) for rule in out]
        out.insert(-1, _recorded(_OUTSIDE, policy.report))
    return "\n".join(out) + "\n", params


def _recorded(rule: str, tag: str) -> str:
    """A closing rule turned into one that allows and records; others stay."""
    if not rule.startswith("(deny "):
        return rule
    return f'(allow (with report) (with message "{tag}") ' + rule.removeprefix("(deny ")


def argv(command: list[str], policy: FencePolicy, private_dir: str) -> list[str]:
    text, params = build(policy, private_dir)
    defines = [part for name, value in params.items() for part in ("-D", f"{name}={value}")]
    return [SANDBOX_EXEC, *defines, "-p", text, *command]
