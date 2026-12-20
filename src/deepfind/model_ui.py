"""Local model settings; work stays off the GUI thread."""
import threading
from PySide6.QtCore import QThread, QTimer, Signal, QObject, Slot, Qt
from PySide6.QtWidgets import (QComboBox, QPushButton, QDialog, QVBoxLayout,
                               QHBoxLayout, QCheckBox, QLabel)
from . import archive_ui, engine, migrate
from .theme import t
from .ui import label, ilerleme_cubugu, ayar_satiri


def install(window, layout):
    layout.addWidget(label(t('Yerel anlamsal arama'), 'sectionTitle'))
    window.model_status = label('EmbeddingGemma 2 • hazırlanıyor', 'ikincil')
    window.model_status.setWordWrap(True)
    layout.addWidget(window.model_status)
    window.model_coverage = label('Vektör kapsamı tarama ilerledikçe tamamlanır.', 'ikincil')
    window.model_coverage.setWordWrap(True)
    layout.addWidget(window.model_coverage)
    # Reuse window.motor_secici when available so Settings has a single backend selector.
    if hasattr(window, 'motor_secici'):
        window.model_backend = window.motor_secici
        engine.set_backend(window.model_backend.currentData() or 'auto')
    else:
        window.model_backend = QComboBox()
        for caption, value in [('Otomatik (CUDA / Vulkan / CPU)', 'auto'), ('Vulkan', 'vulkan'),
                                ('NVIDIA CUDA', 'cuda'), ('İşlemci (CPU)', 'cpu')]:
            window.model_backend.addItem(caption, value)
        saved = migrate.get_setting(window.con, 'embedding_backend', 'auto')
        window.model_backend.setCurrentIndex(max(0, window.model_backend.findData(saved)))
        engine.set_backend(window.model_backend.currentData())
        layout.addWidget(window.model_backend)
    window.model_retry = QPushButton(t('Motoru yeniden başlat'))
    window.model_retry.setProperty('kucuk', True)
    detail = label(t("Model, çevrimdışı aramanın çalışması için gerekir; bir kez indirilir.") + ' '
                   'CPU, Vulkan ve CUDA motorları kurulumun içindedir.', 'ikincil')
    detail.setWordWrap(True)
    from . import model_indir as _mi
    btn_row = QHBoxLayout()
    btn_row.setContentsMargins(0, 0, 0, 0)
    btn_row.setSpacing(8)
    btn_row.addWidget(window.model_retry)
    if _mi.gerekli_mi():
        window.model_indir_btn = QPushButton(t("Anlamsal arama modelini indir (~296 MB)"))
        window.model_indir_btn.setProperty('birincil', True)
        window.model_indir_btn.clicked.connect(lambda: indir_penceresi(window))
        btn_row.addWidget(window.model_indir_btn)
    btn_row.addStretch(1)
    layout.addWidget(ayar_satiri(t('Model durumu'), detail.text(), btn_row))
    def restart():
        if window.con is None: return
        backend = window.model_backend.currentData()
        migrate.set_setting(window.con, 'embedding_backend', backend)
        def work(_):
            engine.set_backend(backend)
            engine.isit_oturumu(cancel=lambda: window._locked or window._exiting)
            return engine.status()
        archive_ui.job(window, 'model_start', work, lambda _: refresh())
    def refresh():
        if window._locked: return
        state = engine.status()
        text = f"EmbeddingGemma 2 • {state['state']}"
        if state['backend']: text += ' • ' + state['backend'].upper()
        if state.get('device'): text += '\n' + state['device']
        if state['error']: text += '\n' + state['error']
        window.model_status.setText(text)
        if getattr(window, '_waiting_for_model', False) and engine.hazir_oturum() is not None:
            window._waiting_for_model = False
            window._ara_simdi()
    window.model_retry.clicked.connect(restart)
    if not hasattr(window, 'motor_secici'):
        window.model_backend.currentIndexChanged.connect(restart)
    window.model_timer = QTimer(window)
    window.model_timer.timeout.connect(refresh)
    window.model_timer.start(1000)


