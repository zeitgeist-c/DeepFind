"""Etap 2 regression tests: exclusions UI, grid path copy, friendly labels, shortcuts, i18n."""
import ast
import os
import pathlib
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItem
from PySide6.QtWidgets import QApplication

from deepfind import archive_ui, exclusions, migrate, schema, theme, vault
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


def test_exclusions_remove_and_ui_list(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        rule = str(tmp_path / "skip_me")
        exclusions.add(pen.con, rule)
        pen._haric_tazele()
        assert pen.haric_liste.count() == 1
        assert pen.haric_sil_btn.isEnabled()

        pen.haric_liste.setCurrentRow(0)
        pen._haric_kaldir()
        assert pen.haric_liste.count() == 0
        assert not pen.haric_sil_btn.isEnabled()
        assert exclusions.list_rules(pen.con) == []
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_copy_result_path_works_in_grid_mode(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        sample_path = str(tmp_path / "belge.pdf")
        row = {"file_id": 1, "name": "belge.pdf", "path": sample_path, "ext": ".pdf"}
        pen.sonuclar = [row]
        item = QStandardItem("belge.pdf")
        item.setData(row, Qt.UserRole + 1)
        pen.sonuc_model.appendRow(item)
        pen._gorunum_ayarla("izgara")
        pen.sonuc_izgara.setCurrentIndex(pen.sonuc_model.index(0, 0))
        # Ensure list view does NOT have the selection
        pen.sonuc_liste.clearSelection()
        pen.sonuc_liste.setCurrentIndex(pen.sonuc_model.index(-1, -1))

        class _FakeClipboard:
            def __init__(self):
                self.value = ""

            def setText(self, text):
                self.value = text

            def text(self):
                return self.value

        fake_clip = _FakeClipboard()
        monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: fake_clip))
        pen._copy_result_path()
        assert fake_clip.text() == sample_path
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_archive_ui_friendly_status_labels_and_actions(tmp_path, monkeypatch):
    _app()
    theme.set_language("tr")
    assert archive_ui.status_label("ok") == "Aranabilir"
    assert archive_ui.error_label("REINDEX_PENDING") == "Yeniden işlenecek"
    assert archive_ui.error_label("OCR_LOW_CONF") == "Düşük OCR kalitesi"
    assert archive_ui.source_label("ok") == "Kaynak erişilebilir"
    assert archive_ui.source_label("missing") == "Kaynak erişilemiyor"

    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        assert not pen.dosya_kopyala.isEnabled()
        assert not pen.dosya_klasor.isEnabled()
        file_path = str(tmp_path / "ornek.pdf")
        pen.file_rows = [(1, file_path, "ornek.pdf", ".pdf", "pending", "REINDEX_PENDING", "ok")]
        item = QStandardItem("ornek.pdf")
        pen.file_model.appendRow(item)
        pen.file_list.setCurrentIndex(pen.file_model.index(0, 0))
        pen._dosya_ayrinti()
        assert pen.dosya_kopyala.isEnabled()
        assert pen.dosya_klasor.isEnabled()
        assert "Yeniden işlenecek" in pen.dosya_bilgi.text()
        assert "REINDEX_PENDING" not in pen.dosya_bilgi.text()
        assert "Kaynak erişilebilir" in pen.dosya_bilgi.text()

        class _FakeClipboard:
            def __init__(self):
                self.value = ""

            def setText(self, text):
                self.value = text

            def text(self):
                return self.value

        fake_clip = _FakeClipboard()
        monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: fake_clip))
        pen._copy_dosya_path()
        assert fake_clip.text() == file_path
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_keyboard_shortcuts_focus_and_switch(tmp_path, monkeypatch):
    _app()
    monkeypatch.setenv("DEEPFIND_PORTABLE_DIR", str(tmp_path / "PortableData"))
    db = _make_vault(tmp_path / "k.db")
    pen = AnaPencere(db, None)
    try:
        keys = {sc.key().toString() for sc in pen._shortcuts}
        assert "Ctrl+K" in keys
        assert "Ctrl+F" in keys
        assert "F5" in keys
        for i in range(1, 7):
            assert f"Ctrl+{i}" in keys

        pen.nav.setCurrentRow(4)
        assert pen.yigin.currentIndex() == 4
        pen._arama_odakla()
        assert pen.yigin.currentIndex() == 0
    finally:
        pen._exiting = True
        pen.close()
        pen.deleteLater()


def test_all_t_calls_have_english_translations():
    en = theme.TABLES["en"]
    src_dir = pathlib.Path(__file__).resolve().parents[1] / "src" / "deepfind"
    missing = []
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
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and arg.value
                    and arg.value not in en
                ):
                    missing.append(f"{p.name}:{node.lineno} -> {arg.value!r}")
    assert not missing, "Missing EN translations:\n" + "\n".join(missing)
