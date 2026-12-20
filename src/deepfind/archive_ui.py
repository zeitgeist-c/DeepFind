"""Archive workspace composition and asynchronous, paged UI operations."""
import os
import threading
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QStandardItem
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QScrollArea,QPushButton,QLineEdit,
    QComboBox,QListView,QHBoxLayout,QSplitter,QFrame,QDialog,QLabel,QListWidget,QListWidgetItem)
from .ui import bolme, label, sayac, CardDelegate
from .tasks import DatabaseTask,list_files
from . import backup,history
from .theme import TABLES, t

_ALL_TYPES = {"tümü", *(table.get("tümü", "tümü") for table in TABLES.values())}


def history_filter_caption(values):
    fields = (("yil", "yıl:"), ("tur", "tür:"), ("klasor", "klasör:"), ("etiket", "etiket:"))
    return "  •  ".join(f"{t(label)}{values[key]}" for key, label in fields
                        if values.get(key) and (key != "tur" or values[key] not in _ALL_TYPES)) or t("Filtresiz arama")

STATUS={'pending':t('Bekliyor'),'ok':t('Tamamlandı'),'partial':t('Kısmi'),'encrypted':t('Kilitli'),
        'unsupported_content':t('İçerik motoru yok'),'corrupt':t('Hatalı'),'missing':t('Erişilemiyor'),'excluded':t('Hariç')}

def status_label(state):
    mapping = {
        'pending': 'Bekliyor',
        'ok': 'Aranabilir',
        'partial': 'Kısmi',
        'encrypted': 'Kilitli',
        'unsupported_content': 'İçerik motoru yok',
        'corrupt': 'Hatalı',
        'missing': 'Erişilemiyor',
        'excluded': 'Hariç',
    }
    return t(mapping[state]) if state in mapping else str(state or '')

def error_label(code):
    if not code:
        return ''
    mapping = {
        'REINDEX_PENDING': 'Yeniden işlenecek',
        'OCR_LOW_CONF': 'Düşük OCR kalitesi',
        'UNREADABLE_IMAGE': 'Görsel okunamadı',
    }
    return t(mapping[code]) if code in mapping else str(code)

def source_label(source):
    if not source:
        return t('—')
    if source == 'ok':
        return t('Kaynak erişilebilir')
    if source == 'missing':
        return t('Kaynak erişilemiyor')
    return t('Kaynak: {kaynak}', kaynak=source)

def job(window,key,operation,callback,writable=False,failed=None,with_stop=False):
    if (window.con is None and key!='restore') or window._locked or window._exiting: return
    previous=window._job_keys.get(key)
    if previous:
        previous.stop.set()
        window._job_pending[key]=(operation,callback,writable,failed,with_stop)
        return
    token=window._job_generation
    worker=DatabaseTask(window.kasa_yolu,window._sifre,operation,window,writable,with_stop)
    window._jobs.append(worker); window._job_keys[key]=worker
    def ready(value):
        if not window._locked and not window._exiting and token==window._job_generation and window._job_keys.get(key) is worker and key not in window._job_pending:
            callback(value)
    def error(message):
        if not window._locked and not window._exiting and token==window._job_generation and window._job_keys.get(key) is worker and key not in window._job_pending:
            if failed: failed(message)
            else: window.durum.showMessage('İşlem tamamlanamadı: '+message)
    def finished():
        if worker in window._jobs: window._jobs.remove(worker)
        if window._job_keys.get(key) is worker: window._job_keys.pop(key,None)
        worker.deleteLater()
        pending=window._job_pending.pop(key,None)
        if pending and not window._locked and not window._exiting:
            job(window,key,*pending[:2],writable=pending[2],failed=pending[3],with_stop=pending[4])
    worker.ready.connect(ready); worker.failed.connect(error); worker.finished.connect(finished); worker.start()

def scroll(widget):
    area=QScrollArea(); area.setWidgetResizable(True); area.setFrameShape(QScrollArea.NoFrame); area.setWidget(widget)
    area.setStyleSheet('QScrollArea {background:transparent; border:none;} QScrollArea > QWidget > QWidget {background:transparent;}')
    return area

