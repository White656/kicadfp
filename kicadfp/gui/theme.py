"""Оформление единого окна kicadfp: тёмная (по умолчанию, в духе KiCad 8) и светлая темы.

* :data:`THEMES` — имена тем (``"dark"``, ``"light"``); :func:`theme_colors` — цвета темы
  (:class:`ThemeColors`: фон окна, панелей, полей, рамки, текст, приглушённый текст,
  акцент …);
* :func:`make_palette` — палитра ``QPalette`` темы (стиль Fusion);
* :func:`build_stylesheet` — таблица стилей (QSS): панель режимов, вкладки документов,
  док-панели, панели инструментов, меню, таблицы и деревья, полосы прокрутки, стартовая
  страница; виджеты единого окна узнаются по ``objectName``
  (``ModeBar``, ``ModeButton``, ``DocTabs``, ``StartPage``, ``StartCard`` …);
* :func:`make_icon` / :func:`draw_icon` — значки режимов и команд единого окна
  (рисуются программно в цветах темы, :data:`ICON_KINDS`);
* :func:`apply_theme` — применить палитру и стили к виджету (окну) и/или приложению;
* :func:`initial_theme` — какую тему взять при запуске: явный параметр, переменная
  окружения ``KICADFP_THEME`` (``light``/``dark``/``auto`` — как у
  :func:`kicadfp.gui.app.resolve_theme`), сохранённый выбор, иначе тёмная.

Палитра :func:`kicadfp.gui.app.make_palette` (окна, запущенные отдельно) не меняется:
единое окно ставит свою палитру и стили поверх неё.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QStyleFactory, QWidget

__all__ = ["THEMES", "THEME_TITLES", "DEFAULT_THEME", "ThemeColors", "theme_colors",
           "make_palette", "build_stylesheet", "apply_theme", "initial_theme",
           "normalize_theme", "ICON_KINDS", "draw_icon", "make_icon"]

#: Имена тем.
THEMES: tuple[str, ...] = ("dark", "light")
#: Названия тем для меню.
THEME_TITLES: dict[str, str] = {"dark": "Тёмная", "light": "Светлая"}
#: Тема по умолчанию.
DEFAULT_THEME = "dark"

_THEME_ENV = "KICADFP_THEME"


@dataclass(frozen=True)
class ThemeColors:
    """Цвета темы (строки ``#rrggbb``)."""

    name: str
    window: str          # фон окна
    panel: str           # фон панелей (доки, панели инструментов, вкладки)
    base: str            # фон полей ввода, таблиц, деревьев
    alt: str             # чередующиеся строки
    sidebar: str         # панель режимов слева
    border: str          # рамки и разделители
    text: str            # основной текст
    muted: str           # приглушённый текст (подписи, пути)
    disabled: str        # недоступный текст
    accent: str          # акцент (выбранный режим, активная вкладка, выделение)
    accent_text: str     # текст на акценте
    hover: str           # подсветка под курсором
    card: str            # карточки стартовой страницы
    card_hover: str
    scroll: str          # ползунок полосы прокрутки
    scroll_hover: str
    tooltip: str


_COLORS: dict[str, ThemeColors] = {
    "dark": ThemeColors(
        name="dark", window="#26282c", panel="#2d3035", base="#1e2023", alt="#24272b",
        sidebar="#1b1d20", border="#3a3e44", text="#dde1e6", muted="#949ba5",
        disabled="#6b7079", accent="#3d8be0", accent_text="#ffffff", hover="#363a40",
        card="#2f3338", card_hover="#383d44", scroll="#4a4f57", scroll_hover="#5d636c",
        tooltip="#3a3e44"),
    "light": ThemeColors(
        name="light", window="#f2f3f5", panel="#fafafb", base="#ffffff", alt="#f5f6f8",
        sidebar="#e6e8ec", border="#d2d6dc", text="#1f2328", muted="#5f6873",
        disabled="#a3a9b1", accent="#2f6fd0", accent_text="#ffffff", hover="#e3e7ed",
        card="#ffffff", card_hover="#eef3fb", scroll="#c3c8cf", scroll_hover="#a9afb8",
        tooltip="#ffffff"),
}


def normalize_theme(theme: str | None) -> str | None:
    """``"dark"``/``"light"`` из строки (регистр и пробелы не важны); ``None`` — не тема."""
    value = (theme or "").strip().lower()
    return value if value in THEMES else None


def theme_colors(theme: str = DEFAULT_THEME) -> ThemeColors:
    """Цвета темы ``theme`` (``ValueError`` — неизвестная тема)."""
    name = normalize_theme(theme)
    if name is None:
        raise ValueError(f"неизвестная тема {theme!r} (dark или light)")
    return _COLORS[name]


def initial_theme(explicit: str | None = None, saved: str | None = None) -> str:
    """Тема при запуске: ``explicit`` (``dark``/``light``/``auto``), иначе переменная
    окружения ``KICADFP_THEME``, иначе ``saved`` (выбор, сохранённый в настройках), иначе
    :data:`DEFAULT_THEME`. ``auto`` — по цветовой схеме системы."""
    for value in (explicit, os.environ.get(_THEME_ENV), saved):
        v = (value or "").strip().lower()
        if v in THEMES:
            return v
        if v == "auto":
            from .app import resolve_theme
            return resolve_theme("auto")
    return DEFAULT_THEME


def make_palette(theme: str = DEFAULT_THEME) -> QPalette:
    """Палитра темы (основа — стандартная палитра Fusion)."""
    c = theme_colors(theme)
    style = QStyleFactory.create("Fusion")
    pal = QPalette(style.standardPalette()) if style is not None else QPalette()
    R = QPalette.ColorRole
    dark = c.name == "dark"
    roles = {
        R.Window: c.window, R.WindowText: c.text, R.Base: c.base, R.AlternateBase: c.alt,
        R.ToolTipBase: c.tooltip, R.ToolTipText: c.text, R.Text: c.text,
        R.Button: c.panel if dark else "#f4f5f7", R.ButtonText: c.text,
        R.BrightText: "#ff6b6b", R.Link: "#6aa9ff" if dark else "#1f5fbf",
        R.Highlight: c.accent, R.HighlightedText: c.accent_text,
        R.PlaceholderText: c.muted,
        R.Light: "#4a4f56" if dark else "#ffffff", R.Midlight: "#3f444a" if dark else "#e9ebee",
        R.Mid: "#30343a" if dark else "#c5cad1", R.Dark: "#17191b" if dark else "#a9afb7",
        R.Shadow: "#000000" if dark else "#7d838c",
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (R.Text, R.ButtonText, R.WindowText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(c.disabled))
    pal.setColor(QPalette.ColorGroup.Disabled, R.Highlight,
                 QColor("#44484f" if dark else "#c9ced6"))
    return pal


def build_stylesheet(theme: str = DEFAULT_THEME) -> str:
    """Таблица стилей (QSS) темы для единого окна и встроенных редакторов."""
    c = theme_colors(theme)
    return f"""
/* --- основа ------------------------------------------------------------------------- */
QMainWindow, QDialog {{ background: {c.window}; }}
QMainWindow::separator {{ background: {c.border}; width: 1px; height: 1px; }}
QMainWindow::separator:hover {{ background: {c.accent}; }}
QToolTip {{ background: {c.tooltip}; color: {c.text}; border: 1px solid {c.border};
            padding: 4px 6px; }}
QSplitter::handle {{ background: {c.border}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}

/* --- меню --------------------------------------------------------------------------- */
QMenuBar {{ background: {c.sidebar}; color: {c.text}; border-bottom: 1px solid {c.border};
            padding: 1px 4px; }}
QMenuBar::item {{ background: transparent; padding: 4px 10px; border-radius: 4px; }}
QMenuBar::item:selected {{ background: {c.hover}; }}
QMenuBar::item:pressed {{ background: {c.accent}; color: {c.accent_text}; }}
QMenu {{ background: {c.panel}; color: {c.text}; border: 1px solid {c.border};
         padding: 4px; }}
QMenu::item {{ padding: 5px 28px 5px 24px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c.accent}; color: {c.accent_text}; }}
QMenu::item:disabled {{ color: {c.disabled}; }}
QMenu::separator {{ height: 1px; background: {c.border}; margin: 4px 6px; }}

/* --- панель режимов ------------------------------------------------------------------ */
#ModeBar {{ background: {c.sidebar}; border-right: 1px solid {c.border}; }}
#ModeBar QToolButton#ModeButton {{
    background: transparent; color: {c.muted}; border: none; border-radius: 8px;
    border-left: 3px solid transparent; padding: 8px 2px 6px 2px; margin: 2px 6px;
    font-size: 11px; }}
#ModeBar QToolButton#ModeButton:hover {{ background: {c.hover}; color: {c.text}; }}
#ModeBar QToolButton#ModeButton:checked {{
    background: {c.hover}; color: {c.text}; border-left: 3px solid {c.accent}; }}
#ModeBar QLabel#ModeBarLogo {{ padding: 10px 0 6px 0; }}

/* --- вкладки документов -------------------------------------------------------------- */
QTabWidget#DocTabs::pane {{ border: none; border-top: 1px solid {c.border}; top: -1px; }}
QTabWidget#DocTabs > QTabBar {{ background: {c.sidebar}; }}
QTabWidget#DocTabs > QTabBar::tab {{
    background: transparent; color: {c.muted}; padding: 6px 10px 6px 14px;
    border: 1px solid transparent; border-bottom: none; min-width: 90px; margin-top: 3px;
    border-top-left-radius: 6px; border-top-right-radius: 6px; }}
QTabWidget#DocTabs > QTabBar::tab:hover {{ background: {c.hover}; color: {c.text}; }}
QToolButton#TabClose {{ background: transparent; border: none; border-radius: 4px;
                        padding: 2px; margin: 0 2px; }}
QToolButton#TabClose:hover {{ background: {c.border}; }}
QTabWidget#DocTabs > QTabBar::tab:selected {{
    background: {c.window}; color: {c.text}; border-color: {c.border};
    border-top: 2px solid {c.accent}; }}

/* --- доки ----------------------------------------------------------------------------- */
QDockWidget {{ color: {c.text}; titlebar-close-icon: none; titlebar-normal-icon: none; }}
QDockWidget::title {{ background: {c.panel}; color: {c.muted}; padding: 5px 8px;
                      border-bottom: 1px solid {c.border}; text-align: left; }}
QDockWidget > QWidget {{ background: {c.window}; }}
QTabWidget::pane {{ border: 1px solid {c.border}; }}
QTabBar::tab {{ background: {c.panel}; color: {c.muted}; padding: 5px 12px;
                border: 1px solid {c.border}; border-bottom: none; }}
QTabBar::tab:selected {{ background: {c.window}; color: {c.text};
                         border-top: 2px solid {c.accent}; }}
QTabBar::tab:hover {{ color: {c.text}; }}

/* --- панели инструментов и строка состояния ----------------------------------------- */
QToolBar {{ background: {c.panel}; border: none; border-bottom: 1px solid {c.border};
            spacing: 3px; padding: 3px 4px; }}
QToolBar::separator {{ background: {c.border}; width: 1px; margin: 4px 6px; }}
QToolBar QToolButton {{ color: {c.text}; background: transparent; border: 1px solid transparent;
                        border-radius: 5px; padding: 3px 7px; }}
QToolBar QToolButton:hover {{ background: {c.hover}; border-color: {c.border}; }}
QToolBar QToolButton:pressed {{ background: {c.border}; }}
QToolBar QToolButton:checked {{ background: {c.accent}; color: {c.accent_text};
                                border-color: {c.accent}; }}
QToolBar QToolButton:disabled {{ color: {c.disabled}; }}
QStatusBar {{ background: {c.sidebar}; color: {c.muted}; border-top: 1px solid {c.border}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {c.muted}; padding: 0 6px; }}

/* --- таблицы, деревья, списки ------------------------------------------------------- */
QAbstractItemView {{ background: {c.base}; alternate-background-color: {c.alt};
                     color: {c.text}; border: none; selection-background-color: {c.accent};
                     selection-color: {c.accent_text}; outline: 0; }}
QTableView {{ gridline-color: {c.border}; }}
QTreeView::item, QListView::item {{ padding: 3px 2px; }}
QTreeView::item:hover, QListView::item:hover {{ background: {c.hover}; }}
QTreeView::item:selected, QListView::item:selected {{ background: {c.accent};
                                                     color: {c.accent_text}; }}
QHeaderView::section {{ background: {c.panel}; color: {c.muted}; padding: 4px 6px;
                        border: none; border-right: 1px solid {c.border};
                        border-bottom: 1px solid {c.border}; }}
QTableCornerButton::section {{ background: {c.panel}; border: none; }}

/* --- полосы прокрутки --------------------------------------------------------------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c.scroll}; min-height: 28px; border-radius: 4px;
                               margin: 1px 2px; }}
QScrollBar::handle:horizontal {{ background: {c.scroll}; min-width: 28px; border-radius: 4px;
                                 margin: 2px 1px; }}
QScrollBar::handle:hover {{ background: {c.scroll_hover}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* --- кнопки -------------------------------------------------------------------------- */
QPushButton {{ background: {c.panel}; color: {c.text}; border: 1px solid {c.border};
               border-radius: 5px; padding: 5px 14px; }}
QPushButton:hover {{ background: {c.hover}; }}
QPushButton:pressed {{ background: {c.border}; }}
QPushButton:default {{ border-color: {c.accent}; }}
QPushButton:disabled {{ color: {c.disabled}; }}
QPushButton#AccentButton {{ background: {c.accent}; color: {c.accent_text};
                            border-color: {c.accent}; }}

/* --- стартовая страница и пустые страницы ------------------------------------------- */
#StartPage, #EmptyPage, #LibraryPage {{ background: {c.window}; }}
#StartPage QLabel#StartTitle {{ color: {c.text}; font-size: 30px; font-weight: 600; }}
#StartPage QLabel#StartSubtitle {{ color: {c.muted}; font-size: 13px; }}
QLabel#SectionTitle {{ color: {c.muted}; font-size: 11px; font-weight: 600;
                       letter-spacing: 1px; padding: 6px 2px 2px 2px; }}
QToolButton#StartCard {{ background: {c.card}; color: {c.text}; border: 1px solid {c.border};
                         border-radius: 10px; padding: 10px 14px; text-align: left;
                         font-size: 13px; }}
QToolButton#StartCard:hover {{ background: {c.card_hover}; border-color: {c.accent}; }}
QToolButton#StartCard:pressed {{ background: {c.hover}; }}
QToolButton#StartCard::menu-indicator {{ image: none; width: 0; }}
QListWidget#RecentList {{ background: {c.card}; border: 1px solid {c.border};
                          border-radius: 10px; padding: 4px; }}
QListWidget#RecentList::item {{ padding: 6px 8px; border-radius: 6px; color: {c.text}; }}
QListWidget#RecentList::item:hover {{ background: {c.card_hover}; }}
QListWidget#RecentList::item:selected {{ background: {c.accent}; color: {c.accent_text}; }}
QLabel#RecentEmpty {{ color: {c.muted}; padding: 16px; }}
QFrame#HotkeysBox {{ background: {c.card}; border: 1px solid {c.border}; border-radius: 10px; }}
QLabel#KeyCap {{ background: {c.panel}; color: {c.text}; border: 1px solid {c.border};
                 border-bottom: 2px solid {c.border}; border-radius: 4px; padding: 1px 6px;
                 font-family: Menlo, Consolas, monospace; font-size: 11px; }}
QLabel#KeyHint {{ color: {c.muted}; }}
QLabel#EmptyTitle {{ color: {c.text}; font-size: 18px; font-weight: 600; }}
QLabel#EmptyText {{ color: {c.muted}; }}
QLabel#Muted {{ color: {c.muted}; }}
QLabel#PreviewTitle {{ color: {c.text}; font-size: 16px; font-weight: 600; }}
QFrame#PreviewHeader, QFrame#LibraryHeader {{ background: {c.panel};
                                              border-bottom: 1px solid {c.border}; }}
QLineEdit#LibraryFilter {{ background: {c.base}; color: {c.text}; border: 1px solid {c.border};
                           border-radius: 5px; padding: 4px 8px; }}
QLineEdit#LibraryFilter:focus {{ border-color: {c.accent}; }}
"""


def apply_theme(theme: str, widget: QWidget | None = None, *,
                app: QApplication | None = None) -> str:
    """Применить тему ``theme`` (палитра и QSS) к ``widget`` и/или к приложению ``app``;
    вернуть имя темы. Стили, заданные на окне, действуют на все его дочерние виджеты и
    диалоги; приложению — на все окна."""
    name = normalize_theme(theme)
    if name is None:
        raise ValueError(f"неизвестная тема {theme!r} (dark или light)")
    pal = make_palette(name)
    qss = build_stylesheet(name)
    if app is not None:
        app.setPalette(pal)
        app.setStyleSheet(qss)
    if widget is not None:
        widget.setPalette(pal)
        widget.setStyleSheet(qss)
    return name


# ---------------------------------------------------------------------------------------------
# Значки
# ---------------------------------------------------------------------------------------------

#: Виды значков :func:`draw_icon`.
ICON_KINDS: tuple[str, ...] = ("start", "board", "footprint", "library", "open", "open_library",
                               "new_board", "new_footprint", "folder", "theme", "close")


def _pen(color: QColor | str, width: float) -> QPen:
    pen = QPen(QColor(color))
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _paint(p: QPainter, kind: str, fg: QColor, accent: QColor) -> None:
    """Нарисовать значок ``kind`` в квадрате 64×64."""
    nb = Qt.BrushStyle.NoBrush
    if kind == "start":
        path = QPainterPath()
        path.moveTo(10, 30)
        path.lineTo(32, 11)
        path.lineTo(54, 30)
        p.setPen(_pen(fg, 4.5))
        p.setBrush(nb)
        p.drawPath(path)
        p.drawRoundedRect(QRectF(17, 28, 30, 25), 3, 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        p.drawRoundedRect(QRectF(28, 38, 8, 15), 2, 2)
    elif kind in ("board", "new_board"):
        p.setPen(_pen(fg, 4))
        p.setBrush(nb)
        p.drawRoundedRect(QRectF(8, 12, 48, 40), 5, 5)
        p.setPen(_pen(accent, 3.2))
        trace = QPainterPath()
        trace.moveTo(18, 22)
        trace.lineTo(30, 22)
        trace.lineTo(38, 30)
        trace.lineTo(46, 30)
        p.drawPath(trace)
        trace = QPainterPath()
        trace.moveTo(18, 42)
        trace.lineTo(34, 42)
        trace.lineTo(40, 36)
        p.drawPath(trace)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        for x, y in ((18, 22), (46, 30), (18, 42), (40, 36)):
            p.drawEllipse(QPointF(x, y), 3.6, 3.6)
    elif kind in ("footprint", "new_footprint"):
        p.setPen(_pen(fg, 4))
        p.setBrush(nb)
        p.drawRoundedRect(QRectF(20, 10, 24, 44), 3, 3)
        p.drawArc(QRectF(27, 6, 10, 10), 180 * 16, 180 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        for i in range(4):
            y = 15 + i * 10
            p.drawRoundedRect(QRectF(8, y, 9, 6), 1.5, 1.5)
            p.drawRoundedRect(QRectF(47, y, 9, 6), 1.5, 1.5)
    elif kind == "library":
        p.setBrush(nb)
        p.setPen(_pen(fg, 4))
        p.drawRoundedRect(QRectF(9, 12, 11, 40), 2, 2)
        p.drawRoundedRect(QRectF(24, 12, 11, 40), 2, 2)
        p.save()
        p.translate(44, 13)
        p.rotate(14)
        p.setPen(_pen(accent, 4))
        p.drawRoundedRect(QRectF(0, 0, 10, 39), 2, 2)
        p.restore()
        p.setPen(_pen(fg, 3))
        p.drawLine(QPointF(9, 44), QPointF(20, 44))
        p.drawLine(QPointF(24, 44), QPointF(35, 44))
    elif kind in ("open", "open_library", "folder"):
        path = QPainterPath()
        path.moveTo(8, 50)
        path.lineTo(8, 16)
        path.lineTo(24, 16)
        path.lineTo(29, 21)
        path.lineTo(50, 21)
        path.lineTo(50, 28)
        p.setPen(_pen(fg, 4))
        p.setBrush(nb)
        p.drawPath(path)
        front = QPainterPath()
        front.moveTo(8, 50)
        front.lineTo(16, 29)
        front.lineTo(58, 29)
        front.lineTo(50, 50)
        front.closeSubpath()
        p.setPen(_pen(accent if kind != "folder" else fg, 4))
        p.drawPath(front)
    elif kind == "close":
        p.setPen(_pen(fg, 6))
        p.drawLine(QPointF(18, 18), QPointF(46, 46))
        p.drawLine(QPointF(46, 18), QPointF(18, 46))
    elif kind == "theme":
        p.setPen(_pen(fg, 4))
        p.setBrush(nb)
        p.drawEllipse(QPointF(32, 32), 20, 20)
        path = QPainterPath()
        path.moveTo(32, 12)
        path.arcTo(QRectF(12, 12, 40, 40), 90, -180)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        p.drawPath(path)
    else:
        raise ValueError(f"неизвестный значок {kind!r}")
    if kind.startswith("new_"):
        # «плюс» в кружке — правый нижний угол
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QPointF(50, 50), 12, 12)
        p.setPen(_pen("#ffffff", 3.6))
        p.drawLine(QPointF(50, 43.5), QPointF(50, 56.5))
        p.drawLine(QPointF(43.5, 50), QPointF(56.5, 50))


def draw_icon(kind: str, size: int, fg: QColor | str, accent: QColor | str,
              ratio: float = 1.0) -> QPixmap:
    """Пиксмап значка ``kind`` (:data:`ICON_KINDS`) размером ``size`` (логических
    пикселей; ``ratio`` — плотность пикселей экрана) в цветах ``fg`` и ``accent``."""
    px = max(1, round(size * ratio))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(px / 64.0, px / 64.0)
        _paint(p, kind, QColor(fg), QColor(accent))
    finally:
        p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def make_icon(kind: str, theme: str = DEFAULT_THEME, *, checked_accent: bool = True,
              sizes: tuple[int, ...] = (16, 24, 32, 48)) -> QIcon:
    """Значок ``kind`` для темы ``theme``: обычное состояние — приглушённым цветом, выбранное
    (``QIcon.State.On``, кнопка режима нажата) — основным текстом с акцентом."""
    c = theme_colors(theme)
    icon = QIcon()
    for size in sizes:
        for ratio in (1.0, 2.0):
            icon.addPixmap(draw_icon(kind, size, c.muted if checked_accent else c.text,
                                     c.accent, ratio), QIcon.Mode.Normal, QIcon.State.Off)
            icon.addPixmap(draw_icon(kind, size, c.text, c.accent, ratio),
                           QIcon.Mode.Normal, QIcon.State.On)
            icon.addPixmap(draw_icon(kind, size, c.text, c.accent, ratio),
                           QIcon.Mode.Active, QIcon.State.Off)
    return icon
