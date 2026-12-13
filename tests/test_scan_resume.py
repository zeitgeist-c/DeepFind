"""Resume/idempotency: ayni imza tekrar kuyruga girmez, kapsam kalicidir."""
import os
import sqlite3

from deepfind import coordinator as C
from deepfind import migrate, job_queue as q
from deepfind import schema
from deepfind.extract import ExtractResult, Segment
from deepfind.scan import Entry
from deepfind.migrate import ensure_v5


def database(path=None):
    con = sqlite3.connect(str(path) if path else ":memory:")
    schema.ensure_schema(con)
    ensure_v5(con)
    migrate.ensure_current(con)
    return con


def _entry(path, size=10, mtime_ns=1000):
    name = os.path.basename(path)
    return Entry(path, name, os.path.splitext(name)[1].lower(), size, mtime_ns)


def test_new_revision_drops_permanent_jobs_for_old_signature():
    con = database()
    try:
        path = "C:/docs/sample.pdf"
        C.note_discovered(con, _entry(path))
        con.execute("UPDATE jobs SET status='dead'")
        con.commit()
        C.note_discovered(con, _entry(path, size=20))
        assert con.execute("SELECT signature, status FROM jobs").fetchall() == [
            (q.signature_of(20, 1000), "pending"),
        ]
    finally:
        con.close()


def test_deferred_job_releases_lease_without_losing_attempts(monkeypatch):
    con = database()
    try:
        C.note_discovered(con, _entry("C:/docs/sample.pdf"))
        monkeypatch.setattr(q, "now", lambda: 1000)
        job = q.claim(con)
        q.defer(con, job["job_id"], 60, "FILE_UNSTABLE")
        assert q.claim(con) is None
        monkeypatch.setattr(q, "now", lambda: 1060)
        assert q.claim(con) == job
    finally:
        con.close()


def test_scan_selected_survives_reconnect(tmp_path):
    db = tmp_path / "kasa.db"
    con = database(db)
    con.execute("INSERT OR IGNORE INTO scan_selected VALUES (7)")
    con.commit()
    con.close()
    con2 = database(db)  # ensure_current tekrar kosar (idempotent olmali)
    try:
        assert con2.execute("SELECT count(*) FROM scan_selected").fetchone()[0] == 1
    finally:
        con2.close()


def test_same_signature_not_requeued(tmp_path):
    con = database(tmp_path / "kasa.db")
    try:
        entry = _entry("C:/arsiv/a.pdf")
        assert C.note_discovered(con, entry) == "queued"
        fid = con.execute("SELECT file_id FROM files WHERE path=?", (entry.path,)).fetchone()[0]
        sig = q.signature_of(entry.size, entry.mtime_ns)
        C.write_revision(con, fid, sig,
                         ExtractResult([Segment("pdf_page", 1, "Sayfa 1", "tahsilat makbuzu")]), "")
        jid = con.execute("SELECT job_id FROM jobs").fetchone()[0]
        q.complete(con, jid)
        assert C.note_discovered(con, entry) == "skipped"
        assert q.pending_count(con) == 0
    finally:
        con.close()


def test_interrupted_run_resumes_same_run_id(tmp_path):
    con = database(tmp_path / "kasa.db")
    try:
        migrate.ensure_archive(con)
        rid = con.execute(
            "INSERT INTO scan_runs(root, started_at) VALUES (?, ?)", ("/root", 1)).lastrowid
        con.execute("INSERT INTO scan_scopes(run_id, dir, complete) VALUES (?, ?, ?)",
                    (rid, "/root/a", 1))
        con.commit()
        assert C.find_resumable_run(con, "/root") == rid
        con.execute("UPDATE scan_runs SET finished_at=?, result=? WHERE run_id=?", (2, "complete", rid))
        con.commit()
        assert C.find_resumable_run(con, "/root") is None
    finally:
        con.close()


