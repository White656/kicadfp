"""Метод обратного размещения корпусов (раздел 3.4).

Сначала оцениваются все размещаемые элементы E = {e_1 … e_n} и все свободные позиции
P = {p_1 … p_m}, затем элементы ставятся одновременно. По матрице соединений R = ||r_ij||
(:func:`conn_placement.connection_matrix`, формула 3.3.2) и матрице расстояний между
позициями D = ||d_jk||::

    c_i = Σ_j r_ij        (3.4.1) — суммарная связность элемента со всеми остальными
    d_j = Σ_k d_jk        (3.4.2) — суммарное расстояние позиции до всех остальных позиций

Оценки c_i упорядочиваются по возрастанию, d_j — по убыванию (ничьи — по номеру, в обоих
списках по возрастанию); из условия минимальности скалярного произведения векторов C и D
элемент e_ik ставится в позицию p_jk: наименее связанный — в самую удалённую позицию,
наиболее связанный — в центральную (с наименьшей d_j). Если позиций больше, чем элементов,
сначала остаются n позиций с наименьшими d_j (самые центральные).

Позиции — равномерная решётка внутри монтажной области (контур Edge.Cuts с отступом
``edge_margin`` А со всех сторон, учитывается непрямоугольный контур). Шаг решётки — не
меньше (наибольшая ширина подвижного габарита + Б) × (наибольшая высота + Б), округлённый
вверх до кратного шагу сетки С; центры позиций — кратны С. Поэтому любой подвижный корпус,
поставленный центром габарита в любую позицию, отстоит от соседей не меньше чем на Б.
Позиции, у которых такой габарит выходит из области или ближе Б к неподвижному корпусу,
отбрасываются. Заблокированные корпуса и ``fixed_refs`` не двигаются и служат препятствиями.

Публичный API::

    reverse_assign(c, d) -> list[int]                 (pos[i] — номер позиции элемента i)
    reverse_place(board, matrix=None, *, grid=1.27, spacing=1.0, edge_margin=0.5,
                  metric='euclid', fixed_refs=()) -> ReverseResult
    protocol_markdown(result) -> str     protocol_csv(result) -> str
"""

from __future__ import annotations

import csv
import dataclasses
import io
import math
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from .conn_placement import (METRICS, ConnMatrix, _center, _check_metric, _distance, _fmt,
                             _md_table, connection_matrix, ratsnest_length, weighted_length)
from .connectivity import ratsnest
from .model import Board, edge_bbox, fp_bbox, outline_polygon
from .placement import _inside_poly

__all__ = ["ReverseRow", "ReverseResult", "reverse_assign", "reverse_place",
           "protocol_markdown", "protocol_csv"]

_EPS = 1e-9

BBox = tuple[float, float, float, float]
Point = tuple[float, float]


# ---------------------------------------------------------------------------
# Правило учебника
# ---------------------------------------------------------------------------

def reverse_assign(c: Sequence[float], d: Sequence[float]) -> list[int]:
    """Назначение элементов позициям по методу обратного размещения.

    ``c`` — оценки элементов c_i (3.4.1), ``d`` — оценки позиций d_j (3.4.2),
    ``len(d) >= len(c)``. Возвращает ``pos``: ``pos[i]`` — номер позиции элемента i.
    Если позиций больше, остаются ``len(c)`` позиций с наименьшими d_j (ничья — меньший
    номер). Затем элементы по возрастанию c_i ставятся в позиции по убыванию d_j
    (ничьи в обоих списках — по номеру по возрастанию)."""
    n, m = len(c), len(d)
    if m < n:
        raise ValueError(f"позиций меньше, чем элементов: m={m}, n={n}")
    dk = [round(float(v), 9) for v in d]
    ck = [round(float(v), 9) for v in c]
    keep = sorted(range(m), key=lambda j: (dk[j], j))[:n]
    positions = sorted(keep, key=lambda j: (-dk[j], j))
    elements = sorted(range(n), key=lambda i: (ck[i], i))
    pos = [0] * n
    for e, p in zip(elements, positions):
        pos[e] = p
    return pos


