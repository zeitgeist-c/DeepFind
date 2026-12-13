"""A7 arayuz testleri (offscreen): tema, sihirbaz, arama, onizleme, kilit."""
import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from deepfind import coordinator, migrate, rank, schema, theme, vault  # noqa: E402
from deepfind.preview import Onizleme  # noqa: E402
from deepfind.migrate import ensure_v5  # noqa: E402
from deepfind.migrate import ensure_v7  # noqa: E402

PW = "arayuz-sifresi-1234"
APP = None


def _app():
    global APP
    if APP is None:
        APP = QApplication.instance() or QApplication([])
    return APP


def _wait_search(pen):
    deadline = time.monotonic() + 10
    while pen._search_thread is not None or pen._pending_search is not None:
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline, "arama zaman aşımı"


def _wait_preview(preview):
    deadline = time.monotonic() + 20
    while preview.busy():
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline

def _pdf(kok, ad, metin, sayfalar=1):
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    try:
        pdfmetrics.getFont("TR")
    except KeyError:
        pdfmetrics.registerFont(TTFont("TR", "C:/Windows/Fonts/arial.ttf"))
    p = os.path.join(kok, ad)
    c = canvas.Canvas(p)
    c.setFont("TR", 13)
    for i in range(max(1, sayfalar)):
        if i:
            c.showPage()
            c.setFont("TR", 13)
        c.drawString(72, 750, f"{metin} {i + 1}")
    c.save()
    return p


@pytest.fixture()
def pencere(tmp_path, monkeypatch):
    _app()
    kok = str(tmp_path / "arsiv")
    os.makedirs(kok)
    _pdf(kok, "belge.pdf", "Ankara arayüz testi 2024 vergi levhası")
    time.sleep(2.5)
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    con.execute("INSERT INTO roots(display_path, canonical_path) VALUES (?, ?)",
                (kok, os.path.normpath(kok).lower()))
    con.commit()
    coordinator.run_scan(con, db, kok, require_vectors=False)
    from semantic_helpers import seed_vectors,FixedSession
    from deepfind import embed
    seed_vectors(con)
    monkeypatch.setattr(embed,'hazir_oturum',lambda:FixedSession())
    con.close()
    from deepfind.app import AnaPencere
    pen = AnaPencere(db, PW)
    yield pen
    try:
        if pen.con is not None:
            vault.lock(pen.con, os.path.dirname(db))
    except Exception:
        pass
    pen._thumblari_durdur()
    pen._exiting = True
    pen.close()
    deadline = time.monotonic() + 20
    while pen._search_thread is not None or pen.isci_thread is not None or pen.onizleme.busy() or pen._jobs:
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline
    pen.deleteLater()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _wait_jobs(window):
    deadline=time.time()+15
    while window._jobs and time.time()<deadline:
        _app().processEvents()
        time.sleep(0.01)
    _app().processEvents()
    assert not window._jobs


def test_local_lookup_and_scan_summary_uses_existing_screens(pencere, monkeypatch):
    from deepfind import archive_ui, embed
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    monkeypatch.setattr(embed, "hazir_oturum", lambda: None)
    pencere.show()
    pencere.arama_kutu.clear()
    pencere.yil_filtre.setText("2024")
    _wait_search(pencere)
    assert [result["name"] for result in pencere.sonuclar] == ["belge.pdf"]
    assert "filtre eşleşmesi" in pencere.oneri.text()

    con = pencere.con
    fid = pencere.sonuclar[0]["file_id"]
    con.execute("UPDATE segments SET raw_text=raw_text || ' Fatura no: AB-000042' "
                "WHERE file_id=? AND kind='pdf_page'", (fid,))
    con.execute("DELETE FROM document_identifier_indexed WHERE file_id=?", (fid,))
    con.commit()
    pencere.arama_kutu.setText("numara:AB-000042")
    pencere._ara_simdi()
    deadline = time.monotonic() + 15
    while not pencere.sonuclar or pencere.sonuclar[0].get("identifier") != "AB-000042":
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline
    assert "Sayfa 1" in pencere.sonuc_model.item(0).text()
    search_results = pencere._aktif_gosterim()
    search_results.setCurrentIndex(pencere.sonuc_model.index(0, 0))
    QTest.keyClick(search_results, Qt.Key_Return)
    _wait_preview(pencere.onizleme)
    assert pencere.preview_dialog.isVisible()
    assert pencere.onizleme._sayfa == 1

    run = con.execute("SELECT max(run_id) FROM scan_runs").fetchone()[0]
    dialog = archive_ui.show_scan_summary(pencere, [run])
    _wait_jobs(pencere)
    assert dialog.items.count() == 1 and "belge.pdf" in dialog.items.item(0).text()
    dialog.close()


def test_filter_pages_allow_return_to_previous_results(pencere):
    folder = os.path.dirname(pencere.kasa_yolu)
    pencere.con.executemany("INSERT INTO files(path,name,ext,index_status) VALUES(?,?,'.txt','ok')",
                           [(os.path.join(folder, f"f{i:02d}.txt"), f"f{i:02d}.txt") for i in range(53)])
    pencere.con.commit()
    pencere.show()
    pencere.tur_filtre.setCurrentText(".txt")
    _wait_search(pencere)
    assert len(pencere.sonuclar) == 50 and pencere.search_more.isVisible()
    assert not pencere.search_previous.isVisible()
    pencere._search_next()
    _wait_search(pencere)
    assert len(pencere.sonuclar) == 3 and pencere.search_previous.isVisible()
    pencere._search_previous()
    _wait_search(pencere)
    assert pencere.sonuclar[0]["name"] == "f00.txt"
    assert not pencere.search_previous.isVisible()


def test_ocr_review_dialog_lists_issue_without_enabling_invalid_retry(pencere):
    from deepfind import archive_ui
    from PySide6.QtWidgets import QPushButton

    pencere.show()
    pencere.con.execute("UPDATE files SET source_status='offline' WHERE name='belge.pdf'")
    pencere.con.commit()
    dialog = archive_ui.show_ocr_review(pencere)
    _wait_jobs(pencere)
    assert dialog.items.count() == 1
    assert "Kaynağa erişilemiyor" in dialog.items.item(0).text()
    retry = next(button for button in dialog.findChildren(QPushButton)
                 if button.text() == "Belgeyi yeniden oku")
    assert not retry.isEnabled()
    dialog.close()


def test_guncelleme_bolumu_kaynak_kopyada(pencere):
    """Kaynak koddan çalışırken güncelleme denetimi kapalı, açıklama görünür."""
    assert pencere.settings_page.isAncestorOf(pencere.update_durum)
    assert pencere.settings_page.isAncestorOf(pencere.update_bar)
    assert pencere.update_denetle_btn.isHidden()          # kaynak kopya: denetim yok
    assert pencere.update_indir_btn.isHidden()
    assert pencere.update_iptal_btn.isHidden()
    assert pencere.update_bar.isHidden()
    assert "kaynak koddan" in pencere.update_durum.text()
    # No dangerous work done: no silent/spontaneous download.
    assert pencere._guncelleme_info is None


def test_tema_uc_mod(pencere):
    _app()
    assert theme.apply(_app(), "acik") == "acik"
    assert theme.apply(_app(), "koyu") == "koyu"
    assert theme.resolve("sistem", True) == "koyu"
    assert theme.resolve("sistem", False) == "acik"


def test_arama_sonuc_ve_onizleme(pencere, tmp_path):
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    idx = pencere.sonuc_model.index(0, 0)
    pencere._sec(idx)
    _wait_preview(pencere.onizleme)
    assert pencere.onizleme.baslik.text() == "belge.pdf"
    assert "Sayfa" in pencere.onizleme.bilgi.text()


def test_bos_sorgu_tum_arsivi_listelemez(pencere):
    pencere.arama_kutu.setText("")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() == 0


def test_model_ready_retries_waiting_query(pencere,monkeypatch):
    from deepfind import engine
    from semantic_helpers import FixedSession
    pencere.arama_kutu.setText('bakım sözleşmeleri')
    pencere._waiting_for_model=True
    monkeypatch.setattr(engine,'hazir_oturum',lambda:FixedSession())
    pencere.model_timer.timeout.emit()
    _wait_search(pencere)
    assert not pencere._waiting_for_model
    assert pencere.sonuc_model.rowCount()==1


def _wait_thumbs(pencere):
    deadline = time.monotonic() + 60
    while pencere._thumb_loader is not None or pencere._buyuk_loader is not None:
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline, "küçük resim zaman aşımı"


