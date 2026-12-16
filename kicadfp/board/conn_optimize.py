"""Улучшение готового размещения корпусов (итерационные методы).

Целевая функция — взвешенная длина связей между центрами габаритов корпусов::

    F = Σ_{i<j} r_ij · d(p_i, p_j)          (как :func:`conn_placement.weighted_length`)

Методы (:data:`METHODS`):

* ``local`` — :func:`local_shift`: локальные сдвиги на ±шаг сетки (4 или 8 направлений),
  детерминированный спуск (отжиг при нулевой температуре); ``temperature > 0`` — имитация
  отжига с фиксированным ``seed``.
* ``pairs-classic`` — :func:`pairwise_classic`: парные перестановки (Селютин), для каждой пары
  ПОЛНЫЙ пересчёт F, выполняется перестановка с наибольшим улучшением.
* ``pairs-matrix`` — :func:`pairwise_matrix`: то же через матрицы D и R, приращение только по
  затронутым слагаемым::

      ΔF_ij = F' − F = Σ_{k≠i,j} (r_ik − r_jk) · (d(p_j, p_k) − d(p_i, p_k))

  (улучшение = −ΔF_ij > 0). Результат совпадает с ``pairs-classic``.

Допустимость позиции: габарит внутри контура Edge.Cuts с отступом ``edge_margin`` (А), зазор
между габаритами ≥ ``spacing`` (Б), сдвиги — кратно шагу ``grid`` (С). Перестановка меняет
центры корпусов местами (у корпусов разного размера начало может сойти с сетки; если корпус
не влезает — пара пропускается). Заблокированные корпуса, ``fixed_refs`` и корпуса вне контура
не двигаются (но участвуют в F).

Публичный API::

    local_shift(board, matrix=None, *, grid=1.27, spacing=1.0, edge_margin=0.5, metric='euclid',
                directions=8, max_passes=200, temperature=0.0, cooling=0.95, seed=0,
                fixed_refs=()) -> OptimizeResult
    pairwise_classic(board, matrix=None, *, spacing, edge_margin, metric, max_iter=1000,
                     fixed_refs=(), grid=1.27) -> OptimizeResult
    pairwise_matrix(...)  — те же параметры, что у pairwise_classic
    optimize(board, method, **params) -> OptimizeResult
    compare_methods(board, methods=METHODS, place=None, **params) -> list[OptimizeResult]
    compare_markdown(results) -> str
    protocol_markdown(result) -> str
"""

from __future__ import annotations

import dataclasses
import math
import random
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from .connectivity import ratsnest
from .conn_placement import (ConnMatrix, _center, _check_metric, _distance, _md_table,
                             connection_matrix, weighted_length)
from .model import Board, edge_bbox, fp_bbox, outline_polygon
from .placement import _inside_poly

__all__ = ["METHODS", "Move", "OptimizeResult", "local_shift", "pairwise_classic",
           "pairwise_matrix", "optimize", "compare_methods", "compare_markdown",
           "protocol_markdown"]

METHODS = ("local", "pairs-classic", "pairs-matrix")
_EPS = 1e-9

BBox = tuple[float, float, float, float]
Point = tuple[float, float]


@dataclass
class Move:
    """Выполненное действие: ``kind`` — ``'shift'`` | ``'swap'``; ``refs`` — корпуса;
    ``dx``, ``dy`` — сдвиг (для shift), ``delta`` — ΔF (отрицательное — улучшение),
    ``f`` — F после действия, ``iteration`` — номер прохода/итерации."""

    kind: str
    refs: tuple[str, ...]
    delta: float
    f: float
    iteration: int
    dx: float = 0.0
    dy: float = 0.0

    def text(self) -> str:
        if self.kind == "swap":
            return f"{self.refs[0]} ↔ {self.refs[1]}"
        return f"{self.refs[0]} сдвиг ({self.dx:+g}; {self.dy:+g}) мм"


@dataclass
class OptimizeResult:
    """Итог улучшения размещения.

    ``connections_count`` — число пар с r_ij > 0; ``ratsnest_edges`` — число рёбер ratsnest;
    ``evaluations`` — число вычислений F (classic, local) или приращений ΔF (matrix);
    ``first_delta`` — матрица улучшений −ΔF первой итерации (pairs-matrix; ``None`` —
    перестановка недопустима или элемент неподвижен)."""

    method: str
    F_before: float
    F_after: float
    improvement_pct: float
    iterations: int
    moves: list[Move]
    elapsed_s: float
    connections_count: int
    ratsnest_edges: int
    ratsnest_before: float
    ratsnest_after: float
    evaluations: int
    params: dict
    movable: list[str]
    refs: list[str] = field(default_factory=list)
    first_delta: Optional[list[list[Optional[float]]]] = field(default=None, repr=False)


