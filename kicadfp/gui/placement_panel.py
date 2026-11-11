"""Док-панель «Размещение по связности»: :class:`PlacementPanel` поверх
:mod:`kicadfp.board.conn_placement`.

Параметры: правило выбора элемента (формулы 3.3.1, 3.3.3–3.3.6), λ (целое ≥ −1), таблица
цепей (имя, ρ, ω, флажок «учитывать»; кнопка «Исключить питание»), сетка, метрика,
повороты, «по площадкам». Кнопки «Шаг», «До конца», «Сброс», «Протокол…» (.md или .csv).
Вкладки: «Матрица R» (refs × refs, ненулевые подсвечены), «Шаги» (журнал), «c_i»
(характеристики последнего шага, выбранный элемент выделен).

Сессия начинается с первого шага: исходная расстановка запоминается, алгоритм
(:class:`~kicadfp.board.conn_placement.ConnPlacer`) работает на рабочей копии платы, а
положения корпусов после каждого шага переносятся в плату документа одной операцией
отмены (``push_undo`` → перенос → ``touch``). «Сброс» возвращает исходную расстановку (тоже
с отменой) и завершает сессию. Пока идёт сессия, параметры заблокированы.

Отмена и повтор в документе подменяют плату снимком; панель узнаёт по положениям корпусов,
какому шагу сессии соответствует плата, и переигрывает алгоритм до него (алгоритм
детерминирован). Если расстановку изменили вручную — сессия прерывается.

Канва (:class:`~kicadfp.gui.board_canvas.BoardCanvas`) получает оверлей
:class:`~kicadfp.gui.board_canvas.PlacementOverlay`: рамки выбранного и размещённых
корпусов и тепловая карта стоимости L по кандидатам позиций (флажок «Тепловая карта L»).

Сигнал ``status_changed(текст)`` — строка «Шаг k/n, элемент DD1, L = …, суммарная длина …».
Диалоги — подменяемые атрибуты-функции :attr:`PlacementPanel.ask_save_file` и
:attr:`PlacementPanel.show_error` (тесты обходятся без модальных окон).
"""

from __future__ import annotations

import glob
from collections.abc import Callable
from os import PathLike
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPushButton, QSpinBox, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .. import board as kb
from ..board import conn_placement as cp
from .board_canvas import BoardCanvas, PlacementOverlay
from .board_document import BoardDocument

__all__ = ["PlacementPanel", "PROTOCOL_FILTER", "board_poses"]

PROTOCOL_FILTER = "Протокол Markdown (*.md);;Таблица CSV (*.csv)"
_HL = QColor(255, 165, 58, 90)          # ненулевые r_ij
_SEL = QColor(255, 165, 58, 150)        # выбранный элемент
_FAIL = QColor(216, 58, 58, 90)

Pose = tuple


def board_poses(board: kb.Board) -> tuple[Pose, ...]:
    """Положения всех корпусов: (x, y, угол, углы площадок, углы подписей)."""
    return tuple((fp.x, fp.y, fp.rot, tuple(p.rot for p in fp.pads), tuple(t.rot for t in fp.texts))
                 for fp in board.footprints)


def _apply_poses(board: kb.Board, poses: tuple[Pose, ...]) -> None:
    for fp, (x, y, rot, prs, trs) in zip(board.footprints, poses):
        fp.x, fp.y, fp.rot = x, y, rot
        for p, r in zip(fp.pads, prs):
            p.rot = r
        for t, r in zip(fp.texts, trs):
            t.rot = r


def _fmt(v: float | None, nd: int = 3) -> str:
    if v is None:
        return "—"
    return f"{round(v, nd):g}"


def _item(text: str, align: Qt.AlignmentFlag | None = None, editable: bool = False) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    flags = it.flags()
    if not editable:
        flags &= ~Qt.ItemFlag.ItemIsEditable
    it.setFlags(flags)
    if align is not None:
        it.setTextAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    return it


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(22)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    return t