def test_kucuk_resim_liste_ve_detay_panelinde(pencere, tmp_path, monkeypatch):
    """Arama sonucu satırında ve seçili evrak panelinde küçük resim oluşur."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from deepfind import thumbs
    dizin = str(tmp_path / "thumbs")
    monkeypatch.setattr(thumbs, "onbellek_dizini", lambda: dizin)
    os.makedirs(dizin, exist_ok=True)
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    _wait_thumbs(pencere)
    veri = pencere.sonuc_model.index(0, 0).data(Qt.DecorationRole)
    assert isinstance(veri, QPixmap) and not veri.isNull()
    assert os.listdir(dizin), "önbellek dizini boş kaldı"

    # The large preview must fill when the selection changes.
    pencere.sonuc_liste.setCurrentIndex(pencere.sonuc_model.index(0, 0))
    pencere._secim_guncelle()
    _wait_thumbs(pencere)
    goruntu = pencere.secim_gorsel.pixmap()
    assert goruntu is not None and not goruntu.isNull()
    # Layout rule: the box never collides with the title below (no fixed-height overflow).
    assert pencere.secim_gorsel.geometry().bottom() <= pencere.secim_ad.geometry().top()
    assert pencere.secim_gorsel.geometry().width() > 0


def _onizleme_pencere(pencere, tmp_path, monkeypatch, sayfalar=1, ad="cok-sayfali.pdf"):
    """Kasa köküne çok sayfalı PDF ekler, tarar ve bağımsız Onizleme açar."""
    from deepfind import thumbs
    kok = os.path.join(os.path.dirname(pencere.kasa_yolu), "arsiv")
    yol = _pdf(kok, ad, "Ankara çok sayfa", sayfalar=sayfalar)
    time.sleep(3.0)
    coordinator.run_scan(pencere.con, pencere.kasa_yolu, kok, require_vectors=False)
    dizin = str(tmp_path / "thumbs")
    os.makedirs(dizin, exist_ok=True)
    monkeypatch.setattr(thumbs, "onbellek_dizini", lambda: dizin)
    con = vault.open_vault(pencere.kasa_yolu, PW)
    o = Onizleme()
    o.resize(900, 700)
    o.show()
    _app().processEvents()
    o.goster(con, {"path": yol, "name": ad, "ext": ".pdf", "label": "Sayfa 1",
                   "page": 1, "snippet": "Arama özeti", "why": ["ad"]})
    _wait_preview(o)
    _app().processEvents()
    return o, con


def _ikinci_belge(pencere):
    """Kasa köküne ikinci PDF'yi ekler ve indekslenene kadar tarar."""
    kok = os.path.join(os.path.dirname(pencere.kasa_yolu), "arsiv")
    yol = _pdf(kok, "ikinci-belge.pdf", "Ankara ikinci evrak 2024")
    time.sleep(3.0)
    # The watcher holds a new file as "pending" until the stability window passes.
    for _ in range(4):
        coordinator.run_scan(pencere.con, pencere.kasa_yolu, kok, require_vectors=False)
        if pencere.con.execute(
                "SELECT count(*) FROM files WHERE index_status='ok'").fetchone()[0] >= 2:
            break
        time.sleep(1.0)
    from semantic_helpers import seed_vectors
    seed_vectors(pencere.con)
    return yol


def _onizleme_kapat(o, con):
    o.temizle()
    deadline = time.monotonic() + 20
    while o.busy() and time.monotonic() < deadline:
        _app().processEvents()
        time.sleep(0.01)
    con.close()
    o.close()
    o.deleteLater()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_onizleme_zoom_kademeleri(pencere, tmp_path, monkeypatch):
    """Sığdırma kademeleri sayfayı görünür alana oturtur, yüzde kademesi büyütür."""
    o, con = _onizleme_pencere(pencere, tmp_path, monkeypatch, sayfalar=1)
    try:
        def otur():
            """Sığdırma yeniden hesapları bitene kadar olay çevrimini işle."""
            son = time.monotonic() + 30
            while (o.busy() or o._fit_timer.isActive()) and time.monotonic() < son:
                _app().processEvents()
                time.sleep(0.01)
            _app().processEvents()

        assert o.zoom_sec.count() == 8
        assert o.zoom_sec.currentData() == "genislik"
        otur()
        vp = o.canvas.viewport().size()
        pm = o.goruntu.pixmap()
        assert pm is not None and not pm.isNull()
        # Fit width: page width seats into the visible area (when the rail shows
        # canvas narrows and the fit refreshes).
        assert vp.width() - 34 <= pm.width() <= vp.width() + 4
        # Fit page: height seats into the visible area too.
        o._zoom_ayarla("sayfa")
        otur()
        pm2 = o.goruntu.pixmap()
        assert pm2.height() <= vp.height() and pm2.height() >= vp.height() - 30
        # %200: clearly larger than the unfit size.
        o._zoom_ayarla(2.0)
        otur()
        pm3 = o.goruntu.pixmap()
        assert pm3.width() > pm2.width() * 2
        # + button step levels: jump from fit mode to 100%.
        o._zoom_ayarla("genislik")
        o._zoom_adim(1)
        assert o.zoom_sec.currentData() == 1.0
        o._zoom_adim(1)
        assert o.zoom_sec.currentData() == 1.25
        o._zoom_adim(-1)
        assert o.zoom_sec.currentData() == 1.0
    finally:
        _onizleme_kapat(o, con)


def test_onizleme_sayfa_rayi_ve_klavye(pencere, tmp_path, monkeypatch):
    """Sayfa rayı küçük resimleri tembel üretir; ray ve klavye sayfa değiştirir."""
    o, con = _onizleme_pencere(pencere, tmp_path, monkeypatch, sayfalar=5)
    try:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        assert o.ray.isVisible() and o.ray.count() == 5
        deadline = time.monotonic() + 90
        while o._ray_loader is not None and time.monotonic() < deadline:
            _app().processEvents(); time.sleep(0.01)
        _app().processEvents()
        assert all(not o.ray.item(i).icon().isNull() for i in range(5))
        # Page selection from the rail.
        o._ray_secildi(o.ray.item(2))
        _wait_preview(o)
        assert o.sayfa_no.value() == 3 and o.ray.currentRow() == 2
        # Keyboard: right arrow advances, left arrow goes back.
        o.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.NoModifier))
        _wait_preview(o)
        assert o.sayfa_no.value() == 4
        o.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Left, Qt.NoModifier))
        _wait_preview(o)
        assert o.sayfa_no.value() == 3
        # Keyboard: +/- step levels, 0 returns to 100%.
        o._zoom_ayarla(2.0)
        _wait_preview(o)
        o.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Minus, Qt.NoModifier))
        assert o.zoom_sec.currentData() == 1.5
        o.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Plus, Qt.NoModifier))
        assert o.zoom_sec.currentData() == 2.0
        o.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_0, Qt.NoModifier))
        assert o.zoom_sec.currentData() == 1.0
        # Advancing past the last page never overflows.
        o._git(99)
        _wait_preview(o)
        assert o.sayfa_no.value() == 5
    finally:
        _onizleme_kapat(o, con)


def test_onizleme_indeks_metni_geri_doner(pencere, tmp_path, monkeypatch):
    """İndeks metni görünümü aynı düğmeyle sayfa görüntüsüne döner."""
    o, con = _onizleme_pencere(pencere, tmp_path, monkeypatch, sayfalar=1)
    try:
        o._show_index()
        assert o._index_view and o.metin.isVisible() and not o.canvas.isVisible()
        assert o.index_button.text() == "Sayfa görüntüsüne dön"
        o._show_index()
        assert not o._index_view and o.canvas.isVisible() and not o.metin.isVisible()
        assert o.index_button.text() == "İndeks metnini göster"
    finally:
        _onizleme_kapat(o, con)


def _cipler(pencere):
    return [pencere.filtre_cipleri.itemAt(i).widget()
            for i in range(pencere.filtre_cipleri.count())]


def test_filtre_cipleri_kaldirir_ve_yeniden_arar(pencere):
    """Aktif filtreler çip olur; çipin × düğmesi filtreyi düşürüp aramayı yeniler."""
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere.yil_filtre.setText("2024")
    pencere.tur_filtre.setCurrentIndex(pencere.tur_filtre.findText(".pdf"))
    _wait_search(pencere)
    assert pencere.filtre_sayi.text() == "2"
    cipler = _cipler(pencere)
    assert len(cipler) == 2
    assert "Yıl: 2024" in cipler[0].etiket.text()
    # Old chips must not linger: only active chips under the window.
    from deepfind.ui import Cip
    assert len(pencere.findChildren(Cip)) == len(cipler)
    # Remove the year chip: the filter drops, the search re-runs.
    cipler = _cipler(pencere)
    # Remove the year chip: the filter drops, the search re-runs.
    cipler[0].kaldir.click()
    _wait_search(pencere)
    assert pencere.yil_filtre.text() == ""
    assert len(_cipler(pencere)) == 1
    assert len(pencere.findChildren(Cip)) == 1
    assert pencere.filtre_sayi.text() == "1"
    assert pencere.sonuc_model.rowCount() >= 1
    # Reset clears every filter.
    pencere._filtre_temizle()
    _wait_search(pencere)
    assert pencere.tur_filtre.currentText() == "tümü"
    assert _cipler(pencere) == []
    assert not pencere.filtre_sifirla.isVisible()