# ---------------------------------------------------------------------------
# Результат
# ---------------------------------------------------------------------------

@dataclass
class ReverseRow:
    """Строка назначения: элемент ``ref`` с оценкой ``c`` (c_i) поставлен в позицию ``slot``
    с оценкой ``d`` (d_j); ``x``, ``y`` — центр позиции, мм."""

    ref: str
    c: float
    slot: int
    d: float
    x: float
    y: float


@dataclass
class ReverseResult:
    """Итог обратного размещения.

    ``F_before``/``F_after`` — Σ_{i<j} r_ij·d(p_i, p_j) до и после; ``ratsnest_*`` — длина
    линий связей, мм; ``slots_total`` — число позиций m; ``slots`` — их центры; ``cell`` —
    шаг решётки (ширина, высота), мм; ``placed`` — переставленные корпуса, ``fixed`` —
    оставшиеся на месте; ``rows`` — назначения от наиболее связанного элемента к наименее
    связанному; ``connections_count`` — число пар с r_ij > 0; ``ratsnest_edges`` — число
    рёбер ratsnest."""

    F_before: float
    F_after: float
    improvement_pct: float
    ratsnest_before: float
    ratsnest_after: float
    elapsed_s: float
    slots_total: int
    placed: list[str]
    fixed: list[str]
    rows: list[ReverseRow]
    connections_count: int
    ratsnest_edges: int
    params: dict
    method: str = "reverse"
    slots: list[Point] = field(default_factory=list, repr=False)
    slot_d: list[float] = field(default_factory=list, repr=False)
    cell: tuple[float, float] = (0.0, 0.0)


# ---------------------------------------------------------------------------
# Позиции
# ---------------------------------------------------------------------------

def _lattice(eb: BBox, poly, margin: float, size: tuple[float, float],
             cell: tuple[float, float], grid: float, obstacles: list[BBox],
             spacing: float) -> list[Point]:
    """Центры позиций решётки: габарит ``size`` с центром в позиции — внутри области и не
    ближе ``spacing`` к препятствиям. Порядок — по строкам сверху вниз, слева направо."""
    w, h = size
    cw, ch = cell
    out: list[Point] = []
    axes = []
    for lo, hi, half, step in ((eb[0] + margin, eb[2] - margin, w / 2, cw),
                               (eb[1] + margin, eb[3] - margin, h / 2, ch)):
        first = math.ceil((lo + half) / grid - _EPS) * grid
        last = hi - half
        if last < first - _EPS:
            axes.append([])
            continue
        count = int(math.floor((last - first) / step + _EPS)) + 1
        # остаток делится пополам (кратно С) — решётка по центру области
        spare = last - (first + (count - 1) * step)
        shift = math.floor(spare / 2 / grid + _EPS) * grid
        axes.append([round(first + shift + k * step, 9) for k in range(count)])
    xs, ys = axes
    s = spacing - _EPS
    a = margin - 1e-6        # габарит с отступом А — строго внутри контура (граница не в счёт)
    for y in ys:
        for x in xs:
            box = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
            if poly is not None and not _inside_poly(
                    (box[0] - a, box[1] - a, box[2] + a, box[3] + a), poly):
                continue
            if any(box[0] < q[2] + s and box[2] + s > q[0] and box[1] < q[3] + s
                   and box[3] + s > q[1] for q in obstacles):
                continue
            out.append((x, y))
    return out


def _axis_sums(vals: list[float]) -> dict[float, float]:
    """Для каждого значения v из ``vals`` — Σ_k |v − vals_k| (префиксные суммы, O(n log n))."""
    s = sorted(vals)
    pre = [0.0]
    for v in s:
        pre.append(pre[-1] + v)
    out: dict[float, float] = {}
    import bisect
    total, n = pre[-1], len(s)
    for v in set(vals):
        k = bisect.bisect_left(s, v)
        out[v] = v * k - pre[k] + (total - pre[k]) - v * (n - k)
    return out


