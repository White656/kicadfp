"""Единое главное окно kicadfp: :class:`WorkspaceWindow` — редактор плат, редактор корпусов
и библиотеки в одном интерфейсе.

Слева — вертикальная панель режимов (:class:`ModeBar`): «Старт», «Плата», «Корпуса»,
«Библиотеки». В центре — страницы режимов (``QStackedWidget``):

* «Старт» — :class:`~kicadfp.gui.start_page.StartPage` (команды, недавние файлы, клавиши);
* «Плата» и «Корпуса» — вкладки документов (``QTabWidget``, закрываемые и перемещаемые;
  у изменённых документов в названии «*»). Во вкладке — существующее окно редактора
  (:class:`~kicadfp.gui.board_window.BoardWindow` или
  :class:`~kicadfp.gui.mainwindow.MainWindow`), встроенное как виджет: его панели
  инструментов, доки и строка состояния работают как в отдельном окне;
* «Библиотеки» — :class:`LibraryPage`: дерево библиотек ``.pretty``/``.mod``
  (:class:`~kicadfp.gui.libtree.LibraryTree`) с фильтром и предпросмотром корпуса; двойной
  щелчок (Enter, «Открыть в редакторе») открывает корпус во вкладке режима «Корпуса».

Меню. У окна одна строка меню: общие «Файл» (открыть любой файл — по расширению: ``.brd``/
``.kicad_pcb`` — вкладка платы, ``.kicad_mod``/``.mod`` — вкладка корпуса, каталог
``.pretty`` — в «Библиотеки»; недавние файлы; новые документы; команды записи активного
документа; закрытие вкладок), затем меню активного документа (их ``QMenu`` переносятся из
встроенного окна, пока вкладка активна), «Библиотека» (в режиме «Библиотеки»), «Окно»
(режимы, вкладки, тема) и «Справка». У встроенного окна своя строка меню скрыта (на macOS —
не нативная). Действия неактивных вкладок не перехватывают клавиши: их сочетания снимаются,
пока вкладка не станет активной; сочетания, занятые общими командами окна (Ctrl+O, Ctrl+N,
Ctrl+W, Ctrl+Q …), у встроенных окон снимаются насовсем.

Закрытие вкладки и окна с несохранёнными изменениями спрашивает «Сохранить / Не сохранять
/ Отмена» — логикой встроенного окна (``closeEvent`` → ``confirm_discard``/
``confirm_close``). «Редактор корпусов…» платы открывает вкладку режима «Корпуса» вместо
отдельного окна; «Открыть редактор плат…» корпуса — вкладку платы.

Файлы открываются и перетаскиванием в окно, и аргументами командной строки
(:func:`main`). Настройки (``QSettings``, по умолчанию
:func:`~kicadfp.gui.mainwindow.default_settings`): ``workspace/geometry``,
``workspace/mode``, ``workspace/recent`` (недавние, до :data:`MAX_RECENT`),
``workspace/libraries`` (открытые в «Библиотеках»), ``workspace/theme``,
``workspace/last_dir``; встроенные редакторы корпусов хранят свои настройки в группе
``workspace_footprint/``.

Вопросы и сообщения — подменяемые атрибуты-функции, как у других окон
(:attr:`WorkspaceWindow.ask_open_file`, :attr:`~WorkspaceWindow.ask_directory`,
:attr:`~WorkspaceWindow.ask_text`, :attr:`~WorkspaceWindow.show_error`,
:attr:`~WorkspaceWindow.exec_dialog`); :attr:`~WorkspaceWindow.prepare_child` вызывается для
каждого нового встроенного окна до открытия в нём файла (тесты подменяют в нём диалоги).

Запуск: ``kicadfp gui [ПУТЬ …]`` или ``python -m kicadfp.gui.workspace [ПУТЬ …]``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Sequence
from os import PathLike
from pathlib import Path
from typing import Any

from PySide6.QtCore import QMimeData, QModelIndex, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QCloseEvent, QDragEnterEvent, QDropEvent,
                           QIcon, QKeySequence)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
                               QMessageBox, QPushButton, QSizePolicy, QSplitter,
                               QStackedWidget, QTabBar, QTabWidget, QToolButton, QVBoxLayout,
                               QWidget)

from .app import APP_NAME, app_icon
from .board_window import BOARD_FILTER, BoardWindow
from .canvas import PreviewCanvas
from .document import FootprintDocument
from .libtree import KIND_FILE, KIND_FOOTPRINT, KIND_LIBRARY, LibraryTree
from .mainwindow import OPEN_FILTER, MainWindow, default_settings
from .start_page import BOARD_SUFFIXES, FOOTPRINT_SUFFIXES, StartPage, file_kind
from .theme import THEME_TITLES, THEMES, apply_theme, initial_theme, make_icon, normalize_theme

__all__ = ["WorkspaceWindow", "ModeBar", "LibraryPage", "MODES", "MODE_TITLES", "MAX_RECENT",
           "ANY_FILTER", "NEW_BOARD_TEMPLATE", "main"]

#: Режимы окна (в порядке кнопок панели режимов).
MODES: tuple[str, ...] = ("start", "board", "footprint", "library")
#: Подписи режимов.
MODE_TITLES: dict[str, str] = {"start": "Старт", "board": "Плата", "footprint": "Корпуса",
                               "library": "Библиотеки"}
_MODE_TIPS = {"start": "Стартовая страница", "board": "Редактор печатных плат",
              "footprint": "Редактор посадочных мест", "library": "Библиотеки корпусов"}
#: Число недавних файлов.
MAX_RECENT = 12
#: Фильтр диалога «Открыть…» (любой поддерживаемый файл).
ANY_FILTER = ("Файлы KiCad (*.brd *.kicad_pcb *.kicad_mod *.mod *.emp);;"
              "Платы (*.brd *.kicad_pcb);;Корпуса (*.kicad_mod *.mod *.emp);;Все файлы (*)")
#: Пустая плата для «Новая плата» (формат KiCad 7, слои F/B).
NEW_BOARD_TEMPLATE = """(kicad_pcb (version 20221018) (generator kicadfp)
  (general (thickness 1.6))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (36 "B.SilkS" user "B.Silkscreen")
    (37 "F.SilkS" user "F.Silkscreen")
    (38 "B.Mask" user)
    (39 "F.Mask" user)
    (44 "Edge.Cuts" user)
  )
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
)
"""
_NEW_BOARD_SIZE = (100.0, 80.0)
_KIND_PROP = "kicadfp_workspace_kind"
# имена действий встроенных окон, которые заменяют общие команды окна (в меню не переносятся)
_SKIP_FILE_ACTIONS = ("act_new", "act_open", "act_open_library", "act_board_editor", "act_quit",
                      "act_close")


def _abs(path: str | PathLike[str]) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _same(a: Path | None, b: Path | None) -> bool:
    if a is None or b is None:
        return False
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def _to_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


# ---------------------------------------------------------------------------------------------
# Панель режимов
# ---------------------------------------------------------------------------------------------

class ModeBar(QFrame):
    """Вертикальная панель режимов: кнопки с крупными значками и подписями, внизу — кнопка
    смены темы. ``mode_selected(str)`` — пользователь выбрал режим."""

    mode_selected = Signal(str)
    theme_toggle_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("ModeBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(88)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(2)
        logo = QLabel()
        logo.setObjectName("ModeBarLogo")
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setPixmap(app_icon().pixmap(QSize(34, 34)))
        logo.setToolTip(APP_NAME)
        lay.addWidget(logo)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        #: Кнопки режимов: режим -> кнопка.
        self.buttons: dict[str, QToolButton] = {}
        for mode in MODES:
            btn = QToolButton()
            btn.setObjectName("ModeButton")
            btn.setText(MODE_TITLES[mode])
            btn.setToolTip(_MODE_TIPS[mode])
            btn.setCheckable(True)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIconSize(QSize(30, 30))
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setMinimumHeight(64)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, m=mode: self.mode_selected.emit(m))
            self.group.addButton(btn)
            self.buttons[mode] = btn
            lay.addWidget(btn)
        lay.addStretch(1)
        self.theme_button = QToolButton()
        self.theme_button.setObjectName("ModeButton")
        self.theme_button.setText("Тема")
        self.theme_button.setToolTip("Сменить тему оформления (тёмная / светлая)")
        self.theme_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.theme_button.setIconSize(QSize(22, 22))
        self.theme_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_button.clicked.connect(lambda _c=False: self.theme_toggle_requested.emit())
        lay.addWidget(self.theme_button)
        self.set_theme(theme)

    def set_mode(self, mode: str) -> None:
        """Отметить кнопку режима ``mode`` (без сигнала)."""
        btn = self.buttons.get(mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)

    def set_theme(self, theme: str) -> None:
        """Перерисовать значки в цветах темы."""
        for mode, btn in self.buttons.items():
            btn.setIcon(make_icon(mode, theme, sizes=(30, 40)))
        self.theme_button.setIcon(make_icon("theme", theme, sizes=(22, 32)))


# ---------------------------------------------------------------------------------------------
# Страница «Библиотеки»
# ---------------------------------------------------------------------------------------------

class LibraryPage(QWidget):
    """Режим «Библиотеки»: дерево библиотек с фильтром слева, предпросмотр выбранного корпуса
    справа. ``open_requested(Path)`` — открыть корпус в редакторе (двойной щелчок, Enter,
    кнопка «Открыть в редакторе»)."""

    open_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("LibraryPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._preview_path: Path | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        lay.addWidget(self.splitter)

        # слева: команды, фильтр, дерево
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(0)
        head = QFrame()
        head.setObjectName("LibraryHeader")
        hv = QVBoxLayout(head)
        hv.setContentsMargins(10, 8, 10, 8)
        hv.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(4)
        title = QLabel("Библиотеки")
        title.setObjectName("PreviewTitle")
        row.addWidget(title)
        row.addStretch(1)
        self.buttons: dict[str, QToolButton] = {}
        for key, text, tip in (("open", "Открыть…", "Открыть каталог библиотеки .pretty"),
                               ("add_file", "Файл…", "Добавить файл корпуса или старую "
                                                     "библиотеку .mod"),
                               ("refresh", "Обновить", "Перечитать библиотеки с диска"),
                               ("close", "Закрыть", "Убрать выбранную библиотеку из списка")):
            btn = QToolButton()
            btn.setText(text)
            btn.setToolTip(tip)
            btn.setAutoRaise(True)
            row.addWidget(btn)
            self.buttons[key] = btn
        hv.addLayout(row)
        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("LibraryFilter")
        self.filter_edit.setPlaceholderText("Фильтр корпусов…")
        self.filter_edit.setClearButtonEnabled(True)
        hv.addWidget(self.filter_edit)
        lv.addWidget(head)
        #: Дерево библиотек.
        self.tree = LibraryTree(left)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        self.tree.setHeaderHidden(True)
        lv.addWidget(self.tree, 1)
        self.splitter.addWidget(left)

        # справа: предпросмотр
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(0)
        phead = QFrame()
        phead.setObjectName("PreviewHeader")
        ph = QHBoxLayout(phead)
        ph.setContentsMargins(14, 10, 14, 10)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.preview_title = QLabel("Корпус не выбран")
        self.preview_title.setObjectName("PreviewTitle")
        self.preview_info = QLabel("Выберите корпус в дереве слева; двойной щелчок открывает "
                                   "его в редакторе")
        self.preview_info.setObjectName("Muted")
        self.preview_info.setWordWrap(True)
        names.addWidget(self.preview_title)
        names.addWidget(self.preview_info)
        ph.addLayout(names, 1)
        self.open_button = QPushButton("Открыть в редакторе")
        self.open_button.setObjectName("AccentButton")
        self.open_button.setEnabled(False)
        self.open_button.setCursor(Qt.CursorShape.PointingHandCursor)
        ph.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignVCenter)
        rv.addWidget(phead)
        #: Документ предпросмотра (не записывается).
        self.preview_document = FootprintDocument(self)
        #: Канва предпросмотра (только просмотр).
        self.preview_canvas = PreviewCanvas(self.preview_document, right)
        self.preview_canvas.setFrameShape(QFrame.Shape.NoFrame)
        self.preview_canvas.viewport().setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.preview_canvas.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        rv.addWidget(self.preview_canvas, 1)
        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([340, 900])

        self.tree.open_requested.connect(self.open_requested.emit)
        self.tree.libraries_changed.connect(self.apply_filter)
        self.tree.selectionModel().currentChanged.connect(
            lambda cur, _prev: self.show_preview(cur))
        self.filter_edit.textChanged.connect(lambda _t: self.apply_filter())
        self.open_button.clicked.connect(lambda _c=False: self._open_previewed())
        self.buttons["refresh"].clicked.connect(lambda _c=False: self.tree.refresh())
        self.buttons["close"].clicked.connect(lambda _c=False: self.tree.remove_selected())

    # --- фильтр и предпросмотр ------------------------------------------------------------------
    def apply_filter(self) -> None:
        """Скрыть корпуса, в имени которых нет текста фильтра (без учёта регистра)."""
        text = self.filter_edit.text().strip().lower()
        model = self.tree.item_model
        root = QModelIndex()
        for r in range(model.rowCount()):
            item = model.item(r)
            names_hidden = 0
            for c in range(item.rowCount()):
                child = item.child(c)
                hide = bool(text) and text not in child.text().lower()
                self.tree.setRowHidden(c, item.index(), hide)
                names_hidden += hide
            own = text in item.text().lower()
            hide_root = bool(text) and not own and (item.rowCount() == 0
                                                    or names_hidden == item.rowCount())
            self.tree.setRowHidden(r, root, hide_root)
            if text and not hide_root and item.rowCount():
                self.tree.expand(item.index())

    def visible_names(self) -> list[str]:
        """Имена корпусов, видимых после фильтра (для тестов и сценариев)."""
        model = self.tree.item_model
        out = []
        for r in range(model.rowCount()):
            item = model.item(r)
            if self.tree.isRowHidden(r, QModelIndex()):
                continue
            if item.rowCount() == 0:
                out.append(item.text())
            for c in range(item.rowCount()):
                if not self.tree.isRowHidden(c, item.index()):
                    out.append(item.child(c).text())
        return out

    def show_preview(self, index: QModelIndex) -> bool:
        """Показать корпус элемента ``index`` в предпросмотре; ``False`` — не корпус или
        ошибка чтения (текст ошибки — в подписи)."""
        kind, path, lib, name = self.tree.item_info(index)
        self._preview_path = None
        self.open_button.setEnabled(False)
        if kind == KIND_LIBRARY and lib is not None:
            try:
                count = len(self.tree.children_names(lib))
            except KeyError:
                count = 0
            self.preview_title.setText(lib.name)
            self.preview_info.setText(f"Библиотека: корпусов {count} · {lib.path}")
            return False
        if kind not in (KIND_FOOTPRINT, KIND_FILE) or path is None:
            return False
        self.preview_title.setText(name or path.stem)
        self._preview_path = path
        self.open_button.setEnabled(True)
        try:
            self.preview_document.open(path)
        except Exception as e:  # noqa: BLE001 — ошибка чтения показывается в подписи
            count = getattr(e, "count", 0)
            if count:
                self.preview_info.setText(f"Старая библиотека {path.name}: корпусов {count} — "
                                          f"откройте двойным щелчком и выберите корпус")
            else:
                self.preview_info.setText(f"Не удалось прочитать {path.name}: {e}")
            self.preview_document.close()
            return False
        fp = self.preview_document.fp
        parts = [f"площадок {len(fp.pads)}"]
        if fp.descr:
            parts.insert(0, fp.descr)
        if lib is not None:
            parts.append(f"библиотека {lib.name}")
        self.preview_info.setText(" · ".join(parts))
        self.preview_info.setToolTip(str(path))
        QTimer.singleShot(0, self.preview_canvas.fit)
        return True

    @property
    def preview_path(self) -> Path | None:
        """Файл корпуса в предпросмотре (``None`` — ничего не показано)."""
        return self._preview_path

    def _open_previewed(self) -> None:
        if self._preview_path is not None:
            self.open_requested.emit(self._preview_path)


# ---------------------------------------------------------------------------------------------
# Пустая страница режима документов
# ---------------------------------------------------------------------------------------------

class _EmptyPage(QWidget):
    """Страница режима без открытых документов: значок, текст и кнопки команд."""

    def __init__(self, kind: str, title: str, text: str,
                 buttons: Sequence[tuple[str, Callable[[], Any], bool]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("EmptyPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.kind = kind
        lay = QVBoxLayout(self)
        lay.addStretch(2)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon)
        t = QLabel(title)
        t.setObjectName("EmptyTitle")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t)
        s = QLabel(text)
        s.setObjectName("EmptyText")
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        s.setWordWrap(True)
        lay.addWidget(s)
        row = QHBoxLayout()
        row.addStretch(1)
        self.buttons: list[QPushButton] = []
        for text_, slot, accent in buttons:
            b = QPushButton(text_)
            if accent:
                b.setObjectName("AccentButton")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, f=slot: f())
            row.addWidget(b)
            self.buttons.append(b)
        row.addStretch(1)
        lay.addSpacing(8)
        lay.addLayout(row)
        lay.addStretch(3)

    def set_theme(self, theme: str) -> None:
        self.icon.setPixmap(make_icon(self.kind, theme, checked_accent=False,
                                      sizes=(72,)).pixmap(QSize(72, 72)))


# ---------------------------------------------------------------------------------------------
# Единое окно
# ---------------------------------------------------------------------------------------------

class WorkspaceWindow(QMainWindow):
    """Единое главное окно kicadfp (см. модуль).

    ``settings`` — ``QSettings`` (по умолчанию :func:`~kicadfp.gui.mainwindow.default_settings`);
    ``restore_settings=False`` — не читать сохранённые настройки; ``theme`` — тема
    (``dark``/``light``/``auto``; по умолчанию — :func:`~kicadfp.gui.theme.initial_theme`);
    ``apply_theme_to_app`` — ставить палитру и стили всему приложению (запуск программы), а не
    только окну.

    Виджеты: :attr:`mode_bar`, :attr:`pages`, :attr:`start_page`, :attr:`board_tabs`,
    :attr:`footprint_tabs`, :attr:`library_page` (дерево — :attr:`library_tree`).
    """

    #: Сменился режим (``"start"``, ``"board"``, ``"footprint"``, ``"library"``).
    mode_changed = Signal(str)
    #: Сменился активный документ (встроенное окно или ``None``).
    active_document_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, *, settings: QSettings | None = None,
                 restore_settings: bool = True, theme: str | None = None,
                 apply_theme_to_app: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("kicadfp_workspace")
        self._settings = settings if settings is not None else default_settings()
        self._theme_app = apply_theme_to_app
        self._recent: list[str] = []
        self._last_dir = ""
        self._mode = "start"
        self._active: QMainWindow | None = None
        self._saved_shortcuts: dict[QMainWindow, dict[QAction, list[QKeySequence]]] = {}
        self._closing = False

        #: ``ask_open_file(заголовок, фильтр) -> путь | None``.
        self.ask_open_file: Callable[[str, str], str | None] = self._ask_open_file
        #: ``ask_directory(заголовок) -> путь | None``.
        self.ask_directory: Callable[[str], str | None] = self._ask_directory
        #: ``ask_text(заголовок, подпись, текст) -> строка | None``.
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        #: ``show_error(заголовок, текст)``.
        self.show_error: Callable[[str, str], None] = \
            lambda t, m: QMessageBox.critical(self, t, m)
        #: Показ модального диалога: ``exec_dialog(диалог) -> bool``.
        self.exec_dialog: Callable[[QDialog], bool] = \
            lambda d: d.exec() == QDialog.DialogCode.Accepted
        #: Вызывается для каждого нового встроенного окна до открытия в нём файла.
        self.prepare_child: Callable[[QMainWindow], None] = lambda _w: None

        saved_theme = None if not restore_settings else \
            str(self._settings.value("workspace/theme") or "")
        self._theme = initial_theme(theme, saved_theme)

        self.setWindowIcon(app_icon())
        self.setWindowTitle(APP_NAME)
        self.setAcceptDrops(True)
        self._create_widgets()
        self._create_actions()
        self._create_menus()
        self.resize(*self._default_size())
        self.set_theme(self._theme, store=False)
        if restore_settings:
            self.restore_settings()
        self._rebuild_recent()
        self.set_mode(self._mode, force=True)

    # --- свойства -------------------------------------------------------------------------------
    @property
    def settings(self) -> QSettings:
        """Объект настроек окна."""
        return self._settings

    @property
    def mode(self) -> str:
        """Текущий режим."""
        return self._mode

    @property
    def theme(self) -> str:
        """Текущая тема (``"dark"`` или ``"light"``)."""
        return self._theme

    @property
    def library_tree(self) -> LibraryTree:
        """Дерево режима «Библиотеки»."""
        return self.library_page.tree

    def _default_size(self) -> tuple[int, int]:
        w, h = 1480, 920
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            if area.width() > 0 and area.height() > 0:
                w, h = min(w, int(area.width() * 0.92)), min(h, int(area.height() * 0.92))
        return max(w, 800), max(h, 560)

    # --- построение -----------------------------------------------------------------------------
    def _create_widgets(self) -> None:
        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        #: Панель режимов.
        self.mode_bar = ModeBar(central, theme=self._theme)
        self.mode_bar.mode_selected.connect(self.set_mode)
        self.mode_bar.theme_toggle_requested.connect(self.toggle_theme)
        lay.addWidget(self.mode_bar)
        #: Страницы режимов.
        self.pages = QStackedWidget(central)
        lay.addWidget(self.pages, 1)
        self.setCentralWidget(central)

        #: Стартовая страница.
        self.start_page = StartPage(theme=self._theme)
        sp = self.start_page
        sp.open_board_requested.connect(self.open_board_interactive)
        sp.open_footprint_requested.connect(self.open_footprint_interactive)
        sp.open_library_requested.connect(self.open_library_interactive)
        sp.new_board_requested.connect(self.new_board)
        sp.new_footprint_requested.connect(self.new_footprint_interactive)
        sp.recent_activated.connect(self.open_recent)
        sp.clear_recent_requested.connect(self.clear_recent_files)

        self._empty: dict[str, _EmptyPage] = {
            "board": _EmptyPage("board", "Нет открытых плат",
                                "Откройте плату .brd или .kicad_pcb, перетащите файл в окно "
                                "или создайте новую.",
                                (("Открыть плату…", self.open_board_interactive, True),
                                 ("Новая плата", self.new_board, False))),
            "footprint": _EmptyPage("footprint", "Нет открытых корпусов",
                                    "Откройте файл .kicad_mod / .mod, выберите корпус в "
                                    "«Библиотеках» или создайте новый.",
                                    (("Открыть корпус…", self.open_footprint_interactive, True),
                                     ("Новый корпус", self.new_footprint_interactive, False),
                                     ("Библиотеки", lambda: self.set_mode("library"), False))),
        }
        self._doc_stacks: dict[str, QStackedWidget] = {}
        #: Вкладки плат.
        self.board_tabs = self._make_tabs("board")
        #: Вкладки корпусов.
        self.footprint_tabs = self._make_tabs("footprint")

        #: Страница «Библиотеки».
        self.library_page = LibraryPage(theme=self._theme)
        self.library_page.open_requested.connect(self.open_footprint)
        lp = self.library_page
        lp.buttons["open"].clicked.connect(lambda _c=False: self.open_library_interactive())
        lp.buttons["add_file"].clicked.connect(lambda _c=False: self.add_library_file_interactive())

        self._pages = {"start": self.start_page, "board": self._doc_stacks["board"],
                       "footprint": self._doc_stacks["footprint"], "library": self.library_page}
        for mode in MODES:
            self.pages.addWidget(self._pages[mode])

    def _make_tabs(self, kind: str) -> QTabWidget:
        stack = QStackedWidget()
        stack.addWidget(self._empty[kind])
        tabs = QTabWidget()
        tabs.setObjectName("DocTabs")
        tabs.setDocumentMode(True)
        tabs.setTabsClosable(False)  # свои кнопки закрытия (_tab_close_button) — в цветах темы
        tabs.setMovable(True)
        tabs.setElideMode(Qt.TextElideMode.ElideMiddle)
        tabs.setUsesScrollButtons(True)
        tabs.tabBar().setExpanding(False)
        tabs.currentChanged.connect(lambda _i, k=kind: self._on_current_tab(k))
        stack.addWidget(tabs)
        self._doc_stacks[kind] = stack
        return tabs

    def _act(self, text: str, slot: Callable[[], Any], shortcut: Any = None, tip: str = "",
             icon: str | None = None) -> QAction:
        act = QAction(text, self)
        if shortcut is not None:
            items = shortcut if isinstance(shortcut, (list, tuple)) else [shortcut]
            act.setShortcuts([s if isinstance(s, QKeySequence) else QKeySequence(s)
                              for s in items])
        if tip:
            act.setStatusTip(tip)
            act.setToolTip(tip)
        if icon:
            act.setProperty("icon_kind", icon)
        act.triggered.connect(lambda _c=False, f=slot: f())
        self.addAction(act)  # сочетания действуют и при скрытых меню
        return act

    def _create_actions(self) -> None:
        a = self._act
        self.act_open = a("Открыть…", self.open_interactive, "Ctrl+O",
                          "Открыть плату (.brd, .kicad_pcb) или корпус (.kicad_mod, .mod)", "open")
        self.act_open_library = a("Открыть библиотеку…", self.open_library_interactive,
                                  "Ctrl+Shift+O", "Открыть каталог библиотеки .pretty",
                                  "open_library")
        self.act_new_board = a("Новая плата", self.new_board, "Ctrl+Shift+N",
                               "Создать пустую плату с прямоугольным контуром", "new_board")
        self.act_new_footprint = a("Новый корпус…", self.new_footprint_interactive, "Ctrl+N",
                                   "Создать пустое посадочное место", "new_footprint")
        self.act_close_tab = a("Закрыть вкладку", self.close_current_tab, "Ctrl+W",
                               "Закрыть активный документ")
        self.act_close_all = a("Закрыть все вкладки", self.close_all_tabs,
                               tip="Закрыть все платы и корпуса")
        self.act_clear_recent = a("Очистить список", self.clear_recent_files)
        self.act_quit = a("Выход", self.close, "Ctrl+Q", "Закрыть программу")
        self.act_quit.setMenuRole(QAction.MenuRole.QuitRole)

        self.mode_group = QActionGroup(self)
        self.mode_actions: dict[str, QAction] = {}
        for i, mode in enumerate(MODES, 1):
            act = a(MODE_TITLES[mode], lambda m=mode: self.set_mode(m), f"Ctrl+{i}",
                    _MODE_TIPS[mode])
            act.setCheckable(True)
            self.mode_group.addAction(act)
            self.mode_actions[mode] = act
        self.act_next_tab = a("Следующая вкладка", lambda: self.cycle_tab(1),
                              QKeySequence(QKeySequence.StandardKey.NextChild))
        self.act_prev_tab = a("Предыдущая вкладка", lambda: self.cycle_tab(-1),
                              QKeySequence(QKeySequence.StandardKey.PreviousChild))
        self.theme_group = QActionGroup(self)
        self.theme_actions: dict[str, QAction] = {}
        for name in THEMES:
            act = a(f"{THEME_TITLES[name]} тема", lambda n=name: self.set_theme(n))
            act.setCheckable(True)
            self.theme_group.addAction(act)
            self.theme_actions[name] = act

        self.act_lib_add_file = a("Добавить файл корпуса…", self.add_library_file_interactive,
                                  tip="Добавить в «Библиотеки» файл .kicad_mod или старую "
                                      "библиотеку .mod")
        self.act_lib_refresh = a("Обновить", lambda: self.library_tree.refresh(),
                                 tip="Перечитать библиотеки с диска")
        self.act_lib_close = a("Закрыть выбранную", lambda: self.library_tree.remove_selected(),
                               tip="Убрать выбранную библиотеку или файл из списка")
        self.act_lib_open_fp = a("Открыть корпус в редакторе", self._open_selected_library_item,
                                 tip="Открыть выбранный корпус во вкладке «Корпуса»")

        self.act_about = a("О программе", self.about)
        self.act_about.setMenuRole(QAction.MenuRole.AboutRole)
        self.act_about_qt = a("О Qt", QApplication.aboutQt)
        self.act_about_qt.setMenuRole(QAction.MenuRole.AboutQtRole)

    def _create_menus(self) -> None:
        mb = self.menuBar()
        self.menu_file = QMenu("&Файл", self)
        self.menu_recent = QMenu("Недавние файлы", self)
        self.menu_recent.setToolTipsVisible(True)
        self.menu_library = QMenu("&Библиотека", self)
        self.menu_library.addActions([self.act_open_library, self.act_lib_add_file])
        self.menu_library.addSeparator()
        self.menu_library.addActions([self.act_lib_open_fp, self.act_lib_refresh,
                                      self.act_lib_close])
        self.menu_window = QMenu("&Окно", self)
        self.menu_window.addActions(list(self.mode_actions.values()))
        self.menu_window.addSeparator()
        self.menu_window.addActions([self.act_next_tab, self.act_prev_tab])
        self.menu_window.addSeparator()
        self.menu_theme = self.menu_window.addMenu("Тема оформления")
        self.menu_theme.addActions(list(self.theme_actions.values()))
        self.menu_help = QMenu("&Справка", self)
        self.menu_help.addActions([self.act_about, self.act_about_qt])
        mb.addMenu(self.menu_file)

    # --- меню активного документа -------------------------------------------------------------
    def _child_menus(self, child: QMainWindow | None) -> list[QAction]:
        """Пункты строки меню встроенного окна, переносимые в общую строку (без «Файл» и
        «Справка» — их заменяют общие меню)."""
        if child is None:
            return []
        skip = {getattr(child, "menu_file", None), getattr(child, "menu_help", None)}
        out = []
        for act in child.menuBar().actions():
            menu = act.menu()
            if menu is None or menu in skip:
                continue
            out.append(act)
        return out

    def _child_file_actions(self, child: QMainWindow | None) -> list[QAction]:
        """Команды меню «Файл» встроенного окна, кроме заменённых общими (открыть, создать,
        закрыть, выход, недавние)."""
        menu = getattr(child, "menu_file", None) if child is not None else None
        if menu is None:
            return []
        skip = {getattr(child, n, None) for n in _SKIP_FILE_ACTIONS}
        recent = getattr(child, "menu_recent", None)
        if recent is not None:
            skip.add(recent.menuAction())
        return [act for act in menu.actions() if act not in skip]

    def _rebuild_file_menu(self) -> None:
        m = self.menu_file
        m.clear()
        m.addActions([self.act_open, self.act_open_library])
        m.addMenu(self.menu_recent)
        m.addSeparator()
        m.addActions([self.act_new_board, self.act_new_footprint])
        extra = self._child_file_actions(self._active)
        if extra:
            m.addSeparator()
            m.addActions(extra)
        m.addSeparator()
        m.addActions([self.act_close_tab, self.act_close_all])
        m.addSeparator()
        m.addAction(self.act_quit)

    def _rebuild_menus(self) -> None:
        """Собрать общую строку меню для текущего режима и активного документа."""
        self._rebuild_file_menu()
        mb = self.menuBar()
        mb.clear()
        mb.addMenu(self.menu_file)
        for act in self._child_menus(self._active):
            mb.addAction(act)
        if self._mode == "library":
            mb.addMenu(self.menu_library)
        mb.addMenu(self.menu_window)
        mb.addMenu(self.menu_help)
        has_tabs = bool(self.documents())
        self.act_close_tab.setEnabled(self._active is not None)
        self.act_close_all.setEnabled(has_tabs)

    def menu_titles(self) -> list[str]:
        """Названия меню общей строки (без «&»), как сейчас показаны."""
        return [a.text().replace("&", "") for a in self.menuBar().actions()]

    # --- встроенные окна ----------------------------------------------------------------------
    def _reserved_keys(self) -> set[str]:
        keys = set()
        for act in self.actions():
            for seq in act.shortcuts():
                if not seq.isEmpty():
                    keys.add(seq.toString(QKeySequence.SequenceFormat.PortableText))
        return keys

    def _adopt(self, child: QMainWindow, kind: str) -> None:
        """Подготовить окно редактора к встраиванию во вкладку."""
        child.setProperty(_KIND_PROP, kind)
        child.setWindowFlags(Qt.WindowType.Widget)
        child.setAcceptDrops(False)  # перетаскивание файлов обрабатывает единое окно
        mb = child.menuBar()
        mb.setNativeMenuBar(False)
        mb.hide()
        reserved = self._reserved_keys()
        for act in child.findChildren(QAction):
            seqs = act.shortcuts()
            keep = [s for s in seqs
                    if s.toString(QKeySequence.SequenceFormat.PortableText) not in reserved]
            if len(keep) != len(seqs):
                act.setShortcuts(keep)
            if act.menuRole() == QAction.MenuRole.TextHeuristicRole:
                act.setMenuRole(QAction.MenuRole.NoRole)  # macOS: не переносить в меню программы
        # «Открыть…»/«Создать…» встроенного окна (панель инструментов) — в новой вкладке
        for name, slot in (("act_open", self.open_board_interactive if kind == "board"
                            else self.open_footprint_interactive),
                           ("act_new", self.new_footprint_interactive)):
            act = getattr(child, name, None)
            if isinstance(act, QAction):
                self._reconnect(act, slot)
        if kind == "board":
            child.open_footprint_editor = self.open_footprint_editor  # type: ignore[method-assign]
            act = getattr(child, "act_fp_editor", None)
            if act is not None:
                self._reconnect(act, self.open_footprint_editor)
                act.setStatusTip("Открыть редактор посадочных мест во вкладке «Корпуса»")
            doc = child.document
            doc.modified_changed.connect(lambda _m, w=child: self._update_tab(w))
            doc.loaded.connect(lambda w=child: self._update_tab(w))
        else:
            child.open_board_editor = self._board_editor_for_child  # type: ignore[method-assign]
            act = getattr(child, "act_board_editor", None)
            if act is not None:
                self._reconnect(act, self.open_board_interactive)
            doc = child.document
            for sig in (doc.modified_changed, doc.document_changed, doc.path_changed, doc.saved):
                sig.connect(lambda *_a, w=child: self._update_tab(w))
            if not getattr(child, "_state_restored", False):
                # дерево библиотек — в режиме «Библиотеки»; панель можно вернуть в «Вид»
                child.dock_libraries.hide()
        child.windowTitleChanged.connect(lambda _t, w=child: self._update_tab(w))

    @staticmethod
    def _reconnect(act: QAction, slot: Callable[[], Any]) -> None:
        try:
            act.triggered.disconnect()
        except (RuntimeError, TypeError):
            pass
        act.triggered.connect(lambda _c=False: slot())

    def _board_editor_for_child(self, path: str | PathLike[str] | None = None) -> Any:
        return self.open_board(path) if path else self.open_board_interactive()

    def _new_child(self, kind: str) -> QMainWindow:
        if kind == "board":
            child: QMainWindow = BoardWindow()
        else:
            s = self._settings
            child_settings = QSettings(s.fileName(), s.format())
            child_settings.beginGroup("workspace_footprint")
            child = MainWindow(settings=child_settings)
            child._kicadfp_ws_settings = child_settings  # держать объект живым
        self._adopt(child, kind)
        self.prepare_child(child)
        return child

    def _insert_tab(self, child: QMainWindow) -> None:
        kind = child.property(_KIND_PROP)
        tabs = self.tabs_for(kind)
        self._set_child_active(child, False)
        i = tabs.addTab(child, "")
        tabs.tabBar().setTabButton(i, QTabBar.ButtonPosition.RightSide,
                                   self._tab_close_button(child))
        self._update_tab(child)
        self._doc_stacks[kind].setCurrentWidget(tabs)
        tabs.setCurrentIndex(i)
        if self._mode != kind:
            self.set_mode(kind)
        else:
            self._sync_active()

    def _tab_close_button(self, child: QMainWindow) -> QToolButton:
        btn = QToolButton()
        btn.setObjectName("TabClose")
        btn.setAutoRaise(True)
        btn.setIconSize(QSize(12, 12))
        btn.setToolTip("Закрыть вкладку")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setIcon(make_icon("close", self._theme, sizes=(12, 16)))
        btn.clicked.connect(lambda _c=False, w=child: self.close_document(w))
        return btn

    def _discard_child(self, child: QMainWindow) -> None:
        kind = child.property(_KIND_PROP)
        tabs = self.tabs_for(kind) if kind in ("board", "footprint") else None
        if tabs is not None:
            i = tabs.indexOf(child)
            if i >= 0:
                tabs.removeTab(i)
            if tabs.count() == 0:
                self._doc_stacks[kind].setCurrentIndex(0)
        self._saved_shortcuts.pop(child, None)
        if self._active is child:
            self._active = None
        child.hide()
        child.setParent(None)
        child.deleteLater()
        self._sync_active()

    def _set_child_active(self, child: QMainWindow, active: bool) -> None:
        """Снять (``active=False``) или вернуть сочетания клавиш действий окна ``child``."""
        if active:
            saved = self._saved_shortcuts.pop(child, {})
            for act, seqs in saved.items():
                try:
                    act.setShortcuts(seqs)
                except RuntimeError:  # действие удалено
                    pass
            return
        saved = self._saved_shortcuts.setdefault(child, {})
        for act in child.findChildren(QAction):
            seqs = act.shortcuts()
            if seqs:
                saved[act] = seqs
                act.setShortcuts([])

    def _sync_active(self) -> None:
        """Определить активный документ (текущая вкладка текущего режима), включить его
        сочетания клавиш, выключить у остальных, пересобрать меню и заголовок."""
        new: QMainWindow | None = None
        if self._mode in ("board", "footprint"):
            w = self.tabs_for(self._mode).currentWidget()
            new = w if isinstance(w, QMainWindow) else None
        old = self._active
        if new is not old:
            if old is not None:
                try:
                    self._set_child_active(old, False)
                except RuntimeError:
                    pass
            self._active = new
            if new is not None:
                self._set_child_active(new, True)
        for child in self.documents():
            if child is not self._active and child not in self._saved_shortcuts:
                self._set_child_active(child, False)
        self._rebuild_menus()
        self._update_title()
        if new is not old:
            self.active_document_changed.emit(new)

    def _on_current_tab(self, kind: str) -> None:
        if not self._closing and kind == self._mode:
            self._sync_active()

    # --- сведения о документах ----------------------------------------------------------------
    def tabs_for(self, kind: str) -> QTabWidget:
        """Вкладки режима ``"board"`` или ``"footprint"``."""
        if kind == "board":
            return self.board_tabs
        if kind == "footprint":
            return self.footprint_tabs
        raise ValueError(f"у режима {kind!r} нет вкладок документов")

    def documents(self, kind: str | None = None) -> list[QMainWindow]:
        """Встроенные окна документов (``kind`` — только плат или только корпусов)."""
        kinds = ("board", "footprint") if kind is None else (kind,)
        out = []
        for k in kinds:
            tabs = self.tabs_for(k)
            out.extend(tabs.widget(i) for i in range(tabs.count()))
        return out

    def active_document(self) -> QMainWindow | None:
        """Окно активного документа (текущая вкладка в режиме «Плата»/«Корпуса»)."""
        return self._active

    @staticmethod
    def document_kind(child: QWidget) -> str:
        """``"board"`` или ``"footprint"`` для встроенного окна."""
        return str(child.property(_KIND_PROP) or "")

    @staticmethod
    def document_path(child: QWidget) -> Path | None:
        """Файл документа встроенного окна (``None`` — не записан)."""
        doc = getattr(child, "document", None)
        if doc is None:
            return None
        if child.property(_KIND_PROP) == "footprint" and doc.path is None \
                and doc.legacy_source is not None:
            return doc.legacy_source[0]
        return doc.path

    @staticmethod
    def document_name(child: QWidget) -> str:
        """Имя документа для вкладки."""
        doc = getattr(child, "document", None)
        if child.property(_KIND_PROP) == "board":
            return doc.name if doc.board is not None else "Плата"
        if doc.fp is None:
            return "Редактор корпусов"
        if doc.path is None and doc.legacy_source is not None:
            return f"{doc.legacy_source[0].name}: {doc.legacy_source[1]}"
        return doc.display_name or "Корпус"

    @staticmethod
    def is_modified(child: QWidget) -> bool:
        doc = getattr(child, "document", None)
        return bool(doc is not None and doc.is_modified)

    def find_document(self, path: str | PathLike[str], kind: str | None = None
                      ) -> QMainWindow | None:
        """Открытое окно документа с файлом ``path``."""
        p = _abs(path)
        for child in self.documents(kind):
            if child.property(_KIND_PROP) == "footprint" and \
                    child.document.legacy_source is not None:
                continue  # из одной .mod можно открыть несколько корпусов
            if _same(self.document_path(child), p):
                return child
        return None

    def activate_document(self, child: QMainWindow) -> None:
        """Показать вкладку документа ``child``."""
        kind = self.document_kind(child)
        tabs = self.tabs_for(kind)
        tabs.setCurrentWidget(child)
        self.set_mode(kind)

    def _update_tab(self, child: QMainWindow) -> None:
        kind = child.property(_KIND_PROP)
        if kind not in ("board", "footprint"):
            return
        tabs = self.tabs_for(kind)
        i = tabs.indexOf(child)
        if i < 0:
            return
        try:
            name = self.document_name(child)
            modified = self.is_modified(child)
            path = self.document_path(child)
        except RuntimeError:
            return
        tabs.setTabText(i, f"{name} *" if modified else name)
        tabs.setTabToolTip(i, (str(path) if path else "не сохранён") +
                           (" — изменён" if modified else ""))
        # значки рисуются заново только при смене темы (вкладка обновляется на каждую правку)
        if tabs.tabBar().tabData(i) != self._theme:
            tabs.setTabIcon(i, self._cached_icon(kind, False, (16, 24)))
            btn = tabs.tabBar().tabButton(i, QTabBar.ButtonPosition.RightSide)
            if isinstance(btn, QToolButton):
                btn.setIcon(self._cached_icon("close", True, (12, 16)))
            tabs.tabBar().setTabData(i, self._theme)
        if child is self._active:
            self._update_title()

    def _cached_icon(self, kind: str, accent: bool, sizes: tuple[int, ...]) -> Any:
        cache = self.__dict__.setdefault("_icon_cache", {})
        key = (kind, self._theme, accent, sizes)
        icon = cache.get(key)
        if icon is None:
            icon = cache[key] = make_icon(kind, self._theme, checked_accent=accent, sizes=sizes)
        return icon

    def _update_title(self) -> None:
        child = self._active
        if child is None:
            self.setWindowTitle(f"{APP_NAME} — {MODE_TITLES[self._mode]}")
            self.setWindowModified(False)
            return
        name = self.document_name(child).replace("[*]", "[*][*]")
        self.setWindowTitle(f"{APP_NAME} — {name} [*]")
        self.setWindowModified(self.is_modified(child))

    # --- режимы и тема ------------------------------------------------------------------------
    def set_mode(self, mode: str, *, force: bool = False) -> None:
        """Переключить режим (``"start"``, ``"board"``, ``"footprint"``, ``"library"``)."""
        if mode not in MODES:
            raise ValueError(f"неизвестный режим {mode!r}")
        changed = mode != self._mode
        if not changed and not force:
            self.mode_bar.set_mode(mode)
            return
        self._mode = mode
        self.pages.setCurrentWidget(self._pages[mode])
        self.mode_bar.set_mode(mode)
        self.mode_actions[mode].setChecked(True)
        if mode == "start":
            self.start_page.set_recent(self._recent)
        self._sync_active()
        if changed:
            self.mode_changed.emit(mode)

    def set_theme(self, theme: str, *, store: bool = True) -> None:
        """Применить тему ``"dark"``/``"light"`` (палитра, стили, значки)."""
        name = normalize_theme(theme)
        if name is None:
            raise ValueError(f"неизвестная тема {theme!r} (dark или light)")
        self._theme = name
        app = QApplication.instance() if self._theme_app else None
        apply_theme(name, None if app is not None else self, app=app)
        self.mode_bar.set_theme(name)
        self.start_page.set_theme(name)
        for page in self._empty.values():
            page.set_theme(name)
        for child in self.documents():
            self._update_tab(child)
        self.theme_actions[name].setChecked(True)
        if store:
            self._settings.setValue("workspace/theme", name)

    def toggle_theme(self) -> None:
        """Сменить тёмную тему на светлую и обратно."""
        self.set_theme("light" if self._theme == "dark" else "dark")

    def cycle_tab(self, step: int = 1) -> None:
        """Перейти к следующей (``step=1``) или предыдущей вкладке текущего режима."""
        if self._mode not in ("board", "footprint"):
            return
        tabs = self.tabs_for(self._mode)
        if tabs.count() > 1:
            tabs.setCurrentIndex((tabs.currentIndex() + step) % tabs.count())

    # --- вопросы пользователю -----------------------------------------------------------------
    def _start_dir(self) -> str:
        return self._last_dir if self._last_dir and Path(self._last_dir).is_dir() \
            else str(Path.home())

    def _ask_open_file(self, title: str, file_filter: str) -> str | None:
        path, _ = QFileDialog.getOpenFileName(self, title, self._start_dir(), file_filter)
        return path or None

    def _ask_directory(self, title: str) -> str | None:
        path = QFileDialog.getExistingDirectory(self, title, self._start_dir())
        return path or None

    def _ask_text(self, title: str, label: str, text: str) -> str | None:
        value, ok = QInputDialog.getText(self, title, label, QLineEdit.EchoMode.Normal, text)
        return value if ok else None

    def about(self) -> None:
        """«О программе»."""
        from .dialogs import AboutDialog
        dlg = AboutDialog(self)
        try:
            self.exec_dialog(dlg)
        finally:
            dlg.deleteLater()

    # --- открытие -----------------------------------------------------------------------------
    def open_path(self, path: str | PathLike[str]) -> bool:
        """Открыть путь по его виду: плата — во вкладке «Плата», корпус — во вкладке
        «Корпуса», каталог — библиотекой в «Библиотеках». ``False`` — ошибка (показана) или
        отмена."""
        p = _abs(path)
        if not p.exists():
            self.show_error("Открыть", f"Файл или каталог не найден:\n{p}")
            return False
        kind = file_kind(p)
        if kind == "board":
            return self.open_board(p) is not None
        if kind == "footprint":
            return self.open_footprint(p) is not None
        if kind == "library":
            return self.open_library(p)
        self.show_error("Открыть", f"Неизвестный тип файла: {p.name}\n\nПоддерживаются платы "
                        f"({', '.join(BOARD_SUFFIXES)}), корпуса "
                        f"({', '.join(FOOTPRINT_SUFFIXES)}) и каталоги .pretty.")
        return False

    def open_paths(self, paths: Iterable[str | PathLike[str]]) -> bool:
        """Открыть несколько путей (перетаскивание, командная строка); ``True`` — все."""
        ok = True
        for p in paths:
            ok = self.open_path(p) and ok
        return ok

    def open_board(self, path: str | PathLike[str]) -> BoardWindow | None:
        """Открыть плату во вкладке (уже открытую — показать); вернуть окно или ``None``."""
        p = _abs(path)
        existing = self.find_document(p, "board")
        if existing is not None:
            self.activate_document(existing)
            return existing  # type: ignore[return-value]
        child = self._new_child("board")
        if not child.open_board(p):
            self._discard_child(child)
            return None
        self._insert_tab(child)
        self._remember(p)
        return child  # type: ignore[return-value]

    def _blank_footprint_tab(self) -> MainWindow | None:
        for child in self.documents("footprint"):
            if child.document.fp is None and not child.document.is_modified:
                return child  # type: ignore[return-value]
        return None

    def open_footprint(self, path: str | PathLike[str]) -> MainWindow | None:
        """Открыть корпус (``.kicad_mod``, ``.mod``) во вкладке «Корпуса» (уже открытый —
        показать; пустая вкладка редактора корпусов используется повторно)."""
        p = _abs(path)
        if p.is_dir():
            self.open_library(p)
            return None
        existing = self.find_document(p, "footprint")
        if existing is not None:
            self.activate_document(existing)
            return existing  # type: ignore[return-value]
        child = self._blank_footprint_tab()
        fresh = child is None
        if fresh:
            child = self._new_child("footprint")
        if not child.open_file(p):
            if fresh:
                self._discard_child(child)
            return None
        if fresh:
            self._insert_tab(child)
        else:
            self.activate_document(child)
            self._update_tab(child)
        self._remember(p)
        return child  # type: ignore[return-value]

    def open_library(self, path: str | PathLike[str]) -> bool:
        """Открыть каталог ``.pretty`` (или файл ``.mod``) в режиме «Библиотеки»."""
        p = _abs(path)
        try:
            item = self.library_tree.add_path(p)
        except Exception as e:  # noqa: BLE001 — ошибка показывается пользователю
            self.show_error("Открыть библиотеку", f"Не удалось открыть\n{p}\n\n{e}")
            return False
        if p.is_dir():
            self.library_tree.expand_library(item)
        self.library_tree.select_path(p)
        self.set_mode("library")
        self._remember(p, directory=p.parent if p.is_dir() else None)
        self._store_libraries()
        return True

    def open_interactive(self) -> bool:
        """«Открыть…»: выбрать файл любого вида и открыть его."""
        path = self.ask_open_file("Открыть файл", ANY_FILTER)
        return bool(path) and self.open_path(path)

    def open_board_interactive(self) -> bool:
        path = self.ask_open_file("Открыть плату", BOARD_FILTER)
        return bool(path) and self.open_board(path) is not None

    def open_footprint_interactive(self) -> bool:
        """«Открыть корпус…»: выбрать файл ``.kicad_mod``/``.mod`` и открыть во вкладке."""
        path = self.ask_open_file("Открыть корпус", OPEN_FILTER)
        return bool(path) and self.open_footprint(path) is not None

    def open_library_interactive(self) -> bool:
        path = self.ask_directory("Открыть библиотеку .pretty")
        return bool(path) and self.open_library(path)

    def add_library_file_interactive(self) -> bool:
        path = self.ask_open_file("Добавить файл корпуса", OPEN_FILTER)
        return bool(path) and self.open_library(path)

    def _open_selected_library_item(self) -> bool:
        return self.library_tree.open_index(self.library_tree.currentIndex())

    def new_board(self) -> BoardWindow:
        """«Новая плата»: вкладка с пустой платой (контур 100×80 мм, не сохранена)."""
        from .. import board as kb
        board = kb.loads(NEW_BOARD_TEMPLATE)
        kb.add_outline_rect(board, 0.0, 0.0, *_NEW_BOARD_SIZE)
        child = self._new_child("board")
        child.document.set_board(board, None)
        self._insert_tab(child)
        child.canvas.fit()
        return child  # type: ignore[return-value]

    def new_footprint(self, name: str) -> MainWindow | None:
        """«Новый корпус»: вкладка с пустым корпусом ``name``."""
        child = self._blank_footprint_tab()
        fresh = child is None
        if fresh:
            child = self._new_child("footprint")
        if not child.new_footprint(name):
            if fresh:
                self._discard_child(child)
            return None
        if fresh:
            self._insert_tab(child)
        else:
            self.activate_document(child)
            self._update_tab(child)
        return child  # type: ignore[return-value]

    def new_footprint_interactive(self) -> MainWindow | None:
        name = self.ask_text("Новый корпус", "Имя нового корпуса:", "NewFootprint")
        if name is None:
            return None
        return self.new_footprint(name)

    def open_footprint_editor(self) -> MainWindow:
        """«Редактор корпусов…» из платы: показать режим «Корпуса» (текущую вкладку; если
        вкладок нет — пустой редактор корпусов) и вернуть окно редактора."""
        tabs = self.footprint_tabs
        if tabs.count():
            self.set_mode("footprint")
            return tabs.currentWidget()  # type: ignore[return-value]
        child = self._new_child("footprint")
        self._insert_tab(child)
        return child  # type: ignore[return-value]

    # --- закрытие вкладок -------------------------------------------------------------------
    def close_document(self, child: QMainWindow) -> bool:
        """Закрыть документ ``child`` (при несохранённых изменениях — вопрос встроенного
        окна). ``False`` — пользователь отменил закрытие."""
        if not child.close():
            return False
        self._discard_child(child)
        return True

    def close_tab(self, tabs: QTabWidget, index: int) -> bool:
        w = tabs.widget(index)
        return isinstance(w, QMainWindow) and self.close_document(w)

    def close_current_tab(self) -> bool:
        """«Закрыть вкладку» (Ctrl+W): активный документ."""
        return self._active is not None and self.close_document(self._active)

    def close_all_tabs(self) -> bool:
        """Закрыть все документы; ``False`` — закрытие отменено на одном из них (он
        показывается)."""
        for child in list(self.documents()):
            if self.is_modified(child):
                self.activate_document(child)
            if not self.close_document(child):
                return False
        return True

    # --- недавние файлы -----------------------------------------------------------------------
    def recent_files(self) -> list[str]:
        """Недавние файлы и библиотеки (новые — первыми)."""
        return list(self._recent)

    def add_recent_file(self, path: str | PathLike[str]) -> None:
        s = str(_abs(path))
        self._recent = [s, *(r for r in self._recent if r != s)][:MAX_RECENT]
        self._settings.setValue("workspace/recent", list(self._recent))
        self._rebuild_recent()

    def clear_recent_files(self) -> None:
        self._recent = []
        self._settings.setValue("workspace/recent", [])
        self._rebuild_recent()

    def open_recent(self, path: str) -> bool:
        """Открыть недавний путь; исчезнувший убирается из списка."""
        p = _abs(path)
        if not p.exists():
            self._recent = [r for r in self._recent if r != str(p)]
            self._settings.setValue("workspace/recent", list(self._recent))
            self._rebuild_recent()
            self.show_error("Недавние файлы", f"Файл или каталог не найден:\n{p}\n\n"
                                              f"Он убран из списка недавних.")
            return False
        return self.open_path(p)

    def recent_actions(self) -> list[QAction]:
        """Пункты недавних файлов в меню «Файл → Недавние файлы»."""
        return [a for a in self.menu_recent.actions() if a.data()]

    def _rebuild_recent(self) -> None:
        menu = self.menu_recent
        menu.clear()
        for i, s in enumerate(self._recent, 1):
            name = Path(s).name.replace("&", "&&")
            kind = file_kind(s) or "footprint"
            act = menu.addAction(make_icon(kind, self._theme, checked_accent=False,
                                           sizes=(16, 24)),
                                 f"&{i} {name}" if i < 10 else f"{i} {name}")
            act.setData(s)
            act.setToolTip(s)
            act.setStatusTip(s)
            act.triggered.connect(lambda _c=False, path=s: self.open_recent(path))
        if self._recent:
            menu.addSeparator()
        menu.addAction(self.act_clear_recent)
        self.act_clear_recent.setEnabled(bool(self._recent))
        self.start_page.set_recent(self._recent)

    def _remember(self, path: Path, directory: Path | None = None) -> None:
        self.add_recent_file(path)
        self._last_dir = str(directory or (path if path.is_dir() else path.parent))
        self._settings.setValue("workspace/last_dir", self._last_dir)

    def _store_libraries(self) -> None:
        self._settings.setValue("workspace/libraries",
                                [str(p) for p in self.library_tree.paths()])

    # --- настройки ----------------------------------------------------------------------------
    def save_settings(self) -> None:
        """Записать геометрию окна, режим, недавние, библиотеки и тему."""
        s = self._settings
        s.setValue("workspace/geometry", self.saveGeometry())
        s.setValue("workspace/mode", self._mode)
        s.setValue("workspace/recent", list(self._recent))
        s.setValue("workspace/theme", self._theme)
        s.setValue("workspace/last_dir", self._last_dir)
        self._store_libraries()
        s.sync()

    def restore_settings(self) -> None:
        """Прочитать настройки окна; недопустимые значения пропускаются."""
        s = self._settings
        geometry = s.value("workspace/geometry")
        if geometry:
            try:
                self.restoreGeometry(geometry)
            except TypeError:
                pass
        mode = str(s.value("workspace/mode") or "start")
        self._mode = mode if mode in MODES else "start"
        self._recent = _to_list(s.value("workspace/recent"))[:MAX_RECENT]
        self._last_dir = str(s.value("workspace/last_dir") or "")
        for entry in _to_list(s.value("workspace/libraries")):
            p = Path(entry)
            try:
                if p.exists():
                    self.library_tree.add_path(p)
            except (OSError, ValueError):
                pass

    # --- события ------------------------------------------------------------------------------
    @staticmethod
    def _dropped_paths(mime: QMimeData | None) -> list[Path]:
        if mime is None or not mime.hasUrls():
            return []
        return [_abs(u.toLocalFile()) for u in mime.urls()
                if u.isLocalFile() and Path(u.toLocalFile()).exists()]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 — переопределение Qt
        if self._dropped_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 — переопределение Qt
        """Перетаскивание файлов: каждый открывается по своему виду (после завершения
        перетаскивания — вопросы и сообщения модальны)."""
        paths = self._dropped_paths(event.mimeData())
        if not paths:
            super().dropEvent(event)
            return
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.open_paths(paths))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 — переопределение Qt
        """Закрытие окна: документы закрываются по очереди (несохранённые — с вопросом);
        отмена на любом из них отменяет закрытие окна. Настройки записываются."""
        mode = self._mode
        self.save_settings()
        if not self.close_all_tabs():
            event.ignore()
            return
        self._settings.setValue("workspace/mode", mode)
        self._settings.sync()
        event.accept()


# ---------------------------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------------------------

_USAGE = """\
использование: python -m kicadfp.gui.workspace [ПУТЬ …]  (или: kicadfp gui [ПУТЬ])

