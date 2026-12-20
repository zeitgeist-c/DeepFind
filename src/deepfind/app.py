"""DeepFind masaustu: Varyant A (sol gezinme + sonuc + sag onizleme). Plan bolum 19-20.

Kilitlenmeden calisir: tarama QThread'de, arama debounce'lu, onizleme tembel.
Kilitte: baglantilar kapanir, model/onislem/gecmis temizlenir (SEC-03).
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys
import threading
import time
from bisect import bisect_right
from pathlib import Path

from PySide6.QtCore import (QObject, QThread, QTimer, Signal, Slot, Qt,
                            QTime, QRect, QSize, QItemSelection, QItemSelectionModel)
from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import QAction, QKeySequence, QShortcut, QStandardItem, QStandardItemModel, QColor, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog,
                               QFileDialog,
                               QHBoxLayout, QLabel, QLineEdit, QListView,
                               QListWidget, QMainWindow, QMessageBox, QPushButton,
                               QSplitter, QStackedWidget, QStatusBar,
                               QSystemTrayIcon, QMenu, QVBoxLayout, QWidget,
                               QProgressBar, QTimeEdit, QSizePolicy, QGridLayout, QFrame, QPlainTextEdit, QListWidgetItem, QScrollArea, QStyledItemDelegate, QStyle)

from . import backup as backup_mod
from . import coordinator, exclusions, history as hist_mod
from . import identity, migrate, paths, rank, scheduler as sched, theme, vault, diagnostics, thumbs, sorgu
from . import scan as scan_mod, scan_summary
from . import update as update_mod
from .preview import Onizleme
from .version import __version__
from .ui import (ayar_satiri, ayrac_d, bolum, bolme, brand, card, ilerleme_cubugu, label, sayac,
                 sayfa_basi, stat_seridi, Toast, EmptyState, CardDelegate, GorselKutusu,
                 Cip, GridDelegate)
from . import archive_ui, ui_actions
from .theme import t

# Screens are addressed by a stable key; only the visible title is translated,
# so switching language never breaks navigation or page dispatch.
EKRAN_ANAHTARLARI = ("arama", "kaynaklar", "tarama", "gecmis", "dosyalar", "ayarlar")
EKRAN_ADLARI = ("Ara", "Kaynaklar", "Tarama", "Geçmiş", "Taranmış Evraklar", "Ayarlar")
SEARCH_PAGE_SIZE = 50
_SAYFA_ACIKLAMA = {
    "arama": "Aradığınız belgenin içeriğini tarif edin; belgeler bu bilgisayarda kalır.",
    "kaynaklar": "Taranacak klasörleri ve kapsam dışında kalan yolları yönetin.",
    "tarama": "Arşivinizi güncelleyin; güvenli noktada duraklatıp devam edin.",
    "gecmis": "Önceki aramalarınıza tek tıkla dönün.",
    "dosyalar": "Kayıtlı dosyaları, tam yollarını ve içerik durumlarını inceleyin.",
    "ayarlar": "Çalışma tercihleri, kasa güvenliği ve yedekler.",
}


def ekranlar():
    """Visible screen titles in the current language (never cached)."""
    return [t(ad) for ad in EKRAN_ADLARI]


def sayfa_aciklama(anahtar):
    return t(_SAYFA_ACIKLAMA.get(anahtar, ""))


class RailDelegate(QStyledItemDelegate):
    """Clean navigation rail items with theme tokens and left active accent."""

    _KINDS = ("search", "folder", "scan", "history", "document", "settings")

    def __init__(self, rail, parent=None):
        super().__init__(parent)
        self.rail = rail
        self._ikon_onbellek = {}

    def _ikon(self, kind, color):
        key = (kind, color)
        if key not in self._ikon_onbellek:
            self._ikon_onbellek[key] = theme.symbol_icon(kind, color)
        return self._ikon_onbellek[key]

    def sizeHint(self, option, index):
        return QSize(48 if self.rail._collapsed else 210, 40)

    def paint(self, painter, option, index):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QFont, QFontMetrics
        p = theme.pal()
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        rect = QRectF(option.rect.adjusted(2, 2, -2, -2))
        if selected or hovered:
            painter.setPen(QPen(QColor(p["sinir"]), 1.0) if selected else Qt.NoPen)
            painter.setBrush(QColor(p["ray_aktif"] if selected else p["ray_hover"]))
            painter.drawRoundedRect(rect, 9, 9)
        if selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(p["ray_aksan"]))
            painter.drawRoundedRect(
                QRectF(rect.left() + 2, rect.top() + 8, 3, rect.height() - 16), 1.5, 1.5)
        row = index.row()
        kind = self._KINDS[row] if 0 <= row < len(self._KINDS) else "document"
        icon_color = p["marka"] if selected else p["ray_ikincil"]
        icon = self._ikon(kind, icon_color)
        size = self.rail.nav.iconSize()
        if self.rail._collapsed:
            x = int(rect.center().x() - size.width() / 2)
            y = int(rect.center().y() - size.height() / 2)
            icon.paint(painter, x, y, size.width(), size.height())
        else:
            x = int(rect.left() + 14)
            y = int(rect.center().y() - size.height() / 2)
            icon.paint(painter, x, y, size.width(), size.height())
            text = str(index.data(Qt.DisplayRole) or "")
            font = QFont(option.font)
            font.setWeight(QFont.DemiBold if selected else QFont.Normal)
            painter.setFont(font)
            painter.setPen(QColor(p["metin"] if selected else p["ray_metin"]))
            text_left = x + size.width() + 11
            text_width = max(10, int(rect.right() - text_left - 10))
            elided = QFontMetrics(font).elidedText(text, Qt.ElideRight, text_width)
            painter.drawText(
                QRect(text_left, int(rect.top()), text_width, int(rect.height())),
                Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


class AramaIsci(QThread):
    sonuc = Signal(dict)

    def __init__(self, path, password, request, parent=None):
        super().__init__(parent)
        self.path, self.password, self.request = path, password, request
        self.stop = threading.Event()

    def run(self):
        con = None
        try:
            con = vault.open_vault(self.path)
            req = self.request
            q, year, ext, folder = req[0], req[1], req[2], req[3]
            tag = req[4] if len(req) > 4 else None
            zayif = req[5] if len(req) > 5 else False
            fields = dict(year=year, ext=ext, limit=SEARCH_PAGE_SIZE, folder=folder or None,
                          offset=getattr(self, "offset", 0), tag=tag or None)
            con.execute("PRAGMA query_only=ON")
            con.set_progress_handler(lambda: int(self.stop.is_set()), 1000)
            if len(req) > 6:
                from . import identifiers
                out = identifiers.search(con, req[6], **fields)
            elif q:
                out = rank.search_semantic(con, q, **fields, zayiflari_goster=bool(zayif))
            else:
                out = rank.browse_filtered(con, **fields)
            if not self.stop.is_set():
                self.sonuc.emit({"request": self.request, "offset":getattr(self,'offset',0), "out": out})
        except Exception as error:
            if not self.stop.is_set():
                self.sonuc.emit({"request": self.request, "offset": getattr(self, "offset", 0),
                                 "error": type(error).__name__})
        finally:
            if con is not None:
                con.close()
            self.password = ""


class TaramaIsci(QObject):
    bitti = Signal(dict)
    hata = Signal(str)
    ilerleme = Signal(dict)
    duraklama = Signal(bool)

    def __init__(self, kasa_yolu, sifre, kokler):
        super().__init__()
        self.kasa_yolu = kasa_yolu
        self._sifre = sifre
        self.kokler = kokler
        self.check_readiness = False
        self._dur = threading.Event()
        self.paused = threading.Event()
        self._progress_lock = threading.Lock()
        self._latest = {}
        self._last_emit = 0.0
        self._document_total = None
        self._inventory_complete = False
        self._phase_key = None
        self._phase_started = 0.0
        self._paused_seconds = 0.0
        self._phase_pause_base = 0.0
        self._pause_started = None

    def snapshot(self):
        with self._progress_lock:
            if not self._latest: return {}
            data = dict(self._latest)
            current_pause = time.monotonic()-self._pause_started if self._pause_started is not None else 0
            data['phase_elapsed'] = max(0,time.monotonic()-self._phase_started-(self._paused_seconds-self._phase_pause_base)-current_pause)
            return data

    def report_progress(self, data, totals):
        if 'ocr_page' in data:
            self.ilerleme.emit(data)
            return
        combined = dict(data, **{k: data.get(k, 0) + totals.get(k, 0)
                               for k in ("found", "done", "failed", "ocr_done", "ocr_failed", "skipped", "pending", "documents_done")})
        with self._progress_lock:
            if self._document_total is not None:
                combined['inventory_ready'] = True
                combined['inventory_complete'] = self._inventory_complete
                combined['documents_total'] = self._document_total
                combined['found'] = self._document_total
            if data.get('phase_key') != self._phase_key:
                self._phase_key = data.get('phase_key')
                self._phase_started = time.monotonic()
                self._phase_pause_base = self._paused_seconds
            self._latest = combined
        now = time.monotonic()
        if now - self._last_emit >= 0.2:
            self._last_emit = now
            self.ilerleme.emit(combined)

    def stop_requested(self):
        waiting = self.paused.is_set() and not self._dur.is_set()
        if waiting:
            self._pause_started = time.monotonic()
            self.duraklama.emit(True)
        while self.paused.is_set() and not self._dur.is_set():
            time.sleep(0.1)
        if waiting:
            self._paused_seconds += time.monotonic()-self._pause_started
            self._pause_started = None
            self.duraklama.emit(False)
        return self._dur.is_set()

    def durdur(self):
        self._dur.set()

    def kos(self):
        con = None
        inventories = []
        try:
            if self.check_readiness:
                readiness = coordinator.embedding_hazirlik(self.stop_requested)
                if not readiness['hazir']:
                    self.bitti.emit(dict(result='blocked', reason_code=readiness['kod'],
                                         reason_help=readiness['yardim']))
                    return
            from .migrate import ensure_current
            con = vault.open_vault(self.kasa_yolu)
            try:
                ensure_current(con)
                toplam = {}
                all_complete = True
                with coordinator.ScanLock(self.kasa_yolu):
                    try:
                        inventory_totals = {}
                        for kok in scan_summary.distinct_roots(self.kokler):
                            if self._dur.is_set(): break
                            st = coordinator.run_scan(con,self.kasa_yolu,kok,stop=self.stop_requested,
                                guarded=True,inventory_only=True,fresh_inventory=True,lock_held=True,
                                progress=lambda data:self.report_progress(data,inventory_totals))
                            inventories.append((kok,st))
                            inventory_totals['found'] = inventory_totals.get('found',0)+st['found']
                        if not self._dur.is_set():
                            self._document_total = sum(st['found'] for _,st in inventories)
                            self._inventory_complete = all(st['scope_complete'] for _,st in inventories)
                            for kok, inventory in inventories:
                                if self._dur.is_set(): break
                                st = coordinator.run_scan(con,self.kasa_yolu,kok,stop=self.stop_requested,
                                    guarded=True,prepared=inventory,lock_held=True,
                                    progress=lambda data:self.report_progress(data,toplam))
                                all_complete = all_complete and bool(st.get('complete'))
                                for key in ('found','done','changed','unstable','failed','missing','ocr_done',
                                            'ocr_deferred','ocr_failed','embed_done','hashed','skipped','pending','documents_done'):
                                    toplam[key] = toplam.get(key,0)+st.get(key,0)
                                toplam['result'] = st.get('result','')
                                for rk in ('reason_code','reason_stage','reason_help'):
                                    if st.get(rk) and not toplam.get(rk):
                                        toplam[rk] = st[rk]
                        else:
                            toplam.update(inventory_totals)
                        toplam['documents_total'] = self._document_total or 0
                        toplam['run_ids'] = [st['run_id'] for _root, st in inventories]
                        toplam['inventory_ready'] = self._document_total is not None
                        toplam['inventory_complete'] = self._inventory_complete
                        toplam["complete"] = all_complete and not self._dur.is_set()
                        if not toplam["complete"] and toplam.get("result") == "complete":
                            toplam["result"] = "partial"
                        if self._dur.is_set():
                            toplam["result"] = "cancelled"
                    except Exception:
                        # Hata temizliği kilit altında, bağlantı açıkken, yalnız bu işçinin run_id'leriyle.
                        try:
                            for _, inventory in inventories:
                                rid = inventory['run_id']
                                con.execute('DELETE FROM scan_manifest WHERE run_id=?', (rid,))
                                con.execute("UPDATE scan_runs SET finished_at=?,result='error',error_code='WORKER_ERROR' "
                                            "WHERE run_id=? AND finished_at IS NULL", (int(time.time()),rid))
                            con.commit()
                        except Exception:
                            diagnostics.record('scan_inventory_cleanup_failed')
                        raise
                diagnostics.record("scan_finished",
                    f"{toplam.get('result', 'unknown')} {toplam.get('reason_stage') or ''} {toplam.get('reason_code') or ''}".strip())
                self.bitti.emit(dict(toplam))
            finally:
                try:
                    for _, inventory in inventories:
                        rid = inventory['run_id']
                        con.execute('DELETE FROM scan_manifest WHERE run_id=?', (rid,))
                        con.execute('UPDATE scan_runs SET finished_at=?,result=? WHERE run_id=? AND finished_at IS NULL',
                                    (int(time.time()),'cancelled' if self._dur.is_set() else 'interrupted',rid))
                    con.commit()
                except Exception:
                    diagnostics.record('scan_inventory_cleanup_failed')
                # Bağlantı dış finally'de kapanır; dış except yedeği açık bağlantıyla çalışır.
        except Exception as e:  # noqa: BLE001 - worker hatasi arayuze tasinir
            diagnostics.record("scan_error", type(e).__name__)
            try:
                if con is not None:
                    # Hata temizliği kilit altında, yalnız bu işçinin run_id'leriyle yapılır.
                    with coordinator.ScanLock(self.kasa_yolu):
                        for _, inventory in inventories:
                            rid = inventory['run_id']
                            con.execute('DELETE FROM scan_manifest WHERE run_id=?', (rid,))
                            con.execute("UPDATE scan_runs SET finished_at=?,result='error',error_code='WORKER_ERROR' "
                                        "WHERE run_id=? AND finished_at IS NULL", (int(time.time()),rid))
                        con.commit()
            except coordinator.AlreadyRunning:
                diagnostics.record('scan_cleanup_deferred_lock_busy')
            except Exception:
                diagnostics.record('scan_inventory_cleanup_failed')
            self.hata.emit(f"{type(e).__name__}: {e}")
        finally:
            try:
                if con is not None:
                    con.close()
            except Exception:
                pass
            self._sifre = "x" * 32


class KokKaldirIsci(QObject):
    """Remove the root and its bound texts/vectors without locking the GUI."""
    bitti = Signal(int)   # deleted file count
    hata = Signal(str)

    def __init__(self, kasa_yolu, sifre, kok):
        super().__init__()
        self.kasa_yolu = kasa_yolu
        self._sifre = sifre
        self.kok = kok

    def kos(self):
        con = None
        scan_lock = None
        try:
            from . import vault as v
            scan_lock = coordinator.ScanLock(self.kasa_yolu)
            scan_lock.__enter__()
            con = v.open_vault(self.kasa_yolu)
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM roots WHERE display_path=?", (self.kok,))
            remaining = [r[0] for r in con.execute(
                "SELECT display_path FROM roots WHERE enabled=1").fetchall()]
            con.execute("CREATE TEMP TABLE IF NOT EXISTS deepfind_remove_files(file_id INTEGER PRIMARY KEY)")
            con.execute("DELETE FROM temp.deepfind_remove_files")
            cursor = con.execute("SELECT file_id,path FROM files")
            while batch := cursor.fetchmany(1000):
                remove_ids = [fid for fid, path in batch
                              if exclusions.is_excluded(path, [self.kok])
                              and not exclusions.is_excluded(path, remaining)]
                con.executemany("INSERT INTO temp.deepfind_remove_files(file_id) VALUES (?)",
                                ((fid,) for fid in remove_ids))
            sil = con.execute("SELECT count(*) FROM temp.deepfind_remove_files").fetchone()[0]
            if sil:
                tables = {row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                    "('scan_selected','scan_manifest')")}
                if "scan_selected" in tables:
                    con.execute("DELETE FROM scan_selected WHERE file_id IN "
                                "(SELECT file_id FROM temp.deepfind_remove_files)")
                if "scan_manifest" in tables:
                    con.execute("DELETE FROM scan_manifest WHERE file_id IN "
                                "(SELECT file_id FROM temp.deepfind_remove_files)")
                con.execute("DELETE FROM files WHERE file_id IN "
                            "(SELECT file_id FROM temp.deepfind_remove_files)")
            con.commit()
            self.bitti.emit(sil)
        except Exception as e:  # noqa: BLE001
            diagnostics.record("kok_kaldir_error", type(e).__name__)
            if con is not None:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
            self.hata.emit(type(e).__name__)
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception as error:  # noqa: BLE001
                    diagnostics.record("kok_kaldir_close_error", type(error).__name__)
            if scan_lock is not None and scan_lock.fh is not None:
                try:
                    scan_lock.__exit__(None, None, None)
                except Exception as error:  # noqa: BLE001
                    diagnostics.record("kok_kaldir_unlock_error", type(error).__name__)
            self._sifre = "x" * 32


class HaricIsci(QObject):
    """Add the exclusion rule and apply content cleanup atomically, in the background."""
    bitti = Signal(str, int)
    hata = Signal(str)

    def __init__(self, kasa_yolu, sifre, rule):
        super().__init__()
        self.kasa_yolu = kasa_yolu
        self._sifre = sifre
        self.rule = rule

    def kos(self):
        con = None
        scan_lock = None
        try:
            scan_lock = coordinator.ScanLock(self.kasa_yolu)
            scan_lock.__enter__()
            con = vault.open_vault(self.kasa_yolu)
            rule, count = exclusions.add_and_purge(con, self.rule)
            self.bitti.emit(rule, count)
        except Exception as error:  # noqa: BLE001
            diagnostics.record("haric_apply_error", type(error).__name__)
            if con is not None:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
            self.hata.emit(type(error).__name__)
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception as error:  # noqa: BLE001
                    diagnostics.record("haric_apply_close_error", type(error).__name__)
            if scan_lock is not None and scan_lock.fh is not None:
                try:
                    scan_lock.__exit__(None, None, None)
                except Exception as error:  # noqa: BLE001
                    diagnostics.record("haric_apply_unlock_error", type(error).__name__)
            self._sifre = "x" * 32


class GuncellemeIsci(QObject):
    """Background update check/download; the network never keeps the GUI busy.

