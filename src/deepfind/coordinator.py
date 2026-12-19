"""Tarama koordinatoru: tek aktif tarama, artimli kuyruk, kismi kapsam, degisen dosya."""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import nullcontext

from . import exclusions as exc
from . import extract as ex
from . import gom as gom_mod
from . import normalize as nz
from . import ocr as ocr_mod
from . import ocr_review
from . import job_queue as q
from . import scan as scan_mod
from . import scan_summary
from .migrate import EXTRACTOR_VERSION
from . import migrate
from .theme import t

STABLE_NS = 2_000_000_000  # 2 sn icinde degismisse kararli degil
DEFER_SEC = 60

try:
    from .theme import TABLES as _TABLES
    KESIF_ASAMALARI = {"Klasörler keşfediliyor", "Kopyalar doğrulanıyor"}
    for _tab in _TABLES.values():
        for _anahtar in ("Klasörler keşfediliyor", "Kopyalar doğrulanıyor"):
            _deger = _tab.get(_anahtar)
            if _deger:
                KESIF_ASAMALARI.add(_deger)
except Exception:
    KESIF_ASAMALARI = {"Klasörler keşfediliyor", "Kopyalar doğrulanıyor"}


def emit_progress(sink, payload=None, **kw):
    """Ilerleme olayi: kesif mi islem mi oldugunu 'phase' ile ayirir.
    payload tam sayac sozlugu olabilir; eksik cagrida yalniz verilenler gider."""
    data = dict(payload or {})
    data.update(kw)
    stage = data.get("stage", "")
    data["phase"] = "kesif" if stage in KESIF_ASAMALARI else "islem"
    sink(data)


class AlreadyRunning(Exception):
    pass


class ScanLock:
    """Kasa dizininde capraz-surec kilidi (SCN-05: ikinci tarama acilmaz)."""

    def __init__(self, vault_path: str):
        self.path = os.path.join(os.path.dirname(os.path.abspath(vault_path)), "scan.lock")
        self.fh = None

    def __enter__(self):
        import msvcrt
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fh = open(self.path, "w")
        try:
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.fh.close()
            self.fh = None
            raise AlreadyRunning("baska bir tarama aktif")
        return self

    def __exit__(self, *a):
        if self.fh is None:
            return
        import msvcrt
        try:
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()
            self.fh = None


def _stat_sig(path: str):
    try:
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def ensure_file(con, entry, *, commit=True) -> int:
    con.execute(
        "INSERT INTO files(path, name, ext, size, mtime_ns) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime_ns=excluded.mtime_ns, source_status='ok'",
        (entry.path, entry.name, entry.ext, entry.size, entry.mtime_ns),
    )
    if commit:
        con.commit()
    return con.execute("SELECT file_id FROM files WHERE path=?", (entry.path,)).fetchone()[0]


def active_signature(con, file_id: int) -> str | None:
    r = con.execute(
        "SELECT signature FROM file_revisions WHERE file_id=? AND active=1 AND extractor=?", (file_id, EXTRACTOR_VERSION)
    ).fetchone()
    return r[0] if r else None


def _discard_previous_work(con, file_id: int, signature: str) -> None:
    con.execute("DELETE FROM jobs WHERE file_id=? AND signature<>?", (file_id, signature))
    con.execute("DELETE FROM extraction_stage WHERE file_id=? AND signature<>?", (file_id, signature))


def note_discovered(con, entry, *, commit=True) -> str:
    """Kesif sonucu: 'queued' | 'skipped'. Idempotent: bitmis imza tekrar kuyruga girmez.
    commit=False ile cagiran toplu commit yapar (kesif dongusu); tekil kullanimda True."""
    fid = ensure_file(con, entry, commit=False)
    con.execute("CREATE TABLE IF NOT EXISTS scan_selected(file_id INTEGER PRIMARY KEY)")
    con.execute("INSERT OR IGNORE INTO scan_selected VALUES (?)", (fid,))
    sig = q.signature_of(entry.size, entry.mtime_ns)
    _discard_previous_work(con, fid, sig)
    status = con.execute("SELECT index_status FROM files WHERE file_id=?", (fid,)).fetchone()[0]
    if active_signature(con, fid) != sig or status in ("missing", "excluded"):
        con.execute("UPDATE files SET index_status=CASE WHEN EXISTS(SELECT 1 FROM segments s WHERE s.file_id=files.file_id) THEN 'partial' ELSE 'pending' END,error_code='REINDEX_PENDING' WHERE file_id=?", (fid,))
        q.enqueue(con, fid, sig)
        if commit:
            con.commit()
        return "queued"
    if commit:
        con.commit()
    return "skipped"


def find_resumable_run(con, root: str):
    """Bitmemis (finished_at NULL) son taramayi dondur; yoksa None.
    Manifest anlik goruntuleri (result='manifest') resume'a konu olmaz."""
    row = con.execute(
        "SELECT run_id FROM scan_runs WHERE root=? AND finished_at IS NULL"
        " AND COALESCE(result, '') <> 'manifest'"
        " ORDER BY run_id DESC LIMIT 1", (root,)).fetchone()
    return row[0] if row else None


def apply_tag_rules(con, file_id: int, name: str, text: str = "") -> set:
    """Run the stored rules, return the added tags. Never touch manual tags."""
    from . import rank as rank_mod
    from . import normalize as nz
    try:
        rules = rank_mod.tag_rules(con)
    except Exception:
        return set()
    if not rules:
        return set()
    blob = nz.folded((name or "") + "\n" + (text or ""))
    eklenen = set()
    for r in rules:
        keys = [k.strip().lower() for k in nz.folded(r["keywords"]).split(",")]
        keys = [k for k in keys if k]
        if not keys:
            continue
        vurdu = all(k in blob for k in keys) if r["mode"] == "all" else any(k in blob for k in keys)
        if vurdu:
            rank_mod.set_tag(con, file_id, r["tag"], auto=1)
            eklenen.add(r["tag"])
    return eklenen


def build_manifest(con, root: str) -> tuple:
    """Taramadan once toplam listeyi cikarir. Donus: (run_id, toplam).
    Anlik goruntu satiridir (result='manifest'); resume'a konu olmaz."""
    absroot = os.path.abspath(root)
    run_id = con.execute(
        "INSERT INTO scan_runs(root, started_at, result) VALUES (?, ?, 'manifest')",
        (absroot, int(time.time()))
    ).lastrowid
    total = 0
    aktif = scan_mod.aktif_turler(con)
    for e in scan_mod.walk_ro(absroot):
        if e.ext not in aktif:
            continue
        fid = ensure_file(con, e, commit=False)
        con.execute("INSERT OR IGNORE INTO scan_manifest VALUES (?,?,?,?)",
                    (run_id, fid, e.size, e.mtime_ns))
        total += 1
        if total % 64 == 0:
            con.commit()
    con.execute("UPDATE scan_runs SET finished_at=?, result=? WHERE run_id=?",
                (int(time.time()), "manifest", run_id))
    con.commit()
    return run_id, total


