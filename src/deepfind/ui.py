"""Shared visual components: surfaces, rows, badges, empty states.

Design rule: single surface + hairline divider. No box inside a box; colors
always come through `theme.pal()`, never hardcoded."""
from PySide6.QtCore import Qt, QSize, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QFontMetrics, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget,
                               QStyledItemDelegate, QStyle, QSizePolicy)
from . import theme
from .theme import t


def label(text, role=None):
    widget = QLabel(text)
    widget.setWordWrap(True)
    if role:
        widget.setProperty(role, True)
    return widget


def card():
    panel = QFrame()
    panel.setObjectName("card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    return panel, layout


def bolme():
    """Thin horizontal line between sections."""
    cizgi = QFrame()
    cizgi.setObjectName("ayrac")
    cizgi.setFrameShape(QFrame.NoFrame)
    return cizgi


def ayrac_d():
    """Thin vertical line between columns."""
    cizgi = QFrame()
    cizgi.setObjectName("ayracD")
    cizgi.setFrameShape(QFrame.NoFrame)
    return cizgi


def sayfa_basi(baslik, aciklama=""):
    """Page title strip: title + description; controls dock right."""
    bar = QWidget()
    bar.setObjectName("headBar")
    bar.setAttribute(Qt.WA_StyledBackground, True)
    outer = QHBoxLayout(bar)
    outer.setContentsMargins(22, 13, 22, 13)
    outer.setSpacing(16)
    text = QVBoxLayout()
    text.setContentsMargins(0, 0, 0, 0)
    text.setSpacing(3)
    bar.baslik = QLabel(baslik)
    bar.baslik.setProperty("baslik", True)
    text.addWidget(bar.baslik)
    bar.aciklama = QLabel(aciklama)
    bar.aciklama.setProperty("ikincil", True)
    bar.aciklama.setWordWrap(True)
    bar.aciklama.setVisible(bool(aciklama))
    text.addWidget(bar.aciklama)
    outer.addLayout(text, 1)
    bar.denetim = QHBoxLayout()
    bar.denetim.setContentsMargins(0, 0, 0, 0)
    bar.denetim.setSpacing(8)
    bar.denetim.setAlignment(Qt.AlignVCenter)
    outer.addLayout(bar.denetim)
    return bar


def bolum(baslik):
    """Section title (not a box, just text)."""
    return label(baslik, "eyebrow")


def sayac(text=""):
    """Counter badge."""
    chip = QLabel(text)
    chip.setProperty("sayac", True)
    chip.setAlignment(Qt.AlignCenter)
    chip.setMinimumWidth(26)
    chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return chip


def ilerleme_cubugu(yukseklik=24):
    """Belirgin ilerleme cubugu: global ince stili ezer.

    Yuzde metinli (determinate) ve toplami bilinmeyen (indeterminate)
    cubuklar icin ortak bilesen: yeterli yukseklik + ortali metin.
    Ince global cubuk yalniz metinsiz mesgul gostergelerinde kalir
    (arama, onizleme). Ikincil/faz cubuklarinda yukseklik=20.
    """
    bar = QProgressBar()
    bar.setTextVisible(True)
    bar.setProperty("labeledBar", True)
    radius = max(5, min(8, yukseklik // 3))
    bar.setStyleSheet(
        "QProgressBar { min-height: %dpx; max-height: %dpx; border-radius: %dpx; text-align: center; }"
        " QProgressBar::chunk { border-radius: %dpx; }"
        % (yukseklik, yukseklik, radius, radius))
    return bar


def stat_seridi(kalemler):
    """Metric strip: (title, value, caption) triples with crisp vertical hairlines."""
    strip = QWidget()
    strip.setObjectName("statStrip")
    strip.setAttribute(Qt.WA_StyledBackground, True)
    row = QHBoxLayout(strip)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(0)
    for index, (key, value, hint) in enumerate(kalemler):
        if index:
            row.addWidget(ayrac_d())
        cell = QWidget()
        inner = QVBoxLayout(cell)
        inner.setContentsMargins(20, 15, 20, 15)
        inner.setSpacing(4)
        inner.addWidget(label(key, "eyebrow"))
        deger = QLabel(value)
        deger.setProperty("subheading", True)
        font = QFont(deger.font())
        font.setPixelSize(22)
        font.setWeight(QFont.Bold)
        deger.setFont(font)
        inner.addWidget(deger)
        if hint:
            inner.addWidget(label(hint, "ikincil"))
        inner.addStretch(1)
        row.addWidget(cell, 1)
        cell.deger = deger
    return strip


def ayar_satiri(baslik, ipucu, denetim):
    """Settings row: title+hint left, control right; hairline rule below."""
    satir = QWidget()
    outer = QHBoxLayout(satir)
    outer.setContentsMargins(4, 11, 4, 11)
    outer.setSpacing(20)
    sol = QVBoxLayout()
    sol.setContentsMargins(0, 0, 0, 0)
    sol.setSpacing(2)
    ad = QLabel(baslik)
    ad.setWordWrap(True)
    font = QFont(ad.font())
    font.setWeight(QFont.DemiBold)
    ad.setFont(font)
    sol.addWidget(ad)
    if ipucu:
        sol.addWidget(label(ipucu, "ikincil"))
    outer.addLayout(sol, 1)
    if isinstance(denetim, QWidget):
        outer.addWidget(denetim, 0, Qt.AlignRight | Qt.AlignVCenter)
    else:
        outer.addLayout(denetim)
    cizgi = bolme()
    kutu = QWidget()
    kutu.setLayout(QVBoxLayout(kutu))
    kutu.layout().setContentsMargins(0, 0, 0, 0)
    kutu.layout().setSpacing(0)
    kutu.layout().addWidget(satir)
    kutu.layout().addWidget(cizgi)
    return kutu


class GorselKutusu(QLabel):
    """An image that fits its thumbnail box, rescaling when the box changes.

No fixed height is ever used: when the column shortens, a fixed box overflows
and collides with the texts below. This component keeps the aspect ratio; the box never
goes under its minimum measure, it takes the extra space itself."""

    def __init__(self, parent=None, minimum=(180, 0), maximum_height=420):
        super().__init__(parent)
        self.setObjectName("thumbBox")
        self.setAlignment(Qt.AlignCenter)
        self.setAccessibleName(t("Seçili evrak önizlemesi"))
        self.setMinimumSize(*minimum)
        self.setMaximumHeight(maximum_height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self._kaynak = None
        self._yerlestir()

    def gorsel_ata(self, pixmap):
        self._kaynak = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self._yerlestir()

    def yenile(self):
        self._yerlestir()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._yerlestir()

    def _yerlestir(self):
        if self._kaynak is None:
            p = theme.pal()
            self.setPixmap(theme.symbol_icon("document", p["ikincil"]).pixmap(32, 32))
            return
        hedef = QSize(max(1, self.width() - 12), max(1, self.height() - 12))
        self.setPixmap(self._kaynak.scaled(hedef, Qt.KeepAspectRatio,
                                           Qt.SmoothTransformation))


class Toast(QWidget):
    """In-window confirmation strip: fades by itself, never shifts the layout."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(14, 10, 16, 10)
        self.row.setSpacing(10)
        self.icon = QLabel()
        self.row.addWidget(self.icon)
        self.text = QLabel("")
        self.text.setProperty("toast", True)
        self.text.setWordWrap(True)
        self.text.setMaximumWidth(420)
        self.row.addWidget(self.text, 1)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)
        self.hide()

    def goster(self, mesaj, sure=2400):
        pal = theme.pal()
        self.icon.setPixmap(theme.symbol_icon("check", pal["marka"]).pixmap(16, 16))
        self.text.setText(mesaj)
        self.setStyleSheet(
            f"QWidget {{ background: {pal['panel']}; border: 1px solid {pal['marka_sinir']};"
            f" border-radius: 10px; }}"
            f" QLabel {{ background: transparent; border: none; color: {pal['metin']};"
            f" font-size: 12px; font-weight: 600; }}")
        self.adjustSize()
        self.yerlestir()
        self.show()
        self.raise_()
        self._hide_timer.start(sure)

    def yerlestir(self):
        parent = self.parentWidget()
        if parent is None:
            return
        margin = 22
        self.move(max(margin, parent.width() - self.width() - margin),
                  max(margin, parent.height() - self.height() - 34))


def brand(layout, *, size=34):
    row = QHBoxLayout()
    row.setSpacing(11)
    icon = QLabel()
    icon.setPixmap(theme.app_icon().pixmap(size, size))
    icon.setAccessibleName("DeepFind logosu")
    row.addWidget(icon)
    text = QVBoxLayout()
    text.setContentsMargins(0, 0, 0, 0)
    text.setSpacing(1)
    from .version import __version__
    title = QHBoxLayout()
    title.setContentsMargins(0, 0, 0, 0)
    title.setSpacing(6)
    ad = QLabel("DeepFind")
    font = QFont(ad.font())
    font.setPixelSize(15)
    font.setWeight(QFont.Bold)
    ad.setFont(font)
    title.addWidget(ad)
    surum = QLabel(__version__)
    surum.setProperty("eyebrow", True)
    title.addWidget(surum)
    title.addStretch()
    text.addLayout(title)
    alt = QLabel(t("BELGE ARŞİVİNİZ"))
    alt.setProperty("eyebrow", True)
    text.addWidget(alt)
    row.addLayout(text, 1)
    layout.addLayout(row)


class EmptyState(QWidget):
    def __init__(self, title, text, kind="search", parent=None):
        super().__init__(parent)
        self.kind = kind
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.addStretch()
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignCenter)
        self.icon.setFixedSize(68, 68)
        self.yenile()
        kutu = QHBoxLayout()
        kutu.addStretch()
        kutu.addWidget(self.icon)
        kutu.addStretch()
        layout.addLayout(kutu)
        layout.addSpacing(4)
        self.title = label(title, "subheading")
        self.title.setAlignment(Qt.AlignCenter)
        self.text = label(text, "ikincil")
        self.text.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addStretch()

    def sizeHint(self):
        return QSize(340, 220)

    def yenile(self):
        p = theme.pal()
        self.icon.setPixmap(theme.symbol_icon(self.kind, p["marka"]).pixmap(30, 30))
        self.icon.setStyleSheet(
            f"QLabel {{ background: {p['marka_tint']}; border: 1px solid {p['marka_sinir']};"
            f" border-radius: 18px; padding: 16px; }}")


class CardDelegate(QStyledItemDelegate):
    """Flat list row: title + secondary lines; left accent bar when selected.

With `thumb=True` a thumbnail box is drawn at the row head. The image
comes from `Qt.DecorationRole` (QPixmap); without one an icon lands on neutral ground,
so load latency never jolts the layout into reflow."""

    _ONBELLEK = {}

    def __init__(self, parent, kind="document", *, compact=False, thumb=False):
        super().__init__(parent)
        self.kind = kind
        self.compact = compact
        self.thumb = thumb

    def _ikon(self, renk):
        anahtar = (self.kind, renk)
        if anahtar not in CardDelegate._ONBELLEK:
            CardDelegate._ONBELLEK[anahtar] = theme.symbol_icon(self.kind, renk)
        return CardDelegate._ONBELLEK[anahtar]

    def _satir_yuksekligi(self):
        if self.compact:
            return 58
        if self.kind == "document":
            return 108
        return 80

    def sizeHint(self, option, index):
        return QSize(240, self._satir_yuksekligi())

    def _gorsel_ciz(self, painter, index, kutu: QRectF, p):
        """Draw the thumbnail box; place an icon on neutral ground when imageless."""
        pixmap = index.data(Qt.DecorationRole)
        painter.setPen(QPen(QColor(p["sinir"]), 1.0))
        painter.setBrush(QColor(p["gorsel_zemin"]))
        painter.drawRoundedRect(kutu, 7, 7)
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            ic_kutu = kutu.adjusted(1.5, 1.5, -1.5, -1.5)
            gorsel = pixmap.scaled(int(ic_kutu.width()), int(ic_kutu.height()),
                                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
            kirp = QPainterPath()
            kirp.addRoundedRect(ic_kutu, 6, 6)
            painter.save()
            painter.setClipPath(kirp)
            painter.drawPixmap(int(ic_kutu.left() + (ic_kutu.width() - gorsel.width()) / 2),
                               int(ic_kutu.top() + (ic_kutu.height() - gorsel.height()) / 2),
                               gorsel)
            painter.restore()
            return
        ikon = self._ikon(p["ikincil"]).pixmap(20, 20)
        painter.drawPixmap(int(kutu.center().x() - 10), int(kutu.center().y() - 10), ikon)

    def paint(self, painter, option, index):
        p = theme.pal()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(option.rect)
        rect = QRectF(option.rect.adjusted(2, 2, -2, -3))
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected:
            painter.setPen(QPen(QColor(p["marka_sinir"]), 1.0))
            painter.setBrush(QColor(p["secili"]))
            painter.drawRoundedRect(rect, 9, 9)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(p["marka"]))
            painter.drawRoundedRect(QRectF(rect.left() + 1, rect.top() + 9, 3, rect.height() - 18), 1.5, 1.5)
        elif hovered:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(p["yuzey2"]))
            painter.drawRoundedRect(rect, 9, 9)
        else:
            # Subtle hairline divider between resting rows for easy scanning
            ayrac_renk = QColor(p["sinir"])
            ayrac_renk.setAlpha(150)
            painter.setPen(QPen(ayrac_renk, 1.0))
            painter.drawLine(int(rect.left() + 12), int(rect.bottom() + 1),
                             int(rect.right() - 12), int(rect.bottom() + 1))

        lines = str(index.data(Qt.DisplayRole) or "").splitlines()
        ust = int(rect.top())
        gorsel_genislik = 0
        if self.thumb:
            kutu = (QRectF(rect.left() + 10, ust + 5, 36, 44) if self.compact
                    else QRectF(rect.left() + 12, ust + 9, 64, 84))
            self._gorsel_ciz(painter, index, kutu, p)
            gorsel_genislik = int(kutu.width()) + 12
        sol = int(rect.left() + 16 + gorsel_genislik)
        genislik = max(20, int(rect.width() - 28 - gorsel_genislik))
        if self.compact:
            satirlar = (14, 12)
            yukseklikler = (22, 18)
            y_cursor = ust + 8
            if not self.thumb:
                onbellek = self._ikon(p["marka"] if selected else p["ikincil"])
                onbellek.paint(painter, QRect(int(rect.left() + 14), int(rect.top() + 15), 20, 20))
                sol = int(rect.left() + 46)
                genislik = max(20, int(rect.width() - 58))
        else:
            satirlar = (14, 12, 12, 12, 11)
            yukseklikler = (20, 17, 17, 19, 17)
            y_cursor = ust + 7
        for i, metin in enumerate(lines[: len(satirlar)]):
            font = QFont(option.font)
            font.setPixelSize(satirlar[i])
            if i == 0:
                font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            if i == 0 or (i == 3 and not self.compact):
                painter.setPen(QColor(p["metin"]))
            else:
                painter.setPen(QColor(p["ikincil"]))
            fm = QFontMetrics(font)
            satir_y = y_cursor + yukseklikler[i]
            if satir_y > rect.bottom() + 2:
                break
            painter.drawText(sol, satir_y - 3,
                             fm.elidedText(metin, Qt.ElideRight, genislik))
            y_cursor = satir_y
        painter.restore()


class Cip(QFrame):
    """Removable filter chip: tag + × button (paperless filter badge pattern)."""

    silindi = Signal()

    def __init__(self, metin, parent=None):
        super().__init__(parent)
        self.setObjectName("cip")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 3, 5, 3)
        row.setSpacing(6)
        self.etiket = QLabel(metin)
        self.etiket.setProperty("cipMetin", True)
        self.etiket.setToolTip(metin)
        self.etiket.setMaximumWidth(175)
        self.etiket.setText(QFontMetrics(self.etiket.font()).elidedText(metin, Qt.ElideRight, 175))
        row.addWidget(self.etiket)
        self.kaldir = QPushButton("×")
        self.kaldir.setObjectName("cipKaldir")
        self.kaldir.setFixedSize(17, 17)
        self.kaldir.setCursor(Qt.PointingHandCursor)
        self.kaldir.setToolTip(t("Bu filtreyi kaldır"))
        self.kaldir.setAccessibleName(t("{metin} filtresini kaldır", metin=metin))
        self.kaldir.clicked.connect(self.silindi.emit)
        row.addWidget(self.kaldir)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)


class GridDelegate(QStyledItemDelegate):
    """Grid view: thumbnail on top, name and one info line below."""

    def __init__(self, parent, hucre=(176, 214)):
        super().__init__(parent)
        self.hucre = hucre

    def sizeHint(self, option, index):
        return QSize(*self.hucre)

    def paint(self, painter, option, index):
        p = theme.pal()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(option.rect)
        rect = QRectF(option.rect.adjusted(5, 5, -5, -5))
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        painter.setPen(QPen(QColor(p["marka"] if selected else
                                   (p["sinir_guclu"] if hovered else p["sinir"])),
                            1.5 if selected else 1.0))
        painter.setBrush(QColor(p["secili"] if selected else
                                (p["yuzey2"] if hovered else p["panel"])))
        painter.drawRoundedRect(rect, 11, 11)
        kutu = QRectF(rect.left() + 9, rect.top() + 9, rect.width() - 18, rect.height() - 66)
        pixmap = index.data(Qt.DecorationRole)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(p["gorsel_zemin"]))
        painter.drawRoundedRect(kutu, 7, 7)
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            gorsel = pixmap.scaled(int(kutu.width()), int(kutu.height()),
                                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
            kirp = QPainterPath()
            kirp.addRoundedRect(kutu, 7, 7)
            painter.save()
            painter.setClipPath(kirp)
            painter.drawPixmap(int(kutu.left() + (kutu.width() - gorsel.width()) / 2),
                               int(kutu.top() + (kutu.height() - gorsel.height()) / 2),
                               gorsel)
            painter.restore()
        else:
            ikon = theme.symbol_icon("document", p["ikincil"]).pixmap(24, 24)
            painter.drawPixmap(int(kutu.center().x() - 12), int(kutu.center().y() - 12), ikon)
        lines = str(index.data(Qt.DisplayRole) or "").splitlines()
        ad = QFont(option.font)
        ad.setPixelSize(12)
        ad.setWeight(QFont.DemiBold)
        painter.setFont(ad)
        painter.setPen(QColor(p["metin"]))
        genislik = int(rect.width() - 18)
        painter.drawText(int(rect.left() + 10), int(kutu.bottom() + 22),
                         QFontMetrics(ad).elidedText(lines[0] if lines else "", Qt.ElideMiddle, genislik))
        if len(lines) > 1:
            alt = QFont(option.font)
            alt.setPixelSize(11)
            painter.setFont(alt)
            painter.setPen(QColor(p["ikincil"]))
            painter.drawText(int(rect.left() + 10), int(kutu.bottom() + 39),
                             QFontMetrics(alt).elidedText(" • ".join(lines[1:3]),
                                                          Qt.ElideRight, genislik))
        painter.restore()
