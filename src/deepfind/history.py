"""Arama gecmisi: 20 sabitlenmemis + 50 sabitli. Kasa kilitliyken erisilmez (A7)."""
from __future__ import annotations

import json
import time

MAX_UNPINNED = 20
MAX_PINNED = 50


def save(con, query: str, filters: str = "") -> None:
    # Second-resolution values made several quick searches tie; SQLite could
    # then evict the newest query. Older second-resolution rows sort before
    # these microsecond-resolution rows.
    t = time.time_ns() // 1_000
    row = con.execute("SELECT query_id FROM history WHERE query=? AND filters=? AND pinned=0",
                      (query, filters)).fetchone()
    if row:
        con.execute("UPDATE history SET used_at=? WHERE query_id=?", (t, row[0]))
    else:
        con.execute("INSERT INTO history(query, filters, pinned, used_at) VALUES (?,?,0,?)",
                    (query, filters, t))
    con.execute(
        "DELETE FROM history WHERE query_id IN (SELECT query_id FROM history WHERE pinned=0"
        " ORDER BY used_at DESC, query_id DESC LIMIT -1 OFFSET ?)",
        (MAX_UNPINNED,),
    )
    con.commit()


def pin(con, query_id: int) -> bool:
    n = con.execute("SELECT count(*) FROM history WHERE pinned=1").fetchone()[0]
    if n >= MAX_PINNED:
        return False
    con.execute("UPDATE history SET pinned=1 WHERE query_id=?", (query_id,))
    con.commit()
    return True


def list_all(con) -> list:
    return con.execute(
        "SELECT query_id, query, filters, pinned, used_at FROM history"
        " ORDER BY pinned DESC, used_at DESC, query_id DESC").fetchall()


def read_filters(filters: str) -> dict[str, str]:
    """Read current JSON and legacy key=value settings from an existing vault."""
    if not isinstance(filters, str):
        return {}
    try:
        values = json.loads(filters)
    except ValueError:
        values = dict(part.split("=", 1) for part in filters.split(";") if "=" in part)
    if not isinstance(values, dict):
        return {}
    return {key: value for key, value in values.items() if isinstance(value, str)}


def delete(con, query_id: int) -> None:
    con.execute("DELETE FROM history WHERE query_id=?", (query_id,))
    con.commit()


def clear(con, pinned_too: bool = False) -> int:
    cur = con.execute("DELETE FROM history" if pinned_too else "DELETE FROM history WHERE pinned=0")
    con.commit()
    return cur.rowcount
