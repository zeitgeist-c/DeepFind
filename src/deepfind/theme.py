"""Design tokens and the app stylesheet (Archival Studio visual language).

Single surface + hairline divider: crisp layered contrast, zero hardcoded colors
outside TOKENS. Wherever a color is needed in code, call `pal()`."""
from __future__ import annotations

TOKENS = {
    "acik": {
        "zemin": "#F5F6F8",
        "panel": "#FFFFFF",
        "yuzey2": "#F9FAFC",
        "yuzey3": "#EEF0F4",
        "metin": "#0F172A",
        "ikincil": "#586274",
        "buton_metin": "#FFFFFF",
        "marka": "#0E6B63",
        "marka_hover": "#0B5852",
        "marka_tint": "#E5F3F1",
        "marka_sinir": "#9FD1CB",
        "sinir": "#DFE3EA",
        "sinir_guclu": "#C6CDD8",
        "secili": "#EDF7F5",
        "uyari": "#A15C07",
        "uyari_tint": "#FEF4DF",
        "hata": "#B91C1C",
        "hata_tint": "#FDECEC",
        "basari": "#0E6B63",
        "basari_tint": "#E5F3F1",
        "ray": "#F0F2F5",
        "ray_hover": "#E6E9EF",
        "ray_aktif": "#FFFFFF",
        "ray_aksan": "#0E6B63",
        "ray_metin": "#1E293B",
        "ray_ikincil": "#586274",
        "gorsel_zemin": "#ECEFF3",
    },
    "koyu": {
        "zemin": "#0E1217",
        "panel": "#161B22",
        "yuzey2": "#12171D",
        "yuzey3": "#1F2630",
        "metin": "#EDF2F7",
        "ikincil": "#8D99AA",
        "buton_metin": "#052320",
        "marka": "#2BBBA9",
        "marka_hover": "#52D1C1",
        "marka_tint": "#122C2A",
        "marka_sinir": "#205953",
        "sinir": "#262E3A",
        "sinir_guclu": "#394557",
        "secili": "#132927",
        "uyari": "#EAB354",
        "uyari_tint": "#2E2311",
        "hata": "#F27474",
        "hata_tint": "#311819",
        "basari": "#2BBBA9",
        "basari_tint": "#122C2A",
        "ray": "#0B0E13",
        "ray_hover": "#171D26",
        "ray_aktif": "#161B22",
        "ray_aksan": "#2BBBA9",
        "ray_metin": "#E6EDF3",
        "ray_ikincil": "#8D99AA",
        "gorsel_zemin": "#0A0D12",
    },
}

MODES = ("sistem", "acik", "koyu")


# Code, tag under its own name, Qt translation file, QLocale counterpart.
# English first and default; flags are never used as language identity.
LANGUAGES = [
    ("en", "English", None, ("English", "UnitedStates")),
    ("tr", "Türkçe", "qtbase_tr", ("Turkish", "Turkey")),
    ("de", "Deutsch", "qtbase_de", ("German", "Germany")),
    ("es", "Español", "qtbase_es", ("Spanish", "Spain")),
    ("fr", "Français", "qtbase_fr", ("French", "France")),
    ("it", "Italiano", "qtbase_it", ("Italian", "Italy")),
    ("pt-BR", "Português (Brasil)", "qtbase_pt", ("Portuguese", "Brazil")),
    ("ru", "Русский", "qtbase_ru", ("Russian", "Russia")),
    ("pl", "Polski", "qtbase_pl", ("Polish", "Poland")),
    ("nl", "Nederlands", "qtbase_nl", ("Dutch", "Netherlands")),
    ("zh-CN", "简体中文", "qtbase_zh_CN", ("Chinese", "China")),
    ("ja", "日本語", "qtbase_ja", ("Japanese", "Japan")),
    ("ko", "한국어", "qtbase_ko", ("Korean", "SouthKorea")),
]

CODES = {code for code, _, _, _ in LANGUAGES}
DEFAULT_LANGUAGE = "en"


def resolve_language(code):
    """Known code -> itself; English when unregistered/broken."""
    return code if code in CODES else DEFAULT_LANGUAGE


def installer_language_file():
    """install-language.txt written by the installer next to the EXE (frozen only)."""
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        aday = Path(sys.executable).resolve().parent / "install-language.txt"
        if aday.is_file():
            return aday
    return None