def test_gorunum_modu_kalicidir_ve_izgara(pencere):
    """Görünüm modu kalıcıdır; ızgara modunda ızgara yüzeyi etkinleşir."""
    from deepfind.ui import CardDelegate
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    assert pencere.sonuc_panel.currentIndex() == 0
    assert pencere.gorunum_btnleri["satir"].isChecked()
    pencere._gorunum_ayarla("izgara")
    assert migrate.get_setting(pencere.con, "gorunum_modu") == "izgara"
    assert pencere.sonuc_panel.currentIndex() == 1
    _app().processEvents()
    assert pencere.sonuc_izgara.isVisible()
    assert not pencere.goster_btn.isEnabled()  # field selection is meaningless in the grid
    # The saved setting keeps its mode on reload.
    migrate.set_setting(pencere.con, "gorunum_modu", "izgara")
    pencere._gorunum = "satir"
    pencere._gorunum_uygula()
    assert pencere.sonuc_panel.currentIndex() == 0
    pencere._gorunum_yukle()
    assert pencere._gorunum == "izgara" and pencere.sonuc_panel.currentIndex() == 1
    assert pencere.gorunum_btnleri["izgara"].isChecked()
    # Compact mode uses short rows; row mode is taller.
    pencere._gorunum_ayarla("kompakt")
    assert pencere.sonuc_liste.itemDelegate().compact
    assert pencere.sonuc_panel.currentIndex() == 0
    assert pencere.sonuc_liste.itemDelegate()._satir_yuksekligi() == 58
    assert (pencere.sonuc_liste.itemDelegate()._satir_yuksekligi()
            < CardDelegate(pencere.sonuc_liste, thumb=True)._satir_yuksekligi())


def test_goster_alanlari_satiri_ve_ayari_etkiler(pencere):
    """Gösterilecek alanlar satır metnini değiştirir ve kasada saklanır."""
    from PySide6.QtCore import Qt
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    tam = pencere.sonuc_model.index(0, 0).data(Qt.DisplayRole)
    assert len(tam.splitlines()) >= 3
    full_path = pencere.sonuclar[0]["path"]
    assert full_path in tam  # real fixture path visible
    assert all(a.isChecked() for a in pencere.goster_menu.actions())
    # Close the path: drops from the row, the setting persists, the path stays in the hint.
    pencere._alan_degistir("yol", False)
    assert migrate.get_setting(pencere.con, "goster_alanlari") == "tur,ozet,etiket"
    kisa = pencere.sonuc_model.index(0, 0).data(Qt.DisplayRole)
    assert full_path not in kisa
    assert len(kisa.splitlines()) == len(tam.splitlines()) - 1
    assert full_path in pencere.sonuc_model.index(0, 0).data(Qt.ToolTipRole)
    durum = {a.text(): a.isChecked() for a in pencere.goster_menu.actions()}
    assert durum == {"Yol": False, "Tür ve etiket": True,
                     "İçerik özeti": True, "Etiketler": True}
    # When all close, only the name stays (a blank setting never counts as "all").
    for anahtar in ("tur", "ozet", "etiket"):
        pencere._alan_degistir(anahtar, False)
    assert migrate.get_setting(pencere.con, "goster_alanlari") == ""
    assert pencere.sonuc_model.index(0, 0).data(Qt.DisplayRole).splitlines() == \
        [pencere.sonuclar[0]["name"]]
    assert not any(a.isChecked() for a in pencere.goster_menu.actions())
    # When the field reopens, it returns to the row.
    pencere._alan_degistir("yol", True)
    assert migrate.get_setting(pencere.con, "goster_alanlari") == "yol"
    assert full_path in pencere.sonuc_model.index(0, 0).data(Qt.DisplayRole)


def test_toplu_secim_etiket_ve_csv(pencere, tmp_path, monkeypatch):
    """Seçim denetimleri, toplu etiket (tek işlem) ve seçim CSV'si çalışır."""
    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox
    _ikinci_belge(pencere)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() == 2
    assert not pencere.toplu_etiket_btn.isEnabled()  # off without a selection
    # Select all: counter and bulk buttons enable.
    pencere._secim_ayarla(-1)
    assert pencere.secim_sayac.text() == "2 seçili"
    assert pencere.toplu_etiket_btn.isEnabled() and pencere.toplu_csv_btn.isEnabled()
    assert len(pencere._secili_idler()) == 2
    # Page selection is limited to the first 50 results.
    pencere._secim_ayarla(50)
    assert pencere.secim_sayac.text() == "2 seçili"
    # None: selection and buttons switch off.
    pencere._secim_ayarla(0)
    assert pencere.secim_sayac.text() == "" and not pencere.toplu_csv_btn.isEnabled()
    # Bulk tag add: one transaction, written to both documents.
    pencere._secim_ayarla(-1)
    uyarilar = []
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Vergi 2024", True))
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: uyarilar.append(a))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    pencere._toplu_etiket()
    _wait_jobs(pencere)
    _wait_search(pencere)
    assert uyarilar == []
    for satir in pencere.sonuclar:
        assert "vergi 2024" in rank.file_tags(pencere.con, satir["file_id"])
    # Bulk tag removal.
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("vergi 2024", True))
    pencere._secim_ayarla(-1)
    pencere._toplu_etiket(kaldir=True)
    _wait_jobs(pencere)
    _wait_search(pencere)
    assert uyarilar == []
    for satir in pencere.sonuclar:
        assert "vergi 2024" not in rank.file_tags(pencere.con, satir["file_id"])
    # Selection CSV: only the selected row is written.
    hedef = tmp_path / "secili.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *a, **k: (str(hedef), "CSV (*.csv)"))
    pencere._secim_ayarla(1)
    pencere._toplu_csv()
    satirlar = hedef.read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(satirlar) == 2  # title + 1 selected result
    assert pencere.sonuclar[0]["name"] in satirlar[1]


def test_sorgu_sozdizimi_alanlari_uygular(pencere):
    """`alan:değer` sorgusu filtre denetimlerini besler ve çip olur."""
    pencere.show()
    pencere.arama_kutu.setText("Ankara yil:2024 tur:pdf")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert not pencere.sorgu_uyari.isVisible()
    assert pencere.yil_filtre.text() == "2024"
    assert pencere.tur_filtre.currentText() == ".pdf"
    assert pencere.sonuc_model.rowCount() >= 1
    assert len(_cipler(pencere)) == 2
    # A query without a field name searches free text, as before.
    pencere.yil_filtre.clear()
    pencere.tur_filtre.setCurrentIndex(pencere.tur_filtre.findText("tümü"))
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    assert _cipler(pencere) == []
    # With only fields selected, the matching document is listed without a model.
    pencere.con.execute("INSERT INTO file_tags(file_id, tag) SELECT file_id, 'vergi' FROM files")
    pencere.con.commit()
    pencere.arama_kutu.setText("etiket:vergi")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert [result["name"] for result in pencere.sonuclar] == ["belge.pdf"]
    assert "filtre eşleşmesi" in pencere.oneri.text()
    assert len(_cipler(pencere)) == 1


def test_sorgu_hatasi_arama_calistirmaz_ve_imlec_gosterir(pencere):
    """Hatalı alanda arama koşmaz; eski sonuçlar korunur, imleç gösterilir."""
    pencere.show()
    pencere.arama_kutu.setText("Ankara vergi levhası")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    onceki = pencere.sonuc_model.rowCount()
    pencere.arama_kutu.setText("Ankara turl:pdf")
    pencere._ara_simdi()
    _app().processEvents()
    assert pencere.sorgu_uyari.isVisible()
    assert "bilinmeyen alan" in pencere.sorgu_uyari.text()
    assert "^" in pencere.sorgu_uyari.text()
    assert pencere._search_thread is None
    assert pencere.sonuc_model.rowCount() == onceki
    # Once fixed the warning clears and the search re-runs.
    pencere.arama_kutu.setText("Ankara tur:pdf")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert not pencere.sorgu_uyari.isVisible()
    assert pencere.tur_filtre.currentText() == ".pdf"
    assert pencere.sonuc_model.rowCount() >= 1


