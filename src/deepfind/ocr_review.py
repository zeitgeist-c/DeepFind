"""Inspect active OCR coverage and retry individual pages through durable jobs."""
from __future__ import annotations

import os

from . import job_queue as queue

OCR_EXTS = (".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff")
RETRY_KIND = "ocr_review"


def ensure_schema(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS ocr_retry_pages ("
        "job_id INTEGER NOT NULL REFERENCES jobs(job_id) ON DELETE CASCADE, "
        "rev_id INTEGER NOT NULL REFERENCES file_revisions(rev_id) ON DELETE CASCADE, "
        "page INTEGER NOT NULL CHECK(page > 0), PRIMARY KEY(job_id, page))"
    )


def list_issues(con, offset=0, limit=100):
    """Return the next page of issues, plus one row to detect another page."""
    rows = con.execute(
        """
        WITH active AS (
            SELECT f.file_id, f.path, f.name, f.ext, r.rev_id, r.signature,
                   f.index_status, f.source_status, f.error_code
            FROM files f LEFT JOIN file_revisions r ON r.file_id=f.file_id AND r.active=1
            WHERE f.index_status<>'excluded' AND lower(f.ext) IN (?, ?, ?, ?, ?, ?)
        ), requested AS (
            SELECT j.file_id, p.rev_id, p.page, j.status, j.error_code
            FROM jobs j JOIN ocr_retry_pages p ON p.job_id=j.job_id
        ), issues AS (
            SELECT a.file_id, a.path, a.name, a.ext, a.rev_id, p.page,
                   'ocr_' || p.status AS status, p.error_code
            FROM active a JOIN requested p USING(file_id, rev_id)
            WHERE a.source_status='ok' AND a.index_status<>'missing'
            UNION ALL
            SELECT a.file_id, a.path, a.name, a.ext, a.rev_id, c.page,
                   'ocr_' || c.outcome, c.error_code
            FROM active a JOIN ocr_coverage c USING(file_id, rev_id)
            WHERE a.source_status='ok' AND a.index_status<>'missing'
              AND (c.outcome='low' OR c.error_code IS NOT NULL)
              AND NOT EXISTS (SELECT 1 FROM requested p
                              WHERE p.file_id=a.file_id AND p.rev_id=a.rev_id AND p.page=c.page)
            UNION ALL
            SELECT a.file_id, a.path, a.name, a.ext, a.rev_id, NULL,
                   CASE WHEN a.source_status<>'ok' THEN 'offline' ELSE a.index_status END,
                   a.error_code
            FROM active a
            WHERE a.source_status<>'ok' OR a.index_status IN ('missing','encrypted','corrupt')
              OR (a.index_status='partial' AND NOT EXISTS (
                  SELECT 1 FROM ocr_coverage c
                  WHERE c.file_id=a.file_id AND c.rev_id=a.rev_id
                    AND (c.outcome='low' OR c.error_code IS NOT NULL)
              ) AND NOT EXISTS (
                  SELECT 1 FROM requested p WHERE p.file_id=a.file_id AND p.rev_id=a.rev_id
              ))
            UNION ALL
            SELECT NULL, e.path, e.path, '', NULL, NULL, 'offline', e.error_code
            FROM scan_errors e JOIN scan_runs r USING(run_id)
            WHERE NOT EXISTS (SELECT 1 FROM active a WHERE a.path=e.path)
              AND NOT EXISTS (
                  SELECT 1 FROM scan_runs newer WHERE newer.root=r.root
                    AND newer.run_id>r.run_id
                    AND newer.result IN ('complete','partial')
              )
        )
        SELECT file_id, path, name, ext, rev_id, page, status, error_code FROM issues
        ORDER BY path COLLATE NOCASE, path, file_id, page
        LIMIT ? OFFSET ?
        """,
        (*OCR_EXTS, limit + 1, offset),
    ).fetchall()
    columns = ("file_id", "path", "name", "ext", "rev_id", "page", "status", "error_code")
    return [
        dict(zip(columns, row), retryable=(
            row[4] is not None and row[6] not in ("missing", "offline", "encrypted", "corrupt", "ocr_running")
        ))
        for row in rows
    ]


def requested_pages(con, job_id, rev_id, page=None):
    return [target for (target,) in con.execute(
        "SELECT page FROM ocr_retry_pages WHERE job_id=? AND rev_id=? "
        "AND (? IS NULL OR page=?) ORDER BY page LIMIT 20",
        (job_id, rev_id, page, page),
    )]


def _candidate_pages(con, file_id, revision, page):
    rows = con.execute(
        "SELECT s.page, s.raw_text, c.outcome, c.error_code FROM segments s "
        "LEFT JOIN ocr_coverage c USING(file_id,rev_id,page) "
        "WHERE s.file_id=? AND s.rev_id=? AND s.page>0 AND s.kind IN ('pdf_page','image_page') "
        "AND (? IS NULL OR s.page=?)",
        (file_id, revision, page, page),
    )
    from .ocr import needs_ocr

    return sorted({(target,) for target, raw, status, reason in rows
                   if page is not None or status == "low" or reason or (status is None and needs_ocr(raw))})


def retry(con, vault_path, file_id, *, page=None, revision_id=None, stop=None,
          guarded=True, progress=None):
    """Queue and run only the selected page or document on a background connection."""
    from . import coordinator, exclusions, gom

    outcome = {"result": "stale", "file_id": file_id, "page": page}
    with coordinator.ScanLock(vault_path):
        row = con.execute(
            "SELECT f.path,f.ext,r.rev_id,r.signature FROM files f "
            "JOIN file_revisions r ON r.file_id=f.file_id AND r.active=1 "
            "WHERE f.file_id=? AND f.index_status NOT IN ('excluded','missing','encrypted','corrupt') "
            "AND f.source_status='ok'",
            (file_id,),
        ).fetchone()
        if (row is None or row[1].lower() not in OCR_EXTS
                or (revision_id is not None and row[2] != revision_id)
                or exclusions.is_excluded(row[0], exclusions.list_rules(con))):
            return outcome
        path, _, revision, signature = row
        pages = _candidate_pages(con, file_id, revision, page)
        if not pages or coordinator._stat_sig(path) is None:
            return outcome
        with con:
            queue.enqueue(con, file_id, signature, kind=RETRY_KIND)
            job_id = con.execute(
                "SELECT job_id FROM jobs WHERE file_id=? AND signature=? AND kind=?",
                (file_id, signature, RETRY_KIND),
            ).fetchone()[0]
            con.executemany(
                "INSERT OR IGNORE INTO ocr_retry_pages(job_id,rev_id,page) VALUES (?,?,?)",
                ((job_id, revision, target) for (target,) in pages),
            )
            con.execute(
                "UPDATE jobs SET status='running', attempts=0, not_before=0, "
                "lease_until=?, error_code=NULL WHERE job_id=?",
                (queue.now() + queue.LEASE_SEC, job_id),
            )
        job = {"job_id": job_id, "file_id": file_id, "signature": signature,
               "kind": RETRY_KIND, "attempts": 0}
        session = None
        try:
            if guarded:
                from .workers import OcrSession

                session = OcrSession()
            while True:
                if stop and stop():
                    raise InterruptedError
                result = coordinator._process_ocr_job(
                    con, job, os.path.dirname(vault_path), stop, guarded, session, progress,
                    selected_page=page,
                )
                if result != "continuing":
                    break
        except InterruptedError:
            con.set_progress_handler(None, 0)
            queue.defer(con, job_id, 0, "CANCELLED")
            result = "cancelled"
        except TimeoutError:
            result = queue.fail(con, job_id, "PROCESS_TIMEOUT")
        except (OSError, RuntimeError, EOFError):
            result = queue.fail(con, job_id, "OCR_FAILED")
        finally:
            if session is not None:
                session.kill()
        if result == "done":
            targets = {target for (target,) in pages}
            failed = con.execute(
                "SELECT page FROM ocr_coverage WHERE file_id=? AND rev_id=? AND "
                "(outcome='low' OR error_code IS NOT NULL)", (file_id, revision),
            )
            if any(target in targets for (target,) in failed):
                result = "partial"
        outcome["result"] = result
        if result in ("done", "partial") and gom.model_var_mi():
            outcome["embeddings_pending"] = not _refresh_ocr_vectors(con, file_id, signature, stop)
        return outcome


def _refresh_ocr_vectors(con, file_id, signature, stop):
    """Encode new OCR segments only. The existing embed job covers interrupted work."""
    from . import embed, gom

    rows = con.execute(
        "SELECT s.seg_id, s.label || char(10) || s.raw_text FROM segments s "
        "LEFT JOIN embeddings e ON e.seg_id=s.seg_id AND e.model_ver=? AND e.dim=? "
        "WHERE s.file_id=? AND s.kind='ocr_page' AND e.seg_id IS NULL ORDER BY s.seg_id",
        (embed.MODEL_VER, embed.DIM, file_id),
    ).fetchall()
    if rows:
        try:
            session = embed.isit_oturumu(cancel=stop)
            if session is None:
                return False
            vectors = session.encode([raw for _, raw in rows], gorev="belge", cancel=stop)
            if not (stop and stop()):
                gom.vektor_yaz(con, rows, vectors)
            else:
                return False
        except (InterruptedError, OSError, RuntimeError, ValueError):
            return False
    outstanding = con.execute(
        "SELECT 1 FROM segments s LEFT JOIN embeddings e "
        "ON e.seg_id=s.seg_id AND e.model_ver=? AND e.dim=? "
        "WHERE s.file_id=? AND s.kind NOT IN ('name_only','context') AND e.seg_id IS NULL LIMIT 1",
        (embed.MODEL_VER, embed.DIM, file_id),
    ).fetchone()
    if outstanding is not None:
        return False
    con.execute("DELETE FROM jobs WHERE file_id=? AND signature=? AND kind='embed'", (file_id, signature))
    con.commit()
    return True
