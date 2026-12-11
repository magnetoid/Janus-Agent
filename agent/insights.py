"""
Session Insights Engine for Janus Agent.

Analyzes historical session data from the SQLite state database to produce
comprehensive usage insights — token consumption, cost estimates, tool usage
patterns, activity trends, model/platform breakdowns, and session metrics.

Inspired by Claude Code's /insights command, adapted for Janus Agent's
multi-platform architecture with additional cost estimation and platform
breakdown capabilities.

Usage:
    from agent.insights import InsightsEngine
    engine = InsightsEngine(db)
    report = engine.generate(days=30)
    print(engine.format_terminal(report))
"""

import json
import re
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Dict, List

from agent.usage_pricing import (
    CanonicalUsage,
    DEFAULT_PRICING,
    estimate_usage_cost,
    format_duration_compact,
    has_known_pricing,
)

_DEFAULT_PRICING = DEFAULT_PRICING


def _has_known_pricing(model_name: str, provider: str = None, base_url: str = None) -> bool:
    """Check if a model has known pricing (vs unknown/custom endpoint)."""
    return has_known_pricing(model_name, provider=provider, base_url=base_url)


def _estimate_cost(
    session_or_model: Dict[str, Any] | str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    provider: str = None,
    base_url: str = None,
) -> tuple[float, str]:
    """Estimate the USD cost for a session row or a model/token tuple."""
    if isinstance(session_or_model, dict):
        session = session_or_model
        model = session.get("model") or ""
        usage = CanonicalUsage(
            input_tokens=session.get("input_tokens") or 0,
            output_tokens=session.get("output_tokens") or 0,
            cache_read_tokens=session.get("cache_read_tokens") or 0,
            cache_write_tokens=session.get("cache_write_tokens") or 0,
        )
        provider = session.get("billing_provider")
        base_url = session.get("billing_base_url")
    else:
        model = session_or_model or ""
        usage = CanonicalUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
        )
    result = estimate_usage_cost(
        model,
        usage,
        provider=provider,
        base_url=base_url,
    )
    return float(result.amount_usd or 0.0), result.status


def _format_duration(seconds: float) -> str:
    """Format seconds into a human-readable duration string."""
    return format_duration_compact(seconds)


def _bar_chart(values: List[int], max_width: int = 20) -> List[str]:
    """Create simple horizontal bar chart strings from values."""
    peak = max(values) if values else 1
    if peak == 0:
        return ["" for _ in values]
    return ["█" * max(1, int(v / peak * max_width)) if v > 0 else "" for v in values]


