"""Spotlight-style quick search dialog launched from Ctrl+Shift+Space or system tray."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeyEvent
from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from . import archive_ui, embed, rank
from .theme import t


class QuickSearchDialog(QDialog):
    """Lightweight popup to find and immediately open a document or its folder."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle(t("DeepFind • Hızlı arama"))
        self.setWindowFlags(self.windowFlags() | Qt.Tool)
        self.resize(620, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.setSpacing(10)

        self.input = QLineEdit()
        self.input.setObjectName("search")
        self.input.setPlaceholderText(t("Belge adı veya içerik yazın…"))
        self.input.setClearButtonEnabled(True)
        layout.addWidget(self.input)

        self.results = QListWidget()
        self.results.setObjectName("cardList")
        layout.addWidget(self.results, 1)

        self.hint = QLabel(t("Enter: Aç • Ctrl+Enter: Klasörü aç • Esc: Kapat"))
        self.hint.setProperty("ikincil", True)
        layout.addWidget(self.hint)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self._run_query)
        self.input.textChanged.connect(lambda _t: self._debounce.start())
        self.input.returnPressed.connect(lambda: self._open_selected(folder=False))
        self.results.itemActivated.connect(lambda _it: self._open_selected(folder=False))

    def keyPressEvent(self, ev: QKeyEvent):
        if ev.key() == Qt.Key_Down and self.results.count():
            self.results.setCurrentRow(min(self.results.count() - 1, self.results.currentRow() + 1))
            return
        if ev.key() == Qt.Key_Up and self.results.count():
            self.results.setCurrentRow(max(0, self.results.currentRow() - 1))
            return
        if ev.key() in (Qt.Key_Return, Qt.Key_Enter) and (ev.modifiers() & Qt.ControlModifier):
            self._open_selected(folder=True)
            return
        super().keyPressEvent(ev)

    def _run_query(self):
        text = self.input.text().strip()
        if not text:
            self.results.clear()
            return

        def operation(con):
            if embed.hazir_oturum() is not None:
                res = rank.search_semantic(con, text, limit=15)
                if res.get("results"):
                    return [(r["name"], r["path"]) for r in res["results"]]
            pattern = f"%{text}%"
            rows = con.execute(
                "SELECT name, path FROM files WHERE index_status NOT IN ('excluded','missing')"
                " AND (lower(name) LIKE lower(?) OR lower(path) LIKE lower(?))"
                " ORDER BY name COLLATE NOCASE LIMIT 20",
                (pattern, pattern),
            ).fetchall()
            return [(n, p) for n, p in rows]

        def ready(items):
            self.results.clear()
            for name, path in items:
                it = QListWidgetItem(f"{name}\n{path}")
                it.setData(Qt.UserRole, path)
                it.setToolTip(path)
                self.results.addItem(it)
            if self.results.count():
                self.results.setCurrentRow(0)

        archive_ui.job(self.owner, "quick_search", operation, ready)

    def _open_selected(self, *, folder: bool = False):
        item = self.results.currentItem()
        if item is None:
            return
        path = item.data(Qt.UserRole)
        if not path:
            return
        target = os.path.dirname(path) if folder else path
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))
        self.accept()