def seed_language_from_installer(app=None):
    """Adopt the installer's language once; never override a saved user choice.

    Returns the adopted code, or None when there is nothing to adopt (a
    language is already saved, or no installer file exists).
    """
    from . import identity
    try:
        if identity.appearance_settings().contains("language"):
            return None
    except Exception:
        return None
    dosya = installer_language_file()
    if dosya is None:
        return None
    try:
        kod = resolve_language(dosya.read_text(encoding="utf-8").strip().split()[0])
    except Exception:
        return None
    try:
        identity.appearance_settings().setValue("language", kod)
    except Exception:
        pass
    set_language(kod)
    if app is not None:
        install_language(app, kod)
    return kod


def install_language(app, code):
    """Install the Qt standard translation + locale from the user choice."""
    from PySide6.QtCore import QLocale, QLibraryInfo, QTranslator
    code = resolve_language(code)
    entry = next(e for e in LANGUAGES if e[0] == code)
    _qt_file, (lang, country) = entry[2], entry[3]
    try:
        QLocale.setDefault(QLocale(getattr(QLocale, lang), getattr(QLocale, country)))
    except Exception:
        pass
    if app is not None:
        old = getattr(app, "_deepfind_translation", None)
        if old is not None:
            try:
                app.removeTranslator(old)
            except Exception:
                pass
        if _qt_file:
            translator = QTranslator(app)
            try:
                if translator.load(_qt_file, QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
                    app.installTranslator(translator)
                    app._deepfind_translation = translator
                    return
            except Exception:
                pass
        app._deepfind_translation = None


_LANG = DEFAULT_LANGUAGE
from .i18n_tables import (
    DE1 as _DE1, DE2 as _DE2, DE3 as _DE3, DE4 as _DE4, DE5 as _DE5,
    EN1 as _EN1, EN2 as _EN2, EN3 as _EN3, EN4 as _EN4, EN5 as _EN5,
    ES1 as _ES1, ES2 as _ES2, ES3 as _ES3, ES4 as _ES4, ES5 as _ES5,
    FR1 as _FR1, FR2 as _FR2, FR3 as _FR3, FR4 as _FR4, FR5 as _FR5,
    IT1 as _IT1, IT2 as _IT2, IT3 as _IT3, IT4 as _IT4, IT5 as _IT5,
    JA1 as _JA1, JA2 as _JA2, JA3 as _JA3, JA4 as _JA4, JA5 as _JA5,
    KO1 as _KO1, KO2 as _KO2, KO3 as _KO3, KO4 as _KO4, KO5 as _KO5,
    NL1 as _NL1, NL2 as _NL2, NL3 as _NL3, NL4 as _NL4, NL5 as _NL5,
    PB1 as _PB1, PB2 as _PB2, PB3 as _PB3, PB4 as _PB4, PB5 as _PB5,
    PL1 as _PL1, PL2 as _PL2, PL3 as _PL3, PL4 as _PL4, PL5 as _PL5,
    RU1 as _RU1, RU2 as _RU2, RU3 as _RU3, RU4 as _RU4, RU5 as _RU5,
    ZH1 as _ZH1, ZH2 as _ZH2, ZH3 as _ZH3, ZH4 as _ZH4, ZH5 as _ZH5,
)


def _merge(*parts):
    m = {}
    for p in parts:
        m.update(p or {})
    return m


from . import i18n_extra as _extra

TABLES = {"en": _merge(_EN1, _EN2, _EN3, _EN4, _EN5, _extra.EN), "tr": {}, "de": _merge(_DE1, _DE2, _DE3, _DE4, _DE5, _extra.DE), "es": _merge(_ES1, _ES2, _ES3, _ES4, _ES5, _extra.ES), "fr": _merge(_FR1, _FR2, _FR3, _FR4, _FR5, _extra.FR), "it": _merge(_IT1, _IT2, _IT3, _IT4, _IT5, _extra.IT), "pt-BR": _merge(_PB1, _PB2, _PB3, _PB4, _PB5, _extra.PB), "ru": _merge(_RU1, _RU2, _RU3, _RU4, _RU5, _extra.RU), "pl": _merge(_PL1, _PL2, _PL3, _PL4, _PL5, _extra.PL), "nl": _merge(_NL1, _NL2, _NL3, _NL4, _NL5, _extra.NL), "zh-CN": _merge(_ZH1, _ZH2, _ZH3, _ZH4, _ZH5, _extra.ZH), "ja": _merge(_JA1, _JA2, _JA3, _JA4, _JA5, _extra.JA), "ko": _merge(_KO1, _KO2, _KO3, _KO4, _KO5, _extra.KO)}
for _code, _table in TABLES.items():
    if _code not in ("tr", "en"):
        for _k, _en_v in TABLES["en"].items():
            _table.setdefault(_k, _en_v)


def set_language(code):
    global _LANG
    _LANG = resolve_language(code)


def language():
    return _LANG


def t(text, **kwargs):
    out = text if text else ''
    if _LANG == 'en':
        en = TABLES.get('en')
        if en and text in en:
            out = en[text]
    else:
        table = TABLES.get(_LANG)
        if table and text in table:
            out = table[text]
    if kwargs:
        try:
            out = out.format(**kwargs)
        except Exception:
            pass
    return out


def install_turkish(app):
    """Backward compatibility: old calls fall back to the English default."""
    install_language(app, DEFAULT_LANGUAGE)


def app_icon():
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap
    acik = TOKENS["acik"]
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    grad = QLinearGradient(0, 0, 64, 64)
    grad.setColorAt(0.0, QColor(acik["marka"]))
    grad.setColorAt(1.0, QColor(acik["marka_hover"]))
    painter.setBrush(grad)
    painter.drawRoundedRect(QRectF(1, 1, 62, 62), 16, 16)
    # Crisp layered archival sheet
    sheet = QColor(acik["panel"])
    sheet_soft = QColor(acik["panel"])
    sheet_soft.setAlpha(110)
    painter.setBrush(sheet_soft)
    painter.drawRoundedRect(QRectF(16, 15, 28, 36), 5, 5)
    painter.setBrush(sheet)
    painter.drawRoundedRect(QRectF(20, 12, 28, 40), 5, 5)
    pen = QPen(QColor(acik["marka"]), 3.0)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    for y, end in ((24, 41), (32, 41), (40, 34)):
        painter.drawLine(26, y, end, y)
    painter.end()
    return QIcon(pixmap)


def symbol_icon(kind, color=None):
    """The app's small, consistent line icons; no external font needed."""
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
    if color is None:
        color = pal()["ikincil"]
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(2, 2)
    pen = QPen(QColor(color), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if kind in ("left", "right"):
        x, other = (14, 9) if kind == "left" else (10, 15)
        p.drawLine(x, 6, other, 12); p.drawLine(other, 12, x, 18)
    elif kind == "search":
        p.drawEllipse(QRectF(4, 3, 13, 13)); p.drawLine(16, 15, 21, 20)
    elif kind == "ai":
        p.drawLine(12, 3, 12, 6); p.drawLine(12, 18, 12, 21)
        p.drawLine(5, 5, 7, 7); p.drawLine(17, 17, 19, 19)
        p.drawLine(3, 12, 6, 12); p.drawLine(18, 12, 21, 12)
        p.drawLine(5, 19, 7, 17); p.drawLine(17, 7, 19, 5)
        p.drawEllipse(QRectF(9, 9, 6, 6))
    elif kind == "grid":
        for x, y in ((4, 4), (13, 4), (4, 13), (13, 13)):
            p.drawRoundedRect(QRectF(x, y, 7, 7), 1.5, 1.5)
    elif kind == "rows":
        for y in (7, 12, 17):
            p.drawLine(4, y, 21, y)
    elif kind == "compact":
        for y, end in ((7, 21), (12, 18), (17, 21)):
            p.drawLine(4, y, end, y)
    elif kind == "folder":
        p.drawRoundedRect(QRectF(3, 7, 18, 13), 2, 2); p.drawLine(3, 7, 3, 4)
        p.drawLine(3, 4, 10, 4); p.drawLine(10, 4, 13, 7)
    elif kind == "lock":
        p.drawRoundedRect(QRectF(5, 10, 14, 11), 2, 2)
        p.drawArc(QRectF(8, 2, 8, 14), 0, 180 * 16); p.drawLine(12, 14, 12, 17)
    elif kind == "history":
        p.drawArc(QRectF(3, 3, 18, 18), 30 * 16, 300 * 16)
        p.drawLine(12, 6, 12, 12); p.drawLine(12, 12, 16, 14)
    elif kind == "scan":
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 2, 2)
        p.drawLine(2, 12, 22, 12); p.drawLine(8, 8, 16, 8)
    elif kind == "settings":
        for y, knob in ((5, 9), (12, 16), (19, 7)):
            p.drawLine(3, y, 21, y)
            p.setBrush(QColor(color)); p.drawEllipse(QRectF(knob - 2, y - 2, 4, 4)); p.setBrush(Qt.NoBrush)
    elif kind == "backup":
        p.drawRoundedRect(QRectF(3, 12, 18, 9), 2, 2)
        p.drawLine(12, 3, 12, 15); p.drawLine(8, 7, 12, 3); p.drawLine(12, 3, 16, 7)
    elif kind == "info":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        p.drawPoint(12, 7); p.drawLine(12, 11, 12, 17)
    elif kind == "exit":
        p.drawLine(10, 3, 4, 3); p.drawLine(4, 3, 4, 21); p.drawLine(4, 21, 10, 21)
        p.drawLine(10, 12, 21, 12); p.drawLine(17, 8, 21, 12); p.drawLine(21, 12, 17, 16)
    elif kind == "check":
        p.drawLine(4, 12, 10, 18); p.drawLine(10, 18, 20, 6)
    else:
        p.drawRoundedRect(QRectF(6, 3, 13, 18), 2, 2)
        for y in (9, 13, 17): p.drawLine(9, y, 16, y)
    p.end()
    return QIcon(pixmap)


def resolve(mode: str, system_dark: bool = False) -> str:
    if mode == "koyu" or (mode == "sistem" and system_dark):
        return "koyu"
    return "acik"


def pal(**over) -> dict:
    """The active theme's tokens. Use this instead of hardcoded colors in code."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    name = "acik"
    if app is not None:
        name = app.property("deepfind_theme") or "acik"
    values = dict(TOKENS.get(name, TOKENS["acik"]))
    values.update(over)
    return values


def stylesheet(p: dict) -> str:
    from pathlib import Path
    assets = (Path(__file__).parent / "assets").as_posix()
    check = "check-dark.svg" if p.get("zemin") == TOKENS["koyu"]["zemin"] else "check-light.svg"
    return f"""
QWidget {{ color: {p['metin']}; font-family: 'Segoe UI'; font-size: 13.5px; }}
QMainWindow, QDialog, QWizard, QWidget#kok, QWidget#sayfa {{ background: {p['zemin']}; }}

/* -- yüzeyler: tek katman, net sınır hiyerarşisi -- */
QFrame#card, QWidget#pageCard, QWidget#preview, QWizardPage#setupPage, QFrame#panel {{
 background: {p['panel']}; border: 1px solid {p['sinir']}; border-radius: 12px; }}