def write_revision(con, file_id: int, sig: str, res: ex.ExtractResult,
                     context: str = "") -> None:
    """Change the file, revision and content sections in one transaction."""
    import unicodedata
    from . import normalize as nz
    if 'start_offset' not in {r[1] for r in con.execute('PRAGMA table_info(segments)')}:
        migrate.ensure_archive(con)
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("UPDATE file_revisions SET active=0 WHERE file_id=?", (file_id,))
        con.execute(
            "INSERT INTO file_revisions(file_id, signature, extractor, created_at, active)"
            " VALUES (?, ?, ?, ?, 1)",
            (file_id, sig, EXTRACTOR_VERSION, int(time.time())),
        )
        rev_id = con.execute("SELECT last_insert_rowid()").fetchone()[0]
        con.execute("DELETE FROM segments WHERE file_id=?", (file_id,))

        def _row(kind, page, label, raw):
            raw = unicodedata.normalize("NFC", raw or "")
            return (file_id, rev_id, kind, page, label, raw)

        if res.segments:
            for segment in res.segments:
                for part, start, end in ex.chunks(segment):
                    con.execute('INSERT INTO segments(file_id,rev_id,kind,page,label,raw_text,start_offset,end_offset) VALUES (?,?,?,?,?,?,?,?)',
                                _row(part.kind,part.page,part.label,part.raw_text)+(start,end))
        to_write = []
        if not res.segments:
            row = con.execute("SELECT name FROM files WHERE file_id=?", (file_id,)).fetchone()
            to_write = [_row("name_only", None, row[0], row[0])]
        if context.strip():
            cx = unicodedata.normalize("NFC", context.strip())
            to_write.append((file_id, rev_id, "context", None, "Konum", cx))
        name = con.execute("SELECT name FROM files WHERE file_id=?", (file_id,)).fetchone()[0]
        if res.segments:
            to_write.append(_row("name_only", None, t("Dosya adı"), name))
        con.executemany(
            "INSERT INTO segments(file_id, rev_id, kind, page, label, raw_text)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            to_write,
        )
        con.execute("DELETE FROM file_years WHERE file_id=?", (file_id,))
        name = con.execute("SELECT name FROM files WHERE file_id=?", (file_id,)).fetchone()[0]
        years=set(nz.extract_years(name, context))
        for segment in res.segments or []:
            years.update(nz.extract_years(segment.raw_text))
        for y in sorted(years):
            con.execute(
                "INSERT INTO file_years(file_id, year, source, evidence) VALUES (?,?,?,?)"
                " ON CONFLICT(file_id, year) DO NOTHING",
                (file_id, y, "name", name),
            )
        con.execute(
            "UPDATE files SET index_status=?, error_code=? WHERE file_id=?",
            (res.status, res.error_code, file_id),
        )
        from . import identifiers
        identifiers.refresh(con, file_id)
        con.execute("COMMIT")
    except Exception:
        if getattr(con, "in_transaction", False):
            try:
                con.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
        raise
    try:
        name = con.execute("SELECT name FROM files WHERE file_id=?", (file_id,)).fetchone()[0]
        ornek = "\n".join(r[0] for r in con.execute(
            "SELECT substr(raw_text, 1, 2000) FROM segments WHERE file_id=?"
            " AND kind NOT IN ('name_only','context') LIMIT 6", (file_id,)).fetchall())
        apply_tag_rules(con, file_id, name or "", ornek)
    except Exception:
        pass


def _context_for(path: str, root: str) -> str:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        rel = os.path.basename(path)
    parts = [p for p in os.path.dirname(rel).split(os.sep) if p and p != "."]
    return " / ".join(parts[-2:])


def _queue_changed_file(con, file_id: int, stat_signature) -> None:
    signature = q.signature_of(*stat_signature)
    con.execute("UPDATE files SET size=?, mtime_ns=?, source_status='ok', "
                "index_status=CASE WHEN EXISTS(SELECT 1 FROM segments s WHERE s.file_id=files.file_id) "
                "THEN 'partial' ELSE 'pending' END, error_code='REINDEX_PENDING' WHERE file_id=?",
                (*stat_signature, file_id))
    q.enqueue(con, file_id, signature)
    _discard_previous_work(con, file_id, signature)
    con.commit()


def _process_job(con, job: dict, rules: list, vault_dir: str, root: str, stop=None, guarded=False) -> str:
    fid, sig = job["file_id"], job["signature"]
    row = con.execute("SELECT path, ext FROM files WHERE file_id=?", (fid,)).fetchone()
    if not row:
        q.complete(con, job["job_id"])
        return "gone"
    path, ext = row
    if exc.is_excluded(path, rules):
        con.execute("DELETE FROM segments WHERE file_id=?", (fid,))
        con.execute("DELETE FROM jobs WHERE file_id=?", (fid,))
        con.commit()
        return "excluded"
    st = _stat_sig(path)
    if st is None:
        con.execute("UPDATE files SET source_status='offline',error_code='SOURCE_OFFLINE' WHERE file_id=?", (fid,))
        q.defer(con, job["job_id"], DEFER_SEC, "SOURCE_OFFLINE")
        return "offline"
    size, mtime = st
    if time.time_ns() - mtime < STABLE_NS:
        q.defer(con, job["job_id"], DEFER_SEC, "FILE_UNSTABLE")
        return "unstable"
    cur_sig = q.signature_of(size, mtime)
    if cur_sig != sig:
        _queue_changed_file(con, fid, st)
        return "changed"
    cursor = con.execute('SELECT cursor FROM jobs WHERE job_id=?',(job['job_id'],)).fetchone()[0]
    if guarded:
        from .workers import run_work
        res = run_work("extract_window", (path, ext, size, cursor), stop=stop,timeout=180 if ext=='.doc' else 60)
    else:
        res = ex.extract_window(path, ext, size, cursor)
    st2 = _stat_sig(path)
    if st2 is None:
        con.execute("UPDATE files SET source_status='offline',error_code='SOURCE_OFFLINE' WHERE file_id=?", (fid,))
        q.defer(con, job["job_id"], DEFER_SEC, "SOURCE_OFFLINE")
        return "offline"
    if st2 != st:
        # Never publish a mixed extraction when the source changed during the read.
        _queue_changed_file(con, fid, st2)
        return "changed"
    previous=con.execute('SELECT 1 FROM segments WHERE file_id=? AND kind NOT IN (\'name_only\',\'context\') LIMIT 1',(fid,)).fetchone()
    if res.status not in ('ok','partial') or (res.status=='partial' and not res.segments):
        if not previous:
            write_revision(con,fid,cur_sig,res,_context_for(path,root))
        con.execute('UPDATE files SET index_status=?,error_code=?,coverage=? WHERE file_id=?',
                    ('partial' if previous else res.status,res.error_code,t('Önceki indeks korunuyor') if previous else t('İçerik okunamadı'),fid))
        con.commit()
        return q.fail(con,job['job_id'],res.error_code or 'EXTRACT_FAILED')
    if cursor==0:
        con.execute('DELETE FROM extraction_stage WHERE file_id=?',(fid,))
    position=con.execute('SELECT coalesce(max(position),-1)+1 FROM extraction_stage WHERE file_id=? AND signature=?',(fid,cur_sig)).fetchone()[0]
    for segment in res.segments:
        con.execute('INSERT INTO extraction_stage VALUES (?,?,?,?,?,?,?,?)',(fid,cur_sig,position,segment.kind,segment.page,segment.label,segment.raw_text,segment.start_offset)); position+=1
    if res.next_cursor is not None:
        con.execute("UPDATE jobs SET cursor=?,status='pending',lease_until=0 WHERE job_id=?",(res.next_cursor,job['job_id']))
        con.execute("UPDATE files SET coverage=? WHERE file_id=?",(f'{res.next_cursor} kaynak bölümü işlendi; devam ediyor',fid))
        con.commit()
        return 'continuing'
    class StagedSegments:
        def __bool__(self): return bool(position)
        def __iter__(self):
            for kind,page,label,raw,start in con.execute('SELECT kind,page,label,raw_text,start_offset FROM extraction_stage WHERE file_id=? AND signature=? ORDER BY position',(fid,cur_sig)):
                yield ex.Segment(kind,page,label,raw,start)
    res.segments=StagedSegments()
    con.commit()
    write_revision(con, fid, cur_sig, res, _context_for(path, root))
    con.execute("UPDATE files SET source_status='ok' WHERE file_id=?",(fid,)); con.commit()
    if gom_mod.model_var_mi():
        q.enqueue(con, fid, cur_sig, kind="embed")
    # Ince metinli PDF sayfalari -> agir OCR fazi (ayri is; ayni kaynagi paralel okumaz)
    if ext in ({'.pdf'} | {'.jpg','.jpeg','.png','.tif','.tiff'}) and res.status in ("ok", "partial"):
        thin = [s.page for s in (res.segments or [])
                if s.kind in ('pdf_page','image_page') and ocr_mod.needs_ocr(s.raw_text)]
        if thin:
            q.enqueue(con, fid, cur_sig, kind="ocr")
            con.execute("UPDATE files SET index_status='partial',error_code='OCR_PENDING' WHERE file_id=?",(fid,))
            con.commit()
    con.execute('DELETE FROM extraction_stage WHERE file_id=?',(fid,))
    con.execute("UPDATE files SET coverage=? WHERE file_id=?",('Metin kaydedildi; OCR durumu ayrıca izlenir',fid))
    q.complete(con, job["job_id"])
    return "done"