def _pack_by_d(eb: BBox, poly, margin: float, grid: float, boxes: list[BBox], c: list[float],
               obstacles: list[BBox], spacing: float, metric: str
               ) -> tuple[list[Point], list[float], list[int]]:
    """Обратное размещение корпусов разного размера. Позиции — узлы сетки ``grid`` в
    монтажной области; d_j = Σ_k d(p_j, p_k) по всем узлам (для евклидовой метрики узлы
    упорядочиваются по манхэттенской сумме — порядок «центр → края» тот же, а считать её
    можно за O(n log n)). Элементы по убыванию c_i (ничья — меньший номер) ставятся центром
    габарита в свободный узел с наименьшим d_j, где габарит внутри области и не ближе
    ``spacing`` к уже поставленным и неподвижным. Возвращает (позиции элементов, их d_j,
    pos) — pos[i] = номер позиции элемента i в возвращённом списке."""
    x0 = math.ceil((eb[0] + margin) / grid - _EPS) * grid
    y0 = math.ceil((eb[1] + margin) / grid - _EPS) * grid
    nx = int(math.floor((eb[2] - margin - x0) / grid + _EPS)) + 1
    ny = int(math.floor((eb[3] - margin - y0) / grid + _EPS)) + 1
    xs = [round(x0 + k * grid, 9) for k in range(max(nx, 0))]
    ys = [round(y0 + k * grid, 9) for k in range(max(ny, 0))]
    if not xs or not ys:
        raise ValueError("недостаточно позиций: монтажная область пуста; уменьшите А")
    sx = _axis_sums(xs)
    sy = _axis_sums(ys)
    nodes = sorted(((sx[x] * len(ys) + sy[y] * len(xs), y, x) for y in ys for x in xs))
    a = margin - 1e-6
    s = spacing - _EPS
    placed: list[BBox] = list(obstacles)
    order = sorted(range(len(c)), key=lambda i: (-round(c[i], 9), i))
    slots: list[Point] = []
    ds: list[float] = []
    pos = [0] * len(c)
    for i in order:
        b = boxes[i]
        hw, hh = (b[2] - b[0]) / 2, (b[3] - b[1]) / 2
        for d, y, x in nodes:
            box = (x - hw, y - hh, x + hw, y + hh)
            if box[0] < eb[0] + a or box[2] > eb[2] - a or box[1] < eb[1] + a \
                    or box[3] > eb[3] - a:
                continue
            if poly is not None and not _inside_poly(
                    (box[0] - a, box[1] - a, box[2] + a, box[3] + a), poly):
                continue
            if any(box[0] < q[2] + s and box[2] + s > q[0] and box[1] < q[3] + s
                   and box[3] + s > q[1] for q in placed):
                continue
            placed.append(box)
            pos[i] = len(slots)
            slots.append((x, y))
            ds.append(d * grid / grid)
            break
        else:
            raise ValueError(f"недостаточно позиций: не поместилось корпусов — "
                             f"{len(c) - len(slots)}; уменьшите А/Б или увеличьте плату")
    return slots, ds, pos


# ---------------------------------------------------------------------------
# Размещение
# ---------------------------------------------------------------------------