QFrame#subCard {{
 background: {p['yuzey2']}; border: 1px solid {p['sinir']}; border-radius: 10px; }}
QFrame#railStatusCard {{
 background: {p['panel']}; border: 1px solid {p['sinir']}; border-radius: 10px; }}
QFrame#filterBar {{
 background: {p['panel']}; border: 1px solid {p['sinir']}; border-radius: 11px; }}
QFrame#sideRail, QWidget#sideRail {{ background: {p['yuzey2']}; border: none;
 border-right: 1px solid {p['sinir']}; border-radius: 0px; }}
QFrame#rail {{ background: {p['ray']}; border: none;
 border-right: 1px solid {p['sinir']}; border-radius: 0px; }}
QFrame#rail QLabel {{ background: transparent; }}
QWidget#scanBody {{ background: {p['zemin']}; border: none; }}
QWidget#headBar {{ background: {p['panel']}; border-bottom: 1px solid {p['sinir']}; }}
QFrame#ayrac {{ background: {p['sinir']}; border: none; min-height: 1px; max-height: 1px; }}
QFrame#ayracD {{ background: {p['sinir']}; border: none; min-width: 1px; max-width: 1px; }}
QFrame#bolme {{ background: {p['sinir']}; border: none; min-height: 1px; max-height: 1px; }}
QWidget#statStrip {{ background: {p['panel']}; border: 1px solid {p['sinir']}; border-radius: 12px; }}
QFrame#previewToolbar {{ background: {p['yuzey2']}; border: 1px solid {p['sinir']}; border-radius: 10px; }}
QFrame#segmented {{ background: {p['yuzey3']}; border: 1px solid {p['sinir']}; border-radius: 9px; }}
QStackedWidget {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollArea#paperCanvas {{ background: {p['gorsel_zemin']}; border: 1px solid {p['sinir']}; border-radius: 10px; }}
QLabel#thumbBox {{ background: {p['gorsel_zemin']}; border: 1px solid {p['sinir']}; border-radius: 10px; }}
QListWidget#pageRail {{ background: {p['yuzey2']}; border: 1px solid {p['sinir']};
 border-radius: 10px; padding: 6px; outline: none; }}
