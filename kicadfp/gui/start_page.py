"""Стартовая страница единого окна kicadfp: :class:`StartPage`.

Заголовок (значок и название программы, версия), карточки команд «Открыть плату», «Открыть
корпус или библиотеку», «Новая плата», «Новый корпус», список недавних файлов (щелчок —
открыть) и подсказки горячих клавиш. Страница не открывает файлы сама: она испускает
сигналы, а единое окно (:class:`~kicadfp.gui.workspace.WorkspaceWindow`) выполняет команды.

Сигналы: ``open_board_requested()``, ``open_footprint_requested()``,
``open_library_requested()``, ``new_board_requested()``, ``new_footprint_requested()``, ``recent_activated(str)`` (путь),
``clear_recent_requested()``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMenu, QPushButton, QScrollArea, QSizePolicy,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .._version import __version__
from .app import APP_NAME, app_icon
from .theme import DEFAULT_THEME, make_icon

__all__ = ["StartPage", "BOARD_SUFFIXES", "FOOTPRINT_SUFFIXES", "file_kind", "HOTKEYS"]

#: Расширения файлов плат.
BOARD_SUFFIXES = (".brd", ".kicad_pcb")
#: Расширения файлов корпусов (и старых библиотек ``.mod``).
FOOTPRINT_SUFFIXES = (".kicad_mod", ".mod", ".emp")

#: Подсказки горячих клавиш стартовой страницы: (клавиши, что делают).
HOTKEYS: tuple[tuple[str, str], ...] = (
    ("Ctrl+O", "открыть файл"),
    ("Ctrl+Shift+O", "открыть библиотеку"),
    ("Ctrl+Shift+N", "новая плата"),
    ("Ctrl+N", "новый корпус"),
    ("Ctrl+1 … 4", "режимы: старт, плата, корпуса, библиотеки"),
    ("Ctrl+Tab", "следующая вкладка"),
    ("Ctrl+W", "закрыть вкладку"),
    ("Ctrl+S", "сохранить документ"),
)


def file_kind(path: str | Path) -> str:
    """Вид пути по расширению: ``"board"``, ``"footprint"``, ``"library"`` (каталог
    ``.pretty`` или любой каталог) или ``""`` — неизвестный."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in BOARD_SUFFIXES:
        return "board"
    if suffix == ".pretty" or p.is_dir():
        return "library"
    if suffix in FOOTPRINT_SUFFIXES:
        return "footprint"
    return ""


def _native(keys: str) -> str:
    """Клавиши в виде платформы (на macOS — ⌘, ⇧ …); «…» и диапазоны остаются как есть."""
    if keys == "Ctrl+Tab":  # на macOS Cmd+Tab занят системой: стандартная клавиша Qt
        text = QKeySequence(QKeySequence.StandardKey.NextChild).toString(
            QKeySequence.SequenceFormat.NativeText)
        return text.split(", ")[0] or keys
    if "…" in keys:
        head, _, tail = keys.partition(" … ")
        return f"{_native(head)} … {tail}"
    seq = QKeySequence(keys)
    text = seq.toString(QKeySequence.SequenceFormat.NativeText)
    return text or keys