Check and download are invoked separately; signals are queued to the main thread.
Cancel is a threading.Event: the download loop polls it on every chunk,
a half file is deleted."""
    denetlendi = Signal(object)      # UpdateInfo or None (current)
    ilerleme = Signal(int, int)      # inen bayt, toplam bayt
    hazir = Signal(str, str, object) # version, prepared path, recovery installer
    hata = Signal(str)

    def __init__(self, gorev, current="", info=None, parent=None):
        super().__init__(parent)
        self.gorev = gorev
        self.current = current
        self.info = info
        self.iptal = threading.Event()

    def iptal_et(self):
        self.iptal.set()

    def kos(self):
        try:
            if self.gorev == "denetle":
                self.denetlendi.emit(update_mod.check_for_update(self.current))
            else:
                klasor = update_mod.prepare(self.info, progress=self._ilerleme,
                                            cancel=self.iptal)
                recovery = None
                if klasor.is_file() and klasor.suffix.lower() == ".exe":
                    recovery = update_mod.prepare_recovery(Path(sys.executable),
                                                          progress=self._ilerleme, cancel=self.iptal)
                if not self.iptal.is_set():
                    self.hazir.emit(self.info.version, str(klasor), recovery)
        except update_mod.UpdateError as error:
            if str(error) == "cancelled":
                return
            diagnostics.record("update_error", type(error).__name__)
            self.hata.emit(str(error))
        except Exception as error:  # noqa: BLE001 - unexpected errors surface to the user
            diagnostics.record("update_error", type(error).__name__)
            self.hata.emit(t("Güncelleme tamamlanamadı."))

    def _ilerleme(self, done, total):
        # Coalescing: one signal per megabyte keeps the GUI thread free.
        if done % (1024 * 1024) < 256 * 1024 or done == total:
            self.ilerleme.emit(done, total)


class AnaPencere(QMainWindow):
    def __init__(self, kasa_yolu, sifre, prepared=False):
        super().__init__()
        self.kasa_yolu = kasa_yolu
        self._sifre = None
        self.sifresiz = True
        self.con = None
        self.sonuclar = []
        self._locked = False
        self._exiting = False
        self._acilis = dt.datetime.now()
        self._search_thread = None
        self._pending_search = None
        self._kaldir_isci = None
        self._kaldir_thread = None
        self._kaldir_yol = None
        self._haric_isci = None
        self._haric_thread = None
        self._guncelleme_isci = None
        self._guncelleme_thread = None
        self._guncelleme_info = None
        self._guncelleme_sessiz = False
        self._durdurulan_threadler = []
        self._jobs=[]
        self._job_keys={}
        self._job_pending={}
        self._job_generation=0
        self._search_offset=0
        self._ilerleme=0
        self._zayif_goster=False
        self._sonuc_devami=False
        self._sonuc_gizlenen=0
        self._tuketim_imleci = ("", "")
        self.setWindowTitle(f"DeepFind {__version__}")
        self.setWindowIcon(theme.app_icon())
        self.setMinimumSize(1000, 640)
        self._geometry_ready = False
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.timeout.connect(self._save_window_geometry)

        if prepared:
            self.con = vault.open_vault(self.kasa_yolu)
        else:
            self._kasa_ac()
        from . import ocr_setup
        diagnostics.record("ocr_jobs_begin")
        try:
            ocr_setup.engine_backfill(self.con)  # Tesseract→RapidOCR: bir kez
        except Exception:
            pass
        ocr_setup.reopen_deferred(self.con)
        diagnostics.record("ui_begin")
        self._arayuz()
        self._load_window_geometry()
        self._tepsi()
        diagnostics.record("ui_ready")
        self._zamanlayici_kontrol(ilk=True)
        self._kisaltmalar()
        try:
            from . import embed as _embed

            def _model_isit():
                try:
                    _embed.isit_oturumu(cancel=lambda: self._locked or self._exiting)
                except (InterruptedError, TimeoutError):
                    pass
            threading.Thread(target=_model_isit, daemon=True).start()
        except Exception:
            diagnostics.record('model_warmup_start_failed')
        self._schedule_timer = QTimer(self)
        self._schedule_timer.timeout.connect(self._zamanlayici_kontrol)
        self._schedule_timer.start(60_000)
        theme.apply(QApplication.instance(), self.tema_sec.currentData())
        self._sayfa_kartlari()
        self._tema_yenile()
        # Collect update leftovers (except the working folder) and the first silent
        # run the check after 30 s: never delay program launch.
        if self._guncelleme_yapilabilir():
            try:
                update_mod.temizle(aktif_klasor=os.path.dirname(os.path.abspath(sys.executable)))
            except Exception:
                pass
            QTimer.singleShot(1200, self._guncelleme_sonuc_bildir)
            QTimer.singleShot(30_000, self._guncelleme_zamanli)
            # When the update moved to a new folder, the startup entry points at the old path
            # is possible; when a record exists, refresh to the live path (a closed record never opens).
            try:
                if sched.autostart_guncelle(identity.APP_IDENTITY, sys.executable, self.kasa_yolu):
                    diagnostics.record("autostart_refreshed")
            except Exception:
                pass

    def _guncelleme_sonuc_bildir(self):
        """Announce the update result left by the watcher script, exactly once."""
        sonuc = update_mod.son_sonuc()
        if sonuc == "ok":
            self._toast_goster(t("Güncelleme tamamlandı: DeepFind {__version__}.", __version__=__version__))
            self.durum.showMessage(t("DeepFind {__version__} güncellendi.", __version__=__version__), 8000)
        elif sonuc.startswith("verified:"):
            self._toast_goster(t("Güncelleme doğrulandı: DeepFind {surum}.", surum=sonuc.split(":", 1)[1]))
            self.durum.showMessage(t("DeepFind {__version__} güncellendi.", __version__=__version__), 8000)
        elif sonuc == "fallback":
            self._toast_goster(t("Güncelleme taşınamadı; geçici klasörden çalışıyorsunuz."))
        elif sonuc in ("install_failed", "restored"):
            self._toast_goster(t("Güncelleme tamamlanamadı; eski sürüm korunuyor. Ayarlar → Güncellemeler'den yeniden deneyin."))
        elif sonuc == "backup_failed":
            self._toast_goster(t("Önceki sürüm yedeklenemediği için kurulum başlamadı."))
        elif sonuc == "restore_failed":
            self._toast_goster(t("Önceki sürüm geri yüklenemedi. Doğrulanmış geri dönüş paketi saklandı."))
        elif sonuc == "uac_cancelled":
            self._toast_goster(t("Yönetici onayı iptal edildi; eski sürüm çalışıyor. Yeniden denemek için Ayarlar → Güncellemeler."))
        elif sonuc == "timeout":
            self._toast_goster(t("Güncelleme zaman aşımına uğradı; eski sürüm korunuyor. Ayarlar → Güncellemeler'den yeniden deneyin."))

    def _guncelleme_dogrulandi_yaz(self):
        """Verify a restarted instance after an update and stamp it.

        The watcher script waits for this stamp: only a new version opened
        from the install path with the same vault readable counts as success.
        Without the stamp the script restores the old version."""
        try:
            if self.con is None:
                return
            update_mod.dogrulandi_yaz(__version__, sys.executable, self.kasa_yolu)
        except update_mod.UpdateError as error:
            diagnostics.record("update_verify_failed", str(error))
            return
        except OSError as error:
            diagnostics.record("update_verify_failed", type(error).__name__)
            return
        diagnostics.record("update_verified", __version__)
        self._toast_goster(t("Güncelleme doğrulandı: DeepFind {__version__}.", __version__=__version__))

    # -- updates: from the public release repo, under user control --
    def _guncelleme_yapilabilir(self):
        """The update flow needs a real install; it never runs from source or portable."""
        return bool(getattr(sys, "frozen", False)) and not paths.is_portable()

    def _guncelleme_zamanli(self):
        # First silent check 30 s after launch; then once a day.
        if not self._guncelleme_yapilabilir() or self._locked or self.con is None:
            return
        stamp = migrate.get_setting(self.con, "update_son_kontrol", "")
        if not update_mod.last_check_is_old(stamp):
            return
        self._guncelleme_denetle(sessiz=True)

    def _guncelleme_denetle(self, sessiz=False):
        if self._guncelleme_isci is not None:
            return
        if not self._guncelleme_yapilabilir():
            if not sessiz:
                self._guncelleme_durum_yaz(
                    t("Güncellemeler yalnız kurulu programda denetlenir."))
            return
        if not sessiz:
            self._guncelleme_durum_yaz(t("Güncelleme denetleniyor…"))
            self.update_denetle_btn.setEnabled(False)
        self._guncelleme_sessiz = sessiz
        # Parentless worker: moveToThread fails on a QObject with a parent, and the network
        # would freeze the job on the GUI thread. Lifetime is held by the _guncelleme_isci reference.
        isci = GuncellemeIsci("denetle", current=__version__)
        isci.denetlendi.connect(self._guncelleme_denetlendi)
        isci.hata.connect(self._guncelleme_denetleme_hatasi)
        self._guncelleme_isci = isci
        self._guncelleme_thread = QThread(self)
        isci.moveToThread(self._guncelleme_thread)
        self._guncelleme_thread.started.connect(isci.kos)
        isci.denetlendi.connect(self._guncelleme_thread.quit)
        isci.hata.connect(self._guncelleme_thread.quit)
        isci.denetlendi.connect(isci.deleteLater)
        isci.hata.connect(isci.deleteLater)
        self._guncelleme_thread.finished.connect(isci.deleteLater)
        self._guncelleme_thread.finished.connect(self._guncelleme_temizle)
        self._guncelleme_thread.start()

    def _guncelleme_temizle(self):
        self._guncelleme_isci = None
        self._guncelleme_thread = None

    def _guncelleme_denetlendi(self, info):
        if self.con is not None:
            try:
                migrate.set_setting(self.con, "update_son_kontrol", update_mod.now_stamp())
            except Exception:
                pass
        self.update_denetle_btn.setEnabled(True)
        if info is None:
            self._guncelleme_info = None
            # Single feedback: the inline status on the Settings page.
            # Toast veils the same text behind the page, showing it twice
            # it used to produce; removed (plain UI, info in one place).
            self._guncelleme_durum_yaz(t("En güncel sürümü kullanıyorsunuz ({__version__}).", __version__=__version__))
            return
        self._guncelleme_info = info
        boyut = max(1, round(info.size / (1024 * 1024)))
        self._guncelleme_durum_yaz(
            t("Yeni sürüm {info.version} hazır ({boyut} MB). ", info=info, boyut=boyut)
            + t("İndirmek için “İndir ve kur” düğmesini kullanın."))
        self.update_denetle_btn.setVisible(False)
        self.update_indir_btn.setVisible(True)
        self.update_iptal_btn.setVisible(True)
        if getattr(self, "tepsi", None) is not None:
            self.tepsi.showMessage(
                "DeepFind", t("Yeni sürüm {info.version} hazır: Ayarlar → Güncellemeler.", info=info),
                QSystemTrayIcon.MessageIcon.Information, 10000)
        self.durum.showMessage(
            t("Yeni sürüm {info.version} hazır: Ayarlar → Güncellemeler.", info=info), 10000)

    def _guncelleme_denetleme_hatasi(self, mesaj):
        self.update_denetle_btn.setEnabled(True)
        if self._guncelleme_sessiz:
            # A silent check failure is never shown to the user; the next
            # retried at launch.
            self._guncelleme_durum_yaz(t("Sessiz denetim başarısız; sonraki açılışta yeniden denenecek."))
            return
        self._guncelleme_durum_yaz(mesaj)

    def _guncelleme_indir(self):
        info = self._guncelleme_info
        if info is None or self._guncelleme_isci is not None:
            return
        self.update_indir_btn.setVisible(False)
        self.update_iptal_btn.setVisible(True)
        self.update_iptal_btn.setEnabled(True)
        self.update_bar.setVisible(True)
        self.update_bar.setRange(0, 100 if info.size else 0)
        self._guncelleme_durum_yaz(t("Güncelleme indiriliyor…"))
        isci = GuncellemeIsci("indir", info=info)
        isci.ilerleme.connect(self._guncelleme_ilerleme)
        isci.hazir.connect(self._guncelleme_hazir)
        isci.hata.connect(self._guncelleme_indirme_hatasi)
        self._guncelleme_isci = isci
        self._guncelleme_thread = QThread(self)
        isci.moveToThread(self._guncelleme_thread)
        self._guncelleme_thread.started.connect(isci.kos)
        isci.hazir.connect(self._guncelleme_thread.quit)
        isci.hata.connect(self._guncelleme_thread.quit)
        isci.hazir.connect(isci.deleteLater)
        isci.hata.connect(isci.deleteLater)
        self._guncelleme_thread.finished.connect(isci.deleteLater)
        self._guncelleme_thread.finished.connect(self._guncelleme_temizle)
        self._guncelleme_thread.start()

    def _guncelleme_ilerleme(self, done, total):
        if total:
            self.update_bar.setValue(round(done * 100 / total))
        self._guncelleme_durum_yaz(
            f"Güncelleme indiriliyor… {round(done / (1024 * 1024))} / "
            f"{round(total / (1024 * 1024))} MB")

    def _guncelleme_hazir(self, surum, klasor, recovery=None):
        # The watcher script first waits for this process to exit, then opens the new EXE.
        # If the script cannot be installed the app must not quit: show the error, fall back to download.
        try:
            update_mod.spawn_swap(os.getpid(), Path(klasor), Path(sys.executable),
                                  self.kasa_yolu, recovery=recovery)
        except (OSError, update_mod.UpdateError) as error:
            diagnostics.record("update_spawn_failed", type(error).__name__)
            self.update_indir_btn.setVisible(True)
            self.update_iptal_btn.setVisible(False)
            self.update_bar.setVisible(False)
            self._guncelleme_durum_yaz(
                t("Güncelleme kurulamadı; “İndir ve kur” ile yeniden deneyin."))
            return
        self.update_bar.setRange(0, 0)
        self._guncelleme_durum_yaz(t("Sürüm {surum} hazır. DeepFind yeniden başlatılıyor…", surum=surum))
        diagnostics.record("update_installing", surum)
        QTimer.singleShot(250, self._cikis)

    def _guncelleme_indirme_hatasi(self, mesaj):
        self.update_indir_btn.setVisible(True)
        self.update_iptal_btn.setVisible(False)
        self.update_bar.setVisible(False)
        self._guncelleme_durum_yaz(mesaj)

    def _guncelleme_iptal(self):
        if self._guncelleme_isci is not None:
            self._guncelleme_isci.iptal_et()
            # The download loop sees cancellation at the next chunk; the worker signal
            # returns before sending, so we shut the thread down here —
            # otherwise cleanup never runs and buttons lock permanently.
            if self._guncelleme_thread is not None:
                self._guncelleme_thread.quit()
        self.update_iptal_btn.setVisible(False)
        self.update_bar.setVisible(False)
        self.update_indir_btn.setVisible(True)
        if self._guncelleme_info is not None:
            boyut = max(1, round(self._guncelleme_info.size / (1024 * 1024)))
            self._guncelleme_durum_yaz(
                t("Yeni sürüm {version} hazır ({boyut} MB). ", version=self._guncelleme_info.version, boyut=boyut)
                + t("İndirmek için “İndir ve kur” düğmesini kullanın."))

    def _guncelleme_durum_yaz(self, metin):
        self.update_durum.setText(metin)

    def _guncelleme_sifirla(self):
        """Return the update row to its initial state on lock/exit."""
        self._guncelleme_info = None
        if self._guncelleme_yapilabilir():
            self.update_durum.setText(t("Sürüm {__version__} kurulu.", __version__=__version__))
            self.update_denetle_btn.setVisible(True)
            self.update_denetle_btn.setEnabled(True)
        self.update_indir_btn.setVisible(False)
        self.update_iptal_btn.setVisible(False)
        self.update_bar.setVisible(False)

    # -- kurulum --
    def _kasa_ac(self):
        from .startup import prepare_connection
        self.con = prepare_connection(self.kasa_yolu, self._yedek_dizin())

    def _arayuz(self):
        kok = QWidget()
        kok.setObjectName("kok")
        self.setCentralWidget(kok)
        dis = QHBoxLayout(kok)
        dis.setContentsMargins(0, 0, 0, 0)
        dis.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        self._rail_width = 250
        rail.setFixedWidth(self._rail_width)
        side = QVBoxLayout(rail)
        side.setContentsMargins(12, 16, 12, 14)
        side.setSpacing(2)
        self.rail = rail
        self._collapsed = False
        self.rail_brand = QWidget()
        brand_layout = QVBoxLayout(self.rail_brand)
        brand_layout.setContentsMargins(4, 0, 4, 14)
        brand_layout.setSpacing(0)
        brand(brand_layout, size=30)
        side.addWidget(self.rail_brand)
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.nav.setTextElideMode(Qt.ElideRight)
        self.nav.addItems(ekranlar())
        from PySide6.QtCore import QSize
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setItemDelegate(RailDelegate(self, self.nav))
        self._nav_ikonlari()
        self.nav.currentRowChanged.connect(self._ekran)
        side.addWidget(self.nav, 1)
        self.rail_status_card = QFrame()
        self.rail_status_card.setObjectName("railStatusCard")
        status_layout = QVBoxLayout(self.rail_status_card)
        status_layout.setContentsMargins(10, 10, 10, 10)
        status_layout.setSpacing(8)
        self.tarama_pill = label(t("Kasa açık"), "pill")
        self.tarama_pill.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        status_layout.addWidget(self.tarama_pill, 0, Qt.AlignLeft)
        self.tara_btn = QPushButton(t("Şimdi tara"))
        self.tara_btn.setProperty("kucuk", True)
        self.tara_btn.setProperty("birincil", False)
        self.tara_btn.setProperty("ghost", False)
        self.tara_btn.clicked.connect(self._tara_baslat)
        status_layout.addWidget(self.tara_btn)
        self.tema_sec = QComboBox()
        self.tema_sec.setProperty("kucuk", True)
        for caption, value in [(t("Sistem teması"), "sistem"), (t("Açık tema"), "acik"), (t("Koyu tema"), "koyu")]:
            self.tema_sec.addItem(caption, value)
        self.tema_sec.setCurrentIndex(max(0, self.tema_sec.findData(migrate.get_setting(self.con, "tema", "sistem"))))
        self.tema_sec.setAccessibleName(t("Tema"))
        self.tema_sec.currentIndexChanged.connect(lambda _: self._tema_degistir(self.tema_sec.currentData()))
        status_layout.addWidget(self.tema_sec)
        side.addWidget(self.rail_status_card)
        side.addSpacing(8)
        side.addWidget(bolme())
        self.rail_toggle = QPushButton(t("Menüyü daralt"))
        self.rail_toggle.setIcon(theme.symbol_icon("left"))
        self.rail_toggle.setIconSize(QSize(17, 17))
        self.rail_toggle.clicked.connect(self._nav_toggle)
        side.addWidget(self.rail_toggle)
        self.rail_actions = []
        for text, kind, callback in ((t("Çıkış"), "exit", self._cikis),):
            button = QPushButton(text)
            button.setIcon(theme.symbol_icon(kind))
            button.setIconSize(QSize(17, 17))
            button.setToolTip(text)
            button.clicked.connect(callback)
            button.setAccessibleName(text)
            button.setMinimumWidth(0)
            side.addWidget(button)
            self.rail_actions.append((button, text))
        dis.addWidget(rail)
        workspace = QVBoxLayout()
        workspace.setSpacing(0)
        workspace.setContentsMargins(0, 0, 0, 0)

        self.yigin = QStackedWidget()
        self._ekran_ara()
        self._ekran_kaynaklar()
        self._ekran_tarama()
        self._ekran_gecmis()
        self._ekran_ayarlar()
        archive_ui.install(self)
        self._sayfa_kartlari()
        self.workspace = workspace
        govde = QSplitter(Qt.Horizontal)
        govde.addWidget(self.yigin)
        govde.setChildrenCollapsible(False)
        workspace.addWidget(govde, 1)
        self._toolbar()
        dis.addLayout(workspace, 1)
        self._toast = Toast(kok)

        self.preview_dialog = QDialog(self)
        self.preview_dialog.setWindowTitle(t('DeepFind • Belge ön izlemesi'))
        self.preview_dialog.resize(950, 740)
        preview_layout = QVBoxLayout(self.preview_dialog)
        preview_layout.setContentsMargins(16, 16, 16, 16)
        preview_layout.setSpacing(12)
        self.preview_path = QLabel()
        self.preview_path.setWordWrap(True)
        self.preview_path.setTextFormat(Qt.PlainText)
        self.preview_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.preview_path.setProperty("ikincil", True)
        preview_layout.addWidget(self.preview_path)
        tools = QHBoxLayout()
        for caption, callback in [(t('Yolu kopyala'), self._copy_path), (t('Klasörü aç'), self._open_folder),
                                  (t('Dosyayı aç'), self._open_file)]:
            button = QPushButton(caption)
            button.setProperty("kucuk", True)
            if callback == self._open_file:
                button.setProperty("birincil", True)
            button.clicked.connect(callback)
            tools.addWidget(button)
        tools.addStretch(1)
        preview_layout.addLayout(tools)
        meta_tools = QHBoxLayout()
        meta_tools.setSpacing(8)
        self.preview_tag_input = QLineEdit()
        self.preview_tag_input.setPlaceholderText(t("Etiket ekle…"))
        self.preview_tag_btn = QPushButton(t("Etiketle"))
        self.preview_tag_btn.setProperty("kucuk", True)
        self.preview_tag_btn.clicked.connect(self._preview_tag_add)
        self.preview_note_input = QLineEdit()
        self.preview_note_input.setPlaceholderText(t("Belge notu…"))
        self.preview_note_btn = QPushButton(t("Notu kaydet"))
        self.preview_note_btn.setProperty("kucuk", True)
        self.preview_note_btn.clicked.connect(self._preview_note_save)
        meta_tools.addWidget(self.preview_tag_input, 1)
        meta_tools.addWidget(self.preview_tag_btn)
        meta_tools.addWidget(self.preview_note_input, 2)
        meta_tools.addWidget(self.preview_note_btn)
        preview_layout.addLayout(meta_tools)
        gezinme = QHBoxLayout()
        gezinme.setSpacing(8)
        self.preview_once = QPushButton(t("‹ Önceki belge"))
        self.preview_once.setProperty("kucuk", True)
        self.preview_once.setToolTip(t("Arama sonuçlarındaki önceki belge"))
        self.preview_once.clicked.connect(lambda: self._onizleme_komsu(-1))
        self.preview_konum = label("", "ikincil")
        self.preview_konum.setAlignment(Qt.AlignCenter)
        self.preview_sonra = QPushButton(t("Sonraki belge ›"))
        self.preview_sonra.setProperty("kucuk", True)
        self.preview_sonra.setToolTip(t("Arama sonuçlarındaki sonraki belge"))
        self.preview_sonra.clicked.connect(lambda: self._onizleme_komsu(1))
        gezinme.addWidget(self.preview_once)
        gezinme.addWidget(self.preview_konum, 1)
        gezinme.addWidget(self.preview_sonra)
        preview_layout.addLayout(gezinme)
        self.onizleme = Onizleme(self.preview_dialog)
        self.onizleme.setMinimumWidth(320)
        preview_layout.addWidget(self.onizleme, 1)
        self.preview_dialog.finished.connect(lambda _: self.onizleme.temizle())
        self.yigin.setCurrentIndex(0)
        self.nav.setCurrentRow(0)

        self.durum = QStatusBar()
        self.setStatusBar(self.durum)
        self._durum_yaz()
        self._tema_yenile()
        self._kisayollar()

    def _kisayollar(self):
        """Desktop keyboard shortcuts: Ctrl+K/F search, Ctrl+1..6 screens, F5 refresh."""
        self._shortcuts = []
        for combo in ("Ctrl+K", "Ctrl+F"):
            sc = QShortcut(QKeySequence(combo), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(self._arama_odakla)
            self._shortcuts.append(sc)
        for idx in range(len(EKRAN_ANAHTARLARI)):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx + 1}"), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda i=idx: self.nav.setCurrentRow(i))
            self._shortcuts.append(sc)
        sc_f5 = QShortcut(QKeySequence("F5"), self)
        sc_f5.setContext(Qt.WindowShortcut)
        sc_f5.activated.connect(self._aktif_ekrani_yenile)
        self._shortcuts.append(sc_f5)
        sc_qs = QShortcut(QKeySequence("Ctrl+Shift+Space"), self)
        sc_qs.setContext(Qt.WindowShortcut)
        sc_qs.activated.connect(self._hizli_arama_ac)
        self._shortcuts.append(sc_qs)

    def _hizli_arama_ac(self):
        from .quick_search import QuickSearchDialog
        if getattr(self, "_quick_dialog", None) is None:
            self._quick_dialog = QuickSearchDialog(self)
        self._quick_dialog.input.selectAll()
        self._quick_dialog.show()
        self._quick_dialog.raise_()
        self._quick_dialog.activateWindow()
        self._quick_dialog.input.setFocus()

    def _arama_odakla(self):
        self.nav.setCurrentRow(0)
        if getattr(self, "arama_kutu", None) is not None:
            self.arama_kutu.setFocus(Qt.ShortcutFocusReason)
            self.arama_kutu.selectAll()

    def _aktif_ekrani_yenile(self):
        idx = self.yigin.currentIndex()
        if not (0 <= idx < len(EKRAN_ANAHTARLARI)):
            return
        anahtar = EKRAN_ANAHTARLARI[idx]
        if anahtar == "arama":
            self._ara_simdi()
        elif anahtar == "kaynaklar":
            self._kok_tazele()
            self._haric_tazele()
        elif anahtar == "gecmis":
            self._gecmis_tazele()
        elif anahtar == "dosyalar":
            self._files_refresh(reset=True)

    def _toolbar(self):
        """Title strip: compact page title and description only."""
        self.head_bar = sayfa_basi(t("Ara"), t("Dosya adı, içerik ve klasör bağlamıyla arayın."))
        self.workspace.insertWidget(0, self.head_bar)

    def _nav_ikonlari(self):
        from PySide6.QtCore import QSize
        self.nav.setIconSize(QSize(18, 18))
        for i, kind in enumerate(("search", "folder", "scan", "history", "document", "settings")):
            self.nav.item(i).setIcon(theme.symbol_icon(kind))

    def _tema_yenile(self):
        """Refresh code-generated icons when the theme changes."""
        self._nav_ikonlari()
        self.rail_toggle.setIcon(theme.symbol_icon("right" if self._collapsed else "left"))
        for button, _title in self.rail_actions:
            button.setIcon(theme.symbol_icon("exit"))
        if hasattr(self, "onizleme"):
            self.onizleme.yenile()
        if hasattr(self, "secim_gorsel"):
            self.secim_gorsel.yenile()
        if hasattr(self, "csv_btn"):
            self.csv_btn.setIcon(theme.symbol_icon("backup", theme.pal()["marka"]))
        if hasattr(self, "gorunum_btnleri"):
            for mod, ikon in (("kompakt", "compact"), ("satir", "rows"), ("izgara", "grid")):
                btn = self.gorunum_btnleri.get(mod)
                if btn is not None:
                    btn.setIcon(theme.symbol_icon(ikon, theme.pal()["marka"] if btn.isChecked() else theme.pal()["ikincil"]))
        for empty in self.findChildren(EmptyState):
            empty.yenile()
        if hasattr(self, "nav"):
            self.nav.viewport().update()

    def _sayfa_basligi(self, index, baslik, aciklama):
        """Write the tab title to the top strip; the section action bar stays on the page."""
        if index == self.yigin.currentIndex():
            self.head_bar.baslik.setText(baslik)
            self.head_bar.aciklama.setText(aciklama)
            self.head_bar.aciklama.setVisible(bool(aciklama))

    def _toast_goster(self, mesaj):
        if getattr(self, "_toast", None) is not None:
            self._toast.goster(mesaj)

    def _sayfa_kartlari(self):
        """Seat every tab's root layout on a single surface (no card inside a card).

