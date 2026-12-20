"""Regression tests for Etap 1 bug fixes, Etap 2 UI fixes, and Etap 3 portable mode."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import threading
import types
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtGui import QPainter, QPixmap, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QApplication, QListWidget, QStyleOptionViewItem

from deepfind import backup, cli, engine, identity, migration, paths, schema, vault, workers
from deepfind.migrate import ensure_v5, ensure_v7, ensure_v8

APP = None


def _app():
    global APP
    if APP is None:
        APP = QApplication.instance() or QApplication([])
    return APP


def _make_vault(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = vault.open_vault(str(path))
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    ensure_v8(con)
    con.commit()
    con.close()
    return str(path)


# ---------------------------------------------------------------------------
# Etap 1 — Bug fixes
# ---------------------------------------------------------------------------


def test_backup_restore_removes_stale_wal_shm(tmp_path):
    db_path = Path(_make_vault(tmp_path / "vault" / "deepfind.db"))
    backup_dir = tmp_path / "backups"
    con = vault.open_vault(str(db_path))
    try:
        backup_path = backup.create_backup(con, str(db_path), None, str(backup_dir), manual=True)
    finally:
        con.close()

    wal = Path(str(db_path) + "-wal")
    shm = Path(str(db_path) + "-shm")
    wal.write_bytes(b"stale-wal-bytes")
    shm.write_bytes(b"stale-shm-bytes")

    result = backup.restore_replace(
        str(db_path), None, backup_path, str(tmp_path / "staging")
    )
    assert result["kasa"] == str(db_path)
    assert not wal.exists()
    assert not shm.exists()


def test_ocr_session_eof_kills_and_raises_runtime_error():
    session = workers.OcrSession.__new__(workers.OcrSession)
    session.process = types.SimpleNamespace(is_alive=lambda: True)
    session._pickle = __import__("pickle")
    killed = []

    class DummyPipe:
        def send_bytes(self, _data):
            pass

        def close(self):
            pass

    session._req_w = DummyPipe()
    session._resp_r = DummyPipe()
    session.kill = lambda: killed.append(True)

    with patch.object(workers, "_receive", side_effect=EOFError("closed")):
        with pytest.raises(RuntimeError, match="exited unexpectedly"):
            session.call("ocr", ("a.pdf",))
    assert killed == [True]


def test_engine_oturum_propagates_interrupted_error(tmp_path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"dummy")
    fake_exe = tmp_path / "cpu" / "llama-server.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"MZ")

    with (
        patch.object(engine, "asset_root", return_value=tmp_path),
        patch.object(engine.Oturum, "_start", side_effect=InterruptedError("cancelled")),
    ):
        with pytest.raises(InterruptedError, match="cancelled"):
            engine.Oturum(model_yolu=str(model), backend="cpu")


def test_engine_oturum_close_is_idempotent_and_thread_safe():
    oturum = engine.Oturum.__new__(engine.Oturum)
    oturum._close_lock = threading.Lock()
    oturum.proc = None
    oturum._job = 12345
    closed = []

    class FakeKernel:
        def CloseHandle(self, handle):
            closed.append(handle)

    fake_ctypes = types.SimpleNamespace(windll=types.SimpleNamespace(kernel32=FakeKernel()))
    with patch.dict(sys.modules, {"ctypes": fake_ctypes}):
        threads = [threading.Thread(target=oturum.close) for _ in range(8)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    assert closed == [12345]
    assert oturum._job is None


def test_cli_cmd_init_accepts_relative_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = types.SimpleNamespace(kasa="vault.db")
    assert cli.cmd_init(args) == 0
    assert (tmp_path / "vault.db").is_file()


def test_coordinator_missing_check_uses_normcase_on_windows():
    src = (ROOT / "src" / "deepfind" / "coordinator.py").read_text(encoding="utf-8")
    assert "seen_norm = {os.path.normcase(os.path.abspath(s)) for s in seen}" in src
    assert "os.path.commonpath([p_norm, root_norm]) != root_norm" in src


# ---------------------------------------------------------------------------
# Etap 2 — UI & Design fixes
# ---------------------------------------------------------------------------


def test_preview_govde_visibility_ray_mode_and_index_toggle():
    _app()
    from deepfind.preview import Onizleme

    viewer = Onizleme()
    try:
        assert viewer.ray.viewMode() == QListWidget.IconMode
        assert viewer.sayfa_no.minimumWidth() >= 84
        assert viewer.govde.isHidden()
        assert viewer.index_button.isHidden()
        assert not viewer.empty.isHidden()

        # Simulate loaded Excel table and toggle index view on/off.
        viewer._son_kind = "excel"
        viewer.empty.hide()
        viewer.tablo.show()
        viewer.index_button.show()
        viewer._show_index()
        assert viewer._index_view is True
        assert not viewer.metin.isHidden()
        assert viewer.tablo.isHidden()
        viewer._show_index()
        assert viewer._index_view is False
        assert not viewer.tablo.isHidden()
        assert viewer.govde.isHidden()

        # Simulate loaded image and toggle index view on/off.
        viewer._son_kind = "image"
        viewer._orijinal = QPixmap(16, 16)
        viewer.tablo.hide()
        viewer._show_index()
        assert not viewer.metin.isHidden()
        viewer._show_index()
        assert not viewer.govde.isHidden()
        assert not viewer.goruntu.isHidden()
        assert not viewer.canvas.isHidden()

        viewer.temizle()
        assert viewer.govde.isHidden()
        assert viewer.index_button.isHidden()
        assert viewer._index_view is False
    finally:
        viewer.close()
        viewer.deleteLater()


def test_card_delegate_paints_five_lines_cleanly():
    _app()
    from deepfind.ui import CardDelegate

    model = QStandardItemModel()
    item = QStandardItem("Line 1\nLine 2\nLine 3\nLine 4\nLine 5")
    model.appendRow(item)
    delegate = CardDelegate(None, kind="document", thumb=True)
    pm = QPixmap(320, 120)
    pm.fill(Qt.white)
    painter = QPainter(pm)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, 320, 108)
    try:
        delegate.paint(painter, opt, model.index(0, 0))
    finally:
        painter.end()
    assert not pm.isNull()


def test_window_settings_save_single_backend_and_stat_cells(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    from deepfind import archive_ui
    from deepfind.app import AnaPencere

    pen = AnaPencere(db, None)
    try:
        assert pen.ayar_kaydet_btn.isVisibleTo(pen.settings_page)
        assert pen.model_backend is pen.motor_secici
        assert pen._guncelleme_yapilabilir() is False
        assert "(Portable)" in pen.surum_bilgi.text()
        assert not pen.otostart.isEnabled()
        assert not pen.otostart.isChecked()
        assert len(pen._stat_hucreleri) == 3

        pen._scan_state("running")
        assert pen._stat_hucreleri[2].deger.text() != ""
        pen._scan_state("idle")

        # Empty history toggles EmptyState on gecmis_panel.
        with patch.object(archive_ui, "job", lambda _w, _k, fn, cb, **_kw: cb(fn(pen.con))):
            archive_ui.history.clear(pen.con)
            archive_ui.refresh_history(pen)
            assert pen.gecmis_panel.currentIndex() == 1
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


# ---------------------------------------------------------------------------
# Etap 3 — Portable mode & packaging
# ---------------------------------------------------------------------------


def test_portable_detection_env_and_frozen_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PD"))
    assert paths.is_portable() is True
    assert paths.data_root() == tmp_path / "PD"
    assert paths.settings_file() == tmp_path / "PD" / "settings.ini"
    assert paths.backups_dir() == tmp_path / "PD" / "Backups"

    # Frozen mode with portable.flag and without unins000.exe -> portable
    monkeypatch.delenv("DEEPFIND_PORTABLE_DIR", raising=False)
    exe = tmp_path / "dist" / "DeepFind-0.10.19.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    (exe.parent / paths.PORTABLE_MARKER).write_text("portable", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert paths.is_portable() is True
    assert paths.data_root() == exe.parent / "PortableData"

    # Installed marker overrides portable flag
    (exe.parent / "unins000.exe").write_bytes(b"MZ")
    assert paths.is_portable() is False


def test_portable_settings_ini_and_no_migrations(tmp_path, monkeypatch):
    pd = tmp_path / "PortableData"
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(pd))
    settings = identity.appearance_settings()
    assert settings.format() == QSettings.Format.IniFormat
    settings.setValue("language", "tr")
    settings.sync()
    assert (pd / "settings.ini").is_file()
    assert identity.migrate_all() == []
    assert migration.migrate_vault_filename() is None


def test_packaging_excludes_marker_and_manages_portable_zip():
    iss = (ROOT / "packaging" / "DeepFind.iss").read_text(encoding="utf-8")
    assert iss.count("portable.flag") >= 3

    build_py = (ROOT / "packaging" / "build.py").read_text(encoding="utf-8")
    match = re.search(r'managed = re\.compile\(r"([^"]+)"\)', build_py)
    assert match is not None
    pat = re.compile(match.group(1))
    assert pat.fullmatch("DeepFind-0.10.20-portable.zip")
    assert pat.fullmatch("DeepFind-0.10.20.exe")
    assert pat.fullmatch("DeepFind-0.10.20.deepfind")
    assert pat.fullmatch("SHA256-0.10.20.txt")
    assert 'f"{stem}/portable.flag"' in build_py
    assert "/DUpdatePackage" not in build_py
    assert "finish_release((destination, kurulum), cikti)" in build_py
