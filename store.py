"""
store.py — SQLite persistence for Bug Bounty Scout.

Two tables:
  programs  — scouted bug bounty programs + recon data + probe guide
  findings  — per-finding vulnerability reports + full lifecycle tracking
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from config import DB_PATH


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS programs (
    id              TEXT PRIMARY KEY,
    platform        TEXT NOT NULL,          -- hackerone | bugcrowd | intigriti | other
    name            TEXT NOT NULL,
    url             TEXT NOT NULL UNIQUE,
    max_reward_usd  REAL DEFAULT 0,
    scope_assets    TEXT DEFAULT '[]',      -- JSON list of in-scope domains/assets
    out_of_scope    TEXT DEFAULT '[]',      -- JSON list of OOS items
    tech_signals    TEXT DEFAULT '{}',      -- JSON: headers, frameworks, stack hints
    disclosed_count INTEGER DEFAULT 0,      -- # of publicly disclosed past reports
    probe_guide     TEXT DEFAULT '[]',      -- JSON list of probe items from Claude
    status          TEXT DEFAULT 'active',  -- active | archived
    added_at        TEXT DEFAULT (datetime('now')),
    analysed_at     TEXT
);

CREATE TABLE IF NOT EXISTS findings (
    id              TEXT PRIMARY KEY,
    program_id      TEXT NOT NULL REFERENCES programs(id),
    probe_item_ref  TEXT,                   -- which probe guide item this targets (optional)
    vuln_description TEXT NOT NULL,         -- user's plain-language description
    draft_report    TEXT DEFAULT '{}',      -- JSON: structured report from Claude
    status          TEXT DEFAULT 'draft',   -- draft|submitted|triaged|needs_info|accepted|duplicate|paid
    submitted_at    TEXT,
    triaged_at      TEXT,
    resolved_at     TEXT,
    payout_usd      REAL,                   -- filled on 'paid' transition
    notes           TEXT DEFAULT '',        -- freeform notes (e.g. what platform said)
    created_at      TEXT DEFAULT (datetime('now')),
    updated_at      TEXT DEFAULT (datetime('now'))
);
"""