# ---------------------------------------------------------------------------
# Состояние
# ---------------------------------------------------------------------------

class _State:
    """Центры и габариты корпусов, проверка допустимости позиций."""

    def __init__(self, board: Board, matrix: Optional[ConnMatrix], spacing: float,
                 edge_margin: float, metric: str, fixed_refs: Iterable[str]) -> None:
        _check_metric(metric)
        eb = edge_bbox(board)
        if eb is None:
            raise ValueError("у платы нет контура Edge.Cuts")
        if matrix is None:
            matrix = connection_matrix(board)
        if len(matrix.refs) != len(board.footprints):
            raise ValueError("матрица соединений построена для другой платы")
        if any(a is not b for a, b in zip(matrix.footprints, board.footprints)):
            # матрица построена по другой копии платы (панель оптимизирует копию): привязать
            # её к корпусам этой платы, иначе F до/после считается по чужим положениям
            matrix = dataclasses.replace(matrix, footprints=list(board.footprints))
        self.board, self.m, self.metric = board, matrix, metric
        self.eb, self.poly = eb, outline_polygon(board)
        self.spacing, self.margin = float(spacing), float(edge_margin)
        self.fps = list(board.footprints)
        self.n = len(self.fps)
        self.c: list[Point] = []
        self.off: list[BBox] = []
        for fp in self.fps:
            b = fp_bbox(fp)
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            self.c.append((cx, cy))
            self.off.append((b[0] - cx, b[1] - cy, b[2] - cx, b[3] - cy))
        self.c0 = list(self.c)
        fixed = set(fixed_refs)
        self.movable = [i for i, fp in enumerate(self.fps)
                        if not fp.locked and matrix.refs[i] not in fixed
                        and self._inside(self.box(i, self.c[i]))]
        self.evals = 0

    def box(self, i: int, c: Point) -> BBox:
        o = self.off[i]
        return c[0] + o[0], c[1] + o[1], c[0] + o[2], c[1] + o[3]

    def _inside(self, b: BBox) -> bool:
        eb, mg = self.eb, self.margin - _EPS
        if b[0] < eb[0] + mg or b[2] > eb[2] - mg or b[1] < eb[1] + mg or b[3] > eb[3] - mg:
            return False
        return self.poly is None or _inside_poly(b, self.poly)

    def _clash(self, b: BBox, q: BBox) -> bool:
        s = self.spacing - _EPS
        return b[0] < q[2] + s and b[2] + s > q[0] and b[1] < q[3] + s and b[3] + s > q[1]

    def feasible(self, new: dict[int, Point]) -> bool:
        """Допустимы ли новые центры ``new`` (остальные корпуса — на месте)."""
        boxes = {i: self.box(i, c) for i, c in new.items()}
        for i, b in boxes.items():
            if not self._inside(b):
                return False
            for k in range(self.n):
                if k == i:
                    continue
                q = boxes[k] if k in boxes else self.box(k, self.c[k])
                if self._clash(b, q):
                    return False
        return True

    def d(self, a: Point, b: Point) -> float:
        return _distance(a, b, self.metric)

    def F(self, c: Optional[Sequence[Point]] = None) -> float:
        """Полный пересчёт F."""
        c = self.c if c is None else c
        r = self.m.r
        self.evals += 1
        return sum(r[i][j] * self.d(c[i], c[j]) for i in range(self.n)
                   for j in range(i + 1, self.n) if r[i][j])

    def apply(self) -> None:
        """Записать центры в корпуса платы."""
        snap = self.board.snap_value
        for i, fp in enumerate(self.fps):
            dx, dy = self.c[i][0] - self.c0[i][0], self.c[i][1] - self.c0[i][1]
            if abs(dx) > _EPS or abs(dy) > _EPS:
                fp.x, fp.y = snap(fp.x + dx), snap(fp.y + dy)


def _finish(method: str, st: _State, f0: float, rn0: float, edges: int, iters: int,
            moves: list[Move], t0: float, params: dict, first=None) -> OptimizeResult:
    st.apply()
    f1 = weighted_length(st.board, st.m, st.metric)
    rn = ratsnest(st.board)[0]
    m = st.m
    pairs = sum(1 for i in range(st.n) for j in range(i + 1, st.n) if m.r[i][j] > 0)
    return OptimizeResult(method, f0, f1, (f0 - f1) / f0 * 100 if f0 > _EPS else 0.0, iters,
                          moves, time.perf_counter() - t0, pairs, edges,
                          rn0, sum(e.length for e in rn), st.evals, params,
                          [m.refs[i] for i in st.movable], list(m.refs), first)