QListWidget#pageRail::item {{ border-radius: 7px; padding: 4px; color: {p['ikincil']};
 text-align: center; border: 1px solid transparent; }}
QListWidget#pageRail::item:hover {{ background: {p['secili']}; color: {p['metin']}; }}
QListWidget#pageRail::item:selected {{ background: {p['secili']}; color: {p['metin']};
 border: 1px solid {p['marka']}; font-weight: 600; }}

/* -- filter chips (safe Qt radius so pill never flattens to 0px) -- */
QFrame#cip {{ background: {p['marka_tint']}; border: 1px solid {p['marka_sinir']};
 border-radius: 11px; }}
QLabel[cipMetin="true"] {{ color: {p['marka']}; font-size: 12px; font-weight: 600;
 background: transparent; }}
QPushButton#cipKaldir {{ background: transparent; border: none; color: {p['marka']};
 font-size: 13px; font-weight: 700; padding: 0px; border-radius: 8px; }}
QPushButton#cipKaldir:hover {{ background: {p['marka_sinir']}; color: {p['metin']}; }}
QListView#gridList {{ border: none; padding: 0; background: transparent; outline: none; }}
QWidget#ayarGovde {{ background: {p['zemin']}; }}

/* -- tipografi -- */
QLabel[eyebrow="true"] {{ color: {p['ikincil']}; font-size: 11px; font-weight: 700;
 letter-spacing: 0.4px; }}