# Allowed status transitions
_TRANSITIONS: dict[str, list[str]] = {
    "draft":      ["submitted", "duplicate"],
    "submitted":  ["triaged", "needs_info", "duplicate"],
    "triaged":    ["accepted", "needs_info", "duplicate"],
    "needs_info": ["submitted", "duplicate"],
    "accepted":   ["paid", "duplicate"],
    "duplicate":  [],   # terminal
    "paid":       [],   # terminal
}


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db() -> None:
    with _conn() as con:
        con.executescript(_SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hex_id(n: int = 12) -> str:
    import secrets
    return secrets.token_hex(n)


# ---------------------------------------------------------------------------
# Programs
# ---------------------------------------------------------------------------

def upsert_program(
    *,
    platform: str,
    name: str,
    url: str,
    max_reward_usd: float = 0,
    scope_assets: list = None,
    out_of_scope: list = None,
    tech_signals: dict = None,
    disclosed_count: int = 0,
    probe_guide: list = None,
    analysed_at: str | None = None,
) -> str:
    """Insert or replace a program record. Returns the program id."""
    pid = _hex_id()
    with _conn() as con:
        # Check if URL already exists
        row = con.execute("SELECT id FROM programs WHERE url=?", (url,)).fetchone()
        if row:
            pid = row["id"]
            con.execute("""
                UPDATE programs SET
                    platform=?, name=?, max_reward_usd=?,
                    scope_assets=?, out_of_scope=?, tech_signals=?,
                    disclosed_count=?, probe_guide=?,
                    analysed_at=COALESCE(?,analysed_at)
                WHERE id=?
            """, (
                platform, name, max_reward_usd,
                json.dumps(scope_assets or []),
                json.dumps(out_of_scope or []),
                json.dumps(tech_signals or {}),
                disclosed_count,
                json.dumps(probe_guide or []),
                analysed_at, pid,
            ))
        else:
            con.execute("""
                INSERT INTO programs
                    (id, platform, name, url, max_reward_usd, scope_assets, out_of_scope,
                     tech_signals, disclosed_count, probe_guide, analysed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (
                pid, platform, name, url, max_reward_usd,
                json.dumps(scope_assets or []),
                json.dumps(out_of_scope or []),
                json.dumps(tech_signals or {}),
                disclosed_count,
                json.dumps(probe_guide or []),
                analysed_at,
            ))
    return pid


def get_program(pid: str) -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM programs WHERE id=?", (pid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("scope_assets", "out_of_scope", "probe_guide"):
        d[k] = json.loads(d[k] or "[]")
    d["tech_signals"] = json.loads(d.get("tech_signals") or "{}")
    return d


def list_programs() -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM programs ORDER BY added_at DESC"
        ).fetchall()
    result = []
    for row in rows:
        d = dict(row)
        for k in ("scope_assets", "out_of_scope", "probe_guide"):
            d[k] = json.loads(d[k] or "[]")
        d["tech_signals"] = json.loads(d.get("tech_signals") or "{}")
        result.append(d)
    return result


def program_exists(url: str) -> bool:
    with _conn() as con:
        row = con.execute("SELECT id FROM programs WHERE url=?", (url,)).fetchone()
    return row is not None


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def add_finding(
    *,
    program_id: str,
    vuln_description: str,
    probe_item_ref: str = "",
    draft_report: dict = None,
) -> str:
    """Create a new finding in draft status. Returns finding id."""
    fid = _hex_id()
    with _conn() as con:
        con.execute("""
            INSERT INTO findings
                (id, program_id, probe_item_ref, vuln_description, draft_report)
            VALUES (?,?,?,?,?)
        """, (fid, program_id, probe_item_ref, vuln_description,
               json.dumps(draft_report or {})))
    return fid


def update_finding_report(fid: str, draft_report: dict) -> None:
    with _conn() as con:
        con.execute(
            "UPDATE findings SET draft_report=?, updated_at=? WHERE id=?",
            (json.dumps(draft_report), _now(), fid),
        )


def set_finding_status(
    fid: str,
    new_status: str,
    notes: str = "",
    payout_usd: float | None = None,
) -> tuple[bool, str]:
    """Advance a finding's status. Returns (ok, error_message)."""
    if new_status not in _TRANSITIONS:
        return False, f"Unknown status: {new_status}"

    with _conn() as con:
        row = con.execute(
            "SELECT status FROM findings WHERE id=?", (fid,)
        ).fetchone()
        if not row:
            return False, "Finding not found"
        current = row["status"]
        if new_status not in _TRANSITIONS.get(current, []):
            allowed = ", ".join(_TRANSITIONS.get(current, [])) or "none"
            return False, f"Cannot go from '{current}' to '{new_status}'. Allowed: {allowed}"

        now = _now()
        timestamp_col = {
            "submitted": "submitted_at",
            "triaged":   "triaged_at",
            "accepted":  "resolved_at",
            "duplicate": "resolved_at",
            "paid":      "resolved_at",
        }.get(new_status)

        sql = "UPDATE findings SET status=?, updated_at=?, notes=?"
        params: list[Any] = [new_status, now, notes]
        if timestamp_col:
            sql += f", {timestamp_col}=?"
            params.append(now)
        if payout_usd is not None and new_status == "paid":
            sql += ", payout_usd=?"
            params.append(payout_usd)
        sql += " WHERE id=?"
        params.append(fid)
        con.execute(sql, params)

    return True, ""


def get_finding(fid: str) -> dict | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["draft_report"] = json.loads(d.get("draft_report") or "{}")
    return d


def list_findings(program_id: str | None = None) -> list[dict]:
    with _conn() as con:
        if program_id:
            rows = con.execute(
                "SELECT * FROM findings WHERE program_id=? ORDER BY created_at DESC",
                (program_id,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM findings ORDER BY created_at DESC"
            ).fetchall()
    result = []
    for row in rows:
        d = dict(row)
        d["draft_report"] = json.loads(d.get("draft_report") or "{}")
        result.append(d)
    return result


def earnings_total() -> float:
    with _conn() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(payout_usd),0) as total FROM findings WHERE status='paid'"
        ).fetchone()
    return float(row["total"])


def findings_by_status() -> dict[str, int]:
    with _conn() as con:
        rows = con.execute(
            "SELECT status, COUNT(*) as n FROM findings GROUP BY status"
        ).fetchall()
    return {r["status"]: r["n"] for r in rows}