def test_onizleme_onceki_sonraki_belge(pencere, tmp_path, monkeypatch):
    """Önizlemedeki belge gezinmesi arama sonuçları içinde sıralı ilerler."""
    from deepfind import thumbs
    _ikinci_belge(pencere)
    dizin = str(tmp_path / "thumbs")
    os.makedirs(dizin, exist_ok=True)
    monkeypatch.setattr(thumbs, "onbellek_dizini", lambda: dizin)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 2
    pencere.sonuc_liste.setCurrentIndex(pencere.sonuc_model.index(0, 0))
    pencere._secim_guncelle()
    pencere._open_preview(pencere.sonuclar[0])
    _wait_preview(pencere.onizleme)
    assert pencere.preview_konum.text() == f"1 / {pencere.sonuc_model.rowCount()}"
    assert not pencere.preview_once.isEnabled() and pencere.preview_sonra.isEnabled()
    pencere._onizleme_komsu(1)
    _wait_preview(pencere.onizleme)
    assert pencere.onizleme.baslik.text() == pencere.sonuclar[1]["name"]
    assert pencere.preview_konum.text().startswith("2 /")
    assert pencere.preview_once.isEnabled()
    pencere._onizleme_komsu(-1)
    _wait_preview(pencere.onizleme)
    assert pencere.preview_konum.text().startswith("1 /")
    _wait_thumbs(pencere)
    pencere.preview_dialog.close()



def test_sihirbaz_sayfa_ve_sifresiz_kurulum():
    _app()
    from deepfind.wizard import Sihirbaz
    s = Sihirbaz()
    assert s.pageIds() and len(s.pageIds()) == 4
    s.restart()
    s.next()  # klasor sayfasi (page 1): sifre sayfasi kaldirildi
    assert s.validateCurrentPage() is False  # kok yok: ilerleme yok
    assert s.secim["sifre"] == ""
    s.close()
    s.deleteLater()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_sihirbaz_ekle_secili_klasor_yenile_ve_kaldir(tmp_path):
    _app()
    from deepfind.wizard import Sihirbaz
    from PySide6.QtWidgets import QWizard
    from PySide6.QtCore import QCoreApplication, QEvent
    s = Sihirbaz()
    root = tmp_path / "Belgeler"
    root.mkdir()
    idx = s.model.index(str(root))
    assert idx.isValid()
    s.agac.setCurrentIndex(idx)
    s.ekle.click()
    assert s.secim["kokler"] == [str(root)]
    assert s.kok_model.rowCount() == 1
    s.unc.setText(str(root) + os.sep)
    s.ekle.click()
    assert s.kok_model.rowCount() == 1
    assert "zaten" in s.kaynak_mesaj.text()
    old_model = s.model
    s.yenile.click()
    assert s.model is not old_model
    assert s.kok_model.rowCount() == 1
    s.kok_liste.setCurrentIndex(s.kok_model.index(0, 0))
    s._kaldir()
    assert s.secim["kokler"] == []
    s.unc.setText(str(tmp_path / "yok"))
    s.ekle.click()
    assert "ulaşılamıyor" in s.kaynak_mesaj.text()
    file = tmp_path / "bir-dosya.txt"
    file.write_text("sentetik")
    s.unc.setText(str(file))
    s.ekle.click()
    assert s.secim["kokler"] == []
    assert s.buttonText(QWizard.NextButton) == "İleri"
    assert s.buttonText(QWizard.BackButton) == "Geri"
    assert not s.windowIcon().isNull()
    assert s.agac.isHeaderHidden()
    assert "Diske/loga" not in s.page(1).subTitle()
    s.close()
    s.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_kilit_kaldirildi_kasa_acik_kalir(pencere):
    pencere.arama_kutu.setText("Ankara")
    pencere._ara_simdi()
    _wait_search(pencere)
    assert pencere.sonuc_model.rowCount() >= 1
    # Kilit kaldirildi: kapatma disinda kasa kapanmaz, sonuclar korunur.
    assert pencere._locked is False
    assert pencere.con is not None
    assert pencere.sonuc_model.rowCount() >= 1
    assert not hasattr(pencere, "kilitle")


def test_pdf_onizleme_sayfa_render(pencere):
    _app()
    o = Onizleme()
    con = vault.open_vault(pencere.kasa_yolu, PW)
    try:
        row = con.execute("SELECT path FROM files").fetchone()
        class SegmentSorgusunuYasakla:
            def execute(self, sql, args=()):
                assert "segments" not in sql.lower(), "PDF seçimi arayüzde indeks taraması yaptı"
                return con.execute(sql, args)

        o.show()
        o.goster(SegmentSorgusunuYasakla(),
                 {"path": row[0], "name": "belge.pdf", "ext": ".pdf",
                  "label": "Sayfa 1", "page": 1, "snippet": "Arama özeti", "why": ["ad"]})
        assert o.yukleme.isVisible()
        assert o.yukleme_cubugu.minimum() == o.yukleme_cubugu.maximum() == 0
        _wait_preview(o)
        assert o.goruntu.pixmap() is not None and not o.goruntu.pixmap().isNull()
        assert not o.yukleme.isVisible()

        o.goster(SegmentSorgusunuYasakla(),
                 {"path": row[0] + ".yok", "name": "yok.pdf", "ext": ".pdf",
                  "label": "Sayfa 1", "page": 1, "snippet": "Arama özeti", "why": ["ad"]})
        assert o.yukleme.isVisible()
        _wait_preview(o)
        assert not o.yukleme.isVisible()
        assert o.metin.toPlainText() == "Arama özeti"
        assert "açılamadı" in o.uyari.text()
    finally:
        con.close()
        o.close()
        o.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_oturum_kilit_filtresi_kaldirildi():
    _app()
    import pytest
    with pytest.raises(ImportError):
        from deepfind.app import OturumKilitFiltresi  # noqa: F401
        raise ImportError("OturumKilitFiltresi kaldirildi")


def test_tarama_isci_eszamanli_kosar(tmp_path):
    _app()
    from deepfind.app import TaramaIsci
    kok = str(tmp_path / "arsiv")
    os.makedirs(kok)
    _pdf(kok, "is.pdf", "Ankara işçi testi 2024")
    time.sleep(2.5)
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    con.close()
    isci = TaramaIsci(db, PW, [kok])
    sonuc, hata = [], []
    isci.bitti.connect(sonuc.append)
    isci.hata.connect(hata.append)
    isci.kos()
    assert not hata, hata
    assert sonuc and sonuc[0].get("done", 0) >= 1, sonuc


def test_kok_kaldir_isci_surucu_koku_ve_koruma(tmp_path):
    """Kök kaldırma işçisi sürücü kökünü boşaltır, diğer kökleri korur."""
    from deepfind.app import KokKaldirIsci
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    con.execute("INSERT INTO roots(display_path, canonical_path) VALUES (?,?)", ("C:\\", os.path.normpath("C:\\").lower()))
    con.execute("INSERT INTO roots(display_path, canonical_path) VALUES (?,?)", ("D:\\", os.path.normpath("D:\\").lower()))
    docs = (("C:\\a\\b.pdf", "SilinenBelge", 1),
            ("C:\\b\\c.pdf", "SilinenBelge", 1),
            ("D:\\x\\d.pdf", "DisDosya", 1))
    for p,text,freq in docs:
        con.execute("INSERT INTO files(path,name,ext) VALUES (?,?,?)",(p,os.path.basename(p),".pdf"))
        fid=con.execute("SELECT file_id FROM files WHERE path=?",(p,)).fetchone()[0]
        con.execute("INSERT INTO segments(file_id,kind,page,label,raw_text) VALUES (?,'text',1,'Sayfa 1',?)",(fid,text))
    from semantic_helpers import seed_vectors
    seed_vectors(con)
    con.commit()
    con.close()

    isci = KokKaldirIsci(db, PW, "C:\\")
    sonuc, hata = [], []
    isci.bitti.connect(sonuc.append)
    isci.hata.connect(hata.append)
    isci.kos()
    assert not hata, hata
    assert sonuc == [2]  # 2 files under C:\ deleted

    con = vault.open_vault(db, PW)
    kalan = [p for (p,) in con.execute("SELECT path FROM files").fetchall()]
    assert kalan == ["D:\\x\\d.pdf"], kalan
    koklar = [r[0] for r in con.execute("SELECT display_path FROM roots").fetchall()]
    assert "C:\\" not in koklar and "D:\\" in koklar
    con.close()


def test_kok_kaldir_worker_gui_kilitlemez(tmp_path, monkeypatch):
    """Kök kaldırma QThread üzerinde çalışırken ana thread olay çevrimine yanıt verir."""
    from deepfind.app import KokKaldirIsci
    from PySide6.QtCore import QThread, QTimer
    original_open = vault.open_vault
    def slow_open(*args, **kwargs):
        time.sleep(.2)
        return original_open(*args, **kwargs)
    monkeypatch.setattr(vault,"open_vault",slow_open)
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    con.execute("INSERT INTO roots(display_path, canonical_path) VALUES (?,?)",
                ("Q:\\", "q:\\"))
    con.execute("INSERT INTO files(path, name, ext) VALUES (?,?,?)",
                ("Q:\\a\\b.pdf", "b.pdf", ".pdf"))
    con.commit()
    con.close()

    isci = KokKaldirIsci(db, PW, "Q:\\")
    th = QThread()
    isci.moveToThread(th)
    th.started.connect(isci.kos)
    biten = []
    isci.bitti.connect(lambda n: biten.append(n))
    isci.bitti.connect(th.quit)
    isci.bitti.connect(isci.deleteLater)
    hata = []
    isci.hata.connect(hata.append)
    th.start()
    _app()
    gui_pulse = []
    QTimer.singleShot(50, lambda: gui_pulse.append(True))
    # The GUI timer must run while the worker refreshes the dictionary.
    deadline = time.monotonic() + 15
    while th.isRunning() and time.monotonic() < deadline:
        _app().processEvents()
        time.sleep(0.01)
    th.wait(2000)
    assert not hata, hata
    assert biten == [1], biten
    assert gui_pulse, "GUI olay çevrimi kaldırma sırasında yanıt vermedi"
    assert not th.isRunning()

    con = vault.open_vault(db, PW)
    assert con.execute("SELECT count(*) FROM files").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM roots WHERE display_path='Q:\\'").fetchone()[0] == 0
    con.close()




