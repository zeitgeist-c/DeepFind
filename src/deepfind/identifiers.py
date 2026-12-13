"""Local exact lookup for supported document identifiers and their evidence."""
from __future__ import annotations

import os
import re
from bisect import bisect_right
from html import escape

from .theme import t


_VALUE = re.compile(r"[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*")
_DIGIT = re.compile(r"[0-9]")
_INVOICE_VALUE = re.compile(r"[A-Za-z]{3}(?:19|20)[0-9]{11}")
_DATE = re.compile(r"(?:(?:19|20)[0-9]{2}[./_-][0-9]{1,2}[./_-][0-9]{1,2}"
                   r"|[0-9]{1,2}[./_-][0-9]{1,2}[./_-](?:19|20)[0-9]{2})")
_TYPES = (
    ("invoice", r"fatura|invoice"),
    ("contract", r"sözleşme|sozlesme|contract"),
    ("case", r"dosya|case|docket"),
)
_LABEL = r"(?:seri[ \t]+)?(?:numarası|numarasi|number|numara|kodu|code|no\.?|id)"
_LABELED = tuple(
    (
        kind,
        re.compile(
            rf"(?<!\w)(?:{label})[ \t]+{_LABEL}"
            r"(?:[ \t]*[:#=|][ \t]*\n?[ \t]*|[ \t]+)(?P<value>[A-Za-z0-9][A-Za-z0-9._/-]*)",
            re.IGNORECASE,
        ),
        re.compile(
            rf"(?:^|[ _-])(?:{label})(?:[ _-]+(?P<marker>{_LABEL}))?[ _-]+"
            r"(?P<value>[A-Za-z0-9][A-Za-z0-9._/-]*)",
            re.IGNORECASE,
        ),
    )
    for kind, label in _TYPES
)
_INDEXED_FILES = """COALESCE(f.index_status,'pending') NOT IN ('excluded','pending','missing')
                 AND COALESCE(f.source_status,'ok')='ok'"""


