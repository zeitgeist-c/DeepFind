"""Etap 4 feature tests: range/multi filters, notes, preview highlight, quick search, menus, recycle bin, extension breakdown, 12-language parity."""
import ast
import pathlib
import time
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem
from PySide6.QtWidgets import QApplication

from deepfind import archive_ui, dup, rank, scan_summary, schema, theme, vault
from deepfind.app import AnaPencere
from deepfind.migrate import ensure_archive, ensure_v5, ensure_v7, ensure_v8
from deepfind.preview import Onizleme
from deepfind.quick_search import QuickSearchDialog

APP = None


def _app():
    global APP
    if APP is None:
        APP = QApplication.instance() or QApplication([])
    return APP


def _make_vault(path: pathlib.Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = vault.open_vault(str(path))
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    ensure_v8(con)
    ensure_archive(con)
    con.commit()
    con.close()
    return str(path)


def test_year_range_multi_ext_and_exclude_tag_filters(tmp_path):
    db = _make_vault(tmp_path / "k.db")
    con = vault.open_vault(db)
    try:
        rows = [
            ("a.pdf", ".pdf", "2024", ["vergi"]),
            ("b.docx", ".docx", "2025", ["vergi", "taslak"]),
            ("c.pdf", ".pdf", "2026", ["vergi"]),
            ("d.xlsx", ".xlsx", "2025", ["vergi"]),
            ("e.pdf", ".pdf", "2021", ["vergi"]),
        ]
        for idx, (name, ext, year, tags) in enumerate(rows, 1):
            cur = con.execute(
                "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
                "VALUES (?, ?, ?, 100, ?, 'ok', 'ok')",
                (str(tmp_path / name), name, ext, idx),
            )
            fid = cur.lastrowid
            con.execute(
                "INSERT INTO file_years(file_id, year, source) VALUES (?, ?, 'test')",
                (fid, year),
            )
            for tag in tags:
                con.execute("INSERT INTO file_tags(file_id, tag, auto) VALUES (?, ?, 0)", (fid, tag))
        con.commit()

        out = rank.browse_filtered(con, year="2024-2026", ext=".pdf,.docx", tag="vergi, -taslak")
        names = [r["name"] for r in out["results"]]
        assert names == ["a.pdf", "c.pdf"]
    finally:
        con.close()


def test_file_notes_crud_and_ui_sync(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        cur = pen.con.execute(
            "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
            "VALUES (?, 'sozlesme.pdf', '.pdf', 100, 1, 'ok', 'ok')",
            (str(tmp_path / "sozlesme.pdf"),),
        )
        fid = cur.lastrowid
        pen.con.commit()

        rank.set_note(pen.con, fid, "2026 zammı onaylandı")
        assert rank.get_note(pen.con, fid) == "2026 zammı onaylandı"

        row = {"file_id": fid, "name": "sozlesme.pdf", "path": str(tmp_path / "sozlesme.pdf"), "ext": ".pdf"}
        pen.sonuclar = [row]
        it = QStandardItem("sozlesme.pdf")
        it.setData(row, Qt.UserRole + 1)
        pen.sonuc_model.appendRow(it)
        pen.sonuc_liste.setCurrentIndex(pen.sonuc_model.index(0, 0))
        pen._secim_guncelle()
        assert pen.not_yaz.text() == "2026 zammı onaylandı"

        pen.not_yaz.setText("Ek protokol imzalandı")
        pen._not_kaydet()
        assert rank.get_note(pen.con, fid) == "Ek protokol imzalandı"

        rank.set_note(pen.con, fid, "")
        assert rank.get_note(pen.con, fid) == ""
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_preview_highlight_selects_matching_terms():
    _app()
    viewer = Onizleme()
    try:
        viewer.metin.setPlainText("Bu sözleşme 2026 yılı Ankara kira artış oranı hakkındadır.")
        viewer.vurgula_ayarla("Ankara kira")
        assert len(viewer.metin.extraSelections()) == 2
        viewer.vurgula_ayarla("")
        assert len(viewer.metin.extraSelections()) == 0
    finally:
        viewer.deleteLater()


def test_quick_search_dialog_finds_and_filters(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        pen.con.execute(
            "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
            "VALUES (?, 'Ankara-Kira.pdf', '.pdf', 100, 1, 'ok', 'ok')",
            (str(tmp_path / "Ankara-Kira.pdf"),),
        )
        pen.con.commit()
        dlg = QuickSearchDialog(pen)
        with patch.object(archive_ui, "job", lambda _w, _k, fn, cb, **_kw: cb(fn(pen.con))):
            dlg.input.setText("ankara")
            dlg._run_query()
            assert dlg.results.count() == 1
            assert "Ankara-Kira.pdf" in dlg.results.item(0).text()
        dlg.close()
        dlg.deleteLater()
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_context_menus_attached_to_result_and_archive_views(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        assert pen.sonuc_liste.contextMenuPolicy() == Qt.CustomContextMenu
        assert pen.sonuc_izgara.contextMenuPolicy() == Qt.CustomContextMenu
        assert pen.file_list.contextMenuPolicy() == Qt.CustomContextMenu
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_recycle_bin_helper_marks_file_missing_and_clears_hash(tmp_path):
    db = _make_vault(tmp_path / "k.db")
    con = vault.open_vault(db)
    try:
        f = tmp_path / "dup.pdf"
        f.write_bytes(b"abc")
        cur = con.execute(
            "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
            "VALUES (?, 'dup.pdf', '.pdf', 3, 1, 'ok', 'ok')",
            (str(f),),
        )
        fid = cur.lastrowid
        con.execute(
            "INSERT INTO file_hashes(file_id, signature, sha256, hash_status, verified_at) "
            "VALUES (?, '3:1', ?, 'verified', ?)",
            (fid, "a" * 64, int(time.time())),
        )
        con.commit()

        with patch.object(dup, "_send_to_recycle_bin", return_value=True):
            assert dup.move_to_recycle_bin(con, str(f)) is True

        status = con.execute("SELECT index_status, source_status FROM files WHERE file_id=?", (fid,)).fetchone()
        assert status == ("missing", "missing")
        hashes = con.execute("SELECT count(*) FROM file_hashes WHERE file_id=?", (fid,)).fetchone()[0]
        assert hashes == 0
    finally:
        con.close()


def test_extension_breakdown_formats_top_types(tmp_path):
    db = _make_vault(tmp_path / "k.db")
    con = vault.open_vault(db)
    try:
        for idx, (ext, sz) in enumerate([(".pdf", 2048), (".pdf", 4096), (".docx", 1024)], 1):
            con.execute(
                "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
                "VALUES (?, ?, ?, ?, ?, 'ok', 'ok')",
                (str(tmp_path / f"f{idx}{ext}"), f"f{idx}{ext}", ext, sz, idx),
            )
        con.commit()
        rows = scan_summary.extension_breakdown(con, limit=5)
        assert rows[0] == (".pdf", 2, 6144)
        assert rows[1] == (".docx", 1, 1024)
        text = scan_summary.format_extension_breakdown(rows)
        assert ".pdf: 2" in text and ".docx: 1" in text
    finally:
        con.close()


def test_all_languages_have_new_keys():
    src_dir = pathlib.Path(__file__).resolve().parents[1] / "src" / "deepfind"
    keys = set()
    for p in sorted(src_dir.glob("*.py")):
        if p.name.startswith("i18n_"):
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "t"
                and node.args
            ):
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
                    keys.add(arg.value)
    for code, _n, _q, _l in theme.LANGUAGES:
        if code == "tr":
            continue
        missing = sorted(k for k in keys if k not in theme.TABLES[code])
        assert not missing, f"{code} missing keys: {missing[:10]}"