Единое окно kicadfp: редактор плат, редактор корпусов и библиотеки.

  ПУТЬ   плата (.brd, .kicad_pcb), корпус (.kicad_mod, .mod) или каталог библиотеки .pretty

Тема оформления: переменная окружения KICADFP_THEME=dark|light|auto (по умолчанию — тёмная
или выбранная в меню «Окно → Тема оформления»).
"""


def main(argv: Sequence[str] | None = None) -> int:
    """Запустить единое окно: ``argv`` — пути (без имени программы) и ключи Qt."""
    args = [os.fspath(a) for a in (sys.argv[1:] if argv is None else argv)]
    if any(a in ("-h", "--help") for a in args):
        print(_USAGE, end="")
        return 0
    from .app import create_app
    prog = sys.argv[0] if sys.argv and sys.argv[0] else "kicadfp"
    created = QApplication.instance() is None
    app = create_app([prog, *args])
    remaining = list(app.arguments()[1:]) if created else list(args)
    paths = []
    for a in args:
        if a in remaining:
            remaining.remove(a)
            paths.append(a)
    win = WorkspaceWindow(apply_theme_to_app=True)
    win.show()
    for p in paths:
        if not Path(p).exists():
            print(f"ошибка: {p}: файл или каталог не найден", file=sys.stderr)
            continue
        win.open_path(p)
    return int(app.exec() or 0)


if __name__ == "__main__":
    raise SystemExit(main())