def test_haric_ui_islemi_arka_planda_ve_geri_acilir(pencere, monkeypatch):
    """Dışla işlemi UI'ı bloklamaz; tamamlanınca form yeniden etkinleşir."""
    from deepfind import exclusions
    original = exclusions.purge_rule
    def slow_purge(*args, **kwargs):
        time.sleep(0.2)
        return original(*args, **kwargs)
    monkeypatch.setattr(exclusions, "purge_rule", slow_purge)
    deadline = time.monotonic() + 20
    while (pencere._jobs or pencere._search_thread is not None or pencere.onizleme.busy()
           or pencere._debounce.isActive() or pencere.file_debounce.isActive()
          ):
        _app().processEvents(); time.sleep(.01)
        assert time.monotonic() < deadline
    assert pencere._exclusive_ready()
    rule = os.path.join(os.path.dirname(pencere.kasa_yolu), "haric-probe")
    os.makedirs(rule)
    pencere.haric_kutu.setText(rule)
    pencere._haric_ekle()
    assert pencere._haric_thread is not None
    assert not pencere.centralWidget().isEnabled()
    pulse = []
    from PySide6.QtCore import QTimer
    QTimer.singleShot(40, lambda: pulse.append(True))
    deadline = time.monotonic() + 10
    while pencere._haric_thread is not None:
        _app().processEvents(); time.sleep(.01)
        assert time.monotonic() < deadline
    assert pulse
    assert pencere.centralWidget().isEnabled()
    assert pencere.haric_uygula.isEnabled()
    assert pencere.haric_kutu.text() == ""
    assert rule in exclusions.list_rules(pencere.con)


def test_haric_isci_atomik_surucu_koku_temizligi(tmp_path):
    """Hariç worker sürücü kökünü temizler; file-name terimleri indeksli kalır."""
    from deepfind.app import HaricIsci
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_v5(con)
    ensure_v7(con)
    con.execute("INSERT INTO roots(display_path,canonical_path) VALUES (?,?)", ("C:\\", "c:\\"))
    con.execute("INSERT INTO roots(display_path,canonical_path) VALUES (?,?)", ("D:\\", "d:\\"))
    for path, name, body in (("C:\\a\\namekeep.pdf", "NameKeep", "BodyRemove"),
                             ("C:\\b\\otherkeep.pdf", "OtherKeep", "BodyRemove"),
                             ("D:\\kept.pdf", "KeepName", "BodyRemove")):
        con.execute("INSERT INTO files(path,name,ext) VALUES (?,?,?)", (path, name, ".pdf"))
        fid = con.execute("SELECT file_id FROM files WHERE path=?", (path,)).fetchone()[0]
        con.execute("INSERT INTO segments(file_id,kind,page,label,raw_text) VALUES (?,?,?,?,?)",
                    (fid,"text",1,"Sayfa 1",body))
    con.commit(); con.close()

    worker = HaricIsci(db, PW, "C:\\")
    done, errors = [], []
    worker.bitti.connect(lambda rule, count: done.append((rule, count)))
    worker.hata.connect(errors.append)
    worker.kos()
    assert not errors and done == [("C:\\", 2)]
    con = vault.open_vault(db, PW)
    assert con.execute("SELECT count(*) FROM segments").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM files WHERE index_status='excluded'").fetchone()[0] == 2
    con.close()


def test_haric_isci_hata_geri_alir_kural_ve_icerik(tmp_path, monkeypatch):
    """Hariç temizleme başarısızsa kural ve içerik birlikte geri alınır."""
    from deepfind.app import HaricIsci
    from deepfind import exclusions
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con); ensure_v5(con); ensure_v7(con)
    con.execute("INSERT INTO files(path,name,ext) VALUES (?,?,?)", ("C:\\a.pdf","a.pdf",".pdf"))
    con.commit(); con.close()
    monkeypatch.setattr(exclusions, "purge_rule", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic")))
    worker = HaricIsci(db, PW, "C:\\")
    done, errors = [], []
    worker.bitti.connect(lambda *_: done.append(True)); worker.hata.connect(errors.append)
    worker.kos()
    assert errors == ["RuntimeError"] and not done
    con = vault.open_vault(db, PW)
    assert con.execute("SELECT count(*) FROM exclusions").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    con.close()


def test_haric_ve_kok_mutasyonlari_scan_kilidini_sayar(tmp_path):
    """Arka plan mutasyonu canlı tarama kilidi varken veriye dokunmaz."""
    from deepfind import coordinator, exclusions
    from deepfind.app import HaricIsci, KokKaldirIsci
    db = str(tmp_path / "k.db")
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con); ensure_v5(con); ensure_v7(con)
    con.execute("INSERT INTO roots(display_path,canonical_path) VALUES (?,?)", ("C:\\", "c:\\"))
    con.execute("INSERT INTO files(path,name,ext) VALUES (?,?,?)", ("C:\\a.pdf","a.pdf",".pdf"))
    con.commit(); con.close()
    with coordinator.ScanLock(db):
        for worker in (KokKaldirIsci(db, PW, "C:\\"), HaricIsci(db, PW, "C:\\")):
            errors, done = [], []
            worker.hata.connect(errors.append)
            worker.bitti.connect(lambda *args: done.append(args))
            worker.kos()
            assert errors == ["AlreadyRunning"] and not done
    con = vault.open_vault(db, PW)
    assert con.execute("SELECT count(*) FROM files").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM roots").fetchone()[0] == 1
    assert exclusions.list_rules(con) == []
    con.close()


def _hata_kasasi(tmp_path):
    from deepfind import vault, schema
    from deepfind.migrate import ensure_current
    db = str(tmp_path / "hata-k.db")
    kok = str(tmp_path / "arsiv")
    os.makedirs(kok, exist_ok=True)
    con = vault.open_vault(db, PW)
    schema.ensure_schema(con)
    ensure_current(con)
    fid = con.execute("INSERT INTO files(path,name,ext) VALUES (?,?,?)",
                      (kok + "\\a.pdf", "a.pdf", ".pdf")).lastrowid
    kendi = con.execute("INSERT INTO scan_runs(root,started_at,result) VALUES (?,?,NULL)",
                        (kok, 1)).lastrowid
    yabanci = con.execute("INSERT INTO scan_runs(root,started_at,result) VALUES (?,?,NULL)",
                          ("C:\\baska", 1)).lastrowid
    con.execute("INSERT INTO scan_manifest VALUES (?,?,?,?)", (kendi, fid, 2, 3))
    con.execute("INSERT INTO scan_manifest VALUES (?,?,?,?)", (yabanci, fid, 4, 5))
    con.commit()
    con.close()
    return db, kok, kendi, yabanci


def test_isci_hata_kendi_kayitlarini_kapatir_yabanciya_dokunmaz(tmp_path, monkeypatch):
    """İşçi hatasında: kilit altında yalnız kendi run_id kapanır (error), yabancı açık kalır."""
    from deepfind.app import TaramaIsci
    db, kok, kendi, yabanci = _hata_kasasi(tmp_path)
    def sahte_run_scan(con_, kasa, kok_, **kw):
        if kw.get("inventory_only"):
            return {"run_id": kendi, "found": 1, "scope_complete": True}
        raise RuntimeError("synthetic")
    monkeypatch.setattr(coordinator, "run_scan", sahte_run_scan)
    isci = TaramaIsci(db, PW, [kok])
    hatalar, biten = [], []
    isci.hata.connect(hatalar.append)
    isci.bitti.connect(lambda d: biten.append(d))
    isci.kos()
    assert hatalar == ["RuntimeError: synthetic"] and not biten
    con = vault.open_vault(db, PW)
    try:
        satir = con.execute("SELECT result, error_code FROM scan_runs WHERE run_id=?", (kendi,)).fetchone()
        assert satir == ("error", "WORKER_ERROR")
        assert con.execute("SELECT count(*) FROM scan_manifest WHERE run_id=?", (kendi,)).fetchone()[0] == 0
        assert con.execute("SELECT finished_at FROM scan_runs WHERE run_id=?", (yabanci,)).fetchone()[0] is None
        assert con.execute("SELECT count(*) FROM scan_manifest WHERE run_id=?", (yabanci,)).fetchone()[0] == 1
    finally:
        con.close()