def install(w):
    # Existing behaviors are reparented, rather than duplicated or discarded.
    w._list_cache={}
    files=QWidget(); layout=QVBoxLayout(files); layout.setContentsMargins(22,18,22,20); layout.setSpacing(14)
    filters=QHBoxLayout(); filters.setSpacing(9)
    w.file_filter=QLineEdit(); w.file_filter.setPlaceholderText(t('Dosya adı veya tam yol'))
    w.file_status=QComboBox(); w.file_status.addItem(t('Tüm durumlar'),'')
    for value in STATUS: w.file_status.addItem(status_label(value),value)
    filters.addWidget(w.file_filter,1); filters.addWidget(w.file_status)
    w.file_notice=sayac(''); w.file_notice.hide(); filters.addWidget(w.file_notice); layout.addLayout(filters)
    from PySide6.QtGui import QStandardItemModel
    from PySide6.QtWidgets import QStackedWidget
    from .ui import EmptyState
    yuzey2=QFrame(); yuzey2.setObjectName("card"); y2l=QHBoxLayout(yuzey2); y2l.setContentsMargins(0,0,0,0); y2l.setSpacing(0)
    split=QSplitter(Qt.Horizontal); split.setChildrenCollapsible(False)
    w.file_model=QStandardItemModel(); w.file_list=QListView(); w.file_list.setModel(w.file_model)
    w.file_list.setObjectName("cardList"); w.file_list.setWordWrap(True)
    w.file_list.setItemDelegate(CardDelegate(w.file_list, thumb=True))
    w.file_list.setSpacing(2)
    w.file_list.clicked.connect(w._dosya_ayrinti)
    w.file_panel=QStackedWidget()
    w.file_panel.addWidget(w.file_list)
    w.file_panel.addWidget(EmptyState(t('Henüz taranmış evrak yok'), t('Kaynak klasör ekleyip tarama başlattığınızda\nbelgeler burada listelenir.'), 'document'))
    split.addWidget(w.file_panel)
    dosya=QWidget(); dosya.setMinimumWidth(260); dl=QVBoxLayout(dosya); dl.setContentsMargins(16,14,16,16); dl.setSpacing(10)
    dl.addWidget(label(t('Seçili kayıt'),'eyebrow'))
    w.dosya_ad=label(t('Bir kayıt seçin'),'subheading'); w.dosya_ad.setWordWrap(True); dl.addWidget(w.dosya_ad)
    w.dosya_yol=label('','ikincil'); w.dosya_yol.setTextFormat(Qt.PlainText)
    w.dosya_yol.setTextInteractionFlags(Qt.TextSelectableByMouse); w.dosya_yol.setWordWrap(True)
    dl.addWidget(w.dosya_yol)
    w.dosya_bilgi=label('','ikincil'); w.dosya_bilgi.setWordWrap(True); dl.addWidget(w.dosya_bilgi)
    dl.addWidget(bolme())
    dl.addStretch(1)
    w.dosya_onizle=QPushButton(t('Ön izle')); w.dosya_onizle.setProperty('birincil',True)
    w.dosya_onizle.clicked.connect(w._file_open); w.dosya_onizle.setEnabled(False); dl.addWidget(w.dosya_onizle)
    dosya_eylem=QHBoxLayout(); dosya_eylem.setSpacing(8)
    w.dosya_kopyala=QPushButton(t('Yolu kopyala')); w.dosya_kopyala.setProperty('kucuk',True)
    w.dosya_kopyala.clicked.connect(w._copy_dosya_path); w.dosya_kopyala.setEnabled(False)
    w.dosya_klasor=QPushButton(t('Klasörü aç')); w.dosya_klasor.setProperty('kucuk',True)
    w.dosya_klasor.clicked.connect(w._open_dosya_folder); w.dosya_klasor.setEnabled(False)
    dosya_eylem.addWidget(w.dosya_kopyala); dosya_eylem.addWidget(w.dosya_klasor)
    dl.addLayout(dosya_eylem)
    split.addWidget(dosya); split.setStretchFactor(0,1); split.setStretchFactor(1,0); split.setSizes([560,320])
    w.dosya_split=split
    y2l.addWidget(split)
    layout.addWidget(yuzey2,1)
    controls=QHBoxLayout(); controls.setSpacing(8)
    refresh=QPushButton(t('Yenile')); refresh.setProperty('kucuk',True); refresh.clicked.connect(lambda:w._files_refresh(reset=True))
    errors=QPushButton(t('Kapsam')); errors.setProperty('kucuk',True); errors.setToolTip(t('Kapsam hatalarını göster')); errors.clicked.connect(w._coverage_report)
    w.ocr_review_button = QPushButton(t("OCR inceleme"))
    w.ocr_review_button.setProperty("kucuk", True)
    w.ocr_review_button.clicked.connect(lambda: show_ocr_review(w))
    w.dup_button = QPushButton(t("Yinelenenler"))
    w.dup_button.setProperty("kucuk", True)
    w.dup_button.clicked.connect(lambda: show_duplicates(w))
    w.file_prev=QPushButton(t('Önceki')); w.file_prev.setProperty('kucuk',True); w.file_prev.clicked.connect(lambda:w._files_page(-1))
    w.file_next=QPushButton(t('Sonraki')); w.file_next.setProperty('kucuk',True); w.file_next.clicked.connect(lambda:w._files_page(1))
    for button in (refresh,errors,w.ocr_review_button,w.dup_button,w.file_prev,w.file_next): controls.addWidget(button)
    w.file_prev.setEnabled(False)
    w.file_next.setEnabled(False)
    controls.addStretch(1)
    layout.addLayout(controls)
    # Taranmis Evraklar: Ayarlar'dan hemen once, kimligiyle bulunur.
    ayarlar = None
    for index in range(w.yigin.count()):
        if w.yigin.widget(index) is getattr(w,'settings_page',None):
            ayarlar = index
            break
    olcum = 5 if ayarlar is None else ayarlar
    w.yigin.insertWidget(olcum, files)
    w._dosya_ayrinti()
    w.file_offset=0; w.file_rows=[]
    w.file_debounce=QTimer(w); w.file_debounce.setSingleShot(True); w.file_debounce.setInterval(300)
    w.file_debounce.timeout.connect(lambda:w._files_refresh(reset=True))
    w.file_filter.textChanged.connect(lambda:w.file_debounce.start()); w.file_status.currentIndexChanged.connect(lambda:w._files_refresh(reset=True))
    w.file_list.doubleClicked.connect(w._file_open)
    from . import ui_actions
    ui_actions.attach_archive_menu(w, w.file_list)
    w.nav.blockSignals(True); w.nav.clear(); w.nav.addItems([t("Ara"),t("Kaynaklar"),t("Tarama"),t("Geçmiş"),t("Taranmış Evraklar"),t("Ayarlar")]); w.nav.setCurrentRow(0); w.nav.blockSignals(False)
    w._nav_ikonlari()
    w.yigin.setCurrentIndex(0)