QLabel[sectionTitle="true"] {{ color: {p['ikincil']}; font-size: 11.5px; font-weight: 700;
 letter-spacing: 0.5px; padding-top: 14px; padding-bottom: 4px; }}
QLabel[subheading="true"] {{ font-size: 15px; font-weight: 600; color: {p['metin']}; }}
QLabel[hero="true"] {{ font-size: 27px; font-weight: 700; color: {p['metin']}; }}
QLabel[baslik="true"][hero="true"] {{ font-size: 29px; font-weight: 700; }}
QLabel[baslik="true"] {{ font-size: 20px; font-weight: 700; color: {p['metin']}; }}
QLabel[ikincil="true"] {{ color: {p['ikincil']}; }}
QLabel[uyari="true"] {{ color: {p['uyari']}; background: {p['uyari_tint']};
 border: 1px solid {p['uyari']}; border-radius: 8px; padding: 7px 11px; font-size: 12px; }}
QLabel[hata="true"] {{ color: {p['hata']}; }}
QLabel#sorguUyari {{ color: {p['hata']}; background: {p['hata_tint']};
 border: 1px solid {p['hata']}; border-radius: 8px; padding: 8px 12px;
 font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 12px; }}
QLabel[basari="true"] {{ color: {p['basari']}; font-weight: 600; }}
QLabel#step {{ color: {p['ray_ikincil']}; padding: 9px 12px; border-radius: 8px;
 border-left: 3px solid transparent; }}
QLabel#step[active="true"] {{ color: {p['metin']}; background: {p['ray_aktif']};
 font-weight: 600; border-left: 3px solid {p['ray_aksan']}; }}
QLabel#step[done="true"] {{ color: {p['marka']}; font-weight: 600; }}
QLabel#numb {{ background: {p['marka']}; color: {p['buton_metin']};
 border-radius: 9px; font-weight: 700; font-size: 12px; padding: 2px 7px; }}

/* -- rozetler (safe explicit radius for Qt QSS) -- */
QLabel[pill="true"] {{ color: {p['marka']}; background: {p['marka_tint']};
 border: 1px solid {p['marka_sinir']}; padding: 3px 11px; border-radius: 11px;
 font-size: 12px; font-weight: 600; }}
QLabel[sayac="true"] {{ color: {p['ikincil']}; background: {p['yuzey3']};
 border: 1px solid {p['sinir']}; padding: 2px 9px; border-radius: 10px;
 min-width: 24px; min-height: 20px; font-size: 12px; font-weight: 600; }}

/* -- girdiler -- */
QListWidget, QListView, QTreeView, QTableWidget, QTextBrowser, QLineEdit, QComboBox,
QSpinBox, QTimeEdit, QPlainTextEdit {{ background: {p['panel']}; color: {p['metin']};
 border: 1px solid {p['sinir']}; border-radius: 8px; padding: 7px 11px;
 selection-background-color: {p['secili']}; selection-color: {p['metin']}; outline: none; }}
QLineEdit:hover, QComboBox:hover, QTimeEdit:hover, QSpinBox:hover {{
 border-color: {p['sinir_guclu']}; }}
QLineEdit:focus, QComboBox:focus, QTimeEdit:focus, QSpinBox:focus, QPlainTextEdit:focus,
QTextBrowser:focus {{ border: 1.5px solid {p['marka']}; }}
QLineEdit:disabled, QComboBox:disabled, QTimeEdit:disabled, QSpinBox:disabled,
QPlainTextEdit:disabled {{ color: {p['ikincil']}; background: {p['yuzey2']};
 border-color: {p['sinir']}; }}