class PlacementPanel(QWidget):
    """Панель пошагового размещения по связности для документа ``document``."""

    status_changed = Signal(str)

    def __init__(self, document: BoardDocument, canvas: BoardCanvas | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = document
        self.canvas = canvas
        #: ``ask_save_file(заголовок, фильтр, путь) -> путь | None``.
        self.ask_save_file: Callable[[str, str, str], str | None] = self._ask_save_file
        #: ``show_error(заголовок, текст)``.
        self.show_error: Callable[[str, str], None] = lambda t, m: QMessageBox.critical(self, t, m)

        self.placer: cp.ConnPlacer | None = None
        self._work: kb.Board | None = None
        #: Положения корпусов после k шагов: {k: положения} (``0`` — исходная расстановка).
        self._states: dict[int, tuple[Pose, ...]] = {}
        self._applying = False
        self._status = ""

        self._build()
        self.doc.changed.connect(self._on_doc_changed)
        self.doc.loaded.connect(self._on_loaded)
        self._on_loaded()

    # --- построение ---------------------------------------------------------------------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.rule_combo = QComboBox()
        for key, info in cp.RULES.items():
            self.rule_combo.addItem(f"({info.formula}) {info.name}", key)
            self.rule_combo.setItemData(self.rule_combo.count() - 1, info.expr,
                                        Qt.ItemDataRole.ToolTipRole)
        self.rule_combo.setCurrentIndex(list(cp.RULES).index("relative"))
        form.addRow("Правило:", self.rule_combo)
        self.rule_expr = QLabel()
        self.rule_expr.setStyleSheet("color: #8a93a3;")
        form.addRow("", self.rule_expr)

        row = QHBoxLayout()
        self.lam_spin = QSpinBox()
        self.lam_spin.setRange(-1, 99)
        self.lam_spin.setToolTip("Целый параметр λ ≥ −1 формулы 3.3.2: r_ij = Σ ((ρ_s + λ)/ρ_s)·ω_s")
        self.grid_spin = QDoubleSpinBox()
        self.grid_spin.setRange(0.05, 50.0)
        self.grid_spin.setDecimals(2)
        self.grid_spin.setSingleStep(0.25)
        self.grid_spin.setValue(1.27)
        self.grid_spin.setSuffix(" мм")
        self.grid_spin.setToolTip("Шаг сетки начала корпуса")
        row.addWidget(QLabel("λ"))
        row.addWidget(self.lam_spin)
        row.addSpacing(8)
        row.addWidget(QLabel("Сетка"))
        row.addWidget(self.grid_spin, 1)
        form.addRow(row)

        row = QHBoxLayout()
        self.metric_combo = QComboBox()
        for key, name in cp.METRICS.items():
            self.metric_combo.addItem(name.capitalize(), key)
        row.addWidget(QLabel("Метрика"))
        row.addWidget(self.metric_combo, 1)
        form.addRow(row)

        row = QHBoxLayout()
        self.rot_check = QCheckBox("Повороты")
        self.rot_check.setToolTip("Пробовать повороты 0/90/180/270° относительно исходной ориентации")
        self.pad_check = QCheckBox("По площадкам")
        self.pad_check.setToolTip("Длины между площадками общих цепей вместо центров корпусов")
        self.heat_check = QCheckBox("Тепловая карта L")
        self.heat_check.setChecked(True)
        self.heat_check.setToolTip("Показать на плате стоимость L кандидатов позиций последнего шага")
        for w in (self.rot_check, self.pad_check, self.heat_check):
            row.addWidget(w)
        row.addStretch(1)
        form.addRow(row)
        lay.addLayout(form)

        # цепи
        self.nets_table = _table(["Учитывать", "Цепь", "ρ", "ω"])
        self.nets_table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                        | QAbstractItemView.EditTrigger.EditKeyPressed
                                        | QAbstractItemView.EditTrigger.SelectedClicked)
        self.nets_table.setToolTip("ω — весовой коэффициент цепи (двойной щелчок — правка)")
        h = self.nets_table.horizontalHeader()
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.nets_table.setMinimumHeight(120)
        lay.addWidget(self.nets_table, 2)
        row = QHBoxLayout()
        self.power_button = QPushButton("Исключить питание")
        self.power_button.setToolTip("Снять флажки у цепей питания: " + ", ".join(cp.POWER_NET_PATTERNS))
        self.all_nets_button = QPushButton("Все цепи")
        row.addWidget(self.power_button)
        row.addWidget(self.all_nets_button)
        row.addStretch(1)
        lay.addLayout(row)

        # кнопки
        row = QHBoxLayout()
        self.step_button = QPushButton("Шаг")
        self.run_button = QPushButton("До конца")
        self.reset_button = QPushButton("Сброс")
        self.protocol_button = QPushButton("Протокол…")
        self.step_button.setToolTip("Выбрать и поставить очередной элемент")
        self.run_button.setToolTip("Разместить все оставшиеся элементы")
        self.reset_button.setToolTip("Вернуть исходную расстановку и завершить сессию")
        self.protocol_button.setToolTip("Сохранить протокол шагов (.md или .csv)")
        for b in (self.step_button, self.run_button, self.reset_button, self.protocol_button):
            row.addWidget(b)
        lay.addLayout(row)

        self.status_label = QLabel("—")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.status_label)

        # вкладки
        self.tabs = QTabWidget()
        self.matrix_table = _table([])
        self.steps_table = _table(["Шаг", "Элемент", "c_i", "X, мм", "Y, мм", "Угол", "L", "Причина"])
        sh = self.steps_table.horizontalHeader()
        for c in range(7):
            sh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.c_table = _table(["Элемент", "c_i", "Σ_E r_ij"])
        self.c_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.c_caption = QLabel("Шагов ещё не было.")
        self.c_caption.setWordWrap(True)
        c_box = QWidget()
        cl = QVBoxLayout(c_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self.c_caption)
        cl.addWidget(self.c_table)
        self.tabs.addTab(self.matrix_table, "Матрица R")
        self.tabs.addTab(self.steps_table, "Шаги")
        self.tabs.addTab(c_box, "c_i")
        lay.addWidget(self.tabs, 3)

        self._param_widgets: list[QWidget] = [
            self.rule_combo, self.lam_spin, self.grid_spin, self.metric_combo, self.rot_check,
            self.pad_check, self.nets_table, self.power_button, self.all_nets_button]

        self.rule_combo.currentIndexChanged.connect(lambda _i: self._params_changed())
        self.lam_spin.valueChanged.connect(lambda _v: self._params_changed())
        self.nets_table.itemChanged.connect(lambda _it: self._params_changed())
        self.heat_check.toggled.connect(lambda _on: self._update_overlay())
        self.power_button.clicked.connect(lambda _c=False: self.exclude_power())
        self.all_nets_button.clicked.connect(lambda _c=False: self.include_all_nets())
        self.step_button.clicked.connect(lambda _c=False: self.step())
        self.run_button.clicked.connect(lambda _c=False: self.run_all())
        self.reset_button.clicked.connect(lambda _c=False: self.reset())
        self.protocol_button.clicked.connect(lambda _c=False: self.save_protocol_interactive())

    # --- параметры ----------------------------------------------------------------------------
    @property
    def rule(self) -> str:
        return self.rule_combo.currentData()

    def set_rule(self, key: str) -> None:
        self.rule_combo.setCurrentIndex(list(cp.RULES).index(key))

    def _weights(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in range(self.nets_table.rowCount()):
            name = self.nets_table.item(r, 1).text()
            try:
                w = float(self.nets_table.item(r, 3).text().replace(",", "."))
            except ValueError:
                w = 1.0
            if w != 1.0:
                out[name] = max(0.0, w)
        return out

    def ignored_nets(self) -> list[str]:
        """Имена цепей со снятым флажком «учитывать»."""
        t = self.nets_table
        return [t.item(r, 1).text() for r in range(t.rowCount())
                if t.item(r, 0).checkState() != Qt.CheckState.Checked]

    def set_net_enabled(self, name: str, on: bool) -> None:
        t = self.nets_table
        for r in range(t.rowCount()):
            if t.item(r, 1).text() == name:
                t.item(r, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def set_net_weight(self, name: str, weight: float) -> None:
        t = self.nets_table
        for r in range(t.rowCount()):
            if t.item(r, 1).text() == name:
                t.item(r, 3).setText(f"{weight:g}")

    def exclude_power(self) -> int:
        """Снять флажки у цепей питания (:data:`~kicadfp.board.conn_placement.POWER_NET_PATTERNS`);
        вернуть их число."""
        t, n = self.nets_table, 0
        t.blockSignals(True)
        for r in range(t.rowCount()):
            if cp._net_matches(t.item(r, 1).text(), cp.POWER_NET_PATTERNS):
                t.item(r, 0).setCheckState(Qt.CheckState.Unchecked)
                n += 1
        t.blockSignals(False)
        self._params_changed()
        return n

    def include_all_nets(self) -> None:
        t = self.nets_table
        t.blockSignals(True)
        for r in range(t.rowCount()):
            t.item(r, 0).setCheckState(Qt.CheckState.Checked)
        t.blockSignals(False)
        self._params_changed()

    def options(self) -> dict[str, Any]:
        """Параметры :class:`~kicadfp.board.conn_placement.ConnPlacer` из полей панели."""
        return {
            "rule": self.rule, "lam": self.lam_spin.value(), "weights": self._weights(),
            "ignore_nets": [glob.escape(n) for n in self.ignored_nets()],
            "grid": self.grid_spin.value(), "metric": self.metric_combo.currentData(),
            "pad_level": self.pad_check.isChecked(),
            "rotations": (0, 90, 180, 270) if self.rot_check.isChecked() else (0,),
        }

    def _fill_nets(self) -> None:
        t = self.nets_table
        t.blockSignals(True)
        t.setRowCount(0)
        b = self.doc.board
        if b is not None:
            m = cp.connection_matrix(b)
            t.setRowCount(len(m.nets))
            for r, n in enumerate(m.nets):
                chk = _item("")
                chk.setFlags(chk.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                chk.setCheckState(Qt.CheckState.Checked)
                t.setItem(r, 0, chk)
                t.setItem(r, 1, _item(n.name))
                t.setItem(r, 2, _item(str(n.rho), Qt.AlignmentFlag.AlignRight))
                t.setItem(r, 3, _item("1", Qt.AlignmentFlag.AlignRight, editable=True))
        t.blockSignals(False)

    def _params_changed(self) -> None:
        info = cp.RULES[self.rule]
        self.rule_expr.setText(info.expr)
        if self.placer is None:
            self._fill_matrix(self._preview_matrix())

    def _preview_matrix(self) -> cp.ConnMatrix | None:
        b = self.doc.board
        if b is None:
            return None
        o = self.options()
        try:
            return cp.connection_matrix(b, o["lam"], o["weights"], o["ignore_nets"])
        except ValueError:
            return None

    # --- сессия -------------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        """Идёт ли сессия (сделан хотя бы один шаг и плата ему соответствует)."""
        return self.placer is not None

    @property
    def step_count(self) -> int:
        return len(self.placer.steps) if self.placer else 0

    @property
    def total_steps(self) -> int:
        if self.placer is not None:
            return len(self.placer.matrix.refs) - len(self.placer.fixed)
        b = self.doc.board
        return sum(1 for fp in b.footprints if not fp.locked) if b else 0

    def _start(self) -> bool:
        b = self.doc.board
        if b is None:
            return False
        work = b.copy()
        try:
            placer = cp.ConnPlacer(work, **self.options())
        except ValueError as e:
            self.show_error("Размещение по связности", str(e))
            return False
        self._work, self.placer = work, placer
        self._states = {0: board_poses(b)}
        self._set_locked(True)
        self._fill_matrix(placer.matrix)
        return True

    def _end(self) -> None:
        self.placer = None
        self._work = None
        self._states = {}
        self._set_locked(False)
        self._fill_steps()
        self._fill_c()
        self._params_changed()
        self._update_overlay()
        self._set_status("")

    def _set_locked(self, on: bool) -> None:
        for w in self._param_widgets:
            w.setEnabled(not on)

    def _commit(self, action: Callable[[], Any]) -> bool:
        """Выполнить шаги ``action`` на рабочей копии и перенести результат в документ
        одной операцией отмены."""
        if self.doc.board is None:
            return False
        if self.placer is None and not self._start():
            return False
        if self.placer.done:
            self._set_status(self._status_text() + " — размещение завершено")
            return False
        k0 = self.step_count
        self.doc.push_undo()
        action()
        poses = board_poses(self._work)
        _apply_poses(self.doc.board, poses)
        self._states = {k: v for k, v in self._states.items() if k <= k0}
        self._states[self.step_count] = poses
        self._applying = True
        try:
            self.doc.touch()
        finally:
            self._applying = False
        self._refresh_session()
        return True

    def step(self) -> cp.StepRecord | None:
        """«Шаг»: поставить очередной элемент; вернуть запись шага (``None`` — нечего ставить)."""
        if not self._commit(lambda: self.placer.step()):
            return None
        return self.placer.steps[-1]

    def run_all(self) -> int:
        """«До конца»: разместить оставшиеся элементы; вернуть число выполненных шагов."""
        before = self.step_count
        if not self._commit(lambda: self.placer.run()):
            return 0
        return self.step_count - before

    def reset(self) -> bool:
        """«Сброс»: вернуть исходную расстановку (с отменой) и завершить сессию."""
        if self.placer is None:
            return False
        origin = self._states[0]
        b = self.doc.board
        if b is not None and board_poses(b) != origin:
            self.doc.push_undo()
            _apply_poses(b, origin)
            self._applying = True
            try:
                self.doc.touch()
            finally:
                self._applying = False
        self._end()
        return True

    def _on_loaded(self) -> None:
        self.placer = None
        self._work = None
        self._states = {}
        self._fill_nets()
        self._end()
        self._update_buttons()

    def _on_doc_changed(self) -> None:
        if self._applying:
            return
        if self.placer is None:
            self._update_buttons()
            return
        b = self.doc.board
        cur = board_poses(b) if b is not None else None
        if cur == self._states.get(self.step_count):
            return
        k = next((i for i in sorted(self._states, reverse=True) if self._states[i] == cur), None)
        if k is None:
            self._end()
            self._set_status("Сессия размещения прервана: расстановка изменена вручную")
            return
        self.placer.reset()
        for _ in range(k):
            self.placer.step()
        self._refresh_session()

    # --- отображение --------------------------------------------------------------------------
    def _refresh_session(self) -> None:
        self._fill_steps()
        self._fill_c()
        self._update_overlay()
        self._set_status(self._status_text())
        self._update_buttons()

    def _update_buttons(self) -> None:
        has = self.doc.board is not None
        done = self.placer is not None and self.placer.done
        self.step_button.setEnabled(has and not done)
        self.run_button.setEnabled(has and not done)
        self.reset_button.setEnabled(self.placer is not None)
        self.protocol_button.setEnabled(self.step_count > 0)

    def _status_text(self) -> str:
        p = self.placer
        if p is None or not p.steps:
            return ""
        s = p.steps[-1]
        what = "места нет" if s.failed else f"L = {_fmt(s.cost)}"
        text = (f"Шаг {len(p.steps)}/{self.total_steps}, элемент {s.ref}, {what}, "
                f"суммарная длина {_fmt(p.total_length(), 2)} (до {_fmt(p.before_total_length, 2)})")
        if p.done:
            text += f"; связи {_fmt(cp.ratsnest_length(p.board), 2)} мм"
            if p.failed:
                text += f"; не поместились: {', '.join(p.failed)}"
        return text

    def _set_status(self, text: str) -> None:
        self._status = text
        if not text and self.placer is not None:
            text = "Исходная расстановка (шаг 0); «Сброс» завершает сессию."
        self.status_label.setText(text or "Нажмите «Шаг» или «До конца».")
        self.status_changed.emit(self._status)
        self._update_buttons()

    @property
    def status_text(self) -> str:
        return self._status

    def _fill_matrix(self, m: cp.ConnMatrix | None) -> None:
        t = self.matrix_table
        t.clear()
        if m is None:
            t.setRowCount(0)
            t.setColumnCount(0)
            return
        n = len(m.refs)
        t.setColumnCount(n + 1)
        t.setRowCount(n)
        t.setHorizontalHeaderLabels(list(m.refs) + ["Σ"])
        t.verticalHeader().setVisible(True)
        t.setVerticalHeaderLabels(list(m.refs))
        bold = QFont(t.font())
        bold.setBold(True)
        for i in range(n):
            for j in range(n):
                v = m.r[i][j]
                it = _item("·" if i == j else _fmt(v), Qt.AlignmentFlag.AlignCenter)
                if i != j and v:
                    it.setBackground(QBrush(_HL))
                    it.setFont(bold)
                t.setItem(i, j, it)
            t.setItem(i, n, _item(_fmt(sum(m.r[i])), Qt.AlignmentFlag.AlignCenter))
        t.horizontalHeader().setMinimumSectionSize(46)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)

    def _fill_steps(self) -> None:
        t = self.steps_table
        steps = self.placer.steps if self.placer else []
        t.setRowCount(len(steps))
        right = Qt.AlignmentFlag.AlignRight
        for r, s in enumerate(steps):
            cells = [str(s.index), s.ref, _fmt(s.c.get(s.ref)) if s.c else "—", _fmt(s.x), _fmt(s.y),
                     _fmt(s.rot), "нет места" if s.failed else _fmt(s.cost), s.reason]
            for c, text in enumerate(cells):
                it = _item(text, right if c in (0, 2, 3, 4, 5, 6) else None)
                if s.failed:
                    it.setBackground(QBrush(_FAIL))
                it.setToolTip(s.reason)
                t.setItem(r, c, it)
        if steps:
            t.scrollToBottom()

    def _fill_c(self) -> None:
        t = self.c_table
        p = self.placer
        if p is None or not p.steps:
            t.setRowCount(0)
            self.c_caption.setText("Шагов ещё не было.")
            return
        s = p.steps[-1]
        info = cp.RULES[s.rule]
        self.c_caption.setText(f"Шаг {s.index}: {info.expr} ({info.formula}). Выбран {s.ref} — {s.reason}.")
        m = p.matrix
        rows = sorted(s.c.items(), key=lambda kv: (-kv[1], cp.natural_key(kv[0])))
        if s.ref not in s.c:
            rows.insert(0, (s.ref, float("nan")))
        t.setRowCount(len(rows))
        bold = QFont(t.font())
        bold.setBold(True)
        for r, (ref, c) in enumerate(rows):
            cells = [ref, "—" if c != c else _fmt(c, 4), _fmt(m.total(ref))]
            for col, text in enumerate(cells):
                it = _item(text, Qt.AlignmentFlag.AlignRight if col else None)
                if ref == s.ref:
                    it.setBackground(QBrush(_SEL))
                    it.setFont(bold)
                t.setItem(r, col, it)

    def overlay(self) -> PlacementOverlay | None:
        """Оверлей канвы для текущего состояния сессии (``None`` — сессии нет)."""
        p = self.placer
        if p is None or not p.steps:
            return None
        s = p.steps[-1]
        heat: dict[tuple[float, float], float] = {}
        for c in s.candidates:
            key = (round(c.cx, 3), round(c.cy, 3))
            if key not in heat or c.cost < heat[key]:
                heat[key] = c.cost
        best = (s.candidates[0].cx, s.candidates[0].cy) if s.candidates else None
        return PlacementOverlay(
            current=s.ref, placed=list(p.placed), fixed=list(p.fixed),
            heat=[(x, y, c) for (x, y), c in heat.items()], cell=p.grid, best=best,
            show_heat=self.heat_check.isChecked(),
            title=f"L для {s.ref} (шаг {s.index}), кандидатов {len(s.candidates)}")

    def _update_overlay(self) -> None:
        if self.canvas is not None:
            self.canvas.set_overlay(self.overlay())

    # --- протокол -----------------------------------------------------------------------------
    def save_protocol(self, path: str | PathLike[str]) -> Path:
        """Записать протокол шагов: ``.csv`` — таблица (``;``), иначе Markdown."""
        if self.placer is None or not self.placer.steps:
            raise ValueError("шагов размещения ещё не было")
        p = Path(path).expanduser()
        text = cp.protocol_csv(self.placer) if p.suffix.lower() == ".csv" else cp.protocol_markdown(self.placer)
        p.write_text(text, encoding="utf-8")
        return p

    def save_protocol_interactive(self) -> Path | None:
        b = self.doc
        base = (b.path.with_suffix("") if b.path else Path.home() / "plata")
        suggested = str(base.parent / f"{base.name}_размещение.md")
        path = self.ask_save_file("Сохранить протокол размещения", PROTOCOL_FILTER, suggested)
        if not path:
            return None
        try:
            out = self.save_protocol(path)
        except (OSError, ValueError) as e:
            self.show_error("Протокол размещения", str(e))
            return None
        self._set_status(f"Протокол записан: {out}")
        return out

    def _ask_save_file(self, title: str, file_filter: str, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, title, suggested, file_filter)
        return path or None
