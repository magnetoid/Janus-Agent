"""The writer: one sleep-model call that drafts a compiled tool.

The model writes ``tool.py`` and the short note that replaces the procedure in
the skill, and it labels the real snapshots it is shown with the verdict the
procedure implies. It never writes evidence: Janus builds ``cases.json`` from
the same snapshots the model saw, so a case cannot be invented to fit the tool.

Some snapshots are held out: the writer never sees them. A second call that
sees only the procedure and the tool's list of verdicts (never the tool) labels
them, and the tool must pass those cases too, so it cannot pass by memorising
the evidence it was shown.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.compile_checks import Caps, verdicts_of

MAX_SNAPSHOTS = 12
MAX_PROMPT_LINES = 60
MAX_HOLDOUT = 4

_PROMPT = """You turn a procedure an AI agent keeps following by hand into a small,
read-only Python tool with test cases. The tool must behave the same on any model.

THE PROCEDURE (from the agent's skill):
{skill}

WHAT THE TOOL MAY DO (anything else is rejected automatically):
- import only: json, re, datetime, dataclasses, typing, pathlib, subprocess,
  urllib.request, collections, time, math (no os, no sys; use pathlib for paths)
- run only these commands, as literal lists: {commands}
  (subprocess.run or subprocess.check_output, no shell/cwd/env)
- fetch only URLs starting with: {urls} (urllib.request.urlopen, no data)
- read files; never write, delete, rename or open them for writing
- never name secret files (.env, auth.json, .ssh, credentials, ...)
- no eval/exec/getattr/__dunder__ tricks

THE SHAPE OF tool.py:
- VERDICTS: a tuple of every verdict string the tool can return
- gather(home: pathlib.Path) -> evidence: reads the machine (home is the agent's home folder)
- assess(evidence) -> dict with "verdict" (one of VERDICTS) and "why" (list of strings),
  a pure function with no I/O
- optional evidence_from_dict(d: dict) -> evidence, if assess takes something other than
  the plain dict. The dicts below are exactly what it will receive in tests.

REAL SNAPSHOTS of this machine at past moments (numbered):
{snapshots}

Reply with ONE JSON object and nothing else:
{{"tool.py": "<the module source>",
  "labels": [{{"snapshot": <number>, "expected": "<verdict the procedure gives for it>"}}, ...],
  "skill_note.md": "<3-5 lines that replace the procedure in the skill: when to run the tool and what to do with each verdict>"}}
Label every snapshot you can judge from the procedure; skip one only if the procedure
does not decide it. Use at least two different verdicts if the snapshots show them."""


_LABEL_PROMPT = """You judge the state of a system by following a written procedure.

THE PROCEDURE:
{skill}

Possible verdicts (use exactly one of these words): {verdicts}

SNAPSHOTS of the system at past moments (numbered):
{snapshots}

For every snapshot the procedure decides, give the verdict it implies. Skip a
snapshot only if the procedure does not decide it. Reply with ONE JSON object:
{{"labels": [{{"snapshot": <number>, "expected": "<verdict>"}}, ...]}}"""


def split_holdout(snapshots: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(shown to the writer, held out from it): every third snapshot, at most MAX_HOLDOUT."""
    pool = [_trim(s) for s in snapshots[:MAX_SNAPSHOTS + MAX_HOLDOUT]]
    held = set(list(range(2, len(pool), 3))[:MAX_HOLDOUT])
    shown = [s for i, s in enumerate(pool) if i not in held][:MAX_SNAPSHOTS]
    return shown, [pool[i] for i in sorted(held)]


def _ask(llm_caller: Callable[..., Any], task: str, prompt: str, max_tokens: int) -> Any:
    resp = llm_caller(task=task, messages=[{"role": "user", "content": prompt}],
                      temperature=0, max_tokens=max_tokens, timeout=300)
    return _parse(str(resp.choices[0].message.content or ""))


def _numbered(snaps: List[Dict[str, Any]]) -> str:
    return "\n".join(f"[{i}] {json.dumps(s, ensure_ascii=False)}" for i, s in enumerate(snaps))


def _trim(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(snapshot)
    out["log_lines"] = list(snapshot.get("log_lines") or [])[-MAX_PROMPT_LINES:]
    return out


def _parse(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return json.loads(text)


def _cases(labels: Any, shown: List[Dict[str, Any]]) -> Tuple[Optional[List[dict]], str]:
    if not isinstance(labels, list) or not labels:
        return None, "labels must be a non-empty list"
    cases = []
    for lab in labels:
        if not isinstance(lab, dict):
            return None, "each label must be an object"
        i, expected = lab.get("snapshot"), lab.get("expected")
        if type(i) is not int or not 0 <= i < len(shown):
            return None, f"label names no shown snapshot: {i!r}"
        if not isinstance(expected, str) or not expected:
            return None, f"label for snapshot {i} has no expected verdict"
        cases.append({"evidence": shown[i], "expected": expected})
    return cases, ""


def write_tool(snapshots: List[Dict[str, Any]], skill_text: str, *,
               llm_caller: Callable[..., Any], caps: Caps) -> Tuple[Optional[Dict[str, str]], str]:
    """({"tool.py", "cases.json", "skill_note.md"}, "") or (None, why). Two model calls."""
    shown, held = split_holdout(snapshots)
    if not held:
        return None, "not enough snapshots to hold any out"
    skill = skill_text.strip() or "(no skill text available; judge from the snapshots)"
    prompt = _PROMPT.format(skill=skill, commands=", ".join(sorted(caps.commands)),
                            urls=", ".join(caps.url_prefixes), snapshots=_numbered(shown))
    try:
        reply = _ask(llm_caller, "procedure_compile", prompt, 12000)
    except ValueError:
        return None, "the model's reply is not JSON"
    except Exception as exc:
        return None, f"the model call failed: {type(exc).__name__}: {exc}"
    if not isinstance(reply, dict):
        return None, "the model's reply is not a JSON object"
    tool, note = reply.get("tool.py"), reply.get("skill_note.md")
    if not isinstance(tool, str) or not tool.strip():
        return None, "the reply has no tool.py"
    if not isinstance(note, str) or not note.strip():
        return None, "the reply has no skill_note.md"
    cases, why = _cases(reply.get("labels"), shown)
    if cases is None:
        return None, why
    verdicts = verdicts_of(tool)
    if not verdicts:
        return None, "tool.py must define VERDICTS as a literal tuple of strings"
    try:
        labels = _ask(llm_caller, "procedure_compile_labels",
                      _LABEL_PROMPT.format(skill=skill, verdicts=", ".join(verdicts),
                                           snapshots=_numbered(held)), 2000)
    except ValueError:
        return None, "the held-out labeller's reply is not JSON"
    except Exception as exc:
        return None, f"the held-out labeller failed: {type(exc).__name__}: {exc}"
    held_cases, why = _cases(labels.get("labels") if isinstance(labels, dict) else None, held)
    if held_cases is None:
        return None, f"held-out labels: {why}"
    for c in held_cases:
        c["held_out"] = True
    return {"tool.py": tool, "cases.json": json.dumps(cases + held_cases, indent=1, ensure_ascii=False),
            "skill_note.md": note.strip() + "\n"}, ""
