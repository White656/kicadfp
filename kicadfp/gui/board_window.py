"""Окно редактора плат: :class:`BoardWindow` (``QMainWindow``) — этап 2 kicadfp.

Порт интерфейса JS-редактора плат (``kicad-2011-gen/editor``) на ядро :mod:`kicadfp.board`.
Центр — канва :class:`~kicadfp.gui.board_canvas.BoardCanvas`; справа док-панели «Плата и
выделение» (сведения о плате, свойства выделенного объекта), «Классы цепей» (таблица с
правкой ширины, зазора, переходов) и «Проверка (DRC)» (список замечаний, щелчок центрирует
вид). Меню: «Файл», «Правка», «Размещение», «Трассировка», «Плата», «Проверка», «Вид».
Панель инструментов: инструменты «Выбор»/«Дорожка»/«Контур», слой Front/Back, сетка, флажок
«45°». Строка состояния: координаты курсора (мм), слой, подсказка.

Модель меняется только через документ (:class:`~kicadfp.gui.board_document.BoardDocument`):
перед каждым действием делается снимок для отмены (``push_undo``), после — ``touch``.
Закрытие окна с несохранёнными изменениями спрашивает «Сохранить / Не сохранять / Отмена».

Вопросы и диалоги — подменяемые атрибуты-функции, как в главном окне (:attr:`exec_dialog`,
:attr:`ask_open_file`, :attr:`ask_save_file`, :attr:`ask_directory`,
:attr:`ask_save_changes`, :attr:`show_error`) — тесты обходятся без модальных окон.

Запуск: ``kicadfp board [ФАЙЛ]`` или ``python -m kicadfp.gui.board_window [ФАЙЛ]``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from os import PathLike
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QCursor
from PySide6.QtGui import (QAction, QActionGroup, QCloseEvent, QDragEnterEvent, QDropEvent,
                           QKeySequence)
from PySide6.QtWidgets import (QToolTip, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDockWidget, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QHeaderView, QLabel, QListWidget, QMainWindow, QMessageBox, QPushButton,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QToolBar,
                               QVBoxLayout, QWidget)

from .. import board as kb
from ..board import model as bm
from .app import app_icon
from .board_canvas import GRID_STEPS, OUTLINE_GRID, BoardCanvas
from .board_document import BoardDocument, Sel
from .placement_panel import PlacementPanel

__all__ = ["BoardWindow", "SelectionPanel", "NetClassTable", "RectOutlineDialog", "BOARD_FILTER",
           "main"]

BOARD_FILTER = "Платы KiCad (*.brd *.kicad_pcb);;Все файлы (*)"
_OK, _BAD = "#3fae4f", "#d83a3a"
_STATUS_MS = 5000


def _fmt(v: float, nd: int = 3) -> str:
    return f"{round(v, nd):g}"


def _nice(v: float) -> float:
    """Значение для таблицы: 0.50038 -> 0.5 (класс из файла в IU округлён)."""
    r2 = round(v, 2)
    return r2 if abs(v - r2) < 0.003 else round(v, 3)


def _spin(lo: float, hi: float, step: float, decimals: int = 3) -> QDoubleSpinBox:
    sp = QDoubleSpinBox()
    sp.setRange(lo, hi)
    sp.setSingleStep(step)
    sp.setDecimals(decimals)
    sp.setKeyboardTracking(False)
    return sp


# ---------------------------------------------------------------------------------------------
# Диалог «Контур: прямоугольник»
# ---------------------------------------------------------------------------------------------

class RectOutlineDialog(QDialog):
    """Размеры прямоугольного контура платы, мм; угол — текущее начало платы."""

    def __init__(self, width: float = 100.0, height: float = 80.0,
                 origin: tuple[float, float] = (0.0, 0.0), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Контур платы: прямоугольник")
        self._origin = origin
        form = QFormLayout()
        self.width_spin = _spin(1.0, 2000.0, 1.0, 2)
        self.height_spin = _spin(1.0, 2000.0, 1.0, 2)
        self.width_spin.setValue(width)
        self.height_spin.setValue(height)
        form.addRow("Ширина, мм:", self.width_spin)
        form.addRow("Высота, мм:", self.height_spin)
        form.addRow("Левый верхний угол:", QLabel(f"X {_fmt(origin[0])}, Y {_fmt(origin[1])} мм"))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Ok).setText("Создать")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(box)

    @property
    def origin(self) -> tuple[float, float]:
        return self._origin

    def size_mm(self) -> tuple[float, float]:
        return self.width_spin.value(), self.height_spin.value()

    def set_size(self, width: float, height: float) -> None:
        self.width_spin.setValue(width)
        self.height_spin.setValue(height)


# ---------------------------------------------------------------------------------------------
# Панель свойств выделенного объекта
# ---------------------------------------------------------------------------------------------

class SelectionPanel(QWidget):
    """Свойства выделенного объекта: корпус (X, Y, угол, блокировка), дорожка (ширина),
    переход, элемент контура. Поля правки (``fp_x``, ``fp_y``, ``fp_angle``, ``fp_locked``,
    ``tr_width``) шлют свои сигналы; :meth:`refresh` обновляет их без сигналов."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.stack = QStackedWidget(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

        self.page_none = QLabel("—")
        self.stack.addWidget(self.page_none)

        # корпус
        self.page_fp = QWidget()
        f = QFormLayout(self.page_fp)
        f.setContentsMargins(0, 0, 0, 0)
        self.fp_ref, self.fp_value, self.fp_lib = QLabel(), QLabel(), QLabel()
        self.fp_side, self.fp_pad = QLabel(), QLabel()
        self.fp_x, self.fp_y = _spin(-10000, 10000, 0.25), _spin(-10000, 10000, 0.25)
        self.fp_angle = _spin(0, 360, 90, 2)
        self.fp_locked = QCheckBox("Заблокирован (L)")
        self.fp_rotate = QPushButton("Повернуть (R)")
        for label, w in (("Обозначение", self.fp_ref), ("Номинал", self.fp_value),
                         ("Корпус", self.fp_lib), ("X, мм", self.fp_x), ("Y, мм", self.fp_y),
                         ("Угол, °", self.fp_angle), ("Сторона", self.fp_side),
                         ("Площадка", self.fp_pad)):
            f.addRow(label + ":", w)
        row = QHBoxLayout()
        row.addWidget(self.fp_locked)
        row.addWidget(self.fp_rotate)
        f.addRow(row)
        self.stack.addWidget(self.page_fp)

        # дорожка
        self.page_track = QWidget()
        f = QFormLayout(self.page_track)
        f.setContentsMargins(0, 0, 0, 0)
        self.tr_net, self.tr_layer, self.tr_len = QLabel(), QLabel(), QLabel()
        self.tr_width = _spin(0.01, 50, 0.05)
        self.tr_delete = QPushButton("Удалить (Del)")
        for label, w in (("Объект", QLabel("Дорожка")), ("Цепь", self.tr_net),
                         ("Слой", self.tr_layer), ("Ширина, мм", self.tr_width),
                         ("Длина, мм", self.tr_len)):
            f.addRow(label + ":", w)
        f.addRow(self.tr_delete)
        self.stack.addWidget(self.page_track)

        # переход
        self.page_via = QWidget()
        f = QFormLayout(self.page_via)
        f.setContentsMargins(0, 0, 0, 0)
        self.via_net, self.via_dia, self.via_drill = QLabel(), QLabel(), QLabel()
        self.via_delete = QPushButton("Удалить (Del)")
        for label, w in (("Объект", QLabel("Переход")), ("Цепь", self.via_net),
                         ("Диаметр, мм", self.via_dia), ("Сверло, мм", self.via_drill)):
            f.addRow(label + ":", w)
        f.addRow(self.via_delete)
        self.stack.addWidget(self.page_via)

        # контур
        self.page_edge = QWidget()
        f = QFormLayout(self.page_edge)
        f.setContentsMargins(0, 0, 0, 0)
        self.edge_info, self.edge_width = QLabel(), QLabel()
        self.edge_delete = QPushButton("Удалить (Del)")
        f.addRow("Объект:", QLabel("Элемент контура"))
        f.addRow("Вид:", self.edge_info)
        f.addRow("Ширина, мм:", self.edge_width)
        f.addRow(self.edge_delete)
        self.stack.addWidget(self.page_edge)

    def refresh(self, sel: Sel | None, board: kb.Board | None) -> None:
        """Показать свойства ``sel`` (значения полей ставятся без сигналов)."""
        widgets = (self.fp_x, self.fp_y, self.fp_angle, self.fp_locked, self.tr_width)
        for w in widgets:
            w.blockSignals(True)
        try:
            self._fill(sel, board)
        finally:
            for w in widgets:
                w.blockSignals(False)

    def _fill(self, sel: Sel | None, board: kb.Board | None) -> None:
        if sel is None or board is None:
            self.stack.setCurrentWidget(self.page_none)
            return
        o = sel.obj
        if sel.kind == "fp":
            self.stack.setCurrentWidget(self.page_fp)
            self.fp_ref.setText(o.ref)
            self.fp_value.setText(o.value)
            self.fp_lib.setText(o.lib)
            self.fp_x.setValue(o.x)
            self.fp_y.setValue(o.y)
            self.fp_angle.setValue(o.rot % 360)
            self.fp_side.setText("Back" if o.side == "B" else "Front")
            self.fp_locked.setChecked(bool(o.locked))
            self.fp_pad.setText(f"{sel.pad.num} · {board.net_name(sel.pad.net) or 'не подключена'}"
                                if sel.pad is not None else "—")
        elif sel.kind == "track":
            self.stack.setCurrentWidget(self.page_track)
            self.tr_net.setText(board.net_name(o.net) or "—")
            self.tr_layer.setText({"F": "Front", "B": "Back"}.get(o.layer, o.layer))
            self.tr_width.setValue(o.w)
            self.tr_len.setText(_fmt(sum(bm.dist(a, b) for a, b in bm.track_pieces(o))))
        elif sel.kind == "via":
            self.stack.setCurrentWidget(self.page_via)
            self.via_net.setText(board.net_name(o.net) or "—")
            self.via_dia.setText(_fmt(o.dia))
            self.via_drill.setText(_fmt(board.via_drill(o)))
        else:
            self.stack.setCurrentWidget(self.page_edge)
            self.edge_info.setText({"line": "линия", "arc": "дуга", "circle": "окружность",
                                    "rect": "прямоугольник", "poly": "многоугольник"}.get(o.type, o.type))
            self.edge_width.setText(_fmt(o.w))