class StartPage(QWidget):
    """Стартовая страница (см. модуль). :meth:`set_recent` — список недавних путей,
    :meth:`set_theme` — перерисовать значки в цветах темы."""

    open_board_requested = Signal()
    open_footprint_requested = Signal()
    open_library_requested = Signal()
    new_board_requested = Signal()
    new_footprint_requested = Signal()
    recent_activated = Signal(str)
    clear_recent_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme: str = DEFAULT_THEME) -> None:
        super().__init__(parent)
        self.setObjectName("StartPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._theme = theme
        self._recent: list[str] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("StartPage")
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        scroll.setWidget(body)

        vbox = QVBoxLayout(body)
        vbox.setContentsMargins(40, 28, 40, 28)
        vbox.addStretch(1)
        row = QHBoxLayout()
        vbox.addLayout(row)
        vbox.addStretch(2)
        row.addStretch(1)
        column = QWidget()
        column.setMaximumWidth(1040)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(column, 100)
        row.addStretch(1)
        lay = QVBoxLayout(column)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)

        # заголовок
        head = QHBoxLayout()
        head.setSpacing(18)
        self.logo = QLabel()
        self.logo.setPixmap(app_icon().pixmap(QSize(72, 72)))
        head.addWidget(self.logo, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        self.title = QLabel(APP_NAME)
        self.title.setObjectName("StartTitle")
        self.subtitle = QLabel(f"Редактор печатных плат и посадочных мест KiCad · "
                               f"версия {__version__}")
        self.subtitle.setObjectName("StartSubtitle")
        titles.addStretch(1)
        titles.addWidget(self.title)
        titles.addWidget(self.subtitle)
        titles.addStretch(1)
        head.addLayout(titles, 1)
        lay.addLayout(head)

        # две колонки: команды и недавние файлы
        cols = QHBoxLayout()
        cols.setSpacing(28)
        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(self._section("НАЧАТЬ"))
        self.cards: dict[str, QToolButton] = {}
        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (key, icon, title, text, signal) in enumerate((
                ("open_board", "board", "Открыть плату", ".brd (pcbnew 2011) или .kicad_pcb",
                 self.open_board_requested),
                ("open_footprint", "open", "Открыть корпус или библиотеку",
                 ".kicad_mod, .mod или каталог .pretty", self.open_footprint_requested),
                ("new_board", "new_board", "Новая плата", "пустая плата с контуром 100×80 мм",
                 self.new_board_requested),
                ("new_footprint", "new_footprint", "Новый корпус",
                 "пустое посадочное место (формат KiCad 9)", self.new_footprint_requested))):
            btn = QToolButton()
            btn.setObjectName("StartCard")
            btn.setProperty("icon_kind", icon)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setIconSize(QSize(36, 36))
            btn.setText(f"{title}\n{text}")
            btn.setToolTip(title)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setMinimumHeight(68)
            if key == "open_footprint":
                # корпус или библиотека — выбор во всплывающем меню карточки
                menu = QMenu(btn)
                menu.addAction("Файл корпуса (.kicad_mod, .mod)…",
                               self.open_footprint_requested.emit)
                menu.addAction("Каталог библиотеки (.pretty)…", self.open_library_requested.emit)
                btn.setMenu(menu)
                btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
                self.open_menu = menu
            else:
                btn.clicked.connect(lambda _c=False, s=signal: s.emit())
            grid.addWidget(btn, i // 2, i % 2)
            self.cards[key] = btn
        left.addLayout(grid)

        left.addWidget(self._section("ГОРЯЧИЕ КЛАВИШИ"))
        box = QFrame()
        box.setObjectName("HotkeysBox")
        keys = QGridLayout(box)
        keys.setContentsMargins(14, 12, 14, 12)
        keys.setHorizontalSpacing(10)
        keys.setVerticalSpacing(7)
        self.hotkey_labels: list[QLabel] = []
        half = (len(HOTKEYS) + 1) // 2
        for i, (combo, hint) in enumerate(HOTKEYS):
            cap = QLabel(_native(combo))
            cap.setObjectName("KeyCap")
            text = QLabel(hint)
            text.setObjectName("KeyHint")
            r, c = i % half, (i // half) * 2
            keys.addWidget(cap, r, c, Qt.AlignmentFlag.AlignLeft)
            keys.addWidget(text, r, c + 1)
            self.hotkey_labels.append(cap)
        keys.setColumnStretch(1, 1)
        keys.setColumnStretch(3, 1)
        left.addWidget(box)
        left.addStretch(1)
        cols.addLayout(left, 3)

        right = QVBoxLayout()
        right.setSpacing(8)
        recent_head = QHBoxLayout()
        recent_head.addWidget(self._section("НЕДАВНИЕ ФАЙЛЫ"))
        recent_head.addStretch(1)
        self.clear_button = QPushButton("Очистить")
        self.clear_button.setFlat(True)
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(lambda _c=False: self.clear_recent_requested.emit())
        recent_head.addWidget(self.clear_button)
        right.addLayout(recent_head)
        self.recent_stack = QStackedWidget()
        self.recent_list = QListWidget()
        self.recent_list.setObjectName("RecentList")
        self.recent_list.setIconSize(QSize(28, 28))
        self.recent_list.setUniformItemSizes(True)
        self.recent_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recent_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent_list.itemClicked.connect(self._item_activated)
        self.recent_empty = QLabel("Здесь появятся недавно открытые платы, корпуса и "
                                   "библиотеки.\n\nОткройте файл или перетащите его в окно.")
        self.recent_empty.setObjectName("RecentEmpty")
        self.recent_empty.setWordWrap(True)
        self.recent_empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        empty_box = QFrame()
        empty_box.setObjectName("HotkeysBox")
        QVBoxLayout(empty_box).addWidget(self.recent_empty)
        self.recent_stack.addWidget(empty_box)
        self.recent_stack.addWidget(self.recent_list)
        self.recent_stack.setMinimumHeight(300)
        self.recent_stack.setMaximumHeight(420)
        right.addWidget(self.recent_stack, 1)
        right.addStretch(0)
        cols.addLayout(right, 2)
        lay.addLayout(cols, 1)
        self.set_theme(theme)
        self.set_recent([])

    @staticmethod
    def _section(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        return label

    # --- данные ---------------------------------------------------------------------------------
    def set_theme(self, theme: str) -> None:
        """Перерисовать значки карточек и недавних файлов в цветах темы ``theme``."""
        self._theme = theme
        for btn in self.cards.values():
            btn.setIcon(make_icon(str(btn.property("icon_kind")), theme, checked_accent=False,
                                  sizes=(36, 48)))
        self.set_recent(self._recent)

    def set_recent(self, paths: Sequence[str]) -> None:
        """Показать список недавних путей (новые — первыми)."""
        self._recent = [str(p) for p in paths]
        lst = self.recent_list
        lst.clear()
        icons = {}
        for s in self._recent:
            p = Path(s)
            kind = file_kind(p) or "footprint"
            if kind not in icons:
                icons[kind] = make_icon({"library": "library"}.get(kind, kind), self._theme,
                                        checked_accent=False, sizes=(28, 32))
            folder = str(p.parent)
            home = str(Path.home())
            if folder.startswith(home):
                folder = "~" + folder[len(home):]
            item = QListWidgetItem(icons[kind], f"{p.name}\n{folder}")
            item.setData(Qt.ItemDataRole.UserRole, s)
            item.setToolTip(s)
            if not p.exists():
                item.setForeground(lst.palette().color(lst.palette().ColorGroup.Disabled,
                                                       lst.palette().ColorRole.Text))
                item.setToolTip(f"{s}\n(не найден)")
            lst.addItem(item)
        self.recent_stack.setCurrentIndex(1 if self._recent else 0)
        self.clear_button.setVisible(bool(self._recent))

    def recent_paths(self) -> list[str]:
        """Пути, показанные в списке недавних."""
        return list(self._recent)

    def _item_activated(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.recent_activated.emit(str(path))
