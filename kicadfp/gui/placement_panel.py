"""Док-панель «Размещение по связности»: :class:`PlacementPanel` поверх
:mod:`kicadfp.board.conn_placement`.

Параметры: правило выбора элемента (формулы 3.3.1, 3.3.3–3.3.6), λ (целое ≥ −1), таблица
цепей (имя, ρ, ω, флажок «учитывать»; кнопка «Исключить питание»), сетка, метрика,
повороты, «по площадкам», «Параллельный режим» (перебор позиций сетки в ``workers``
процессах; снят — один процесс). Кнопки «Шаг», «До конца», «Сброс», «Протокол…» (.md или
.csv) и «Сравнить 1 и N процессов» (полное размещение на двух копиях платы в одном и в N
процессах: время, ускорение, совпадение результата; документ и сессия не меняются).
Вкладки: «Матрица R» (refs × refs, ненулевые подсвечены), «Шаги» (журнал), «c_i»
(характеристики последнего шага, выбранный элемент выделен), «Сравнение» (методы
улучшения), «Матрица ΔF» (−ΔF первой итерации pairs-matrix), «Обратное (3.4)» (c_i,
позиция, d_j и координаты метода обратного размещения), «Процессы» (сравнение 1 и N
процессов).

Параметры А (отступ от контура, ``edge_margin``), Б (зазор между корпусами, ``spacing``),
С (шаг сетки, ``grid``) общие для размещения и оптимизации. Вкладка «Корпуса (E₀)»: флажок
«Закреплён» = ``fp.locked`` (через отмену документа, синхронно с «Заблокировать» окна);
закреплённые корпуса образуют начальное множество E₀; «Первый элемент» — ``first_ref``.

Блок «Метод обратного размещения (3.4)» (:mod:`kicadfp.board.reverse_placement`): все
подвижные корпуса ставятся сразу — элементы по убыванию связности c_i (3.4.1) занимают
позиции по возрастанию суммарного расстояния d_j (3.4.2), то есть самые связанные — в центр.
Блок «Улучшение размещения» (:mod:`kicadfp.board.conn_optimize`): локальные сдвиги, парные
перестановки (классические и через матрицу), «Сравнить все» (лучший результат применяется).
Каждое действие — одна операция отмены; обратное размещение и оптимизация завершают сессию
размещения (её протокол сохраняется). Блок «Результат»: время, F до → после, длина резинок,
число связей и шагов/перестановок/позиций. «Протокол…» включает размещение, обратное
размещение и оптимизацию.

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
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from .. import board as kb
from ..board import conn_optimize as co
from ..board import conn_placement as cp
from ..board import reverse_placement as rp
from .board_canvas import BoardCanvas, PlacementOverlay
from .board_document import BoardDocument

__all__ = ["PlacementPanel", "PROTOCOL_FILTER", "ProcessCompare", "board_poses", "default_workers"]

PROTOCOL_FILTER = "Протокол Markdown (*.md);;Таблица CSV (*.csv)"
_HL = QColor(255, 165, 58, 90)          # ненулевые r_ij
_SEL = QColor(255, 165, 58, 150)        # выбранный элемент
_FAIL = QColor(216, 58, 58, 90)
_REVERSE_NAME = "Обратное размещение (3.4)"
_METHOD_NAMES = {"local": "Локальная оптимизация (сдвиг на шаг сетки)",
                 "pairs-classic": "Парные перестановки — классические (Селютин)",
                 "pairs-matrix": "Парные перестановки — через матрицу"}

Pose = tuple


def default_workers() -> int:
    """Число процессов по умолчанию: min(8, число ядер)."""
    return max(1, min(8, os.cpu_count() or 1))


@dataclass
class ProcessCompare:
    """Итог «Сравнить 1 и N процессов»: время полного размещения в одном и в ``workers``
    процессах и совпадение итоговых координат корпусов."""

    workers: int
    t1: float
    tn: float
    same: bool

    @property
    def speedup(self) -> float:
        """Ускорение t₁ / t_N."""
        return self.t1 / self.tn if self.tn > 1e-12 else float("inf")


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
        self._place_elapsed = 0.0
        #: Результаты оптимизаций в порядке выполнения (для протокола).
        self._opt_results: list[co.OptimizeResult | rp.ReverseResult] = []
        #: Последнее «Сравнить все».
        self._compare: list[co.OptimizeResult] = []
        #: Протокол размещения, сохранённый перед оптимизацией (сессия при этом завершается).
        self._place_md = ""
        self._last_result: co.OptimizeResult | None = None
        #: Последнее обратное размещение (3.4); все — в :attr:`_opt_results` по порядку.
        self._reverse: rp.ReverseResult | None = None
        #: Последнее «Сравнить 1 и N процессов».
        self._proc_compare: ProcessCompare | None = None

        self._build()
        self.doc.changed.connect(self._on_doc_changed)
        self.doc.loaded.connect(self._on_loaded)
        self._on_loaded()

    # --- построение ---------------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        lay = QVBoxLayout(body)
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
        self.metric_combo = QComboBox()
        for key, name in cp.METRICS.items():
            self.metric_combo.addItem(name.capitalize(), key)
        row.addWidget(QLabel("λ"))
        row.addWidget(self.lam_spin)
        row.addSpacing(8)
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

        row = QHBoxLayout()
        self.first_by_combo = QComboBox()
        self.first_by_combo.addItem("по связности", "connectivity")
        self.first_by_combo.addItem("по размеру", "size")
        self.first_by_combo.setToolTip("Какой корпус ставится первым, если E₀ пусто и первый "
                                       "элемент не выбран: с наибольшей связностью или габаритом")
        self.first_at_combo = QComboBox()
        self.first_at_combo.addItem("в центр", "center")
        self.first_at_combo.addItem("в левый верхний угол", "top-left")
        self.first_at_combo.setToolTip("Куда ставить первый корпус")
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, max(1, os.cpu_count() or 1))
        self.workers_spin.setValue(default_workers())
        self.workers_spin.setToolTip("Число процессов для перебора позиций сетки (результат не "
                                     "зависит от числа процессов)")
        self.parallel_check = QCheckBox("Параллельный режим")
        self.parallel_check.setChecked(True)
        self.parallel_check.setToolTip("Перебор позиций сетки в нескольких процессах; на результат "
                                       "не влияет. Снят — один процесс")
        self.parallel_check.toggled.connect(lambda _on: self._update_workers_enabled())
        row.addWidget(QLabel("Первый"))
        row.addWidget(self.first_by_combo, 1)
        row.addWidget(self.first_at_combo, 1)
        form.addRow(row)
        row = QHBoxLayout()
        row.addWidget(self.parallel_check)
        row.addSpacing(8)
        row.addWidget(QLabel("Процессы"))
        row.addWidget(self.workers_spin)
        row.addStretch(1)
        form.addRow(row)
        lay.addLayout(form)

        # А / Б / С — крупно
        abc = QGroupBox("Параметры размещения и оптимизации")
        af = QFormLayout(abc)
        big = QFont(self.font())
        big.setPointSizeF(big.pointSizeF() * 1.15)
        big.setBold(True)

        def mm_spin(lo: float, hi: float, val: float, step: float) -> QDoubleSpinBox:
            s = QDoubleSpinBox()
            s.setRange(lo, hi)
            s.setDecimals(2)
            s.setSingleStep(step)
            s.setValue(val)
            s.setSuffix(" мм")
            s.setFont(big)
            s.setMinimumWidth(110)
            return s

        self.edge_spin = mm_spin(0.0, 50.0, 0.5, 0.25)
        self.spacing_spin = mm_spin(0.0, 50.0, 1.0, 0.25)
        self.grid_spin = mm_spin(0.05, 50.0, 1.27, 0.25)
        self.edge_spin.setToolTip("edge_margin: отступ габарита корпуса от контура Edge.Cuts")
        self.spacing_spin.setToolTip("spacing: минимальный зазор между габаритами корпусов")
        self.grid_spin.setToolTip("grid: шаг сетки начала корпуса (и шаг локальных сдвигов)")
        for text, w in (("А — расстояние до контура платы, мм", self.edge_spin),
                        ("Б — расстояние между корпусами, мм", self.spacing_spin),
                        ("С — шаг сетки, мм", self.grid_spin)):
            lab = QLabel(text)
            lab.setFont(big)
            af.addRow(lab, w)
        lay.addWidget(abc)

        # цепи и корпуса
        self.nets_table = _table(["Учитывать", "Цепь", "ρ", "ω"])
        self.nets_table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                        | QAbstractItemView.EditTrigger.EditKeyPressed
                                        | QAbstractItemView.EditTrigger.SelectedClicked)
        self.nets_table.setToolTip("ω — весовой коэффициент цепи (двойной щелчок — правка)")
        h = self.nets_table.horizontalHeader()
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        nets_box = QWidget()
        nl = QVBoxLayout(nets_box)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.addWidget(self.nets_table)
        row = QHBoxLayout()
        self.power_button = QPushButton("Исключить питание")
        self.power_button.setToolTip("Снять флажки у цепей питания: " + ", ".join(cp.POWER_NET_PATTERNS))
        self.all_nets_button = QPushButton("Все цепи")
        self.pads_weight_button = QPushButton("ω = Pₛ/Pср")
        self.pads_weight_button.setToolTip("Веса цепей по числу площадок: ω_s = P_s / P_ср")
        row.addWidget(self.power_button)
        row.addWidget(self.all_nets_button)
        row.addWidget(self.pads_weight_button)
        row.addStretch(1)
        nl.addLayout(row)

        self.fp_table = _table(["Закреплён", "Корпус", "X, мм", "Y, мм"])
        self.fp_table.setToolTip("Закреплённые корпуса не двигаются и образуют начальное множество E₀")
        fh = self.fp_table.horizontalHeader()
        fh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3):
            fh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        fp_box = QWidget()
        fl = QVBoxLayout(fp_box)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.addWidget(self.fp_table)
        row = QHBoxLayout()
        row.addWidget(QLabel("Первый элемент:"))
        self.first_combo = QComboBox()
        self.first_combo.setToolTip("Корпус, который ставится первым («авто» — по правилу выбора)")
        row.addWidget(self.first_combo, 1)
        fl.addLayout(row)

        self.input_tabs = QTabWidget()
        self.input_tabs.addTab(fp_box, "Корпуса (E₀)")
        self.input_tabs.addTab(nets_box, "Цепи")
        self.input_tabs.setMinimumHeight(190)
        lay.addWidget(self.input_tabs, 2)

        # кнопки размещения
        row = QHBoxLayout()
        self.step_button = QPushButton("Шаг")
        self.run_button = QPushButton("До конца")
        self.reset_button = QPushButton("Сброс")
        self.protocol_button = QPushButton("Протокол…")
        self.step_button.setToolTip("Выбрать и поставить очередной элемент")
        self.run_button.setToolTip("Разместить все оставшиеся элементы")
        self.reset_button.setToolTip("Вернуть исходную расстановку и завершить сессию")
        self.protocol_button.setToolTip("Сохранить протокол размещения и оптимизации (.md или .csv)")
        for b in (self.step_button, self.run_button, self.reset_button, self.protocol_button):
            row.addWidget(b)
        lay.addLayout(row)
        self.procs_button = QPushButton("Сравнить 1 и N процессов")
        self.procs_button.setToolTip("Полное размещение с текущими параметрами на двух копиях платы "
                                     "в одном и в N процессах (N — поле «Процессы»): время, "
                                     "ускорение, совпадение результата. Плата не меняется")
        lay.addWidget(self.procs_button)

        # последовательный метод
        sg = QGroupBox("Последовательный метод (3.3)")
        sgl = QVBoxLayout(sg)
        self.sequential_button = QPushButton("Последовательное размещение (3.3)")
        self.sequential_button.setToolTip("Последовательный алгоритм размещения по связности: "
                                          "корпуса ставятся по одному по выбранному правилу, "
                                          "каждый — в позицию с минимальной L. Начинает заново "
                                          "от исходной расстановки")
        sgl.addWidget(self.sequential_button)
        shint = QLabel("корпуса ставятся по одному: самый связанный с размещёнными — "
                       "в позицию с минимальной длиной связей")
        shint.setStyleSheet("color: #8a93a3;")
        shint.setWordWrap(True)
        sgl.addWidget(shint)
        lay.addWidget(sg)

        # метод обратного размещения
        rg = QGroupBox("Метод обратного размещения (3.4)")
        rvl = QVBoxLayout(rg)
        self.reverse_button = QPushButton(_REVERSE_NAME)
        self.reverse_button.setToolTip("Элементы по убыванию c_i = Σ r_ij (3.4.1) занимают позиции "
                                       "сетки по возрастанию d_j = Σ d(p_j, p_k) (3.4.2); "
                                       "закреплённые корпуса остаются на месте")
        rvl.addWidget(self.reverse_button)
        hint = QLabel("все корпуса ставятся сразу: самые связанные — в центр")
        hint.setStyleSheet("color: #8a93a3;")
        hint.setWordWrap(True)
        rvl.addWidget(hint)
        lay.addWidget(rg)

        # улучшение размещения
        og = QGroupBox("Улучшение размещения")
        ol = QVBoxLayout(og)
        self.opt_buttons: dict[str, QPushButton] = {}
        for key, text, tip in (
                ("local", "Локальная оптимизация (сдвиг на шаг сетки)",
                 "Сдвиги корпусов на ±С в 8 направлениях, пока F уменьшается"),
                ("pairs-classic", "Парные перестановки — классические (Селютин)",
                 "Перестановка пары с наибольшим улучшением, полный пересчёт F"),
                ("pairs-matrix", "Парные перестановки — через матрицу",
                 "То же через матрицу приращений ΔF_ij")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, k=key: self.optimize(k))
            ol.addWidget(b)
            self.opt_buttons[key] = b
        self.compare_button = QPushButton("Сравнить все")
        self.compare_button.setToolTip("Прогнать три метода на копиях и применить лучший результат")
        self.compare_button.clicked.connect(lambda _c=False: self.compare_all())
        ol.addWidget(self.compare_button)
        lay.addWidget(og)

        # результат
        rg = QGroupBox("Результат")
        rl = QVBoxLayout(rg)
        self.result_label = QLabel("Действий ещё не было.")
        self.result_label.setWordWrap(True)
        self.result_label.setTextFormat(Qt.TextFormat.RichText)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.result_label)
        self.status_label = QLabel("—")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #8a93a3;")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.status_label)
        lay.addWidget(rg)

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
        self.compare_table = _table(["Метод", "F до", "F после", "%", "Время, мс", "Итераций"])
        ch = self.compare_table.horizontalHeader()
        ch.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        ch.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.delta_table = _table([])
        self.delta_table.setToolTip("−ΔF первой итерации pairs-matrix: положительное — перестановка "
                                    "уменьшает F; «—» — недопустима")
        self.tabs.addTab(self.matrix_table, "Матрица R")
        self.tabs.addTab(self.steps_table, "Шаги")
        self.tabs.addTab(c_box, "c_i")
        self.tabs.addTab(self.compare_table, "Сравнение")
        self.reverse_table = _table(["Элемент", "c_i", "Позиция", "d_j", "X, мм", "Y, мм"])
        self.reverse_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.reverse_table.setToolTip("Обратное размещение: от самого связанного элемента к наименее "
                                      "связанному; позиция — номер ячейки сетки, d_j — сумма "
                                      "расстояний до всех позиций")
        self.procs_table = _table(["Процессов", "Время, с", "Ускорение"])
        self.procs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tabs.addTab(self.delta_table, "Матрица ΔF")
        self.tabs.addTab(self.reverse_table, "Обратное (3.4)")
        self.tabs.addTab(self.procs_table, "Процессы")
        self.tabs.setMinimumHeight(220)
        lay.addWidget(self.tabs, 3)

        self._param_widgets: list[QWidget] = [
            self.rule_combo, self.lam_spin, self.grid_spin, self.edge_spin, self.spacing_spin,
            self.metric_combo, self.rot_check, self.pad_check, self.nets_table, self.power_button,
            self.all_nets_button, self.fp_table, self.first_combo, self.first_by_combo,
            self.first_at_combo, self.parallel_check, self.workers_spin, self.pads_weight_button]

        self.rule_combo.currentIndexChanged.connect(lambda _i: self._params_changed())
        self.lam_spin.valueChanged.connect(lambda _v: self._params_changed())
        self.nets_table.itemChanged.connect(lambda _it: self._params_changed())
        self.fp_table.itemChanged.connect(self._on_fp_item_changed)
        self.heat_check.toggled.connect(lambda _on: self._update_overlay())
        self.power_button.clicked.connect(lambda _c=False: self.exclude_power())
        self.all_nets_button.clicked.connect(lambda _c=False: self.include_all_nets())
        self.pads_weight_button.clicked.connect(lambda _c=False: self.set_pad_count_weights())
        self.first_by_combo.currentIndexChanged.connect(lambda _i: self._params_changed())
        self.first_at_combo.currentIndexChanged.connect(lambda _i: self._params_changed())
        self.step_button.clicked.connect(lambda _c=False: self.step())
        self.run_button.clicked.connect(lambda _c=False: self.run_all())
        self.reset_button.clicked.connect(lambda _c=False: self.reset())
        self.protocol_button.clicked.connect(lambda _c=False: self.save_protocol_interactive())
        self.procs_button.clicked.connect(lambda _c=False: self.compare_processes())
        self.reverse_button.clicked.connect(lambda _c=False: self.reverse_place())
        self.sequential_button.clicked.connect(lambda _c=False: self.sequential_place())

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

    def set_pad_count_weights(self) -> None:
        """Заполнить ω цепей по числу площадок: ω_s = P_s / P_ср."""
        board = self.doc.board
        if board is None:
            return
        w = cp.pad_count_weights(board)
        t = self.nets_table
        t.blockSignals(True)
        for r in range(t.rowCount()):
            name = t.item(r, 1).text()
            t.item(r, 3).setText(f"{w.get(name, 1.0):.4g}")
        t.blockSignals(False)
        self._params_changed()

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
            "grid": self.grid_spin.value(), "spacing": self.spacing_spin.value(),
            "edge_margin": self.edge_spin.value(), "metric": self.metric_combo.currentData(),
            "pad_level": self.pad_check.isChecked(),
            "rotations": (0, 90, 180, 270) if self.rot_check.isChecked() else (0,),
            "first_ref": self.first_combo.currentData() or None,
            "first_by": self.first_by_combo.currentData(),
            "first_at": self.first_at_combo.currentData(),
            "workers": self.workers,
        }

    @property
    def workers(self) -> int:
        """Число процессов перебора: значение «Процессы» в параллельном режиме, иначе 1."""
        return self.workers_spin.value() if self.parallel_check.isChecked() else 1

    def _update_workers_enabled(self) -> None:
        """Поле «Процессы» активно только в параллельном режиме и вне сессии."""
        self.workers_spin.setEnabled(self.parallel_check.isChecked() and self.placer is None)

    def opt_params(self) -> dict[str, Any]:
        """Параметры методов :mod:`~kicadfp.board.conn_optimize` (А, Б, С, метрика)."""
        return {"grid": self.grid_spin.value(), "spacing": self.spacing_spin.value(),
                "edge_margin": self.edge_spin.value(), "metric": self.metric_combo.currentData()}

    # --- корпуса и закрепление ----------------------------------------------------------------
    def _fill_fps(self) -> None:
        """Таблица корпусов (флажок «Закреплён» = ``fp.locked``) и комбобокс первого элемента."""
        t = self.fp_table
        b = self.doc.board
        fps = list(b.footprints) if b is not None else []
        t.setUpdatesEnabled(False)
        t.blockSignals(True)
        try:
            if t.rowCount() != len(fps) or any(
                    t.item(r, 1) is None or t.item(r, 1).text() != fp.ref for r, fp in enumerate(fps)):
                t.setRowCount(len(fps))
                for r, fp in enumerate(fps):
                    chk = _item("")
                    chk.setFlags(chk.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    t.setItem(r, 0, chk)
                    t.setItem(r, 1, _item(fp.ref))
                    t.setItem(r, 2, _item("", Qt.AlignmentFlag.AlignRight))
                    t.setItem(r, 3, _item("", Qt.AlignmentFlag.AlignRight))
            for r, fp in enumerate(fps):
                st = Qt.CheckState.Checked if fp.locked else Qt.CheckState.Unchecked
                if t.item(r, 0).checkState() != st:
                    t.item(r, 0).setCheckState(st)
                t.item(r, 2).setText(_fmt(fp.x, 2))
                t.item(r, 3).setText(_fmt(fp.y, 2))
        finally:
            t.blockSignals(False)
            t.setUpdatesEnabled(True)
        c = self.first_combo
        cur = c.currentData()
        refs = [fp.ref for fp in fps if not fp.locked]
        if [c.itemData(i) for i in range(1, c.count())] != refs:
            c.blockSignals(True)
            c.clear()
            c.addItem("авто", None)
            for ref in sorted(refs, key=cp.natural_key):
                c.addItem(ref, ref)
            i = c.findData(cur) if cur else 0
            c.setCurrentIndex(max(0, i))
            c.blockSignals(False)

    def locked_refs(self) -> list[str]:
        b = self.doc.board
        return [fp.ref for fp in b.footprints if fp.locked] if b is not None else []

    def set_locked(self, ref: str, on: bool) -> bool:
        """Закрепить/открепить корпус ``ref`` (одна операция отмены); ``False`` — без изменений."""
        b = self.doc.board
        fp = next((f for f in b.footprints if f.ref == ref), None) if b is not None else None
        if fp is None or bool(fp.locked) == on:
            return False
        self.doc.push_undo()
        fp.locked = on
        self.doc.touch()
        return True

    def _on_fp_item_changed(self, it: QTableWidgetItem) -> None:
        if it.column() != 0:
            return
        ref = self.fp_table.item(it.row(), 1).text()
        self.set_locked(ref, it.checkState() == Qt.CheckState.Checked)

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
        self._drop_placer()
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
        if not on:
            self._update_workers_enabled()

    def _drop_placer(self) -> None:
        """Остановить процессы перебора текущего алгоритма (если были) и забыть его."""
        if self.placer is not None:
            self.placer.close()
        self.placer = None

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
        t0 = time.perf_counter()
        action()
        self._place_elapsed = time.perf_counter() - t0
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
        self._show_place_result()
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
        self._drop_placer()
        self._work = None
        self._states = {}
        self._opt_results = []
        self._compare = []
        self._place_md = ""
        self._last_result = None
        self._reverse = None
        self._proc_compare = None
        self._fill_nets()
        self._fill_fps()
        self._end()
        self._fill_compare()
        self._fill_delta(None)
        self._fill_reverse(None)
        self._fill_procs(None)
        self.result_label.setText("Действий ещё не было.")
        self._update_buttons()

    def _on_doc_changed(self) -> None:
        if self._applying:
            return
        self._fill_fps()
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
        self.protocol_button.setEnabled(self.step_count > 0 or bool(self._place_md)
                                        or bool(self._opt_results) or bool(self._compare))
        for b in (*self.opt_buttons.values(), self.compare_button, self.reverse_button,
                  self.procs_button):
            b.setEnabled(has)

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
        t.setUpdatesEnabled(False)
        try:
            self._fill_matrix_impl(t, m)
        finally:
            t.setUpdatesEnabled(True)

    def _fill_matrix_impl(self, t: QTableWidget, m: cp.ConnMatrix | None) -> None:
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
        t.setUpdatesEnabled(False)
        try:
            self._fill_steps_impl(t)
        finally:
            t.setUpdatesEnabled(True)

    def _fill_steps_impl(self, t: QTableWidget) -> None:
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

    # --- улучшение размещения -----------------------------------------------------------------
    def _opt_matrix(self) -> cp.ConnMatrix | None:
        """Матрица R для оптимизации — с теми же λ, весами и исключёнными цепями, что и
        размещение (матрица зависит только от цепей, считается один раз на действие)."""
        if self.placer is not None:
            return self.placer.matrix
        return self._preview_matrix()

    def _leave_session(self) -> None:
        """Перед оптимизацией и обратным размещением: запомнить протокол размещения и
        завершить сессию."""
        if self.placer is not None:
            if self.placer.steps:
                self._place_md = cp.protocol_markdown(self.placer)
            self._drop_placer()
            self._work = None
            self._states = {}
            self._set_locked(False)
            self._update_overlay()

    def _apply_board(self, src: kb.Board) -> None:
        """Перенести положения корпусов ``src`` в плату документа одной операцией отмены."""
        self.doc.push_undo()
        _apply_poses(self.doc.board, board_poses(src))
        self._applying = True
        try:
            self.doc.touch()
        finally:
            self._applying = False
        self._fill_fps()

    def optimize(self, method: str) -> co.OptimizeResult | None:
        """Улучшить размещение методом ``method`` (:data:`~kicadfp.board.conn_optimize.METHODS`);
        результат переносится в документ одной операцией отмены."""
        b = self.doc.board
        if b is None:
            return None
        m = self._opt_matrix()
        work = b.copy()
        try:
            res = co.optimize(work, method, matrix=m, **self.opt_params())
        except ValueError as e:
            self.show_error("Улучшение размещения", str(e))
            return None
        self._leave_session()
        if res.moves:
            self._apply_board(work)
        self._opt_results.append(res)
        self._show_opt_result(res)
        if res.first_delta is not None:
            self._fill_delta(res)
        self._set_status(f"{_METHOD_NAMES[method]}: F {_fmt(res.F_before, 2)} → {_fmt(res.F_after, 2)}"
                         + ("" if res.moves else " (улучшений нет)"))
        return res

    def compare_all(self) -> list[co.OptimizeResult]:
        """«Сравнить все»: три метода на копиях платы; лучший результат применяется к плате
        (одна операция отмены), таблица — во вкладке «Сравнение»."""
        b = self.doc.board
        if b is None:
            return []
        m = self._opt_matrix()
        params = self.opt_params()
        results: list[co.OptimizeResult] = []
        best: tuple[float, kb.Board] | None = None
        try:
            for meth in co.METHODS:
                work = b.copy()
                r = co.optimize(work, meth, matrix=m, **params)
                results.append(r)
                if r.moves and (best is None or r.F_after < best[0] - 1e-9):
                    best = (r.F_after, work)
        except ValueError as e:
            self.show_error("Улучшение размещения", str(e))
            return []
        self._leave_session()
        if best is not None:
            self._apply_board(best[1])
        self._compare = results
        self._fill_compare()
        for r in results:
            if r.first_delta is not None:
                self._fill_delta(r)
        win = min(results, key=lambda r: (r.F_after, r.elapsed_s))
        self._show_opt_result(win, prefix=(f"Лучший метод: {_METHOD_NAMES[win.method]}" if best is not None
                                           else "Сравнение: ни один метод не улучшил размещение"))
        self.tabs.setCurrentWidget(self.compare_table)
        self._set_status("Сравнение методов: " + "; ".join(
            f"{r.method} {_fmt(r.improvement_pct, 2)} %" for r in results))
        return results

    # --- обратное размещение ------------------------------------------------------------------
    def sequential_place(self) -> int:
        """«Последовательное размещение (3.3)»: разместить все корпуса последовательным
        алгоритмом по связности с начала (идущая сессия сначала сбрасывается)."""
        if self.placer is not None:
            self.reset()
        return self.run_all()

    def reverse_place(self) -> rp.ReverseResult | None:
        """«Обратное размещение (3.4)»: все подвижные корпуса ставятся сразу — самые связанные в
        центр (:func:`~kicadfp.board.reverse_placement.reverse_place` с А, Б, С, метрикой и
        матрицей R панели); результат переносится в документ одной операцией отмены.
        ``None`` — платы нет или позиций не хватает (плата не меняется)."""
        b = self.doc.board
        if b is None:
            return None
        m = self._opt_matrix()
        work = b.copy()
        prm = self.opt_params()
        res: rp.ReverseResult | None = None
        err = ""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = rp.reverse_place(work, matrix=m, grid=prm["grid"], spacing=prm["spacing"],
                                   edge_margin=prm["edge_margin"], metric=prm["metric"],
                                   fixed_refs=self.locked_refs())
        except ValueError as e:
            err = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if res is None:
            self.show_error(_REVERSE_NAME, err)
            return None
        self._leave_session()
        if board_poses(work) != board_poses(b):
            self._apply_board(work)
        self._reverse = res
        self._opt_results.append(res)
        self._fill_reverse(res)
        self._show_reverse_result(res)
        self.tabs.setCurrentWidget(self.reverse_table)
        self._set_status(f"{_REVERSE_NAME}: F {_fmt(res.F_before, 2)} → {_fmt(res.F_after, 2)}, "
                         f"позиций {res.slots_total}, корпусов {len(res.placed)}")
        return res

    def _show_reverse_result(self, r: rp.ReverseResult) -> None:
        self._set_result(
            _REVERSE_NAME,
            [("Время", f"{r.elapsed_s * 1000:.1f} мс"),
             ("F = Σ r·d", f"{_fmt(r.F_before, 2)} → {_fmt(r.F_after, 2)} "
                           f"({_fmt(r.improvement_pct, 2)} %)"),
             ("Длина резинок", f"{_fmt(r.ratsnest_before, 2)} → {_fmt(r.ratsnest_after, 2)} мм"),
             ("Позиций m / корпусов n", f"{r.slots_total} / {len(r.placed)}"
                                        + (f" (закреплено {len(r.fixed)})" if r.fixed else "")),
             ("Связей", f"{r.connections_count} пар r>0, {r.ratsnest_edges} резинок")])

    def _fill_reverse(self, r: rp.ReverseResult | None) -> None:
        """Вкладка «Обратное (3.4)»: элемент, c_i, позиция, d_j, координаты центра позиции."""
        t = self.reverse_table
        rows = list(r.rows) if r is not None else []
        t.setUpdatesEnabled(False)
        try:
            t.setRowCount(len(rows))
            right = Qt.AlignmentFlag.AlignRight
            for i, row in enumerate(rows):
                cells = [row.ref, _fmt(row.c, 4), f"p{row.slot + 1}", _fmt(row.d, 2),
                         _fmt(row.x, 2), _fmt(row.y, 2)]
                for c, text in enumerate(cells):
                    t.setItem(i, c, _item(text, right if c else None))
        finally:
            t.setUpdatesEnabled(True)

    # --- сравнение 1 и N процессов -----------------------------------------------------------
    def _place_copy(self, workers: int) -> tuple[float, kb.Board]:
        """Полное размещение с текущими параметрами на копии исходной расстановки в ``workers``
        процессах; вернуть (время, с; плату)."""
        work = self.doc.board.copy()
        if self.placer is not None and 0 in self._states:
            _apply_poses(work, self._states[0])     # от начала сессии, а не с середины
        opts = dict(self.options(), workers=workers)
        cp.warm_pool(workers)           # процессы запускаются заранее, вне замера
        t0 = time.perf_counter()
        placer = cp.ConnPlacer(work, **opts)
        placer.run()
        return time.perf_counter() - t0, work

    def compare_processes(self) -> ProcessCompare | None:
        """«Сравнить 1 и N процессов»: полное размещение на двух независимых копиях платы — в
        одном и в N процессах (N — «Процессы»; если там 1 — :func:`default_workers`). Плата
        документа, сессия и стек отмены не меняются. Итог — в «Результат» и во вкладке
        «Процессы»."""
        if self.doc.board is None:
            return None
        n = self.workers_spin.value()
        if n == 1:
            n = default_workers()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        err = ""
        try:
            t1, b1 = self._place_copy(1)
            tn, bn = self._place_copy(n)
        except ValueError as e:
            err = str(e)
        finally:
            QApplication.restoreOverrideCursor()
        if err:
            self.show_error("Сравнение процессов", err)
            return None
        res = ProcessCompare(n, t1, tn, board_poses(b1) == board_poses(bn))
        self._proc_compare = res
        self._fill_procs(res)
        same = "да" if res.same else "нет"
        self._set_result(f"Сравнение: 1 и {n} процессов",
                         [("t₁", f"{t1:.3f} с"),
                          (f"t<sub>{n}</sub>", f"{tn:.3f} с"),
                          (f"Ускорение t₁/t<sub>{n}</sub>", f"{_fmt(res.speedup, 2)}"),
                          ("Результат совпадает", same)])
        self.tabs.setCurrentWidget(self.procs_table)
        self._set_status(f"Сравнение процессов: 1 — {t1:.3f} с, {n} — {tn:.3f} с, "
                         f"ускорение {_fmt(res.speedup, 2)}, результат совпадает: {same}")
        return res

    def _fill_procs(self, r: ProcessCompare | None) -> None:
        """Вкладка «Процессы»: время и ускорение для 1 и N процессов."""
        t = self.procs_table
        rows = [] if r is None else [(1, r.t1, 1.0), (r.workers, r.tn, r.speedup)]
        t.setRowCount(len(rows))
        right = Qt.AlignmentFlag.AlignRight
        for i, (k, sec, sp) in enumerate(rows):
            for c, text in enumerate((str(k), f"{sec:.3f}", _fmt(sp, 2))):
                t.setItem(i, c, _item(text, right))

    # --- блок «Результат» ---------------------------------------------------------------------
    def _set_result(self, title: str, rows: list[tuple[str, str]]) -> None:
        html = f"<b>{title}</b><table cellspacing='0' cellpadding='1'>" + "".join(
            f"<tr><td>{k}:&nbsp;</td><td><b>{v}</b></td></tr>" for k, v in rows) + "</table>"
        self.result_label.setText(html)

    def _show_place_result(self) -> None:
        p = self.placer
        if p is None:
            return
        f0, f1 = p.before_total_length, p.total_length()
        pct = (f0 - f1) / f0 * 100 if f0 > 1e-9 else 0.0
        m = p.matrix
        n = len(m.refs)
        pairs = sum(1 for i in range(n) for j in range(i + 1, n) if m.r[i][j] > 0)
        rats = sum(e.length for e in self.doc.rats)
        self._set_result(
            f"Размещение: шаг {len(p.steps)}/{self.total_steps}",
            [("Время", f"{self._place_elapsed * 1000:.1f} мс"),
             ("F = Σ r·d", f"{_fmt(f0, 2)} → {_fmt(f1, 2)} ({_fmt(pct, 2)} %)"),
             ("Длина резинок", f"{_fmt(p.before_ratsnest_length, 2)} → {_fmt(rats, 2)} мм"),
             ("Связей", f"{pairs} пар r>0, {len(self.doc.rats)} резинок"),
             ("Шагов", str(len(p.steps)))])

    def _show_opt_result(self, r: co.OptimizeResult, prefix: str = "") -> None:
        self._last_result = r
        what = "сдвигов" if r.method == "local" else "перестановок"
        self._set_result(
            prefix or _METHOD_NAMES[r.method],
            [("Метод", _METHOD_NAMES[r.method]),
             ("Время", f"{r.elapsed_s * 1000:.1f} мс"),
             ("F = Σ r·d", f"{_fmt(r.F_before, 2)} → {_fmt(r.F_after, 2)} "
                           f"({_fmt(r.improvement_pct, 2)} %)"),
             ("Длина резинок", f"{_fmt(r.ratsnest_before, 2)} → {_fmt(r.ratsnest_after, 2)} мм"),
             ("Связей", f"{r.connections_count} пар r>0, {r.ratsnest_edges} резинок"),
             (f"Число {what}", f"{len(r.moves)} (итераций {r.iterations}, вычислений {r.evaluations})")])

    def _fill_compare(self) -> None:
        t = self.compare_table
        t.setUpdatesEnabled(False)
        try:
            t.setRowCount(len(self._compare))
            best = min((r.F_after for r in self._compare), default=None)
            bold = QFont(t.font())
            bold.setBold(True)
            right = Qt.AlignmentFlag.AlignRight
            for row, r in enumerate(self._compare):
                cells = [r.method, _fmt(r.F_before, 2), _fmt(r.F_after, 2),
                         _fmt(r.improvement_pct, 2), f"{r.elapsed_s * 1000:.1f}", str(r.iterations)]
                for c, text in enumerate(cells):
                    it = _item(text, right if c else None)
                    it.setToolTip(_METHOD_NAMES[r.method])
                    if best is not None and abs(r.F_after - best) < 1e-9:
                        it.setFont(bold)
                    t.setItem(row, c, it)
        finally:
            t.setUpdatesEnabled(True)

    def _fill_delta(self, r: co.OptimizeResult | None) -> None:
        """Матрица −ΔF первой итерации pairs-matrix (только подвижные корпуса)."""
        t = self.delta_table
        t.setUpdatesEnabled(False)
        try:
            t.clear()
            if r is None or r.first_delta is None or not r.movable:
                t.setRowCount(0)
                t.setColumnCount(0)
                return
            idx = {ref: i for i, ref in enumerate(r.refs)}
            mv = r.movable
            t.setRowCount(len(mv))
            t.setColumnCount(len(mv))
            t.setHorizontalHeaderLabels(mv)
            t.verticalHeader().setVisible(True)
            t.setVerticalHeaderLabels(mv)
            for i, a in enumerate(mv):
                for j, b in enumerate(mv):
                    v = r.first_delta[idx[a]][idx[b]]
                    it = _item("·" if a == b else ("—" if v is None else _fmt(v)),
                               Qt.AlignmentFlag.AlignCenter)
                    if a != b and v is not None and v > 1e-9:
                        it.setBackground(QBrush(_HL))
                    t.setItem(i, j, it)
            t.horizontalHeader().setMinimumSectionSize(46)
            t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        finally:
            t.setUpdatesEnabled(True)

    # --- протокол -----------------------------------------------------------------------------
    def protocol_text(self) -> str:
        """Протокол Markdown: размещение (если было) + обратные размещения и оптимизации в
        порядке выполнения + сравнение методов."""
        parts: list[str] = []
        if self.placer is not None and self.placer.steps:
            parts.append(cp.protocol_markdown(self.placer))
        elif self._place_md:
            parts.append(self._place_md)
        for r in self._opt_results:
            parts.append(rp.protocol_markdown(r) if isinstance(r, rp.ReverseResult)
                         else co.protocol_markdown(r))
        if self._compare:
            parts.append("# Сравнение методов улучшения размещения\n\n" + co.compare_markdown(self._compare))
            parts += [co.protocol_markdown(r) for r in self._compare]
        if not parts:
            raise ValueError("ни размещения, ни обратного размещения, ни оптимизации ещё не было")
        return "\n".join(parts)

    def save_protocol(self, path: str | PathLike[str]) -> Path:
        """Записать протокол: ``.csv`` — таблица шагов размещения (``;``), иначе Markdown
        (размещение, обратное размещение, оптимизация)."""
        p = Path(path).expanduser()
        if p.suffix.lower() == ".csv":
            if self.placer is None or not self.placer.steps:
                raise ValueError("шагов размещения ещё не было (CSV — только для шагов размещения)")
            text = cp.protocol_csv(self.placer)
        else:
            text = self.protocol_text()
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
