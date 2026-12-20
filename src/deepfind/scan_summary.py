"""Discovery changes and comparable coverage retained beyond scan manifest cleanup."""
from __future__ import annotations

import hashlib
import json
import os

KINDS = ("new", "updated", "missing", "inaccessible")


def ensure_schema(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS scan_summary_runs(
            run_id INTEGER PRIMARY KEY REFERENCES scan_runs(run_id) ON DELETE CASCADE,
            scope_key TEXT NOT NULL,
            scope_complete INTEGER NOT NULL,
            initial INTEGER NOT NULL,
            unchanged INTEGER NOT NULL DEFAULT 0
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scan_summary_changes(
            run_id INTEGER NOT NULL REFERENCES scan_summary_runs(run_id) ON DELETE CASCADE,
            path_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            path TEXT NOT NULL,
            name TEXT NOT NULL,
            ext TEXT NOT NULL,
            error_code TEXT,
            is_directory INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(run_id, path_key, kind)
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scan_summary_baselines(
            scope_key TEXT PRIMARY KEY,
            run_id INTEGER NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS scan_summary_inventory(
            scope_key TEXT NOT NULL REFERENCES scan_summary_baselines(scope_key) ON DELETE CASCADE,
            path_key TEXT NOT NULL,
            path TEXT NOT NULL,
            name TEXT NOT NULL,
            ext TEXT NOT NULL,
            size INTEGER,
            mtime_ns INTEGER,
            PRIMARY KEY(scope_key, path_key)
        )
    """)


def _path_key(path):
    return os.path.normcase(os.path.abspath(path))


def _inside(path, parent):
    try:
        return os.path.commonpath([path, parent]) == parent
    except ValueError:
        return False


def extension_breakdown(con, limit: int = 5) -> list[tuple[str, int, int]]:
    """Return top file extensions as (ext, count, total_bytes)."""
    rows = con.execute(
        "SELECT lower(COALESCE(ext, '')), count(*), COALESCE(sum(size), 0)"
        " FROM files WHERE index_status NOT IN ('excluded')"
        " GROUP BY lower(COALESCE(ext, ''))"
        " ORDER BY count(*) DESC, COALESCE(sum(size), 0) DESC LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    return [(ext or "?", int(cnt), int(sz)) for ext, cnt, sz in rows]


def _human_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 ** 3):.1f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


def format_extension_breakdown(rows: list[tuple[str, int, int]]) -> str:
    """Format extension_breakdown output as a compact single-line summary."""
    return " • ".join(f"{ext}: {cnt} ({_human_size(sz)})" for ext, cnt, sz in rows)


def distinct_roots(roots):
    """Keep each selected directory once and omit roots already inside another root."""
    paths = {_path_key(root): os.path.abspath(root) for root in roots}
    return [root for key, root in paths.items()
            if not any(other != key and _inside(key, other) for other in paths)]


def _scope_key(root, active_types, exclusions):
    root = _path_key(root)
    related = sorted({path for rule in exclusions
                      if _inside((path := _path_key(rule)), root) or _inside(root, path)})
    scope = json.dumps([root, sorted(active_types), related], ensure_ascii=False)
    return hashlib.sha256(scope.encode("utf-8", "surrogatepass")).hexdigest()


def _stage_inventory(con, run_id):
    con.create_function("scan_summary_path", 1, _path_key, deterministic=True)
    con.execute("""
        CREATE TEMP TABLE IF NOT EXISTS scan_summary_observed(
            path_key TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL,
            ext TEXT NOT NULL, size INTEGER, mtime_ns INTEGER
        )
    """)
    con.execute("DELETE FROM scan_summary_observed")
    con.execute("""
        INSERT OR IGNORE INTO scan_summary_observed
        SELECT scan_summary_path(f.path), f.path, f.name, coalesce(f.ext, ''), m.size, m.mtime_ns
        FROM scan_manifest m JOIN files f USING(file_id)
        WHERE m.run_id=?
    """, (run_id,))


def capture_inventory(con, run_id, root, active_types, exclusions, scope_complete):
    """Capture observed changes even if later processing is cancelled or fails."""
    scope = _scope_key(root, active_types, exclusions)
    _stage_inventory(con, run_id)
    con.execute("DELETE FROM scan_summary_changes WHERE run_id=?", (run_id,))
    con.execute("""
        INSERT INTO scan_summary_runs(run_id, scope_key, scope_complete, initial)
        VALUES (?, ?, ?, NOT EXISTS(SELECT 1 FROM scan_summary_baselines WHERE scope_key=?))
        ON CONFLICT(run_id) DO UPDATE SET scope_key=excluded.scope_key,
            scope_complete=excluded.scope_complete, initial=excluded.initial, unchanged=0
    """, (run_id, scope, int(scope_complete), scope))
    con.execute("""
        INSERT INTO scan_summary_changes(run_id, path_key, kind, path, name, ext)
        SELECT ?, current.path_key, CASE WHEN old.path_key IS NULL THEN 'new' ELSE 'updated' END,
               current.path, current.name, current.ext
        FROM scan_summary_observed current
        LEFT JOIN scan_summary_inventory old ON old.scope_key=? AND old.path_key=current.path_key
        WHERE old.path_key IS NULL OR old.size IS NOT current.size OR old.mtime_ns IS NOT current.mtime_ns
    """, (run_id, scope))
    con.execute("""
        UPDATE scan_summary_runs SET unchanged=(SELECT count(*) FROM scan_summary_observed) -
            (SELECT count(*) FROM scan_summary_changes WHERE run_id=?)
        WHERE run_id=?
    """, (run_id, run_id))
    for path, error, directory in con.execute("""
        SELECT e.path, e.error_code, EXISTS(
            SELECT 1 FROM scan_scopes s WHERE s.run_id=e.run_id AND s.dir=e.path)
        FROM scan_errors e WHERE e.run_id=?
    """, (run_id,)):
        con.execute("""
            INSERT OR REPLACE INTO scan_summary_changes
                (run_id, path_key, kind, path, name, ext, error_code, is_directory)
            VALUES (?, ?, 'inaccessible', ?, ?, ?, ?, ?)
        """, (run_id, _path_key(path), path, os.path.basename(path) or path,
              "" if directory else os.path.splitext(path)[1].lower(), error, directory))


def finalize(con, run_id, result):
    """Advance the baseline only after a finished traversal with complete coverage."""
    row = con.execute("""
        SELECT s.scope_key, s.scope_complete, b.run_id
        FROM scan_summary_runs s LEFT JOIN scan_summary_baselines b USING(scope_key)
        WHERE s.run_id=?
    """, (run_id,)).fetchone()
    if row is None:
        return
    scope, scope_complete, previous_run = row
    con.create_function("scan_summary_path", 1, _path_key, deterministic=True)
    con.execute("""
        INSERT OR IGNORE INTO scan_summary_changes
            (run_id, path_key, kind, path, name, ext, error_code)
        SELECT ?, scan_summary_path(f.path), 'inaccessible', f.path, f.name, coalesce(f.ext, ''),
               coalesce(f.error_code, 'SOURCE_OFFLINE')
        FROM scan_manifest m JOIN files f USING(file_id)
        WHERE m.run_id=? AND f.source_status='offline'
    """, (run_id, run_id))
    con.execute("""
        UPDATE scan_summary_runs SET unchanged=max(0, unchanged - (
            SELECT count(*) FROM scan_summary_changes c
            WHERE c.run_id=scan_summary_runs.run_id AND c.kind='inaccessible' AND EXISTS (
                SELECT 1 FROM scan_manifest m JOIN files f USING(file_id)
                WHERE m.run_id=c.run_id AND f.path=c.path
            ) AND NOT EXISTS (
                SELECT 1 FROM scan_summary_changes observed
                WHERE observed.run_id=c.run_id AND observed.path_key=c.path_key
                  AND observed.kind IN ('new', 'updated')
            )
        )) WHERE run_id=?
    """, (run_id,))
    if not scope_complete or result not in ("complete", "partial") or (
        previous_run is not None and previous_run >= run_id
    ):
        return
    _stage_inventory(con, run_id)
    con.execute("""
        INSERT INTO scan_summary_changes(run_id, path_key, kind, path, name, ext)
        SELECT ?, old.path_key, 'missing', old.path, old.name, old.ext
        FROM scan_summary_inventory old LEFT JOIN scan_summary_observed current USING(path_key)
        WHERE old.scope_key=? AND current.path_key IS NULL
    """, (run_id, scope))
    con.execute("""
        INSERT INTO scan_summary_baselines(scope_key, run_id) VALUES (?, ?)
        ON CONFLICT(scope_key) DO UPDATE SET run_id=excluded.run_id
    """, (scope, run_id))
    con.execute("DELETE FROM scan_summary_inventory WHERE scope_key=?", (scope,))
    con.execute("""
        INSERT INTO scan_summary_inventory SELECT ?, * FROM scan_summary_observed
    """, (scope,))


def _ids(run_ids):
    if isinstance(run_ids, int):
        return (run_ids,)
    return tuple(dict.fromkeys(run_ids))


def _changes_cte(placeholders):
    # If several selected roots overlap, retain one event for a path. Access
    # failures take precedence, followed by updates, new arrivals and missing.
    return f"""
        WITH ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY path_key ORDER BY
                    CASE kind WHEN 'inaccessible' THEN 0 WHEN 'updated' THEN 1
                              WHEN 'new' THEN 2 ELSE 3 END, run_id DESC
            ) AS choice
            FROM scan_summary_changes WHERE run_id IN ({placeholders})
        )
    """


def summary(con, run_ids):
    """Return the saved counts for one run or a set of root runs from one session."""
    ids = _ids(run_ids)
    if not ids:
        return None
    placeholders = ",".join("?" for _ in ids)
    rows = con.execute(f"""
        SELECT s.run_id, s.scope_complete, s.initial, s.unchanged, r.result
        FROM scan_summary_runs s JOIN scan_runs r USING(run_id)
        WHERE s.run_id IN ({placeholders})
    """, ids).fetchall()
    if not rows:
        return None
    counts = dict.fromkeys(KINDS, 0)
    counts.update(con.execute(_changes_cte(placeholders) + """
        SELECT kind, count(*) FROM ranked WHERE choice=1 GROUP BY kind
    """, ids))
    counts["unchanged"] = sum(row[3] for row in rows)
    return {
        "run_ids": tuple(row[0] for row in rows),
        "counts": counts,
        "scope_complete": len(rows) == len(ids) and all(
            row[1] and row[4] in ("complete", "partial") for row in rows),
        "initial": any(row[2] for row in rows),
    }


def list_changes(con, run_ids, kind, offset=0, limit=100):
    """Read a stable page of historical paths without depending on live file rows."""
    ids = _ids(run_ids)
    if kind not in KINDS:
        raise ValueError(f"Unknown scan summary category: {kind}")
    if not ids:
        return {"items": [], "has_more": False}
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    placeholders = ",".join("?" for _ in ids)
    keys = ("run_id", "path", "name", "ext", "kind", "error_code", "is_directory")
    rows = con.execute(_changes_cte(placeholders) + """
        SELECT run_id, path, name, ext, kind, error_code, is_directory
        FROM ranked WHERE choice=1 AND kind=? ORDER BY path_key LIMIT ? OFFSET ?
    """, (*ids, kind, limit + 1, offset)).fetchall()
    return {"items": [dict(zip(keys, row)) for row in rows[:limit]],
            "has_more": len(rows) > limit}