class InsightsEngine:
    """
    Analyzes session history and produces usage insights.

    Works directly with a SessionDB instance (or raw sqlite3 connection)
    to query session and message data.
    """

    def __init__(self, db):
        """
        Initialize with a SessionDB instance.

        Args:
            db: A SessionDB instance (from janus_state.py)
        """
        self.db = db
        self._conn = db._conn

    def generate(self, days: int = 30, source: str = None) -> Dict[str, Any]:
        """
        Generate a complete insights report.

        Args:
            days: Number of days to look back (default: 30)
            source: Optional filter by source platform

        Returns:
            Dict with all computed insights
        """
        cutoff = time.time() - (days * 86400)

        # Gather raw data
        sessions = self._get_sessions(cutoff, source)
        tool_usage = self._get_tool_usage(cutoff, source)
        skill_usage = self._get_skill_usage(cutoff, source)
        message_stats = self._get_message_stats(cutoff, source)
        ledger = self._get_ledger_summary(days, source)

        if not sessions:
            return {
                "days": days,
                "source_filter": source,
                "empty": True,
                "ledger": ledger,
                "overview": {},
                "models": [],
                "platforms": [],
                "tools": [],
                "skills": {
                    "summary": {
                        "total_skill_loads": 0,
                        "total_skill_edits": 0,
                        "total_skill_actions": 0,
                        "distinct_skills_used": 0,
                    },
                    "top_skills": [],
                },
                "activity": {},
                "top_sessions": [],
            }

        # Compute insights
        overview = self._compute_overview(sessions, message_stats)
        models = self._compute_model_breakdown(sessions)
        platforms = self._compute_platform_breakdown(sessions)
        tools = self._compute_tool_breakdown(tool_usage)
        skills = self._compute_skill_breakdown(skill_usage)
        activity = self._compute_activity_patterns(sessions)
        top_sessions = self._compute_top_sessions(sessions)

        return {
            "days": days,
            "source_filter": source,
            "empty": False,
            "generated_at": time.time(),
            "overview": overview,
            "models": models,
            "platforms": platforms,
            "tools": tools,
            "skills": skills,
            "activity": activity,
            "top_sessions": top_sessions,
            "ledger": ledger,
        }

    def skill_breakdown(self, days: int = 30, source: str = None) -> Dict[str, Any]:
        """The ``skills`` part of :meth:`generate`, without building the rest."""
        cutoff = time.time() - (days * 86400)
        return self._compute_skill_breakdown(self._get_skill_usage(cutoff, source))

    # =========================================================================
    # Data gathering (SQL queries)
    # =========================================================================

    _GET_SESSION_SOURCES_ALL = "SELECT id, source FROM sessions"
    _GET_SESSION_SOURCES_WITH_SOURCE = "SELECT id, source FROM sessions WHERE source = ?"

    def _get_ledger_summary(self, days: int, source: str | None = None) -> Dict[str, Any]:
        """The per-turn spend ledger (agent/cost_ledger) over the same window.

        Unlike the token-derived estimates below, this is the spend that was
        actually *recorded* per API turn — the figure the rolling budget caps
        enforce — and it is the only place that knows which turns were unpriced.
        Mapping is over ALL sessions (not just the window) so a turn recorded
        today in a session started before the cutoff still lands on its platform.
        """
        from agent import cost_ledger

        try:
            if source:
                cursor = self._conn.execute(self._GET_SESSION_SOURCES_WITH_SOURCE, (source,))
            else:
                cursor = self._conn.execute(self._GET_SESSION_SOURCES_ALL)
            sources = {row[0]: row[1] for row in cursor.fetchall()}
        except Exception:
            sources = {}
        return cost_ledger.usage_summary(days=days, session_sources=sources, source=source)

    # Columns we actually need (skip system_prompt, model_config blobs)
    _SESSION_COLS = ("id, source, model, started_at, ended_at, "
                     "message_count, tool_call_count, input_tokens, output_tokens, "
                     "cache_read_tokens, cache_write_tokens, billing_provider, "
                     "billing_base_url, billing_mode, estimated_cost_usd, "
                     "actual_cost_usd, cost_status, cost_source")

    # Pre-computed query strings — f-string evaluated once at class definition,
    # not at runtime, so no user-controlled value can alter the query structure.
    _GET_SESSIONS_WITH_SOURCE = (
        f"SELECT {_SESSION_COLS} FROM sessions"
        " WHERE started_at >= ? AND source = ?"
        " ORDER BY started_at DESC"
    )
    _GET_SESSIONS_ALL = (
        f"SELECT {_SESSION_COLS} FROM sessions"
        " WHERE started_at >= ?"
        " ORDER BY started_at DESC"
    )

    def _get_sessions(self, cutoff: float, source: str = None) -> List[Dict]:
        """Fetch sessions within the time window."""
        if source:
            cursor = self._conn.execute(self._GET_SESSIONS_WITH_SOURCE, (cutoff, source))
        else:
            cursor = self._conn.execute(self._GET_SESSIONS_ALL, (cutoff,))
        return [dict(row) for row in cursor.fetchall()]

    def _get_tool_usage(self, cutoff: float, source: str = None) -> List[Dict]:
        """Get tool call counts from messages.

        Uses two sources:
        1. tool_name column on 'tool' role messages (set by gateway)
        2. tool_calls JSON on 'assistant' role messages (covers CLI where
           tool_name is not populated on tool responses)
        """
        tool_counts = Counter()

        # Source 1: explicit tool_name on tool response messages
        if source:
            cursor = self._conn.execute(
                """SELECT m.tool_name, COUNT(*) as count
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ? AND s.source = ?
                     AND m.role = 'tool' AND m.tool_name IS NOT NULL
                   GROUP BY m.tool_name
                   ORDER BY count DESC""",
                (cutoff, source),
            )
        else:
            cursor = self._conn.execute(
                """SELECT m.tool_name, COUNT(*) as count
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ?
                     AND m.role = 'tool' AND m.tool_name IS NOT NULL
                   GROUP BY m.tool_name
                   ORDER BY count DESC""",
                (cutoff,),
            )
        for row in cursor.fetchall():
            tool_counts[row["tool_name"]] += row["count"]

        # Source 2: extract from tool_calls JSON on assistant messages
        # (covers CLI sessions where tool_name is NULL on tool responses)
        if source:
            cursor2 = self._conn.execute(
                """SELECT m.tool_calls
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ? AND s.source = ?
                     AND m.role = 'assistant' AND m.tool_calls IS NOT NULL""",
                (cutoff, source),
            )
        else:
            cursor2 = self._conn.execute(
                """SELECT m.tool_calls
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ?
                     AND m.role = 'assistant' AND m.tool_calls IS NOT NULL""",
                (cutoff,),
            )

        tool_calls_counts = Counter()
        for row in cursor2.fetchall():
            try:
                calls = row["tool_calls"]
                if isinstance(calls, str):
                    calls = json.loads(calls)
                if isinstance(calls, list):
                    for call in calls:
                        func = call.get("function", {}) if isinstance(call, dict) else {}
                        name = func.get("name")
                        if name:
                            tool_calls_counts[name] += 1
            except (json.JSONDecodeError, TypeError, AttributeError):
                continue

        # Merge: prefer tool_name source, supplement with tool_calls source
        # for tools not already counted
        if not tool_counts and tool_calls_counts:
            # No tool_name data at all — use tool_calls exclusively
            tool_counts = tool_calls_counts
        elif tool_counts and tool_calls_counts:
            # Both sources have data — use whichever has the higher count per tool
            # (they may overlap, so take the max to avoid double-counting)
            all_tools = set(tool_counts) | set(tool_calls_counts)
            merged = Counter()
            for tool in all_tools:
                merged[tool] = max(tool_counts.get(tool, 0), tool_calls_counts.get(tool, 0))
            tool_counts = merged

        # Convert to the expected format
        return [
            {"tool_name": name, "count": count}
            for name, count in tool_counts.most_common()
        ]

    def _skill_call_rows(self, cutoff: float, source: str = None) -> List[Any]:
        """Assistant messages that may call a skill tool; callers check the names.

        Going through every message of the period means reading each row in
        full, which takes many seconds on a large store. The search index
        covers ``tool_calls`` and names the few rows that matter.
        """
        where = "s.started_at >= ? AND m.role = 'assistant' AND m.tool_calls IS NOT NULL"
        params: List[Any] = [cutoff]
        if source:
            where += " AND s.source = ?"
            params.append(source)

        if getattr(self.db, "_fts_enabled", False):
            try:
                # CROSS JOIN keeps the index lookup first.
                return self._conn.execute(
                    f"""SELECT m.tool_calls, m.timestamp
                        FROM messages_fts
                        CROSS JOIN messages m ON m.id = messages_fts.rowid
                        JOIN sessions s ON s.id = m.session_id
                        WHERE messages_fts MATCH ? AND {where}""",
                    ['"skill_view" OR "skill_manage"', *params],
                ).fetchall()
            except sqlite3.DatabaseError:
                pass  # Unusable index: the scan below gives the same answer.

        return self._conn.execute(
            f"""SELECT m.tool_calls, m.timestamp
                FROM messages m
                JOIN sessions s ON s.id = m.session_id
                WHERE {where} AND m.tool_calls LIKE '%skill_%'""",
            params,
        ).fetchall()

    # ------------------------------------------------------------------
    # Thinking report: failed and repeated tool calls
    # ------------------------------------------------------------------

    _CRON_SESSION_RE = re.compile(r"^cron_([0-9A-Za-z]+)_\d{8}_\d{4,6}$")

    def thinking_report(self, days: int = 30, source: str = None) -> Dict[str, Any]:
        """How often tool calls fail, and how often the same failing call is
        sent again: within a session, and across runs of one cron job.

        A call "repeats" when the same tool, with the same arguments, fails
        the same way again. Failure is judged by ``agent.display.
        _detect_tool_failure``, the test the CLI uses for its ``[error]`` tag.
        Reads only sessions that started in the window.
        """
        from agent.display import _detect_tool_failure

        cutoff = time.time() - days * 86400
        where = "s.started_at >= ?"
        params: List[Any] = [cutoff]
        if source:
            where += " AND s.source = ?"
            params.append(source)

        sessions = [dict(r) for r in self._conn.execute(
            f"""SELECT s.id, s.source, s.parent_session_id AS parent,
                       COALESCE(s.api_call_count, 0) AS api_calls,
                       COALESCE(s.reasoning_tokens, 0) AS reasoning,
                       COALESCE(s.output_tokens, 0) AS output
                FROM sessions s WHERE {where}""",
            params,
        ).fetchall()]

        # A session continued after compression (or a sub-agent) belongs to
        # the run that started it: failures and model calls are counted there.
        run_of = self._run_roots(sessions)

        # CROSS JOIN keeps the walk on the window's sessions, then each
        # session's own messages; nothing outside the window is read.
        rows = self._conn.execute(
            f"""SELECT s.id AS sid, m.role, m.tool_calls, m.tool_call_id,
                       m.tool_name, m.content
                FROM sessions s CROSS JOIN messages m ON m.session_id = s.id
                WHERE {where}
                  AND (m.role = 'tool'
                       OR (m.role = 'assistant' AND m.tool_calls IS NOT NULL))
                ORDER BY m.id""",
            params,
        )

        calls_by_id: Dict[tuple, tuple] = {}
        per_tool: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
        failures: Dict[str, Counter] = defaultdict(Counter)   # run -> signature -> n
        refusals: Counter = Counter()
        for row in rows:
            sid = row["sid"]
            if row["role"] == "assistant":
                for call_id, name, args in self._parse_tool_calls(row["tool_calls"]):
                    calls_by_id[(sid, call_id)] = (name, args)
                continue
            name, args = calls_by_id.pop((sid, row["tool_call_id"]), (row["tool_name"], ""))
            name = name or row["tool_name"] or "?"
            content = row["content"] or ""
            per_tool[name][0] += 1
            failed, suffix = _detect_tool_failure(name, content)
            if not failed:
                continue
            per_tool[name][1] += 1
            reason = self._refusal_reason(name, content)
            if reason:
                refusals[reason] += 1
            failures[run_of.get(sid, sid)][(name, args, self._error_identity(content, suffix))] += 1

        total_calls = sum(c for c, _ in per_tool.values())
        within = Counter()
        for sigs in failures.values():
            for sig, n in sigs.items():
                if n > 1:
                    within[sig] += n - 1

        run_api_calls: Counter = Counter()
        for sess in sessions:
            run_api_calls[run_of.get(sess["id"], sess["id"])] += sess["api_calls"]

        jobs: Dict[str, Dict[str, Any]] = {}
        for sess in sessions:
            if run_of.get(sess["id"], sess["id"]) != sess["id"]:
                continue  # a continuation, counted with its run
            m = self._CRON_SESSION_RE.match(sess["id"]) if sess["source"] == "cron" else None
            if not m:
                continue
            job = jobs.setdefault(m.group(1), {"runs": 0, "api_calls": 0, "failed": 0,
                                               "signatures": Counter()})
            job["runs"] += 1
            job["api_calls"] += run_api_calls[sess["id"]]
            sigs = failures.get(sess["id"], {})
            job["failed"] += sum(sigs.values())
            for sig in sigs:
                job["signatures"][sig] += 1

        cron_jobs = []
        for job_id, job in jobs.items():
            across = sum(n - 1 for n in job["signatures"].values() if n > 1)
            top = job["signatures"].most_common(1)
            cron_jobs.append({
                "job": job_id,
                "runs": job["runs"],
                "api_calls_per_run": round(job["api_calls"] / job["runs"], 1),
                "failed_calls": job["failed"],
                "repeats_across_runs": across,
                "top_repeat": self._signature_dict(top[0][0], top[0][1]) if top and top[0][1] > 1 else None,
            })
        cron_jobs.sort(key=lambda j: (j["repeats_across_runs"], j["runs"]), reverse=True)

        api = sorted(s["api_calls"] for s in sessions)
        output = sum(s["output"] for s in sessions)
        return {
            "days": days,
            "source_filter": source,
            "sessions": len(sessions),
            "api_calls_per_session": round(sum(api) / len(api), 1) if api else 0,
            "api_calls_p90": api[int(0.9 * (len(api) - 1))] if api else 0,
            "reasoning_share": round(sum(s["reasoning"] for s in sessions) / output, 3) if output else None,
            "tool_calls": total_calls,
            "tools": sorted(
                ({"tool": t, "calls": c, "failed": f, "failure_rate": round(f / c, 3)}
                 for t, (c, f) in per_tool.items()),
                key=lambda t: t["calls"], reverse=True,
            ),
            "repeats": {
                "within_session": sum(within.values()),
                "per_100_calls": round(100 * sum(within.values()) / total_calls, 2) if total_calls else 0.0,
                "top": [self._signature_dict(sig, n) for sig, n in within.most_common(10)],
            },
            "refusals": [{"reason": r, "count": n} for r, n in refusals.most_common()],
            "cron_jobs": cron_jobs,
            "verification": self._verification_counts({s["id"] for s in sessions}),
        }

    @staticmethod
    def _run_roots(sessions: List[Dict[str, Any]]) -> Dict[str, str]:
        """Session id -> id of the run it continues, following parent links
        among the sessions in the window."""
        parent = {s["id"]: s.get("parent") for s in sessions}
        roots: Dict[str, str] = {}
        for sid in parent:
            seen, cur = {sid}, sid
            while parent.get(cur) in parent and parent[cur] not in seen:
                cur = parent[cur]
                seen.add(cur)
            roots[sid] = cur
        return roots

    @staticmethod
    def _error_identity(content: str, suffix: str) -> str:
        """What went wrong, in full, so two different failures of the same
        call are not counted as one repeated: the whole error message, or for
        a command with none, its exit code and last line of output."""
        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return content.strip()[-300:] or suffix.strip()
        if not isinstance(data, dict):
            return suffix.strip()
        error = data.get("error") or data.get("message")
        if error:
            return str(error).strip()
        if data.get("exit_code") is not None:
            lines = [ln for ln in str(data.get("output") or "").splitlines() if ln.strip()]
            return f"exit {data['exit_code']}: {lines[-1].strip()[:300] if lines else ''}"
        return suffix.strip()

    @staticmethod
    def _parse_tool_calls(raw: Any) -> List[tuple]:
        """``(call_id, tool_name, canonical_args)`` for each call in a message."""
        from agent.tool_guardrails import canonical_tool_args

        try:
            calls = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            return []
        out = []
        for call in calls if isinstance(calls, list) else []:
            if not isinstance(call, dict):
                continue
            func = call.get("function") or {}
            args = func.get("arguments")
            try:
                parsed = json.loads(args) if isinstance(args, str) else args
                args = canonical_tool_args(parsed) if isinstance(parsed, dict) else str(args or "")
            except (json.JSONDecodeError, TypeError):
                args = str(args)
            out.append((call.get("id") or call.get("call_id"), func.get("name"), args))
        return out

    @staticmethod
    def _refusal_reason(tool_name: str, content: str) -> str:
        """The reason a terminal command was turned away before it ran, or ""."""
        if tool_name != "terminal":
            return ""
        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return ""
        if not isinstance(data, dict) or data.get("exit_code") != -1:
            return ""
        error = str(data.get("error") or "").strip()
        if not error or data.get("output"):
            return ""
        first = error.split(". ")[0].split(" but ")[0]
        return first[:100]

    @staticmethod
    def _signature_dict(sig: tuple, count: int) -> Dict[str, Any]:
        tool, args, reason = sig
        args = args if len(args) <= 80 else args[:77] + "..."
        reason = reason if len(reason) <= 120 else reason[:117] + "..."
        return {"tool": tool, "args": args, "error": reason, "count": count}

    @staticmethod
    def _verification_counts(session_ids: set) -> Dict[str, int]:
        """Outcomes recorded for these sessions, by how they were decided."""
        counts = {"pass": 0, "fail": 0, "classified": 0}
        try:
            from agent.outcome_tracker import load
            records = load()
        except Exception:
            return counts
        for rec in records:
            if rec.get("session_id") not in session_ids:
                continue
            verdict = rec.get("verification") or ""
            counts[verdict if verdict in ("pass", "fail") else "classified"] += 1
        return counts

    def format_thinking(self, report: Dict[str, Any]) -> str:
        """The thinking report as terminal text."""
        src = f", source {report['source_filter']}" if report.get("source_filter") else ""
        lines = [f"Thinking report, last {report['days']} days{src}",
                 f"  sessions {report['sessions']}, model calls per session "
                 f"{report['api_calls_per_session']} (90th percentile {report['api_calls_p90']})"]
        if report["reasoning_share"] is not None:
            lines.append(f"  reasoning tokens: {report['reasoning_share']:.0%} of output")
        v = report["verification"]
        lines.append(f"  outcomes: {v['pass']} verified pass, {v['fail']} verified fail, "
                     f"{v['classified']} classified only")
        lines.append("")
        lines.append("Tool calls that failed")
        for t in report["tools"][:12]:
            lines.append(f"  {t['tool']:<20} {t['calls']:>7} calls  {t['failed']:>6} failed  "
                         f"{t['failure_rate']:>6.1%}")
        r = report["repeats"]
        lines.append("")
        lines.append(f"Same failing call sent again: {r['within_session']} "
                     f"({r['per_100_calls']} per 100 calls)")
        for sig in r["top"]:
            lines.append(f"  {sig['count']:>4}x {sig['tool']} {sig['args']}  {sig['error']}")
        if report["refusals"]:
            lines.append("")
            lines.append("Commands refused before they ran")
            for ref in report["refusals"][:8]:
                lines.append(f"  {ref['count']:>5}  {ref['reason']}")
        jobs = [j for j in report["cron_jobs"] if j["repeats_across_runs"]][:10]
        if jobs:
            lines.append("")
            lines.append("Cron jobs that repeat a failure from an earlier run")
            for j in jobs:
                top = j["top_repeat"]
                hint = f"  e.g. {top['tool']} {top['args']}" if top else ""
                lines.append(f"  {j['job']}: {j['runs']} runs, {j['api_calls_per_run']} model calls/run, "
                             f"{j['repeats_across_runs']} repeats{hint}")
        return "\n".join(lines)

    def _get_skill_usage(self, cutoff: float, source: str = None) -> List[Dict]:
        """Extract per-skill usage from assistant tool calls."""
        skill_counts: Dict[str, Dict[str, Any]] = {}

        for row in self._skill_call_rows(cutoff, source):
            try:
                calls = row["tool_calls"]
                if isinstance(calls, str):
                    calls = json.loads(calls)
                if not isinstance(calls, list):
                    continue
            except (json.JSONDecodeError, TypeError):
                continue

            timestamp = row["timestamp"]
            for call in calls:
                if not isinstance(call, dict):
                    continue
                func = call.get("function", {})
                tool_name = func.get("name")
                if tool_name not in {"skill_view", "skill_manage"}:
                    continue

                args = func.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (json.JSONDecodeError, TypeError):
                        continue
                if not isinstance(args, dict):
                    continue

                skill_name = args.get("name")
                if not isinstance(skill_name, str) or not skill_name.strip():
                    continue

                entry = skill_counts.setdefault(
                    skill_name,
                    {
                        "skill": skill_name,
                        "view_count": 0,
                        "manage_count": 0,
                        "last_used_at": None,
                    },
                )
                if tool_name == "skill_view":
                    entry["view_count"] += 1
                else:
                    entry["manage_count"] += 1

                if timestamp is not None and (
                    entry["last_used_at"] is None or timestamp > entry["last_used_at"]
                ):
                    entry["last_used_at"] = timestamp

        return list(skill_counts.values())

    def _get_message_stats(self, cutoff: float, source: str = None) -> Dict:
        """Get aggregate message statistics."""
        if source:
            cursor = self._conn.execute(
                """SELECT
                     COUNT(*) as total_messages,
                     SUM(CASE WHEN m.role = 'user' THEN 1 ELSE 0 END) as user_messages,
                     SUM(CASE WHEN m.role = 'assistant' THEN 1 ELSE 0 END) as assistant_messages,
                     SUM(CASE WHEN m.role = 'tool' THEN 1 ELSE 0 END) as tool_messages
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ? AND s.source = ?""",
                (cutoff, source),
            )
        else:
            cursor = self._conn.execute(
                """SELECT
                     COUNT(*) as total_messages,
                     SUM(CASE WHEN m.role = 'user' THEN 1 ELSE 0 END) as user_messages,
                     SUM(CASE WHEN m.role = 'assistant' THEN 1 ELSE 0 END) as assistant_messages,
                     SUM(CASE WHEN m.role = 'tool' THEN 1 ELSE 0 END) as tool_messages
                   FROM messages m
                   JOIN sessions s ON s.id = m.session_id
                   WHERE s.started_at >= ?""",
                (cutoff,),
            )
        row = cursor.fetchone()
        return dict(row) if row else {
            "total_messages": 0, "user_messages": 0,
            "assistant_messages": 0, "tool_messages": 0,
        }

    # =========================================================================
    # Computation
    # =========================================================================

    def _compute_overview(self, sessions: List[Dict], message_stats: Dict) -> Dict:
        """Compute high-level overview statistics."""
        total_input = sum(s.get("input_tokens") or 0 for s in sessions)
        total_output = sum(s.get("output_tokens") or 0 for s in sessions)
        total_cache_read = sum(s.get("cache_read_tokens") or 0 for s in sessions)
        total_cache_write = sum(s.get("cache_write_tokens") or 0 for s in sessions)
        total_tokens = total_input + total_output + total_cache_read + total_cache_write
        total_tool_calls = sum(s.get("tool_call_count") or 0 for s in sessions)
        total_messages = sum(s.get("message_count") or 0 for s in sessions)

        # Cost estimation (weighted by model)
        total_cost = 0.0
        actual_cost = 0.0
        models_with_pricing = set()
        models_without_pricing = set()
        unknown_cost_sessions = 0
        included_cost_sessions = 0
        for s in sessions:
            model = s.get("model") or ""
            estimated, status = _estimate_cost(s)
            total_cost += estimated
            actual_cost += s.get("actual_cost_usd") or 0.0
            display = model.split("/")[-1] if "/" in model else (model or "unknown")
            if status == "included":
                included_cost_sessions += 1
            elif status == "unknown":
                unknown_cost_sessions += 1
            if _has_known_pricing(model, s.get("billing_provider"), s.get("billing_base_url")):
                models_with_pricing.add(display)
            else:
                models_without_pricing.add(display)

        # Session duration stats (guard against negative durations from clock drift)
        durations = []
        for s in sessions:
            start = s.get("started_at")
            end = s.get("ended_at")
            if start and end and end > start:
                durations.append(end - start)

        total_hours = sum(durations) / 3600 if durations else 0
        avg_duration = sum(durations) / len(durations) if durations else 0

        # Earliest and latest session
        started_timestamps = [s["started_at"] for s in sessions if s.get("started_at")]
        date_range_start = min(started_timestamps) if started_timestamps else None
        date_range_end = max(started_timestamps) if started_timestamps else None

        return {
            "total_sessions": len(sessions),
            "total_messages": total_messages,
            "total_tool_calls": total_tool_calls,
            "total_input_tokens": total_input,
            "total_output_tokens": total_output,
            "total_cache_read_tokens": total_cache_read,
            "total_cache_write_tokens": total_cache_write,
            "total_tokens": total_tokens,
            "estimated_cost": total_cost,
            "actual_cost": actual_cost,
            "total_hours": total_hours,
            "avg_session_duration": avg_duration,
            "avg_messages_per_session": total_messages / len(sessions) if sessions else 0,
            "avg_tokens_per_session": total_tokens / len(sessions) if sessions else 0,
            "user_messages": message_stats.get("user_messages") or 0,
            "assistant_messages": message_stats.get("assistant_messages") or 0,
            "tool_messages": message_stats.get("tool_messages") or 0,
            "date_range_start": date_range_start,
            "date_range_end": date_range_end,
            "models_with_pricing": sorted(models_with_pricing),
            "models_without_pricing": sorted(models_without_pricing),
            "unknown_cost_sessions": unknown_cost_sessions,
            "included_cost_sessions": included_cost_sessions,
        }

    def _compute_model_breakdown(self, sessions: List[Dict]) -> List[Dict]:
        """Break down usage by model."""
        model_data = defaultdict(lambda: {
            "sessions": 0, "input_tokens": 0, "output_tokens": 0,
            "cache_read_tokens": 0, "cache_write_tokens": 0,
            "total_tokens": 0, "tool_calls": 0, "cost": 0.0,
        })

        for s in sessions:
            model = s.get("model") or "unknown"
            # Normalize: strip provider prefix for display
            display_model = model.split("/")[-1] if "/" in model else model
            d = model_data[display_model]
            d["sessions"] += 1
            inp = s.get("input_tokens") or 0
            out = s.get("output_tokens") or 0
            cache_read = s.get("cache_read_tokens") or 0
            cache_write = s.get("cache_write_tokens") or 0
            d["input_tokens"] += inp
            d["output_tokens"] += out
            d["cache_read_tokens"] += cache_read
            d["cache_write_tokens"] += cache_write
            d["total_tokens"] += inp + out + cache_read + cache_write
            d["tool_calls"] += s.get("tool_call_count") or 0
            estimate, status = _estimate_cost(s)
            d["cost"] += estimate
            d["has_pricing"] = _has_known_pricing(model, s.get("billing_provider"), s.get("billing_base_url"))
            d["cost_status"] = status

        result = [
            {"model": model, **data}
            for model, data in model_data.items()
        ]
        # Sort by tokens first, fall back to session count when tokens are 0
        result.sort(key=lambda x: (x["total_tokens"], x["sessions"]), reverse=True)
        return result

    def _compute_platform_breakdown(self, sessions: List[Dict]) -> List[Dict]:
        """Break down usage by platform/source."""
        platform_data = defaultdict(lambda: {
            "sessions": 0, "messages": 0, "input_tokens": 0,
            "output_tokens": 0, "cache_read_tokens": 0,
            "cache_write_tokens": 0, "total_tokens": 0, "tool_calls": 0,
        })

        for s in sessions:
            source = s.get("source") or "unknown"
            d = platform_data[source]
            d["sessions"] += 1
            d["messages"] += s.get("message_count") or 0
            inp = s.get("input_tokens") or 0
            out = s.get("output_tokens") or 0
            cache_read = s.get("cache_read_tokens") or 0
            cache_write = s.get("cache_write_tokens") or 0
            d["input_tokens"] += inp
            d["output_tokens"] += out
            d["cache_read_tokens"] += cache_read
            d["cache_write_tokens"] += cache_write
            d["total_tokens"] += inp + out + cache_read + cache_write
            d["tool_calls"] += s.get("tool_call_count") or 0

        result = [
            {"platform": platform, **data}
            for platform, data in platform_data.items()
        ]
        result.sort(key=lambda x: x["sessions"], reverse=True)
        return result

    def _compute_tool_breakdown(self, tool_usage: List[Dict]) -> List[Dict]:
        """Process tool usage data into a ranked list with percentages."""
        total_calls = sum(t["count"] for t in tool_usage) if tool_usage else 0
        result = []
        for t in tool_usage:
            pct = (t["count"] / total_calls * 100) if total_calls else 0
            result.append({
                "tool": t["tool_name"],
                "count": t["count"],
                "percentage": pct,
            })
        return result

    def _compute_skill_breakdown(self, skill_usage: List[Dict]) -> Dict[str, Any]:
        """Process per-skill usage into summary + ranked list."""
        total_skill_loads = sum(s["view_count"] for s in skill_usage) if skill_usage else 0
        total_skill_edits = sum(s["manage_count"] for s in skill_usage) if skill_usage else 0
        total_skill_actions = total_skill_loads + total_skill_edits

        top_skills = []
        for skill in skill_usage:
            total_count = skill["view_count"] + skill["manage_count"]
            percentage = (total_count / total_skill_actions * 100) if total_skill_actions else 0
            top_skills.append({
                "skill": skill["skill"],
                "view_count": skill["view_count"],
                "manage_count": skill["manage_count"],
                "total_count": total_count,
                "percentage": percentage,
                "last_used_at": skill.get("last_used_at"),
            })

        top_skills.sort(
            key=lambda s: (
                s["total_count"],
                s["view_count"],
                s["manage_count"],
                s["last_used_at"] or 0,
                s["skill"],
            ),
            reverse=True,
        )

        return {
            "summary": {
                "total_skill_loads": total_skill_loads,
                "total_skill_edits": total_skill_edits,
                "total_skill_actions": total_skill_actions,
                "distinct_skills_used": len(skill_usage),
            },
            "top_skills": top_skills,
        }

    def _compute_activity_patterns(self, sessions: List[Dict]) -> Dict:
        """Analyze activity patterns by day of week and hour."""
        day_counts = Counter()  # 0=Monday ... 6=Sunday
        hour_counts = Counter()
        daily_counts = Counter()  # date string -> count

        for s in sessions:
            ts = s.get("started_at")
            if not ts:
                continue
            dt = datetime.fromtimestamp(ts)
            day_counts[dt.weekday()] += 1
            hour_counts[dt.hour] += 1
            daily_counts[dt.strftime("%Y-%m-%d")] += 1

        day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        day_breakdown = [
            {"day": day_names[i], "count": day_counts.get(i, 0)}
            for i in range(7)
        ]

        hour_breakdown = [
            {"hour": i, "count": hour_counts.get(i, 0)}
            for i in range(24)
        ]

        # Busiest day and hour
        busiest_day = max(day_breakdown, key=lambda x: x["count"]) if day_breakdown else None
        busiest_hour = max(hour_breakdown, key=lambda x: x["count"]) if hour_breakdown else None

        # Active days (days with at least one session)
        active_days = len(daily_counts)

        # Streak calculation
        if daily_counts:
            all_dates = sorted(daily_counts.keys())
            current_streak = 1
            max_streak = 1
            for i in range(1, len(all_dates)):
                d1 = datetime.strptime(all_dates[i - 1], "%Y-%m-%d")
                d2 = datetime.strptime(all_dates[i], "%Y-%m-%d")
                if (d2 - d1).days == 1:
                    current_streak += 1
                    max_streak = max(max_streak, current_streak)
                else:
                    current_streak = 1
        else:
            max_streak = 0

        return {
            "by_day": day_breakdown,
            "by_hour": hour_breakdown,
            "busiest_day": busiest_day,
            "busiest_hour": busiest_hour,
            "active_days": active_days,
            "max_streak": max_streak,
        }

    def _compute_top_sessions(self, sessions: List[Dict]) -> List[Dict]:
        """Find notable sessions (longest, most messages, most tokens)."""
        top = []

        # Longest by duration
        sessions_with_duration = [
            s for s in sessions
            if s.get("started_at") and s.get("ended_at")
        ]
        if sessions_with_duration:
            longest = max(
                sessions_with_duration,
                key=lambda s: (s["ended_at"] - s["started_at"]),
            )
            dur = longest["ended_at"] - longest["started_at"]
            top.append({
                "label": "Longest session",
                "session_id": longest["id"][:16],
                "value": _format_duration(dur),
                "date": datetime.fromtimestamp(longest["started_at"]).strftime("%b %d"),
            })

        # Most messages
        most_msgs = max(sessions, key=lambda s: s.get("message_count") or 0)
        if (most_msgs.get("message_count") or 0) > 0:
            top.append({
                "label": "Most messages",
                "session_id": most_msgs["id"][:16],
                "value": f"{most_msgs['message_count']} msgs",
                "date": datetime.fromtimestamp(most_msgs["started_at"]).strftime("%b %d") if most_msgs.get("started_at") else "?",
            })

        # Most tokens
        most_tokens = max(
            sessions,
            key=lambda s: (s.get("input_tokens") or 0) + (s.get("output_tokens") or 0),
        )
        token_total = (most_tokens.get("input_tokens") or 0) + (most_tokens.get("output_tokens") or 0)
        if token_total > 0:
            top.append({
                "label": "Most tokens",
                "session_id": most_tokens["id"][:16],
                "value": f"{token_total:,} tokens",
                "date": datetime.fromtimestamp(most_tokens["started_at"]).strftime("%b %d") if most_tokens.get("started_at") else "?",
            })

        # Most tool calls
        most_tools = max(sessions, key=lambda s: s.get("tool_call_count") or 0)
        if (most_tools.get("tool_call_count") or 0) > 0:
            top.append({
                "label": "Most tool calls",
                "session_id": most_tools["id"][:16],
                "value": f"{most_tools['tool_call_count']} calls",
                "date": datetime.fromtimestamp(most_tools["started_at"]).strftime("%b %d") if most_tools.get("started_at") else "?",
            })

        return top

    # =========================================================================
    # Formatting
    # =========================================================================

    def format_terminal(self, report: Dict) -> str:
        """Format the insights report for terminal display (CLI)."""
        if report.get("empty"):
            days = report.get("days", 30)
            src = f" (source: {report['source_filter']})" if report.get("source_filter") else ""
            lines = [f"  No sessions found in the last {days} days{src}."]
            # Turns from a session that started before the window (e.g. a resumed
            # session with --days 1) still land in the ledger — don't hide them.
            ledger = report.get("ledger") or {}
            if ledger.get("turns"):
                lines.append("")
                lines.extend(self._format_ledger_terminal(ledger, days))
            return "\n".join(lines)

        lines = []
        o = report["overview"]
        days = report["days"]
        src_filter = report.get("source_filter")

        # Header
        lines.append("")
        lines.append("  ╔══════════════════════════════════════════════════════════╗")
        lines.append("  ║                    📊 Janus Insights                    ║")
        period_label = f"Last {days} days"
        if src_filter:
            period_label += f" ({src_filter})"
        padding = 58 - len(period_label) - 2
        left_pad = padding // 2
        right_pad = padding - left_pad
        lines.append(f"  ║{' ' * left_pad} {period_label} {' ' * right_pad}║")
        lines.append("  ╚══════════════════════════════════════════════════════════╝")
        lines.append("")

        # Date range
        if o.get("date_range_start") and o.get("date_range_end"):
            start_str = datetime.fromtimestamp(o["date_range_start"]).strftime("%b %d, %Y")
            end_str = datetime.fromtimestamp(o["date_range_end"]).strftime("%b %d, %Y")
            lines.append(f"  Period: {start_str} — {end_str}")
            lines.append("")

        # Overview
        lines.append("  📋 Overview")
        lines.append("  " + "─" * 56)
        lines.append(f"  Sessions:          {o['total_sessions']:<12}  Messages:        {o['total_messages']:,}")
        lines.append(f"  Tool calls:        {o['total_tool_calls']:<12,}  User messages:   {o['user_messages']:,}")
        lines.append(f"  Input tokens:      {o['total_input_tokens']:<12,}  Output tokens:   {o['total_output_tokens']:,}")
        lines.append(f"  Total tokens:      {o['total_tokens']:,}")
        if o["total_hours"] > 0:
            lines.append(f"  Active time:       ~{_format_duration(o['total_hours'] * 3600):<11}  Avg session:     ~{_format_duration(o['avg_session_duration'])}")
        lines.append(f"  Avg msgs/session:  {o['avg_messages_per_session']:.1f}")
        lines.append("")

        # Spend ledger — recorded per-turn cost (what the budget caps enforce)
        lines.extend(self._format_ledger_terminal(report.get("ledger") or {}, days))

        # Model breakdown
        if report["models"]:
            lines.append("  🤖 Models Used")
            lines.append("  " + "─" * 56)
            lines.append(f"  {'Model':<30} {'Sessions':>8} {'Tokens':>12}")
            for m in report["models"]:
                model_name = m["model"][:28]
                lines.append(f"  {model_name:<30} {m['sessions']:>8} {m['total_tokens']:>12,}")
            lines.append("")

        # Platform breakdown
        if len(report["platforms"]) > 1 or (report["platforms"] and report["platforms"][0]["platform"] != "cli"):
            lines.append("  📱 Platforms")
            lines.append("  " + "─" * 56)
            lines.append(f"  {'Platform':<14} {'Sessions':>8} {'Messages':>10} {'Tokens':>14}")
            for p in report["platforms"]:
                lines.append(f"  {p['platform']:<14} {p['sessions']:>8} {p['messages']:>10,} {p['total_tokens']:>14,}")
            lines.append("")

        # Tool usage
        if report["tools"]:
            lines.append("  🔧 Top Tools")
            lines.append("  " + "─" * 56)
            lines.append(f"  {'Tool':<28} {'Calls':>8} {'%':>8}")
            for t in report["tools"][:15]:  # Top 15
                lines.append(f"  {t['tool']:<28} {t['count']:>8,} {t['percentage']:>7.1f}%")
            if len(report["tools"]) > 15:
                lines.append(f"  ... and {len(report['tools']) - 15} more tools")
            lines.append("")

        # Skill usage
        skills = report.get("skills", {})
        top_skills = skills.get("top_skills", [])
        if top_skills:
            lines.append("  🧠 Top Skills")
            lines.append("  " + "─" * 56)
            lines.append(f"  {'Skill':<28} {'Loads':>7} {'Edits':>7} {'Last used':>11}")
            for skill in top_skills[:10]:
                last_used = "—"
                if skill.get("last_used_at"):
                    last_used = datetime.fromtimestamp(skill["last_used_at"]).strftime("%b %d")
                lines.append(
                    f"  {skill['skill'][:28]:<28} {skill['view_count']:>7,} {skill['manage_count']:>7,} {last_used:>11}"
                )
            summary = skills.get("summary", {})
            lines.append(
                f"  Distinct skills: {summary.get('distinct_skills_used', 0)}  "
                f"Loads: {summary.get('total_skill_loads', 0):,}  "
                f"Edits: {summary.get('total_skill_edits', 0):,}"
            )
            lines.append("")

        # Activity patterns
        act = report.get("activity", {})
        if act.get("by_day"):
            lines.append("  📅 Activity Patterns")
            lines.append("  " + "─" * 56)

            # Day of week chart
            day_values = [d["count"] for d in act["by_day"]]
            bars = _bar_chart(day_values, max_width=15)
            for i, d in enumerate(act["by_day"]):
                bar = bars[i]
                lines.append(f"  {d['day']}  {bar:<15} {d['count']}")

            lines.append("")

            # Peak hours (show top 5 busiest hours)
            busy_hours = sorted(act["by_hour"], key=lambda x: x["count"], reverse=True)
            busy_hours = [h for h in busy_hours if h["count"] > 0][:5]
            if busy_hours:
                hour_strs = []
                for h in busy_hours:
                    hr = h["hour"]
                    ampm = "AM" if hr < 12 else "PM"
                    display_hr = hr % 12 or 12
                    hour_strs.append(f"{display_hr}{ampm} ({h['count']})")
                lines.append(f"  Peak hours: {', '.join(hour_strs)}")

            if act.get("active_days"):
                lines.append(f"  Active days: {act['active_days']}")
            if act.get("max_streak") and act["max_streak"] > 1:
                lines.append(f"  Best streak: {act['max_streak']} consecutive days")
            lines.append("")

        # Notable sessions
        if report.get("top_sessions"):
            lines.append("  🏆 Notable Sessions")
            lines.append("  " + "─" * 56)
            for ts in report["top_sessions"]:
                lines.append(f"  {ts['label']:<20} {ts['value']:<18} ({ts['date']}, {ts['session_id']})")
            lines.append("")

        return "\n".join(lines)

    @staticmethod
    def _format_ledger_terminal(ledger: Dict[str, Any], days: int) -> List[str]:
        lines = ["  💳 Spend ledger (recorded per turn)", "  " + "─" * 56]
        if not ledger or not ledger.get("turns"):
            lines.append(f"  No ledger rows in the last {days} days — the ledger records")
            lines.append("  every API turn once a session makes one.")
            lines.append("")
            return lines
        lines.append(
            f"  Recorded spend:    ${ledger['total_usd']:<11.2f}  Turns: {ledger['turns']:,}"
            f"  Sessions: {ledger['sessions']:,}"
        )
        if ledger.get("unpriced_turns"):
            lines.append(
                f"  ⚠ {ledger['unpriced_turns']} unpriced turn(s) — model had no pricing; "
                f"counted at a conservative ${ledger['estimated_usd']:.2f}"
            )
            lines.append("    (rate: budget.unpriced_usd_per_1k_tokens)")
        lines.append(f"  {'Model':<30} {'Turns':>6} {'Tokens':>12} {'Cost':>10}")
        for m in ledger["by_model"][:8]:
            tokens = m["input_tokens"] + m["output_tokens"]
            flag = " *" if m.get("unpriced_turns") else ""
            lines.append(f"  {m['model'][:28]:<30} {m['turns']:>6,} {tokens:>12,} ${m['cost_usd']:>9.2f}{flag}")
        if len(ledger["by_source"]) > 1:
            lines.append(f"  {'Platform':<30} {'Turns':>6} {'Sessions':>12} {'Cost':>10}")
            for p in ledger["by_source"]:
                lines.append(f"  {p['source'][:28]:<30} {p['turns']:>6,} {p['sessions']:>12,} ${p['cost_usd']:>9.2f}")
        lines.append("")
        return lines

    @staticmethod
    def _format_ledger_gateway_line(ledger: Dict[str, Any]) -> str:
        """One-line ledger summary for messaging output; empty when no turns."""
        if not ledger.get("turns"):
            return ""
        note = (f" ({ledger['unpriced_turns']} unpriced turn(s) estimated)"
                if ledger.get("unpriced_turns") else "")
        return (f"**💳 Ledger:** ${ledger['total_usd']:.2f} recorded over "
                f"{ledger['turns']:,} turns{note}")

    def format_gateway(self, report: Dict) -> str:
        """Format the insights report for gateway/messaging (shorter)."""
        if report.get("empty"):
            days = report.get("days", 30)
            lines = [f"No sessions found in the last {days} days."]
            ledger_line = self._format_ledger_gateway_line(report.get("ledger") or {})
            if ledger_line:
                lines.append(ledger_line)
            return "\n".join(lines)

        lines = []
        o = report["overview"]
        days = report["days"]

        lines.append(f"📊 **Janus Insights** — Last {days} days\n")

        # Overview
        lines.append(f"**Sessions:** {o['total_sessions']} | **Messages:** {o['total_messages']:,} | **Tool calls:** {o['total_tool_calls']:,}")
        lines.append(f"**Tokens:** {o['total_tokens']:,} (in: {o['total_input_tokens']:,} / out: {o['total_output_tokens']:,})")
        if o["total_hours"] > 0:
            lines.append(f"**Active time:** ~{_format_duration(o['total_hours'] * 3600)} | **Avg session:** ~{_format_duration(o['avg_session_duration'])}")
        ledger_line = self._format_ledger_gateway_line(report.get("ledger") or {})
        if ledger_line:
            lines.append(ledger_line)
        lines.append("")

        # Models (top 5)
        if report["models"]:
            lines.append("**🤖 Models:**")
            for m in report["models"][:5]:
                lines.append(f"  {m['model'][:25]} — {m['sessions']} sessions, {m['total_tokens']:,} tokens")
            lines.append("")

        # Platforms (if multi-platform)
        if len(report["platforms"]) > 1:
            lines.append("**📱 Platforms:**")
            for p in report["platforms"]:
                lines.append(f"  {p['platform']} — {p['sessions']} sessions, {p['messages']:,} msgs")
            lines.append("")

        # Tools (top 8)
        if report["tools"]:
            lines.append("**🔧 Top Tools:**")
            for t in report["tools"][:8]:
                lines.append(f"  {t['tool']} — {t['count']:,} calls ({t['percentage']:.1f}%)")
            lines.append("")

        skills = report.get("skills", {})
        if skills.get("top_skills"):
            lines.append("**🧠 Top Skills:**")
            for skill in skills["top_skills"][:5]:
                suffix = ""
                if skill.get("last_used_at"):
                    suffix = f", last used {datetime.fromtimestamp(skill['last_used_at']).strftime('%b %d')}"
                lines.append(
                    f"  {skill['skill']} — {skill['view_count']:,} loads, {skill['manage_count']:,} edits{suffix}"
                )
            lines.append("")

        # Activity summary
        act = report.get("activity", {})
        if act.get("busiest_day") and act.get("busiest_hour"):
            hr = act["busiest_hour"]["hour"]
            ampm = "AM" if hr < 12 else "PM"
            display_hr = hr % 12 or 12
            lines.append(f"**📅 Busiest:** {act['busiest_day']['day']}s ({act['busiest_day']['count']} sessions), {display_hr}{ampm} ({act['busiest_hour']['count']} sessions)")
            if act.get("active_days"):
                lines.append(f"**Active days:** {act['active_days']}", )
            if act.get("max_streak", 0) > 1:
                lines.append(f"**Best streak:** {act['max_streak']} consecutive days")

        return "\n".join(lines)