Called both during setup and after `archive_ui.install`;
so it walks every page on the stack."""
        for i in range(self.yigin.count()):
            widget = self.yigin.widget(i)
            if widget is None:
                continue
            layout = widget.layout()
            if layout is None:
                continue
            if widget.objectName() not in ("scanBody", "sayfa"):
                widget.setObjectName("sayfa")
                widget.setAttribute(Qt.WA_StyledBackground, True)
            if widget.property("kenar"):
                continue
            widget.setProperty("kenar", True)
            layout.setContentsMargins(22, 18, 22, 20)
            layout.setSpacing(14)

    def _nav_toggle(self):
        self._collapsed = not self._collapsed
        self.rail.setFixedWidth(86 if self._collapsed else self._rail_width)
        self.rail_brand.setVisible(not self._collapsed)
        if hasattr(self, "rail_status_card"):
            self.rail_status_card.setVisible(not self._collapsed)
        self.rail_toggle.setText("" if self._collapsed else t("Menüyü daralt"))
        self.rail_toggle.setIcon(theme.symbol_icon("right" if self._collapsed else "left"))
        self.rail.layout().setContentsMargins(10 if self._collapsed else 12, 16, 10 if self._collapsed else 12, 14)
        self.rail_toggle.setToolTip(t("Menüyü genişlet") if self._collapsed else t("Menüyü daralt"))
        self.rail_toggle.setStyleSheet("text-align: center; padding: 8px 4px;" if self._collapsed else "")
        for i, title in enumerate(ekranlar()):
            self.nav.item(i).setText("" if self._collapsed else title)
            self.nav.item(i).setToolTip(title)
        for button, title in self.rail_actions:
            button.setText("" if self._collapsed else title)
            button.setStyleSheet("text-align: center; padding: 8px 4px;" if self._collapsed else "")
        self._scan_state(getattr(self, "_scan_status", "idle"))
        self.nav.viewport().update()

    def _load_window_geometry(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1440, 860)
            self._geometry_ready = True
            return
        area = screen.availableGeometry()
        saved = identity.appearance_settings().value("main_geometry")
        if isinstance(saved, QRect) and saved.isValid():
            target = QRect(saved)
        else:
            target = QRect(0, 0, min(1440, int(area.width() * .9)),
                           min(860, int(area.height() * .9)))
            target.moveCenter(area.center())
        target.setWidth(min(max(target.width(), self.minimumWidth()), area.width()))
        target.setHeight(min(max(target.height(), self.minimumHeight()), area.height()))
        if not any(target.intersects(s.availableGeometry()) for s in QApplication.screens()):
            target.moveCenter(area.center())
        else:
            current = next((s.availableGeometry() for s in QApplication.screens()
                            if target.intersects(s.availableGeometry())), area)
            target.moveLeft(max(current.left(), min(target.left(), current.right() - target.width() + 1)))
            target.moveTop(max(current.top(), min(target.top(), current.bottom() - target.height() + 1)))
        self.setGeometry(target)
        self._geometry_ready = True

    def _save_window_geometry(self):
        if self._geometry_ready and not self.isMaximized() and not self.isMinimized():
            identity.appearance_settings().setValue("main_geometry", self.geometry())

    def _open_preview(self,result):
        if self.con is None or self._locked: return
        self._preview_result = result
        self.preview_path.setText(result['path'])
        vurgular = getattr(self, "_sorgu_serbest", "") or result.get("snippet", "")
        self.onizleme.vurgula_ayarla(vurgular)
        if hasattr(self, "preview_note_input"):
            fid = result.get("file_id")
            self.preview_note_input.setText(rank.get_note(self.con, fid) if fid else "")
            self.preview_tag_input.clear()
        self.onizleme.goster(self.con,result,self._sifre)
        self._onizleme_konum()
        self.preview_dialog.show(); self.preview_dialog.raise_()
        self.onizleme.setFocus()

    def _preview_tag_add(self):
        res = getattr(self, "_preview_result", None)
        tag = self.preview_tag_input.text().strip().lower()
        if not res or not res.get("file_id") or not tag or self.con is None:
            return
        try:
            rank.set_tag(self.con, res["file_id"], tag)
            self.preview_tag_input.clear()
            self._toast_goster(t("Etiket eklendi."))
            self._secim_guncelle()
        except Exception:
            self.durum.showMessage(t("Etiket eklenemedi."), 5000)

    def _preview_note_save(self):
        res = getattr(self, "_preview_result", None)
        if not res or not res.get("file_id") or self.con is None:
            return
        try:
            rank.set_note(self.con, res["file_id"], self.preview_note_input.text())
            self._toast_goster(t("Not kaydedildi."))
            self._secim_guncelle()
        except Exception:
            self.durum.showMessage(t("Not kaydedilemedi."), 5000)

    def _onizleme_satir(self):
        """The previewed document's row in the search results (None when absent)."""
        yol = (getattr(self, "_preview_result", None) or {}).get("path")
        if not yol:
            return None
        for satir, sonuc in enumerate(self.sonuclar):
            if sonuc.get("path") == yol:
                return satir
        return None

    def _onizleme_konum(self):
        """Refresh the document position and navigation buttons in the preview window."""
        satir = self._onizleme_satir()
        if satir is None:
            self.preview_konum.setText("")
            self.preview_once.setEnabled(False)
            self.preview_sonra.setEnabled(False)
            return
        self.preview_konum.setText(f"{satir + 1} / {len(self.sonuclar)}")
        self.preview_once.setEnabled(satir > 0)
        self.preview_sonra.setEnabled(satir < len(self.sonuclar) - 1)

    def _onizleme_komsu(self, yon):
        satir = self._onizleme_satir()
        if satir is None:
            return
        hedef = satir + yon
        if not 0 <= hedef < len(self.sonuclar):
            return
        idx = self.sonuc_model.index(hedef, 0)
        self.sonuc_liste.setCurrentIndex(idx)
        self.sonuc_izgara.setCurrentIndex(idx)
        self._secim_guncelle()
        self._sec(self.sonuc_model.index(hedef, 0))

    def _copy_path(self):
        yol = self.preview_path.text().strip()
        if yol:
            QApplication.clipboard().setText(yol)
            self._toast_goster(t("Dosya yolu kopyalandı."))

    def _copy_result_path(self):
        secili = self._secili_dosya()
        if secili is not None and secili.get("path"):
            QApplication.clipboard().setText(secili["path"])
            self._toast_goster(t("Dosya yolu kopyalandı."))

    def _open_result_folder(self):
        from PySide6.QtGui import QDesktopServices
        secili = self._secili_dosya()
        if secili is not None and secili.get("path"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(secili["path"])))

    def _copy_dosya_path(self):
        yol = self.dosya_yol.text().strip()
        if yol:
            QApplication.clipboard().setText(yol)
            self._toast_goster(t("Dosya yolu kopyalandı."))

    def _open_dosya_folder(self):
        from PySide6.QtGui import QDesktopServices
        yol = self.dosya_yol.text().strip()
        if yol:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(yol)))

    def _open_folder(self):
        from PySide6.QtGui import QDesktopServices
        yol = self.preview_path.text().strip()
        if yol:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(yol)))

    def _open_file(self):
        from PySide6.QtGui import QDesktopServices
        yol = self.preview_path.text().strip()
        if yol:
            QDesktopServices.openUrl(QUrl.fromLocalFile(yol))

    def _files_refresh(self,reset=False):
        archive_ui.files_refresh(self,reset)

    def _files_page(self,direction):
        archive_ui.files_page(self,direction)

    def _file_open(self,*args):
        archive_ui.file_open(self,*args)

    def _dosya_ayrinti(self, _idx=None):
        idx = self.file_list.currentIndex()
        satir = self.file_rows[idx.row()] if idx.isValid() and idx.row() < len(self.file_rows) else None
        if satir is None:
            self.dosya_ad.setText(t("Bir kayıt seçin"))
            self.dosya_yol.clear()
            self.dosya_bilgi.clear()
            self.dosya_onizle.setEnabled(False)
            if hasattr(self, "dosya_kopyala"):
                self.dosya_kopyala.setEnabled(False)
            if hasattr(self, "dosya_klasor"):
                self.dosya_klasor.setEnabled(False)
            return
        _fid, yol, ad, _uz, durum, hata, kaynak = satir
        self.dosya_ad.setText(ad)
        self.dosya_yol.setText(yol)
        parca = [archive_ui.status_label(durum)]
        hata_metni = archive_ui.error_label(hata)
        if hata_metni:
            parca.append(hata_metni)
        parca.append(archive_ui.source_label(kaynak))
        self.dosya_bilgi.setText("  •  ".join(parca))
        self.dosya_onizle.setEnabled(True)
        if hasattr(self, "dosya_kopyala"):
            self.dosya_kopyala.setEnabled(bool(yol))
        if hasattr(self, "dosya_klasor"):
            self.dosya_klasor.setEnabled(bool(yol))

    def _coverage_report(self):
        if self.con is None: return
        dialog=QDialog(self); dialog.setWindowTitle(t('DeepFind • İndeks kapsamı')); dialog.resize(850,600)
        layout=QVBoxLayout(dialog); text=QPlainTextEdit(); text.setReadOnly(True); layout.addWidget(text)
        more=QPushButton(t('Sonraki hatalar')); layout.addWidget(more)
        state={'offset':0,'generation':self._job_generation}
        def load():
            offset=state['offset']; text.appendPlainText(t('Kapsam raporu yükleniyor…'))
            def operation(con):
                return con.execute('SELECT path,error_code FROM scan_errors ORDER BY run_id DESC,path LIMIT 101 OFFSET ?',(offset,)).fetchall(),con.execute('SELECT index_status,count(*) FROM files GROUP BY index_status').fetchall()
            def ready(value):
                if not dialog.isVisible(): return
                rows,counts=value
                if offset==0: text.setPlainText('\n'.join(f'{archive_ui.status_label(s)}: {n}' for s,n in counts)+'\n\n'+t('Erişim hataları:'))
                text.appendPlainText('\n'.join(f'{path} • {code}' for path,code in rows[:100]) or t('Kayıtlı erişim hatası yok.'))
                state['offset']+=min(100,len(rows)); more.setEnabled(len(rows)>100)
            archive_ui.job(self,'coverage_report',operation,ready)
        more.clicked.connect(load); dialog.show(); load()

    def _search_next(self):
        if self._sonuc_devami:
            self._search_offset=self._ilerleme
            self._ara_simdi(reset=False)

    def _search_previous(self):
        if self._search_offset > 0:
            self._search_offset = max(0, self._search_offset - SEARCH_PAGE_SIZE)
            self._ara_simdi(reset=False)

    def _zayif_ac(self):
        if self._sonuc_gizlenen>0 and not self._zayif_goster:
            self._zayif_goster=True
            self._search_offset=self._ilerleme
            self._ara_simdi(reset=False)





    def _kisaltmalar(self):
        self.hareketsizlik = QTimer(self)
        self.hareketsizlik.timeout.connect(self._hareket_kontrol)
        self.hareketsizlik.start(60_000)
        self._son_hareket = dt.datetime.now()
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, _o, ev):
        from PySide6.QtCore import QEvent
        try:
            import shiboken6
            if not shiboken6.isValid(_o):
                return False
        except Exception:
            pass
        if ev.type() == QEvent.Resize and _o is getattr(self, "source_split", None):
            try:
                QTimer.singleShot(0, self._source_layout)
            except RuntimeError:
                pass
        if _o in (getattr(self, "sources_page", None), getattr(self, "kok_liste", None)):
            if ev.type() == QEvent.DragEnter:
                mime = ev.mimeData()
                if mime and mime.hasUrls() and any(
                    u.isLocalFile() and os.path.isdir(u.toLocalFile()) for u in mime.urls()
                ):
                    ev.acceptProposedAction()
                    return True
            elif ev.type() == QEvent.Drop:
                mime = ev.mimeData()
                dirs = [u.toLocalFile() for u in (mime.urls() if mime else ())
                        if u.isLocalFile() and os.path.isdir(u.toLocalFile())]
                if dirs:
                    ev.acceptProposedAction()
                    self._kok_klasorler_ekle(dirs)
                    return True
        if ev.type() in (QEvent.MouseMove, QEvent.KeyPress, QEvent.MouseButtonPress):
            self._son_hareket = dt.datetime.now()
        return super().eventFilter(_o, ev)

    def _hareket_kontrol(self):
        # Kilit kaldirildi: hareketsizlik izlenir ama kasa acik kalir.
        return

    # -- arama ekrani: tek yuzey uzerinde uc bolme (filtreler | sonuclar | secili evrak) --
    def _ekran_ara(self):
        w = QWidget()
        k = QVBoxLayout(w)
        k.setContentsMargins(22, 18, 22, 20)
        k.setSpacing(14)
        # Thumbnail loaders: refreshed per search (see _thumblari_baslat).
        self._thumb_loader = None
        self._buyuk_loader = None
        self._dosya_thumb_loader = None
        self._thumb_items = {}
        self._buyuk_path = None
        self._buyuk_pixmap = None
        self._sorgu_alanlari = set()   # fields established by the query (M5)

        self.search_bar = QWidget()
        ust = QHBoxLayout(self.search_bar)
        ust.setContentsMargins(0, 0, 0, 0)
        ust.setSpacing(10)
        self.arama_kutu = QLineEdit()
        self.arama_kutu.setObjectName("search")
        self.arama_kutu.setAccessibleName("Belge arama")
        self.arama_kutu.setPlaceholderText(t("Aradığınız içeriği tarif edin… Örneğin: makinelerin bakım sözleşmeleri"))
        self.arama_kutu.setToolTip(t("Alan sözdizimi: ") + sorgu.YARDIM
                                   + t("\nAlan dışı sözcükler içerik aramasına girer."))
        self.arama_kutu.setClearButtonEnabled(True)
        self.arama_kutu.returnPressed.connect(self._ara_simdi)
        ust.addWidget(self.arama_kutu, 1)
        search = QPushButton(t("Ara"))
        search.setProperty("birincil", True)
        search.setMinimumHeight(44)
        search.clicked.connect(lambda: self._ara_simdi())
        ust.addWidget(search)
        self.identifier_search = QPushButton(t("Belge numarası…"))
        self.identifier_search.setMinimumHeight(44)
        self.identifier_search.clicked.connect(self._belge_numarasi_ara)
        ust.addWidget(self.identifier_search)
        k.addWidget(self.search_bar)
        # Inline query validation (docspell pattern): cursor shown on the faulty field.
        self.sorgu_uyari = QLabel("")
        self.sorgu_uyari.setObjectName("sorguUyari")
        self.sorgu_uyari.setProperty("hata", True)
        self.sorgu_uyari.setTextFormat(Qt.PlainText)
        self.sorgu_uyari.setWordWrap(True)
        self.sorgu_uyari.setAccessibleName(t("Sorgu doğrulama uyarısı"))
        from PySide6.QtGui import QFont
        self.sorgu_uyari.setFont(QFont("Cascadia Mono", 9))
        self.sorgu_uyari.hide()
        k.addWidget(self.sorgu_uyari)
        self.search_progress = QProgressBar()
        self.search_progress.setRange(0, 0)
        self.search_progress.setTextVisible(False)
        self.search_progress.hide()
        k.addWidget(self.search_progress)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self._ara_simdi)
        self.arama_kutu.textChanged.connect(lambda _t: self._debounce.start())

        # -- yatay filtre şeridi (Maket 1: Odaklı Çalışma Alanı) --
        filter_bar = QFrame()
        filter_bar.setObjectName("filterBar")
        fb_outer = QVBoxLayout(filter_bar)
        fb_outer.setContentsMargins(12, 9, 12, 9)
        fb_outer.setSpacing(7)
        fb_row = QHBoxLayout()
        fb_row.setContentsMargins(0, 0, 0, 0)
        fb_row.setSpacing(8)
        self.yil_filtre = QLineEdit()
        self.yil_filtre.setPlaceholderText(t("Yıl (ör. 2024 veya 2024-2026)"))
        self.yil_filtre.setMaximumWidth(165)
        self.tur_filtre = QComboBox()
        self.tur_filtre.addItems([t("tümü"), *scan_mod.TUM_TURLER])
        self.tur_filtre.setMinimumWidth(100)
        self.sirket_filtre = QLineEdit()
        self.sirket_filtre.setPlaceholderText(t("Şirket veya klasör"))
        self.etiket_filtre = QLineEdit()
        self.etiket_filtre.setPlaceholderText(t("Etiket (ör. vergi, -taslak)"))
        fb_row.addWidget(self.yil_filtre)
        fb_row.addWidget(self.tur_filtre)
        fb_row.addWidget(self.sirket_filtre, 1)
        fb_row.addWidget(self.etiket_filtre, 1)
        fb_row.addWidget(ayrac_d())
        self.kayitli_liste = QComboBox()
        self.kayitli_liste.setPlaceholderText(t("Kayıtlı arama"))
        self.kayitli_liste.setMinimumWidth(135)
        self.kayitli_liste.activated.connect(self._kayitli_calistir)
        fb_row.addWidget(self.kayitli_liste)
        self.kaydet_btn = QPushButton(t("Kaydet"))
        self.kaydet_btn.setProperty("kucuk", True)
        self.kaydet_btn.clicked.connect(self._arama_kaydet)
        fb_row.addWidget(self.kaydet_btn)
        self.kayit_sil_btn = QPushButton(t("Sil"))
        self.kayit_sil_btn.setProperty("kucuk", True)
        self.kayit_sil_btn.clicked.connect(self._kayitli_sil)
        fb_row.addWidget(self.kayit_sil_btn)
        fb_outer.addLayout(fb_row)
        self.yil_filtre.textChanged.connect(lambda _t: self._ara_simdi())
        self.tur_filtre.currentTextChanged.connect(lambda _t: self._ara_simdi())
        self.sirket_filtre.textChanged.connect(lambda _t: self._ara_simdi())
        self.etiket_filtre.textChanged.connect(lambda _t: self._ara_simdi())
        # Aktif filtre çipleri satırı: filtre_cipleri yalnız Cip widget'ları içerir.
        self.filtre_cip_satir = QWidget()
        cip_satir = QHBoxLayout(self.filtre_cip_satir)
        cip_satir.setContentsMargins(0, 0, 0, 0)
        cip_satir.setSpacing(6)
        self.filtre_sayi = sayac("")
        self.filtre_sayi.hide()
        cip_satir.addWidget(self.filtre_sayi)
        self.filtre_cipleri = QHBoxLayout()
        self.filtre_cipleri.setContentsMargins(0, 0, 0, 0)
        self.filtre_cipleri.setSpacing(6)
        cip_satir.addLayout(self.filtre_cipleri)
        self.filtre_sifirla = QPushButton(t("Filtreleri sıfırla"))
        self.filtre_sifirla.setProperty("kucuk", True)
        self.filtre_sifirla.setProperty("ghost", True)
        self.filtre_sifirla.setToolTip(t("Tüm arama filtrelerini temizler"))
        self.filtre_sifirla.clicked.connect(lambda: self._filtre_temizle())
        self.filtre_sifirla.hide()
        cip_satir.addWidget(self.filtre_sifirla)
        cip_satir.addStretch(1)
        fb_outer.addWidget(self.filtre_cip_satir)
        k.addWidget(filter_bar)

        yuzey = QFrame()
        yuzey.setObjectName("card")
        yuzey_layout = QHBoxLayout(yuzey)
        yuzey_layout.setContentsMargins(0, 0, 0, 0)
        yuzey_layout.setSpacing(0)
        islik = QSplitter(Qt.Horizontal)
        islik.setChildrenCollapsible(False)

        # -- sonuc sutunu --
        orta = QWidget()
        ok = QVBoxLayout(orta)
        ok.setContentsMargins(16, 14, 16, 14)
        ok.setSpacing(10)
        bas = QHBoxLayout()
        bas.setSpacing(9)
        bas.addWidget(bolum(t("Sonuçlar")))
        self.sonuc_sayi = sayac("")
        self.sonuc_sayi.hide()
        bas.addWidget(self.sonuc_sayi)
        bas.addStretch(1)
        # View mode (segmented view-switch control).
        seg = QFrame()
        seg.setObjectName("segmented")
        seg_row = QHBoxLayout(seg)
        seg_row.setContentsMargins(3, 3, 3, 3)
        seg_row.setSpacing(2)
        self.gorunum_btnleri = {}
        for etiket, mod, ikon in ((t("Kompakt"), "kompakt", "compact"),
                                  (t("Satırlar"), "satir", "rows"),
                                  (t("Izgara"), "izgara", "grid")):
            dugme = QPushButton()
            dugme.setCheckable(True)
            dugme.setIcon(theme.symbol_icon(ikon))
            dugme.setIconSize(QSize(15, 15))
            dugme.setFixedSize(32, 28)
            dugme.setProperty("segment", True)
            dugme.setToolTip(t("{etiket} görünüm", etiket=etiket))
            dugme.setAccessibleName(t("{etiket} görünüm", etiket=etiket))
            dugme.clicked.connect(lambda _c=False, m=mod: self._gorunum_ayarla(m))
            self.gorunum_btnleri[mod] = dugme
            seg_row.addWidget(dugme)
        bas.addWidget(seg)
        # Visible fields (paperless "Show" menu pattern).
        self.goster_btn = QPushButton(t("Göster"))
        self.goster_btn.setProperty("kucuk", True)
        self.goster_btn.setToolTip(t("Satırlarda hangi bilgiler görünsün"))
        self.goster_menu = QMenu(self.goster_btn)
        self.goster_btn.setMenu(self.goster_menu)
        bas.addWidget(self.goster_btn)
        self.csv_btn = QPushButton(t("CSV indir"))
        self.csv_btn.setProperty("ghost", True)
        self.csv_btn.setProperty("kucuk", True)
        self.csv_btn.clicked.connect(self._sonuc_csv)
        bas.addWidget(self.csv_btn)
        ok.addLayout(bas)
        # Bulk action bar: selection controls + bulk tags/CSV.
        self.toplu_bar = QWidget()
        toplu = QHBoxLayout(self.toplu_bar)
        toplu.setContentsMargins(0, 0, 0, 0)
        toplu.setSpacing(4)
        self.secim_btnleri = []
        for etiket, adet, ipucu in ((t("Hiçbiri"), 0, t("Seçimi temizle")),
                                    (t("Sayfa"), 50, t("İlk 50 sonucu seç")),
                                    (t("Tümü"), -1, t("Tüm sonuçları seç"))):
            dugme = QPushButton(etiket)
            dugme.setProperty("kucuk", True)
            dugme.setProperty("dar", True)
            dugme.setToolTip(ipucu)
            dugme.clicked.connect(lambda _c=False, n=adet: self._secim_ayarla(n))
            toplu.addWidget(dugme)
            self.secim_btnleri.append(dugme)
        self.secim_sayac = sayac("")
        toplu.addWidget(self.secim_sayac)
        toplu.addStretch(1)
        self.toplu_etiket_btn = QPushButton(t("Etiketle"))
        self.toplu_etiket_btn.setProperty("kucuk", True)
        self.toplu_etiket_btn.setProperty("dar", True)
        self.toplu_etiket_btn.setToolTip(t("Seçili belgelere tek işlemde etiket ekle"))
        self.toplu_etiket_btn.clicked.connect(lambda: self._toplu_etiket())
        toplu.addWidget(self.toplu_etiket_btn)
        self.toplu_etiket_sil_btn = QPushButton(t("Etiketi kaldır"))
        self.toplu_etiket_sil_btn.setProperty("kucuk", True)
        self.toplu_etiket_sil_btn.setProperty("dar", True)
        self.toplu_etiket_sil_btn.setToolTip(t("Seçili belgelerden etiketi tek işlemde kaldır"))
        self.toplu_etiket_sil_btn.clicked.connect(lambda: self._toplu_etiket(kaldir=True))
        toplu.addWidget(self.toplu_etiket_sil_btn)
        self.toplu_csv_btn = QPushButton(t("Seçimi CSV"))
        self.toplu_csv_btn.setProperty("kucuk", True)
        self.toplu_csv_btn.setProperty("dar", True)
        self.toplu_csv_btn.setToolTip(t("Yalnız seçili sonuçları CSV olarak indir"))
        self.toplu_csv_btn.clicked.connect(self._toplu_csv)
        toplu.addWidget(self.toplu_csv_btn)
        self.toplu_bar.hide()
        ok.addWidget(self.toplu_bar)
        self.sonuc_model = QStandardItemModel()
        self.sonuc_liste = QListView()
        self.sonuc_liste.setObjectName("cardList")
        self.sonuc_liste.setItemDelegate(CardDelegate(self.sonuc_liste, thumb=True))
        self.sonuc_liste.setModel(self.sonuc_model)
        self.sonuc_liste.setSpacing(2)
        self.sonuc_liste.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.sonuc_liste.clicked.connect(self._secim_guncelle)
        self.sonuc_liste.activated.connect(self._sec)
        self.sonuc_izgara = QListView()
        self.sonuc_izgara.setObjectName("gridList")
        self.sonuc_izgara.setViewMode(QListView.IconMode)
        self.sonuc_izgara.setResizeMode(QListView.Adjust)
        self.sonuc_izgara.setWrapping(True)
        self.sonuc_izgara.setMovement(QListView.Static)
        self.sonuc_izgara.setGridSize(QSize(184, 220))
        self.sonuc_izgara.setItemDelegate(GridDelegate(self.sonuc_izgara))
        self.sonuc_izgara.setModel(self.sonuc_model)
        self.sonuc_izgara.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.sonuc_izgara.clicked.connect(self._secim_guncelle)
        self.sonuc_izgara.activated.connect(self._sec)
        for gorunum in (self.sonuc_liste, self.sonuc_izgara):
            gorunum.selectionModel().selectionChanged.connect(
                lambda *_a: self._secim_guncelle_bulk())
            ui_actions.attach_result_menu(self, gorunum)
        self.sonuc_panel = QStackedWidget()
        self.sonuc_panel.addWidget(self.sonuc_liste)   # 0: row/compact
        self.sonuc_panel.addWidget(self.sonuc_izgara)  # 1: grid
        self.search_empty = EmptyState(t("Aradığınız belgeye ulaşın"), t("Dosya adı veya içerikte geçen birkaç kelime yazın.\nSonuçlar burada listelenir."))
        self.sonuc_panel.addWidget(self.search_empty)  # 2: empty state
        self._bos_index = 2
        self.sonuc_panel.setCurrentIndex(self._bos_index)
        ok.addWidget(self.sonuc_panel, 1)
        self.oneri = QLabel("")
        self.oneri.setProperty("ikincil", True)
        self.oneri.setWordWrap(True)
        ok.addWidget(self.oneri)
        self.search_more = QPushButton(t("Sonraki sonuçlar"))
        self.search_more.setProperty("kucuk", True)
        self.search_more.clicked.connect(self._search_next)
        self.search_more.hide()
        self.search_previous = QPushButton(t("Önceki sonuçlar"))
        self.search_previous.setProperty("kucuk", True)
        self.search_previous.clicked.connect(self._search_previous)
        self.search_previous.hide()
        self.zayif_btn = QPushButton(t("Zayıf eşleşmeleri göster"))
        self.zayif_btn.setProperty("kucuk", True)
        self.zayif_btn.clicked.connect(self._zayif_ac)
        self.zayif_btn.hide()
        search_pages = QHBoxLayout()
        search_pages.addStretch(1)
        search_pages.addWidget(self.search_previous)
        search_pages.addWidget(self.search_more)
        ok.addLayout(search_pages)
        ok.addWidget(self.zayif_btn)
        islik.addWidget(orta)

        # -- secili evrak sutunu --
        ayrinti = QWidget()
        al = QVBoxLayout(ayrinti)
        al.setContentsMargins(16, 14, 16, 16)
        al.setSpacing(10)
        al.addWidget(bolum(t("Seçili evrak")))
        self.secim_gorsel = GorselKutusu(minimum=(140, 140), maximum_height=340)
        self.secim_gorsel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        al.addWidget(self.secim_gorsel)
        self.secim_ad = label(t("Henüz seçim yok"), "subheading")
        self.secim_ad.setWordWrap(True)
        al.addWidget(self.secim_ad)
        self.secim_yol = label("", "ikincil")
        self.secim_yol.setTextFormat(Qt.PlainText)
        self.secim_yol.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.secim_yol.setWordWrap(True)
        al.addWidget(self.secim_yol)
        self.secim_pasaj_kart = QFrame()
        self.secim_pasaj_kart.setObjectName("subCard")
        pasaj_l = QVBoxLayout(self.secim_pasaj_kart)
        pasaj_l.setContentsMargins(10, 8, 10, 8)
        pasaj_l.setSpacing(3)
        pasaj_l.addWidget(label(t("Eşleşen pasaj"), "eyebrow"))
        self.secim_pasaj = label("", "ikincil")
        self.secim_pasaj.setWordWrap(True)
        self.secim_pasaj.setTextFormat(Qt.PlainText)
        pasaj_l.addWidget(self.secim_pasaj)
        self.secim_pasaj_kart.hide()
        al.addWidget(self.secim_pasaj_kart)
        al.addWidget(bolme())
        self.secim_tur = label("", "ikincil")
        self.secim_tur.setWordWrap(True)
        al.addWidget(self.secim_tur)
        self.secim_etiket = label("", "ikincil")
        self.secim_etiket.setWordWrap(True)
        al.addWidget(self.secim_etiket)
        self.secim_onizle = QPushButton(t("Ön izle"))
        self.secim_onizle.setProperty("birincil", True)
        self.secim_onizle.clicked.connect(lambda: self._sec(self._aktif_gosterim().currentIndex()))
        al.addWidget(self.secim_onizle)
        secim_eylem = QHBoxLayout()
        secim_eylem.setSpacing(8)
        self.secim_kopyala = QPushButton(t("Yol kopyala"))
        self.secim_kopyala.clicked.connect(self._copy_result_path)
        self.secim_klasor = QPushButton(t("Klasörü aç"))
        self.secim_klasor.clicked.connect(self._open_result_folder)
        secim_eylem.addWidget(self.secim_kopyala)
        secim_eylem.addWidget(self.secim_klasor)
        al.addLayout(secim_eylem)
        self.secim_benzer = QPushButton(t("Benzer belgeler"))
        self.secim_benzer.setProperty("kucuk", True)
        self.secim_benzer.setEnabled(False)
        self.secim_benzer.clicked.connect(self._benzer_belgeler_bul)
        al.addWidget(self.secim_benzer)
        al.addSpacing(4)
        al.addWidget(bolme())
        al.addSpacing(2)
        al.addWidget(bolum(t("Etiket")))
        self.etiket_yaz = QLineEdit()
        self.etiket_yaz.setPlaceholderText(t("Seçili sonuca etiket"))
        al.addWidget(self.etiket_yaz)
        etiket_satir = QHBoxLayout()
        etiket_satir.setSpacing(8)
        self.etiket_ekle_btn = QPushButton(t("Etiketle"))
        self.etiket_ekle_btn.setProperty("kucuk", True)
        self.etiket_ekle_btn.clicked.connect(self._etiket_ekle)
        etiket_satir.addWidget(self.etiket_ekle_btn)
        self.etiket_sil_btn = QPushButton(t("Etiketi kaldır"))
        self.etiket_sil_btn.setProperty("kucuk", True)
        self.etiket_sil_btn.clicked.connect(self._etiket_sil)
        etiket_satir.addWidget(self.etiket_sil_btn)
        etiket_satir.addStretch(1)
        al.addLayout(etiket_satir)
        al.addSpacing(4)
        al.addWidget(bolme())
        al.addSpacing(2)
        al.addWidget(bolum(t("Belge notu")))
        self.not_yaz = QLineEdit()
        self.not_yaz.setPlaceholderText(t("Bu belge için kısa not…"))
        self.not_kaydet_btn = QPushButton(t("Notu kaydet"))
        self.not_kaydet_btn.setProperty("kucuk", True)
        self.not_kaydet_btn.clicked.connect(self._not_kaydet)
        not_satir = QHBoxLayout()
        not_satir.setSpacing(6)
        not_satir.addWidget(self.not_yaz, 1)
        not_satir.addWidget(self.not_kaydet_btn)
        al.addLayout(not_satir)
        al.addStretch(1)
        ayrinti_kaydir = QScrollArea()
        ayrinti_kaydir.setWidgetResizable(True)
        ayrinti_kaydir.setFrameShape(QScrollArea.NoFrame)
        ayrinti_kaydir.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ayrinti_kaydir.setWidget(ayrinti)
        islik.addWidget(ayrinti_kaydir)
        islik.setStretchFactor(0, 3)
        islik.setStretchFactor(1, 2)
        islik.setSizes([580, 340])
        self.arama_islik = islik
        yuzey_layout.addWidget(islik)
        k.addWidget(yuzey, 1)
        self._secim_guncelle()
        self._gorunum = "satir"
        self._gorunum_uygula()
        self._goster_menu_tazele()
        self._filtre_cipleri()
        self.yigin.addWidget(w)

    def _secim_guncelle(self, _idx=None):
        secili = self._secili_dosya()
        if secili is None or self.con is None:
            self.secim_gorsel.setMinimumHeight(96)
            self.secim_gorsel.setMaximumHeight(120)
            self.secim_ad.setText(t("Henüz seçim yok"))
            self.secim_yol.clear()
            self.secim_tur.clear()
            self.secim_etiket.clear()
            self.secim_onizle.setEnabled(False)
            self.secim_kopyala.setEnabled(False)
            if hasattr(self, "secim_klasor"):
                self.secim_klasor.setEnabled(False)
            if hasattr(self, "secim_benzer"):
                self.secim_benzer.setEnabled(False)
            if hasattr(self, "secim_pasaj_kart"):
                self.secim_pasaj.clear()
                self.secim_pasaj_kart.hide()
            if hasattr(self, "not_yaz"):
                self.not_yaz.clear()
                self.not_yaz.setEnabled(False)
                self.not_kaydet_btn.setEnabled(False)
            self._buyuk_gorsel_yukle(None)
            return
        self.secim_gorsel.setMinimumHeight(140)
        self.secim_gorsel.setMaximumHeight(200)
        try:
            etiketler = rank.file_tags(self.con, secili["file_id"])
        except Exception:
            etiketler = []
        self.secim_ad.setText(secili.get("name", ""))
        self.secim_yol.setText(secili.get("path", ""))
        if hasattr(self, "secim_pasaj_kart"):
            ham_pasaj = str(secili.get("snippet") or "")
            temiz_pasaj = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", ham_pasaj)).strip()
            if temiz_pasaj:
                if len(temiz_pasaj) > 260:
                    temiz_pasaj = temiz_pasaj[:257].rstrip() + "…"
                self.secim_pasaj.setText(temiz_pasaj)
                self.secim_pasaj_kart.show()
            else:
                self.secim_pasaj.clear()
                self.secim_pasaj_kart.hide()
        tur = secili.get("ext", "").lstrip(".").upper()
        konum = self._sonuc_konumu(secili)
        self.secim_tur.setText(t("Tür: {tur}", tur=tur) + (f" • {konum}" if konum else ""))
        self.secim_etiket.setText(
            t("Etiket: {etiketler}", etiketler=", ".join(etiketler)) if etiketler else t("Etiket yok"))
        self.secim_onizle.setEnabled(True)
        self.secim_kopyala.setEnabled(True)
        if hasattr(self, "secim_klasor"):
            self.secim_klasor.setEnabled(True)
        if hasattr(self, "secim_benzer"):
            self.secim_benzer.setEnabled(bool(secili.get("file_id")))
        if hasattr(self, "not_yaz"):
            fid = secili.get("file_id")
            self.not_yaz.setEnabled(bool(fid))
            self.not_kaydet_btn.setEnabled(bool(fid))
            self.not_yaz.setText(rank.get_note(self.con, fid) if fid else "")
        self._buyuk_gorsel_yukle(secili.get("path"))

    # -- multi-select and bulk actions --

    def _secim_satirlari(self):
        """Selected row numbers in the active view."""
        secim = self._aktif_gosterim().selectionModel()
        return {i.row() for i in secim.selectedIndexes() if i.isValid()}

    def _secili_idler(self):
        """The selected results' file_ids (ordered by row)."""
        return [self.sonuclar[s]["file_id"] for s in sorted(self._secim_satirlari())
                if 0 <= s < len(self.sonuclar)]

    def _secim_ayarla(self, adet):
        """Selection control: 0 clears, positive selects the first n results, -1 selects all."""
        gorunum = self._aktif_gosterim()
        model = self.sonuc_model
        secim = gorunum.selectionModel()
        secim.clearSelection()
        if adet != 0 and model.rowCount() > 0:
            son = model.rowCount() if adet < 0 else min(model.rowCount(), adet)
            blok = QItemSelection(model.index(0, 0), model.index(son - 1, 0))
            secim.select(blok, QItemSelectionModel.ClearAndSelect)
        self._secim_guncelle_bulk()

    def _secim_guncelle_bulk(self):
        """Refresh the bulk action bar and the single-document panel from the selection."""
        adet = len(self._secim_satirlari())
        self.secim_sayac.setText(t("{adet} seçili", adet=adet) if adet else "")
        self.secim_sayac.setVisible(bool(adet))
        for dugme in (self.toplu_etiket_btn, self.toplu_etiket_sil_btn, self.toplu_csv_btn):
            dugme.setEnabled(bool(adet))
        self.toplu_bar.setVisible(bool(self.sonuclar))
        if self.sonuclar:
            self._secim_guncelle()

    def _toplu_etiket(self, kaldir=False):
        """Add/remove tags on the selected documents in one transaction (rolled back on error)."""
        from PySide6.QtWidgets import QInputDialog
        idler = self._secili_idler()
        if not idler:
            self.durum.showMessage(t("Önce sonuç seçin."))
            return
        etiket, tamam = QInputDialog.getText(
            self, t("Etiketi kaldır") if kaldir else t("Etiketle"),
            t("{n} belge için etiket adı:", n=len(idler)))
        etiket = (etiket or "").strip().lower()
        if not tamam or not etiket:
            return

        def islem(con):
            return rank.tags_many(con, idler, etiket, remove=kaldir)

        def bitti(sayi):
            self._toast_goster(t("{sayi} belge için '{etiket}' etiketi ", sayi=sayi, etiket=etiket)
                               + (t("kaldırıldı.") if kaldir else t("eklendi.")))
            self._ara_simdi()

        def hata(mesaj):
            QMessageBox.warning(self, t("Etiket"), t("Toplu işlem geri alındı: {mesaj}", mesaj=mesaj))

        archive_ui.job(self, "toplu_etiket", islem, bitti, writable=True, failed=hata)

    def _toplu_csv(self):
        """Download only the selected results as CSV."""
        secilenler = [self.sonuclar[s] for s in sorted(self._secim_satirlari())
                      if 0 <= s < len(self.sonuclar)]
        if not secilenler:
            QMessageBox.information(self, "CSV", t("Önce sonuç seçin."))
            return
        yol, _ = QFileDialog.getSaveFileName(self, t("Seçimi indir"), "secili-sonuclar.csv",
                                             "CSV (*.csv)")
        if not yol:
            return
        try:
            from pathlib import Path
            Path(yol).write_bytes(rank.results_csv(self.con, secilenler).encode("utf-8-sig"))
        except OSError as e:
            QMessageBox.warning(self, "CSV", t("Yazılamadı: {e}", e=e))
            return
        QMessageBox.information(self, "CSV", f"{len(secilenler)} seçili sonuç kaydedildi.")

    # -- thumbnails --

    def _thread_izle(self, thread):
        if thread is None:
            return
        if not hasattr(self, "_durdurulan_threadler"):
            self._durdurulan_threadler = []
        if thread.isRunning() and thread not in self._durdurulan_threadler:
            self._durdurulan_threadler.append(thread)
            def _temizle(t_ref=thread):
                if t_ref in self._durdurulan_threadler:
                    self._durdurulan_threadler.remove(t_ref)
                t_ref.deleteLater()
            thread.finished.connect(_temizle)

    def _thumblari_durdur(self):
        """Stop the running thumbnail loaders (search/lock transitions)."""
        for ad in ("_thumb_loader", "_buyuk_loader", "_dosya_thumb_loader"):
            yukleyici = getattr(self, ad, None)
            if yukleyici is not None:
                yukleyici.durdur()
                if not yukleyici.wait(3000):
                    self._thread_izle(yukleyici)
                setattr(self, ad, None)

    # -- filter chips --

    ALANLAR = ("yol", "tur", "ozet", "etiket")
    GORUNUMLER = ("kompakt", "satir", "izgara")

    def _filtre_degerleri(self):
        """(tag, value, clear-function) triples — only non-empty ones become chips."""
        return (
            (t("Yıl"), self.yil_filtre.text().strip(), self.yil_filtre.clear),
            (t("Tür"), "" if self.tur_filtre.currentText() == t("tümü") else self.tur_filtre.currentText(),
             lambda: self.tur_filtre.setCurrentIndex(max(0, self.tur_filtre.findText(t("tümü"))))),
            (t("Klasör"), self.sirket_filtre.text().strip(), self.sirket_filtre.clear),
            ("Etiket", self.etiket_filtre.text().strip(), self.etiket_filtre.clear),
        )

    def _filtre_cipleri(self):
        """Show the active filters as removable chips; counter and reset."""
        while self.filtre_cipleri.count():
            oge = self.filtre_cipleri.takeAt(0)
            widget = oge.widget()
            if widget is not None:
                # deleteLater alone is not enough: even after the widget leaves the layout,
                # stays visible; first hidden, then detached from its parent.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        aktif = 0
        for etiket, deger, temizle in self._filtre_degerleri():
            if not deger:
                continue
            aktif += 1
            cip = Cip(f"{etiket}: {deger}")
            cip.silindi.connect(temizle)
            cip.silindi.connect(self._ara_simdi)
            self.filtre_cipleri.addWidget(cip)
        self.filtre_sayi.setText(str(aktif))
        self.filtre_sayi.setVisible(bool(aktif))
        self.filtre_sifirla.setVisible(bool(aktif))

    def _filtre_temizle(self):
        """Clear all search filters and refresh the search."""
        self.yil_filtre.clear()
        self.tur_filtre.setCurrentIndex(max(0, self.tur_filtre.findText(t("tümü"))))
        self.sirket_filtre.clear()
        self.etiket_filtre.clear()
        self._sorgu_alanlari = set()
        self._ara_simdi()

    # -- view modes and visible fields --

    def _alanlar(self):
        """Fields shown in rows (all when unset; name only when empty)."""
        varsayilan = ",".join(self.ALANLAR)
        ham = (migrate.get_setting(self.con, "goster_alanlari", varsayilan)
               if self.con is not None else varsayilan)
        return {a for a in ham.split(",") if a}

    def _goster_menu_tazele(self):
        """Build the visible-fields menu from the current selection."""
        self.goster_menu.clear()
        alanlar = self._alanlar()
        for etiket, anahtar in (("Yol", "yol"), (t("Tür ve etiket"), "tur"),
                                (t("İçerik özeti"), "ozet"), ("Etiketler", "etiket")):
            eylem = self.goster_menu.addAction(etiket)
            eylem.setCheckable(True)
            eylem.setChecked(anahtar in alanlar)
            eylem.toggled.connect(lambda acik, a=anahtar: self._alan_degistir(a, acik))

    def _alan_degistir(self, anahtar, acik):
        """Toggle one field; persist the setting and rewrite the rows."""
        alanlar = self._alanlar()
        if acik:
            alanlar.add(anahtar)
        else:
            alanlar.discard(anahtar)
        sira = [a for a in self.ALANLAR if a in alanlar]
        if self.con is not None:
            migrate.set_setting(self.con, "goster_alanlari", ",".join(sira))
        self._goster_menu_tazele()
        self._satirlari_yaz()
        self._thumblari_baslat()

    def _gorunum_yukle(self):
        """Apply the saved view mode and field selection (at vault open)."""
        mod = (migrate.get_setting(self.con, "gorunum_modu", "satir")
               if self.con is not None else "satir")
        if mod not in self.GORUNUMLER:
            mod = "satir"
        self._gorunum = mod
        self._gorunum_uygula()
        self._goster_menu_tazele()

    def _gorunum_ayarla(self, mod):
        if mod not in self.GORUNUMLER:
            return
        self._gorunum = mod
        if self.con is not None:
            migrate.set_setting(self.con, "gorunum_modu", mod)
        self._gorunum_uygula()

    def _gorunum_uygula(self):
        """Delegate and panel selection by view mode."""
        mod = getattr(self, "_gorunum", "satir")
        self.sonuc_liste.setItemDelegate(
            CardDelegate(self.sonuc_liste, thumb=True, compact=(mod == "kompakt")))
        _ikon_harita = {"kompakt": "compact", "satir": "rows", "izgara": "grid"}
        for anahtar, dugme in self.gorunum_btnleri.items():
            aktif = anahtar == mod
            dugme.setChecked(aktif)
            dugme.setIcon(theme.symbol_icon(
                _ikon_harita.get(anahtar, "rows"),
                theme.pal()["marka"] if aktif else theme.pal()["ikincil"]))
        self.goster_btn.setEnabled(mod != "izgara")
        # The inactive surface's selection is cleared (each view keeps its own selection).
        for gorunum in (self.sonuc_liste, self.sonuc_izgara):
            if gorunum is not self._aktif_gosterim():
                gorunum.selectionModel().clearSelection()
        self._secim_guncelle_bulk()
        self._sonuc_gorunumu(bool(self.sonuclar))
        self.sonuc_liste.doItemsLayout()
        self.sonuc_izgara.doItemsLayout()

    def _sonuc_gorunumu(self, dolu):
        """Result surface: empty state when bare, selected view when filled."""
        if not dolu:
            self.sonuc_panel.setCurrentIndex(self._bos_index)
            return
        self.sonuc_panel.setCurrentIndex(1 if getattr(self, "_gorunum", "satir") == "izgara" else 0)

    # -- row content --

    @staticmethod
    def _durum_notu(sonuc):
        if sonuc.get('index_status') != 'ok' or not sonuc.get('content_available', True):
            return (archive_ui.STATUS.get(sonuc.get('index_status'), sonuc.get('index_status', ''))
                    + ' • ' + (sonuc.get('error_code') or '')
                    + (' • Yalnız ad/yol eşleşmesi' if not sonuc.get('content_available', True) else ''))
        return ""

    def _satir_metni(self, sonuc, etiketler, ozet):
        """Row text from the selected fields (name is always the first line)."""
        alanlar = self._alanlar()
        tur = sonuc.get("ext", "").lstrip(".").upper()
        durum = self._durum_notu(sonuc)
        satirlar = [sonuc["name"]]
        location = self._sonuc_konumu(sonuc)
        if location and ("tur" in alanlar or "ozet" in alanlar):
            satirlar[0] += "  •  " + location
        if "yol" in alanlar:
            satirlar.append(sonuc["path"])
        if "tur" in alanlar:
            detail = sonuc.get("label")
            satir = "  •  ".join(filter(None, (tur, detail if detail != location else "")))
            if durum:
                satir += f"  •  {durum}"
            skor = sonuc.get("score")
            if isinstance(skor, (int, float)):
                sayi = f"{skor/100:.2f}".replace(".", ",")
                satir += f"  •  {t('benzerlik skoru')} {sayi}"
            satirlar.append(satir)
        if "ozet" in alanlar:
            passage = " ".join(ozet.split())[:150]
            if passage and sonuc.get("score_class") == "semantic":
                hint = t("Metinde geçen ifade") if "<b>" in sonuc.get("snippet", "") else t("Anlamsal pasaj")
                passage = f"{hint} · {passage}"
            elif passage and sonuc.get("identifier"):
                source = {"ocr": "OCR", "text": "Belge metni", "filename": "Dosya adı"}
                passage = f"{t(source.get(sonuc.get('identifier_source'), 'Belge numarası'))} · {passage}"
            satirlar.append(passage)
        if "etiket" in alanlar and etiketler:
            satirlar.append("Etiket: " + ", ".join(etiketler))
        if durum and "tur" not in alanlar:
            satirlar.append(durum)
        return "\n".join(satirlar)

    @staticmethod
    def _sonuc_konumu(sonuc):
        if sonuc.get("page"):
            return t("Sayfa {page}", page=sonuc["page"])
        return sonuc.get("label") or ""

    def _satirlari_yaz(self):
        """Rewrite the `sonuclar` list into the model from the visible fields."""
        from PySide6.QtGui import QTextDocument
        self.sonuc_model.clear()
        # Tags are collected in one query; per-row queries (N+1) on long
        # was blocking the UI thread in result lists.
        try:
            etiket_haritasi = rank.tags_many_map(
                self.con, [s.get("file_id") for s in self.sonuclar])
        except Exception:
            etiket_haritasi = {}
        for sonuc in self.sonuclar:
            etiketler = etiket_haritasi.get(sonuc.get("file_id"), [])
            belge = QTextDocument()
            belge.setHtml(sonuc.get("snippet", ""))
            ozet = belge.toPlainText()
            item = QStandardItem(self._satir_metni(sonuc, etiketler, ozet))
            item.setEditable(False)
            item.setToolTip("\n".join(filter(None, (sonuc["path"], self._sonuc_konumu(sonuc),
                                                   ozet, *sonuc.get("why", ())))))
            self.sonuc_model.appendRow(item)
    @staticmethod
    def _gorsel_tur(ext):
        """Extensions that can produce a thumbnail (PDF + images)."""
        ext = (ext or "").lower()
        return ext == ".pdf" or ext in (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp")

    def _list_gorselleri(self, model, esleme, slot):
        """Set up a thumbnail loader for a QStandardItemModel.

`esleme`: {source path: row}. The loader lives on the `slot` attribute;
any existing one is stopped before a new one is installed. Signals bind to
the bound method: thanks to queued cross-thread connections,
QPixmap is only ever built on the GUI thread."""
        onceki = getattr(self, slot, None)
        if onceki is not None:
            onceki.durdur()
            if not onceki.wait(3000):
                self._thread_izle(onceki)
            setattr(self, slot, None)
        isler = [(yol, "s") for yol in list(esleme)[:40]
                 if self._gorsel_tur(os.path.splitext(yol)[1])]
        if not isler:
            return
        yukleyici = thumbs.OnbellekYukleyici(isler, self)
        yukleyici.model = model
        yukleyici.esleme = esleme
        yukleyici.tamam.connect(self._thumb_sinyali)
        yukleyici.finished.connect(self._gorsel_yukleyici_bitti)
        setattr(self, slot, yukleyici)
        yukleyici.start()

    def _thumb_sinyali(self, yol, tur, dosya):
        """Thumbnail ready: update the row (on the GUI thread)."""
        if self.con is None or self._locked:
            return
        yukleyici = self.sender()
        model = getattr(yukleyici, "model", None)
        if model is None:
            return
        self._model_gorsel_guncelle(model, getattr(yukleyici, "esleme", None) or {}, yol, dosya)

    def _model_gorsel_guncelle(self, model, esleme, yol, dosya):
        satir = esleme.get(yol)
        if satir is None or satir >= model.rowCount():
            return
        pixmap = QPixmap(dosya) if dosya else QPixmap()
        if pixmap.isNull():
            return  # could not be produced: the row stays on its icon placeholder
        model.setData(model.index(satir, 0), pixmap, Qt.DecorationRole)

    def _gorsel_yukleyici_bitti(self):
        yukleyici = self.sender()
        for ad in ("_thumb_loader", "_buyuk_loader", "_dosya_thumb_loader"):
            if getattr(self, ad, None) is yukleyici:
                setattr(self, ad, None)
        yukleyici.deleteLater()
        thumbs.buda()

    def _thumblari_baslat(self):
        """Produce thumbnails in order for the first viewable results."""
        self._thumb_items = {sonuc["path"]: satir for satir, sonuc in enumerate(self.sonuclar[:40])}
        self._list_gorselleri(self.sonuc_model, self._thumb_items, "_thumb_loader")

    def _buyuk_gorsel_yukle(self, path):
        """Prepare the large preview in the selected-document panel (wait when same file)."""
        if path == getattr(self, "_buyuk_path", None):
            return
        onceki = getattr(self, "_buyuk_loader", None)
        if onceki is not None:
            onceki.durdur()
            if not onceki.wait(100) and onceki.isRunning():
                self._thread_izle(onceki)
            self._buyuk_loader = None
        self._buyuk_path = path
        self._buyuk_pixmap = None
        self.secim_gorsel.gorsel_ata(None)
        if not path or self.con is None or self._locked:
            return
        if not self._gorsel_tur(os.path.splitext(path)[1]):
            return
        yukleyici = thumbs.OnbellekYukleyici([(path, "l")], self)
        yukleyici.tamam.connect(self._buyuk_tamam)
        yukleyici.finished.connect(self._gorsel_yukleyici_bitti)
        self._buyuk_loader = yukleyici
        yukleyici.start()

    def _buyuk_tamam(self, path, tur, dosya):
        if tur != "l" or self.con is None or self._locked:
            return
        secili = self._secili_dosya()
        if secili is None or secili.get("path") != path:
            return
        pixmap = QPixmap(dosya) if dosya else QPixmap()
        if pixmap.isNull():
            return
        self._buyuk_pixmap = pixmap
        self.secim_gorsel.gorsel_ata(pixmap)

    # -- query syntax --

    def _tur_secenekleri(self):
        return [self.tur_filtre.itemText(i) for i in range(self.tur_filtre.count())]

    def _sorgu_uyari_goster(self, ham, cozum):
        """Show a cursor-pointed warning on a faulty query; the search never runs."""
        satir = sorgu.imlec_satiri(ham, cozum.imlec)
        self.sorgu_uyari.setText(t("Sorgu hatası: {cozum.hata}\n{ham}\n{satir}", cozum=cozum, ham=ham, satir=satir))
        self.sorgu_uyari.show()

    def _sorgu_alanlarini_uygula(self, alanlar):
        """Write the query's fields into the filter controls (signals muted).

Rule: the query only clears a field **it set itself**. A manually
entered filter is never deleted just because the query text changed; a
field dropped from the query (`yil:2024` deleted) is taken back."""
        onceki = getattr(self, "_sorgu_alanlari", set())
        for anahtar, denetim in (("yil", self.yil_filtre),
                                 ("klasor", self.sirket_filtre),
                                 ("etiket", self.etiket_filtre)):
            deger = alanlar.get(anahtar)
            if deger:
                if denetim.text().strip() != deger:
                    denetim.blockSignals(True)
                    denetim.setText(deger)
                    denetim.blockSignals(False)
            elif anahtar in onceki and denetim.text().strip():
                denetim.blockSignals(True)
                denetim.clear()
                denetim.blockSignals(False)
        tur = alanlar.get("tur")
        if tur:
            sira = self.tur_filtre.findText(tur)
            if sira >= 0 and self.tur_filtre.currentIndex() != sira:
                self.tur_filtre.blockSignals(True)
                self.tur_filtre.setCurrentIndex(sira)
                self.tur_filtre.blockSignals(False)
        elif "tur" in onceki and self.tur_filtre.currentText() != t("tümü"):
            self.tur_filtre.blockSignals(True)
            self.tur_filtre.setCurrentIndex(max(0, self.tur_filtre.findText(t("tümü"))))
            self.tur_filtre.blockSignals(False)
        self._sorgu_alanlari = set(alanlar)

    def _ara_simdi(self, reset=True):
        if reset: self._search_offset=0
        if reset: self._zayif_goster=False
        if reset:
            self.search_more.hide()
            self.search_previous.hide()
            self.zayif_btn.hide()
            self._sonuc_gizlenen=0
            self._sonuc_devami=False
            self._ilerleme=0
        self._debounce.stop()
        self._pending_search = None
        if self._search_thread is not None:
            self._search_thread.stop.set()
        if reset:
            self._thumblari_durdur()
        if self.con is None:
            return
        ham = self.arama_kutu.text()
        cozum = sorgu.cozumle(ham, self._tur_secenekleri())
        if cozum.hata:
            self._sorgu_serbest = ""
            self._sorgu_numara = None
            self.search_progress.hide()
            self._sorgu_uyari_goster(ham, cozum)
            return
        self.sorgu_uyari.hide()
        self._sorgu_alanlarini_uygula(cozum.alanlar)
        self._filtre_cipleri()  # filter state renders independently of the search result
        q = cozum.serbest
        self._sorgu_numara = cozum.alanlar.get("numara")
        self._sorgu_serbest = q  # result matching against resolved text, not raw box text
        yil, tur, kokf = self._mevcut_filtreler()
        etiket = self.etiket_filtre.text().strip().lower() or None
        if not (q or self._sorgu_numara or any((yil, tur, kokf, etiket))):
            self.search_progress.hide()
            self.sonuclar = []
            self.onizleme.temizle()
            self.sonuc_model.clear()
            self.sonuc_sayi.clear()
            self.sonuc_sayi.hide()
            self.search_more.hide()
            self.zayif_btn.hide()
            self._sonuc_gizlenen=0
            self._sonuc_devami=False
            self._ilerleme=0
            self._secim_guncelle()
            self._sonuc_gorunumu(False)
            self.toplu_bar.hide()
            self.search_empty.title.setText(t("Aradığınız belgeye ulaşın"))
            self.search_empty.text.setText(t("Dosya adı veya içerikte geçen birkaç kelime yazın.\nSonuçlar burada listelenir."))
            self.oneri.setText(t("Son aramalar Geçmiş ekranında; aramak için yazın."))
            return
        self._pending_search = self._arama_istegi()
        if self._search_thread is None:
            self._arama_baslat()

    def _arama_istegi(self):
        yil, tur, kokf = self._mevcut_filtreler()
        request = (getattr(self, "_sorgu_serbest", self.arama_kutu.text()), yil, tur, kokf or "",
                   self.etiket_filtre.text().strip().lower() or None, self._zayif_goster)
        numara = getattr(self, "_sorgu_numara", None)
        return (*request, numara) if numara else request

    def _belge_numarasi_ara(self):
        from PySide6.QtWidgets import QInputDialog
        from .identifiers import normalize
        number, accepted = QInputDialog.getText(
            self, t("Belge numarası"), t("Fatura, sözleşme veya dosya numarası (ör. AB-000042)"))
        if not accepted:
            return
        value = normalize(number)
        if value is None:
            QMessageBox.warning(self, t("Belge numarası"), t("Geçerli bir belge numarası girin."))
            return
        self.arama_kutu.setText(f'numara:"{value}"')
        self._ara_simdi()

    def _numaralari_hazirla(self):
        if (self.con is None or self._locked or self._exiting
                or "identifier-backfill" in self._job_keys):
            return
        from . import identifiers
        generation = self._job_generation

        def ready(state):
            if state["processed"] and state["remaining"]:
                QTimer.singleShot(75, lambda: self._numaralari_hazirla()
                                  if generation == self._job_generation else None)
            elif not state["remaining"] and getattr(self, "_sorgu_numara", None):
                self._ara_simdi()

        archive_ui.job(self, "identifier-backfill",
                       lambda con, stopping: identifiers.backfill(con, stop=stopping),
                       ready, writable=True, with_stop=True)

    def _arama_baslat(self):
        if self._exiting or self._locked or self.con is None or self._pending_search is None:
            return
        request = self._pending_search
        self._pending_search = None
        self.oneri.setText(t("Belgeler aranıyor…"))
        self._search_thread = AramaIsci(self.kasa_yolu, self._sifre, request, self)
        self._search_thread.offset=self._search_offset
        self.search_progress.show()
        self._search_thread.sonuc.connect(self._arama_bitti)
        self._search_thread.finished.connect(self._arama_temizle)
        self._search_thread.start()

    def _arama_temizle(self):
        thread = self._search_thread
        self._search_thread = None
        if thread is not None:
            thread.deleteLater()
        self._arama_baslat()

    def _arama_bitti(self, message):
        if self._exiting or self._locked or self.con is None:
            return
        sender = self.sender()
        if isinstance(sender, AramaIsci) and (sender is not self._search_thread or sender.stop.is_set()):
            return
        q, yil, tur, kokf, etiket = message["request"][:5]
        current = self._arama_istegi()
        if message["request"] != current:
            return
        if message.get('offset',0)!=self._search_offset:
            return
        self.search_progress.hide()
        out = message.get("out", {})
        error = message.get("error")
        if self._search_offset or self._zayif_goster:
            error = error or out.get("semantic_error")
        if error:
            self.oneri.setText(f"Arama tamamlanamadı: {error}")
            if self._zayif_goster and self._sonuc_gizlenen > 0:
                self._zayif_goster = False
                self.zayif_btn.show()
            return
        self._waiting_for_model = bool(out.get('engine_status') and out.get('semantic_error'))
        self._sonuc_devami = bool(out.get("has_more", False))
        self._sonuc_gizlenen = int(out.get("gizlenen", 0) or 0)
        zayif_istek = bool(len(message["request"]) > 5 and message["request"][5])
        self.search_more.setVisible(self._sonuc_devami)
        self.search_previous.setVisible(bool(self._search_offset and (out.get("filter_only") or len(current) > 6)))
        self.zayif_btn.setVisible(self._sonuc_gizlenen > 0 and not self._zayif_goster)
        res = out["results"]
        if zayif_istek:
            gorulen = {s.get("file_id") for s in self.sonuclar}
            eklenen = [r for r in res if r.get("file_id") not in gorulen]
            self.sonuclar = self.sonuclar + eklenen
        else:
            self.sonuclar = res
        self._ilerleme = message.get("offset", 0) + len(res)
        adet = len(self.sonuclar)
        self.sonuc_model.clear()
        self.sonuc_sayi.setText(t("{count} sonuç", count=adet) if adet else "")
        self.sonuc_sayi.setVisible(bool(adet))
        self._secim_guncelle()
        self._sonuc_gorunumu(bool(adet))
        self.sonuc_liste.selectionModel().clearSelection()
        self.sonuc_izgara.selectionModel().clearSelection()
        if not res:
            if out.get("zayif_sadece"):
                self.search_empty.title.setText(t("Güçlü eşleşme bulunamadı"))
                self.search_empty.text.setText(t("En yakın zayıf adaylar için aşağıdaki düğmeyi kullanın."))
            else:
                self.search_empty.title.setText(t("Eşleşen belge bulunamadı"))
                self.search_empty.text.setText(t("Aradığınız içeriği başka bir şekilde tarif edin veya filtreleri genişletin."))
        self._satirlari_yaz()
        self._secim_guncelle_bulk()
        if not adet:
            self.oneri.setText(t("Sonuç yok.") + (f" Yakın: {', '.join(out['suggestions'])}"
                                               if out["suggestions"] else ""))
        else:
            self.oneri.setText(t("{count} sonuç", count=adet) +
                               (f" • {', '.join(out['suggestions'][:3])}" if out["suggestions"] else "") +
                               (t(" • {n} zayıf eşleşme gizlendi", n=out.get("gizlenen", 0)) if out.get("gizlenen") else "") +
                               (t(" • zayıf eşleşmeler gösteriliyor") if self._zayif_goster else ""))
        if len(current) > 6:
            if out.get("backfill_remaining"):
                self.oneri.setText(t("Belge numaraları hazırlanıyor. Görünen sonuçlar kısmi olabilir."))
                self._numaralari_hazirla()
        elif out.get('filter_only'):
            self.oneri.setText(t("{count} filtre eşleşmesi", count=adet))
        elif out.get('semantic_error'):
            self.oneri.setText(self.oneri.text() + t(" • Anlamsal arama kullanılamadı: ") + out['semantic_error'])
        elif out.get('index_message'):
            self.oneri.setText(out['index_message'])
        elif out.get('semantic'):
            self.oneri.setText(self.oneri.text() + t(" • Anlamsal arama"))
        self._filtre_cipleri()
        try:
            import json
            history_query = f'numara:"{current[6]}"' if len(current) > 6 else q
            if history_query or not message.get("offset"):
                hist_mod.save(self.con, history_query, json.dumps(
                    {"yil": yil or "", "tur": tur or "", "klasor": kokf, "etiket": etiket or ""},
                    ensure_ascii=False))
        except Exception:
            pass
        self._thumblari_baslat()

    def _benzer_belgeler_bul(self):
        secili = self._secili_dosya()
        if secili is None or self.con is None or not secili.get("file_id"):
            return
        fid = int(secili["file_id"])
        ad = secili.get("name", "")
        self.search_progress.show()
        self.oneri.setText(t("Benzer belgeler aranıyor…"))

        def ready(rows):
            self.search_progress.hide()
            self._sonuc_devami = False
            self._sonuc_gizlenen = 0
            self.search_more.hide()
            self.search_previous.hide()
            self.zayif_btn.hide()
            self.sonuclar = rows
            self.sonuc_model.clear()
            adet = len(rows)
            self.sonuc_sayi.setText(t("{count} sonuç", count=adet) if adet else "")
            self.sonuc_sayi.setVisible(bool(adet))
            self._sonuc_gorunumu(bool(adet))
            if not rows:
                self.search_empty.title.setText(t("Benzer belge bulunamadı"))
                self.search_empty.text.setText(t("Bu belge için benzer içerikli başka vektör kaydı yok."))
                self.oneri.setText(t("Benzer içerikli başka belge bulunamadı."))
                self._secim_guncelle()
                return
            self._satirlari_yaz()
            self.sonuc_liste.setCurrentIndex(self.sonuc_model.index(0, 0))
            self._secim_guncelle_bulk()
            self.oneri.setText(t("{ad} belgesine benzer {adet} belge bulundu.", ad=ad, adet=adet))
            self._thumblari_baslat()

        def failed(message):
            self.search_progress.hide()
            self.oneri.setText(t("İşlem tamamlanamadı: ") + message)

        archive_ui.job(self, "similar", lambda con: rank.similar_documents(con, fid), ready, failed=failed)

    def _aktif_gosterim(self):
        """The active result view (grid or row list)."""
        return (self.sonuc_izgara if getattr(self, "_gorunum", "satir") == "izgara"
                else self.sonuc_liste)

    def _secili_dosya(self):
        idx = self._aktif_gosterim().currentIndex()
        if not idx.isValid() or idx.row() >= len(self.sonuclar):
            return None
        return self.sonuclar[idx.row()]

    def _not_kaydet(self):
        r = self._secili_dosya()
        if r is None or self.con is None or not r.get("file_id"):
            return
        try:
            rank.set_note(self.con, r["file_id"], self.not_yaz.text())
            self._toast_goster(t("Not kaydedildi."))
        except Exception:
            self.durum.showMessage(t("Not kaydedilemedi."), 5000)

    def _etiket_ekle(self):
        r = self._secili_dosya()
        tag = self.etiket_yaz.text().strip().lower()
        if r is None or not tag or self.con is None:
            return
        try:
            rank.set_tag(self.con, r["file_id"], tag)
        except ValueError as e:
            QMessageBox.warning(self, t("Etiket"), str(e))
            return
        self.etiket_yaz.clear()
        self._ara_simdi()

    def _etiket_sil(self):
        r = self._secili_dosya()
        tag = self.etiket_yaz.text().strip().lower()
        if r is None or not tag or self.con is None:
            return
        rank.remove_tag(self.con, r["file_id"], tag)
        self.etiket_yaz.clear()
        self._ara_simdi()

    # -- tag rules --
    def _kural_tazele(self):
        self.kural_liste.clear()
        if self.con is None:
            return
        for r in rank.tag_rules(self.con):
            item = QListWidgetItem(f"#{r['tag']} ← {r['keywords']} [{r['mode']}]")
            item.setData(Qt.UserRole, r["rule_id"])
            self.kural_liste.addItem(item)

    def _kural_ekle(self):
        if self.con is None:
            return
        try:
            rank.add_rule(self.con, self.kural_etiket.text(),
                          self.kural_kelimeler.text(), self.kural_kip.currentText())
        except ValueError as e:
            QMessageBox.warning(self, "Kural", str(e))
            return
        self.kural_etiket.clear()
        self.kural_kelimeler.clear()
        self._kural_tazele()

    def _kural_sil(self):
        item = self.kural_liste.currentItem()
        if item is None or self.con is None:
            return
        rank.delete_rule(self.con, item.data(Qt.UserRole))
        self._kural_tazele()

    def _tuketim_sec(self):
        path = QFileDialog.getExistingDirectory(self, t("Tüketim klasörünü seçin"))
        if path:
            self.tuketim_klasoru.setText(path)

    def _tuketim_hedef_sec(self):
        path = QFileDialog.getExistingDirectory(self, t("Tüketim hedefini seçin"))
        if path:
            self.tuketim_hedefi.setText(path)

    def _tuketim_tara(self):
        if (self.con is None or self._locked or self.isci_thread is not None
                or self._kaldir_thread is not None
                or self._haric_thread is not None):
            return
        try:
            kaydir = migrate.get_setting(self.con, "tuketim_klasoru", "").strip()
            hedef = migrate.get_setting(self.con, "tuketim_hedefi", "").strip()
        except Exception:
            return
        if not kaydir or not hedef or not os.path.isdir(kaydir) or not os.path.isdir(hedef):
            return
        from . import consume as consume_mod
        try:
            adlar = sorted(os.listdir(kaydir))
        except OSError:
            return
        onceki_klasor, son_ad = self._tuketim_imleci
        baslangic = bisect_right(adlar, son_ad) if kaydir == onceki_klasor else 0
        grup = adlar[baslangic:baslangic + 25]
        self._tuketim_imleci = (kaydir, grup[-1] if baslangic + len(grup) < len(adlar) else "")
        for ad in grup:
            yol = os.path.join(kaydir, ad)
            try:
                if os.path.isfile(yol) and consume_mod.tuket(self.con, yol, hedef) == "moved":
                    with self._izleme_kilit:
                        self._izleme_bekleyen.add(os.path.abspath(hedef))
            except Exception:
                continue  # DB kilitli vb: sonraki tur dener

    def _sec(self, idx):
        if self.con is None or not idx.isValid() or idx.row() >= len(self.sonuclar): return
        self._open_preview(self.sonuclar[idx.row()])

    # -- kayitli aramalar --
    def _kayitli_tazele(self):
        self.kayitli_liste.clear()
        if self.con is None:
            return
        try:
            for s in rank.saved_searches(self.con):
                self.kayitli_liste.addItem(s["name"], s)
        except Exception:
            pass

    def _mevcut_filtreler(self):
        yil = self.yil_filtre.text().strip() or None
        tur = self.tur_filtre.currentText()
        return yil, None if tur == t("tümü") else tur, self.sirket_filtre.text().strip().lower() or None

    def _arama_kaydet(self):
        if self.con is None:
            return
        from PySide6.QtWidgets import QInputDialog
        ad, ok = QInputDialog.getText(self, t("Aramayı kaydet"), "Ad:")
        if not ok or not (ad or "").strip():
            return
        q = self.arama_kutu.text()
        yil, tur, kokf = self._mevcut_filtreler()
        try:
            rank.save_search(self.con, ad.strip(), q, yil, tur, kokf,
                             self.etiket_filtre.text().strip().lower() or None)
        except ValueError as e:
            QMessageBox.warning(self, "Arama", str(e))
            return
        self._kayitli_tazele()

    def _kayitli_calistir(self, idx):
        s = self.kayitli_liste.itemData(idx)
        if not s:
            return
        from PySide6.QtCore import QSignalBlocker
        controls = (self.arama_kutu, self.yil_filtre, self.tur_filtre, self.sirket_filtre, self.etiket_filtre)
        blockers = [QSignalBlocker(control) for control in controls]
        self.arama_kutu.setText(s["query"])
        self.yil_filtre.setText(s["year"] or "")
        self.tur_filtre.setCurrentIndex(max(0, self.tur_filtre.findText(s["ext"] or "")))
        self.sirket_filtre.setText(s["folder"] or "")
        self.etiket_filtre.setText(s.get("tag") or "")
        self._sorgu_alanlari = set()
        del blockers
        self._ara_simdi()

    def _kayitli_sil(self):
        s = self.kayitli_liste.currentData()
        if not s:
            return
        rank.delete_search(self.con, s["name"])
        self._kayitli_tazele()

    def _sonuc_csv(self):
        if not self.sonuclar:
            QMessageBox.information(self, "CSV", t("İndirilecek sonuç yok."))
            return
        yol, _ = QFileDialog.getSaveFileName(self, t("Sonuçları indir"), "arama-sonuclari.csv",
                                             "CSV (*.csv)")
        if not yol:
            return
        try:
            from pathlib import Path
            Path(yol).write_bytes(rank.results_csv(self.con, self.sonuclar).encode("utf-8-sig"))
        except OSError as e:
            QMessageBox.warning(self, "CSV", t("Yazılamadı: {e}", e=e))
            return
        QMessageBox.information(self, "CSV", f"{len(self.sonuclar)} sonuç kaydedildi.")

    def _ekran_kaynaklar(self):
        w = QWidget()
        k = QVBoxLayout(w)
        k.setContentsMargins(22, 18, 22, 20)
        k.setSpacing(14)
        bas = QHBoxLayout()
        bas.setSpacing(9)
        bas.addWidget(bolum(t("Klasörler")))
        self.kaynak_sayi = sayac("")
        self.kaynak_sayi.hide()
        bas.addWidget(self.kaynak_sayi)
        bas.addStretch(1)
        ekle = QPushButton(t("Klasör ekle"))
        ekle.setProperty("birincil", True)
        ekle.clicked.connect(self._kok_ekle)
        bas.addWidget(ekle)
        k.addLayout(bas)
        yuzey = QFrame()
        yuzey.setObjectName("card")
        yuzey_layout = QHBoxLayout(yuzey)
        yuzey_layout.setContentsMargins(0, 0, 0, 0)
        yuzey_layout.setSpacing(0)
        self.kok_model = QStandardItemModel()
        self.kok_liste = QListView()
        self.kok_liste.setObjectName("cardList")
        self.kok_liste.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.kok_liste.setMinimumWidth(160)
        self.kok_liste.setItemDelegate(CardDelegate(self.kok_liste, "folder", compact=True))
        self.kok_liste.setModel(self.kok_model)
        self.kok_liste.setSpacing(2)
        self.kok_panel = QStackedWidget()
        self.kok_panel.addWidget(self.kok_liste)
        self.kok_panel.addWidget(EmptyState(t("İlk klasörünüzü ekleyin"), t("Aranacak belgelerin bulunduğu klasörleri\n“Klasör ekle” ile seçin."), "folder"))
        self.source_split = QSplitter(Qt.Horizontal)
        self.source_split.installEventFilter(self)
        self.source_split.addWidget(self.kok_panel)
        ayrinti = QWidget()
        dl = QVBoxLayout(ayrinti)
        dl.setContentsMargins(16, 14, 16, 16)
        dl.setSpacing(10)
        kaydir = QScrollArea()
        kaydir.setWidgetResizable(True)
        kaydir.setFrameShape(QScrollArea.NoFrame)
        kaydir.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        ic = QWidget()
        form = QVBoxLayout(ic)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        dl.addWidget(kaydir, 1)
        kaydir.setWidget(ic)
        form.addWidget(bolum(t("Seçili kaynak")))
        self.source_title = label(t("Bir kaynak seçin"), "subheading")
        self.source_path = label("", "ikincil")
        self.source_path.setTextFormat(Qt.PlainText)
        self.source_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.source_status = label("", "pill")
        self.source_status.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        form.addWidget(self.source_title)
        form.addWidget(self.source_path)
        form.addWidget(self.source_status)
        form.addWidget(label(t("Kaynağı kaldırmak diskteki belgeleri silmez."), "ikincil"))
        form.addWidget(bolme())
        form.addWidget(bolum(t("Dışlananlar")))
        form.addWidget(label(t("Hariç kuralı eklemek için klasör yolunu yazıp Dışla'ya basın:"), "ikincil"))
        hsatir = QHBoxLayout()
        hsatir.setSpacing(6)
        self.haric_kutu = QLineEdit()
        self.haric_kutu.setMinimumWidth(0)
        self.haric_kutu.setPlaceholderText(t("Hariç tutulacak klasör yolu"))
        self.haric_sec_btn = QPushButton(t("Seç…"))
        self.haric_sec_btn.setProperty("kucuk", True)
        self.haric_sec_btn.clicked.connect(self._haric_klasor_sec)
        disla = QPushButton(t("Dışla"))
        disla.setProperty("kucuk", True)
        disla.clicked.connect(self._haric_ekle)
        self.haric_uygula = disla
        hsatir.addWidget(self.haric_kutu, 1)
        hsatir.addWidget(self.haric_sec_btn)
        hsatir.addWidget(disla)
        form.addLayout(hsatir)
        self.haric_liste = QListWidget()
        self.haric_liste.setObjectName("cardList")
        self.haric_liste.setMaximumHeight(110)
        self.haric_liste.setAccessibleName(t("Dışlama kuralları"))
        form.addWidget(self.haric_liste)
        self.haric_sil_btn = QPushButton(t("Kuralı kaldır"))
        self.haric_sil_btn.setProperty("kucuk", True)
        self.haric_sil_btn.setEnabled(False)
        self.haric_sil_btn.clicked.connect(self._haric_kaldir)
        form.addWidget(self.haric_sil_btn, 0, Qt.AlignLeft)
        form.addStretch(1)
        kaldir = QPushButton(t("Kaldır"))
        kaldir.setProperty("tehlike", True)
        kaldir.clicked.connect(self._kok_kaldir)
        self.source_remove = kaldir
        form.addWidget(kaldir)
        details = ayrinti
        details.setMinimumWidth(280)
        self.source_split.addWidget(details)
        self.source_split.setChildrenCollapsible(False)
        self.source_split.setStretchFactor(0, 1)
        self.source_split.setStretchFactor(1, 0)
        self.source_split.setSizes([520, 340])
        yuzey_layout.addWidget(self.source_split)
        k.addWidget(yuzey, 1)
        self.kok_liste.selectionModel().currentChanged.connect(self._source_selected)
        self.haric_bilgi = QLabel("")
        self.haric_bilgi.hide()
        k.addWidget(self.haric_bilgi)
        self.sources_page = w
        w.setAcceptDrops(True)
        w.installEventFilter(self)
        self.kok_liste.setAcceptDrops(True)
        self.kok_liste.installEventFilter(self)
        self.yigin.addWidget(w)
        self._kok_tazele()
        self._haric_tazele()

    def _kok_tazele(self):
        selected = self.kok_liste.currentIndex().data(Qt.UserRole + 1)
        self.kok_model.clear()
        try:
            rows = self.con.execute(
                "SELECT display_path, company_rule, enabled FROM roots ORDER BY display_path"
            ).fetchall()
        except Exception:
            rows = []
        for yol, _kural, akt in rows:
            item = QStandardItem(f"{os.path.basename(yol.rstrip('/\\')) or yol}\n{t('Aramaya açık') if akt else t('Arama kapalı')}")
            item.setEditable(False)
            item.setData(yol)
            item.setToolTip(yol)
            item.setData(bool(akt), Qt.UserRole + 2)
            self.kok_model.appendRow(item)
        if hasattr(self, "tarama_root_count"):
            adet = len(self._kokler())
            self.tarama_root_count.setText(f"{adet} {t('kaynak klasörü')}")
            if hasattr(self, "_stat_hucreleri"):
                self._stat_hucreleri[0].deger.setText(str(adet))
        self.kok_panel.setCurrentIndex(0 if self.kok_model.rowCount() else 1)
        self.kaynak_sayi.setText(f"{len(rows)} {t('klasör')}")
        self.kaynak_sayi.setVisible(bool(rows))
        row = next((i for i in range(self.kok_model.rowCount()) if self.kok_model.item(i).data() == selected), 0)
        self.kok_liste.setCurrentIndex(self.kok_model.index(row, 0))
        self._source_selected(self.kok_liste.currentIndex())
        if hasattr(self, "scope_mode") and self.scope_mode.currentIndex() == 1:
            self._scope_changed()

    def _source_selected(self, index, previous=None):
        path = index.data(Qt.UserRole + 1) or ""
        self.source_title.setText(os.path.basename(path.rstrip('/\\')) or path or t("Bir kaynak seçin"))
        self.source_path.setText(path)
        self.source_status.setText((t("Aramaya açık") if index.data(Qt.UserRole + 2) else t("Arama kapalı")) if path else "")
        self.source_status.setVisible(bool(path))
        if hasattr(self, "source_remove"):
            self.source_remove.setEnabled(bool(path) and self._kaldir_thread is None and self._haric_thread is None)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self._source_layout)
        QTimer.singleShot(0,lambda:archive_ui.layout_cards(self))
        if hasattr(self, "_toast") and self._toast.isVisible():
            self._toast.yerlestir()
        if self._geometry_ready and not self.isMaximized():
            self._geometry_timer.start(500)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self._geometry_ready and not self.isMaximized():
            self._geometry_timer.start(500)

    def _source_layout(self):
        split = getattr(self, "source_split", None)
        if split is None:
            return
        try:
            orientation = Qt.Vertical if self.width() < 1200 else Qt.Horizontal
            if split.orientation() != orientation:
                split.setOrientation(orientation)
                split.setSizes([220, 440] if orientation == Qt.Vertical else [520, 300])
        except RuntimeError:
            # Scheduled call while the window closes: the object may be gone.
            pass

    def _kok_klasorler_ekle(self, yollar):
        eklenen = 0
        for yol in yollar:
            if not yol or not os.path.isdir(yol):
                continue
            try:
                cur = self.con.execute(
                    "INSERT INTO roots(display_path, canonical_path) VALUES (?, ?)"
                    " ON CONFLICT(canonical_path) DO NOTHING",
                    (yol, os.path.normpath(yol).lower()))
                if cur.rowcount:
                    eklenen += 1
            except Exception:
                continue
        if eklenen:
            try:
                self.con.commit()
            except Exception:
                pass
            self._kok_tazele()
            self._durum_yaz()
            self._izleme_baslat()
            self._toast_goster(t("{adet} kaynak klasör eklendi.", adet=eklenen))
        return eklenen

    def _kok_ekle(self):
        yol = QFileDialog.getExistingDirectory(self, t("Kaynak klasör seç"))
        if not yol:
            return
        try:
            self.con.execute(
                "INSERT INTO roots(display_path, canonical_path) VALUES (?, ?)"
                " ON CONFLICT(canonical_path) DO NOTHING",
                (yol, os.path.normpath(yol).lower()))
            self.con.commit()
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, t("Kök"), f"Eklenemedi: {e}")
        self._kok_tazele()
        self._durum_yaz()
        # Watch the new root from now on; adding a folder never starts a scan.
        self._izleme_baslat()

    def _kok_kaldir(self):
        if not self._exclusive_ready():
            return
        idx = self.kok_liste.currentIndex()
        if not idx.isValid():
            return
        yol = self.kok_model.item(idx.row()).data()
        if QMessageBox.question(self, t("Kaynağı kaldır"),
                                t("Bu klasörün yerel arama kayıtları kaldırılacak. Kaynak belgeler korunur. Devam edilsin mi?")) != QMessageBox.Yes:
            return
        # Empties in the background without locking the GUI; can take minutes on large archives.
        self._debounce.stop()
        self._pending_search = None
        self._kaldir_yol = yol
        self._kaldir_isci = KokKaldirIsci(self.kasa_yolu, self._sifre, yol)
        self._kaldir_thread = QThread(self)
        self._kaldir_isci.moveToThread(self._kaldir_thread)
        self._kaldir_thread.started.connect(self._kaldir_isci.kos)
        self._kaldir_isci.bitti.connect(self._kok_kaldir_bitti)
        self._kaldir_isci.hata.connect(self._kok_kaldir_hata)
        self._kaldir_isci.bitti.connect(self._kaldir_thread.quit)
        self._kaldir_isci.hata.connect(self._kaldir_thread.quit)
        self._kaldir_isci.bitti.connect(self._kaldir_isci.deleteLater)
        self._kaldir_isci.hata.connect(self._kaldir_isci.deleteLater)
        self._kaldir_thread.finished.connect(self._kaldir_temizle)
        self.source_remove.setEnabled(False)
        self.source_remove.setText(t("Kaldırılıyor…"))
        self.durum.showMessage(t("Kaynak kaldırılıyor… Kaynak belgeler korunur."))
        self.centralWidget().setEnabled(False)
        self._kaldir_thread.start()

    def _kok_kaldir_bitti(self, sil):
        if self._locked:
            return
        self.onizleme.temizle()
        self.sonuclar = []
        self.sonuc_model.clear()
        self._list_cache.clear()
        # Stop old watchers and restart only those for roots still registered.
        self._izleme_baslat()
        with self._izleme_kilit:
            self._izleme_bekleyen = {
                path for path in self._izleme_bekleyen
                if not exclusions.is_excluded(path, [self._kaldir_yol or ""])
            }
        self._kok_tazele()
        self._durum_yaz()
        if sil:
            self.durum.showMessage(t("{sil} dosyanın kaydı kaldırıldı. Kaynak belgeler korunur.", sil=sil), 8000)

    def _kok_kaldir_hata(self, msg):
        if self._locked:
            return
        self.durum.showMessage(t("Kaynak kaldırılamadı; kayıtlar korunuyor ({msg}).", msg=msg), 12000)
        self._kok_tazele()
        self._durum_yaz()

    def _kaldir_temizle(self):
        self._kaldir_isci = None
        self._kaldir_thread = None
        if self.centralWidget() is not None:
            self.centralWidget().setEnabled(True)
        if hasattr(self, "source_remove") and self.source_remove.text() == t("Kaldırılıyor…"):
            self.source_remove.setText(t("Kaldır"))
            self.source_remove.setEnabled(self.kok_liste.currentIndex().isValid())

    def _haric_ekle(self):
        if not self._exclusive_ready():
            return
        kural = self.haric_kutu.text().strip()
        if not kural:
            return
        self._debounce.stop()
        self._pending_search = None
        self._haric_isci = HaricIsci(self.kasa_yolu, self._sifre, kural)
        self._haric_thread = QThread(self)
        self._haric_isci.moveToThread(self._haric_thread)
        self._haric_thread.started.connect(self._haric_isci.kos)
        self._haric_isci.bitti.connect(self._haric_bitti)
        self._haric_isci.hata.connect(self._haric_hata)
        self._haric_isci.bitti.connect(self._haric_thread.quit)
        self._haric_isci.hata.connect(self._haric_thread.quit)
        self._haric_isci.bitti.connect(self._haric_isci.deleteLater)
        self._haric_isci.hata.connect(self._haric_isci.deleteLater)
        self._haric_thread.finished.connect(self._haric_temizle)
        self.haric_uygula.setEnabled(False)
        self.haric_uygula.setText(t("Uygulanıyor…"))
        self.durum.showMessage(t("Hariç kuralı uygulanıyor; arayüz kısa süreyle devre dışı."))
        self.centralWidget().setEnabled(False)
        self._haric_thread.start()

    def _haric_klasor_sec(self):
        klasor = QFileDialog.getExistingDirectory(self, t("Dışlanacak klasörü seçin"))
        if klasor:
            self.haric_kutu.setText(klasor)

    def _haric_tazele(self):
        if not hasattr(self, "haric_liste") or self.con is None:
            return
        self.haric_liste.clear()
        try:
            kurallar = exclusions.list_rules(self.con)
        except Exception:
            kurallar = []
        for kural in kurallar:
            item = QListWidgetItem(kural)
            item.setData(Qt.UserRole, kural)
            item.setToolTip(kural)
            self.haric_liste.addItem(item)
        if kurallar:
            self.haric_liste.setCurrentRow(0)
        self.haric_sil_btn.setEnabled(bool(kurallar))

    def _haric_kaldir(self):
        if self.con is None or not hasattr(self, "haric_liste"):
            return
        item = self.haric_liste.currentItem()
        if item is None:
            return
        kural = item.data(Qt.UserRole) or item.text()
        try:
            exclusions.remove(self.con, kural)
        except Exception:
            self.durum.showMessage(t("Dışlama kuralı kaldırılamadı."), 6000)
            return
        self._haric_tazele()
        self._toast_goster(t("Dışlama kuralı kaldırıldı."))

    def _haric_bitti(self, rule, count):
        if self._locked:
            return
        self.haric_kutu.clear()
        self.sonuclar = []
        self.sonuc_model.clear()
        self.onizleme.temizle()
        self._list_cache.clear()
        self._haric_tazele()
        self.durum.showMessage(t("Hariç kuralı kaydedildi; {count} dosyanın içeriği temizlendi.", count=count), 8000)

    def _haric_hata(self, error_type):
        if self._locked:
            return
        self.durum.showMessage(t("Hariç kuralı uygulanamadı; değişiklikler geri alındı ({error_type}).", error_type=error_type), 12000)

    def _haric_temizle(self):
        self._haric_isci = None
        self._haric_thread = None
        if self.centralWidget() is not None:
            self.centralWidget().setEnabled(True)
        self.haric_uygula.setText(t("Dışla"))
        self.haric_uygula.setEnabled(True)

    # -- tarama --
    def _ekran_tarama(self):
        w = QWidget()
        w.setObjectName("scanBody")
        w.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(w)
        outer.setContentsMargins(22, 18, 22, 20)
        outer.setSpacing(6)
        ic = QWidget()
        ic.setAttribute(Qt.WA_StyledBackground, True)
        k = QVBoxLayout(ic)
        k.setContentsMargins(0, 0, 8, 0)
        k.setSpacing(0)
        hour = migrate.get_setting(self.con, "saat", "12")
        minute = migrate.get_setting(self.con, "dakika", "30")
        try:
            scheduled_time = f"{int(hour):02d}:{int(minute):02d}"
        except (TypeError, ValueError):
            scheduled_time = "—"
        self.tarama_bilgi = QLabel(t("Henüz tarama yapılmadı."))
        self.tarama_bilgi.setWordWrap(True)
        self.tarama_root_count = label("", "ikincil")
        strip = stat_seridi([
            (t("Kapsam"), f"{len(self._kokler())}", t("kaynak klasör • Kaynaklar bölümünden değişir")),
            (t("Günlük düzen"), scheduled_time, t("Planlı tarama saati • Ayarlar’dan değişir")),
            (t("Durum"), t("Hazır"), t("Henüz tarama yapılmadı")),
        ])
        self.tarama_time = QLabel(scheduled_time)
        self._stat_durum = strip
        self._stat_hucreleri = [strip.layout().itemAt(i).widget() for i in (0, 2, 4)]
        k.addWidget(strip)
        k.addSpacing(14)

        islem = QHBoxLayout()
        islem.setSpacing(8)
        self.scan_start = QPushButton(t("Taramayı başlat"))
        self.scan_start.setProperty("birincil", True)
        self.scan_start.clicked.connect(self._tara_baslat)
        islem.addWidget(self.scan_start)
        self.duraklat_btn = QPushButton(t("Duraklat"))
        self.duraklat_btn.clicked.connect(self._tara_duraklat)
        self.duraklat_btn.setEnabled(False)
        self.iptal_btn = QPushButton(t("İptal"))
        self.iptal_btn.clicked.connect(self._tara_iptal)
        self.iptal_btn.setEnabled(False)
        islem.addWidget(self.duraklat_btn)
        islem.addWidget(self.iptal_btn)
        self.retry_scan = QPushButton(t("Sorunlu dosyaları yeniden dene"))
        self.retry_scan.clicked.connect(self._retry_scan)
        self.retry_scan.hide()
        islem.addWidget(self.retry_scan)
        islem.addStretch(1)
        self.details_open = QPushButton(t("Tarama ayrıntılarını aç"))
        self.details_open.setProperty("ghost", True)
        self.details_open.clicked.connect(self._scan_show)
        islem.addWidget(self.details_open)
        k.addLayout(islem)
        k.addSpacing(12)
        self.saglik_kart = QFrame()
        self.saglik_kart.setObjectName("subCard")
        saglik_l = QHBoxLayout(self.saglik_kart)
        saglik_l.setContentsMargins(12, 8, 12, 8)
        saglik_l.setSpacing(8)
        saglik_l.addWidget(label(t("Arşiv sağlığı"), "eyebrow"))
        self._saglik_btnleri = {}
        for durum_kod, etiket in (
            ("ok", t("Aranabilir")),
            ("pending", t("Bekliyor")),
            ("partial", t("Kısmi")),
            ("missing", t("Erişilemiyor")),
        ):
            btn = QPushButton(f"{etiket}: 0")
            btn.setProperty("kucuk", True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, s=durum_kod: self._taranmis_filtre_ac(s))
            self._saglik_btnleri[durum_kod] = (btn, etiket)
            saglik_l.addWidget(btn)
        saglik_l.addStretch(1)
        k.addWidget(self.saglik_kart)
        self._saglik_tazele()
        k.addSpacing(12)

        self.scan_dialog = QDialog(self)
        self.scan_dialog.setWindowTitle(t("DeepFind • Tarama ayrıntıları"))
        self.scan_dialog.resize(760, 560)
        popup = QVBoxLayout(self.scan_dialog)
        popup.setContentsMargins(18, 18, 18, 18)
        popup.setSpacing(12)
        popup.addWidget(label(t("Tarama ayrıntıları"), "baslik"))
        self.popup_status = label(t("Henüz tarama yapılmadı."), "subheading")
        popup.addWidget(self.popup_status)
        self.popup_scope = label("", "ikincil")
        self.popup_scope.setTextFormat(Qt.PlainText)
        self.popup_scope.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.popup_scope.setMinimumWidth(0)
        popup.addWidget(self.popup_scope)
        self.tarama_bar = ilerleme_cubugu()
        self.tarama_bar.setTextVisible(True)
        self.tarama_bar.setFormat(t('Belge tamamlanma: %p%'))
        self.tarama_bar.setRange(0, 0)
        self.tarama_bar.hide()
        popup.addWidget(self.tarama_bar)
        self.scan_phase_bar = ilerleme_cubugu(20)
        self.scan_phase_bar.setTextVisible(True)
        self.scan_phase_bar.hide()
        popup.addWidget(self.scan_phase_bar)
        self.scan_progress_detail = label('', 'ikincil')
        self.scan_progress_detail.setWordWrap(True)
        popup.addWidget(self.scan_progress_detail)
        detail_card, detail_layout = card()
        self.scan_current = label(t("Tarama ayrıntıları burada görünecek."), "subheading")
        self.scan_current.setTextFormat(Qt.PlainText)
        self.scan_current.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.scan_current.setMinimumWidth(0)
        self.scan_counts = label("", "ikincil")
        self.scan_clock = label("", "ikincil")
        detail_layout.addWidget(self.scan_current)
        self.scan_counts.hide()
        counts_grid = QGridLayout()
        counts_grid.setSpacing(0)
        self.scan_metrics = {}
        for i, (key, caption) in enumerate((("found", "Toplam / bulunan"), ('documents_done','Tamamlanan belge'), ('documents_remaining','Kalan belge'), ("done", t("İçeriği okunan")), ("pending", t("Bekleyen iş")),
                                           ("skipped", t("Güncel / atlanan")), ("ocr_done", "OCR tamamlanan"), ("failed", t("İşlem hatası")), ("ocr_failed", t("OCR hatası")))):
            metric = QWidget()
            ml = QVBoxLayout(metric)
            ml.setContentsMargins(12, 10, 12, 10)
            ml.setSpacing(2)
            ml.addWidget(label(caption, "eyebrow"))
            value = QLabel("0")
            value.setProperty("subheading", True)
            ml.addWidget(value)
            self.scan_metrics[key] = value
            counts_grid.addWidget(metric, i // 3, i % 3)
        detail_layout.addLayout(counts_grid)
        detail_layout.addWidget(self.scan_clock)
        self.scan_details_toggle = QPushButton(t("Ayrıntıları göster"))
        self.scan_details_toggle.setCheckable(True)
        self.scan_log = QPlainTextEdit()
        self.scan_log.setObjectName("log")
        self.scan_log.setReadOnly(True)
        self.scan_log.document().setMaximumBlockCount(200)
        self.scan_log.setMaximumHeight(160)
        self.scan_log.hide()
        self.scan_details_toggle.toggled.connect(self.scan_log.setVisible)
        self.scan_details_toggle.toggled.connect(lambda on: self.scan_details_toggle.setText(t("Ayrıntıları gizle") if on else t("Ayrıntıları göster")))
        detail_layout.addWidget(self.scan_details_toggle)
        detail_layout.addWidget(self.scan_log)
        popup.addWidget(detail_card, 1)
        self.scan_timer = QTimer(self)
        self.scan_timer.timeout.connect(self._scan_clock_update)
        self.scan_started = None
        self._scan_stage = ""
        self._last_scan_log = ""
        satir = QHBoxLayout()
        satir.addStretch(1)
        background = QPushButton(t("Arka planda sürdür"))
        background.clicked.connect(self.scan_dialog.hide)
        satir.addWidget(background)
        popup.addLayout(satir)

        self.scope_mode = QComboBox()
        self.scope_mode.addItems([t("Tüm kaynaklar"), t("Seçili kaynaklar"), t("Bir klasör veya disk")])
        self.scope_sources = QListWidget()
        self.scope_sources.setMaximumHeight(140)
        self.scope_sources.hide()
        self.scope_path = QLineEdit()
        self.scope_path.setPlaceholderText(t("Bu tarama için klasör veya disk yolu"))
        self.scope_path.hide()
        self.scope_browse = QPushButton(t("Taranacak klasörü seç…"))
        self.scope_browse.clicked.connect(self._scope_browse)
        self.scope_browse.hide()
        k.addWidget(ayar_satiri(t("Kapsam"), t("Bu taramada hangi klasörlerin taranacağı."), self.scope_mode))
        k.addWidget(self.scope_sources)
        k.addWidget(self.scope_path)
        k.addWidget(self.scope_browse)
        self.scope_mode.currentIndexChanged.connect(self._scope_changed)

        self.tur_ozet = label("", "ikincil")
        self.tur_ozet.setWordWrap(True)
        self.tum_turler_btn = QPushButton(t("Tüm türler"))
        self.tum_turler_btn.setProperty("kucuk", True)
        self.tum_turler_btn.setToolTip(t("Tüm dosya türlerine dön"))
        self.tum_turler_btn.clicked.connect(self._tum_turler)
        k.addWidget(ayar_satiri(t("Dosya türleri"), t("Bu taramada işleme alınacak türler. Kapalı türdeki eski belgeler korunur."), self.tum_turler_btn))
        k.addSpacing(8)
        k.addWidget(self.tur_ozet)
        k.addSpacing(8)
        self.tur_kutu = QWidget()
        tur_izgara = QGridLayout(self.tur_kutu)
        tur_izgara.setContentsMargins(0, 0, 0, 0)
        tur_izgara.setSpacing(10)
        from . import scan as scan_mod
        self.tur_kutular = {}
        self._tur_grup_sayaclari = []
        gruplar = [
            (t("Belgeler"), (".pdf", ".doc", ".docx", ".epub", ".md", ".txt", ".pptx")),
            (t("Tablo ve veri"), (".xls", ".xlsx", ".csv", ".tsv", ".log")),
            (t("Görseller (OCR)"), (".png", ".jpg", ".jpeg", ".tif", ".tiff")),
            (t("E-posta ve arşiv"), (".eml", ".zip")),
        ]
        kapsanan = {u for _ad, liste in gruplar for u in liste}
        kalan = tuple(u for u in scan_mod.TUM_TURLER if u not in kapsanan)
        if kalan:
            gruplar.append((t("Diğer"), kalan))
        for idx, (grup_ad, uzantilar) in enumerate(gruplar):
            grup_uz = [u for u in uzantilar if u in scan_mod.TUM_TURLER]
            if not grup_uz:
                continue
            kart = QFrame()
            kart.setObjectName("subCard")
            kl = QVBoxLayout(kart)
            kl.setContentsMargins(14, 11, 14, 12)
            kl.setSpacing(8)
            g_ust = QHBoxLayout()
            g_ust.setContentsMargins(0, 0, 0, 0)
            g_ust.addWidget(label(grup_ad, "subheading"))
            g_ust.addStretch(1)
            sayac_lbl = label(f"{len(grup_uz)}/{len(grup_uz)}", "ikincil")
            g_ust.addWidget(sayac_lbl)
            self._tur_grup_sayaclari.append((sayac_lbl, grup_uz))
            kl.addLayout(g_ust)
            cip_izgara = QGridLayout()
            cip_izgara.setContentsMargins(0, 0, 0, 0)
            cip_izgara.setSpacing(6)
            sutun_sayisi = 4
            for j, uzanti in enumerate(grup_uz):
                btn = QPushButton(uzanti)
                btn.setCheckable(True)
                btn.setProperty("typeChip", True)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setAccessibleName(t("Dosya türü {tur}", tur=uzanti))
                btn.toggled.connect(self._tur_kaydet)
                self.tur_kutular[uzanti] = btn
                cip_izgara.addWidget(btn, j // sutun_sayisi, j % sutun_sayisi)
            kl.addLayout(cip_izgara)
            kl.addStretch(1)
            tur_izgara.addWidget(kart, idx // 2, idx % 2)
        k.addWidget(self.tur_kutu)
        self._turleri_tazele()

        k.addSpacing(18)
        k.addWidget(bolum(t("Son taramalar")))
        k.addSpacing(8)
        history_card, history_layout = card()
        history_layout.setContentsMargins(8, 8, 8, 8)
        self.scan_history = QListWidget()
        self.scan_history.setObjectName("cardList")
        self.scan_history.setAccessibleName(t("Son tarama kayıtları"))
        self.scan_history.setMinimumHeight(140)
        self.scan_history.itemActivated.connect(self._scan_history_open_summary)
        self.scan_history_panel = QStackedWidget()
        self.scan_history_panel.addWidget(self.scan_history)
        self.scan_history_panel.addWidget(EmptyState(
            t("Henüz tarama kaydı yok"),
            t("İlk tarama tamamlandığında özet ve değişiklikler burada görünür."),
            "scan"))
        history_layout.addWidget(self.scan_history_panel)
        self.scan_summary_button = QPushButton(t("Tarama değişiklikleri"))
        self.scan_summary_button.clicked.connect(self._scan_history_open_summary)
        history_layout.addWidget(self.scan_summary_button)
        k.addWidget(history_card)
        self._scan_history_refresh()
        k.addSpacing(10)
        k.addWidget(self.tarama_bilgi)
        kaydir = QScrollArea()
        kaydir.setWidgetResizable(True)
        kaydir.setFrameShape(QScrollArea.NoFrame)
        kaydir.setWidget(ic)
        outer.addWidget(kaydir, 1)
        self.yigin.addWidget(w)
        self.isci = None
        self.isci_thread = None
        self._izleyiciler = []
        self._izleme_bekleyen = set()
        self._izleme_kilit = threading.Lock()
        self._izleme_saat = QTimer(self)
        self._izleme_saat.timeout.connect(self._izleme_bosalt)
        self._izleme_saat.start(5000)

    def _kapsam_kaydet(self, kokler):
        """Remember the explicit scope so automatic scans stay inside it."""
        import json
        try:
            migrate.set_setting(self.con, "son_kapsam", json.dumps(list(kokler)))
        except Exception:
            pass

    def _turleri_tazele(self):
        """Checkbox'lari kayitli secimle esitle; ayar yoksa hepsi isaretli."""
        from . import scan as scan_mod
        try:
            secili = scan_mod.secili_turler(self.con)
            aktif = set(scan_mod.TUM_TURLER) if secili is None else secili
        except Exception:
            aktif = set(scan_mod.TUM_TURLER)
        for uzanti, kutu in (getattr(self, "tur_kutular", {}) or {}).items():
            try:
                kutu.blockSignals(True)
                kutu.setChecked(uzanti in aktif)
                kutu.blockSignals(False)
            except Exception:
                try:
                    kutu.blockSignals(False)
                except Exception:
                    pass
        try:
            self.tur_ozet.setText(t("{secili} / {toplam} tür seçili",
                                    secili=len(aktif), toplam=len(scan_mod.TUM_TURLER)))
        except Exception:
            pass
        for sayac_lbl, grup_uz in getattr(self, "_tur_grup_sayaclari", ()):
            try:
                sec = sum(1 for u in grup_uz if u in aktif)
                sayac_lbl.setText(f"{sec}/{len(grup_uz)}")
            except Exception:
                pass

    def _tur_kaydet(self):
        from . import scan as scan_mod
        try:
            scan_mod.turleri_kaydet(self.con, {u for u, k in self.tur_kutular.items() if k.isChecked()})
        except Exception:
            pass
        self._turleri_tazele()

    def _tum_turler(self):
        from . import scan as scan_mod
        try:
            scan_mod.turleri_kaydet(self.con, set(scan_mod.TUM_TURLER))
        except Exception:
            pass
        self._turleri_tazele()

    def _otomatik_kapsam(self):
        """Roots an automatic scan may use: the user's explicit scope, else all."""
        return self._kayitli_kapsam() or self._kokler()

    def _kayitli_kapsam(self):
        """Saved explicit scope, still limited to registered+enabled roots."""
        import json
        try:
            secili = [p for p in json.loads(migrate.get_setting(self.con, "son_kapsam", "[]") or "[]")
                      if isinstance(p, str) and os.path.isdir(p)]
        except Exception:
            return []
        kokler = self._kokler()
        if not kokler:
            return []
        return [p for p in secili if any(self._under(p, kok) for kok in kokler)]

    def _kokler(self):
        try:
            return [r[0] for r in self.con.execute(
                "SELECT display_path FROM roots WHERE enabled=1 ORDER BY display_path").fetchall()]
        except Exception:
            return []

    def _scope_changed(self):
        mode = self.scope_mode.currentIndex()
        self.scope_sources.setVisible(mode == 1)
        self.scope_path.setVisible(mode == 2)
        self.scope_browse.setVisible(mode == 2)
        if mode == 1:
            checked = {self.scope_sources.item(i).text() for i in range(self.scope_sources.count())
                       if self.scope_sources.item(i).checkState() == Qt.Checked}
            self.scope_sources.clear()
            for path in self._kokler():
                item = QListWidgetItem(path)
                item.setCheckState(Qt.Checked if path in checked else Qt.Unchecked)
                self.scope_sources.addItem(item)

    def _retry_scan(self):
        if not self._exclusive_ready():
            return
        rows = self.con.execute("SELECT j.job_id,f.path FROM jobs j JOIN files f ON f.file_id=j.file_id"
                                " WHERE j.status IN ('pending','dead')").fetchall()
        for job_id, path in rows:
            if any(self._under(path, root) for root in self._scan_roots):
                self.con.execute("UPDATE jobs SET status='pending',not_before=0,attempts=0 WHERE job_id=?", (job_id,))
        self.con.commit()
        self._tara_baslat(roots=self._scan_roots)

    def _scope_browse(self):
        path = QFileDialog.getExistingDirectory(self, t("Taranacak klasörü seçin"))
        if path:
            self.scope_path.setText(path)

    def _tara_baslat(self, checked=False, *, automatic=False, roots=None):
        if (self._locked or self._exiting or self.con is None
                or getattr(self, '_scan_repair_open', False)
                or self._kaldir_thread is not None or self._haric_thread is not None):
            return
        if self.isci_thread is not None:
            if not automatic:
                self._scan_show()
            return
        kokler = roots if roots is not None else self._kokler()
        if roots is None and automatic:
            # Automatic scans never widen the scope: they reuse the roots the
            # user picked for their last explicit scan.
            kokler = self._otomatik_kapsam()
        if not automatic and roots is None:
            mode = self.scope_mode.currentIndex()
            if mode == 1:
                kokler = [self.scope_sources.item(i).text() for i in range(self.scope_sources.count())
                          if self.scope_sources.item(i).checkState() == Qt.Checked]
            elif mode == 2:
                path = self.scope_path.text().strip().strip('"')
                kokler = [os.path.abspath(path)] if path else []
                if not kokler or not os.path.isdir(kokler[0]):
                    QMessageBox.information(self, t("Tarama"), t("Ulaşılabilen bir klasör veya disk seçin."))
                    return
        if not kokler:
            QMessageBox.information(self, t("Tarama"), t("Taranacak en az bir klasör seçin."))
            return
        from . import scan as scan_mod
        engel = scan_mod.baslatma_engeli(self.con)
        if engel is not None:
            if automatic:
                migrate.set_setting(self.con, "tarama_ele_alinan_gun", dt.date.today().isoformat())
                self.durum.showMessage(engel)
                diagnostics.record("scheduled_scan_no_types_skipped")
            else:
                QMessageBox.information(self, t("Tarama"), engel)
            return
        # Nested roots of the same scope are scanned once.
        unique = []
        for path in sorted(set(map(os.path.abspath, kokler)), key=len):
            if not any(self._under(path, parent) for parent in unique):
                unique.append(path)
        kokler = unique
        self._scan_roots = kokler
        if not automatic and roots is None:
            self._kapsam_kaydet(kokler)
        self.retry_scan.hide()
        migrate.set_setting(self.con, "tarama_ele_alinan_gun", dt.date.today().isoformat())
        self.isci_thread = QThread(self)
        self.isci = TaramaIsci(self.kasa_yolu, self._sifre, kokler)
        self.isci.check_readiness = True
        self._scan_automatic = automatic
        self._scan_blocker = None
        self.isci.moveToThread(self.isci_thread)
        self.isci_thread.started.connect(self.isci.kos)
        self.isci.ilerleme.connect(self._scan_progress)
        self.isci.duraklama.connect(self._scan_paused)
        self.isci.bitti.connect(self._tara_bitti)
        self.isci.hata.connect(self._tara_hata)
        self.isci.bitti.connect(self.isci_thread.quit)
        self.isci.hata.connect(self.isci_thread.quit)
        self.isci.bitti.connect(self.isci.deleteLater)
        self.isci.hata.connect(self.isci.deleteLater)
        self.isci_thread.finished.connect(self._tara_temizle)
        self.scan_started = dt.datetime.now()
        self._scan_elapsed = time.monotonic()
        self._scan_stage = t("Hazırlanıyor")
        self.scan_log.clear()
        self.scan_counts.clear()
        self._scan_metrics_update({})
        self._last_scan_log = ""
        self.scan_current.setText("Kapsam: " + " • ".join(kokler))
        self.scan_log.appendPlainText("Kapsam: " + " | ".join(kokler))
        self.scan_timer.start(1000)
        self._scan_clock_update()
        self.isci_thread.start()
        diagnostics.record("scan_started", "automatic" if automatic else "manual")
        self.tarama_bar.show()
        self.tarama_bar.setRange(0,0)
        self.scan_progress_detail.setText(t('Hazırlanıyor'))
        self.scan_phase_bar.hide()
        self.duraklat_btn.setText(t("Duraklat"))
        self.duraklat_btn.setEnabled(True)
        self.iptal_btn.setEnabled(True)
        self.tara_btn.setEnabled(True)
        self._scan_state("running")
        self.scan_start.setEnabled(False)
        self.scope_mode.setEnabled(False)
        self.scope_sources.setEnabled(False)
        self.scope_path.setEnabled(False)
        self.scope_browse.setEnabled(False)
        for _kutu in (getattr(self, "tur_kutular", {}) or {}).values():
            _kutu.setEnabled(False)
        if getattr(self, "tum_turler_btn", None) is not None:
            self.tum_turler_btn.setEnabled(False)
        self.tarama_bilgi.setText(t('Hazırlanıyor'))
        self.popup_scope.setText(f"{len(kokler)} kaynak • " + " | ".join(kokler))
        if not automatic:
            self._scan_show()

    @staticmethod
    def _under(path, root):
        try:
            return os.path.normcase(os.path.commonpath([path, root])) == os.path.normcase(root)
        except ValueError:
            return False

    def _scan_clock_update(self, *, finished=False):
        data = {}
        if not finished and self.isci is not None:
            data = self.isci.snapshot()
            if data:
                self._scan_progress(data)
        if self.scan_started:
            seconds = int(time.monotonic() - self._scan_elapsed)
            text = f"Başlangıç {self.scan_started:%H:%M:%S} • Geçen süre {seconds // 60:02d}:{seconds % 60:02d}"
            done,total = data.get('phase_done',0),data.get('phase_total',0)
            elapsed = data.get('phase_elapsed',0)
            if data.get('inventory_ready') and total:
                text += f'\nBu aşama: {done}/{total} iş'
                if done and elapsed > 2 and done < total:
                    remaining = int(elapsed/done*(total-done))
                    text += f' • bu aşamada kalan ~{remaining//60} dk {remaining%60:02d} sn'
                elif done < total:
                    text += ' • kalan süre hesaplanıyor…'
            elif data.get('phase_key') in ('finalize',):
                text += '\nSon kontroller sürüyor.'
            self.scan_clock.setText(text)

    def _scan_progress(self, data):
        if self._locked:
            return
        if 'ocr_page' in data:
            timestamp = dt.datetime.fromtimestamp(data['timestamp']).strftime('%H:%M:%S')
            message = t("OCR: {page}. sayfanın işlemi bitti." if data['ocr_page_finished']
                        else "OCR: {page}. sayfa okunuyor.")
            name = os.path.basename(data['path'])
            self.scan_log.appendPlainText(f"[{timestamp}] {message.format(page=data['ocr_page'])} • {name}")
            return
        data = dict(data)
        ready = data.get('inventory_ready',False)
        total,done = data.get('documents_total',0),data.get('documents_done',0)
        data['documents_remaining'] = max(0,total-done) if ready else 0
        self._scan_metrics_update(data)
        if ready:
            self.tarama_bar.setRange(0,100)
            percentage = min(100,int(done*100/total)) if total else 0
            self.tarama_bar.setValue(percentage)
            text = f'Tamamlanan {done:,} / {total:,} belge • Kalan {max(0,total-done):,}'
            if not data.get('inventory_complete',True):
                text = 'Envanter eksik • bilinen belgeler: ' + text
                self.tarama_bar.setFormat('Bilinen belgeler: %p%')
            else:
                self.tarama_bar.setFormat(t('Belge tamamlanma: %p%'))
            self.scan_progress_detail.setText(text)
            if getattr(self,'_scan_status','') == 'running':
                self.tarama_bilgi.setText(f'%{percentage} • {text}')
        else:
            self.tarama_bar.setRange(0,0)
            self.scan_progress_detail.setText(f"Dosya listesi oluşturuluyor • {data.get('found',0):,} belge bulundu. Toplam henüz kesinleşmedi.")
        phase_done,phase_total = data.get('phase_done',0),data.get('phase_total',0)
        self.scan_phase_bar.setVisible(bool(ready and phase_total))
        if ready and phase_total:
            caption = {'content':'İçerik okuma','ocr':'OCR','embedding':'Vektör dizini'}.get(data.get('phase_key'),'Bu aşama')
            self.scan_phase_bar.setRange(0,100)
            self.scan_phase_bar.setFormat(caption + ': %p%')
            self.scan_phase_bar.setValue(min(100,int(phase_done*100/phase_total)))
        self._scan_stage = data.get("stage", "")
        path = data.get("path", "")
        self.scan_current.setText(self._scan_stage + "\n" + path)
        self.popup_status.setText(self._scan_stage)
        self.scan_counts.setText(f"Bulunan {data.get('found', 0):,} • İşlenen {data.get('done', 0):,} • "
                                 f"Bekleyen {data.get('pending', 0):,} • OCR {data.get('ocr_done', 0):,} • "
                                 f"Güncel/atlanan {data.get('skipped', 0):,} • İşlem hatası {data.get('failed', 0):,} • OCR hatası {data.get('ocr_failed', 0):,}")
        outcome = {"done": t("İşlendi"), "changed": t("Dosya değişti"), "unstable": t("Dosya henüz kararlı değil"),
                   "retry": t("İşlenemedi, yeniden deneme bekliyor"), "dead": t("İşlenemedi"), "deferred": "Ertelendi"}.get(data.get("item_result"), "")
        line = f"{self._scan_stage}: {path}" + (" • " + outcome if outcome else "")
        if line != self._last_scan_log:
            self.scan_log.appendPlainText(line)
            self._last_scan_log = line

    def _tara_duraklat(self):
        if self.isci:
            paused = self.isci.paused.is_set()
            self.isci.paused.clear() if paused else self.isci.paused.set()
            self.duraklat_btn.setText(t("Duraklat") if paused else t("Devam et"))
            self._scan_state("running" if paused else "pausing")
            self.tarama_bilgi.setText("Tarama devam ediyor." if paused else t("Duraklatılıyor; güvenli noktada bekleyecek."))

    def _tara_iptal(self):
        if self.isci:
            migrate.set_setting(self.con, "tarama_ele_alinan_gun", dt.date.today().isoformat())
            self.isci.durdur()
            self._scan_state("cancelling")
            self.tarama_bilgi.setText(t("Tarama iptal ediliyor. Bugün otomatik olarak tekrar başlamayacak."))
            self.duraklat_btn.setEnabled(False)
            self.iptal_btn.setEnabled(False)

    def _tara_bitti(self, st):
        if self.con is None or self._locked:
            return
        self.scan_timer.stop()
        self._scan_clock_update(finished=True)
        if st.get('result') == 'blocked':
            self._scan_blocker = st
            result = t("Tarama başlatılamadı.")
            self._scan_progress(dict(st, stage=result))
            self.tarama_bar.hide()
            self.scan_phase_bar.hide()
            self.tarama_bilgi.setText(result)
            self.scan_progress_detail.setText(st['reason_help'])
            self.durum.showMessage(st['reason_help'])
            return
        result = {"cancelled": "Tarama iptal edildi", "complete": t("Tarama tamamlandı"),
                  "partial": t("Tarama kısmen tamamlandı")}.get(st.get("result"), "Tarama durdu")
        self._scan_progress(dict(st,stage=result))
        reason = st.get('reason_help')
        if reason:
            details = self.scan_progress_detail.text()
            self.scan_progress_detail.setText(f'{details}\n{reason}' if details else reason)
        self._scan_metrics_update(st)
        self.tarama_bilgi.setText(result)
        self.popup_status.setText(result)
        # Terminal durum: çubuk son yüzdeyi ham bırakmaz, sonucu üstünde taşır.
        self.scan_phase_bar.hide()
        if st.get('inventory_ready') and st.get('documents_total'):
            total = st.get('documents_total', 0)
            done = st.get('documents_done', 0)
            self.tarama_bar.setRange(0, 100)
            self.tarama_bar.setValue(min(100, int(done * 100 / total)) if total else 0)
            self.tarama_bar.setFormat(f'{result} • %p%')
            self.tarama_bar.show()
        else:
            self.tarama_bar.hide()
        self._scan_state("idle")
        self.scan_counts.setText(f"Bulunan {st.get('found',0):,} • İşlenen {st.get('done',0):,} • "
                                 f"Bekleyen {st.get('pending',0):,} • OCR {st.get('ocr_done',0):,} • "
                                 f"Güncel/atlanan {st.get('skipped',0):,} • İşlem hatası {st.get('failed',0):,} • OCR hatası {st.get('ocr_failed',0):,}")
        self.retry_scan.setVisible(bool(st.get('pending') or st.get('failed') or st.get('ocr_failed')))
        self.scan_log.appendPlainText(result)
        if reason:
            self.scan_log.appendPlainText(reason)
        elif not st.get('done'):
            self.scan_log.appendPlainText(t("Yeni içerik işlenmedi. Dosyalar güncel olabilir veya bekleyen/erişilemeyen işler bulunabilir; yukarıdaki aşama ve hata kayıtlarını kontrol edin."))
        migrate.set_setting(self.con, "son_tarama", dt.datetime.now().isoformat(timespec="seconds"))
        if st.get("run_ids"):
            migrate.set_setting(self.con, "son_tarama_kayitlari", ",".join(map(str, st["run_ids"])))
        if st.get("complete"):
            migrate.set_setting(self.con, "son_slot", dt.datetime.now().isoformat(timespec="seconds"))
        self._durum_yaz()
        self._scan_history_refresh()
        self._saglik_tazele()
        try:
            dist = scan_summary.extension_breakdown(self.con, limit=5)
            if dist:
                ozet = t("Tür dağılımı: {ozet}", ozet=scan_summary.format_extension_breakdown(dist))
                self.scan_log.appendPlainText(ozet)
        except Exception:
            pass
        self._izleme_bosalt()

    def _tara_hata(self, msg):
        if self._locked:
            return
        self.scan_timer.stop()
        self._scan_clock_update(finished=True)
        self.tarama_bar.hide()
        self.scan_phase_bar.hide()
        self.tarama_bilgi.setText(t("Tarama tamamlanamadı. Bugün otomatik tekrar denenmeyecek."))
        self.scan_log.appendPlainText(msg)
        self.popup_status.setText(t("Tarama tamamlanamadı."))
        self._scan_state("idle")
        # Kayıt kapatma işçinindir (kendi run_id'leri, kilit altında); arayüz DB'ye dokunmaz.
        if self.con is not None:
            self._scan_history_refresh()
        QMessageBox.warning(self, t("Tarama"), msg)

    def _scan_history_refresh(self):
        if not hasattr(self, "scan_history") or self.con is None:
            return
        self.scan_history.clear()
        rows = self.con.execute(
            "SELECT run_id, started_at, root, result, found, done, pending, failed, ocr_done, ocr_failed "
            "FROM scan_runs ORDER BY run_id DESC LIMIT 12"
        ).fetchall()
        self.scan_summary_button.setEnabled(bool(rows))
        if hasattr(self, "scan_history_panel"):
            self.scan_history_panel.setCurrentIndex(0 if rows else 1)
        names = {"complete": t("Tamamlandı"), "partial": t("Kısmi"), "cancelled": t("İptal edildi"),
                 "interrupted": t("Kesintiye uğradı"), "error": t("Hata")}
        for run_id, stamp, root, result, found, done, pending, failed, _ocr_done, ocr_failed in rows:
            when = dt.datetime.fromtimestamp(stamp).strftime("%d.%m.%Y %H:%M")
            item = QListWidgetItem(
                f"{when}\n{os.path.basename(root) or root}  •  {names.get(result, t('Sürüyor'))}"
                + t("  •  {done} işlendi / {found} bulundu  •  {pending} bekliyor", done=done, found=found, pending=pending)
                + t("  •  {count} hata", count=failed + ocr_failed)
            )
            item.setData(Qt.UserRole, result)
            item.setData(Qt.UserRole + 1, run_id)
            self.scan_history.addItem(item)

    def _scan_history_open_summary(self, item=None):
        if self.con is None or self._locked:
            return
        if isinstance(item, QListWidgetItem):
            run_ids = [item.data(Qt.UserRole + 1)]
        else:
            stored = migrate.get_setting(self.con, "son_tarama_kayitlari")
            run_ids = [int(value) for value in stored.split(",") if value.isdecimal()]
            current = self.scan_history.currentItem() or self.scan_history.item(0)
            if not run_ids and current is not None:
                run_ids.append(current.data(Qt.UserRole + 1))
        if run_ids:
            archive_ui.show_scan_summary(self, run_ids)

    def _tara_temizle(self):
        thread = self.isci_thread
        self.isci = None
        self.isci_thread = None
        self.duraklat_btn.setEnabled(False)
        self.iptal_btn.setEnabled(False)
        self.tara_btn.setEnabled(True)
        self._scan_state("idle")
        self.scan_start.setEnabled(True)
        self.scope_mode.setEnabled(True)
        self.scope_sources.setEnabled(True)
        self.scope_path.setEnabled(True)
        self.scope_browse.setEnabled(True)
        for _kutu in (getattr(self, "tur_kutular", {}) or {}).values():
            _kutu.setEnabled(True)
        if getattr(self, "tum_turler_btn", None) is not None:
            self.tum_turler_btn.setEnabled(True)
        self.scan_timer.stop()
        if thread is not None:
            thread.deleteLater()
        blocker = getattr(self, '_scan_blocker', None)
        self._scan_blocker = None
        if blocker and not self._scan_automatic and not self._exiting:
            self._scan_readiness_prompt(blocker, list(self._scan_roots))

    def _scan_readiness_prompt(self, blocker, roots):
        code = blocker['reason_code']
        if code == 'CANCELLED':
            return
        self._scan_repair_open = True
        self.scan_dialog.hide()
        try:
            if code in ('MODEL_MISSING', 'MODEL_CORRUPT'):
                from . import model_ui
                ready = model_ui.indir_penceresi(self, tarama=True, sebep=blocker['reason_help'])
            else:
                prompt = QMessageBox(QMessageBox.Warning, t("Tarama"), blocker['reason_help'],
                                     QMessageBox.Cancel, self)
                settings = prompt.addButton(t("Ayarlar"), QMessageBox.ActionRole)
                prompt.exec()
                if prompt.clickedButton() == settings:
                    self.nav.setCurrentRow(EKRAN_ADLARI.index("Ayarlar"))
                ready = False
        finally:
            self._scan_repair_open = False
        if ready:
            self._tara_baslat(roots=roots)

    # -- canli izleme --
    def _izleme_baslat(self):
        from . import watch as watch_mod
        self._izleme_durdur()
        if self.con is None or self._locked:
            return
        try:
            if migrate.get_setting(self.con, "canli_izleme", "1") != "1":
                return
        except Exception:
            return
        for kok in self._kokler():
            try:
                iz = watch_mod.Izleyici(kok, self._izleme_olay)
                iz.start()
                self._izleyiciler.append(iz)
            except Exception:
                diagnostics.record("watch_start_failed")

    def _izleme_olay(self, dirs):
        # Arrives from the watcher thread: never touch the GUI, only update the set.
        with self._izleme_kilit:
            self._izleme_bekleyen.update(d for d in dirs if os.path.isdir(d))
        diagnostics.record("watch_event")

    def _izleme_durdur(self):
        izleyiciler, self._izleyiciler = self._izleyiciler, []
        for iz in izleyiciler:
            try:
                iz.durdur()
            except Exception:
                pass
        for iz in izleyiciler:
            try:
                iz.join(timeout=3)
            except Exception:
                pass

    def _izleme_bosalt(self):
        if (self._locked or self.con is None or self.isci_thread is not None
                or self._kaldir_thread is not None or self._haric_thread is not None):
            return
        self._tuketim_tara()
        with self._izleme_kilit:
            bekleyen = sorted(d for d in self._izleme_bekleyen if os.path.isdir(d))
            self._izleme_bekleyen.clear()
        if bekleyen:
            # The watcher must not widen the scope chosen by the user.
            izinli = self._otomatik_kapsam()
            bekleyen = [d for d in bekleyen if any(self._under(d, k) for k in izinli)]
        if bekleyen:
            # Izleyici bagimsiz otomatik tarama baslatmaz: kullaniciya haber verir,
            # tarama yalniz elle veya saatli kuraliyla baslar.
            self.scan_log.appendPlainText(
                f"İzleme: {len(bekleyen)} klasörde değişiklik → güncelemek için “Şimdi tara”ya basın.")
            self.durum.showMessage(t("İzlenen klasörlerde değişiklik var; taramak için “Şimdi tara”ya basın."))
            diagnostics.record("watch_noticed_no_auto_scan")

    # -- history: list + selected search detail --
    def _ekran_gecmis(self):
        w = QWidget()
        k = QVBoxLayout(w)
        k.setContentsMargins(22, 18, 22, 20)
        k.setSpacing(14)
        bas = QHBoxLayout()
        bas.setSpacing(9)
        bas.addWidget(bolum(t("Aramalar")))
        self.gecmis_sayi = sayac("")
        bas.addWidget(self.gecmis_sayi)
        bas.addStretch(1)
        self.gecmis_temizle_ust = QPushButton(t("Temizle"))
        self.gecmis_temizle_ust.setToolTip(t("Tümünü temizle"))
        self.gecmis_temizle_ust.setProperty("kucuk", True)
        self.gecmis_temizle_ust.clicked.connect(self._gecmis_temizle)
        bas.addWidget(self.gecmis_temizle_ust)
        k.addLayout(bas)

        yuzey = QFrame()
        yuzey.setObjectName("card")
        yuzey_layout = QHBoxLayout(yuzey)
        yuzey_layout.setContentsMargins(0, 0, 0, 0)
        yuzey_layout.setSpacing(0)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.gecmis_model = QStandardItemModel()
        self.gecmis_liste = QListView()
        self.gecmis_liste.setObjectName("cardList")
        self.gecmis_liste.setItemDelegate(CardDelegate(self.gecmis_liste, "history"))
        self.gecmis_liste.setModel(self.gecmis_model)
        self.gecmis_liste.setSpacing(2)
        self.gecmis_liste.clicked.connect(self._gecmis_ayrinti)
        self.gecmis_liste.doubleClicked.connect(self._gecmis_kullan)
        self.gecmis_panel = QStackedWidget()
        self.gecmis_panel.addWidget(self.gecmis_liste)
        self.gecmis_panel.addWidget(EmptyState(t("Aramalarınız burada kalır"), t("Önceki aramalarınıza yeniden ulaşabilir\nve aynı filtrelerle devam edebilirsiniz."), "history"))
        split.addWidget(self.gecmis_panel)
        ayrinti = QWidget()
        al = QVBoxLayout(ayrinti)
        al.setContentsMargins(16, 14, 16, 16)
        al.setSpacing(10)
        al.addWidget(bolum(t("Seçili arama")))
        self.gecmis_sorgu = label(t("Bir arama seçin"), "subheading")
        self.gecmis_sorgu.setWordWrap(True)
        al.addWidget(self.gecmis_sorgu)
        self.gecmis_filtre = label("", "pill")
        self.gecmis_filtre.setWordWrap(True)
        al.addWidget(self.gecmis_filtre)
        al.addWidget(bolme())
        al.addStretch(1)
        self.gecmis_calistir = QPushButton(t("Bu aramayı çalıştır"))
        self.gecmis_calistir.setProperty("birincil", True)
        self.gecmis_calistir.clicked.connect(self._gecmis_calistir)
        al.addWidget(self.gecmis_calistir)
        self.gecmis_sil_btn = QPushButton(t("Seçiliyi sil"))
        self.gecmis_sil_btn.clicked.connect(self._gecmis_sil)
        al.addWidget(self.gecmis_sil_btn)
        self.gecmis_temizle_btn = QPushButton(t("Tümünü temizle"))
        self.gecmis_temizle_btn.setProperty("tehlike", True)
        self.gecmis_temizle_btn.clicked.connect(self._gecmis_temizle)
        al.addWidget(self.gecmis_temizle_btn)
        split.addWidget(ayrinti)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        split.setSizes([560, 300])
        self.gecmis_split = split
        yuzey_layout.addWidget(split)
        k.addWidget(yuzey, 1)
        self.yigin.addWidget(w)
        self._gecmis_ayrinti()

    def _gecmis_veri(self, item):
        query, filters = item.data(Qt.UserRole + 1)
        return query, hist_mod.read_filters(filters)

    def _gecmis_ayrinti(self, _idx=None):
        idx = self.gecmis_liste.currentIndex()
        item = self.gecmis_model.item(idx.row()) if idx.isValid() and idx.row() < self.gecmis_model.rowCount() else None
        if item is None:
            self.gecmis_sorgu.setText(t("Bir arama seçin"))
            self.gecmis_filtre.clear()
            self.gecmis_filtre.hide()
            self.gecmis_calistir.setEnabled(False)
            self.gecmis_sil_btn.setEnabled(False)
            return
        query, values = self._gecmis_veri(item)
        self.gecmis_sorgu.setText(query)
        self.gecmis_filtre.setText(archive_ui.history_filter_caption(values))
        self.gecmis_filtre.show()
        self.gecmis_calistir.setEnabled(True)
        self.gecmis_sil_btn.setEnabled(True)

    def _gecmis_calistir(self):
        idx = self.gecmis_liste.currentIndex()
        if idx.isValid():
            self._gecmis_kullan(idx)

    def _gecmis_tazele(self):
        archive_ui.refresh_history(self)

    def _gecmis_kullan(self, idx):
        query, values = self._gecmis_veri(self.gecmis_model.item(idx.row()))
        controls = (self.arama_kutu, self.yil_filtre, self.tur_filtre, self.sirket_filtre,
                    self.etiket_filtre)
        for control in controls:
            control.blockSignals(True)
        self.arama_kutu.setText(query)
        self.yil_filtre.setText(values.get("yil", ""))
        self.tur_filtre.setCurrentIndex(max(0, self.tur_filtre.findText(values.get("tur", ""))))
        self.sirket_filtre.setText(values.get("klasor", ""))
        self.etiket_filtre.setText(values.get("etiket", ""))
        for control in controls:
            control.blockSignals(False)
        self._sorgu_alanlari = set()
        self.nav.setCurrentRow(0)
        self._ara_simdi()

    def _gecmis_sil(self):
        idx = self.gecmis_liste.currentIndex()
        if idx.isValid():
            hist_mod.delete(self.con, self.gecmis_model.item(idx.row()).data())
            self._gecmis_tazele()

    def _gecmis_temizle(self):
        if QMessageBox.question(self, t("Geçmiş"), t("Tüm arama geçmişi silinsin mi?")) \
                == QMessageBox.Yes:
            hist_mod.clear(self.con)
            self._gecmis_tazele()

    # -- yedekler: liste + geri yukleme --
    def _yedek_bolumu(self, k):
        """Backup list and actions; appended at the end of the Settings page."""
        bas = QHBoxLayout()
        bas.setSpacing(9)
        bas.addWidget(bolum(t("Yedekler")))
        bas.addStretch(1)
        yeni = QPushButton(t("Yedek oluştur"))
        yeni.setProperty("birincil", True)
        yeni.clicked.connect(self._yedek_al)
        bas.addWidget(yeni)
        geri = QPushButton(t("Geri yükle"))
        geri.clicked.connect(self._geri_yukle)
        bas.addWidget(geri)
        k.addLayout(bas)
        yuzey = QFrame()
        yuzey.setObjectName("card")
        yuzey_layout = QVBoxLayout(yuzey)
        yuzey_layout.setContentsMargins(6, 6, 6, 6)
        yuzey_layout.setSpacing(0)
        self.yedek_model = QStandardItemModel()
        self.yedek_liste = QListView()
        self.yedek_liste.setObjectName("cardList")
        self.yedek_liste.setItemDelegate(CardDelegate(self.yedek_liste, "backup"))
        self.yedek_liste.setModel(self.yedek_model)
        self.yedek_liste.setSpacing(2)
        self.yedek_panel = QStackedWidget()
        self.yedek_panel.addWidget(self.yedek_liste)
        self.yedek_panel.addWidget(EmptyState(t("Arama bilgilerinizi koruyun"), t("Henüz bir yedek yok. “Yedek oluştur” ile\nbu kasanın bir kopyasını saklayabilirsiniz."), "backup"))
        yuzey_layout.addWidget(self.yedek_panel, 1)
        k.addWidget(yuzey, 1)
        self.yedek_bilgi = QLabel(t("Yedekler bu bilgisayarda saklanır. Kaynak belgelerinizi içermez."))
        self.yedek_bilgi.setProperty("ikincil", True)
        self.yedek_bilgi.setWordWrap(True)
        k.addWidget(self.yedek_bilgi)
        self._yedek_tazele()

    def _guncelleme_bolumu(self, k):
        """Updates: status line + check/download/cancel and progress."""
        bas = QHBoxLayout()
        bas.setSpacing(9)
        bas.addWidget(bolum(t("Güncellemeler")))
        k.addLayout(bas)
        self.update_durum = label("", "ikincil")
        self.update_durum.setWordWrap(True)
        self.update_denetle_btn = QPushButton(t("Güncellemeyi denetle"))
        self.update_denetle_btn.clicked.connect(lambda: self._guncelleme_denetle())
        self.update_indir_btn = QPushButton(t("İndir ve kur"))
        self.update_indir_btn.setProperty("birincil", True)
        self.update_indir_btn.clicked.connect(self._guncelleme_indir)
        self.update_iptal_btn = QPushButton(t("İptal"))
        self.update_iptal_btn.clicked.connect(self._guncelleme_iptal)
        if not self._guncelleme_yapilabilir():
            self.update_denetle_btn.setVisible(False)
            if paths.is_portable():
                self.update_durum.setText(
                    t("Taşınabilir (portable) sürüm: yeni sürümü GitHub Releases üzerinden portable ZIP olarak indirip PortableData klasörünüzü koruyarak güncelleyebilirsiniz."))
            else:
                self.update_durum.setText(
                    t("Bu kopya kaynak koddan çalışıyor; güncelleme denetimi kurulu sürümde kullanılabilir."))
        else:
            self.update_durum.setText(t("Sürüm {__version__} kurulu.", __version__=__version__))
        self.update_indir_btn.setVisible(False)
        self.update_iptal_btn.setVisible(False)
        self.update_bar = ilerleme_cubugu()
        self.update_bar.setVisible(False)
        k.addWidget(ayar_satiri(
            t("Sürüm"), t("Yeni sürüm çıktığında buradan indirilir; kurulum kendiliğinden tamamlanır."),
            self._denetim_satiri(self.update_denetle_btn,
                                 self.update_indir_btn, self.update_iptal_btn)))
        k.addWidget(self.update_durum)
        k.addWidget(self.update_bar)

    def _yedek_dizin(self):
        if paths.is_portable():
            try:
                if Path(self.kasa_yolu).resolve() == paths.vault_db().resolve():
                    return str(paths.backups_dir())
            except OSError:
                pass
        d = os.path.join(os.path.dirname(os.path.abspath(self.kasa_yolu)), "..", "Backups")
        return os.path.abspath(d)

    def _yedek_tazele(self):
        archive_ui.refresh_backups(self)

    def _yedek_al(self):
        if self.con is None: return
        path=self.kasa_yolu; directory=self._yedek_dizin(); roots=self._kokler()
        self.durum.showMessage(t('Yedek oluşturuluyor…'))
        def ready(path):
            self.durum.showMessage(t('Yedek oluşturuldu ve doğrulandı: {path}', path=path))
            self._yedek_tazele()
        archive_ui.job(self,'backup_create',lambda con:backup_mod.create_backup(con,path,None,directory,manual=True,forbid_under=roots),ready,writable=True)

    def _yedek_acilir(self, yol, _sifre=None):
        """Can the backup open and verify (legacy backups may need a password)."""
        try:
            return backup_mod.verify_backup(yol, _sifre)["ok"]
        except Exception:
            return False

    def _geri_yukle(self):
        if not self._exclusive_ready():
            return
        idx = self.yedek_liste.currentIndex()
        if not idx.isValid():
            return
        yol = self.yedek_model.item(idx.row()).data()
        from . import vault as _v
        if _v.is_encrypted(yol):
            # 0.10.9 parolasiz kurulumun yedegi ic anahtarla acilir: sorma.
            from . import vault_convert as _vc
            try:
                _sessiz = bool(_vc.verify_encrypted(yol, _vc.SIFRESIZ_ANAHTAR).get("ok"))
            except RuntimeError:
                _sessiz = False
            if _sessiz:
                backup_password = _vc.SIFRESIZ_ANAHTAR
            else:
                # Eski sifreli yedek: yalniz bu geri yukleme icin parola sorulur.
                from PySide6.QtWidgets import QInputDialog
                parola, kabul = QInputDialog.getText(
                    self, t("Geri yükle"), t("Bu yedek eski şifreli biçimde; yedek parolasını girin:"),
                    echo=QLineEdit.Password)
                if not kabul or not parola:
                    return
                backup_password = parola
        else:
            backup_password = None
        if QMessageBox.question(
                self, t("Geri yükle"),
                t("Mevcut kasa rollback'e alınacak ve seçili yedek açılacak.\nDevam edilsin mi?")) \
                != QMessageBox.Yes:
            return
        path=self.kasa_yolu
        def restore(con):
            con.close()
            return backup_mod.restore_replace(path,None,yol,os.path.join(os.path.dirname(path),'staging'),backup_password=backup_password)
        def reopen(message):
            self.centralWidget().setEnabled(True)
            self._kasa_ac()
            if hasattr(self, "_list_cache"):
                self._list_cache.clear()
            self.sonuclar = []
            if hasattr(self, "sonuc_model"):
                self.sonuc_model.clear()
            if hasattr(self, "onizleme"):
                self.onizleme.temizle()
            self._yedek_tazele()
            if hasattr(self, "_kok_tazele"):
                self._kok_tazele()
            if hasattr(self, "_gecmis_tazele"):
                self._gecmis_tazele()
            if hasattr(self, "_scan_history_refresh"):
                self._scan_history_refresh()
            if hasattr(self, "_izleme_baslat"):
                self._izleme_baslat()
            self._durum_yaz()
            self.durum.showMessage(message)
        self.con.close(); self.con=None
        archive_ui.job(self,'restore',restore,lambda result:reopen(t("Geri yükleme tamamlandı: {files} dosya", files=result['kasa_counts'].get('files','?'))),writable=True,failed=lambda error:reopen(t('Geri yükleme başarısız; mevcut kasa korunuyor: {error}', error=error)))
        self.centralWidget().setEnabled(False)
        self.durum.showMessage(t('Yedek doğrulanıyor ve geri yükleniyor…'))

    # -- ayarlar: bolum basliklari + kil payi ayiricili satirlar --
    def _ekran_ayarlar(self):
        w = QWidget()
        outer = QVBoxLayout(w)
        outer.setContentsMargins(22, 18, 22, 16)
        outer.setSpacing(12)

        def baslik(text):
            return label(text, "sectionTitle")

        def kategori_sayfasi(ad):
            sayfa_kutu = QWidget()
            sl = QVBoxLayout(sayfa_kutu)
            sl.setContentsMargins(0, 0, 4, 0)
            sl.setSpacing(10)
            kart = QFrame()
            kart.setObjectName("card")
            kl = QVBoxLayout(kart)
            kl.setContentsMargins(20, 14, 20, 16)
            kl.setSpacing(4)
            kl.addWidget(label(ad, "subheading"))
            kl.addWidget(bolme())
            sl.addWidget(kart)
            sl.addStretch(1)
            kaydir = QScrollArea()
            kaydir.setWidgetResizable(True)
            kaydir.setFrameShape(QScrollArea.NoFrame)
            kaydir.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            kaydir.setWidget(sayfa_kutu)
            self.ayar_yigin.addWidget(kaydir)
            self.ayar_nav.addItem(ad)
            return kl

        from . import ocr_setup
        govde = QHBoxLayout()
        govde.setContentsMargins(0, 0, 0, 0)
        govde.setSpacing(16)
        self.ayar_nav = QListWidget()
        self.ayar_nav.setObjectName("settingsNav")
        self.ayar_nav.setFixedWidth(195)
        self.ayar_nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.ayar_yigin = QStackedWidget()
        govde.addWidget(self.ayar_nav, 0)
        govde.addWidget(self.ayar_yigin, 1)
        outer.addLayout(govde, 1)

        # Kategori 0: Görünüm ve dil
        k_genel = kategori_sayfasi(t("Görünüm ve dil"))
        self.dil_secici = QComboBox()
        for kod, ad, _qt, _yerel in theme.LANGUAGES:
            self.dil_secici.addItem(ad, kod)
        _metin = self.dil_secici.fontMetrics()
        self.dil_secici.setMinimumWidth(max(
            _metin.horizontalAdvance(self.dil_secici.itemText(i))
            for i in range(self.dil_secici.count())) + 64)
        self.dil_secici.setMinimumHeight(_metin.height() + 18)
        self.dil_secici.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.dil_secici.view().setMinimumWidth(self.dil_secici.minimumWidth())
        self.dil_secici.setAccessibleName(t("Arayüz dili"))
        _kayitli_dil = theme.resolve_language(
            identity.appearance_settings().value("language", theme.DEFAULT_LANGUAGE))
        self.dil_secici.setCurrentIndex(max(0, self.dil_secici.findData(_kayitli_dil)))
        self.dil_secici.currentIndexChanged.connect(self._dil_kaydet)
        self.dil_notu = label(t("Dil değişikliği bir sonraki açılışta geçerli olur."), "ikincil")
        self.dil_notu.setWordWrap(True)
        k_genel.addWidget(ayar_satiri(t("Arayüz dili"), t("Menüler, düğmeler ve iletiler bu dilde gösterilir."), self.dil_secici))
        k_genel.addWidget(self.dil_notu)
        self.ayar_tema_sec = QComboBox()
        for caption, value in [(t("Sistem teması"), "sistem"), (t("Açık tema"), "acik"), (t("Koyu tema"), "koyu")]:
            self.ayar_tema_sec.addItem(caption, value)
        self.ayar_tema_sec.setCurrentIndex(max(0, self.ayar_tema_sec.findData(migrate.get_setting(self.con, "tema", "sistem"))))
        self.ayar_tema_sec.setAccessibleName(t("Tema"))
        self.ayar_tema_sec.currentIndexChanged.connect(lambda _: self._tema_degistir(self.ayar_tema_sec.currentData()))
        k_genel.addWidget(ayar_satiri(t("Tema"), t("Pencerenin açık, koyu veya sistem görünümü. Sol menüdeki seçimle aynıdır."), self.ayar_tema_sec))

        # Kategori 1: Tarama ve izleme
        k_tarama = kategori_sayfasi(t("Tarama ve izleme"))
        self.scan_time_edit = QTimeEdit()
        self.scan_time_edit.setDisplayFormat("HH:mm")
        self.scan_time_edit.setAccessibleName(t("Günlük tarama saati"))
        try:
            value = QTime(int(migrate.get_setting(self.con, "saat", "12")), int(migrate.get_setting(self.con, "dakika", "30")))
            self.scan_time_edit.setTime(value if value.isValid() else QTime(12, 30))
        except ValueError:
            self.scan_time_edit.setTime(QTime(12, 30))
        self.planli_tarama = QCheckBox()
        self.planli_tarama.setChecked(migrate.get_setting(self.con, "planli_tarama", "0") == "1")
        self.planli_tarama.setAccessibleName(t("Saatli taramayı etkinleştir"))
        k_tarama.addWidget(ayar_satiri(
            t("Saatli taramayı etkinleştir"),
            t("Yalnız uygulama bu saatte açıksa çalışır; kaçırılan taramalar sonradan başlatılmaz."),
            self.planli_tarama))
        k_tarama.addWidget(ayar_satiri(t("Günlük tarama saati"), t("Saatli tarama etkinken geçerlidir; seçtiğiniz saatte çalışır."), self.scan_time_edit))
        self.otostart = QCheckBox()
        if paths.is_portable():
            startup_command = None
            self.otostart.setChecked(False)
            self.otostart.setEnabled(False)
            k_tarama.addWidget(ayar_satiri(
                t("Windows açılışında başlat"),
                t("Taşınabilir (portable) sürümde otomatik başlatma kapalıdır."),
                self.otostart))
        else:
            startup_command = sched.autostart_get(identity.APP_IDENTITY)
            self.otostart.setChecked(startup_command is not None)
            k_tarama.addWidget(ayar_satiri(
                t("Windows açılışında başlat"),
                t("Oturum açıldığında DeepFind kendiliğinden başlar."),
                self.otostart))
        self.canli_izleme = QCheckBox()
        self.canli_izleme.setChecked(migrate.get_setting(self.con, "canli_izleme", "1") == "1")
        k_tarama.addWidget(ayar_satiri(t("Değişen klasörleri canlı izle"), t("Değişiklik olunca haber verir; kendiliğinden tarama başlatmaz."), self.canli_izleme))
        self.tepsiye = QCheckBox()
        self.tepsiye.setChecked(migrate.get_setting(self.con, "tepsiye", "1") == "1")
        k_tarama.addWidget(ayar_satiri(t("Kapatınca tepsiye küçült"), t("Program arka planda çalışmaya devam eder."), self.tepsiye))
        import sys
        self.startup_status = label(
            t("Açılış kaydı eski paket yolunu gösteriyor; Kaydet ile güncelleyin.")
            if startup_command and getattr(sys, "frozen", False)
            and os.path.normcase(sys.executable) not in os.path.normcase(startup_command)
            else "", "ikincil")
        self.startup_status.setVisible(bool(self.startup_status.text()))
        k_tarama.addWidget(self.startup_status)

        k_tarama.addWidget(baslik(t("Tüketim")))
        self.tuketim_klasoru = QLineEdit()
        self.tuketim_klasoru.setMinimumWidth(240)
        self.tuketim_klasoru.setPlaceholderText(t("Boşsa kapalı"))
        self.tuketim_klasoru.setText(migrate.get_setting(self.con, "tuketim_klasoru", ""))
        self.tuketim_sec_btn = QPushButton(t("Seç"))
        self.tuketim_sec_btn.setProperty("kucuk", True)
        self.tuketim_sec_btn.clicked.connect(self._tuketim_sec)
        k_tarama.addWidget(ayar_satiri(t("Gelen klasörü"), t("Yeni evrakın düştüğü izlenen klasör."), self._denetim_satiri(self.tuketim_klasoru, self.tuketim_sec_btn)))
        self.tuketim_hedefi = QLineEdit()
        self.tuketim_hedefi.setMinimumWidth(240)
        self.tuketim_hedefi.setPlaceholderText(t("Taşınacak arşiv klasörü"))
        self.tuketim_hedefi.setText(migrate.get_setting(self.con, "tuketim_hedefi", ""))
        self.tuketim_hedef_sec_btn = QPushButton(t("Seç"))
        self.tuketim_hedef_sec_btn.setProperty("kucuk", True)
        self.tuketim_hedef_sec_btn.clicked.connect(self._tuketim_hedef_sec)
        k_tarama.addWidget(ayar_satiri(t("Arşiv hedefi"), t("Evrakın taşınacağı arşiv klasörü."), self._denetim_satiri(self.tuketim_hedefi, self.tuketim_hedef_sec_btn)))

        k_tarama.addWidget(baslik(t("Etiket kuralları")))
        self.kural_liste = QListWidget()
        self.kural_liste.setObjectName("cardList")
        self.kural_liste.setMaximumHeight(110)
        k_tarama.addWidget(self.kural_liste)
        self.kural_etiket = QLineEdit()
        self.kural_etiket.setPlaceholderText("etiket")
        self.kural_etiket.setFixedWidth(110)
        self.kural_kelimeler = QLineEdit()
        self.kural_kelimeler.setPlaceholderText("kelime1, kelime2")
        self.kural_kip = QComboBox()
        self.kural_kip.addItems(["any", "all"])
        self.kural_ekle_btn = QPushButton(t("Ekle"))
        self.kural_ekle_btn.setProperty("kucuk", True)
        self.kural_ekle_btn.clicked.connect(self._kural_ekle)
        self.kural_sil_btn = QPushButton(t("Sil"))
        self.kural_sil_btn.setProperty("kucuk", True)
        self.kural_sil_btn.clicked.connect(self._kural_sil)
        kural_satir = QWidget()
        ks = QHBoxLayout(kural_satir)
        ks.setContentsMargins(0, 6, 0, 8)
        ks.setSpacing(8)
        ks.addWidget(self.kural_etiket)
        ks.addWidget(self.kural_kelimeler, 1)
        ks.addWidget(self.kural_kip)
        ks.addWidget(self.kural_ekle_btn)
        ks.addWidget(self.kural_sil_btn)
        k_tarama.addWidget(label(t("Kelime eşleşince etiket kendiliğinden eklenir."), "ikincil"))
        k_tarama.addWidget(kural_satir)

        # Kategori 2: Motor ve OCR
        k_motor = kategori_sayfasi(t("Motor ve OCR"))
        self.motor_secici = QComboBox()
        from . import engine as _engine
        _kurulu = {row["key"]: row for row in _engine.motor_secenekleri()}
        for _anahtar, _baslik, _aciklama in self._motor_secenekleri():
            _row = _kurulu.get(_anahtar, {})
            _metin = _baslik if _row.get("installed") else _baslik + " — " + t("kurulu değil")
            self.motor_secici.addItem(_metin, _anahtar)
        _kayitli_motor = migrate.get_setting(self.con, "embedding_backend", "auto")
        self.motor_secici.setCurrentIndex(max(0, self.motor_secici.findData(_kayitli_motor)))
        self.motor_secici.setAccessibleName(t("Çalışma motoru"))
        self.motor_notu = label(t("Seçim kaydedilir ve motor yeniden başlatılır."), "ikincil")
        self.motor_notu.setWordWrap(True)
        k_motor.addWidget(ayar_satiri(t("Çalışma motoru"), t("Anlamsal aramanın hangi birimde çalışacağı."), self.motor_secici))
        k_motor.addWidget(self.motor_notu)
        self.motor_secici.currentIndexChanged.connect(self._motor_degistir)
        hazir = ocr_setup.ready()[0]
        self.ocr_status = label(t("Hazır") if hazir else t("Eksik"), "basari" if hazir else "hata")
        ocr_repair = QPushButton(t("Doğrula / onar"))
        ocr_repair.setProperty("kucuk", True)
        ocr_repair.clicked.connect(self._ocr_repair)
        k_motor.addWidget(ayar_satiri(t("OCR bileşenleri"), t("Türkçe metin tanıma durumu"), self._denetim_satiri(self.ocr_status, ocr_repair)))
        from .model_ui import install
        install(self, k_motor)

        # Kategori 3: Kasa ve yedekleme
        k_kasa = kategori_sayfasi(t("Kasa ve yedekleme"))
        k_kasa.addWidget(ayar_satiri(t("Kasa"), t("Bu bilgisayardaki kasa şifresiz açılır; giriş, kilit ve kurtarma anahtarı yoktur."),
                                     label(t("Şifresiz kasa"), "ikincil")))
        self._yedek_bolumu(k_kasa)
        self._guncelleme_bolumu(k_kasa)

        self.ayar_nav.currentRowChanged.connect(self.ayar_yigin.setCurrentIndex)
        self.ayar_nav.setCurrentRow(0)

        # Alt sabit kayıt çubuğu (her kategoride görünür)
        outer.addWidget(bolme())
        save_bar = QHBoxLayout()
        save_bar.setContentsMargins(0, 4, 0, 0)
        mode_suffix = " (Portable)" if paths.is_portable() else ""
        self.surum_bilgi = QLabel(f"DeepFind {__version__}{mode_suffix} · " + t("Yerel çalışır; kasa şifresizdir"))
        self.surum_bilgi.setProperty("ikincil", True)
        save_bar.addWidget(self.surum_bilgi)
        save_bar.addStretch(1)
        self.ayar_kaydet_btn = QPushButton(t("Kaydet"))
        self.ayar_kaydet_btn.setProperty("birincil", True)
        self.ayar_kaydet_btn.clicked.connect(self._ayar_kaydet)
        save_bar.addWidget(self.ayar_kaydet_btn)
        outer.addLayout(save_bar)
        self.settings_page = w
        self.yigin.addWidget(w)
        self._kural_tazele()

    def _denetim_satiri(self, *widgets):
        kutu = QWidget()
        row = QHBoxLayout(kutu)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        for i, widget in enumerate(widgets):
            row.addWidget(widget, 1 if i == 0 and widget.__class__.__name__ in ("QLineEdit",) else 0)
        return kutu














    @staticmethod
    def _motor_secenekleri():
        """Engine choices in plain language; installed state comes from disk."""
        return [
            ("auto", t("Önerilen: otomatik (ekran kartı, olmazsa işlemci)"),
             t("Ekran kartını dener; uygun değilse arama işlemciye geçer.")),
            ("cpu", t("Yalnız işlemci (CPU)"),
             t("Her bilgisayarda çalışır, ekran kartı olanlarda daha yavaştır.")),
            ("vulkan", t("Ekran kartı (Vulkan)"),
             t("Uygun kart ya da sürücü yoksa arama başlamaz.")),
            ("cuda", t("NVIDIA ekran kartı (CUDA)"),
             t("İsteğe bağlı bileşen; indirilmeden kullanılamaz.")),
        ]

    def _dil_kaydet(self):
        """Store the language choice; it applies on the next start."""
        kod = self.dil_secici.currentData() or theme.DEFAULT_LANGUAGE
        identity.appearance_settings().setValue("language", kod)
        self.dil_notu.setText(t("Dil kaydedildi: {language}. Yeni dil bir sonraki açılışta geçerli olur.",
                                language=self.dil_secici.currentText()))

    def _motor_degistir(self):
        """Persist the engine choice and restart the model on the new backend."""
        from . import engine
        backend = self.motor_secici.currentData() or "auto"
        migrate.set_setting(self.con, "embedding_backend", backend)
        engine.set_backend(backend)
        self.motor_notu.setText(t("Motor seçimi kaydedildi: {motor}. Sonraki aramada yeniden başlatılır.",
                                  motor=self.motor_secici.currentText()))

    def _ayar_kaydet(self):
        migrate.set_setting(self.con, "saat", str(self.scan_time_edit.time().hour()))
        migrate.set_setting(self.con, "planli_tarama", "1" if self.planli_tarama.isChecked() else "0")
        migrate.set_setting(self.con, "dakika", str(self.scan_time_edit.time().minute()))
        saat_metni = f"{self.scan_time_edit.time().hour():02d}:{self.scan_time_edit.time().minute():02d}"
        self.tarama_time.setText(saat_metni)
        if hasattr(self, "_stat_hucreleri"):
            self._stat_hucreleri[1].deger.setText(saat_metni)
        onceki_izleme = migrate.get_setting(self.con, "canli_izleme", "1")
        migrate.set_setting(self.con, "canli_izleme", "1" if self.canli_izleme.isChecked() else "0")
        if ("1" if self.canli_izleme.isChecked() else "0") != onceki_izleme:
            if self.canli_izleme.isChecked():
                self._izleme_baslat()
            else:
                self._izleme_durdur()
        migrate.set_setting(self.con, "tepsiye", "1" if self.tepsiye.isChecked() else "0")
        kaydir = self.tuketim_klasoru.text().strip()
        hedef = self.tuketim_hedefi.text().strip()
        if kaydir and not os.path.isdir(kaydir):
            QMessageBox.warning(self, t("Tüketim"), t("Tüketim klasörü bulunamadı."))
            return
        if hedef and not os.path.isdir(hedef):
            QMessageBox.warning(self, t("Tüketim"), t("Tüketim hedefi bulunamadı."))
            return
        if bool(kaydir) != bool(hedef):
            QMessageBox.warning(self, t("Tüketim"), t("Klasör ve hedef birlikte verilmeli (boş = kapalı)."))
            return
        migrate.set_setting(self.con, "tuketim_klasoru", kaydir)
        migrate.set_setting(self.con, "tuketim_hedefi", hedef)
        # Kilit ozelligi kaldirildi: eski "kilit_suresi" tercihi etkisiz "0" tutulur.
        migrate.set_setting(self.con, "kilit_suresi", "0")
        if not paths.is_portable():
            try:
                if self.otostart.isChecked():
                    import sys
                    if not getattr(sys, "frozen", False):
                        raise RuntimeError(t("Otomatik başlatma paketlenmiş EXE üzerinden etkinleştirilmelidir."))
                    sched.autostart_set(identity.APP_IDENTITY, sys.executable, self.kasa_yolu)
                    self.startup_status.clear()
                    self.startup_status.hide()
                else:
                    sched.autostart_clear(identity.APP_IDENTITY)
                    self.startup_status.clear()
                    self.startup_status.hide()
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, t("Otomatik başlatma"), t("Yazılamadı: {e}", e=e))
        QMessageBox.information(self, t("Ayarlar"), t("Kaydedildi."))

    def _ocr_repair(self):
        if not self._exclusive_ready():
            return
        from .ocr_setup_ui import prepare_ocr
        from . import ocr_setup
        if prepare_ocr(self):
            count = ocr_setup.reopen_deferred(self.con)
            self.ocr_status.setText(t("OCR kullanıma hazır"))
            QMessageBox.information(self, "OCR", t("Bileşenler hazır. {count} ertelenmiş OCR işi yeniden denenebilir.", count=count))
        else:
            self.ocr_status.setText(t("OCR bileşenleri eksik"))

    def _exclusive_ready(self):
        if self.con is None:
            return False
        if (self.isci_thread is not None or self._search_thread is not None
                or self._debounce.isActive() or self._pending_search is not None
                or self.file_debounce.isActive()
                or self.onizleme.busy() or self._jobs or self._kaldir_thread is not None
                or self._haric_thread is not None):
            QMessageBox.information(self, t("İşlem sürüyor"), t("Devam eden tarama, arama, hariç/kök kaldırma veya önizlemenin bitmesini bekleyin. Taramayı iptal edebilirsiniz."))
            return False
        return True

    # -- ekran/durum/tepsi/kilit --
    def _saglik_tazele(self):
        if self.con is None or not hasattr(self, "_saglik_btnleri"):
            return
        try:
            sayilar = dict(self.con.execute(
                "SELECT index_status, count(*) FROM files GROUP BY index_status").fetchall())
        except Exception:
            sayilar = {}
        for durum_kod, (btn, etiket) in self._saglik_btnleri.items():
            btn.setText(f"{etiket}: {sayilar.get(durum_kod, 0)}")

    def _taranmis_filtre_ac(self, durum_kod):
        self.nav.setCurrentRow(4)
        idx = self.file_status.findData(durum_kod)
        if idx >= 0:
            self.file_status.setCurrentIndex(idx)

    def _ekran(self, i):
        started = time.perf_counter()
        if i < 0 or i >= self.yigin.count():
            return
        self.yigin.setCurrentIndex(i)
        anahtar = EKRAN_ANAHTARLARI[i]
        baslik = t(EKRAN_ADLARI[i])
        self.head_bar.baslik.setText(baslik)
        aciklama = sayfa_aciklama(anahtar)
        self.head_bar.aciklama.setText(aciklama)
        self.head_bar.aciklama.setVisible(bool(aciklama))
        if anahtar == 'arama':
            QTimer.singleShot(0, lambda: self.arama_kutu.setFocus(Qt.ShortcutFocusReason)
                              if getattr(self, "arama_kutu", None) is not None else None)
        if anahtar == 'tarama':
            try:
                self._turleri_tazele()
                self._saglik_tazele()
            except Exception:
                pass
            if self.isci_thread is not None:
                self._scan_show()
        if anahtar == 'gecmis':
            self._gecmis_tazele()
        elif anahtar == 'dosyalar':
            self._files_refresh(reset=True)
        elif anahtar == 'kaynaklar':
            self._kok_tazele()
            self._haric_tazele()
        elif anahtar == 'ayarlar':
            self._yedek_tazele()
            from .model_ui import refresh_coverage
            refresh_coverage(self)
        QTimer.singleShot(0, lambda: diagnostics.record('tab_ready_ms', str(round((time.perf_counter() - started) * 1000))))

    def _durum_yaz(self):
        try:
            kok_sayi = len(self._kokler())
        except Exception:
            kok_sayi = 0
        son = migrate.get_setting(self.con, "son_tarama", "—") if self.con else "—"
        self.durum.showMessage(t("Kasa açık • {kok_sayi} kök • Son tarama: {son}", kok_sayi=kok_sayi, son=son))

    def _tema_degistir(self, mode):
        diagnostics.record("theme", mode if mode in ("sistem", "acik", "koyu") else "unknown")
        theme.apply(QApplication.instance(), mode)
        try:
            migrate.set_setting(self.con, "tema", mode)
        except Exception:
            pass
        # Ust cubuk + Ayarlar secimi ayni kalir: etiket, gorunen tema, kayit eslesir.
        for secici in (getattr(self, "tema_sec", None), getattr(self, "ayar_tema_sec", None)):
            try:
                if secici is not None and secici.currentData() != mode:
                    secici.blockSignals(True)
                    secici.setCurrentIndex(max(0, secici.findData(mode)))
                    secici.blockSignals(False)
            except Exception:
                try:
                    secici.blockSignals(False)
                except Exception:
                    pass
        if getattr(self, "_toast", None) is not None:
            self._toast.goster(f"{self.tema_sec.currentText()} uygulandı.")
        self.durum.showMessage(f"{self.tema_sec.currentText()} uygulandı.")
        QTimer.singleShot(0, self._tema_yenile)
        QTimer.singleShot(0, lambda: self.onizleme.yenile())

    def _tepsi(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tepsi = None
            return
        self.tepsi = QSystemTrayIcon(self)
        self._tray_frames = theme.scan_icons()
        self._tray_frame = 0
        self._tray_timer = QTimer(self)
        self._tray_timer.setInterval(150)
        self._tray_timer.timeout.connect(self._tray_tick)
        self.tepsi.setIcon(theme.app_icon())
        self.tepsi.setToolTip(t("DeepFind • Yerel belge arşivi"))
        m = QMenu(self)
        self._tray_menu = m
        for ad, fn in ((t("Aç"), self._bring_forward), (t("Hızlı arama…"), self._hizli_arama_ac),
                       (t("Şimdi tara"), self._tara_baslat), (t("Çıkış"), self._cikis)):
            a = QAction(ad, self)
            a.triggered.connect(fn)
            m.addAction(a)
            if ad == t("Şimdi tara"):
                self._tray_scan_action = a
        self.tepsi.setContextMenu(m)
        self.tepsi.activated.connect(self._tray_activated)
        self.tepsi.show()

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self._bring_forward()

    def _bring_forward(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _scan_metrics_update(self, data):
        data = dict(data)
        if data.get('inventory_ready'):
            data['documents_remaining'] = max(0,data.get('documents_total',0)-data.get('documents_done',0))
        for key, value in self.scan_metrics.items():
            value.setText('—' if key in ('documents_done','documents_remaining') and not data.get('inventory_ready') else f"{data.get(key, 0):,}")

    def _scan_show(self):
        if self._locked:
            return
        self.scan_dialog.show()
        self.scan_dialog.raise_()
        self.scan_dialog.activateWindow()

    def _scan_paused(self, paused):
        if self._locked or self._scan_status == "cancelling":
            return
        self._scan_state("paused" if paused else "running")
        self.tarama_bilgi.setText(t("Tarama duraklatıldı.") if paused else t("Tarama sürüyor…"))
        self.popup_status.setText(self.tarama_bilgi.text())

    def _scan_state(self, state):
        self._scan_status = state
        text = {"running": t("Tarama sürüyor…"), "pausing": t("Duraklatılıyor…"),
                "paused": t("Tarama duraklatıldı"), "cancelling": t("İptal ediliyor…")}.get(state)
        self.tara_btn.setText(text or t("Şimdi tara"))
        if hasattr(self, "_stat_hucreleri"):
            self._stat_hucreleri[2].deger.setText(text or t("Hazır"))
        item = self.nav.item(2)
        item.setText("" if self._collapsed else text or t("Tarama"))
        item.setToolTip(text or t("Tarama"))
        if hasattr(self, "_tray_scan_action"):
            self._tray_scan_action.setText(text or t("Şimdi tara"))
        if getattr(self, "tepsi", None) is not None:
            self.tepsi.setToolTip("DeepFind • " + ("Kasa kilitli" if self._locked else text or t("Yerel belge arşivi")))
            if state in ("running", "pausing", "cancelling"):
                self._tray_timer.start()
            else:
                self._tray_timer.stop()
                self.tepsi.setIcon(theme.scan_icons(paused=True)[0] if state == "paused" else theme.app_icon())

    def _tray_tick(self):
        self._tray_frame = (self._tray_frame + 1) % len(self._tray_frames)
        self.tepsi.setIcon(self._tray_frames[self._tray_frame])

    def _zamanlayici_kontrol(self, ilk=False):
        """Scheduled scan: only when the window is open at the scheduled time.

        Rules: opt-in, never on install/first run/restart, never a catch-up for a
        missed slot, never a second job or a queue while a scan is running.
        """
        if self._locked or self.con is None:
            return
        if not self.isVisible():
            # Only a visible session counts; a tray-only background process
            # (window closed) never starts a scheduled scan.
            return
        if not self._kokler():
            return
        try:
            if migrate.get_setting(self.con, "planli_tarama", "0") != "1":
                return
            saat = int(migrate.get_setting(self.con, "saat", "12"))
            dakika = int(migrate.get_setting(self.con, "dakika", "30"))
            # Kullanicinin sectigi saat degistirilmez: gizli cihaz gecikmesi yok.
            lag = 0
            son_txt = migrate.get_setting(self.con, "son_slot", "")
            son = dt.datetime.fromisoformat(son_txt) if son_txt else None
            kos, neden = sched.should_run(
                dt.datetime.now(), son, saat, dakika, lag,
                migrate.get_setting(self.con, "tarama_ele_alinan_gun", ""),
                baslangic=getattr(self, "_acilis", None))
        except Exception:
            return
        if neden == "kacirildi-atlandi":
            # Missed slot: mark the day handled so it is never caught up later.
            migrate.set_setting(self.con, "tarama_ele_alinan_gun", dt.date.today().isoformat())
            diagnostics.record("scheduled_scan_skipped")
            return
        if not kos:
            return
        if ilk:
            # Startup/restart alone never starts a scan; the next tick may.
            return
        busy = (self.isci_thread is not None or self._kaldir_thread is not None
                or self._haric_thread is not None)
        if busy:
            # No queue: today's slot is consumed without a second job.
            migrate.set_setting(self.con, "tarama_ele_alinan_gun", dt.date.today().isoformat())
            diagnostics.record("scheduled_scan_busy_skipped")
            self.durum.showMessage(t("Planlı tarama saati geldi ancak başka bir tarama sürüyor; ikinci tarama başlatılmadı."))
            return
        diagnostics.record("scheduled_scan_started")
        self._tara_baslat(automatic=True)

    def _cikis(self):
        diagnostics.record("exit")
        self._exiting = True
        self._izleme_durdur()
        if self._guncelleme_isci is not None:
            # A pending update job must not delay shutdown.
            self._guncelleme_isci.iptal_et()
        if self._guncelleme_thread is not None and self._guncelleme_thread.isRunning():
            self._guncelleme_thread.quit()
            if not self._guncelleme_thread.wait(2000):
                self.hide()
                QTimer.singleShot(100, self._cikis)
                return
        self._durdurulan_threadler = [
            th for th in getattr(self, "_durdurulan_threadler", []) if th.isRunning()
        ]
        if self._durdurulan_threadler:
            self.hide()
            QTimer.singleShot(100, self._cikis)
            return
        self._job_generation+=1
        self._job_pending.clear()
        for worker in self._jobs: worker.stop.set()
        if self._jobs:
            self.hide(); QTimer.singleShot(100,self._cikis); return
        from . import embed
        embed.close()
        if self.isci_thread is not None:
            if self.isci:
                self.isci.durdur()
            self.hide()
            self.isci_thread.finished.connect(self._cikis)
            return
        if self._search_thread is not None:
            self._search_thread.stop.set()
            self._search_thread.finished.connect(self._cikis)
            return
        if self._kaldir_thread is not None:
            self._kaldir_thread.finished.connect(self._cikis)
            return
        if self._haric_thread is not None:
            self._haric_thread.finished.connect(self._cikis)
            return
        if any(getattr(self, ad, None) is not None
               for ad in ("_thumb_loader", "_buyuk_loader", "_dosya_thumb_loader")):
            self._thumblari_durdur()
            QTimer.singleShot(100, self._cikis)
            return
        if self.onizleme.busy():
            self.onizleme.temizle()
            QTimer.singleShot(100, self._cikis)
            return
        self.scan_dialog.hide()
        if hasattr(self, "_tray_timer"):
            self._tray_timer.stop()
        self.close()
        QApplication.instance().quit()

    def closeEvent(self, ev):
        # Thumbnail loaders are light: here without delaying shutdown
        # they are finished. A running QThread object must not die with the window;
        # doing so crashes the Qt process (0xC0000409).
        self._thumblari_durdur()
        try:
            tepsiye = self.con is not None and \
                migrate.get_setting(self.con, "tepsiye", "1") == "1"
        except Exception:
            tepsiye = False
        if not self._exiting and tepsiye and getattr(self, "tepsi", None) is not None:
            diagnostics.record("hide_to_tray")
            self._save_window_geometry()
            ev.ignore()
            self.scan_dialog.hide()
            self.hide()
            return
        # its own loaders (page rail) before the preview object is destroyed
        # it is stopped; Qt crashes if a running QThread dies with the window.
        self.onizleme.temizle()
        self._durdurulan_threadler = [
            th for th in getattr(self, "_durdurulan_threadler", []) if th.isRunning()
        ]
        if (self.isci_thread is not None or self._search_thread is not None or self.onizleme.busy()
                or self._jobs or self._kaldir_thread is not None or self._haric_thread is not None
                or (self._guncelleme_thread is not None and self._guncelleme_thread.isRunning())
                or self._durdurulan_threadler
                or self._thumb_loader is not None or self._buyuk_loader is not None
                or self._dosya_thumb_loader is not None):
            ev.ignore()
            self._cikis()
            return
        from . import embed
        embed.close()
        self._save_window_geometry()
        try:
            if self.con is not None:
                vault.lock(self.con, os.path.dirname(os.path.abspath(self.kasa_yolu)))
        except Exception:
            pass
        self.con = None
        self._debounce.stop()
        self.scan_dialog.hide()
        if hasattr(self, "_tray_timer"):
            self._tray_timer.stop()
        self.scan_timer.stop()
        self._izleme_durdur()
        self.hareketsizlik.stop()
        self._schedule_timer.stop()
        if hasattr(self, "_lock_poll"):
            self._lock_poll.stop()
        if hasattr(self, "_unlock_dialog"):
            self._unlock_dialog.rejected.disconnect()
            self._unlock_dialog.close()
        if self.tepsi is not None:
            self.tepsi.hide()
        super().closeEvent(ev)
        QApplication.instance().removeEventFilter(self)
        if hasattr(self, "_oturum_filtresi"):
            QApplication.instance().removeNativeEventFilter(self._oturum_filtresi)
        try:
            import ctypes
            if getattr(self, "_wts_registered", False):
                ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(int(self.winId()))
        except Exception:
            pass
        if not self._exiting:
            QTimer.singleShot(0, QApplication.instance().quit)


def _instance_name(vault_path):
    import hashlib
    normalized = os.path.normcase(os.path.abspath(vault_path)).encode("utf-8")
    return "DeepFind-" + hashlib.sha256(normalized).hexdigest()[:24]


def _wake_existing(name):
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(1500):
        return False
    socket.disconnectFromServer()
    return True


def _serve_activation(app, name):
    QLocalServer.removeServer(name)  # The per-vault lock is already owned here.
    server = QLocalServer(app)
    if not server.listen(name):
        diagnostics.record("activation_server_failed")
        return None

    def incoming():
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            target = getattr(app, "_main_window", None)
            if target is not None:
                target._bring_forward()
            else:
                target = (getattr(app, "_login", None) or
                          getattr(app, "_setup", None) or
                          getattr(app, "_startup_dialog", None))
                if target is not None:
                    target.show()
                    target.raise_()
                    target.activateWindow()
            socket.deleteLater()
            diagnostics.record("activation")
    server.newConnection.connect(incoming)
    return server


def main(kasa_yolu=None, sifre=None):
    import argparse
    ap = argparse.ArgumentParser(prog="deepfind")
    ap.add_argument("--kasa", default=kasa_yolu)
    ap.add_argument("--tray", action="store_true")
    args, _bilinmeyen = ap.parse_known_args()
    if "--restarted" in _bilinmeyen:
        # Normal launch coming from the update watcher script: one-shot
        # no command: a fresh version just opens.
        diagnostics.install()
        diagnostics.record("update_restarted")
    app = QApplication.instance() or QApplication([])
    diagnostics.install()
    app.setApplicationName("DeepFind")
    app.setQuitOnLastWindowClosed(False)
    for _note in identity.migrate_all():
        print(_note, flush=True)
    theme.seed_language_from_installer(app)
    theme.restore_saved_language(app)
    theme.apply(app, identity.appearance_settings().value("theme", "sistem"))
    if not args.kasa:
        from .migration import default_vault_path
        args.kasa = str(default_vault_path())
    from PySide6.QtCore import QLockFile
    os.makedirs(os.path.dirname(os.path.abspath(args.kasa)), exist_ok=True)
    instance_lock = QLockFile(os.path.abspath(args.kasa) + ".app.lock")
    if not instance_lock.tryLock(0):
        if _wake_existing(_instance_name(args.kasa)):
            return 0
        QMessageBox.warning(None, t("DeepFind yanıt vermiyor"),
                            t("DeepFind işlemi açık görünüyor ancak pencereyi gösterme isteğine yanıt vermedi. ") +
                            t("Görev Yöneticisi'nde işlemi kontrol edin; tanı kaydı DeepFind/Logs/lifecycle.log içindedir."))
        return 1
    server = _serve_activation(app, _instance_name(args.kasa))
    app._activation_server = server
    diagnostics.record("instance_ready")
    setup = None
    if not os.path.exists(args.kasa):
        from .wizard import Sihirbaz
        while True:
            setup = Sihirbaz()
            app._setup = setup
            diagnostics.record("setup_dialog")
            sonuc = setup.exec()
            if sonuc == QDialog.Accepted:
                break
            if getattr(setup, "_dil_degisti", False):
                diagnostics.record("setup_language_changed")
                continue
            diagnostics.record("setup_cancelled")
            return 1
        diagnostics.record("setup_accepted")
        sifre = None
        os.makedirs(os.path.dirname(os.path.abspath(args.kasa)), exist_ok=True)
        diagnostics.record("setup_passwordless")
    if setup is not None:
        # Kurulumdaki model secenegi: bayrak "1" ise ve model eksikse indirme
        # penceresi acilir; "0" ise uygulama modelsiz acilir (Ayarlardan indirilir).
        try:
            from . import model_indir as _mi
            istek = ""
            bayrak_dosya = None
            if getattr(sys, "frozen", False):
                bayrak_dosya = os.path.join(os.path.dirname(sys.executable), "model-indir-iste.txt")
            if bayrak_dosya and os.path.isfile(bayrak_dosya):
                try:
                    with open(bayrak_dosya, encoding="utf-8") as fh:
                        istek = fh.read().strip()
                except OSError:
                    istek = ""
                try:
                    os.remove(bayrak_dosya)
                except OSError:
                    pass
            if _mi.gerekli_mi() and istek == "1":
                from .model_ui import indir_penceresi
                diagnostics.record("model_download_offered")
                indir_penceresi(None)
        except Exception as error:
            diagnostics.record("model_download_offer_failed", type(error).__name__)
        from .ocr_setup_ui import prepare_ocr
        diagnostics.record("ocr_prepare")
        if not prepare_ocr():
            diagnostics.record("ocr_unavailable")
            return 1
        diagnostics.record("ocr_ready")
        from .bootstrap import Bootstrap
        selection = dict(setup.secim)
        selection.pop("sifre", None)
        setup.secim.pop("sifre", None)
        setup.deleteLater()
        class StartupDialog(QDialog):
            @Slot()
            def mark_ready(self):
                app._startup["success"] = True

            @Slot(str)
            def failure(self, message):
                failed(message)

            @Slot()
            def open_main(self):
                if app._startup["success"]:
                    ready()

            def reject(self):
                if retry.isVisible():
                    app.quit()

            def closeEvent(self, event):
                if retry.isVisible():
                    event.accept()
                    app.quit()
                else:
                    event.ignore()

        progress = StartupDialog()
        app._startup_dialog = progress
        progress.setWindowTitle(t("DeepFind • Hazırlanıyor"))
        progress.setWindowIcon(theme.app_icon())
        progress.setMinimumWidth(480)
        content = QVBoxLayout(progress)
        content.setContentsMargins(28, 28, 28, 28)
        status = label(t("Çalışma alanınız hazırlanıyor…"), "subheading")
        content.addWidget(status)
        content.addWidget(label(t("Şifresiz kasa kuruluyor. Tamamlandığında DeepFind kendiliğinden açılacak."), "ikincil"))
        bar = ilerleme_cubugu()
        bar.setRange(0, 0)
        content.addWidget(bar)
        retry = QPushButton(t("Yeniden dene"))
        retry.hide()
        content.addWidget(retry)
        exit_button = QPushButton(t("Çıkış"))
        exit_button.hide()
        exit_button.clicked.connect(app.quit)
        content.addWidget(exit_button)
        progress.show()
        # Startup objects belong to the app until all signals are delivered.
        app._startup = {"dialog": progress, "lock": instance_lock}

        def failed(message):
            diagnostics.record("setup_failed")
            status.setText(message)
            bar.hide()
            retry.show()
            exit_button.show()

        def ready():
            try:
                diagnostics.record("setup_ready")
                pen = AnaPencere(args.kasa, sifre)
                app._main_window = pen
                pen._kok_tazele()
                pen.show()
                progress.hide()
                # No scan starts on its own: the user begins the first scan
                # from the Tarama page when ready (stability + schedule rules).
                diagnostics.record("setup_first_scan_deferred")
                QTimer.singleShot(0, lambda: (
                    pen._scan_show(),
                    pen.tarama_bilgi.setText(t("İlk taramayı başlatmak için “Şimdi tara”ya basın.")),
                ))
            except Exception as error:
                diagnostics.record("main_window_failed", type(error).__name__)
                failed(t("Çalışma alanı açılamadı: {error}", error=error))

        def prepare():
            status.setText(t("Çalışma alanınız hazırlanıyor…"))
            retry.hide()
            exit_button.hide()
            bar.show()
            thread = QThread(app)
            worker = Bootstrap(args.kasa, sifre, selection)
            worker.moveToThread(thread)
            app._startup.update(thread=thread, worker=worker)
            app._startup["success"] = False
            worker.done.connect(progress.mark_ready)
            worker.error.connect(progress.failure)
            worker.done.connect(thread.quit)
            worker.error.connect(thread.quit)
            worker.done.connect(worker.deleteLater)
            worker.error.connect(worker.deleteLater)
            thread.started.connect(worker.run)
            thread.finished.connect(progress.open_main)
            thread.finished.connect(thread.deleteLater)
            thread.start()

        retry.clicked.connect(prepare)
        progress.rejected.connect(lambda: None)  # Esc does not kill the process during preparation.
        QTimer.singleShot(0, prepare)
        try:
            return app.exec()
        finally:
            instance_lock.unlock()
            if server is not None:
                server.close()

    # Sifre kaldirildi: kasa dogrudan sifresiz acilir.
    if sifre is None:
        sifre = None
    try:
        vault.open_vault(args.kasa).close()
    except vault.EncryptedVaultError:
        from . import vault_convert as _vc
        sessiz = None
        try:
            sessiz = _vc.passwordless_convert(args.kasa)
        except Exception:
            sessiz = None
        if sessiz is None:
            from PySide6.QtWidgets import QInputDialog as _QID, QLineEdit as _QLE
            parola, kabul = _QID.getText(
                None, t("Eski şifreli kasa"),
                t("Bu kasa eski şifreli biçimde. Dönüştürmek için mevcut parolayı girin:"),
                echo=_QLE.Password)
            if not kabul or not parola:
                return 1
            try:
                _vc.convert(args.kasa, parola)
            except Exception as error:
                QMessageBox.critical(None, 'Kasa', f'Dönüşüm yapılamadı: {error}')
                return 2
            diagnostics.record("vault_converted_at_open")
        else:
            diagnostics.record("vault_converted_at_open_passwordless")
    from .ocr_setup_ui import prepare_ocr
    diagnostics.record("ocr_prepare")
    if not prepare_ocr():
        diagnostics.record("ocr_unavailable")
        return 1
    diagnostics.record("ocr_ready")
    from .startup import OpeningDialog
    opening = OpeningDialog(args.kasa,
                            os.path.abspath(os.path.join(os.path.dirname(args.kasa), '..', 'Backups')))
    opening.setWindowIcon(theme.app_icon())
    app._startup_dialog = opening
    result = opening.prepare()
    if opening.worker.error and not opening.worker.stop.is_set():
        QMessageBox.critical(None, 'Kasa', f'Açılamadı: {opening.worker.error}')
        return 2
    if result != QDialog.Accepted:
        return 1
    try:
        pen = AnaPencere(args.kasa, sifre, prepared=True)
        app._main_window = pen
    except Exception as error:
        diagnostics.record("main_window_failed", type(error).__name__)
        if opening is not None:
            opening.close()
        QMessageBox.critical(None, "Kasa", t("Açılamadı: {error}", error=error))
        return 2
    sifre = ""
    if not args.tray or pen.tepsi is None:
        pen.show()
    if opening is not None:
        opening.close()
    diagnostics.record("main_window_ready")
    if "--restarted" in sys.argv:
        # Update watcher waits for the verified stamp: same vault is open
        # (AnaPencere created it above), stamp follows after paint.
        QTimer.singleShot(10000, pen._guncelleme_dogrulandi_yaz)
    try:
        return app.exec()
    finally:
        instance_lock.unlock()
        if server is not None:
            server.close()