def layout_cards(w):
    # Compatibility for existing screenshot utilities; native layouts adapt themselves.
    return


def files_refresh(w,reset=False):
    if w.con is None or w._locked or w._exiting:
        return
    if reset: w.file_offset=0
    text=w.file_filter.text(); status=w.file_status.currentData(); offset=w.file_offset
    w.file_prev.setEnabled(False)
    w.file_next.setEnabled(False)
    w.file_notice.setText(t('Kayıtlar yükleniyor…')); w.file_notice.show()
    def ready(rows):
        w.file_prev.setEnabled(offset > 0)
        w.file_next.setEnabled(len(rows) > 100)
        cache=(text,status,offset,rows)
        if w._list_cache.get('files')==cache:
            if hasattr(w, 'file_panel'): w.file_panel.setCurrentIndex(0 if rows else 1)
            w.file_notice.setText(t('{start}–{end} kayıt', start=offset+1, end=offset+len(w.file_rows)) if rows else t('Kayıt bulunamadı.')); w.file_notice.show(); return
        w._list_cache['files']=cache
        w.file_rows=rows[:100]; w.file_model.clear()
        for _fid,path,name,_ext,state,error,source in w.file_rows:
            parts=[status_label(state)]
            err_text=error_label(error)
            if err_text: parts.append(err_text)
            parts.append(source_label(source))
            item=QStandardItem(f"{name}\n{path}\n{' • '.join(parts)}")
            item.setEditable(False); item.setData(path,Qt.UserRole+1); w.file_model.appendRow(item)
        if hasattr(w, 'file_panel'): w.file_panel.setCurrentIndex(0 if rows else 1)
        w._dosya_ayrinti()
        esleme={row[1]: i for i,row in enumerate(w.file_rows)}
        w._list_gorselleri(w.file_model,esleme,'_dosya_thumb_loader')
        w.file_notice.setText(t('{start}–{end} kayıt', start=offset+1, end=offset+len(w.file_rows)) if rows else t('Kayıt bulunamadı.')); w.file_notice.show()
    def failed(message):
        w.file_notice.setText(t('İşlem tamamlanamadı: ') + message)
        cached = w._list_cache.get('files')
        if cached and cached[:2] == (text, status):
            w.file_offset = cached[2]
            w.file_prev.setEnabled(w.file_offset > 0)
            w.file_next.setEnabled(len(cached[3]) > 100)
    job(w,'files',lambda con:list_files(con,text,status,offset),ready,failed=failed)