QLineEdit#search {{ min-height: 36px; padding: 9px 15px; font-size: 15px;
 border-radius: 11px; border: 1.5px solid {p['sinir']}; }}
QLineEdit#search:hover {{ border-color: {p['sinir_guclu']}; }}
QLineEdit#search:focus {{ border: 1.5px solid {p['marka']}; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url("{assets}/chevron-down.svg"); width: 11px; height: 7px; }}
QTimeEdit, QSpinBox {{ padding-right: 26px; }}
QTimeEdit::up-button, QSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; border: none; width: 22px; }}
QTimeEdit::down-button, QSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; border: none; width: 22px; }}
QTimeEdit::up-arrow, QSpinBox::up-arrow {{ image: url("{assets}/chevron-up.svg"); width: 10px; height: 6px; }}
QTimeEdit::down-arrow, QSpinBox::down-arrow {{ image: url("{assets}/chevron-down.svg"); width: 10px; height: 6px; }}
QComboBox QAbstractItemView {{ background: {p['panel']}; color: {p['metin']};
 border: 1px solid {p['sinir_guclu']}; border-radius: 8px; padding: 4px;
 selection-background-color: {p['secili']}; selection-color: {p['metin']}; outline: none; }}

/* -- butonlar: tutarlı hiyerarşi -- */
QPushButton {{ background: {p['panel']}; color: {p['metin']};
 border: 1px solid {p['sinir']}; border-radius: 8px; padding: 7px 14px;
 font-weight: 600; outline: none; }}
QPushButton:hover {{ background: {p['yuzey2']}; border-color: {p['sinir_guclu']}; }}
QPushButton:pressed {{ background: {p['yuzey3']}; }}
QPushButton:checked {{ background: {p['marka_tint']}; color: {p['marka']};
 border-color: {p['marka_sinir']}; }}
QPushButton:checked:hover {{ background: {p['secili']}; border-color: {p['marka']}; }}
QPushButton:focus {{ border-color: {p['marka']}; }}
QPushButton:default, QPushButton[birincil="true"] {{ background: {p['marka']};
 color: {p['buton_metin']}; border: 1px solid transparent; }}
QPushButton:default:hover, QPushButton[birincil="true"]:hover {{ background: {p['marka_hover']};
 border-color: transparent; }}
QPushButton[ghost="true"] {{ background: transparent; border: 1px solid transparent;
 color: {p['marka']}; font-weight: 600; }}
QPushButton[ghost="true"]:hover {{ background: {p['marka_tint']}; border-color: transparent; }}
QPushButton[ghost="true"]:disabled {{ background: transparent; border-color: transparent;
 color: {p['ikincil']}; }}
QPushButton[tehlike="true"] {{ background: transparent; color: {p['hata']};
 border: 1px solid {p['sinir']}; }}
QPushButton[tehlike="true"]:hover {{ border-color: {p['hata']}; background: {p['hata_tint']}; }}
QPushButton[tehlike="true"]:disabled {{ background: transparent; color: {p['ikincil']};
 border-color: {p['sinir']}; }}
QPushButton[kucuk="true"] {{ padding: 5px 11px; font-size: 12px; border-radius: 7px; }}
QPushButton[dar="true"] {{ padding: 5px 8px; }}
QPushButton[segment="true"] {{ background: transparent; border: 1px solid transparent;
 border-radius: 7px; padding: 4px 7px; }}
QPushButton[segment="true"]:hover {{ background: {p['yuzey2']}; }}
QPushButton[segment="true"]:checked {{ background: {p['panel']};
 border: 1px solid {p['sinir']}; color: {p['marka']}; }}
QPushButton[typeChip="true"] {{ background: {p['panel']}; color: {p['ikincil']};
 border: 1px solid {p['sinir']}; border-radius: 7px; padding: 4px 10px;
 font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11.5px; font-weight: 600; }}
QPushButton[typeChip="true"]:hover {{ border-color: {p['sinir_guclu']}; color: {p['metin']};
 background: {p['yuzey2']}; }}
QPushButton[typeChip="true"]:checked {{ background: {p['marka_tint']}; color: {p['marka']};
 border: 1px solid {p['marka_sinir']}; }}