def _process_ocr_job(con, job: dict, vault_dir: str, stop=None, guarded=False, session=None,
                     progress=None, *, selected_page=None) -> str:
    """Agir OCR fazi: ince sayfalari oku, ayni revizyona ocr_page segmentleri ekle.

    session: guarded modda tarama turu boyunca yeniden kullanilan isci (motoru
    bir kez yukler); None ise taze surec acilir."""
    fid, sig = job["file_id"], job["signature"]
    manual = job["kind"] == ocr_review.RETRY_KIND
    if active_signature(con, fid) != sig:
        q.complete(con, job["job_id"])  # eski surum; yeni extract isi gecerli
        return "stale"
    row = con.execute("SELECT path,ext FROM files WHERE file_id=?", (fid,)).fetchone()
    if not row:
        q.complete(con, job["job_id"])
        return "gone"
    path,ext = row
    rev = con.execute("SELECT rev_id FROM file_revisions WHERE file_id=? AND active=1",
                      (fid,)).fetchone()
    if not rev:
        q.complete(con, job["job_id"])
        return "gone"
    rev_id = rev[0]
    if manual:
        pages = ocr_review.requested_pages(con, job["job_id"], rev_id, selected_page)
    else:
        pages = _pending_ocr_pages(con, fid, rev_id)
    if not pages:
        if selected_page is None:
            q.complete(con, job["job_id"])
        else:
            q.defer(con, job["job_id"], 0, "OCR_INCOMPLETE")
        return "noop"
    st = _stat_sig(path)
    if st is None:
        q.defer(con, job["job_id"], DEFER_SEC, "SOURCE_OFFLINE")
        return "deferred"
    if q.signature_of(*st) != sig:
        _queue_changed_file(con, fid, st)
        return "stale"
    if not ocr_mod.ram_allows():
        q.defer(con, job["job_id"], DEFER_SEC, "MEMORY_LIMIT")
        return "deferred"
    pages = pages[:20]
    pages_0 = [page - 1 for page in pages]
    if ext != '.pdf':
        if guarded:
            if session is not None:
                results, _wd = session.call('image_ocr', (path, pages_0, vault_dir),
                                            timeout=min(1800, max(180, len(pages_0) * 90)), stop=stop)
            else:
                from .workers import run_work
                results, _wd = run_work('image_ocr', (path, pages_0, vault_dir),
                                        timeout=min(1800, max(180, len(pages_0) * 90)), stop=stop)
        else:
            from .image_ocr import ocr_images
            results, _wd = ocr_images(path, pages_0, vault_dir)
    elif guarded:
        # Sayfa render+OCR ~1-3 sn; butce sayfa basi 60 sn, tavan 30 dk.
        # Motor yuklenmesi oturumda bir kez odenir (session) ya da run_work'te.
        if session is not None:
            results = session.call("ocr", (path, pages_0),
                                        timeout=min(1800, max(120, len(pages_0) * 60)), stop=stop,
                                        progress=progress)
        else:
            from .workers import run_work
            results = run_work("ocr", (path, pages_0),
                                    timeout=min(1800, max(180, len(pages_0) * 60)), stop=stop,
                                    progress=progress)
    else:
        results = ocr_mod.ocr_document(path, pages_0)
    if stop and stop():
        raise InterruptedError
    st = _stat_sig(path)
    if st is None:
        q.defer(con, job["job_id"], DEFER_SEC, "SOURCE_OFFLINE")
        return "deferred"
    if q.signature_of(*st) != sig:
        _queue_changed_file(con, fid, st)
        return "stale"
    if results and any(r.method in ("deferred", "unavailable") for r in results):
        failed = next(r for r in results if r.method in ("deferred", "unavailable"))
        reason = failed.error_code or "MODEL_MISSING"
        if not manual:
            con.execute("UPDATE files SET index_status='partial',error_code=? WHERE file_id=?",
                        (reason, fid))
        q.defer(con, job["job_id"], DEFER_SEC, reason)
        return "deferred"
    if len(results) != len(pages) or {result.page for result in results} != set(pages):
        return q.fail(con, job["job_id"], "OCR_INCOMPLETE")
    return _publish_ocr(con, job, rev_id, path, results, manual, selected_page)


def _pending_ocr_pages(con, file_id, rev_id):
    rows = con.execute(
        "SELECT DISTINCT page, raw_text FROM segments s WHERE file_id=? AND rev_id=? "
        "AND page>0 AND kind IN ('pdf_page','image_page') AND NOT EXISTS "
        "(SELECT 1 FROM ocr_coverage c WHERE c.file_id=s.file_id AND c.rev_id=s.rev_id AND c.page=s.page)",
        (file_id, rev_id),
    )
    return sorted({page for page, raw in rows if ocr_mod.needs_ocr(raw)})