def reverse_place(board: Board, matrix: Optional[ConnMatrix] = None, *, grid: float = 1.27,
                  spacing: float = 1.0, edge_margin: float = 0.5, metric: str = "euclid",
                  fixed_refs: Iterable[str] = ()) -> ReverseResult:
    """Разместить подвижные корпуса методом обратного размещения. Плата меняется на месте.

    ``matrix`` — матрица соединений (:func:`connection_matrix`; может быть построена по другой
    копии платы с тем же порядком корпусов — привязывается к этой плате); ``None`` —
    строится по плате. c_i = Σ_j r_ij по всем корпусам (3.4.1); d_j = Σ_k d(p_j, p_k) по всем
    m позициям (3.4.2). Корпус ставится центром габарита в центр позиции, ориентация не
    меняется. ``ValueError`` — нет контура или позиций меньше, чем подвижных корпусов."""
    t0 = time.perf_counter()
    _check_metric(metric)
    if not grid or grid <= 0:
        raise ValueError("шаг сетки должен быть > 0")
    if spacing < 0 or edge_margin < 0:
        raise ValueError("отступ А и зазор Б должны быть ≥ 0")
    eb = edge_bbox(board)
    if eb is None:
        raise ValueError("у платы нет контура Edge.Cuts: расставлять корпуса некуда")
    if matrix is None:
        matrix = connection_matrix(board)
    if len(matrix.refs) != len(board.footprints):
        raise ValueError("матрица соединений построена для другой платы")
    if any(a is not b for a, b in zip(matrix.footprints, board.footprints)):
        # матрица построена по другой копии платы: привязать её к корпусам этой платы,
        # иначе F до/после считается по чужим положениям
        matrix = dataclasses.replace(matrix, footprints=list(board.footprints))
    fixed_set = set(fixed_refs)
    refs = matrix.refs
    for ref in fixed_set:
        if ref not in refs:
            raise ValueError(f"нет корпуса {ref!r} на плате")
    fps = list(board.footprints)
    n = len(fps)
    movable = [i for i, fp in enumerate(fps) if not fp.locked and refs[i] not in fixed_set]
    fixed = [i for i in range(n) if i not in set(movable)]

    rn0 = ratsnest(board)[0]
    f0 = weighted_length(board, matrix, metric)
    rnl0 = sum(e.length for e in rn0)

    # 3.4.1: c_i по всей матрице R
    c_all = [sum(row) for row in matrix.r]

    # позиции
    slack = 2 * board.snap
    boxes = {i: fp_bbox(fps[i]) for i in movable}
    max_w = max((b[2] - b[0] for b in boxes.values()), default=0.0)
    max_h = max((b[3] - b[1] for b in boxes.values()), default=0.0)
    cw = math.ceil((max_w + spacing + slack) / grid - _EPS) * grid
    ch = math.ceil((max_h + spacing + slack) / grid - _EPS) * grid
    cw, ch = max(cw, grid), max(ch, grid)
    obstacles = [fp_bbox(fps[i]) for i in fixed]
    slots: list[Point] = []
    if movable:
        slots = _lattice(eb, outline_polygon(board), edge_margin + slack, (max_w, max_h),
                         (cw, ch), grid, obstacles, spacing + slack)
    m = len(slots)
    c_mov = [c_all[i] for i in movable]
    packed = False
    if m < len(movable):
        # корпуса разного размера: решётка под наибольший габарит не вмещает все корпуса.
        # Позиции — узлы сетки С; d_j (3.4.2) — по всем узлам; элементы по убыванию c_i
        # ставятся в свободный узел с наименьшим d_j, где габарит помещается с зазором Б.
        slots, d_all, pos = _pack_by_d(eb, outline_polygon(board), edge_margin + slack, grid,
                                       [boxes[i] for i in movable], c_mov, obstacles,
                                       spacing + slack, metric)
        m = len(slots)
        packed = True
    else:
        # 3.4.2: d_j по всем m позициям
        d_all = [sum(_distance(p, q, metric) for q in slots) for p in slots]
        pos = reverse_assign(c_mov, d_all)

    snap = board.snap_value
    for k, i in enumerate(movable):
        sx, sy = slots[pos[k]]
        cx, cy = _center(fps[i])
        fp = fps[i]
        fp.x, fp.y = snap(fp.x + sx - cx), snap(fp.y + sy - cy)

    # строки — в порядке назначения от наиболее связанного к наименее связанному
    ck = [round(v, 9) for v in c_mov]
    order = sorted(range(len(movable)), key=lambda k: (ck[k], k), reverse=True)
    rows = [ReverseRow(refs[movable[k]], c_mov[k], pos[k], d_all[pos[k]],
                       slots[pos[k]][0], slots[pos[k]][1]) for k in order]

    f1 = weighted_length(board, matrix, metric)
    rn1 = ratsnest_length(board)
    pairs = sum(1 for i in range(n) for j in range(i + 1, n) if matrix.r[i][j] > 0)
    params = {"grid": grid, "spacing": spacing, "edge_margin": edge_margin, "metric": metric,
              "fixed_refs": sorted(fixed_set), "lam": matrix.lam,
              "ignored_nets": list(matrix.ignored), "cell": (cw, ch), "max_size": (max_w, max_h),
              "packed": packed}
    return ReverseResult(f0, f1, (f0 - f1) / f0 * 100 if f0 > _EPS else 0.0, rnl0, rn1,
                         time.perf_counter() - t0, m, [refs[i] for i in movable],
                         [refs[i] for i in fixed], rows, pairs, len(rn0), params,
                         slots=slots, slot_d=d_all, cell=(cw, ch))