def files_page(w,direction):
    if not (w.file_prev if direction < 0 else w.file_next).isEnabled():
        return
    w.file_offset=max(0,w.file_offset+100*direction); files_refresh(w)


class ReviewList(QDialog):
    """Shared paged document list for review and history details."""

    def __init__(self, window, title, key, read, caption):
        super().__init__(window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(620, 440)
        self.owner = window
        self.job_key = f"{key}-{id(self)}"
        self.read = read
        self.caption = caption
        self.offset = 0
        self.closed = False
        self.finished.connect(self._close)
        layout = QVBoxLayout(self)
        self.description = QLabel()
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.PlainText)
        layout.addWidget(self.description)
        self.items = QListWidget()
        layout.addWidget(self.items, 1)
        self.controls = QHBoxLayout()
        self.previous = QPushButton(t("Önceki"))
        self.next = QPushButton(t("Sonraki"))
        self.previous.clicked.connect(lambda: self.load(max(0, self.offset - 100)))
        self.next.clicked.connect(lambda: self.load(self.offset + 100))
        self.controls.addWidget(self.previous)
        self.controls.addWidget(self.next)
        layout.addLayout(self.controls)

    def _close(self):
        self.closed = True

    def current(self):
        item = self.items.currentItem()
        return item.data(Qt.UserRole) if item else None

    def failed(self, message):
        if not self.closed:
            self.description.setText(t("İşlem tamamlanamadı: ") + message)

    def load(self, offset=0):
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        self.description.setText(t("Kayıtlar yükleniyor…"))

        def ready(result):
            if self.closed:
                return
            self.offset = offset
            self.items.clear()
            for row in result["items"]:
                item = QListWidgetItem(self.caption(row))
                item.setData(Qt.UserRole, row)
                if row.get("path"):
                    item.setToolTip(row["path"])
                self.items.addItem(item)
            self.previous.setEnabled(offset > 0)
            self.next.setEnabled(result["has_more"])
            self.description.setText(t("{count} kayıt", count=len(result["items"]))
                                     if result["items"] else t("Kayıt bulunamadı."))
            if self.items.count():
                self.items.setCurrentRow(0)

        read = self.read
        job(self.owner, self.job_key, lambda con: read(con, offset), ready, failed=self.failed)