def _start(board, matrix, spacing, edge_margin, metric, fixed_refs):
    t0 = time.perf_counter()
    st = _State(board, matrix, spacing, edge_margin, metric, fixed_refs)
    rn = ratsnest(board)[0]
    f0 = weighted_length(board, st.m, metric)
    return t0, st, f0, sum(e.length for e in rn), len(rn)


# ---------------------------------------------------------------------------
# 1. Локальные сдвиги
# ---------------------------------------------------------------------------

def local_shift(board: Board, matrix: Optional[ConnMatrix] = None, *, grid: float = 1.27,
                spacing: float = 1.0, edge_margin: float = 0.5, metric: str = "euclid",
                directions: int = 8, max_passes: int = 200, temperature: float = 0.0,
                cooling: float = 0.95, seed: int = 0,
                fixed_refs: Iterable[str] = ()) -> OptimizeResult:
    """Локальная оптимизация сдвигами на ±``grid`` (``directions`` = 4 или 8).

    За проход для каждого подвижного корпуса берётся лучший допустимый сдвиг; при
    ``temperature == 0`` принимается только улучшающий (спуск, проходы — пока есть улучшения),
    иначе — по правилу Метрополиса exp(−ΔF/T) с охлаждением T ← T·``cooling`` (seed
    фиксирован), в конце возвращается лучшее найденное размещение. Плата меняется на месте."""
    if directions not in (4, 8):
        raise ValueError("directions: 4 или 8")
    if not grid or grid <= 0:
        raise ValueError("шаг сетки должен быть > 0")
    t0, st, f0, rn0, edges = _start(board, matrix, spacing, edge_margin, metric, fixed_refs)
    params = {"grid": grid, "spacing": spacing, "edge_margin": edge_margin, "metric": metric,
              "directions": directions, "max_passes": max_passes, "temperature": temperature,
              "cooling": cooling, "seed": seed, "fixed_refs": list(fixed_refs)}
    steps = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    if directions == 8:
        steps += [(1, 1), (1, -1), (-1, 1), (-1, -1)]
    r, refs = st.m.r, st.m.refs
    rng = random.Random(seed)
    T = float(temperature)
    f = f0
    best_f, best_c = f0, list(st.c)
    moves: list[Move] = []
    passes = 0
    for passes in range(1, max_passes + 1):
        changed = False
        for i in st.movable:
            ci = st.c[i]
            links = [(k, r[i][k]) for k in range(st.n) if k != i and r[i][k]]
            if not links:
                continue
            base = sum(w * st.d(ci, st.c[k]) for k, w in links)
            best = None
            for sx, sy in steps:
                nc = (ci[0] + sx * grid, ci[1] + sy * grid)
                st.evals += 1
                delta = sum(w * st.d(nc, st.c[k]) for k, w in links) - base
                if best is not None and delta >= best[0] - _EPS:
                    continue
                if st.feasible({i: nc}):
                    best = (delta, nc, sx * grid, sy * grid)
            if best is None:
                continue
            delta = best[0]
            ok = delta < -_EPS or (T > _EPS and rng.random() < math.exp(-delta / T))
            if not ok:
                continue
            st.c[i] = best[1]
            f += delta
            changed = changed or delta < -_EPS
            moves.append(Move("shift", (refs[i],), delta, f, passes, best[2], best[3]))
            if f < best_f - _EPS:
                best_f, best_c = f, list(st.c)
        if T > _EPS:
            T *= cooling
            if T < 1e-3 and not changed:
                break
        elif not changed:
            break
    st.c = best_c
    return _finish("local", st, f0, rn0, edges, passes, moves, t0, params)


# ---------------------------------------------------------------------------
# 2–3. Парные перестановки
# ---------------------------------------------------------------------------

def _swap_ok(st: _State, i: int, j: int) -> bool:
    return st.feasible({i: st.c[j], j: st.c[i]})


def _pair_params(grid, spacing, edge_margin, metric, max_iter, fixed_refs) -> dict:
    return {"grid": grid, "spacing": spacing, "edge_margin": edge_margin, "metric": metric,
            "max_iter": max_iter, "fixed_refs": list(fixed_refs)}