def ensure_schema(con) -> None:
    """Add a derived exact-identifier index without committing the caller's work."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS document_identifiers (
            file_id INTEGER NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
            rev_id INTEGER REFERENCES file_revisions(rev_id) ON DELETE CASCADE,
            seg_id INTEGER REFERENCES segments(seg_id) ON DELETE CASCADE,
            value TEXT NOT NULL,
            raw_value TEXT NOT NULL,
            kind TEXT NOT NULL,
            source TEXT NOT NULL,
            page INTEGER,
            label TEXT NOT NULL,
            snippet TEXT NOT NULL
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS document_identifiers_value ON document_identifiers(value,file_id)")
    con.execute("CREATE INDEX IF NOT EXISTS document_identifiers_file ON document_identifiers(file_id)")
    con.execute("CREATE INDEX IF NOT EXISTS document_identifiers_segment ON document_identifiers(seg_id)")
    con.execute("""
        CREATE TABLE IF NOT EXISTS document_identifier_indexed (
            file_id INTEGER PRIMARY KEY REFERENCES files(file_id) ON DELETE CASCADE
        )
    """)
    con.execute("""
        CREATE TRIGGER IF NOT EXISTS document_identifiers_exclude
        AFTER UPDATE OF index_status ON files WHEN NEW.index_status='excluded' BEGIN
            DELETE FROM document_identifiers WHERE file_id=NEW.file_id;
            DELETE FROM document_identifier_indexed WHERE file_id=NEW.file_id;
        END
    """)


def normalize(value: str) -> str | None:
    """Fold ASCII letters only. Digits and individual separators remain significant."""
    value = value.strip()
    if len(value) <= 64 and _VALUE.fullmatch(value) and _DIGIT.search(value):
        return value.upper()
    return None


def _matches(raw: str, filename: bool):
    for kind, text_pattern, file_pattern in _LABELED:
        pattern = file_pattern if filename else text_pattern
        for match in pattern.finditer(raw):
            code = match.group("value") if filename else match.group("value").rstrip(".")
            if filename and not match.group("marker") and (
                _DATE.fullmatch(code) or re.fullmatch(r"(?:19|20)[0-9]{2}", code)
            ):
                continue
            value = normalize(code)
            start = match.start("value")
            end = start + len(code)
            if value and (end == len(raw) or not (raw[end].isalnum() or raw[end] == "_")):
                yield kind, value, start, end

    # A standalone filename with the supported structured invoice number.
    if filename and _INVOICE_VALUE.fullmatch(raw):
        yield "invoice", raw.upper(), 0, len(raw)


def _groups(rows):
    """Join adjacent stored pieces only within the same document location."""
    parts = []
    group = None
    previous = None
    for seg_id, kind, page, label, raw, start, end in rows:
        location = kind, page, label
        if previous != (location, start) or start == 0 or end <= start:
            if parts:
                yield group, parts
            group, parts = location, []
        parts.append((seg_id, raw))
        previous = (location, end) if end > start else None
    if parts:
        yield group, parts


def _snippet(raw: str, start: int, end: int) -> str:
    lower = max(0, start - 55)
    upper = min(len(raw), end + 85)
    return "".join((
        "… " if lower else "",
        escape(raw[lower:start]),
        "<b>", escape(raw[start:end]), "</b>",
        escape(raw[end:upper]),
        " …" if upper < len(raw) else "",
    ))


def refresh(con, file_id: int) -> None:
    """Replace derived evidence for one document inside the caller's transaction."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='document_identifiers'").fetchone():
        return
    con.execute("DELETE FROM document_identifiers WHERE file_id=?", (file_id,))
    con.execute("DELETE FROM document_identifier_indexed WHERE file_id=?", (file_id,))
    file = con.execute("""
        SELECT f.name, f.index_status, r.rev_id
        FROM files f LEFT JOIN file_revisions r ON r.file_id=f.file_id AND r.active=1
        WHERE f.file_id=? ORDER BY r.rev_id DESC LIMIT 1
    """, (file_id,)).fetchone()
    if file is None or file[1] == "excluded":
        return
    name, _status, revision = file
    rows = con.execute("""
        SELECT seg_id,kind,page,label,raw_text,start_offset,end_offset
        FROM segments WHERE file_id=? AND rev_id IS ? AND kind NOT IN ('name_only','context')
        ORDER BY seg_id
    """, (file_id, revision))

    def evidence():
        seen = set()
        for (kind, page, label), parts in _groups(rows):
            source = "ocr" if kind == "ocr_page" else "text"
            raw = "".join(text for _seg_id, text in parts)
            ends = []
            length = 0
            for _seg_id, text in parts:
                length += len(text)
                ends.append(length)
            for identifier_type, value, start, end in _matches(raw, False):
                key = value, identifier_type, source, page, label
                if key in seen:
                    continue
                seen.add(key)
                seg_id = parts[bisect_right(ends, start)][0]
                yield (file_id, revision, seg_id, value, raw[start:end], identifier_type,
                       source, page, label, _snippet(raw, start, end))
        stem = os.path.splitext(name)[0]
        for identifier_type, value, start, end in _matches(stem, True):
            yield (file_id, revision, None, value, stem[start:end], identifier_type,
                   "filename", None, "", _snippet(name, start, end))

    con.executemany("""
        INSERT INTO document_identifiers
        (file_id,rev_id,seg_id,value,raw_value,kind,source,page,label,snippet)
        VALUES (?,?,?,?,?,?,?,?,?,?)
    """, evidence())
    con.execute("INSERT INTO document_identifier_indexed(file_id) VALUES (?)", (file_id,))


def _remaining(con) -> int:
    return con.execute(f"""
        SELECT count(*) FROM files f WHERE {_INDEXED_FILES}
        AND NOT EXISTS (SELECT 1 FROM document_identifier_indexed i WHERE i.file_id=f.file_id)
    """).fetchone()[0]


def backfill(con, limit: int = 50, stop=None) -> dict:
    """Fill one bounded batch from stored text. Progress survives cancellation."""
    limit = min(200, max(1, int(limit)))
    processed = 0
    with con:
        con.execute("BEGIN IMMEDIATE")
        ids = con.execute(f"""
            SELECT f.file_id FROM files f WHERE {_INDEXED_FILES}
            AND NOT EXISTS (SELECT 1 FROM document_identifier_indexed i WHERE i.file_id=f.file_id)
            ORDER BY f.file_id LIMIT ?
        """, (limit,)).fetchall()
        for (file_id,) in ids:
            if stop and stop():
                break
            refresh(con, file_id)
            processed += 1
    return {"processed": processed, "remaining": _remaining(con)}