# ---------------------------------------------------------------------------------------------
# Таблица классов цепей
# ---------------------------------------------------------------------------------------------

class NetClassTable(QTableWidget):
    """Классы цепей: ширина дорожки, зазор, диаметр перехода и сверла (правятся в ячейках)."""

    COLUMNS = ("Класс", "Дорожка", "Зазор", "Переход", "Сверло")
    FIELDS = (None, "width", "clearance", "via_dia", "via_drill")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, len(self.COLUMNS), parent)
        self.setHorizontalHeaderLabels(list(self.COLUMNS))
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        #: ``edited(индекс класса, поле, значение)`` — подменяется окном.
        self.on_edited: Callable[[int, str, float], None] | None = None
        self.itemChanged.connect(self._item_changed)

    def refresh(self, board: kb.Board | None) -> None:
        self.blockSignals(True)
        try:
            classes = board.classes if board else []
            self.setRowCount(len(classes))
            for r, c in enumerate(classes):
                name = QTableWidgetItem(c.name)
                name.setFlags(Qt.ItemFlag.ItemIsEnabled)
                names = "остальные цепи" if c.name == "Default" else ", ".join(c.nets) or "—"
                name.setToolTip(names)
                self.setItem(r, 0, name)
                for col, field in enumerate(self.FIELDS[1:], 1):
                    it = QTableWidgetItem(_fmt(_nice(getattr(c, field))))
                    it.setToolTip(names)
                    self.setItem(r, col, it)
        finally:
            self.blockSignals(False)

    def set_value(self, row: int, field: str, value: float) -> None:
        """Записать значение в ячейку (как ввод пользователя)."""
        self.item(row, self.FIELDS.index(field)).setText(_fmt(value))

    def _item_changed(self, item: QTableWidgetItem) -> None:
        field = self.FIELDS[item.column()]
        if field is None or self.on_edited is None:
            return
        try:
            value = float(item.text().replace(",", "."))
        except ValueError:
            value = -1.0
        self.on_edited(item.row(), field, value)


