"""Etap 3 feature tests: similar documents, snippet card, duplicates dialog, drag-drop, archive health."""
import pathlib
import time
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem
from PySide6.QtWidgets import QApplication, QListWidget

from deepfind import archive_ui, embed, rank, schema, vault
from deepfind.app import AnaPencere
from deepfind.migrate import ensure_v5, ensure_v7, ensure_v8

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
    con.commit()
    con.close()
    return str(path)


def test_similar_documents_ranks_semantic_neighbors(tmp_path):
    db = _make_vault(tmp_path / "k.db")
    con = vault.open_vault(db)
    try:
        docs = [
            (str(tmp_path / "a.pdf"), "a.pdf", ".pdf", "ok", [1.0, 0.0, 0.0, 0.0], "Kaynak metin"),
            (str(tmp_path / "b.pdf"), "b.pdf", ".pdf", "ok", [0.95, 0.3, 0.0, 0.0], "Benzer sozlesme"),
            (str(tmp_path / "c.pdf"), "c.pdf", ".pdf", "ok", [0.0, 0.0, 1.0, 0.0], "Farkli konu"),
        ]
        fids = []
        for path, name, ext, status, vec, text in docs:
            cur = con.execute(
                "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
                "VALUES (?, ?, ?, 100, 1, 'ok', ?)",
                (path, name, ext, status),
            )
            fid = cur.lastrowid
            fids.append(fid)
            scur = con.execute(
                "INSERT INTO segments(file_id, kind, page, label, raw_text) VALUES (?, 'body', 1, 'Sayfa 1', ?)",
                (fid, text),
            )
            arr = np.asarray(vec, dtype=np.float32)
            con.execute(
                "INSERT INTO embeddings(seg_id, model_ver, dim, vec) VALUES (?, ?, ?, ?)",
                (scur.lastrowid, embed.MODEL_VER, len(arr), arr.tobytes()),
            )
        con.commit()

        res = rank.similar_documents(con, fids[0])
        assert [r["file_id"] for r in res] == [fids[1], fids[2]]
        assert res[0]["score"] > res[1]["score"]
        assert all(r["file_id"] != fids[0] for r in res)
    finally:
        con.close()


def test_snippet_card_and_similar_button_state(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        pen.show()
        assert not pen.secim_pasaj_kart.isVisible()
        assert not pen.secim_benzer.isEnabled()

        row = {
            "file_id": 7,
            "name": "kira.pdf",
            "path": str(tmp_path / "kira.pdf"),
            "ext": ".pdf",
            "snippet": "<b>Madde 7.2</b>: 2026 yılı   kira artış oranı.",
        }
        pen.sonuclar = [row]
        it = QStandardItem("kira.pdf")
        it.setData(row, Qt.UserRole + 1)
        pen.sonuc_model.appendRow(it)
        pen.sonuc_liste.setCurrentIndex(pen.sonuc_model.index(0, 0))
        pen._secim_guncelle()

        assert pen.secim_pasaj_kart.isVisible()
        assert "<b>" not in pen.secim_pasaj.text()
        assert "Madde 7.2: 2026 yılı kira artış oranı." == pen.secim_pasaj.text()
        assert pen.secim_benzer.isEnabled()
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_duplicates_dialog_lists_verified_groups(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        sha = "a" * 64
        for idx, name in enumerate(("kopya1.pdf", "kopya2.pdf"), 1):
            p = str(tmp_path / name)
            cur = pen.con.execute(
                "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
                "VALUES (?, ?, '.pdf', 50, ?, 'ok', 'ok')",
                (p, name, idx),
            )
            fid = cur.lastrowid
            sig = f"50:{idx}"
            pen.con.execute(
                "INSERT INTO file_revisions(file_id, signature, extractor, created_at, active) "
                "VALUES (?, ?, 'test', ?, 1)",
                (fid, sig, int(time.time())),
            )
            pen.con.execute(
                "INSERT INTO file_hashes(file_id, signature, sha256, hash_status, verified_at) "
                "VALUES (?, ?, ?, 'verified', ?)",
                (fid, sig, sha, int(time.time())),
            )
        pen.con.commit()

        with patch.object(archive_ui, "job", lambda _w, _k, fn, cb, **_kw: cb(fn(pen.con))):
            dlg = archive_ui.show_duplicates(pen)
            lst = dlg.findChild(QListWidget)
            assert lst is not None
            assert lst.count() == 2
            dlg.close()
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_drag_drop_adds_folders_and_deduplicates(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    d1 = tmp_path / "arsiv1"
    d2 = tmp_path / "arsiv2"
    f1 = tmp_path / "dosya.txt"
    d1.mkdir()
    d2.mkdir()
    f1.write_text("x", encoding="utf-8")
    pen = AnaPencere(db, None)
    try:
        added = pen._kok_klasorler_ekle([str(d1), str(d2), str(d1), str(f1)])
        assert added == 2
        assert len(pen._kokler()) == 2
        assert pen._kok_klasorler_ekle([str(d1)]) == 0
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_scan_health_strip_updates_and_filters_archive(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        for idx, state in enumerate(("ok", "ok", "missing", "pending"), 1):
            pen.con.execute(
                "INSERT INTO files(path, name, ext, size, mtime_ns, source_status, index_status) "
                "VALUES (?, ?, '.pdf', 10, ?, 'ok', ?)",
                (str(tmp_path / f"f{idx}.pdf"), f"f{idx}.pdf", idx, state),
            )
        pen.con.commit()
        pen._saglik_tazele()
        assert pen._saglik_btnleri["ok"][0].text().endswith(": 2")
        assert pen._saglik_btnleri["missing"][0].text().endswith(": 1")
        assert pen._saglik_btnleri["pending"][0].text().endswith(": 1")

        pen._taranmis_filtre_ac("missing")
        assert pen.yigin.currentIndex() == 4
        assert pen.file_status.currentData() == "missing"
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()