QPushButton[typeChip="true"]:checked:hover {{ background: {p['secili']}; border-color: {p['marka']}; }}
QPushButton:disabled {{ color: {p['ikincil']}; background: {p['yuzey2']}; border-color: {p['sinir']}; }}
QPushButton[birincil="true"]:disabled {{ background: {p['yuzey3']}; color: {p['ikincil']};
 border-color: {p['sinir']}; }}

/* -- listeler -- */
QListView::item {{ padding: 10px; border-radius: 8px; }}
QListView::item:hover {{ background: {p['yuzey2']}; }}
QListView::item:selected {{ background: {p['secili']}; color: {p['metin']}; }}
QListView#cardList {{ border: none; padding: 2px 0; background: transparent; outline: none; }}
QTreeView {{ background: {p['panel']}; alternate-background-color: {p['yuzey2']}; outline: none; }}
QTreeView::item {{ min-height: 28px; padding: 2px 4px; border-radius: 5px; }}
QTreeView::item:hover {{ background: {p['yuzey2']}; }}
QTreeView::item:selected {{ background: {p['secili']}; color: {p['metin']}; }}
QHeaderView::section {{ background: {p['yuzey2']}; color: {p['ikincil']}; padding: 9px 10px;
 border: none; border-bottom: 1px solid {p['sinir']}; font-weight: 600; font-size: 12px; }}

/* -- sol gezinme rayı -- */
QListWidget#navigation {{ background: transparent; color: {p['ray_metin']};
 border: none; padding: 0; outline: none; }}
QListWidget#navigation::item {{ padding: 9px 12px; margin: 2px 0; border-radius: 9px; }}
QListWidget#navigation::item:hover {{ background: {p['ray_hover']}; }}
QListWidget#navigation::item:selected {{ background: {p['ray_aktif']}; font-weight: 600;
 color: {p['metin']}; }}
QFrame#rail QPushButton {{ background: transparent; color: {p['ray_ikincil']};
 border: 1px solid transparent; border-radius: 8px; padding: 8px 10px;
 text-align: left; font-weight: 600; }}
QFrame#rail QPushButton:hover {{ background: {p['ray_hover']}; color: {p['ray_metin']};
 border-color: {p['sinir']}; }}
QFrame#railStatusCard QPushButton {{ background: {p['marka_tint']}; color: {p['marka']};
 border: 1px solid {p['marka_sinir']}; border-radius: 8px; padding: 6px 10px;
 text-align: center; font-weight: 600; }}
QFrame#railStatusCard QPushButton:hover {{ background: {p['secili']}; border-color: {p['marka']};
 color: {p['marka']}; }}
QFrame#railStatusCard QPushButton:disabled {{ background: {p['yuzey2']}; color: {p['ikincil']};
 border-color: {p['sinir']}; }}
QFrame#rail QComboBox {{ background: {p['yuzey2']}; color: {p['metin']};
 border: 1px solid {p['sinir']}; border-radius: 7px; font-size: 12px;
 padding: 5px 24px 5px 9px; }}
QFrame#rail QComboBox:hover {{ border-color: {p['sinir_guclu']}; }}
QListWidget#settingsNav {{ background: transparent; border: none; outline: none; padding: 0; }}
QListWidget#settingsNav::item {{ padding: 9px 12px; margin: 2px 0; border-radius: 8px;
 color: {p['ikincil']}; font-weight: 500; }}
QListWidget#settingsNav::item:hover {{ background: {p['yuzey3']}; color: {p['metin']}; }}
QListWidget#settingsNav::item:selected {{ background: {p['marka_tint']}; color: {p['marka']};
 font-weight: 600; }}

/* -- seçim kutuları ve radyo -- */
QCheckBox {{ spacing: 9px; padding: 4px 0; outline: none; }}
QCheckBox:disabled {{ color: {p['ikincil']}; }}
QCheckBox:focus::indicator, QRadioButton:focus::indicator {{ border-color: {p['marka']}; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border: 1.5px solid {p['sinir_guclu']};
 border-radius: 5px; background: {p['panel']}; }}
QCheckBox::indicator:hover {{ border-color: {p['marka']}; }}
QCheckBox::indicator:disabled {{ background: {p['yuzey2']}; border-color: {p['sinir']}; }}
QCheckBox::indicator:checked {{ background: {p['marka']}; border-color: {p['marka']};
 image: url("{assets}/{check}"); }}
QRadioButton {{ spacing: 10px; padding: 4px 0; font-weight: 600; outline: none; }}
QRadioButton:disabled {{ color: {p['ikincil']}; }}
QRadioButton::indicator {{ width: 17px; height: 17px; border-radius: 9px;
 border: 1.5px solid {p['sinir_guclu']}; background: {p['panel']}; }}