def pairwise_classic(board: Board, matrix: Optional[ConnMatrix] = None, *, grid: float = 1.27,
                     spacing: float = 1.0, edge_margin: float = 0.5, metric: str = "euclid",
                     max_iter: int = 1000, fixed_refs: Iterable[str] = ()) -> OptimizeResult:
    """Парные перестановки, классический вариант: для каждой пары подвижных (i, j) меняем
    центры местами, проверяем допустимость и ПОЛНОСТЬЮ пересчитываем F; выполняем перестановку
    с наибольшим улучшением; повторяем, пока есть улучшение. Плата меняется на месте."""
    t0, st, f0, rn0, edges = _start(board, matrix, spacing, edge_margin, metric, fixed_refs)
    refs = st.m.refs
    f = st.F()
    moves: list[Move] = []
    it = 0
    mov = st.movable
    for it in range(1, max_iter + 1):
        best = None
        for a in range(len(mov)):
            for b in range(a + 1, len(mov)):
                i, j = mov[a], mov[b]
                if not _swap_ok(st, i, j):
                    continue
                c = list(st.c)
                c[i], c[j] = c[j], c[i]
                delta = st.F(c) - f
                key = (round(delta, 9), a, b)
                if best is None or key < best[0]:
                    best = (key, i, j, delta)
        if best is None or best[3] >= -_EPS:
            break
        _, i, j, delta = best
        st.c[i], st.c[j] = st.c[j], st.c[i]
        f = st.F()
        moves.append(Move("swap", (refs[i], refs[j]), delta, f, it))
    return _finish("pairs-classic", st, f0, rn0, edges, it, moves, t0,
                   _pair_params(grid, spacing, edge_margin, metric, max_iter, fixed_refs))


def pairwise_matrix(board: Board, matrix: Optional[ConnMatrix] = None, *, grid: float = 1.27,
                    spacing: float = 1.0, edge_margin: float = 0.5, metric: str = "euclid",
                    max_iter: int = 1000, fixed_refs: Iterable[str] = ()) -> OptimizeResult:
    """Парные перестановки через матрицы: D = ||d(p_i, p_k)||, R = ||r_ik||; для всех пар
    подвижных ΔF_ij = Σ_{k≠i,j} (r_ik − r_jk)(d_jk − d_ik) (только затронутые слагаемые);
    из матрицы приращений берётся наибольшее улучшение среди допустимых перестановок,
    выполняется, D пересчитывается; до отсутствия улучшений. Плата меняется на месте."""
    t0, st, f0, rn0, edges = _start(board, matrix, spacing, edge_margin, metric, fixed_refs)
    refs, r, n = st.m.refs, st.m.r, st.n
    mov = st.movable
    f = f0
    moves: list[Move] = []
    first = None
    it = 0
    for it in range(1, max_iter + 1):
        D = [[st.d(st.c[i], st.c[k]) for k in range(n)] for i in range(n)]
        cand = []
        for a in range(len(mov)):
            for b in range(a + 1, len(mov)):
                i, j = mov[a], mov[b]
                ri, rj, Di, Dj = r[i], r[j], D[i], D[j]
                st.evals += 1
                delta = sum((ri[k] - rj[k]) * (Dj[k] - Di[k])
                            for k in range(n) if k != i and k != j and (ri[k] or rj[k]))
                cand.append((round(delta, 9), a, b, i, j, delta))
        cand.sort()
        chosen = None
        if first is None:  # первая итерация: допустимость всех пар — для протокола
            first = [[None] * n for _ in range(n)]
            for key in cand:
                if _swap_ok(st, key[3], key[4]):
                    first[key[3]][key[4]] = first[key[4]][key[3]] = -key[5]
                    if chosen is None and key[5] < -_EPS:
                        chosen = key
        else:
            for key in cand:
                if key[5] >= -_EPS:
                    break
                if _swap_ok(st, key[3], key[4]):
                    chosen = key
                    break
        if chosen is None:
            break
        i, j, delta = chosen[3], chosen[4], chosen[5]
        st.c[i], st.c[j] = st.c[j], st.c[i]
        f += delta
        moves.append(Move("swap", (refs[i], refs[j]), delta, f, it))
    return _finish("pairs-matrix", st, f0, rn0, edges, it, moves, t0,
                   _pair_params(grid, spacing, edge_margin, metric, max_iter, fixed_refs), first)


# ---------------------------------------------------------------------------
# Общий вход, сравнение, протокол
# ---------------------------------------------------------------------------

_FUNCS = {"local": local_shift, "pairs-classic": pairwise_classic, "pairs-matrix": pairwise_matrix}


