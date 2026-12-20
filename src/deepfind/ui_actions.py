"""Context menu helpers extracted from app.py for modularity."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import QMenu

from .theme import t


def attach_result_menu(window, view):
    """Attach right-click context menu to search result list/grid views."""
    view.setContextMenuPolicy(Qt.CustomContextMenu)

    def show_menu(pos):
        idx = view.indexAt(pos)
        if not idx.isValid():
            return
        view.setCurrentIndex(idx)
        secili = window._secili_dosya()
        if secili is None:
            return
        path = secili.get("path") or ""
        menu = QMenu(view)
        act_preview = QAction(t("Ön izle"), menu)
        act_preview.triggered.connect(lambda: window._sec(idx))
        act_open = QAction(t("Dosyayı aç"), menu)
        act_open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(path)) if path else None)
        act_folder = QAction(t("Klasörü aç"), menu)
        act_folder.triggered.connect(window._open_result_folder)
        act_copy = QAction(t("Yolu kopyala"), menu)
        act_copy.triggered.connect(window._copy_result_path)
        act_similar = QAction(t("Benzer belgeler"), menu)
        act_similar.setEnabled(bool(secili.get("file_id")))
        act_similar.triggered.connect(window._benzer_belgeler_bul)
        for act in (act_preview, act_open, act_folder, act_copy):
            menu.addAction(act)
        menu.addSeparator()
        menu.addAction(act_similar)
        menu.exec(view.viewport().mapToGlobal(pos))

    view.customContextMenuRequested.connect(show_menu)


def attach_archive_menu(window, view):
    """Attach right-click context menu to Scanned Documents list view."""
    view.setContextMenuPolicy(Qt.CustomContextMenu)

    def show_menu(pos):
        idx = view.indexAt(pos)
        if not idx.isValid():
            return
        view.setCurrentIndex(idx)
        window._dosya_ayrinti(idx)
        path = window.dosya_yol.text().strip()
        if not path:
            return
        menu = QMenu(view)
        act_preview = QAction(t("Ön izle"), menu)
        act_preview.triggered.connect(window._file_open)
        act_open = QAction(t("Dosyayı aç"), menu)
        act_open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
        act_folder = QAction(t("Klasörü aç"), menu)
        act_folder.triggered.connect(window._open_dosya_folder)
        act_copy = QAction(t("Yolu kopyala"), menu)
        act_copy.triggered.connect(window._copy_dosya_path)
        for act in (act_preview, act_open, act_folder, act_copy):
            menu.addAction(act)
        menu.exec(view.viewport().mapToGlobal(pos))

    view.customContextMenuRequested.connect(show_menu)
