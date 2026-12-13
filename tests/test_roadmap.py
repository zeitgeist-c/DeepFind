"""Acceptance of filter-only lookup, exact identifiers and targeted OCR retries."""
import os
import time

from deepfind import coordinator, identifiers, migrate, ocr, ocr_review, rank, sorgu, vault
from deepfind.extract import ExtractResult, Segment
from deepfind.job_queue import signature_of
from deepfind.tasks import indexed_text


def _seed(con, path, segments):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fixture")
    old = time.time() - 10
    os.utime(path, (old, old))
    stat = path.stat()
    fid = con.execute(
        "INSERT INTO files(path,name,ext,size,mtime_ns) VALUES(?,?,?,?,?)",
        (str(path), path.name, path.suffix, stat.st_size, stat.st_mtime_ns),
    ).lastrowid
    con.commit()
    coordinator.write_revision(
        con, fid, signature_of(stat.st_size, stat.st_mtime_ns), ExtractResult(segments),
    )
    rev_id = con.execute("SELECT rev_id FROM file_revisions WHERE file_id=?", (fid,)).fetchone()[0]
    return fid, rev_id


def test_filter_only_scopes_pagination_and_saved_tags(tmp_path):
    con = vault.open_vault(str(tmp_path / "vault.db"))
    try:
        migrate.ensure_current(con)
        directory = tmp_path / "Ankara"
        for name, parent, kind in (("a", directory, ".pdf"), ("b", directory / "2024", ".pdf"),
                                   ("c", tmp_path / "Ankara-diger", ".pdf"),
                                   ("d", directory, ".txt")):
            fid, _ = _seed(con, parent / (name + kind),
                           [Segment("pdf_page", 1, "Sayfa 1", "2024 dosya bilgi kaydı")])
            con.execute("INSERT INTO file_tags VALUES(?,?,0)", (fid, "fatura"))
        con.commit()
        filters = dict(year="2024", ext=".pdf", folder=str(directory), tag="Fatura", limit=1)
        first = rank.browse_filtered(con, **filters)
        second = rank.browse_filtered(con, offset=1, **filters)
        assert [first["results"][0]["name"], second["results"][0]["name"]] == ["a.pdf", "b.pdf"]
        assert first["has_more"] and not second["has_more"]
        assert rank.browse_filtered(con)["results"] == []
        rank.save_search(con, "For review", "", "2024", ".pdf", str(directory), "fatura")
        assert rank.saved_searches(con)[0]["tag"] == "fatura"
        assert rank.saved_searches(con)[0]["query"] == ""
    finally:
        con.close()


def test_saved_search_additive_migration_preserves_legacy_records(tmp_path):
    con = vault.open_vault(str(tmp_path / "vault.db"))
    try:
        migrate.ensure_current(con)
        con.execute("ALTER TABLE saved_searches DROP COLUMN tag")
        con.execute("INSERT INTO saved_searches VALUES ('old','kira','2024','.txt',NULL)")
        con.commit()
        migrate.ensure_current(con)
        assert rank.saved_searches(con) == [
            {"name": "old", "query": "kira", "year": "2024", "ext": ".txt", "folder": None}]
    finally:
        con.close()