# ---------------------------------------------------------------------------------------------
# Главное окно
# ---------------------------------------------------------------------------------------------

class BoardWindow(QMainWindow):
    """Окно редактора плат."""

    def __init__(self, document: BoardDocument | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("kicadfp_board_window")
        self._doc = document if document is not None else BoardDocument(self)
        self._grid_before_outline: float | None = None

        #: Показ модального диалога: ``exec_dialog(диалог) -> bool`` (принят ли).
        self.exec_dialog: Callable[[QDialog], bool] = lambda d: d.exec() == QDialog.DialogCode.Accepted
        #: ``ask_open_file(заголовок, фильтр) -> путь | None``.
        self.ask_open_file: Callable[[str, str], str | None] = self._ask_open_file
        #: ``ask_save_file(заголовок, фильтр, путь) -> путь | None``.
        self.ask_save_file: Callable[[str, str, str], str | None] = self._ask_save_file
        #: ``ask_directory(заголовок) -> путь | None``.
        self.ask_directory: Callable[[str], str | None] = self._ask_directory
        #: ``ask_save_changes() -> 'save' | 'discard' | 'cancel'``.
        self.ask_save_changes: Callable[[], str] = self._ask_save_changes
        #: ``show_error(заголовок, текст)``.
        self.show_error: Callable[[str, str], None] = lambda t, m: QMessageBox.critical(self, t, m)

        self.setWindowIcon(app_icon())
        self.setAcceptDrops(True)
        self.canvas = BoardCanvas(self._doc, self)
        self.setCentralWidget(self.canvas)
        self._create_docks()
        self._create_actions()
        self._create_placement_dock()
        self._create_menus()
        self._create_toolbar()
        self._create_status_bar()
        self._connect()
        self.resize(1400, 850)
        self._refresh_all()
        self._update_title()
        self.canvas.setFocus()

    # --- свойства -----------------------------------------------------------------------------
    @property
    def document(self) -> BoardDocument:
        return self._doc

    @property
    def board(self) -> kb.Board | None:
        return self._doc.board

    # --- построение ---------------------------------------------------------------------------
    def _create_docks(self) -> None:
        def dock(title: str, name: str, widget: QWidget) -> QDockWidget:
            d = QDockWidget(title, self)
            d.setObjectName(name)
            d.setWidget(widget)
            d.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
            self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, d)
            return d

        info = QWidget()
        lay = QVBoxLayout(info)
        form = QFormLayout()
        self.info_labels: dict[str, QLabel] = {}
        for key, title in (("file", "Файл"), ("format", "Формат"), ("fps", "Корпусов"),
                           ("nets", "Цепей"), ("items", "Дорожек / переходов"),
                           ("unrouted", "Не разведено")):
            lbl = QLabel("—")
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.info_labels[key] = lbl
            form.addRow(title + ":", lbl)
        lay.addLayout(form)
        lay.addWidget(QLabel("<b>Выделено</b>"))
        self.selection_panel = SelectionPanel()
        lay.addWidget(self.selection_panel)
        lay.addStretch(1)
        self.dock_info = dock("Плата и выделение", "dock_board_info", info)

        self.class_table = NetClassTable()
        self.dock_classes = dock("Классы цепей", "dock_net_classes", self.class_table)

        drc_box = QWidget()
        lay = QVBoxLayout(drc_box)
        self.drc_status = QLabel("не запускалась")
        self.drc_list = QListWidget()
        lay.addWidget(self.drc_status)
        lay.addWidget(self.drc_list)
        self.dock_drc = dock("Проверка (DRC)", "dock_drc", drc_box)
        docks = [self.dock_info, self.dock_classes, self.dock_drc]
        self.resizeDocks(docks, [330, 150, 200], Qt.Orientation.Vertical)
        self.resizeDocks(docks, [400] * 3, Qt.Orientation.Horizontal)

    def _act(self, text: str, slot: Callable[[], Any], shortcut: Any = None, tip: str = "",
             checkable: bool = False, hint_key: str = "") -> QAction:
        """Действие окна. Клавиши, которые обрабатывает канва (R, L, Del …), только
        показываются в меню (``hint_key``)."""
        act = QAction(text + (f"\t{hint_key}" if hint_key else ""), self)
        if shortcut is not None:
            act.setShortcuts([QKeySequence(s) for s in
                              (shortcut if isinstance(shortcut, (list, tuple)) else [shortcut])])
        if tip:
            act.setStatusTip(tip)
            act.setToolTip(tip)
        if checkable:
            act.setCheckable(True)
        else:
            act.triggered.connect(lambda _c=False, f=slot: f())
        return act

    def _create_actions(self) -> None:
        a = self._act
        self.act_open = a("Открыть плату…", self.open_board_interactive, "Ctrl+O",
                          "Открыть .brd или .kicad_pcb")
        self.act_save = a("Сохранить", self.save, "Ctrl+S", "Записать плату в файл")
        self.act_save_as = a("Сохранить как…", self.save_as_interactive, "Ctrl+Shift+S")
        self.act_gerber = a("Экспорт Gerber и сверловки…", self.export_gerbers_interactive,
                            tip="Записать Gerber-слои и Excellon в выбранную папку")
        self.act_fp_editor = a("Редактор корпусов…", self.open_footprint_editor, "Ctrl+E",
                               "Открыть окно редактора посадочных мест (этап 1)")
        self.act_close = a("Закрыть", self.close, "Ctrl+W", "Закрыть окно редактора")
        self.act_undo = a("Отменить", self.undo, "Ctrl+Z")
        self.act_redo = a("Повторить", self.redo, ["Ctrl+Shift+Z", "Ctrl+Y"])
        self.act_delete = a("Удалить", self.delete_selected, hint_key="Del",
                            tip="Удалить дорожку, переход или элемент контура")
        self.act_rotate = a("Повернуть на 90°", self.rotate_selected, hint_key="R")
        self.act_lock = a("Заблокировать / разблокировать", self.toggle_lock, hint_key="L")
        self.act_move_all = a("Переместить все модули", self.move_all_outside,
                              tip="Вынести все корпуса за контур платы рядами")
        self.act_autoplace = a("Авторазместить все модули", self.autoplace_all,
                               tip="Расставить корпуса внутри контура платы")
        self.act_route_tool = a("Дорожка", lambda: self.canvas.set_tool("route"), hint_key="X",
                                tip="Провести дорожку вручную")
        self.act_via = a("Переход", self.place_via, hint_key="V",
                         tip="Поставить переход и сменить слой (во время трассировки)")
        self.act_auto = a("Автотрассировка без Power", lambda: self.autoroute(("Power",)),
                          "Ctrl+R", "Развести все цепи, кроме класса Power (Ctrl+R)")
        self.act_auto_all = a("Автотрассировка всего", lambda: self.autoroute(()),
                              "Ctrl+Shift+R", "Развести все цепи (Ctrl+Shift+R)")
        self.act_clear_tracks = a("Удалить все дорожки", self.clear_tracks,
                                  tip="Удалить все дорожки и переходы (можно отменить)")
        self.act_outline_rect = a("Контур: прямоугольник…", self.outline_rect_interactive,
                                  tip="Создать прямоугольный контур платы")
        self.act_outline_line = a("Линия контура", lambda: self.canvas.set_tool("outline"),
                                  tip="Рисовать контур щелчками по сетке, Esc — закончить")
        self.act_drc = a("Проверка правил (DRC)", self.run_drc, "F7")
        self.act_fit = a("Вписать плату", self.canvas.fit, hint_key="Home")

        # инструменты и слои — взаимоисключающие группы
        self.tool_group = QActionGroup(self)
        self.tool_actions: dict[str, QAction] = {}
        for key, text, tip in (("select", "Выбор", "Выбор и перемещение (S / Esc)"),
                               ("route", "Дорожка", "Провести дорожку (X)"),
                               ("outline", "Контур", "Линия контура (сетка 10 мм)")):
            act = QAction(text, self)
            act.setCheckable(True)
            act.setToolTip(tip)
            act.setStatusTip(tip)
            act.setChecked(key == "select")
            act.triggered.connect(lambda _c=False, k=key: self.canvas.set_tool(k))
            self.tool_group.addAction(act)
            self.tool_actions[key] = act
        self.layer_group = QActionGroup(self)
        self.layer_actions: dict[str, QAction] = {}
        for key, text in (("F", "Front"), ("B", "Back")):
            act = QAction(text, self)
            act.setCheckable(True)
            act.setChecked(key == "F")
            act.setToolTip(f"Слой {text} ({'PgUp' if key == 'F' else 'PgDn'})")
            act.triggered.connect(lambda _c=False, k=key: self.canvas.set_layer(k))
            self.layer_group.addAction(act)
            self.layer_actions[key] = act
        self.view_actions: dict[str, QAction] = {}
        for key, text in (("F", "Слой Front"), ("B", "Слой Back"), ("silk", "Шелкография"),
                          ("rats", "Связи"), ("ref", "Надписи")):
            act = QAction(text, self)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda on, k=key: self.canvas.set_visible(k, on))
            self.view_actions[key] = act

    def open_footprint_editor(self) -> QMainWindow:
        """«Редактор корпусов…»: показать главное окно редактора посадочных мест
        (открытое ранее — поднять, иначе создать новое) и вернуть его."""
        from .mainwindow import MainWindow
        win = getattr(self, "_fp_window", None)
        if win is None or not win.isVisible():
            win = self._fp_window = MainWindow()
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def _create_menus(self) -> None:
        mb = self.menuBar()
        m = self.menu_file = mb.addMenu("&Файл")
        m.addActions([self.act_open, self.act_save, self.act_save_as])
        m.addSeparator()
        m.addAction(self.act_gerber)
        m.addSeparator()
        m.addAction(self.act_fp_editor)
        m.addSeparator()
        m.addAction(self.act_close)
        m = self.menu_edit = mb.addMenu("&Правка")
        m.addActions([self.act_undo, self.act_redo])
        m.addSeparator()
        m.addAction(self.act_delete)
        m = self.menu_place = mb.addMenu("Р&азмещение")
        m.addActions([self.act_move_all, self.act_autoplace])
        m.addSeparator()
        m.addAction(self.act_conn_place)
        m.addSeparator()
        m.addActions([self.act_rotate, self.act_lock])
        m = self.menu_route = mb.addMenu("&Трассировка")
        m.addActions([self.act_route_tool, self.act_via])
        m.addSeparator()
        m.addActions([self.act_auto, self.act_auto_all, self.act_clear_tracks])
        m = self.menu_board = mb.addMenu("П&лата")
        m.addActions([self.act_outline_rect, self.act_outline_line])
        m = self.menu_check = mb.addMenu("П&роверка")
        m.addAction(self.act_drc)
        m = self.menu_view = mb.addMenu("&Вид")
        m.addActions(list(self.view_actions.values()))
        m.addSeparator()
        m.addAction(self.act_fit)
        m.addSeparator()
        for d in (self.dock_info, self.dock_classes, self.dock_drc, self.dock_placement):
            m.addAction(d.toggleViewAction())

    def _create_placement_dock(self) -> None:
        """Док «Размещение по связности» (скрыт до команды меню) и действие
        «Размещение → Размещение по связности…»."""
        panel = self.placement_panel = PlacementPanel(self._doc, self.canvas)
        panel.ask_save_file = lambda t, f, s: self.ask_save_file(t, f, s)
        panel.show_error = lambda t, m: self.show_error(t, m)
        #: Постоянная надпись строки состояния: «Шаг k/n, элемент …, L = …, суммарная длина …».
        self.placement_label = QLabel("")
        self.placement_label.setVisible(False)
        self.statusBar().addPermanentWidget(self.placement_label)
        panel.status_changed.connect(self._on_placement_status)
        d = self.dock_placement = QDockWidget("Размещение по связности", self)
        d.setObjectName("dock_conn_placement")
        d.setWidget(panel)
        d.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, d)
        d.hide()
        self.act_conn_place = self._act("Размещение по связности…", self.show_conn_placement,
                                        tip="Пошаговое размещение по связности: правила 3.3.1–3.3.6, "
                                            "матрица R, тепловая карта L")

    def _on_placement_status(self, text: str) -> None:
        self.placement_label.setText(text)
        self.placement_label.setVisible(bool(text))

    def show_conn_placement(self) -> PlacementPanel:
        """Показать док «Размещение по связности» и вернуть панель."""
        self.dock_placement.show()
        self.dock_placement.raise_()
        self.resizeDocks([self.dock_placement], [440], Qt.Orientation.Horizontal)
        return self.placement_panel

    def _create_toolbar(self) -> None:
        tb = self.toolbar = QToolBar("Панель инструментов", self)
        tb.setObjectName("toolbar_board")
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        tb.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        tb.addActions([self.act_open, self.act_save, self.act_undo, self.act_redo])
        tb.addSeparator()
        tb.addActions(list(self.tool_actions.values()))
        tb.addSeparator()
        tb.addActions(list(self.layer_actions.values()))
        self.check45 = QCheckBox("45°")
        self.check45.setChecked(True)
        self.check45.setToolTip("Только 0/45/90° при трассировке")
        tb.addWidget(self.check45)
        tb.addWidget(QLabel(" Сетка "))
        self.grid_combo = QComboBox()
        for step in GRID_STEPS:
            self.grid_combo.addItem(f"{step:g}" + (" (50 mil)" if step == 1.27 else ""), step)
        self.grid_combo.setCurrentIndex(GRID_STEPS.index(self.canvas.grid))
        tb.addWidget(self.grid_combo)
        tb.addWidget(QLabel(" мм "))
        tb.addSeparator()
        # короткие кнопки тех же команд (длинные названия не помещаются в панель)
        self.toolbar_actions: list[QAction] = []
        for text, act in (("Автотрасс. (без Power)", self.act_auto), ("Автотрасс. всё", self.act_auto_all),
                          ("DRC", self.act_drc), ("Вписать", self.act_fit)):
            short = QAction(text, self)
            short.setToolTip(act.statusTip() or act.text().split("\t")[0])
            short.triggered.connect(lambda _c=False, a=act: a.trigger())
            tb.addAction(short)
            self.toolbar_actions.append(short)

    def _create_status_bar(self) -> None:
        sb = self.statusBar()
        self.coords_label = QLabel("X —  Y —")
        self.coords_label.setMinimumWidth(190)
        self.layer_label = QLabel("Слой: Front")
        self.hint_label = QLabel("")
        sb.addPermanentWidget(self.coords_label)
        sb.addPermanentWidget(self.layer_label)
        sb.addPermanentWidget(self.hint_label)  # без растяжения: иначе временные сообщения (итог автотрассировки) не видны

    def _connect(self) -> None:
        d, c = self._doc, self.canvas
        d.changed.connect(self._refresh_all)
        d.selection_changed.connect(lambda _s: self._refresh_selection())
        d.modified_changed.connect(lambda _m: self._update_title())
        d.drc_changed.connect(self._refresh_drc)
        d.loaded.connect(self._update_title)
        c.cursor_moved.connect(lambda x, y: self.coords_label.setText(
            f"X {_fmt(x)}  Y {_fmt(y)} мм"))
        c.hint_changed.connect(self.hint_label.setText)
        c.message.connect(self.status)
        c.layer_changed.connect(self._on_layer)
        c.tool_changed.connect(self._on_tool)
        c.grid_changed.connect(self._on_grid)
        c.command.connect(self._on_command)
        self.check45.toggled.connect(c.set_ortho45)
        self.grid_combo.currentIndexChanged.connect(
            lambda i: c.set_grid(self.grid_combo.itemData(i)))
        sp = self.selection_panel
        sp.fp_x.valueChanged.connect(lambda _v: self._pose_edited())
        sp.fp_y.valueChanged.connect(lambda _v: self._pose_edited())
        sp.fp_angle.valueChanged.connect(lambda _v: self._pose_edited())
        sp.fp_locked.toggled.connect(lambda _on: self.toggle_lock())
        sp.fp_rotate.clicked.connect(lambda _c=False: self.rotate_selected())
        sp.tr_width.valueChanged.connect(self._track_width_edited)
        for btn in (sp.tr_delete, sp.via_delete, sp.edge_delete):
            btn.clicked.connect(lambda _c=False: self.delete_selected())
        self.class_table.on_edited = self._class_edited
        self.drc_list.currentRowChanged.connect(self.show_drc_error)
        self.drc_list.itemClicked.connect(lambda it: self.show_drc_error(self.drc_list.row(it)))

    # --- сообщения и обновление ---------------------------------------------------------------
    def status(self, text: str, timeout: int = _STATUS_MS) -> None:
        self.statusBar().showMessage(text, timeout)

    def _update_title(self) -> None:
        d = self._doc
        self.setWindowTitle(f"{d.name}[*] — Редактор плат kicadfp" if d.board else "Редактор плат kicadfp")
        self.setWindowModified(d.is_modified)
        self._refresh_info()

    def _refresh_all(self) -> None:
        self._refresh_info()
        self._refresh_selection()
        self.class_table.refresh(self.board)
        self._refresh_drc()
        self._update_actions()

    def _refresh_info(self) -> None:
        b, d, L = self.board, self._doc, self.info_labels
        if b is None:
            for lbl in L.values():
                lbl.setText("—")
            return
        L["file"].setText(d.name + (" *" if d.is_modified else ""))
        L["format"].setText("pcbnew 2011 (.brd)" if b.format == "brd" else f".kicad_pcb v{b.version}")
        L["fps"].setText(str(len(b.footprints)))
        L["nets"].setText(str(max(0, len(b.nets) - 1)))
        L["items"].setText(f"{len(b.tracks)} / {len(b.vias)}")
        L["unrouted"].setText(f'<span style="color:{_BAD if d.unrouted else _OK}">{d.unrouted}</span>')

    def _refresh_selection(self) -> None:
        self.selection_panel.refresh(self._doc.selected, self.board)
        self._update_actions()

    def _refresh_drc(self) -> None:
        errs = self._doc.drc
        self.drc_list.blockSignals(True)
        self.drc_list.clear()
        if errs is None:
            self.drc_status.setText("не запускалась")
        elif not errs:
            self.drc_status.setText(f'<span style="color:{_OK}">ошибок нет</span>')
        else:
            self.drc_status.setText(f'<span style="color:{_BAD}">замечаний: {len(errs)}</span>')
            self.drc_list.addItems([e.msg for e in errs])
        self.drc_list.blockSignals(False)

    def _update_actions(self) -> None:
        d = self._doc
        has = d.board is not None
        sel = d.selected
        self.act_undo.setEnabled(d.can_undo)
        self.act_redo.setEnabled(d.can_redo)
        self.act_save.setEnabled(has)
        self.act_save_as.setEnabled(has)
        self.act_gerber.setEnabled(has)
        self.act_delete.setEnabled(bool(sel and sel.kind != "fp"))
        self.act_rotate.setEnabled(bool(sel and sel.kind == "fp"))
        self.act_lock.setEnabled(bool(sel and sel.kind == "fp"))
        for act in (self.act_move_all, self.act_autoplace, self.act_auto, self.act_auto_all,
                    self.act_clear_tracks, self.act_outline_rect, self.act_outline_line,
                    self.act_route_tool, self.act_via, self.act_drc, self.act_fit,
                    self.act_conn_place):
            act.setEnabled(has)

    def _on_layer(self, layer: str) -> None:
        self.layer_label.setText("Слой: " + ("Front" if layer == "F" else "Back"))
        self.layer_actions[layer].setChecked(True)

    def _on_tool(self, tool: str) -> None:
        self.tool_actions[tool].setChecked(True)
        if tool == "outline":
            if self.canvas.grid != OUTLINE_GRID:
                self._grid_before_outline = self.canvas.grid
                self.canvas.set_grid(OUTLINE_GRID)
        elif self._grid_before_outline is not None:
            if self.canvas.grid == OUTLINE_GRID:
                self.canvas.set_grid(self._grid_before_outline)
            self._grid_before_outline = None

    def _on_grid(self, step: float) -> None:
        i = self.grid_combo.findData(step)
        if i >= 0 and i != self.grid_combo.currentIndex():
            self.grid_combo.blockSignals(True)
            self.grid_combo.setCurrentIndex(i)
            self.grid_combo.blockSignals(False)

    def _on_command(self, name: str) -> None:
        {"delete": self.delete_selected, "rotate": self.rotate_selected, "lock": self.toggle_lock,
         "via": self.place_via, "tool_route": lambda: self.canvas.set_tool("route"),
         "tool_select": lambda: self.canvas.set_tool("select")}.get(name, lambda: None)()

    # --- вопросы пользователю (реализации по умолчанию) ---------------------------------------
    def _start_dir(self) -> str:
        return str(self._doc.path.parent) if self._doc.path else str(Path.home())

    def _ask_open_file(self, title: str, file_filter: str) -> str | None:
        path, _ = QFileDialog.getOpenFileName(self, title, self._start_dir(), file_filter)
        return path or None

    def _ask_save_file(self, title: str, file_filter: str, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, title, suggested, file_filter)
        return path or None

    def _ask_directory(self, title: str) -> str | None:
        path = QFileDialog.getExistingDirectory(self, title, self._start_dir())
        return path or None

    def _ask_save_changes(self) -> str:
        sb = QMessageBox.StandardButton
        box = QMessageBox(QMessageBox.Icon.Warning, "Несохранённые изменения",
                          f"Плата «{self._doc.name}» изменена. Сохранить изменения?",
                          sb.Save | sb.Discard | sb.Cancel, self)
        box.setDefaultButton(sb.Save)
        box.setEscapeButton(sb.Cancel)
        for b, text in ((sb.Save, "Сохранить"), (sb.Discard, "Не сохранять"), (sb.Cancel, "Отмена")):
            box.button(b).setText(text)
        box.exec()
        clicked = box.standardButton(box.clickedButton())
        box.deleteLater()
        return {sb.Save: "save", sb.Discard: "discard"}.get(clicked, "cancel")

    # --- файлы --------------------------------------------------------------------------------
    def confirm_discard(self) -> bool:
        """Можно ли отбросить изменения (спрашивает «Сохранить / Не сохранять / Отмена»)."""
        self.canvas.end_interaction()
        if not self._doc.is_modified:
            return True
        answer = self.ask_save_changes()
        if answer == "save":
            return self.save()
        return answer == "discard"

    def open_board(self, path: str | PathLike[str]) -> bool:
        """Открыть плату; при ошибке чтения показать сообщение и вернуть ``False``."""
        if self.board is not None and not self.confirm_discard():
            return False
        try:
            self._doc.open(path)
        except (OSError, ValueError) as e:
            self.show_error("Не удалось открыть плату", f"{path}: {e}")
            return False
        self.canvas.set_layer("F")
        b = self.board
        self.status(f"Открыто: {self._doc.name} ({'pcbnew 2011' if b.format == 'brd' else 'kicad_pcb v' + str(b.version)}), "
                    f"корпусов {len(b.footprints)}, цепей {max(0, len(b.nets) - 1)}")
        return True

    def open_board_interactive(self) -> bool:
        path = self.ask_open_file("Открыть плату", BOARD_FILTER)
        return bool(path) and self.open_board(path)

    def save(self) -> bool:
        """Сохранить в текущий файл (если пути нет — «Сохранить как…»)."""
        if self.board is None:
            return False
        if self._doc.path is None:
            return self.save_as_interactive()
        return self._write(None)

    def save_as(self, path: str | PathLike[str]) -> bool:
        return self.board is not None and self._write(path)

    def save_as_interactive(self) -> bool:
        if self.board is None:
            return False
        path = self.ask_save_file("Сохранить плату", BOARD_FILTER,
                                  str(self._doc.path or Path(self._start_dir()) / "board"))
        return bool(path) and self.save_as(path)

    def _write(self, path: str | PathLike[str] | None) -> bool:
        self.canvas.end_interaction()
        if path is not None and not Path(path).suffix:
            path = str(path) + (".brd" if self.board.format == "brd" else ".kicad_pcb")
        try:
            saved = self._doc.save(path)
        except (OSError, ValueError) as e:
            self.show_error("Не удалось сохранить плату", str(e))
            return False
        self._update_title()
        self.status(f"Сохранено: {saved}")
        return True

    def export_gerbers(self, out_dir: str | PathLike[str], basename: str | None = None) -> list[str]:
        """Записать Gerber-слои и Excellon-сверловку в ``out_dir``; вернуть пути файлов."""
        self.canvas.end_interaction()
        base = basename or (self._doc.path.stem if self._doc.path else "board")
        files = kb.export_gerbers(self.board, out_dir, base)
        self.status(f"Gerber и сверловка: записано файлов {len(files)} в {out_dir}")
        return files

    def export_gerbers_interactive(self) -> list[str]:
        if self.board is None:
            return []
        path = self.ask_directory("Папка для Gerber и сверловки")
        if not path:
            return []
        try:
            return self.export_gerbers(path)
        except (OSError, ValueError) as e:
            self.show_error("Не удалось выгрузить Gerber", str(e))
            return []

    # --- правка -------------------------------------------------------------------------------
    def undo(self) -> bool:
        self.canvas.end_interaction()
        return self._doc.undo()

    def redo(self) -> bool:
        self.canvas.end_interaction()
        return self._doc.redo()

    def delete_selected(self) -> bool:
        sel = self._doc.selected
        b = self.board
        if sel is None or b is None:
            return False
        if sel.kind == "fp":
            self.status("Удалять можно дорожки, переходы и элементы контура")
            return False
        self._doc.push_undo()
        # объекты выбранного ищем в копии модели по идентичности (в b — текущие)
        if sel.kind == "track":
            b.tracks[:] = [t for t in b.tracks if t is not sel.obj]
        elif sel.kind == "via":
            b.vias[:] = [v for v in b.vias if v is not sel.obj]
        else:
            kb.remove_edge(b, sel.obj)
        self._doc.select(None)
        self._doc.touch()
        return True

    def rotate_selected(self) -> bool:
        sel = self._doc.selected
        if sel is None or sel.kind != "fp":
            return False
        if sel.obj.locked:
            self.status(f"{sel.obj.ref} заблокирован")
            return False
        self._doc.push_undo()
        sel.obj.rotate(90)
        self._doc.touch()
        return True

    def toggle_lock(self) -> bool:
        sel = self._doc.selected
        if sel is None or sel.kind != "fp":
            return False
        self._doc.push_undo()
        sel.obj.locked = not sel.obj.locked
        self.status(f"{sel.obj.ref}: {'заблокирован' if sel.obj.locked else 'разблокирован'}")
        self._doc.touch()
        return True

    def set_footprint_pose(self, x: float, y: float, angle: float) -> bool:
        """Задать положение и угол выделенного корпуса (поля панели свойств)."""
        sel = self._doc.selected
        if sel is None or sel.kind != "fp":
            return False
        fp = sel.obj
        if fp.locked:
            self.status(f"{fp.ref} заблокирован")
            self._refresh_selection()
            return False
        d = (angle - fp.rot) % 360
        if abs(fp.x - x) < 1e-9 and abs(fp.y - y) < 1e-9 and (d < 1e-9 or d > 360 - 1e-9):
            return False
        self._doc.push_undo()
        fp.x, fp.y = self.board.snap_value(x), self.board.snap_value(y)
        if 1e-9 < d < 360 - 1e-9:
            fp.rotate(d)
        self._doc.touch()
        return True

    def _pose_edited(self) -> None:
        sp = self.selection_panel
        self.set_footprint_pose(sp.fp_x.value(), sp.fp_y.value(), sp.fp_angle.value())

    def set_track_width(self, width: float) -> bool:
        sel = self._doc.selected
        if sel is None or sel.kind != "track" or width <= 0 or abs(sel.obj.w - width) < 1e-9:
            return False
        self._doc.push_undo()
        sel.obj.w = width
        self._doc.touch()
        return True

    def _track_width_edited(self, value: float) -> None:
        self.set_track_width(value)

    def _class_edited(self, row: int, field: str, value: float) -> None:
        b = self.board
        if b is None or not 0 <= row < len(b.classes):
            return
        if value <= 0:
            self.status("Значение должно быть положительным числом")
            self.class_table.refresh(b)
            return
        if abs(getattr(b.classes[row], field) - value) < 1e-9:
            return
        self._doc.push_undo()
        setattr(b.classes[row], field, value)
        if b.format == "kicad_pcb" and b.version >= 20211014:
            self.status("Классы цепей KiCad 6+ хранятся в .kicad_pro: правка действует до закрытия", 8000)
        self._doc.touch()

    def place_via(self) -> bool:
        if self.canvas.route is None:
            self.status("Переход ставится во время трассировки (X, затем V)")
            return False
        return self.canvas.place_via()

    # --- размещение ---------------------------------------------------------------------------
    def move_all_outside(self) -> int:
        """«Переместить все модули»: вынести корпуса за контур; вернуть их число."""
        if self.board is None:
            return 0
        self.canvas.end_interaction()
        self._doc.push_undo()
        moved = kb.move_all_outside(self.board)
        if not moved:
            self._doc.cancel_undo()
            return 0
        self._doc.touch()
        self.canvas.fit()
        self.status(f"Корпусов перемещено: {len(moved)}")
        return len(moved)

    def autoplace_all(self) -> int:
        """«Авторазместить все модули» внутри контура; вернуть число не поместившихся."""
        if self.board is None:
            return 0
        self.canvas.end_interaction()
        self._doc.push_undo()
        try:
            outside = kb.autoplace(self.board)
        except ValueError as e:
            self._doc.cancel_undo(restore=True)
            self.show_error("Авторазмещение", str(e))
            return -1
        self._doc.touch()
        self.canvas.fit()
        self.status("Авторазмещение выполнено" + (f"; не поместилось корпусов: {len(outside)} (вынесены за контур)"
                                                  if outside else ""))
        return len(outside)

    # --- трассировка --------------------------------------------------------------------------
    def autoroute(self, skip: Sequence[str] = ("Power",)) -> Any:
        """Автотрассировка (``skip`` — классы цепей, которые пропускаются). Итог — в строке
        состояния и всплывающей подсказке; неразведённые связи подсвечиваются на канве."""
        if self.board is None:
            self.status("Автотрассировка: нет открытой платы")
            return None
        self.canvas.end_interaction()
        self.canvas.set_failed([])
        self._doc.push_undo()
        self.status("Автотрассировка…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            try:
                res = kb.autoroute(self.board, skip_classes=tuple(skip))
            except Exception as e:  # noqa: BLE001 — ошибка ядра не должна ронять окно
                self._doc.cancel_undo(restore=True)
                self.status(f"Автотрассировка: ошибка — {e}", 10000)
                self.show_error("Автотрассировка", str(e))
                return None
            if not res.ok:
                self._doc.cancel_undo()
            self._doc.touch(mark=res.ok > 0)
        finally:
            QApplication.restoreOverrideCursor()
        text = self.autoroute_summary(res, skip)
        self.last_autoroute_text = text
        self.canvas.set_failed(res.failed)
        self.status(text, 10000)
        if self.isVisible():
            QToolTip.showText(QCursor.pos(), text)
        return res

    def autoroute_summary(self, res: Any, skip: Sequence[str] = ()) -> str:
        """Текст итога автотрассировки: «разведено N из M, не удалось: …»."""
        if res.total == 0:
            return ("Автотрассировка: разводить нечего — все связи уже разведены"
                    + (f" (пропущены классы: {', '.join(skip)})" if skip else ""))
        text = f"Автотрассировка: разведено {res.ok} из {res.total}"
        if res.failed:
            b = self.board
            items = []
            for e in res.failed[:6]:
                name = (b.net_name(e.net) if b is not None else "") or f"цепь {e.net}"
                ends = " — ".join(r for r in (getattr(getattr(x, "item", None), "ref", "") or ""
                                              for x in (e.a, e.b)) if r)
                items.append(f"{name}" + (f" {ends}" if ends else "") + f" ({res.reason(e)})")
            more = f" и ещё {len(res.failed) - 6}" if len(res.failed) > 6 else ""
            text += ", не удалось: " + "; ".join(items) + more
        return text

    def clear_tracks(self) -> bool:
        b = self.board
        if b is None or not (b.tracks or b.vias):
            return False
        self.canvas.end_interaction()
        self._doc.push_undo()
        b.tracks.clear()
        b.vias.clear()
        self._doc.select(None)
        self._doc.touch()
        return True

    # --- контур -------------------------------------------------------------------------------
    def board_origin(self) -> tuple[float, float]:
        """Начало платы — левый верхний угол контура; без контура — (0, 0)."""
        eb = bm.edge_bbox(self.board) if self.board else None
        return (eb[0], eb[1]) if eb else (0.0, 0.0)

    def outline_rect(self, width: float, height: float) -> bool:
        """Заменить контур прямоугольником ``width``×``height`` мм с углом в начале платы."""
        b = self.board
        if b is None or width <= 0 or height <= 0:
            return False
        self.canvas.end_interaction()
        x0, y0 = self.board_origin()
        self._doc.push_undo()
        for e in list(b.edges):
            kb.remove_edge(b, e)
        kb.add_outline_rect(b, x0, y0, width, height)
        self._doc.select(None)
        self._doc.touch()
        self.canvas.fit()
        return True

    def outline_rect_interactive(self) -> bool:
        b = self.board
        if b is None:
            return False
        eb = bm.edge_bbox(b)
        w, h = (eb[2] - eb[0], eb[3] - eb[1]) if eb else (100.0, 80.0)
        dlg = RectOutlineDialog(round(w, 2) or 100.0, round(h, 2) or 80.0, self.board_origin(), self)
        if not self.exec_dialog(dlg):
            return False
        return self.outline_rect(*dlg.size_mm())

    # --- проверка -----------------------------------------------------------------------------
    def run_drc(self) -> list[kb.DrcError]:
        if self.board is None:
            return []
        self.canvas.end_interaction()
        errs = self._doc.run_drc()
        self.status(f"DRC: {len(errs)} замечаний" if errs else "DRC: ошибок нет")
        return errs

    def show_drc_error(self, index: int) -> None:
        """Центрировать вид на замечании DRC с номером ``index``."""
        errs = self._doc.drc
        if errs and 0 <= index < len(errs):
            self.canvas.center_on(errs[index].x, errs[index].y)
            self.status(errs[index].msg)

    # --- перетаскивание файлов, закрытие ------------------------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.open_board(url.toLocalFile())
                break

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.board is not None and not self.confirm_discard():
            event.ignore()
            return
        self.canvas.end_interaction()
        event.accept()


# ---------------------------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------------------------

_USAGE = """\
использование: python -m kicadfp.gui.board_window [ФАЙЛ]  (или: kicadfp board [ФАЙЛ])

Редактор плат KiCad: .brd (pcbnew 2011) и .kicad_pcb (KiCad 4-8).
"""


def main(argv: Sequence[str] | None = None) -> int:
    """Запустить редактор плат: ``[ФАЙЛ]`` — плата для открытия. Возвращает код выхода."""
    args = [os.fspath(a) for a in (sys.argv[1:] if argv is None else argv)]
    if any(a in ("-h", "--help") for a in args):
        print(_USAGE, end="")
        return 0
    from .app import create_app
    prog = sys.argv[0] if sys.argv and sys.argv[0] else "kicadfp-board"
    created = QApplication.instance() is None
    app = create_app([prog, *args])
    # Qt убрал из списка свои ключи (-platform, -style …): остальное — пути
    remaining = list(app.arguments()[1:]) if created else args
    paths = [a for a in args if a in remaining]
    win = BoardWindow()
    win.show()
    if paths:
        p = Path(paths[0])
        if not p.is_file():
            print(f"ошибка: {p}: файл не найден", file=sys.stderr)
        else:
            win.open_board(p)
    return int(app.exec() or 0)


if __name__ == "__main__":
    raise SystemExit(main())