def refresh_coverage(window):
    def operation(con):
        done = con.execute('SELECT count(*) FROM embeddings WHERE model_ver=?',(engine.MODEL_VER,)).fetchone()[0]
        total = con.execute("SELECT count(*) FROM segments WHERE kind NOT IN ('name_only','context')").fetchone()[0]
        return done,total
    def ready(value):
        done,total=value
        window.model_coverage.setText(t(
            'Anlamsal indeks: {done}/{total} bölüm. Eksikler sonraki taramada tamamlanır.',
            done=done, total=total))
    archive_ui.job(window,'model_coverage',operation,ready)


class _IndirmeIsci(QObject):
    ilerleme = Signal(int, int)
    bitti = Signal(str)
    hata = Signal(str)

    def __init__(self, ebeveyn=None):
        super().__init__(ebeveyn)
        self._dur = threading.Event()

    def iptal(self):
        self._dur.set()

    def calistir(self):
        from . import model_indir as _mi
        from . import engine as _e
        try:
            yol = _mi.indir(_mi.MODEL_URL, _mi.MODEL_SHA256, str(_e.user_model_path()),
                            ilerleme=lambda d, t: self.ilerleme.emit(d, t),
                            cancel=self._dur.is_set)
            self.bitti.emit(yol)
        except InterruptedError:
            self.hata.emit(t("İndirme iptal edildi."))
        except Exception as exc:
            self.hata.emit(f'{t("İndirme tamamlanamadı.")} {exc}')


def _ilerleme_uygula(bar, durum, d, to):
    """Indirme ilerlemesi: toplam biliniyorsa yuzde, yoksa belirsiz cubuk."""
    if to:
        bar.setRange(0, 100)
        bar.setValue(int(d * 100 / to))
    else:
        bar.setRange(0, 0)
    durum.setText(t("Model indiriliyor…"))