def test_isci_hata_kilit_mesgulse_temizligi_erteler(tmp_path, monkeypatch):
    """Kilit başkasındayken işçi hatası: temizlik ertelenir, kayıtlar açık kalır."""
    from deepfind.app import TaramaIsci
    db, kok, kendi, yabanci = _hata_kasasi(tmp_path)
    def sahte_run_scan(con_, kasa, kok_, **kw):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(coordinator, "run_scan", sahte_run_scan)
    isci = TaramaIsci(db, PW, [kok])
    hatalar = []
    isci.hata.connect(hatalar.append)
    with coordinator.ScanLock(db):
        isci.kos()
    assert hatalar == ["AlreadyRunning: baska bir tarama aktif"]
    con = vault.open_vault(db, PW)
    try:
        assert con.execute("SELECT finished_at FROM scan_runs WHERE run_id=?", (kendi,)).fetchone()[0] is None
        assert con.execute("SELECT finished_at FROM scan_runs WHERE run_id=?", (yabanci,)).fetchone()[0] is None
    finally:
        con.close()


def test_tara_hata_veritabanina_dokunmaz(pencere, monkeypatch):
    """Arayüz hata yolu yalnız bilgi verir; açık kayıtları kapatma işçinindir."""
    from PySide6.QtWidgets import QMessageBox
    uyarilar = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: uyarilar.append(a[-1]))
    con = pencere.con
    con.execute("INSERT INTO scan_runs(root,started_at,result) VALUES (?,?,NULL)", ("C:\\yabanci", 1))
    con.commit()
    pencere._scan_roots = ["C:\\yabanci"]
    pencere._tara_hata("synthetic-failure")
    assert uyarilar == ["synthetic-failure"]
    assert con.execute("SELECT count(*) FROM scan_runs WHERE finished_at IS NULL").fetchone()[0] == 1