def _publish_ocr(con, job, rev_id, path, results, manual, selected_page):
    """Publish coverage and usable text atomically for this revision only."""
    fid, jid, signature = job["file_id"], job["job_id"], job["signature"]
    con.execute("BEGIN IMMEDIATE")
    try:
        current = con.execute(
            "SELECT 1 FROM file_revisions r JOIN files f USING(file_id) "
            "WHERE r.rev_id=? AND r.active=1 AND f.index_status<>'excluded' AND f.path=?",
            (rev_id, path),
        ).fetchone()
        if not current or exc.is_excluded(path, exc.list_rules(con)):
            con.execute("DELETE FROM jobs WHERE job_id=?", (jid,))
            con.commit()
            return "stale"
        changed = False
        low_quality = False
        for r in results:
            raw = r.text.strip()
            usable = r.method == "blank" or (
                r.method != "low" and not r.error_code and r.words and raw and r.mean_conf >= 40
            )
            low_quality |= not usable
            outcome = r.method if usable else "low"
            reason = (r.error_code or "OCR_LOW_QUALITY") if not usable else None
            con.execute("INSERT OR REPLACE INTO ocr_coverage VALUES (?,?,?,?,?)",
                        (fid, rev_id, r.page, outcome, reason))
            if manual:
                con.execute("DELETE FROM ocr_retry_pages WHERE job_id=? AND page=?", (jid, r.page))
            if not usable and (manual or con.execute(
                "SELECT 1 FROM segments WHERE file_id=? AND rev_id=? AND kind='ocr_page' AND page=?",
                (fid, rev_id, r.page),
            ).fetchone()):
                continue
            removed = con.execute(
                "DELETE FROM segments WHERE file_id=? AND rev_id=? AND kind='ocr_page' AND page=?",
                (fid, rev_id, r.page),
            )
            changed |= bool(removed.rowcount)
            if r.words and raw and r.method != "blank":
                con.execute(
                    "INSERT INTO segments(file_id, rev_id, kind, page, label, raw_text,"
                    " method, confidence) VALUES (?,?,?,?,?,?,?,?)",
                    (fid, rev_id, "ocr_page", r.page, f"Sayfa {r.page} (OCR)",
                     raw, r.method, round(r.mean_conf, 1)),
                )
                changed = True
        if changed:
            from . import identifiers

            identifiers.refresh(con, fid)
            if gom_mod.model_var_mi():
                q.enqueue(con, fid, signature, kind="embed")

        remaining = (ocr_review.requested_pages(con, jid, rev_id) if manual
                     else _pending_ocr_pages(con, fid, rev_id))
        previous_low = con.execute(
            "SELECT 1 FROM ocr_coverage WHERE file_id=? AND rev_id=? "
            "AND (outcome='low' OR error_code IS NOT NULL) LIMIT 1",
            (fid, rev_id),
        ).fetchone()
        if previous_low:
            con.execute("UPDATE files SET index_status='partial',error_code='OCR_LOW_QUALITY' WHERE file_id=?", (fid,))
        elif not remaining and (not manual or not _pending_ocr_pages(con, fid, rev_id)):
            con.execute(
                "UPDATE files SET index_status='ok',error_code=NULL WHERE file_id=? "
                "AND error_code IN ('OCR_PENDING','OCR_LOW_QUALITY','MODEL_MISSING','ENGINE_UNAVAILABLE')",
                (fid,),
            )
        if remaining:
            con.execute("UPDATE jobs SET status='pending',lease_until=0 WHERE job_id=?", (jid,))
        else:
            con.execute("DELETE FROM jobs WHERE job_id=?", (jid,))
        con.commit()
    except InterruptedError:
        con.rollback()
        raise
    except Exception:
        con.rollback()
        return q.fail(con, job["job_id"], "CORRUPT_DOCUMENT")
    if remaining and selected_page is None:
        return "continuing"
    return "partial" if manual and low_quality else "done"


def _sebep_yardim(kod):
    """Kullanıcının ne yapabileceğini söyler; sabit sözcükler, kayıt-güvenli."""
    return {
        'MODEL_MISSING': t("Anlamsal arama modeli bulunamadı. Ayarlar → 'Anlamsal arama modelini indir' ile indirin."),
        'MODEL_CORRUPT': t("Model dosyası doğrulamadan geçemedi. Ayarlar → 'Anlamsal arama modelini indir' ile yeniden indirin."),
        'ENGINE_MISSING': t("Çalışma motoru bulunamadı. Ayarlar → çalışma motorunu değiştirip 'Motoru yeniden başlat'a basın."),
        'ENGINE_START_ERROR': t("Vektör motoru açılamadı. Ayarlar → 'Motoru yeniden başlat'ı deneyin."),
        'ENGINE_TIMEOUT': t("Vektör motoru zaman aşımına uğradı. Sakin bir anda yeniden tarayın veya CPU motorunu seçin."),
        'CANCELLED': t("Hazırlık iptal edildi."),
    }.get(kod or '', '')


def _sebep_kisa(kod):
    return {
        'MODEL_MISSING': t('Model eksik; anlamsal dizin atlandı'),
        'MODEL_CORRUPT': t('Model doğrulanamadı; anlamsal dizin atlandı'),
        'ENGINE_MISSING': t('Çalışma motoru eksik; anlamsal dizin atlandı'),
        'ENGINE_START_ERROR': t('Vektör motoru açılamadı; anlamsal dizin atlandı'),
        'ENGINE_TIMEOUT': t('Vektör motoru zaman aşımı; anlamsal dizin atlandı'),
        'CANCELLED': t('Hazırlık iptal edildi'),
    }.get(kod or '', '')


def embedding_hazirlik(stop=None):
    """Model + motor ön denetimi: envanter ve belge işlemeden önce çağrılır.

    Dönüş: {'hazir': bool, 'kod': str|None, 'kisa': str, 'yardim': str}.
    Başarısızlık taramayı durdurmaz; metin dizini sürer, vektörler atlanır.
    embed modülü kullanılır: birim testleri fake oturumu buradan verir.
    """
    from . import embed as eng
    from . import gom as gom_mod
    from . import model_indir as mi
    if stop and stop():
        return {'hazir': False, 'kod': 'CANCELLED', 'kisa': _sebep_kisa('CANCELLED'),
                'yardim': _sebep_yardim('CANCELLED')}
    if not gom_mod.model_var_mi():
        return {'hazir': False, 'kod': 'MODEL_MISSING', 'kisa': _sebep_kisa('MODEL_MISSING'),
                'yardim': _sebep_yardim('MODEL_MISSING')}
    try:
        bozuk = mi.gerekli_mi()
    except OSError:
        bozuk = True
    if bozuk:
        return {'hazir': False, 'kod': 'MODEL_CORRUPT', 'kisa': _sebep_kisa('MODEL_CORRUPT'),
                'yardim': _sebep_yardim('MODEL_CORRUPT')}
    try:
        ot = eng.isit_oturumu(cancel=stop)
    except TimeoutError:
        return {'hazir': False, 'kod': 'ENGINE_TIMEOUT', 'kisa': _sebep_kisa('ENGINE_TIMEOUT'),
                'yardim': _sebep_yardim('ENGINE_TIMEOUT')}
    except InterruptedError:
        ot = None
    if ot is not None:
        return {'hazir': True, 'kod': None, 'kisa': '', 'yardim': ''}
    if stop and stop():
        return {'hazir': False, 'kod': 'CANCELLED', 'kisa': _sebep_kisa('CANCELLED'),
                'yardim': _sebep_yardim('CANCELLED')}
    kod = eng.status_code() or 'ENGINE_START_ERROR'
    return {'hazir': False, 'kod': kod, 'kisa': _sebep_kisa(kod), 'yardim': _sebep_yardim(kod)}