def show_ocr_review(w):
    from . import ocr_review

    def read(con, offset):
        rows = ocr_review.list_issues(con, offset)
        return {"items": rows[:100], "has_more": len(rows) > 100}

    names = {"offline": "Kaynağa erişilemiyor", "missing": "Belge yerinde bulunamadı",
             "encrypted": "Belge parola istiyor", "corrupt": "Belge okunamadı",
             "partial": "Kısmen işlendi", "ocr_low": "Düşük OCR kalitesi",
             "ocr_pending": "Yeniden deneme bekliyor", "ocr_running": "OCR çalışıyor",
             "ocr_dead": "OCR tekrarında kalıcı hata"}
    reasons = {"MODEL_MISSING": "OCR bileşeni eksik", "ENGINE_UNAVAILABLE": "OCR motoru kullanılamıyor",
               "MEMORY_LIMIT": "Bellek bekleniyor", "PROCESS_TIMEOUT": "Okuma zaman aşımına uğradı",
               "NO_TEXT": "Metin okunamadı", "OCR_LOW_QUALITY": "Düşük okuma güveni"}

    def caption(row):
        return "  •  ".join(filter(None, (
            row["name"], t("Sayfa {page}", page=row["page"]) if row["page"] else "",
            t(names.get(row["status"], row["status"])),
            t(reasons.get(row["error_code"], row["error_code"] or "")),
        )))

    dialog = ReviewList(w, t("OCR inceleme"), "ocr-issues", read, caption)
    preview = QPushButton(t("Ön izle"))
    retry_page = QPushButton(t("Sayfayı yeniden oku"))
    retry_file = QPushButton(t("Belgeyi yeniden oku"))
    cancel = QPushButton(t("İptal"))
    cancel.hide()
    action_row = QHBoxLayout()
    action_row.setSpacing(8)
    for button in (preview, retry_page, retry_file, cancel):
        action_row.addWidget(button)
    action_row.addStretch(1)
    dialog.layout().addLayout(action_row)
    cancelled = threading.Event()
    dialog.finished.connect(cancelled.set)
    cancel.clicked.connect(cancelled.set)

    def selection():
        row = dialog.current()
        running = cancel.isVisible()
        preview.setEnabled(bool(row and row["file_id"]))
        retry_page.setEnabled(bool(row and row["retryable"] and row["page"] and not running))
        retry_file.setEnabled(bool(row and row["retryable"] and not running))

    def show_selected():
        row = dialog.current()
        if row and row["file_id"]:
            w._open_preview(row)

    def retry(whole):
        row = dialog.current()
        if not row or not row["retryable"] or "ocr-review-retry" in w._job_keys:
            return
        if not whole and row["page"] is None:
            return
        cancelled.clear()
        cancel.show()
        selection()
        dialog.description.setText(t("Belge yeniden okunuyor…"))
        path = w.kasa_yolu

        def work(con, stopping):
            return ocr_review.retry(con, path, row["file_id"], page=None if whole else row["page"],
                                    revision_id=row["rev_id"],
                                    stop=lambda: cancelled.is_set() or stopping())

        def finished(result):
            if dialog.closed:
                return
            cancel.hide()
            selection()
            outcomes = {"done": "Yeniden okuma tamamlandı.", "partial": "Bazı sayfalar düşük kalitede kaldı.",
                        "stale": "Belge değişti veya sayfa artık erişilebilir değil.",
                        "cancelled": "Yeniden okuma iptal edildi.", "deferred": "Yeniden okuma ertelendi.",
                        "retry": "Yeniden okuma başarısız. Daha sonra tekrar deneyin.",
                        "dead": "Sayfa okunamadı."}
            message = t(outcomes.get(result["result"], "Yeniden okuma tamamlanamadı."))
            if result.get("embeddings_pending"):
                message += " " + t("Arama dizini bir sonraki taramada güncellenecek.")
            w.durum.showMessage(message)
            dialog.load()

        def failed(message):
            if not dialog.closed:
                cancel.hide()
                selection()
                dialog.failed(message)

        job(w, "ocr-review-retry", work, finished, writable=True, failed=failed, with_stop=True)

    dialog.items.currentItemChanged.connect(selection)
    dialog.items.itemActivated.connect(lambda _item: show_selected())
    preview.clicked.connect(show_selected)
    retry_page.clicked.connect(lambda: retry(False))
    retry_file.clicked.connect(lambda: retry(True))
    selection()
    dialog.show()
    dialog.load()
    return dialog