def test_manifest_run_never_resumed(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 a")
    con = database(tmp_path / "kasa.db")
    try:
        rid, _total = C.build_manifest(con, str(tmp_path))
        absroot = os.path.abspath(str(tmp_path))
        assert C.find_resumable_run(con, absroot) is None
        con.execute("UPDATE scan_runs SET finished_at=NULL WHERE run_id=?", (rid,))
        con.commit()
        assert C.find_resumable_run(con, absroot) is None
    finally:
        con.close()


def test_batched_discovery_defers_durability(tmp_path):
    db = tmp_path / "kasa.db"
    con = database(db)
    entry = _entry("C:/arsiv/a.pdf")
    assert C.note_discovered(con, entry, commit=False) == "queued"
    assert q.pending_count(con) == 1  # ayni baglantida gorunur
    con.close()  # commit yok -> geri alinir
    con2 = database(db)
    try:
        assert con2.execute("SELECT count(*) FROM files").fetchone()[0] == 0
        assert C.note_discovered(con2, entry) == "queued"  # varsayilan kalici
    finally:
        con2.close()
    con3 = database(db)
    try:
        assert con3.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    finally:
        con3.close()


def test_changed_signature_requeued(tmp_path):
    con = database(tmp_path / "kasa.db")
    try:
        entry = _entry("C:/arsiv/a.pdf", size=10, mtime_ns=1000)
        assert C.note_discovered(con, entry) == "queued"
        fid = con.execute("SELECT file_id FROM files WHERE path=?", (entry.path,)).fetchone()[0]
        sig = q.signature_of(entry.size, entry.mtime_ns)
        C.write_revision(con, fid, sig,
                         ExtractResult([Segment("pdf_page", 1, "Sayfa 1", "tahsilat makbuzu")]), "")
        jid = con.execute("SELECT job_id FROM jobs").fetchone()[0]
        q.complete(con, jid)
        changed = _entry("C:/arsiv/a.pdf", size=11, mtime_ns=1000)
        assert C.note_discovered(con, changed) == "queued"
        assert q.pending_count(con) == 1
    finally:
        con.close()


def test_resume_revisits_completed_dirs_and_their_descendants(tmp_path):
    from openpyxl import Workbook
    import time as _time
    root = tmp_path / "kaynak"
    root.mkdir()
    done = root / "bitmis"
    done.mkdir()
    nested = done / "nested"
    nested.mkdir()
    todo = root / "yeni"
    todo.mkdir()
    for d, name in ((nested, "a.xlsx"), (todo, "b.xlsx")):
        wb = Workbook()
        wb.active.append(["kayit"])
        wb.save(d / name)
    past = _time.time() - 10
    for p in (nested / "a.xlsx", todo / "b.xlsx", done):
        os.utime(p, (past, past))
    con = database(tmp_path / "kasa.db")
    try:
        absroot = os.path.abspath(str(root))
        now = int(_time.time())
        rid = con.execute(
            "INSERT INTO scan_runs(root, started_at) VALUES (?, ?)", (absroot, now)).lastrowid
        con.execute("INSERT INTO scan_scopes(run_id, dir, complete) VALUES (?, ?, 1)",
                    (rid, os.path.abspath(str(done))))
        con.commit()
        stats = C.run_scan(con, str(tmp_path / "kasa.db"), str(root), require_vectors=False)
        assert stats["found"] == 2
        assert con.execute("SELECT index_status FROM files WHERE name='a.xlsx'").fetchone() == ('ok',)
        wb = Workbook()
        wb.active.append(["yeni"])
        wb.save(done / "c.xlsx")
        os.utime(done / "c.xlsx", (past, past))
        stats2 = C.run_scan(con, str(tmp_path / "kasa.db"), str(root), require_vectors=False)
        assert stats2["found"] >= 2
    finally:
        con.close()


def test_progress_distinguishes_discovery_and_work():
    events = []
    C.emit_progress(events.append, stage="Klasörler keşfediliyor",
                    found=100, done=10, pending=90)
    assert events[0]["phase"] == "kesif"
    assert events[0]["found"] == 100
    C.emit_progress(events.append, stage="İçerik okunuyor",
                    found=100, done=10, pending=90)
    assert events[1]["phase"] == "islem"


def test_stop_flag_cancels_scan(tmp_path):
    from openpyxl import Workbook
    import time as _time
    root = tmp_path / "kaynak"
    root.mkdir()
    wb = Workbook()
    wb.active.append(["kayit"])
    wb.save(root / "a.xlsx")
    past = _time.time() - 10
    os.utime(root / "a.xlsx", (past, past))
    con = database(tmp_path / "kasa.db")
    try:
        stats = C.run_scan(con, str(tmp_path / "kasa.db"), str(root), stop=lambda: True, require_vectors=False)
        assert stats["result"] == "cancelled"
        assert con.execute(
            "SELECT result FROM scan_runs").fetchone()[0] == "cancelled"
    finally:
        con.close()


def test_run_scan_resumes_unfinished_run(tmp_path):
    root = tmp_path / "kaynak"
    root.mkdir()
    (root / "a.xlsx").write_bytes(b"degil")
    con = database(tmp_path / "kasa.db")
    try:
        absroot = os.path.abspath(str(root))
        rid = con.execute(
            "INSERT INTO scan_runs(root, started_at) VALUES (?, ?)", (absroot, 1)).lastrowid
        con.commit()
        stats = C.run_scan(con, str(tmp_path / "kasa.db"), str(root), require_vectors=False)
        rows = con.execute("SELECT run_id FROM scan_runs").fetchall()
        assert [r[0] for r in rows] == [rid]
        assert con.execute(
            "SELECT finished_at FROM scan_runs WHERE run_id=?", (rid,)).fetchone()[0] is not None
        assert stats["found"] >= 1
    finally:
        con.close()