def indir_penceresi(ebeveyn, *, tarama=False, sebep=""):
    """Model indirme penceresi: amac, boyut, lisans, ilerleme, iptal, yeniden deneme."""
    from . import model_indir as _mi
    from .theme import app_icon
    pencere = QDialog(ebeveyn)
    pencere.setWindowTitle(t("Anlamsal arama modelini indir (~296 MB)"))
    pencere.setWindowIcon(app_icon())
    pencere.setMinimumWidth(460)
    k = QVBoxLayout(pencere)
    if sebep:
        bilgi = label(sebep, "ikincil")
        bilgi.setWordWrap(True)
        k.addWidget(bilgi)
    k.addWidget(label(t("Model, çevrimdışı aramanın çalışması için gerekir; bir kez indirilir."), "ikincil"))
    lisans = QCheckBox(t("Model lisansını (Apache-2.0) kabul ediyorum"))
    k.addWidget(lisans)
    try:
        hazir = not _mi.gerekli_mi()
    except OSError:
        hazir = False
    durum = QLabel(t("Model hazır.") if hazir else "")
    durum.setWordWrap(True)
    k.addWidget(durum)
    bar = ilerleme_cubugu()
    bar.setRange(0, 100)
    bar.setValue(0)
    k.addWidget(bar)
    baslat = QPushButton(t("İndirmeyi başlat"))
    iptal = QPushButton(t("İptal"))
    yinele = QPushButton(t("Yeniden dene"))
    kapat = QPushButton(t("Kapat"))
    devam = QPushButton(t("Taramayı başlat"))
    devam.setVisible(tarama and hazir)
    devam.clicked.connect(pencere.accept)
    for dugme in (baslat, iptal, yinele, kapat):
        k.addWidget(dugme)
    k.addWidget(devam)
    yinele.hide()
    isci = _IndirmeIsci()
    kanal = QThread(pencere)
    isci.moveToThread(kanal)
    kanal.started.connect(isci.calistir)

    class DownloadUi(QObject):
        @Slot(int, int)
        def progress(self, done, total):
            if not getattr(pencere, "_kapaniyor", False):
                _ilerleme_uygula(bar, durum, done, total)

        @Slot(str)
        def complete(self, _path):
            nonlocal hazir
            hazir = True
            kanal.quit()
            bar.setValue(100)
            durum.setText(t("Model indirildi ve doğrulandı."))
            baslat.hide()
            iptal.hide()
            yinele.hide()

        @Slot(str)
        def failed(self, message):
            kanal.quit()
            if not getattr(pencere, "_kapaniyor", False):
                durum.setText(message)
                baslat.hide()
                iptal.hide()
                yinele.show()

        @Slot()
        def stopped(self):
            if tarama and hazir and not isci._dur.is_set():
                pencere.accept()

    receiver = DownloadUi(pencere)
    isci.ilerleme.connect(receiver.progress, Qt.QueuedConnection)
    isci.bitti.connect(receiver.complete, Qt.QueuedConnection)
    isci.hata.connect(receiver.failed, Qt.QueuedConnection)
    kanal.finished.connect(receiver.stopped, Qt.QueuedConnection)

    def _baslat():
        if not lisans.isChecked():
            durum.setText(t("Model lisansını (Apache-2.0) kabul ediyorum"))
            return
        if kanal.isRunning():
            return
        isci._dur.clear()
        lisans.setEnabled(False)
        baslat.setEnabled(False)
        yinele.hide()
        bar.setRange(0, 100)
        bar.setValue(0)
        durum.setText(t("Model indiriliyor…"))
        kanal.start()

    def _yinele():
        if kanal.isRunning():
            return
        kanal.quit()
        kanal.wait(3000)
        yinele.hide()
        baslat.setEnabled(False)
        iptal.show()
        isci._dur.clear()
        bar.setRange(0, 100)
        bar.setValue(0)
        durum.setText(t("Model indiriliyor…"))
        kanal.start()

    def _kapanisi_denetle():
        """GUI iş parçacığı: işçi bitmeden pencere yok edilmez."""
        if kanal.isRunning():
            return
        saat = getattr(pencere, "_kapatma_saati", None)
        if saat is not None:
            try:
                saat.stop()
            except Exception:
                pass
            pencere._kapatma_saati = None
        kanal.quit()
        kanal.wait(3000)
        QDialog.reject(pencere)

    def _guvenli_kapat():
        """Kapat/Esc/çarpı: iptal ister, kapanış işçi bitince GUI'de olur."""
        if kanal.isRunning():
            if getattr(pencere, "_kapaniyor", False):
                return
            isci.iptal()
            for dugme in (baslat, iptal, yinele, kapat):
                dugme.setEnabled(False)
            yinele.hide()
            durum.setText(t("İndirme durduruluyor…"))
            pencere._kapaniyor = True
            pencere._kapatma_saati = QTimer(pencere)
            pencere._kapatma_saati.setInterval(100)
            pencere._kapatma_saati.timeout.connect(_kapanisi_denetle)
            pencere._kapatma_saati.start()
        else:
            kanal.quit()
            kanal.wait(3000)
            QDialog.reject(pencere)

    def _kapatma_olayi(olay):
        if kanal.isRunning():
            olay.ignore()
            _guvenli_kapat()
        else:
            kanal.quit()
            kanal.wait(3000)
            olay.accept()

    baslat.clicked.connect(_baslat)
    iptal.clicked.connect(lambda: isci.iptal())
    yinele.clicked.connect(_yinele)
    kapat.clicked.connect(_guvenli_kapat)
    pencere.reject = _guvenli_kapat
    pencere.closeEvent = _kapatma_olayi
    if hazir:
        baslat.hide(); iptal.hide()
    else:
        baslat.setEnabled(True)
    lisans.toggled.connect(baslat.setEnabled)
    baslat.setEnabled(False)
    return pencere.exec() == QDialog.Accepted and hazir