SCAN_LABELS = {"new": "Yeni", "updated": "Güncellenen", "missing": "Bulunamayan",
               "inaccessible": "Erişilemeyen"}


def show_scan_summary(w, run_ids):
    from . import scan_summary

    def caption(row):
        return "\n".join(filter(None, (row["path"], row["error_code"])))

    dialog = ReviewList(w, t("Tarama değişiklikleri"), "scan-changes",
                        lambda _con, _offset: {"items": [], "has_more": False}, caption)
    dialog.previous.setEnabled(False)
    dialog.next.setEnabled(False)
    dialog.description.setText(t("Kayıtlar yükleniyor…"))
    note = QLabel()
    note.setWordWrap(True)
    note.setProperty("ikincil", True)
    dialog.layout().insertWidget(1, note)
    count_bar = QHBoxLayout()
    count_bar.setSpacing(6)
    dialog.layout().insertLayout(2, count_bar)

    def ready(summary):
        if dialog.closed:
            return
        if not summary:
            dialog.description.setText(t("Bu tarama için ayrıntılı değişiklik kaydı bulunmuyor."))
            return
        messages = []
        if summary["initial"]:
            messages.append(t("Bu kaynak için ilk karşılaştırma kaydı."))
        if not summary["scope_complete"]:
            messages.append(t("Tarama kapsamı kısmi. Eksik belgeler için kesin sayım yapılamadı."))
        note.setText(" ".join(messages))
        note.setVisible(bool(messages))
        counts = summary["counts"]
        tab_buttons = {}

        def category(kind):
            for k_name, btn in tab_buttons.items():
                btn.setChecked(k_name == kind)
            dialog.read = lambda con, offset: scan_summary.list_changes(con, run_ids, kind, offset)
            dialog.load()

        for kind, title in SCAN_LABELS.items():
            button = QPushButton(f"{t(title)} ({counts[kind]})")
            button.setCheckable(True)
            button.setProperty("kucuk", True)
            button.clicked.connect(lambda _checked=False, kind=kind: category(kind))
            tab_buttons[kind] = button
            count_bar.addWidget(button)
        count_bar.addStretch(1)
        category(next((kind for kind in SCAN_LABELS if counts[kind]), "new"))

    job(w, dialog.job_key + "-counts", lambda con: scan_summary.summary(con, run_ids),
        ready, failed=dialog.failed)
    dialog.show()
    return dialog


def file_open(w,*_):
    idx=w.file_list.currentIndex()
    if not idx.isValid() or idx.row()>=len(w.file_rows): return
    fid,path,name,ext,state,error,source=w.file_rows[idx.row()]
    w._open_preview(dict(file_id=fid,path=path,name=name,ext=ext,label='',page=1))

def refresh_backups(w):
    directory=w._yedek_dizin()
    def ready(rows):
        if hasattr(w,'_list_cache'):
            if w._list_cache.get('backups')==rows: return
            w._list_cache['backups']=rows
        w.yedek_model.clear()
        for b in rows:
            item=QStandardItem(f'{os.path.basename(b["path"])}\n{b["boyut"]//1024} KB • {t("Şifresiz kasa")}')
            item.setEditable(False); item.setData(b['path']); w.yedek_model.appendRow(item)
        w.yedek_panel.setCurrentIndex(0 if rows else 1)
    job(w,'backups',lambda _:backup.list_backups(directory),ready)

def refresh_history(w):
    def ready(rows):
        if hasattr(w,'_list_cache'):
            if w._list_cache.get('history')==rows: return
            w._list_cache['history']=rows
        w.gecmis_model.clear()
        for qid,q,f,_p,_tip in rows:
            ozet=history_filter_caption(history.read_filters(f))
            item=QStandardItem(q+'\n'+ozet); item.setEditable(False); item.setData(qid); item.setData((q,f),Qt.UserRole+1); w.gecmis_model.appendRow(item)
        w.gecmis_sayi.setText(f'{len(rows)} {t("arama")}')
        if hasattr(w, 'gecmis_panel'):
            w.gecmis_panel.setCurrentIndex(0 if rows else 1)
        w._gecmis_ayrinti()
    job(w,'history',history.list_all,ready)


