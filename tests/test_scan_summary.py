"""Persist actual scan changes and distinguish coverage gaps from missing files."""
import os
import time

from deepfind import coordinator, migrate, scan, scan_summary, vault


def _write(path, text="DeepFind scan summary document"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    old = time.time() - 10
    os.utime(path, (old, old))


def _run(con, db, root, **options):
    return coordinator.run_scan(con, str(db), str(root), require_vectors=False, **options)


def test_second_scan_distinguishes_changes_and_retains_historical_details(tmp_path):
    db = tmp_path / "vault.db"
    root = tmp_path / "source"
    for name in ("edited.txt", "removed.txt", "unchanged.txt"):
        _write(root / name)

    con = vault.open_vault(str(db))
    try:
        migrate.ensure_current(con)
        first = _run(con, db, root)["run_id"]
        first_summary = scan_summary.summary(con, first)
        assert first_summary["initial"] and first_summary["scope_complete"]
        assert first_summary["counts"]["new"] == 3

        _write(root / "edited.txt", "This document has more content than its first version.")
        _write(root / "first-new.txt")
        _write(root / "second-new.txt")
        (root / "removed.txt").unlink()
        second = _run(con, db, root)["run_id"]
        second_summary = scan_summary.summary(con, second)
        assert not second_summary["initial"] and second_summary["scope_complete"]
        assert second_summary["counts"] == {
            "new": 2, "updated": 1, "missing": 1, "inaccessible": 0, "unchanged": 1,
        }
        first_page = scan_summary.list_changes(con, second, "new", limit=1)
        next_page = scan_summary.list_changes(con, second, "new", limit=1, offset=1)
        assert first_page["has_more"] and not next_page["has_more"]
        assert [first_page["items"][0]["name"], next_page["items"][0]["name"]] == [
            "first-new.txt", "second-new.txt",
        ]
        assert scan_summary.list_changes(con, second, "updated")["items"][0]["name"] == "edited.txt"
        assert scan_summary.list_changes(con, second, "missing")["items"][0]["name"] == "removed.txt"

        _write(root / "removed.txt")
        third = _run(con, db, root)["run_id"]
        assert scan_summary.summary(con, third)["counts"]["missing"] == 0
        assert not con.execute("SELECT 1 FROM scan_manifest WHERE run_id=?", (second,)).fetchone()
    finally:
        con.close()

    con = vault.open_vault(str(db))
    try:
        assert scan_summary.summary(con, second) == second_summary
        assert scan_summary.list_changes(con, second, "missing")["items"][0]["name"] == "removed.txt"
        assert scan_summary.summary(con, -1) is None
    finally:
        con.close()


def test_unavailable_directory_does_not_advance_baseline_or_mark_files_missing(tmp_path, monkeypatch):
    db = tmp_path / "vault.db"
    root = tmp_path / "source"
    folder = root / "inaccessible"
    _write(folder / "earlier.txt")
    _write(root / "visible.txt")
    con = vault.open_vault(str(db))
    try:
        migrate.ensure_current(con)
        _run(con, db, root)
        (folder / "earlier.txt").unlink()
        scandir = os.scandir

        def inaccessible(path):
            if os.fspath(path) == str(folder):
                raise PermissionError(str(folder))
            return scandir(path)

        with monkeypatch.context() as isolated:
            isolated.setattr(coordinator.os, "scandir", inaccessible)
            partial = _run(con, db, root)["run_id"]
        data = scan_summary.summary(con, partial)
        assert not data["scope_complete"]
        assert data["counts"]["missing"] == 0
        assert data["counts"]["inaccessible"] == 1
        error = scan_summary.list_changes(con, partial, "inaccessible")["items"][0]
        assert error["is_directory"] and error["path"] == str(folder)
        assert error["error_code"] == "ACCESS_DENIED"

        fixed = _run(con, db, root)["run_id"]
        assert scan_summary.summary(con, fixed)["counts"]["missing"] == 1
        assert scan_summary.list_changes(con, fixed, "missing")["items"][0]["name"] == "earlier.txt"
    finally:
        con.close()


def test_inventory_reused_across_connections_and_cancelled_run_preserves_baseline(tmp_path):
    db = tmp_path / "vault.db"
    root = tmp_path / "source"
    _write(root / "earlier.txt")
    con = vault.open_vault(str(db))
    try:
        migrate.ensure_current(con)
        inventory = _run(con, db, root, inventory_only=True)
        assert not scan_summary.summary(con, inventory["run_id"])["scope_complete"]
    finally:
        con.close()

    con = vault.open_vault(str(db))
    try:
        first = _run(con, db, root, prepared=inventory)["run_id"]
        assert scan_summary.summary(con, first)["scope_complete"]
        (root / "earlier.txt").unlink()
        _write(root / "later.txt")
        inventory = _run(con, db, root, inventory_only=True)
        cancelled = _run(con, db, root, prepared=inventory, stop=lambda: True)["run_id"]
        summary = scan_summary.summary(con, cancelled)
        assert not summary["scope_complete"]
        assert summary["counts"]["missing"] == 0
        assert summary["counts"]["new"] == 1

        successful = _run(con, db, root)["run_id"]
        assert scan_summary.summary(con, successful)["counts"]["missing"] == 1
        assert scan_summary.summary(con, successful)["counts"]["new"] == 1
    finally:
        con.close()


def test_comparable_scope_ignores_extension_and_exclusion_policy_changes(tmp_path):
    db = tmp_path / "vault.db"
    root = tmp_path / "source"
    _write(root / "source.txt")
    _write(root / "source.md")
    con = vault.open_vault(str(db))
    try:
        migrate.ensure_current(con)
        _run(con, db, root)
        scan.turleri_kaydet(con, {".txt"})
        other_scope = _run(con, db, root)["run_id"]
        assert scan_summary.summary(con, other_scope)["counts"]["missing"] == 0
        assert scan_summary.summary(con, other_scope)["initial"]
        scan.turleri_kaydet(con, set(scan.TUM_TURLER))
        original_scope = _run(con, db, root)["run_id"]
        assert scan_summary.summary(con, original_scope)["counts"]["unchanged"] == 2
    finally:
        con.close()


def test_distinct_roots_omit_nested_roots_and_duplicates(tmp_path):
    parent = tmp_path / "parent"
    sibling = tmp_path / "parent-nearby"
    assert scan_summary.distinct_roots([parent / "child", sibling, parent, parent]) == [
        str(sibling), str(parent),
    ]


def test_large_comparison_keeps_only_changed_paths_for_next_history(tmp_path):
    con = vault.open_vault(str(tmp_path / "vault.db"))
    try:
        migrate.ensure_current(con)
        root = str(tmp_path / "source")
        total = 5000
        con.executemany(
            "INSERT INTO files(path,name,ext,size,mtime_ns) VALUES(?,? ,'.txt',10,1)",
            ((os.path.join(root, f"file-{i}.txt"), f"file-{i}.txt") for i in range(total)),
        )
        for index in range(2):
            run_id = con.execute(
                "INSERT INTO scan_runs(root,started_at,finished_at,result) VALUES(?,1,2,'complete')",
                (root,),
            ).lastrowid
            if index:
                con.execute("UPDATE files SET mtime_ns=2 WHERE name='file-0.txt'")
            con.execute("INSERT INTO scan_manifest SELECT ?,file_id,size,mtime_ns FROM files", (run_id,))
            scan_summary.capture_inventory(con, run_id, root, {".txt"}, [], True)
            scan_summary.finalize(con, run_id, "complete")
            con.commit()
        stats = scan_summary.summary(con, run_id)
        assert stats["counts"] == {"new": 0, "updated": 1, "missing": 0, "inaccessible": 0,
                                   "unchanged": total - 1}
        assert con.execute("SELECT count(*) FROM scan_summary_changes WHERE run_id=?",
                           (run_id,)).fetchone()[0] == 1
    finally:
        con.close()