def search(con, identifier, year=None, ext=None, limit=50, folder=None,
           offset=0, tag=None) -> dict:
    """Look up the whole value and return one primary evidence location per file."""
    value = normalize(identifier or "")
    limit = min(200, max(1, int(limit)))
    offset = max(0, int(offset))
    out = dict(results=[], suggestions=[], class_counts={"identifier": 0},
               empty=not (identifier or "").strip(), has_more=False, offset=offset,
               semantic=False, backfill_remaining=_remaining(con))
    if value is None:
        return out
    conditions = ["i.value=?", _INDEXED_FILES, """
        ((i.rev_id IS NULL AND NOT EXISTS
            (SELECT 1 FROM file_revisions r WHERE r.file_id=f.file_id AND r.active=1))
        OR EXISTS (
            SELECT 1 FROM file_revisions r WHERE r.rev_id=i.rev_id AND r.active=1
            AND (f.size IS NULL OR f.mtime_ns IS NULL
                 OR r.signature=CAST(f.size AS TEXT)||':'||CAST(f.mtime_ns AS TEXT))))
    """]
    params = [value]
    if year:
        conditions.append("EXISTS (SELECT 1 FROM file_years y WHERE y.file_id=f.file_id AND y.year=?)")
        params.append(year)
    if ext:
        conditions.append("f.ext=?")
        params.append(ext)
    if folder:
        # Use a path-component boundary for full paths and named folder fragments.
        folder = folder.strip().replace("\\", "/").strip("/").casefold()
        if folder:
            con.create_function("identifier_path", 1, lambda path: path.replace("\\", "/").casefold(),
                                deterministic=True)
            conditions.append("instr('/'||identifier_path(f.path),?)>0")
            params.append(f"/{folder}/")
    if tag:
        conditions.append("EXISTS (SELECT 1 FROM file_tags t WHERE t.file_id=f.file_id AND t.tag=?)")
        params.append(tag.strip().lower())
    rows = con.execute("""
        WITH matches AS (
            SELECT f.file_id,f.path,f.name,f.ext,f.index_status,f.error_code,
                   i.seg_id,i.page,i.label,i.raw_value,i.kind,i.source,i.snippet,
                   row_number() OVER (PARTITION BY f.file_id ORDER BY
                       CASE i.source WHEN 'text' THEN 0 WHEN 'ocr' THEN 1 ELSE 2 END,
                       i.page IS NULL,i.page,i.seg_id,i.rowid) AS preferred
            FROM document_identifiers i JOIN files f ON f.file_id=i.file_id
            WHERE """ + " AND ".join(conditions) + """
        )
        SELECT file_id,path,name,ext,index_status,error_code,seg_id,page,label,
               raw_value,kind,source,snippet
        FROM matches WHERE preferred=1 ORDER BY name COLLATE NOCASE,path,file_id LIMIT ? OFFSET ?
    """, (*params, limit + 1, offset)).fetchall()
    displayed = rows[:limit]
    years_by_file = {}
    if displayed:
        marks = ",".join("?" for _ in displayed)
        for file_id, file_year in con.execute(
            f"SELECT file_id,year FROM file_years WHERE file_id IN ({marks}) ORDER BY year",
            tuple(row[0] for row in displayed),
        ):
            years_by_file.setdefault(file_id, []).append(file_year)
    for row in displayed:
        fid, path, name, fext, state, error, seg_id, page, label, raw, kind, source, snippet = row
        out["results"].append(dict(
            file_id=fid, path=path, name=name, ext=fext, label=label, page=page,
            seg_id=seg_id, snippet=snippet, score_class="identifier",
            identifier=raw, identifier_type=kind, identifier_source=source,
            why=[t("Belge numarası tam eşleşti")], years=years_by_file.get(fid, []),
            index_status=state, error_code=error, content_available=source != "filename",
        ))
    out.update(class_counts={"identifier": len(out["results"])}, has_more=len(rows) > limit)
    return out
