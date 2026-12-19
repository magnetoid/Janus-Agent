"""Security scan for skill drafts before they reach a session or go live.

``learning.governor.scan_drafts`` (default off). Drafts under
``skills/.drafts/`` are written by the learning loop with no person reading
them. With the flag on, each draft is run through the skills scanner
(``tools/skills_guard.py``) before it is offered as a shadow trial, loaded
through the ``draft:`` alias, or promoted into the active library.

A draft is refused when the scanner's verdict is anything but "safe", or when
any finding touches credentials, secret exfiltration or destructive commands,
whatever its severity: those are the drafts a person must look at first. A
scanner error refuses too, because promotion changes the agent.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# Finding categories that always need a person, even below "dangerous".
NEEDS_A_PERSON = frozenset({"credential_exposure", "exfiltration", "destructive"})

_cache: Dict[str, Tuple[tuple, Optional[str]]] = {}


def enabled() -> bool:
    try:
        from agent.feature_flags import flag_enabled
        return flag_enabled("learning", "governor.scan_drafts", default=False)
    except Exception:
        return False


def _fingerprint(draft_dir: Path) -> tuple:
    # Every entry, not only regular files: a symlink (to a file or a folder)
    # changes what the scanner reports, so its target is part of the key.
    # lstat so a link is described by itself, not by what it points at.
    parts = []
    for p in draft_dir.rglob("*"):
        st = p.lstat()
        target = os.readlink(p) if p.is_symlink() else ""
        parts.append((str(p.relative_to(draft_dir)), st.st_mode, st.st_mtime_ns,
                      st.st_size, target))
    return tuple(sorted(parts))


def _scan(draft_dir: Path) -> Optional[str]:
    from tools.skills_guard import scan_skill

    result = scan_skill(draft_dir, source="agent-created")
    flagged = sorted({f.category for f in result.findings if f.category in NEEDS_A_PERSON})
    if result.verdict == "safe" and not flagged:
        return None
    kinds = ", ".join(flagged or sorted({f.category for f in result.findings}))
    return (f"security scan: {result.verdict} "
            f"({len(result.findings)} findings: {kinds or 'none'})")


def refusal(draft_dir: Path) -> Optional[str]:
    """Why this draft may not be used or promoted, or None when it may.

    Always None while the flag is off. Results are cached on the draft's file
    names, sizes and modification times, so rebuilding the skills index does
    not rescan unchanged drafts.
    """
    if not enabled():
        return None
    key = str(draft_dir)
    try:
        fp = _fingerprint(draft_dir)
        hit = _cache.get(key)
        if hit is not None and hit[0] == fp:
            return hit[1]
        reason = _scan(draft_dir)
    except Exception as exc:
        logger.warning("draft scan failed for %s: %s", draft_dir, exc)
        return f"security scan failed: {exc}"
    _cache[key] = (fp, reason)
    return reason