def run_scan(con, vault_path: str, root: str, stop=None, guarded=False, progress=None, limit=None,
             *, inventory_only=False, prepared=None, lock_held=False, fresh_inventory=False, require_vectors=True) -> dict:
    """Tam tarama: kesif + kuyruk isleme. stop(): duraklat/iptal bayragi.
    limit: bu calistirmada en fazla kac dosya islenir (kalan is pending kalir).
    require_vectors=False is for extraction-only diagnostics, never the GUI."""
    nz.install(con)  # Old snapshots can contain legacy triggers until migrated.
    stats = {"found": 0, "done": 0, "changed": 0, "unstable": 0, "failed": 0,
             "missing": 0, "ocr_done": 0, "ocr_deferred": 0, "ocr_failed": 0,
             "embed_done": 0,
             "hashed": 0, "skipped": 0, "complete": False, "result": "partial"}
    if "updated_at" not in {r[1] for r in con.execute("PRAGMA table_info(scan_runs)")}:
        migrate.ensure_v8(con)
    migrate.ensure_archive(con)
    with (nullcontext() if lock_held else ScanLock(vault_path)):
        from .schema import ensure_embeddings
        ensure_embeddings(con)
        aktif = scan_mod.aktif_turler(con)
        if not prepared:
            con.execute("DELETE FROM scan_manifest WHERE run_id IN (SELECT run_id FROM scan_runs "
                        "WHERE finished_at IS NOT NULL AND coalesce(result,'')<>'manifest')")
            con.commit()
        con.execute("CREATE TABLE IF NOT EXISTS scan_selected(file_id INTEGER PRIMARY KEY)")
        absroot = os.path.abspath(root)
        run_id = prepared['run_id'] if prepared else find_resumable_run(con, absroot)
        if run_id is None:
            run_id = con.execute(
                "INSERT INTO scan_runs(root, started_at) VALUES (?, ?)", (absroot, int(time.time()))
            ).lastrowid
            con.execute("DELETE FROM scan_selected")
            con.commit()
        if not prepared or fresh_inventory:
            # Re-enumerate on resume. Parent timestamps do not track changes
            # to existing files or events inside a descendant directory.
            con.execute('DELETE FROM scan_selected')
            con.execute('DELETE FROM scan_manifest WHERE run_id=?', (run_id,))
            con.execute('DELETE FROM scan_scopes WHERE run_id=?', (run_id,))
            con.execute('DELETE FROM scan_errors WHERE run_id=?', (run_id,))
            con.commit()
        q.recover_running(con)
        rules = exc.list_rules(con)
        all_complete = prepared.get('scope_complete', True) if prepared else True
        seen = set()
        documents = None
        stats.update(inventory_ready=False, phase_key='inventory', phase_done=0, phase_total=0,
                     documents_done=0, documents_total=0, embedding_ready=True, reason_code=None,
                     reason_stage='', reason_help='')
        # Envanter ve belge işlemeden önce model + motor hazırlığı (madde 2).
        # prepared ikinci çağrıda eski nedeni taşır; taze denetim her turda yeniden koşar.
        hazirlik = {'hazir': True, 'kod': None, 'kisa': '', 'yardim': ''}
        scan_sutunlar = {r[1] for r in con.execute("PRAGMA table_info(scan_runs)")}
        hata_sutunu = 'error_code' in scan_sutunlar
        if prepared:
            stats.update(prepared)
            con.execute('DELETE FROM scan_selected')
            if aktif:
                marks = ",".join("?" * len(aktif))
                con.execute(
                    'INSERT INTO scan_selected SELECT m.file_id FROM scan_manifest m '
                    f'JOIN files f ON f.file_id=m.file_id WHERE m.run_id=? AND f.ext IS NOT NULL AND lower(f.ext) IN ({marks})',
                    (run_id, *sorted(aktif)))
            # Aktif tur yoksa secim bos kalir: bu turda isleme alinmaz.
            seen = {r[0] for r in con.execute('SELECT f.path FROM files f JOIN scan_manifest m ON m.file_id=f.file_id WHERE m.run_id=?', (run_id,))}
            con.commit()
        if require_vectors:
            # Taze denetim prepared içindeki eski nedeni ezer; sıcak oturumda ucuzdur.
            hazirlik = embedding_hazirlik(stop)
            stats.update(embedding_ready=hazirlik['hazir'], reason_code=hazirlik['kod'],
                         reason_stage='model-hazirlik', reason_help=hazirlik['yardim'])
        last_report = 0.0
        last_checkpoint = 0.0

        def checkpoint(stage, *, force=False):
            nonlocal last_checkpoint
            now = time.monotonic()
            if not force and now - last_checkpoint < 5:
                return
            # Neden kodu yokken error_code'a dokunulmaz: örn. HASH_ERROR korunur.
            if hata_sutunu and stats.get("reason_code") is not None:
                con.execute(
                    "UPDATE scan_runs SET updated_at=?, stage=?, found=?, done=?, pending=?, "
                    "failed=?, ocr_done=?, ocr_failed=?, error_code=? WHERE run_id=?",
                    (int(time.time()), stage, stats["found"], stats["done"],
                     con.execute("SELECT count(*) FROM jobs WHERE status IN ('pending','running') "
                                 "AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0],
                     stats["failed"], stats["ocr_done"],
                     stats["ocr_failed"], stats.get("reason_code"), run_id),
                )
            else:
                con.execute(
                    "UPDATE scan_runs SET updated_at=?, stage=?, found=?, done=?, pending=?, "
                    "failed=?, ocr_done=?, ocr_failed=? WHERE run_id=?",
                    (int(time.time()), stage, stats["found"], stats["done"],
                     con.execute("SELECT count(*) FROM jobs WHERE status IN ('pending','running') "
                                 "AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0],
                     stats["failed"], stats["ocr_done"],
                     stats["ocr_failed"], run_id),
                )
            con.commit()
            last_checkpoint = now

        def report(stage, path="", result="", force=False):
            nonlocal last_report
            now = time.monotonic()
            checkpoint(stage)
            if documents is not None:
                stats.update(documents_total=documents.total, documents_done=documents.done)
            if progress and (force or now - last_report >= 0.2):
                pending = con.execute("SELECT count(*) FROM jobs WHERE status IN ('pending','running')"
                                      " AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0]
                emit_progress(progress, dict(stats, stage=stage, path=path, item_result=result, pending=pending))
                last_report = now

        def quota_full():
            return limit is not None and (stats["done"] + stats["ocr_done"]) >= limit

        def phase(key, *kinds):
            nonlocal phase_kinds, phase_marks, phase_seen
            phase_kinds, phase_seen = kinds, set()
            phase_marks = ",".join("?" for _ in kinds)
            stats.update(phase_key=key, phase_done=0, phase_total=con.execute(
                f"SELECT count(DISTINCT file_id) FROM jobs WHERE kind IN ({phase_marks}) "
                "AND status IN ('pending','running') AND file_id IN (SELECT file_id FROM scan_selected)",
                kinds,
            ).fetchone()[0])

        phase_kinds, phase_marks, phase_seen = (), "", set()

        def phase_finished(file_id):
            continuing = con.execute(f"SELECT 1 FROM jobs WHERE file_id=? AND kind IN ({phase_marks}) AND "
                "(status='running' OR (status='pending' AND not_before<=?)) LIMIT 1",
                (file_id, *phase_kinds, q.now())).fetchone()
            if not continuing: phase_seen.add(file_id)
            stats['phase_done'] = len(phase_seen)

        def process_batch(cap=None):
            count = 0
            while (cap is None or count < cap) and not quota_full():
                if stop and stop():
                    stats["result"] = "cancelled"
                    return
                job = q.claim(con, scoped=True)
                if not job:
                    return
                row = con.execute("SELECT path FROM files WHERE file_id=?", (job["file_id"],)).fetchone()
                if row is None:
                    q.fail(con, job["job_id"], "FILE_REMOVED")
                    phase_finished(job['file_id'])
                    continue
                path = row[0]
                report(t("İçerik okunuyor"), path, force=True)
                try:
                    r = _process_job(con, job, rules, os.path.dirname(vault_path), os.path.abspath(root), stop, guarded)
                except InterruptedError:
                    con.execute("UPDATE jobs SET status='pending',lease_until=0 WHERE job_id=?", (job["job_id"],))
                    con.commit()
                    stats["result"] = "cancelled"
                    return
                except TimeoutError:
                    r = q.fail(con, job["job_id"], "PROCESS_TIMEOUT")
                except Exception:
                    r = q.fail(con, job["job_id"], "CORRUPT_DOCUMENT")
                for key, outcome in (("done", "done"), ("changed", "changed"), ("unstable", "unstable")):
                    stats[key] += int(r == outcome)
                stats["failed"] += int(r in ("retry", "dead"))
                count += 1
                phase_finished(job['file_id'])
                if documents is not None: documents.refresh(job['file_id'])
                if r in ("retry", "dead"):
                    error = con.execute("SELECT error_code FROM jobs WHERE job_id=?", (job["job_id"],)).fetchone()
                    code = error[0] if error else ""
                    message = {"PROCESS_TIMEOUT": t("Dosya işlemi zaman aşımına uğradı"), "CORRUPT_DOCUMENT": t("Dosya okunamadı")}.get(code, t("Dosya işlenemedi"))
                    report(message, path, r, force=True)
                else:
                    report(t("İçerik işleniyor"), path, r)

        if not prepared:
            # --- kesif (lazy, dizin bazinda kapsam) ---
            stack = [os.path.abspath(root)]
            while stack:
                if stop and stop():
                    all_complete = False
                    break
                cur = stack.pop()
                report(t("Klasörler keşfediliyor"), cur)
                dir_ok = True
                try:
                    with os.scandir(cur) as it:
                        entries = list(it)
                except OSError:
                    entries = []
                    dir_ok = False
                    stats["failed"] += 1
                    con.execute('INSERT OR REPLACE INTO scan_errors VALUES (?,?,?)',(run_id,cur,'ACCESS_DENIED'))
                    report(t("Klasöre erişilemiyor"), cur, t("erişim hatası"), force=True)
                con.execute("INSERT OR IGNORE INTO scan_scopes(run_id, dir, complete) VALUES (?,?,?)",
                            (run_id, cur, 0))
                for e in entries:
                    if stop and stop():
                        dir_ok = False
                        break
                    try:
                        if exc.is_excluded(e.path, rules):
                            stats["skipped"] += 1
                            continue
                        if scan_mod._tasma_mi(e):
                            continue  # Windows junction/reparse point izlenmez.
                        if e.is_dir(follow_symlinks=False):
                            if e.name in scan_mod.SKIP_DIRS or e.name.startswith("~$"):
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            if e.name.startswith("~$"):
                                continue
                            st = e.stat(follow_symlinks=False)
                            ext = os.path.splitext(e.name)[1].lower()
                            if ext not in aktif:
                                continue
                            entry = scan_mod.Entry(e.path, e.name, ext, st.st_size, st.st_mtime_ns)
                            if exc.is_excluded(entry.path, rules):
                                continue
                            seen.add(entry.path)
                            if note_discovered(con, entry, commit=False) == "skipped":
                                stats["skipped"] += 1
                            fid = con.execute('SELECT file_id FROM files WHERE path=?', (entry.path,)).fetchone()[0]
                            con.execute('INSERT OR IGNORE INTO scan_manifest VALUES (?,?,?,?)', (run_id,fid,entry.size,entry.mtime_ns))
                            stats["found"] += 1
                            if stats["found"] % 32 == 0:
                                con.commit()
                            report(t("Klasörler keşfediliyor"), cur)
                    except OSError:
                        dir_ok = False
                        stats['failed']+=1
                        con.execute('INSERT OR REPLACE INTO scan_errors VALUES (?,?,?)',(run_id,e.path,'ACCESS_DENIED'))
                        continue
                if dir_ok:
                    con.execute("UPDATE scan_scopes SET complete=1 WHERE run_id=? AND dir=?", (run_id, cur))
                else:
                    all_complete = False
                con.commit()
            scan_summary.capture_inventory(con, run_id, absroot, aktif, rules, all_complete)
            con.commit()
        stats.update(run_id=run_id, scope_complete=all_complete, inventory_complete=all_complete, documents_total=stats['found'])
        if inventory_only:
            stats['result'] = 'cancelled' if stop and stop() else 'partial'
            if stats['result'] == 'cancelled':
                if hata_sutunu and stats.get('reason_code') is not None:
                    con.execute("UPDATE scan_runs SET finished_at=?,result='cancelled',error_code=? WHERE run_id=?",
                                (int(time.time()), stats.get('reason_code'), run_id))
                else:
                    con.execute("UPDATE scan_runs SET finished_at=?,result='cancelled' WHERE run_id=?", (int(time.time()),run_id))
                con.commit()
            report('Dosya listesi hazır', root, force=True)
            return stats
        stats['inventory_ready'] = True
        from .scan_progress import DocumentProgress
        documents = DocumentProgress(con,run_id,require_vectors)
        phase('content','extract')
        report('Belge işleme başlıyor', root, force=True)
        # --- kuyruk isleme ---
        process_batch()
        # --- agir OCR fazi (cikarma bitince; kaynagi paralel okumaz, UI/aramayi bekletmez) ---
        # guarded modda tek isci oturumu: RapidOCR motoru turda bir kez yuklenir.
        ocr_session = None

        def _taze_ocr_oturumu():
            from .workers import OcrSession
            try:
                return OcrSession()
            except Exception:
                return None

        ocr_kinds = ("ocr", ocr_review.RETRY_KIND)
        phase("ocr", *ocr_kinds)
        try:
            while True:
                if stop and stop():
                    stats["result"] = "cancelled"
                    break
                if quota_full():
                    break
                job = q.claim(con, ocr_kinds, scoped=True)
                if not job:
                    break
                row = con.execute("SELECT path FROM files WHERE file_id=?", (job["file_id"],)).fetchone()
                if row is None:
                    q.fail(con, job["job_id"], "FILE_REMOVED")
                    phase_finished(job['file_id'])
                    continue
                if guarded and ocr_session is None:
                    ocr_session = _taze_ocr_oturumu()
                path = row[0]
                report("OCR ile metin okunuyor", path, force=True)
                def page_progress(page, finished, path=path):
                    if progress:
                        emit_progress(progress, ocr_page=page, ocr_page_finished=finished,
                                      path=path, timestamp=time.time())
                try:
                    r = _process_ocr_job(con, job, os.path.dirname(vault_path), stop, guarded,
                                         ocr_session if guarded else None, progress=page_progress)
                except InterruptedError:
                    con.execute("UPDATE jobs SET status='pending',lease_until=0 WHERE job_id=?", (job["job_id"],))
                    con.commit()
                    stats["result"] = "cancelled"
                    break
                except TimeoutError:
                    r = q.fail(con, job["job_id"], "PROCESS_TIMEOUT")
                    if ocr_session is not None:
                        ocr_session.kill()
                        ocr_session = None  # surec bekci tarafinda olduruldu; sonraki is taze alir
                except Exception:
                    r = q.fail(con, job["job_id"], "CORRUPT_DOCUMENT")
                    if guarded and ocr_session is not None:
                        ocr_session.kill()
                        ocr_session = _taze_ocr_oturumu()  # suruolen olmus olabilir; yenile
                stats["ocr_done"] += 1 if r == "done" else 0
                stats["ocr_deferred"] += 1 if r == "deferred" else 0
                if r in ("retry", "dead", "partial"):
                    stats["ocr_failed"] += 1
                phase_finished(job['file_id'])
                documents.refresh(job['file_id'])
                report(t("OCR işleniyor"), path, r)
        finally:
            if ocr_session is not None:
                ocr_session.kill()
                ocr_session = None
        # require_vectors=False yalnızca çıkarma tanılamasıdır; GUI her zaman True kullanır.
        vektor_aktif = hazirlik['hazir'] if require_vectors else gom_mod.model_var_mi()
        if vektor_aktif:
            from .embed import MODEL_VER, DIM
            rows = con.execute("SELECT f.file_id,f.size,f.mtime_ns FROM files f "
                "JOIN scan_selected sel ON sel.file_id=f.file_id WHERE EXISTS("
                "SELECT 1 FROM segments s LEFT JOIN embeddings e ON e.seg_id=s.seg_id "
                "AND e.model_ver=? AND e.dim=? WHERE s.file_id=f.file_id AND s.kind NOT IN ('name_only','context') "
                "AND e.seg_id IS NULL)", (MODEL_VER,DIM)).fetchall()
            for fid, size, modified in rows:
                q.enqueue(con, fid, q.signature_of(size,modified), kind='embed')
            con.commit()
        phase('embedding','embed')
        # Shared native process isolates driver failures without duplicate model loads.
        if vektor_aktif:
            from . import embed as embedding
            from . import embed_tune as tune_mod
            kod = None
            try:
                ot = embedding.isit_oturumu(cancel=stop)
            except TimeoutError:
                ot = None
                kod = 'ENGINE_TIMEOUT'
            if ot is None:
                kod = kod or embedding.status_code() or 'ENGINE_START_ERROR'
                stats.update(embedding_ready=False, reason_code=stats.get('reason_code') or kod,
                             reason_stage='embedding', reason_help=_sebep_yardim(kod))
                report(_sebep_kisa(kod), root, kod, force=True)
            karar = tune_mod.TopluKarar()
            toplu_bildirim = None

            def _toparla(kod_adayi=None):
                """Yanitsiz/olu motoru kapatip yeniden kur; olmazsa False.

                Kuyruk korunur (isler pending kalir), durum gorunur kilinir,
                arayuz yanit vermeye devam eder. Deneme karari tarama
                oturumunda korunur (basarisiz deneme yeniden acilmaz).
                """
                nonlocal ot, kod
                try:
                    embedding.close()
                except Exception:
                    pass
                try:
                    ot = embedding.isit_oturumu(cancel=stop)
                except TimeoutError:
                    ot = None
                    kod = 'ENGINE_TIMEOUT'
                except InterruptedError:
                    stats['result'] = 'cancelled'
                    return None
                except Exception:
                    ot = None
                if ot is None:
                    kod = kod_adayi or kod or embedding.status_code() or 'ENGINE_START_ERROR'
                    stats.update(embedding_ready=False,
                                 reason_code=stats.get('reason_code') or kod,
                                 reason_stage='embedding',
                                 reason_help=_sebep_yardim(kod))
                    report(_sebep_kisa(kod), root, kod, force=True)
                    return False
                return True

            while ot is not None:
                if stop and stop():
                    stats['result'] = 'cancelled'
                    break
                if not getattr(ot, "alive", lambda: True)():
                    # Mevcut toparlanma yolu: kapat + ayni kurulumu yeniden dene.
                    onceki = _toparla()
                    if onceki is None:
                        break
                    if not onceki:
                        break
                bekleyen = con.execute(
                    "SELECT count(*) FROM jobs WHERE kind='embed' AND status IN ('pending','running')"
                    " AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0]
                _tune_backend = getattr(ot, 'backend', 'cpu') or 'cpu'
                _tune_bilgi = tune_mod.gpu_bilgi(ot)
                _engel = tune_mod.probe_engeli(_tune_backend, _tune_bilgi, bekleyen)
                if _engel in ("RAM_YETERSIZ", "VRAM_YETERSIZ", "VRAM_BILINMIYOR"):
                    # Kaynak baskisi ya da bilinmeyen pay: normale don, kilitle.
                    karar.gozlem(karar.aktif_toplu(), 0, 0.0, kaynak_baskisi=True)
                    toplu = tune_mod.NORMAL_TOPLU
                    if _engel in ("VRAM_YETERSIZ", "VRAM_BILINMIYOR") \
                            and toplu_bildirim != _engel:
                        # GPU eslemesi/bellek guvenilir degil: o oturumda
                        # normal ayar; neden tanilama yolunda gorunur.
                        toplu_bildirim = _engel
                        stats.update(toplu_deneme="kapali", toplu_neden=_engel,
                                     toplu_aygit=_tune_bilgi.get("gpu_aygit"))
                        report("Otomatik paket ayarı", _engel, "normal")
                elif _engel is not None:
                    toplu = tune_mod.NORMAL_TOPLU
                elif not karar.baz_hazir():
                    # Once karsilastirilabilir baz birikir; gurultuyle yukselme yok.
                    toplu = tune_mod.NORMAL_TOPLU
                elif karar.aktif_toplu() != tune_mod.NORMAL_TOPLU:
                    toplu = karar.aktif_toplu()
                else:
                    # Kademeli deneme: baz hazirsa siradaki adayi dene.
                    toplu = tune_mod.ADAY_TOPLULAR[0]
                job = q.claim(con, ('embed',), scoped=True)
                if not job: break
                fid = job['file_id']
                report('Vektör dizini hazırlanıyor', str(fid), force=True)
                prob = toplu > tune_mod.NORMAL_TOPLU
                zaman_asimi = (tune_mod.PROBE_ZAMAN_ASIMI if prob
                               else tune_mod.NORMAL_ZAMAN_ASIMI)

                def _kodla(metinler, _t=toplu, _z=zaman_asimi):
                    return ot.encode(metinler, gorev='belge', toplu=_t,
                                     cancel=stop, zaman_asimi=_z)

                def _normal_kodla(metinler):
                    return ot.encode(metinler, gorev='belge',
                                     toplu=tune_mod.NORMAL_TOPLU, cancel=stop,
                                     zaman_asimi=tune_mod.NORMAL_ZAMAN_ASIMI)

                baslangic = tune_mod.simdi()
                ayrinti: dict = {}
                try:
                    outcome = gom_mod.process_embed_job(
                        con, job, kodla=_kodla, cancel=stop,
                        deneme=prob, ayrinti=ayrinti)
                except InterruptedError:
                    con.execute("UPDATE jobs SET status='pending',lease_until=0 WHERE job_id=?", (job['job_id'],))
                    con.commit()
                    stats['result'] = 'cancelled'
                    break
                except TimeoutError as error:
                    # kodla disi zaman asimi (beklenmez): mevcut politika.
                    outcome = q.fail(con, job['job_id'], type(error).__name__)
                    karar.gozlem(toplu, 0, max(0.0, tune_mod.simdi() - baslangic), hata=True)
                    kurt = _toparla('ENGINE_TIMEOUT')
                    if kurt is None or not kurt:
                        break
                    continue
                except Exception as error:
                    outcome = q.fail(con, job['job_id'], type(error).__name__)
                    karar.gozlem(toplu, 0, max(0.0, tune_mod.simdi() - baslangic), hata=True)
                    phase_finished(fid)
                    documents.refresh(fid)
                    if outcome in ('retry', 'dead'): stats['failed'] += 1
                    report('Vektör işleniyor', str(fid), outcome)
                    # Motor olduyse sonraki is oncesi toparlanma dongu basinda denenir.
                    continue
                if outcome == 'deneme_hatasi':
                    # Deneme kapandi (bu tarama oturumunda yeniden denenmez);
                    # ayni is normal ayarla yeniden islenir, hakki durur.
                    karar.gozlem(toplu, 0, max(0.0, tune_mod.simdi() - baslangic), hata=True)
                    baslangic = tune_mod.simdi()
                    ayrinti = {}
                    try:
                        outcome = gom_mod.process_embed_job(
                            con, job, kodla=_normal_kodla, cancel=stop,
                            ayrinti=ayrinti)
                    except InterruptedError:
                        con.execute("UPDATE jobs SET status='pending',lease_until=0 WHERE job_id=?", (job['job_id'],))
                        con.commit()
                        stats['result'] = 'cancelled'
                        break
                    except Exception as error:
                        outcome = q.fail(con, job['job_id'], type(error).__name__)
                        ayrinti = {"parca": 0, "hata": type(error).__name__}
                    toplu = tune_mod.NORMAL_TOPLU
                sure = max(1e-9, tune_mod.simdi() - baslangic)
                if outcome == 'done':
                    # Gercek yazim sayisi (indekse basariyla yazilan parca).
                    parca = ayrinti.get("parca", 0) or 0
                    karar.gozlem(toplu, parca, sure)
                    stats['embed_done'] += 1
                elif outcome in ('retry', 'dead'):
                    karar.gozlem(toplu, 0, sure, hata=True)
                    stats['failed'] += 1
                    if ayrinti.get("hata") == 'TimeoutError':
                        # Motor sureci acik ama yanitsiz olabilir: guvenli
                        # toparlanma (kapat + yeniden kur). Basarisizsa
                        # kuyruk korunur, durum gorunur, arayuz surer.
                        kurt = _toparla('ENGINE_TIMEOUT')
                        if kurt is None or not kurt:
                            phase_finished(fid)
                            documents.refresh(fid)
                            report('Vektör işleniyor', str(fid), outcome)
                            break
                phase_finished(fid)
                documents.refresh(fid)
                report('Vektör işleniyor', str(fid), outcome)
        elif require_vectors and hazirlik['kod']:
            report(hazirlik['kisa'], root, hazirlik['kod'], force=True)
        stats.update(phase_key='finalize', phase_done=0, phase_total=0)
        # --- kopya hash (arka plan; sinirli; kaynagi bir kez daha okur) ---
        kapanis_hatasi = None
        try:
            from . import dup as dup_mod
            if not (stop and stop()):
                report(t("Kopyalar doğrulanıyor"), root, force=True)
                stats["hashed"] = dup_mod.verify_pending(con, scoped=True, stop=stop).get("verified", 0)
        except Exception as error:
            stats["failed"] += 1
            kapanis_hatasi = 'HASH_ERROR'
            con.execute("UPDATE scan_runs SET error_code='HASH_ERROR' WHERE run_id=?", (run_id,))
            con.commit()
            report(t("Kopya doğrulaması tamamlanamadı"), root, type(error).__name__, force=True)
        # --- kayip dosya: yalniz tam kapsamda ---
        # Kapali turdeki onceki belgeler korunur: ne silinir, ne kayip sayilir.
        cancelled = bool(stop and stop())
        if cancelled:
            stats["result"] = "cancelled"
        if all_complete and not cancelled:
            seen_norm = {os.path.normcase(os.path.abspath(s)) for s in seen}
            root_norm = os.path.normcase(os.path.abspath(root))
            rows = con.execute("SELECT file_id, path, ext FROM files").fetchall()
            for fid, p, fext in rows:
                if (fext or "").lower() not in aktif:
                    continue
                # Scanning one root can never delete another root's index.
                p_norm = os.path.normcase(os.path.abspath(p))
                try:
                    if os.path.commonpath([p_norm, root_norm]) != root_norm:
                        continue
                except ValueError:
                    continue
                if p_norm not in seen_norm and not exc.is_excluded(p, rules):
                    # Preserve searchable historical content when the source vanishes.
                    con.execute("UPDATE files SET index_status='missing' WHERE file_id=?", (fid,))
                    stats["missing"] += 1
            con.commit()
            pending = con.execute("SELECT count(*) FROM jobs WHERE status IN ('pending','running') "
                                  "AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0]
            incomplete=con.execute("SELECT count(*) FROM files WHERE file_id IN (SELECT file_id FROM scan_selected) AND index_status NOT IN ('ok','excluded')").fetchone()[0]
            incomplete = max(incomplete, documents.total-documents.done)
            stats['incomplete']=incomplete
            stats["complete"] = not pending and not stats["failed"] and not stats["ocr_failed"] and not incomplete
            stats["result"] = "complete" if stats["complete"] else "partial"
        stats["pending"] = con.execute("SELECT count(*) FROM jobs WHERE status IN ('pending','running') "
                                       "AND file_id IN (SELECT file_id FROM scan_selected)").fetchone()[0]
        checkpoint("Bitti", force=True)
        report(t("Tarama tamamlandı") if stats["complete"] else t("Tarama durdu"), root, force=True)
        kapanis_kodu = stats.get("reason_code") or kapanis_hatasi
        if hata_sutunu and kapanis_kodu is not None:
            con.execute("UPDATE scan_runs SET finished_at=?, result=?, error_code=? WHERE run_id=?",
                        (int(time.time()), stats["result"], kapanis_kodu, run_id))
        else:
            con.execute("UPDATE scan_runs SET finished_at=?, result=? WHERE run_id=?",
                        (int(time.time()), stats["result"], run_id))
        scan_summary.finalize(con, run_id, stats["result"])
        con.commit()
    return stats