QRadioButton::indicator:hover {{ border-color: {p['marka']}; }}
QRadioButton::indicator:checked {{ border: 5px solid {p['marka']}; background: {p['panel']}; }}

/* -- ilerleme, durum çubuğu, menüler, kaydırma -- */
QProgressBar {{ border: none; background: {p['yuzey3']}; border-radius: 4px;
 min-height: 6px; max-height: 6px; color: {p['metin']}; font-size: 12px; font-weight: 600; }}
QProgressBar::chunk {{ background: {p['marka']}; border-radius: 4px; }}
QProgressBar[labeledBar="true"] {{ border: none; background: {p['yuzey3']};
 color: {p['metin']}; font-size: 12px; font-weight: 600; text-align: center; }}
QProgressBar[labeledBar="true"]::chunk {{ background: {p['marka_tint']};
 border: 1px solid {p['marka_sinir']}; }}
QStatusBar {{ background: {p['panel']}; color: {p['ikincil']};
 border-top: 1px solid {p['sinir']}; font-size: 12px; padding: 2px 8px; }}
QStatusBar::item {{ border: none; }}
QMenuBar, QMenu {{ background: {p['panel']}; color: {p['metin']};
 border: 1px solid {p['sinir']}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p['secili']}; color: {p['metin']}; }}
QSplitter::handle {{ background: {p['sinir']}; width: 1px; height: 1px; }}
QSplitter::handle:hover {{ background: {p['marka']}; }}
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 3px 1px; }}
QScrollBar::handle:vertical {{ background: {p['sinir_guclu']}; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {p['ikincil']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 1px 3px; }}
QScrollBar::handle:horizontal {{ background: {p['sinir_guclu']}; border-radius: 4px; min-width: 28px; }}
QScrollBar::handle:horizontal:hover {{ background: {p['ikincil']}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
QToolTip {{ background: {p['panel']}; color: {p['metin']};
 border: 1px solid {p['sinir_guclu']}; border-radius: 6px; padding: 5px 8px; font-size: 12px; }}
QPlainTextEdit#log {{ font-family: 'Cascadia Mono', 'Consolas'; font-size: 12px;
 background: {p['yuzey2']}; }}
"""


def restore_saved_language(app=None):
    """Apply the language saved in QSettings (startup only).

    Kept separate from `apply`: re-applying the theme must never reload the
    language from settings, otherwise a language chosen at runtime (or an
    installer-seeded one) is silently reverted.
    """
    from . import identity
    try:
        kayitli = identity.appearance_settings().value("language")
    except Exception:
        kayitli = None
    kod = resolve_language(kayitli or DEFAULT_LANGUAGE)
    set_language(kod)
    if app is not None:
        install_language(app, kod)
    return kod


def apply(app, mode: str) -> str:
    """Apply the theme, return the resolved name (system->light/dark)."""
    from PySide6.QtGui import QStyleHints
    from . import identity
    install_language(app, language())
    identity.appearance_settings().setValue("theme", mode)
    app.setProperty("deepfind_theme_mode", mode)
    if not getattr(app, "_deepfind_scheme_connected", False):
        app.styleHints().colorSchemeChanged.connect(
            lambda _: apply(app, "sistem") if app.property("deepfind_theme_mode") == "sistem" else None)
        app._deepfind_scheme_connected = True
    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")
    dark = False
    try:
        hints: QStyleHints = app.styleHints()
        dark = hints.colorScheme() == hints.colorScheme().Dark
    except Exception:
        pass
    name = resolve(mode, dark)
    app.setProperty("deepfind_theme", name)
    style = stylesheet(TOKENS[name])
    if app.styleSheet() != style:
        app.setStyleSheet(style)
    return name


def scan_icons(paused=False):
    """Pre-rendered tray frames; the document itself stays stationary."""
    from PySide6.QtCore import Qt, QRectF
    from PySide6.QtGui import QPixmap, QPainter, QPen, QColor, QIcon
    accent = TOKENS["koyu"]["marka"]
    result = []
    for frame in range(1 if paused else 8):
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.drawPixmap(10, 10, app_icon().pixmap(44, 44))
        painter.setPen(QPen(QColor(accent), 5))
        if paused:
            painter.drawLine(24, 54, 24, 63)
            painter.drawLine(36, 54, 36, 63)
        else:
            painter.drawArc(QRectF(3, 3, 58, 58), frame * 45 * 16, 110 * 16)
        painter.end()
        result.append(QIcon(pixmap))
    return result