def test_identifier_across_text_chunks_and_preview_anchor(tmp_path):
    con = vault.open_vault(str(tmp_path / "vault.db"))
    try:
        migrate.ensure_current(con)
        path = tmp_path / "scan.pdf"
        # The start of the value is immediately before a stored chunk boundary.
        text = "x" * 3985 + "\nFatura no: AB-000042\nSözleşme no: K-00017"
        fid, _ = _seed(con, path, [Segment("pdf_page", 1, "Sayfa 1", "Kapak"),
                                  Segment("pdf_page", 2, "Sayfa 2", text)])
        assert sorgu.cozumle('numara:"ab-000042"').alanlar == {"numara": "AB-000042"}
        assert sorgu.cozumle("arama numara:AB-000042").hata
        assert sorgu.cozumle("numara:****").hata
        result = identifiers.search(con, "AB-000042")["results"][0]
        assert (result["file_id"], result["page"], result["identifier_source"]) == (fid, 2, "text")
        assert identifiers.search(con, "AB-42")["results"] == []
        assert identifiers.search(con, "000042")["results"] == []
        assert indexed_text(con, str(path), anchor=result["seg_id"])[0][0] == result["seg_id"]
        assert indexed_text(con, str(path), anchor=result["seg_id"], offset=1)[0][3] == 1
        con.execute("DELETE FROM document_identifiers")
        con.execute("DELETE FROM document_identifier_indexed")
        con.commit()
        assert identifiers.backfill(con, limit=1) == {"processed": 1, "remaining": 0}
        assert identifiers.search(con, "K-00017")["results"][0]["page"] == 2
        path.write_bytes(b"new revision")
        stat = path.stat()
        con.execute("UPDATE files SET size=?,mtime_ns=? WHERE file_id=?", (stat.st_size, stat.st_mtime_ns, fid))
        con.commit()
        assert identifiers.search(con, "AB-000042")["results"] == []
        coordinator.write_revision(con, fid, signature_of(stat.st_size, stat.st_mtime_ns),
                                   ExtractResult([Segment("pdf_page", 1, "Sayfa 1", "Fatura no: AB-000043")]))
        assert identifiers.search(con, "AB-000043")["results"][0]["page"] == 1
    finally:
        con.close()


def test_retry_only_selected_page_and_preserve_existing_text_on_failure(tmp_path, monkeypatch):
    database = str(tmp_path / "vault.db")
    con = vault.open_vault(database)
    try:
        migrate.ensure_current(con)
        doc = tmp_path / "scan.pdf"
        fid, revision = _seed(con, doc, [Segment("pdf_page", 1, "Sayfa 1", ""),
                                          Segment("pdf_page", 2, "Sayfa 2", "")])
        con.executemany(
            "INSERT INTO ocr_coverage VALUES(?,?,?,?,?)",
            [(fid, revision, 1, "low", "NO_TEXT"), (fid, revision, 2, "basic", None)],
        )
        con.executemany(
            "INSERT INTO segments(file_id,rev_id,kind,page,label,raw_text) VALUES(?,?,'ocr_page',?,?,?)",
            [(fid, revision, 1, "Sayfa 1", "Önceki metin"), (fid, revision, 2, "Sayfa 2", "Diğer sayfa")],
        )
        con.commit()
        assert [(row["page"], row["retryable"]) for row in ocr_review.list_issues(con)] == [(1, True)]
        monkeypatch.setattr(ocr, "ram_allows", lambda: True)
        pages_seen = []
        replies = iter([ocr.OcrPage(1, method="low", error_code="NO_TEXT"),
                        ocr.OcrPage(1, "Fatura no: AS-0001", 98, 3, "basic")])

        def read(_path, pages):
            pages_seen.extend(pages)
            return [next(replies)]

        monkeypatch.setattr(ocr, "ocr_document", read)
        failed = ocr_review.retry(con, database, fid, page=1, revision_id=revision, guarded=False)
        assert failed["result"] == "partial"
        assert con.execute("SELECT raw_text FROM segments WHERE kind='ocr_page' ORDER BY page").fetchall() == [
            ("Önceki metin",), ("Diğer sayfa",)]
        cancelled = ocr_review.retry(con, database, fid, page=1, revision_id=revision,
                                     guarded=False, stop=lambda: True)
        assert cancelled["result"] == "cancelled"
        assert con.execute(
            "SELECT status,lease_until FROM jobs WHERE kind=?", (ocr_review.RETRY_KIND,),
        ).fetchone() == ("pending", 0)
        assert ocr_review.retry(con, database, fid, page=1, revision_id=revision + 1,
                                guarded=False)["result"] == "stale"
        done = ocr_review.retry(con, database, fid, page=1, revision_id=revision, guarded=False)
        assert done["result"] == "done" and pages_seen == [0, 0]
        assert identifiers.search(con, "AS-0001")["results"][0]["identifier_source"] == "ocr"
        assert con.execute("SELECT raw_text FROM segments WHERE kind='ocr_page' AND page=2").fetchone() == (
            "Diğer sayfa",)
        assert ocr_review.list_issues(con) == []
    finally:
        con.close()