def optimize(board: Board, method: str, **params) -> OptimizeResult:
    """Улучшить размещение методом ``method`` (ключ :data:`METHODS`). Параметры — как у
    соответствующей функции; лишние (например ``directions`` для перестановок) игнорируются."""
    if method not in _FUNCS:
        raise ValueError(f"неизвестный метод {method!r}: допустимо {', '.join(METHODS)}")
    func = _FUNCS[method]
    names = func.__code__.co_varnames[:func.__code__.co_argcount + func.__code__.co_kwonlyargcount]
    return func(board, **{k: v for k, v in params.items() if k in names})


def compare_methods(board: Board, methods: Sequence[str] = METHODS, place: Optional[dict] = None,
                    **params) -> list[OptimizeResult]:
    """Прогнать каждый метод на своей копии платы (исходная не меняется). ``place`` — если
    задан, перед методами выполняется :func:`conn_autoplace` с этими параметрами (общий старт)."""
    base = board.copy()
    if place is not None:
        from .conn_placement import conn_autoplace
        conn_autoplace(base, **place)
    out = []
    for meth in methods:
        b = base.copy()
        out.append(optimize(b, meth, **params))
    return out


def _f(v: float, nd: int = 3) -> str:
    return f"{v:.{nd}f}"


def compare_markdown(results: Sequence[OptimizeResult]) -> str:
    """Сводная таблица методов (Markdown)."""
    rows = [[r.method, _f(r.F_before), _f(r.F_after), _f(r.improvement_pct, 2),
             str(r.iterations), str(len(r.moves)), str(r.evaluations), f"{r.elapsed_s * 1000:.1f}",
             _f(r.ratsnest_before), _f(r.ratsnest_after)] for r in results]
    head = ["метод", "F до", "F после", "улучшение, %", "итераций", "действий", "вычислений",
            "время, мс", "ratsnest до", "ratsnest после"]
    return "\n".join(_md_table(head, rows)) + "\n"


_TITLES = {"local": "Локальные сдвиги на шаг сетки",
           "pairs-classic": "Парные перестановки (классический вариант, полный пересчёт F)",
           "pairs-matrix": "Парные перестановки (через матрицы приращений ΔF)"}


def protocol_markdown(res: OptimizeResult) -> str:
    """Протокол метода: параметры А/Б/С, F до/после, время, связи, действия, матрица ΔF."""
    p = res.params
    out = [f"# {_TITLES.get(res.method, res.method)}", "",
           f"- А — отступ от контура: {p.get('edge_margin')} мм",
           f"- Б — зазор между корпусами: {p.get('spacing')} мм",
           f"- С — шаг сетки: {p.get('grid')} мм"
           + ("" if res.method == "local" else " (перестановки меняют центры местами)"),
           f"- метрика: {p.get('metric')}"]
    if res.method == "local":
        out.append(f"- направлений: {p.get('directions')}, температура: {p.get('temperature')}")
    out += [f"- подвижные корпуса: {', '.join(res.movable) or '—'}",
            f"- число связей: пар с r_ij > 0 — {res.connections_count}, рёбер ratsnest — "
            f"{res.ratsnest_edges}", "",
            f"F = Σ r_ij·d_ij: {_f(res.F_before)} → {_f(res.F_after)} "
            f"(улучшение {_f(res.improvement_pct, 2)} %)", "",
            f"Длина линий связей: {_f(res.ratsnest_before)} → {_f(res.ratsnest_after)} мм", "",
            f"Итераций: {res.iterations}, вычислений "
            f"{'приращений ΔF' if res.method == 'pairs-matrix' else 'F'}: {res.evaluations}, "
            f"время: {res.elapsed_s * 1000:.1f} мс", "", "## Действия", ""]
    if res.moves:
        out += _md_table(["№", "итерация", "действие", "ΔF", "F после"],
                         [[str(k), str(mv.iteration), mv.text(), _f(mv.delta), _f(mv.f)]
                          for k, mv in enumerate(res.moves, 1)])
    else:
        out.append("Улучшений не найдено.")
    if res.first_delta is not None and res.movable:
        idx = {r: i for i, r in enumerate(res.refs)}
        mv = res.movable
        out += ["", "## Матрица улучшений −ΔF первой итерации", "",
                "(положительное — перестановка уменьшает F; «—» — недопустима)", ""]
        rows = []
        for a in mv:
            row = [a]
            for b in mv:
                v = res.first_delta[idx[a]][idx[b]]
                row.append("·" if a == b else ("—" if v is None else _f(v)))
            rows.append(row)
        out += _md_table([""] + mv, rows)
    return "\n".join(out) + "\n"