def test_kurulum_tema_ve_toplu_klasor_islemleri(tmp_path):
    from deepfind.wizard import Sihirbaz
    from PySide6.QtCore import QCoreApplication, QEvent
    s = Sihirbaz()
    try:
        for i in range(3):
            folder = tmp_path / str(i)
            folder.mkdir()
            s._ekle_yol(str(folder))
        s.tema.setCurrentIndex(2)
        assert _app().property('deepfind_theme') == 'koyu'
        s.kok_liste.selectAll()
        s._kaldir()
        assert not s.secim['kokler']
        s._ekle_yol(str(tmp_path / '0'))
        s._tumunu_kaldir()
        assert s.kok_model.rowCount() == 0
        assert all((tmp_path / str(i)).is_dir() for i in range(3))
    finally:
        s.close()
        s.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_dar_gezinme_kapsam(pencere, tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    pencere._nav_toggle()
    assert pencere.rail.width() == 86 and pencere.nav.item(0).text() == ''
    assert pencere.nav.item(0).toolTip() == 'Ara'
    pencere._nav_toggle()
    assert pencere.nav.item(0).text() == 'Ara'
    pencere.scope_mode.setCurrentIndex(1)
    assert pencere.scope_sources.count() == 1
    # Kilit kaldirildi: kasa her zaman acik kalir.
    assert pencere._locked is False
    pencere.scan_log.appendPlainText('sentetik dosya yolu')
    assert pencere.scan_log.toPlainText()

def test_015_popup_background_and_automatic(pencere, monkeypatch):
    from deepfind import app as app_module
    from PySide6.QtCore import Slot
    class SlowWorker(app_module.TaramaIsci):
        @Slot()
        def kos(self):
            while not self._dur.is_set():
                time.sleep(0.01)
            self.bitti.emit({'result': 'cancelled'})
    monkeypatch.setattr(app_module, 'TaramaIsci', SlowWorker)
    pencere.nav.setCurrentRow(1)
    pencere._tara_baslat(automatic=True)
    _app().processEvents()
    assert not pencere.scan_dialog.isVisible()
    assert pencere.nav.currentRow() == 1
    worker = pencere.isci
    pencere.tara_btn.click()
    assert pencere.isci is worker and pencere.scan_dialog.isVisible()
    pencere.scan_counts.setText('sentetik sayaç')
    pencere.scan_dialog.close()
    assert pencere.isci is worker and not pencere.scan_dialog.isVisible()
    pencere.tara_btn.click()
    assert pencere.scan_counts.text() == 'sentetik sayaç'
    pencere._tara_iptal()
    deadline = time.monotonic() + 5
    while pencere.isci_thread is not None:
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline
    assert pencere.tara_btn.text() == 'Şimdi tara'
    assert pencere.nav.item(2).text() == 'Tarama'


def test_015_time_source_and_layout(pencere, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: None)
    from deepfind import scheduler as sched
    monkeypatch.setattr(sched, "autostart_clear", lambda *a: None)
    from PySide6.QtCore import QTime, Qt
    from PySide6.QtWidgets import QPushButton
    for hour, minute in [(0, 0), (23, 59)]:
        pencere.scan_time_edit.setTime(QTime(hour, minute))
        pencere._ayar_kaydet()
        assert migrate.get_setting(pencere.con, 'saat') == str(hour)
        assert migrate.get_setting(pencere.con, 'dakika') == str(minute)
        assert pencere.tarama_time.text() == f'{hour:02}:{minute:02}'
    assert pencere.source_path.text() == pencere.kok_model.item(0).data()
    assert not any(b.text() == 'Hakkında' for b in pencere.findChildren(QPushButton))
    pencere.show()
    _app().processEvents()
    buttons = [b for b, _ in pencere.rail_actions]
    # Kilit kaldirildi: rayda yalniz Cikis dugmesi, daralt dugmesinin altinda.
    assert len(buttons) == 1
    assert pencere.rail_toggle.y() < buttons[0].y()
    assert all(b.width() >= b.fontMetrics().horizontalAdvance(b.text()) + 20 for b in buttons)
    pencere._nav_toggle()
    _app().processEvents()
    assert pencere.nav.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
    assert pencere.nav.horizontalScrollBar().maximum() == 0


def test_015_pause_ack_and_tray_reset(pencere):
    from deepfind.app import TaramaIsci
    worker = TaramaIsci(pencere.kasa_yolu, PW, [])
    pencere.isci = worker
    pencere._tara_duraklat()
    assert pencere._scan_status == 'pausing'
    pencere._scan_paused(True)
    assert pencere._scan_status == 'paused'
    assert pencere.tara_btn.text() == 'Tarama duraklatıldı'
    pencere._tara_duraklat()
    assert pencere._scan_status == 'running'
    pencere._tara_iptal()
    pencere._scan_paused(False)
    assert pencere._scan_status == 'cancelling'
    pencere._scan_state('idle')
    if pencere.tepsi is not None:
        assert not pencere._tray_timer.isActive()
    pencere.isci = None
    assert len(theme.scan_icons()) == 8
    assert len({icon.cacheKey() for icon in theme.scan_icons()}) == 8

def test_015_lock_clears_dialog(pencere, monkeypatch):
    # Kilit ozelligi kaldirildi: kasa sifresiz acik kalir, kilitleme yoktur.
    assert not hasattr(pencere, 'kilitle')
    assert not hasattr(pencere, 'kilit_sure')
    pencere._scan_show()
    pencere.popup_scope.setText('sentetik yol')
    pencere.scan_current.setText('sentetik dosya')
    pencere._scan_metrics_update({'found':100})
    assert pencere.scan_dialog.isVisible()
    assert pencere.popup_scope.text() == 'sentetik yol'


def test_satirda_anlamsal_skor_ve_gizlenen_notu(pencere):
    """Sonuç satırı skoru gösterir, eşikle elenen varsa öneride not düşer."""
    from PySide6.QtCore import Qt
    pencere.show()
    fid, yol, ad = pencere.con.execute(
        "SELECT file_id, path, name FROM files").fetchone()
    sonuc = {"file_id": fid, "path": yol, "name": ad, "ext": ".pdf",
             "label": "Sayfa 1", "page": 1, "seg_id": 1, "snippet": "Ankara",
             "score": 82.6, "vec_skor": 0.826, "why": ["anlamsal benzerlik"],
             "years": [], "index_status": "ok", "error_code": None}
    pencere._sorgu_serbest = "Ankara"
    pencere._search_offset = 0
    pencere._arama_bitti({"request": ("Ankara", None, None, "", None, False),
                          "offset": 0,
                          "out": {"results": [sonuc], "suggestions": [],
                                  "gizlenen": 4, "has_more": False,
                                  "semantic": True}})
    satir = pencere.sonuc_model.index(0, 0).data(Qt.DisplayRole)
    assert "benzerlik skoru 0,83" in satir
    assert "4" in pencere.oneri.text() and "gizlendi" in pencere.oneri.text()
    assert pencere.zayif_btn.isVisible()
    assert not pencere.search_more.isVisible()


def test_zayif_sadece_bos_durum_ve_sonrakiyle_acilir(pencere, monkeypatch):
    """Taban altı sorguda güçlü eşleşme yok denir, Sonraki sonuçlar zayıfları açar."""
    from deepfind import rank
    pencere.show()
    pencere.arama_kutu.setText("Kuantum bilgisayar")
    pencere._sorgu_serbest = "Kuantum bilgisayar"
    pencere._search_offset = 0
    pencere._arama_bitti({"request": ("Kuantum bilgisayar", None, None, "", None, False),
                          "offset": 0,
                          "out": {"results": [], "suggestions": [],
                                  "gizlenen": 8, "has_more": False,
                                  "zayif_sadece": True, "semantic": True}})
    assert pencere.search_empty.title.text() == "Güçlü eşleşme bulunamadı"
    assert pencere.zayif_btn.isVisible()
    assert not pencere.search_more.isVisible()
    # Sonraki sonuclar yalniz sayfa degistirir; zayif akisi ayri dugmededir.
    pencere._search_next()
    assert pencere._zayif_goster is False
    assert pencere._search_thread is None
    gorulen = {}
    gercek = rank.search_semantic
    def kayitli(*a, **k):
        gorulen["zayif"] = k.get("zayiflari_goster", False)
        return gercek(*a, **k)
    monkeypatch.setattr(rank, "search_semantic", kayitli)
    pencere._zayif_ac()
    assert pencere._zayif_goster is True
    assert pencere._search_offset == 0
    _wait_search(pencere)
    assert gorulen.get("zayif") is True
    assert "gösteriliyor" in pencere.oneri.text()
    assert len(pencere.sonuclar) >= 1
    # Ekleme tekrarsiz: ayni belge iki yanitta da gelse bir kez listelenir.
    ilk = dict(pencere.sonuclar[0])
    sayi = len(pencere.sonuclar)
    pencere._arama_bitti({"request": ("Kuantum bilgisayar", None, None, "", None, True),
                          "offset": 0,
                          "out": {"results": [ilk], "suggestions": [],
                                  "gizlenen": 0, "has_more": False,
                                  "semantic": True}})
    kimlikler = [s["file_id"] for s in pencere.sonuclar]
    assert len(kimlikler) == len(set(kimlikler)) == sayi


def _sentetik_sonuc(i, sayfa=1):
    return {"file_id": 9000 + i, "path": f"/tmp/b{i}.pdf", "name": f"b{i}.pdf",
            "ext": ".pdf", "label": f"Sayfa {sayfa}", "page": sayfa, "seg_id": i,
            "snippet": "Ankara", "score": 80.0, "vec_skor": 0.8,
            "why": ["anlamsal benzerlik"], "years": [], "index_status": "ok",
            "error_code": None}


def _sentetik_yanit(sorgu, offset, res, devami=True, giz=5):
    return {"request": sorgu, "offset": offset,
            "out": {"results": res, "suggestions": [], "gizlenen": giz,
                    "has_more": devami, "semantic": True}}


def test_uc_sayfada_imlec_ilerler(pencere, monkeypatch):
    """Normal sayfalama yerini korur: 2. sayfadan sonra 3. istek 100'den başlar."""
    monkeypatch.setattr(pencere, "_thumblari_baslat", lambda: None)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._sorgu_serbest = "Ankara"
    req = ("Ankara", None, None, "", None, False)
    pencere._search_offset = 0
    pencere._arama_bitti(_sentetik_yanit(req, 0, [_sentetik_sonuc(i) for i in range(50)], True, 5))
    assert pencere._ilerleme == 50 and len(pencere.sonuclar) == 50
    cagrilar = []
    pencere._ara_simdi = lambda reset=True: cagrilar.append(
        (reset, pencere._search_offset, pencere._zayif_goster))
    pencere._search_next()
    assert pencere._search_offset == 50
    del pencere._ara_simdi
    pencere._arama_bitti(_sentetik_yanit(req, 50, [_sentetik_sonuc(50 + i) for i in range(50)], True, 5))
    assert pencere._ilerleme == 100
    pencere._ara_simdi = lambda reset=True: cagrilar.append(
        (reset, pencere._search_offset, pencere._zayif_goster))
    pencere._search_next()
    assert pencere._search_offset == 100
    del pencere._ara_simdi


def test_ikinci_sayfadan_zayif_acis_atlamaz(pencere, monkeypatch):
    """Zayıf açılışta imleç tüketilen güçlüden devam eder; tekrar/kayıp yok."""
    monkeypatch.setattr(pencere, "_thumblari_baslat", lambda: None)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._sorgu_serbest = "Ankara"
    req = ("Ankara", None, None, "", None, False)
    pencere._search_offset = 0
    pencere._arama_bitti(_sentetik_yanit(req, 0, [_sentetik_sonuc(i) for i in range(50)], True, 30))
    pencere._search_offset = 50
    pencere._arama_bitti(_sentetik_yanit(req, 50, [_sentetik_sonuc(50 + i) for i in range(50)], False, 30))
    assert pencere._ilerleme == 100
    assert pencere.zayif_btn.isVisible()
    cagrilar = []
    pencere._ara_simdi = lambda reset=True: cagrilar.append(
        (reset, pencere._search_offset, pencere._zayif_goster))
    pencere._zayif_ac()
    assert pencere._search_offset == 100 and pencere._zayif_goster is True
    del pencere._ara_simdi
    zayif_req = ("Ankara", None, None, "", None, True)
    zayiflar = [dict(_sentetik_sonuc(200 + i), file_id=9500 + i) for i in range(30)]
    pencere._arama_bitti(_sentetik_yanit(zayif_req, 100, zayiflar, False, 0))
    kimlikler = [s["file_id"] for s in pencere.sonuclar]
    assert len(kimlikler) == len(set(kimlikler)) == 80
    assert pencere._ilerleme == 130
    assert not pencere.zayif_btn.isVisible()


def test_filtre_ve_bos_sorgu_sayfalama_durumunu_sifirlar(pencere, monkeypatch):
    """Filtre değişimi ve boş sorgu imleç, düğme ve bayrakları sıfırlar."""
    monkeypatch.setattr(pencere, "_thumblari_baslat", lambda: None)
    monkeypatch.setattr(pencere, "_arama_baslat", lambda: None)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._sorgu_serbest = "Ankara"
    req = ("Ankara", None, None, "", None, False)
    pencere._search_offset = 0
    pencere._arama_bitti(_sentetik_yanit(req, 0, [_sentetik_sonuc(i) for i in range(50)], True, 5))
    assert pencere._ilerleme == 50
    pencere.etiket_filtre.setText("x")
    assert pencere._ilerleme == 0 and pencere._search_offset == 0
    assert pencere._zayif_goster is False
    assert not pencere.search_more.isVisible() and not pencere.zayif_btn.isVisible()
    pencere.etiket_filtre.setText("")
    pencere.arama_kutu.setText("")
    pencere._ara_simdi()
    assert pencere.sonuclar == [] and pencere._ilerleme == 0
    assert not pencere.search_more.isVisible() and not pencere.zayif_btn.isVisible()


def test_ikinci_sayfada_hata_gostergeyi_kapatip_tekrara_izin_verir(pencere, monkeypatch):
    """Sayfa 2/zayıf-açma hatasında gösterge kapanır, sonuçlar korunur, yeniden deneme mümkün."""
    monkeypatch.setattr(pencere, "_thumblari_baslat", lambda: None)
    pencere.show()
    pencere.arama_kutu.setText("Ankara")
    pencere._sorgu_serbest = "Ankara"
    req = ("Ankara", None, None, "", None, False)
    pencere._search_offset = 0
    pencere._arama_bitti(_sentetik_yanit(req, 0, [_sentetik_sonuc(i) for i in range(50)], True, 5))
    assert len(pencere.sonuclar) == 50 and pencere._ilerleme == 50
    assert pencere.search_more.isVisible()
    # sayfa 2 isteği hatayla döndü (işçi artık offset gönderiyor)
    pencere._search_offset = 50
    pencere.search_progress.show()
    pencere._arama_bitti({"request": req, "offset": 50, "error": "TimeoutError"})
    assert pencere.search_progress.isHidden()
    assert len(pencere.sonuclar) == 50 and pencere._ilerleme == 50
    assert pencere._search_offset == 50
    assert pencere.search_more.isVisible()
    assert "tamamlanamadı" in pencere.oneri.text()
    # zayıf açma hatası: bayrak geri alınır, düğme yeniden görünür
    pencere._zayif_goster = True
    pencere._sonuc_gizlenen = 30
    zreq = ("Ankara", None, None, "", None, True)
    pencere.search_progress.show()
    pencere._arama_bitti({"request": zreq, "offset": 50, "error": "RuntimeError"})
    assert pencere.search_progress.isHidden()
    assert pencere._zayif_goster is False
    assert pencere.zayif_btn.isVisible()
    assert len(pencere.sonuclar) == 50

    # After expansion succeeds, an error on a later page keeps expanded mode.
    pencere._zayif_goster = True
    weak_rows = [_sentetik_sonuc(i) for i in range(50, 100)]
    pencere._arama_bitti(_sentetik_yanit(zreq, 50, weak_rows, True, 0))
    pencere._search_offset = 100
    pencere.search_progress.show()
    pencere._arama_bitti({"request": zreq, "offset": 100,
                         "out": {"semantic_error": "Model hazır değil"}})
    assert pencere.search_progress.isHidden()
    assert pencere._zayif_goster is True
    assert len(pencere.sonuclar) == 100
    assert pencere.search_more.isVisible()
    assert "Model hazır değil" in pencere.oneri.text()
    retried = []
    monkeypatch.setattr(pencere, "_ara_simdi", lambda reset: retried.append(
        (reset, pencere._search_offset, pencere._zayif_goster)))
    pencere._search_next()
    assert retried == [(False, 100, True)]


def test_ocr_page_progress_adds_timestamp_without_changing_scan_stage(pencere):
    import datetime
    from deepfind import theme

    stamp = datetime.datetime(2026, 11, 15, 1, 39, 50).timestamp()
    stage = pencere.popup_status.text()
    pencere._scan_progress(dict(ocr_page=306, ocr_page_finished=False,
                                timestamp=stamp, path='test.pdf'))
    message = theme.t("OCR: {page}. sayfa okunuyor.", page=306)
    assert f"[01:39:50] {message} • test.pdf" in pencere.scan_log.toPlainText()
    assert pencere.popup_status.text() == stage


def test_scan_has_known_total_two_percentages_and_phase_eta(pencere):
    from types import SimpleNamespace
    import datetime, time
    pencere._scan_progress({'found':7,'inventory_ready':False})
    assert pencere.tarama_bar.maximum()==0
    assert pencere.scan_metrics['documents_remaining'].text()=='—'
    data={'inventory_ready':True,'inventory_complete':True,'found':10,'documents_total':10,
          'documents_done':4,'phase_key':'content','phase_done':8,'phase_total':10,
          'phase_elapsed':40,'stage':'İçerik okunuyor','path':'sentetik.txt'}
    pencere.scan_started=datetime.datetime.now();pencere._scan_elapsed=time.monotonic()-60
    pencere.isci=SimpleNamespace(snapshot=lambda:data)
    try:
        pencere._scan_clock_update()
        assert pencere.tarama_bar.value()==40 and pencere.scan_phase_bar.value()==80
        assert pencere.scan_metrics['documents_remaining'].text()=='6'
        assert '4 / 10' in pencere.scan_progress_detail.text()
        assert 'kalan ~0 dk 10 sn' in pencere.scan_clock.text()
    finally:pencere.isci=None


@pytest.mark.parametrize('downloaded', [False, True])
def test_manual_scan_prepares_model_before_inventory(pencere, monkeypatch, tmp_path, downloaded):
    from deepfind import coordinator, model_ui

    scopes = []
    prompts = []
    root = str(tmp_path / 'Seçilen klasör')
    readiness = {'hazir': False, 'kod': 'MODEL_MISSING', 'yardim': 'Model eksik'}

    def scan(_con, _db, path, **kwargs):
        scopes.append(path)
        return {'found': 0, 'scope_complete': True, 'run_id': -1,
                'result': 'complete', 'complete': True}

    def download(_window, *, tarama, sebep):
        assert tarama and sebep == readiness['yardim']
        assert not scopes
        prompts.append(sebep)
        if downloaded:
            readiness.update(hazir=True, kod=None, yardim='')
        return downloaded

    monkeypatch.setattr(coordinator, 'embedding_hazirlik', lambda stop: readiness.copy())
    monkeypatch.setattr(coordinator, 'run_scan', scan)
    monkeypatch.setattr(model_ui, 'indir_penceresi', download)
    pencere._tara_baslat(roots=[root])
    deadline = time.monotonic() + 5
    while pencere.isci_thread is not None:
        _app().processEvents()
        time.sleep(0.01)
        assert time.monotonic() < deadline
    assert len(prompts) == 1
    assert scopes == ([root, root] if downloaded else [])


def test_partial_scan_shows_model_help_and_clears_running_status(pencere):
    import datetime
    import time
    from types import SimpleNamespace

    reason = 'Anlamsal arama modeli bulunamadı.'
    stats = {'result': 'partial', 'reason_help': reason, 'phase_key': 'finalize',
             'inventory_ready': True, 'documents_total': 5, 'documents_done': 0}
    pencere.scan_started = datetime.datetime.now()
    pencere._scan_elapsed = time.monotonic()
    pencere.isci = SimpleNamespace(snapshot=lambda: stats)
    try:
        pencere._scan_clock_update()
        assert 'Son kontroller sürüyor.' in pencere.scan_clock.text()
        pencere._tara_bitti(stats)
        assert reason in pencere.scan_progress_detail.text()
        assert 'Son kontroller sürüyor.' not in pencere.scan_clock.text()
        assert not pencere.scan_details_toggle.isChecked()
    finally:
        pencere.isci = None


def test_inaccessible_inventory_is_labelled_as_partial(pencere):
    pencere._scan_progress({'inventory_ready':True,'inventory_complete':False,
        'documents_total':10,'documents_done':10,'found':10,'stage':'Son kontroller'})
    assert 'Envanter eksik' in pencere.scan_progress_detail.text()
    assert 'Bilinen belgeler' in pencere.tarama_bar.format()


def test_015_without_tray(pencere):
    tray = pencere.tepsi
    pencere.tepsi = None
    try:
        for state in ('running','pausing','paused','cancelling','idle'):
            pencere._scan_state(state)
        assert pencere.tara_btn.text() == 'Şimdi tara'
        pencere._scan_show()
        assert pencere.scan_dialog.isVisible()
    finally:
        pencere.tepsi = tray


def test_ayarlar_sayfasi_gezinme_hatasiz(pencere):
    """Ayarlar sayfasina normal gezinti: kaldirilmis kurtarma cagrisi yok."""
    from PySide6.QtWidgets import QApplication
    pencere._ekran(5)
    QApplication.processEvents()
    assert pencere.yigin.currentIndex() == 5
    assert hasattr(pencere, "ayar_tema_sec")
    assert pencere.ayar_tema_sec.currentData() == pencere.tema_sec.currentData()


def test_tur_secimi_varsayilan_tumu_bos_engel(pencere, monkeypatch):
    """Tur kutulari varsayilanda tumu isaretli; bos secim taramayi baslatmaz."""
    from PySide6.QtWidgets import QMessageBox
    from deepfind import scan as scan_mod
    pencere._turleri_tazele()
    assert len(pencere.tur_kutular) == len(scan_mod.TUM_TURLER)
    assert all(k.isChecked() for k in pencere.tur_kutular.values())
    assert str(len(scan_mod.TUM_TURLER)) in pencere.tur_ozet.text()
    pencere.tur_kutular[".pdf"].setChecked(False)
    assert ".pdf" not in scan_mod.secili_turler(pencere.con)
    pencere._tum_turler()
    assert scan_mod.secili_turler(pencere.con) == set(scan_mod.TUM_TURLER)
    for k in pencere.tur_kutular.values():
        k.setChecked(False)
    assert scan_mod.baslatma_engeli(pencere.con)
    nedenler = []
    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: nedenler.append(a[-1] if a else "") or 0)
    pencere._tara_baslat()
    assert pencere.isci_thread is None
    assert nedenler and "tür" in nedenler[0]


def test_sihirbaz_tema_dugme_yazisi_gosterimde_kalir():
    """QWizard ilk gosterimde CustomButton1 yazisini silmemeli (setButtonText yolu)."""
    _app()
    from PySide6.QtWidgets import QWizard
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings
    from deepfind import identity
    from deepfind.wizard import Sihirbaz
    onceki = QSettings(identity.APP_IDENTITY, "Appearance").value("theme", "sistem")
    QSettings(identity.APP_IDENTITY, "Appearance").setValue("theme", "sistem")
    try:
        s = Sihirbaz()
        s.show()
        _app().processEvents()
        _app().processEvents()
        assert "Tema" in s.buttonText(QWizard.CustomButton1)
        assert "Sistem temas" in s.buttonText(QWizard.CustomButton1)
        s.tema.setCurrentIndex(max(0, s.tema.findData("acik")))
        _app().processEvents()
        assert "k tema" in s.buttonText(QWizard.CustomButton1)
        assert s.secim["tema"] == "acik"
        assert s.button(QWizard.CustomButton1) is s.theme_button
        s.close()
        s.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    finally:
        QSettings(identity.APP_IDENTITY, "Appearance").setValue("theme", onceki)