# ---------------------------------------------------------------------------
# Протокол
# ---------------------------------------------------------------------------

def protocol_markdown(result: ReverseResult) -> str:
    """Протокол обратного размещения в Markdown: параметры, таблица назначений
    (Элемент | c_i | Позиция | d_j | X | Y), F и длина линий связей до/после, время."""
    p = result.params
    cw, ch = result.cell
    lines = ["# Метод обратного размещения", "", "## Параметры", "",
             "- c_i = Σ_j r_ij (3.4.1) — по возрастанию; d_j = Σ_k d_jk (3.4.2) — по убыванию; "
             "e_ik → p_jk",
             f"- А — отступ от контура: {_fmt(p.get('edge_margin'))} мм",
             f"- Б — зазор между корпусами: {_fmt(p.get('spacing'))} мм",
             f"- С — шаг сетки: {_fmt(p.get('grid'))} мм",
             f"- Метрика: {METRICS.get(p.get('metric'), p.get('metric'))}",
             f"- λ = {p.get('lam')}",
             f"- Шаг решётки позиций: {_fmt(cw)} × {_fmt(ch)} мм; позиций m = "
             f"{result.slots_total}, размещаемых корпусов n = {len(result.placed)}",
             f"- Неподвижные: {', '.join(result.fixed) or '—'}"]
    if p.get("ignored_nets"):
        lines.append("- Не учтены цепи: " + ", ".join(p["ignored_nets"]))
    lines += [f"- Число связей: пар с r_ij > 0 — {result.connections_count}, рёбер ratsnest — "
              f"{result.ratsnest_edges}", "", "## Назначения", "",
              "(от наиболее связанного элемента к наименее связанному)", ""]
    if result.rows:
        lines += _md_table(["Элемент", "c_i", "Позиция", "d_j", "X, мм", "Y, мм"],
                           [[r.ref, _fmt(r.c), f"p{r.slot + 1}", _fmt(r.d),
                             _fmt(r.x, 4), _fmt(r.y, 4)] for r in result.rows])
    else:
        lines.append("Подвижных корпусов нет.")
    lines += ["", "## Итог", "",
              f"- F = Σ r_ij·d_ij: {_fmt(result.F_before)} → {_fmt(result.F_after)} "
              f"(улучшение {result.improvement_pct:.2f} %)",
              f"- Длина линий связей: {_fmt(result.ratsnest_before)} → "
              f"{_fmt(result.ratsnest_after)} мм",
              f"- Время: {result.elapsed_s * 1000:.1f} мс", ""]
    return "\n".join(lines)


def protocol_csv(result: ReverseResult) -> str:
    """Таблица назначений в CSV (разделитель «;»): элемент, c_i, позиция, d_j, X, Y."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\n")
    w.writerow(["элемент", "c_i", "позиция", "d_j", "x", "y"])
    for r in result.rows:
        w.writerow([r.ref, _fmt(r.c, 6), r.slot + 1, _fmt(r.d, 6), _fmt(r.x, 4), _fmt(r.y, 4)])
    return buf.getvalue()