def show_duplicates(w):
    """Show verified exact-duplicate file groups (SHA-256)."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication
    from . import dup

    dialog = QDialog(w)
    dialog.setWindowTitle(t("DeepFind • Yinelenen dosyalar"))
    dialog.resize(680, 460)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(10)
    info = QLabel(t("Yinelenen gruplar yükleniyor…"))
    info.setWordWrap(True)
    layout.addWidget(info)
    lst = QListWidget()
    lst.setObjectName("cardList")
    layout.addWidget(lst, 1)
    actions = QHBoxLayout()
    copy_btn = QPushButton(t("Yolu kopyala"))
    copy_btn.setProperty("kucuk", True)
    copy_btn.setEnabled(False)
    open_btn = QPushButton(t("Klasörü aç"))
    open_btn.setProperty("kucuk", True)
    open_btn.setEnabled(False)
    recycle_btn = QPushButton(t("Geri Dönüşüm Kutusuna Taşı"))
    recycle_btn.setProperty("kucuk", True)
    recycle_btn.setProperty("tehlike", True)
    recycle_btn.setEnabled(False)
    close_btn = QPushButton(t("Kapat"))
    close_btn.setProperty("kucuk", True)
    actions.addWidget(copy_btn)
    actions.addWidget(open_btn)
    actions.addWidget(recycle_btn)
    actions.addStretch(1)
    actions.addWidget(close_btn)
    layout.addLayout(actions)

    def current_path():
        item = lst.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def sync_buttons():
        ok = bool(current_path())
        copy_btn.setEnabled(ok)
        open_btn.setEnabled(ok)
        recycle_btn.setEnabled(ok)

    def do_copy():
        p = current_path()
        if p:
            QApplication.clipboard().setText(p)
            if hasattr(w, "_toast_goster"):
                w._toast_goster(t("Dosya yolu kopyalandı."))

    def do_open():
        p = current_path()
        if p:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(p)))

    def do_recycle():
        from PySide6.QtWidgets import QMessageBox
        p = current_path()
        if not p:
            return
        reply = QMessageBox.question(
            dialog,
            t("Geri Dönüşüm Kutusuna Taşı"),
            t("Bu dosya Geri Dönüşüm Kutusu'na taşınsın mı?\n{path}", path=p),
        )
        if reply != QMessageBox.Yes:
            return
        if dup.move_to_recycle_bin(w.con, p):
            if hasattr(w, "_toast_goster"):
                w._toast_goster(t("Dosya Geri Dönüşüm Kutusu'na taşındı."))
            job(w, "duplicates", dup.groups, ready, failed=failed)
        else:
            QMessageBox.warning(dialog, t("Hata"), t("Dosya Geri Dönüşüm Kutusu'na taşınamadı."))

    lst.currentRowChanged.connect(lambda _r: sync_buttons())
    copy_btn.clicked.connect(do_copy)
    open_btn.clicked.connect(do_open)
    recycle_btn.clicked.connect(do_recycle)
    close_btn.clicked.connect(dialog.close)

    def ready(groups_list):
        lst.clear()
        if not groups_list:
            info.setText(t("Doğrulanmış yinelenen dosya bulunamadı."))
            sync_buttons()
            return
        total_files = sum(len(g["paths"]) for g in groups_list)
        info.setText(t("{groups} yinelenen grup ({files} dosya).", groups=len(groups_list), files=total_files))
        for g in groups_list:
            short_sha = g["sha256"][:12]
            for path in g["paths"]:
                item = QListWidgetItem(f"[{short_sha} • {len(g['paths'])}] {path}")
                item.setData(Qt.UserRole, path)
                item.setToolTip(path)
                lst.addItem(item)
        if lst.count():
            lst.setCurrentRow(0)
        sync_buttons()

    def failed(message):
        info.setText(t("İşlem tamamlanamadı: ") + message)

    job(w, "duplicates", dup.groups, ready, failed=failed)
    dialog.show()
    return dialog
