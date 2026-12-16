"""Последовательное размещение корпусов по связности (алгоритмы группы «по связности»).

Элементы — корпуса платы, связи — цепи площадок (``BoardPad.net > 0``). Размер цепи ρ_s —
число *разных* корпусов в ней; цепи с ρ_s < 2 не связывают элементы и не учитываются.
J_i — множество цепей элемента e_i.

Матрица соединений R = ||r_ij|| (формула 3.3.2)::

    r_ij = Σ_{s ∈ J_ij} ((ρ_s + λ) / ρ_s) · ω_s,      λ — целое, λ ≥ −1

E_k — уже размещённые элементы, Ē_k — ещё не размещённые, E — все. На каждом шаге
независимо выбираются элемент (по правилу, :data:`RULES`) и позиция для него: точка сетки
внутри контура Edge.Cuts без перекрытий с размещёнными, минимизирующая суммарную взвешенную
длину связей с ними ``L(p) = Σ_{j ∈ E_k} r_ij · d(p, p_j)``.

Публичный API::

    connection_matrix(board, lam=0, weights=None, ignore_nets=(), max_net_size=None) -> ConnMatrix
    ConnPlacer(board, rule='relative', lam=0, ...)   .step() / .run() / .reset() / .result()
    conn_autoplace(board, **opts) -> PlacementResult
    weighted_length(board, matrix, metric='euclid', pad_level=False) -> float
    ratsnest_length(board) -> float
    protocol_markdown(result | placer) -> str     protocol_csv(result | placer) -> str
"""

from __future__ import annotations

import csv
import fnmatch
import io
import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional, Sequence, Union

from .connectivity import ratsnest
from .model import Board, BoardFootprint, edge_bbox, fp_bbox, outline_polygon, pad_center
from .placement import _inside_poly, _spread

__all__ = [
    "RULES", "RuleInfo", "METRICS", "POWER_NET_PATTERNS", "NetInfo", "ConnMatrix",
    "connection_matrix", "Candidate", "StepRecord", "PlacementResult", "ConnPlacer",
    "conn_autoplace", "weighted_length", "ratsnest_length", "protocol_markdown", "protocol_csv",
    "natural_key", "FIRST_BY", "FIRST_AT", "pad_count_weights", "fp_area",
]

BBox = tuple[float, float, float, float]
Point = tuple[float, float]

_EPS = 1e-9


@dataclass(frozen=True)
class RuleInfo:
    """Правило выбора очередного элемента: ключ, русское название, номер формулы, формула."""

    key: str
    name: str
    formula: str
    expr: str


RULES: dict[str, RuleInfo] = {
    "kurtzberg": RuleInfo("kurtzberg", "Попарные связи (Куртзберг)", "3.3.1",
                          "c_i = max_{j∈E_k} r_ij"),
    "sum": RuleInfo("sum", "Суммарная связность с размещёнными", "3.3.3",
                    "c_i = Σ_{j∈E_k} r_ij"),
    "nets": RuleInfo("nets", "Число общих цепей с размещёнными", "3.3.4",
                     "c_i = |J_i ∩ ∪_{j∈E_k} J_j|"),
    "vazhenin": RuleInfo("vazhenin", "Правило Важенина", "3.3.5",
                         "c_i = Σ_{j∈E_k} r_ij − Σ_{j∈Ē_k} r_ij"),
    "relative": RuleInfo("relative", "Относительная связность", "3.3.6",
                         "c_i = Σ_{j∈E_k} r_ij / Σ_{j∈E} r_ij"),
}
"""Правила выбора элемента (порядок — как в учебнике)."""

METRICS: dict[str, str] = {"euclid": "евклидово", "manhattan": "манхэттенское"}
"""Метрики расстояния между позициями."""

FIRST_BY: dict[str, str] = {"connectivity": "по связности (max Σ_{j∈E} r_ij)",
                            "size": "по размеру (max площадь габарита)"}
"""Как выбрать первый элемент, если E₀ пусто и ``first_ref`` не задан."""

FIRST_AT: dict[str, str] = {"center": "в центр монтажной области",
                            "top-left": "в левый верхний угол монтажной области"}
"""Куда ставить первый элемент."""

POWER_NET_PATTERNS: tuple[str, ...] = ("GND*", "AGND*", "DGND*", "VCC*", "VDD*", "VSS*", "VEE*",
                                       "+*", "-*", "*/GND", "*/VCC")
"""Шаблоны имён цепей питания (без учёта регистра) — для ``ignore_nets``."""


def natural_key(s: str) -> tuple:
    """Ключ «естественной» сортировки: R2 < R10."""
    return tuple((0, int(t), "") if t.isdigit() else (1, 0, t.lower())
                 for t in re.split(r"(\d+)", s) if t)


def _fmt(v: Optional[float], nd: int = 3) -> str:
    if v is None:
        return "—"
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.{nd}f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------------------
# Матрица соединений
# ---------------------------------------------------------------------------

@dataclass
class NetInfo:
    """Цепь, связывающая элементы: код, имя, размер ρ_s, вес ω_s, коэффициент
    ((ρ_s + λ)/ρ_s)·ω_s и элементы (ref) в ней."""

    code: int
    name: str
    rho: int
    weight: float
    coef: float
    members: list[str]


@dataclass
class ConnMatrix:
    """Матрица соединений R (формула 3.3.2).

    ``refs`` — обозначения элементов (порядок корпусов платы; повторяющиеся/пустые
    обозначения получают суффикс ``#N``), ``r[i][j]`` — r_ij, ``footprints`` — корпуса в том же
    порядке, ``nets`` — учтённые цепи, ``elem_nets`` — J_i (имена цепей элемента),
    ``ignored`` — имена исключённых цепей (по имени, ρ_s > max_net_size или ρ_s < 2)."""

    refs: list[str]
    r: list[list[float]]
    lam: int
    footprints: list[BoardFootprint] = field(repr=False)
    nets: list[NetInfo] = field(default_factory=list)
    elem_nets: dict[str, set[str]] = field(default_factory=dict)
    ignored: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._idx = {r: i for i, r in enumerate(self.refs)}

    def index(self, ref: str) -> int:
        """Номер элемента в :attr:`refs`."""
        try:
            return self._idx[ref]
        except KeyError:
            raise KeyError(f"нет элемента {ref!r}") from None

    def value(self, a: str, b: str) -> float:
        """r_ij по обозначениям."""
        return self.r[self.index(a)][self.index(b)]

    def total(self, ref: str) -> float:
        """Σ_{j∈E} r_ij — суммарная связность элемента со всеми."""
        return sum(self.r[self.index(ref)])

    def as_dict(self) -> dict[str, dict[str, float]]:
        return {a: {b: self.r[i][j] for j, b in enumerate(self.refs)} for i, a in enumerate(self.refs)}


def _labels(board: Board) -> list[str]:
    counts: dict[str, int] = {}
    for fp in board.footprints:
        counts[fp.ref] = counts.get(fp.ref, 0) + 1
    seen: dict[str, int] = {}
    out = []
    for i, fp in enumerate(board.footprints):
        ref = fp.ref or "?"
        if not fp.ref or counts[fp.ref] > 1:
            seen[ref] = seen.get(ref, 0) + 1
            ref = f"{ref}#{seen[ref]}"
        out.append(ref)
    return out


def _check_lam(lam: object) -> int:
    if isinstance(lam, bool) or not isinstance(lam, int):
        if isinstance(lam, float) and lam.is_integer():
            lam = int(lam)
        else:
            raise ValueError(f"λ должно быть целым числом ≥ −1, получено {lam!r}")
    if lam < -1:
        raise ValueError(f"λ должно быть ≥ −1 (ρ_s ≥ 2), получено {lam}")
    return lam


def _net_matches(name: str, patterns: Iterable[str]) -> bool:
    low = name.lower()
    return any(low == p.lower() or fnmatch.fnmatchcase(low, p.lower()) for p in patterns)


def fp_area(fp: BoardFootprint) -> float:
    """Площадь габарита корпуса, мм²."""
    b = fp_bbox(fp)
    return (b[2] - b[0]) * (b[3] - b[1])


def pad_count_weights(board: Board) -> dict[str, float]:
    """Веса цепей ω_s = P_s / P_ср: P_s — число площадок цепи, P_ср — среднее P_s по цепям с
    ненулевым числом площадок. Результат — для параметра ``weights``."""
    count: dict[str, int] = {}
    for fp in board.footprints:
        for p in fp.pads:
            if p.net > 0:
                name = board.net_name(p.net) or p.net_name or f"#{p.net}"
                count[name] = count.get(name, 0) + 1
    if not count:
        return {}
    mean = sum(count.values()) / len(count)
    return {name: c / mean for name, c in count.items()}


def connection_matrix(board: Board, lam: int = 0, weights: Optional[Mapping[str, float]] = None,
                      ignore_nets: Sequence[str] = (), max_net_size: Optional[int] = None) -> ConnMatrix:
    """Матрица соединений R корпусов платы по формуле 3.3.2.

    ``lam`` — целый параметр λ ≥ −1; ``weights`` — веса ω_s по имени цепи (по умолчанию 1);
    ``ignore_nets`` — имена или шаблоны (``GND*``, без учёта регистра) исключаемых цепей,
    например :data:`POWER_NET_PATTERNS`; ``max_net_size`` — исключить цепи с ρ_s больше порога."""
    lam = _check_lam(lam)
    if max_net_size is not None and max_net_size < 2:
        raise ValueError("max_net_size должно быть ≥ 2")
    weights = dict(weights or {})
    refs = _labels(board)
    n = len(refs)
    members: dict[int, list[int]] = {}
    names: dict[int, str] = {}
    for i, fp in enumerate(board.footprints):
        for p in fp.pads:
            if p.net > 0:
                lst = members.setdefault(p.net, [])
                if i not in lst:
                    lst.append(i)
                if p.net not in names:
                    names[p.net] = board.net_name(p.net) or p.net_name or f"#{p.net}"
    r = [[0.0] * n for _ in range(n)]
    nets: list[NetInfo] = []
    ignored: list[str] = []
    elem_nets: dict[str, set[str]] = {ref: set() for ref in refs}
    for code in sorted(members, key=lambda c: natural_key(names[c])):
        name, mem = names[code], members[code]
        rho = len(mem)
        if rho < 2 or (ignore_nets and _net_matches(name, ignore_nets)) or \
                (max_net_size is not None and rho > max_net_size):
            ignored.append(name)
            continue
        w = float(weights.get(name, 1.0))
        coef = (rho + lam) / rho * w
        nets.append(NetInfo(code, name, rho, w, coef, [refs[i] for i in mem]))
        for i in mem:
            elem_nets[refs[i]].add(name)
            for j in mem:
                if i != j:
                    r[i][j] += coef
    return ConnMatrix(refs, r, lam, list(board.footprints), nets, elem_nets, ignored)


# ---------------------------------------------------------------------------
# Метрики
# ---------------------------------------------------------------------------

def _distance(a: Point, b: Point, metric: str) -> float:
    if metric == "manhattan":
        return abs(a[0] - b[0]) + abs(a[1] - b[1])
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _center(fp: BoardFootprint) -> Point:
    b = fp_bbox(fp)
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _check_metric(metric: str) -> None:
    if metric not in METRICS:
        raise ValueError(f"неизвестная метрика {metric!r}: допустимо {', '.join(METRICS)}")


def weighted_length(board: Board, matrix: ConnMatrix, metric: str = "euclid",
                    pad_level: bool = False) -> float:
    """Суммарная взвешенная длина Σ_{i<j} r_ij · d_ij (d — между центрами габаритов корпусов;
    с ``pad_level`` — для каждой цепи минимальное расстояние между её площадками у i и j)."""
    _check_metric(metric)
    fps = matrix.footprints
    if not pad_level:
        centers = [_center(fp) for fp in fps]
        n = len(fps)
        return sum(matrix.r[i][j] * _distance(centers[i], centers[j], metric)
                   for i in range(n) for j in range(i + 1, n) if matrix.r[i][j])
    idx = {ref: i for i, ref in enumerate(matrix.refs)}
    total = 0.0
    for net in matrix.nets:
        pts = {m: [pad_center(fps[idx[m]], p) for p in fps[idx[m]].pads if p.net == net.code]
               for m in net.members}
        for a in range(len(net.members)):
            for b in range(a + 1, len(net.members)):
                pa, pb = pts[net.members[a]], pts[net.members[b]]
                total += net.coef * min(_distance(x, y, metric) for x in pa for y in pb)
    return total


def ratsnest_length(board: Board) -> float:
    """Суммарная длина линий связей («резинок»), :func:`kicadfp.board.ratsnest`."""
    return sum(e.length for e in ratsnest(board)[0])


# ---------------------------------------------------------------------------
# Пошаговое размещение
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    """Позиция-кандидат: начало корпуса (x, y), поворот относительно исходного ``delta``,
    абсолютный угол ``rot``, центр габарита (cx, cy) и стоимость L."""

    x: float
    y: float
    delta: float
    rot: float
    cx: float
    cy: float
    cost: float


@dataclass
class StepRecord:
    """Шаг алгоритма.

    ``index`` — номер шага (с 1); ``c`` — значения c_i для всех неразмещённых перед шагом
    (по правилу ``rule``); ``ref`` — выбранный элемент, ``reason`` — почему он;
    ``links`` — r_ij выбранного элемента с размещёнными (ненулевые); ``x``, ``y``, ``rot`` —
    итоговое положение (``None``, если места нет: ``failed``); ``cost`` — L выбранной позиции;
    ``top`` — лучшие кандидаты (до ``top_n``), ``candidates`` — все кандидаты с L по
    возрастанию; ``placed_before`` — E_k перед шагом."""

    index: int
    rule: str
    c: dict[str, float]
    ref: str
    reason: str
    links: dict[str, float]
    x: Optional[float]
    y: Optional[float]
    rot: Optional[float]
    delta: Optional[float]
    cost: Optional[float]
    failed: bool
    top: list[Candidate]
    candidates: list[Candidate] = field(repr=False)
    placed_before: list[str] = field(default_factory=list)


@dataclass
class PlacementResult:
    """Итог размещения: шаги, не поместившиеся элементы (вынесены за контур), суммарная
    взвешенная длина Σ r_ij·d_ij и длина линий связей до и после размещения."""

    steps: list[StepRecord]
    failed: list[str]
    total_length: float
    ratsnest_length: float
    before_total_length: float
    before_ratsnest_length: float
    matrix: ConnMatrix
    params: dict
    fixed: list[str]


class _Geom:
    """Геометрия корпуса при данном повороте относительно начала: габарит, центр, площадки."""

    __slots__ = ("delta", "rot", "off", "center", "pads")

    def __init__(self, fp: BoardFootprint, delta: float) -> None:
        self.delta = delta
        self.rot = fp.rot
        b = fp_bbox(fp)
        self.off = (b[0] - fp.x, b[1] - fp.y, b[2] - fp.x, b[3] - fp.y)
        self.center = ((b[0] + b[2]) / 2 - fp.x, (b[1] + b[3]) / 2 - fp.y)
        self.pads: dict[int, list[Point]] = {}
        for p in fp.pads:
            if p.net > 0:
                c = pad_center(fp, p)
                self.pads.setdefault(p.net, []).append((c[0] - fp.x, c[1] - fp.y))


def _save_orient(fp: BoardFootprint) -> tuple:
    return fp.rot, [p.rot for p in fp.pads], [t.rot for t in fp.texts]


def _restore_orient(fp: BoardFootprint, st: tuple) -> None:
    fp.rot = st[0]
    for p, r in zip(fp.pads, st[1]):
        p.rot = r
    for t, r in zip(fp.texts, st[2]):
        t.rot = r


_SHARED_POOLS: dict = {}


def _ping(x):
    return x


def shared_pool(workers: int):
    """Общий пул из ``workers`` процессов перебора позиций: создаётся один раз и переиспользуется
    всеми размещениями (запуск процессов не повторяется на каждом размещении)."""
    pool = _SHARED_POOLS.get(workers)
    if pool is None:
        from concurrent.futures import ProcessPoolExecutor
        import atexit
        pool = _SHARED_POOLS[workers] = ProcessPoolExecutor(max_workers=workers)
        if len(_SHARED_POOLS) == 1:
            atexit.register(shutdown_pools)
    return pool


def warm_pool(workers: int) -> None:
    """Заранее запустить процессы общего пула (и загрузить в них модуль), чтобы время
    размещения не включало запуск процессов."""
    if workers > 1:
        list(shared_pool(workers).map(_ping, range(workers * 4)))


def shutdown_pools() -> None:
    """Остановить все общие пулы процессов."""
    for pool in list(_SHARED_POOLS.values()):
        pool.shutdown(wait=False, cancel_futures=True)
    _SHARED_POOLS.clear()


def _score_block(arg) -> list[tuple]:
    """Оценить позиции сетки одного блока строк (вызывается и в дочерних процессах)."""
    ctx, (gd, ky0, ky1, kx0, kx1) = arg
    (eb, margin, spacing, grid, boxes, poly, links, net_coef, net_pts, pad_level, metric,
     target, rot0) = ctx
    gi, delta, off, center, pads = gd
    tx, ty = target
    out: list[tuple] = []
    for ky in range(ky0, ky1 + 1):
        y = ky * grid
        for kx in range(kx0, kx1 + 1):
            x = kx * grid
            box = (x + off[0], y + off[1], x + off[2], y + off[3])
            if box[0] < eb[0] + margin - 1e-9 or box[2] > eb[2] - margin + 1e-9 or \
                    box[1] < eb[1] + margin - 1e-9 or box[3] > eb[3] - margin + 1e-9:
                continue
            if any(box[0] < q[2] + spacing and box[2] + spacing > q[0] and
                   box[1] < q[3] + spacing and box[3] + spacing > q[1] for q in boxes):
                continue
            if poly is not None and not _inside_poly(box, poly):
                continue
            c = (x + center[0], y + center[1])
            if pad_level:
                cost = 0.0
                for net, offs in pads.items():
                    coef = net_coef.get(net)
                    others = net_pts.get(net)
                    if not coef or not others:
                        continue
                    mine = [(x + dx, y + dy) for dx, dy in offs]
                    for pts in others.values():
                        cost += coef * min(_distance(a, b, metric) for a in mine for b in pts)
            else:
                cost = sum(r * _distance(c, cj, metric) for cj, r in links)
            dc = math.hypot(c[0] - tx, c[1] - ty)
            out.append((round(cost, 9), round(dc, 9), gi, ky, kx,
                        Candidate(x, y, delta, (rot0 + delta) % 360, c[0], c[1], cost)))
    return out


class ConnPlacer:
    """Последовательное размещение по связности с пошаговым выполнением.

    Плата меняется на месте. Начальное множество E_0 — заблокированные корпуса и корпуса из
    ``fixed_refs`` (их положение не меняется). Если E_0 пусто, первым ставится ``first_ref``
    или элемент с наибольшей Σ_{j∈E} r_ij — в ближайшую к центру контура позицию.

    Параметры: ``rule`` — ключ :data:`RULES`; ``lam``, ``weights``, ``ignore_nets``,
    ``max_net_size`` — как в :func:`connection_matrix`; ``grid`` — шаг сетки начала корпуса,
    мм; ``spacing`` — зазор между габаритами, мм; ``edge_margin`` — отступ от контура, мм;
    ``metric`` — ``'euclid'`` | ``'manhattan'``; ``pad_level`` — длины между площадками общих
    цепей вместо центров; ``rotations`` — допустимые повороты относительно исходной
    ориентации, градусы (``(0,)`` — без поворотов, ``(0, 90, 180, 270)``); ``top_n`` — сколько
    лучших кандидатов хранить в :attr:`StepRecord.top`; ``clear_first`` — перед первым шагом
    вынести все размещаемые корпуса за контур; ``first_by`` — как выбрать первый элемент при
    пустом E₀ (:data:`FIRST_BY`), ``first_at`` — куда его поставить (:data:`FIRST_AT`);
    ``workers`` — число процессов для перебора позиций сетки (1 — без параллелизма; результат
    от числа процессов не зависит).

    Корпуса, которым не нашлось места, выносятся за контур и попадают в :attr:`failed`."""

    def __init__(self, board: Board, *, rule: str = "relative", lam: int = 0,
                 weights: Optional[Mapping[str, float]] = None, ignore_nets: Sequence[str] = (),
                 max_net_size: Optional[int] = None, fixed_refs: Iterable[str] = (),
                 first_ref: Optional[str] = None, grid: float = 1.27, spacing: float = 1.0,
                 edge_margin: float = 0.5, metric: str = "euclid", pad_level: bool = False,
                 rotations: Sequence[float] = (0,), top_n: int = 10, clear_first: bool = True,
                 first_by: str = "connectivity", first_at: str = "center", workers: int = 1) -> None:
        if rule not in RULES:
            raise ValueError(f"неизвестное правило {rule!r}: допустимо {', '.join(RULES)}")
        _check_metric(metric)
        if first_by not in FIRST_BY:
            raise ValueError(f"first_by: допустимо {', '.join(FIRST_BY)}")
        if first_at not in FIRST_AT:
            raise ValueError(f"first_at: допустимо {', '.join(FIRST_AT)}")
        if int(workers) < 1:
            raise ValueError("workers должно быть ≥ 1")
        if not grid or grid <= 0:
            raise ValueError("шаг сетки должен быть > 0")
        rotations = tuple(dict.fromkeys(float(r) % 360 for r in (rotations or (0,))))
        self.eb = edge_bbox(board)
        if self.eb is None:
            raise ValueError("у платы нет контура Edge.Cuts: расставлять корпуса некуда")
        self.board = board
        self.rule = rule
        self.metric = metric
        self.pad_level = pad_level
        self.grid = float(grid)
        self.spacing = float(spacing)
        self.edge_margin = float(edge_margin)
        self.rotations = rotations
        self.top_n = top_n
        self.clear_first = clear_first
        self.first_by = first_by
        self.first_at = first_at
        self.workers = int(workers)
        self._pool = None
        self.matrix = connection_matrix(board, lam, weights, ignore_nets, max_net_size)
        self.lam = self.matrix.lam
        self.params = {
            "rule": rule, "lam": self.lam, "weights": dict(weights or {}),
            "ignore_nets": list(ignore_nets), "max_net_size": max_net_size, "grid": self.grid,
            "spacing": self.spacing, "edge_margin": self.edge_margin, "metric": metric,
            "pad_level": pad_level, "rotations": list(rotations), "first_ref": first_ref,
            "first_by": first_by, "first_at": first_at, "workers": self.workers,
        }
        refs = self.matrix.refs
        self._fp = dict(zip(refs, board.footprints))
        for ref in list(fixed_refs) + ([first_ref] if first_ref else []):
            if ref not in self._fp:
                raise ValueError(f"нет корпуса {ref!r} на плате")
        fixed = set(fixed_refs)
        self.fixed: list[str] = [r for r in refs if self._fp[r].locked or r in fixed]
        if first_ref in self.fixed:
            raise ValueError(f"корпус {first_ref!r} закреплён, его нельзя размещать первым")
        self.first_ref = first_ref
        self.params["fixed_refs"] = list(self.fixed)
        self._snapshot = [(fp.x, fp.y, _save_orient(fp)) for fp in board.footprints]
        self.before_total_length = weighted_length(board, self.matrix, metric, pad_level)
        self.before_ratsnest_length = ratsnest_length(board)
        self._init_state()

    # -- состояние -----------------------------------------------------------
    def _init_state(self) -> None:
        self.steps: list[StepRecord] = []
        self.placed: list[str] = list(self.fixed)
        self.failed: list[str] = []
        self.unplaced: list[str] = [r for r in self.matrix.refs if r not in self.fixed]
        self._started = False
        self._finished = False

    def reset(self) -> None:
        """Вернуть корпуса в исходное положение и начать заново."""
        for fp, (x, y, st) in zip(self.board.footprints, self._snapshot):
            fp.x, fp.y = x, y
            _restore_orient(fp, st)
        self._init_state()

    @property
    def done(self) -> bool:
        return not self.unplaced

    # -- выбор элемента ------------------------------------------------------
    def choice_values(self) -> dict[str, float]:
        """c_i по текущему правилу для всех неразмещённых элементов."""
        m = self.matrix
        E = [m.index(r) for r in self.placed]
        U = [m.index(r) for r in self.unplaced]
        out: dict[str, float] = {}
        e_nets: set[str] = set()
        if self.rule == "nets":
            for j in E:
                e_nets |= m.elem_nets[m.refs[j]]
        for ref in self.unplaced:
            i = m.index(ref)
            row = m.r[i]
            if self.rule == "kurtzberg":
                c = max((row[j] for j in E), default=0.0)
            elif self.rule == "sum":
                c = sum(row[j] for j in E)
            elif self.rule == "nets":
                c = float(len(m.elem_nets[ref] & e_nets))
            elif self.rule == "vazhenin":
                c = sum(row[j] for j in E) - sum(row[j] for j in U if j != i)
            else:
                tot = sum(row)
                c = sum(row[j] for j in E) / tot if tot > _EPS else 0.0
            out[ref] = c
        return out

    def _choose(self, c: dict[str, float]) -> tuple[str, str]:
        m = self.matrix
        info = RULES[self.rule]
        if self.first_ref and not self.steps:
            return self.first_ref, "задан первым (first_ref)"
        if not self.placed:
            where = FIRST_AT[self.first_at]
            if self.first_by == "size":
                ref = min(self.unplaced, key=lambda r: (-round(fp_area(self._fp[r]), 9),
                                                        -round(m.total(r), 9), natural_key(r)))
                return ref, f"E₀ пусто: наибольшая площадь габарита, ставится {where}"
            ref = min(self.unplaced, key=lambda r: (-round(m.total(r), 9), natural_key(r)))
            return ref, f"E₀ пусто: наибольшая Σ_{{j∈E}} r_ij, ставится {where}"
        ref = min(self.unplaced, key=lambda r: (-round(c[r], 9), -round(m.total(r), 9), natural_key(r)))
        best = round(c[ref], 9)
        ties = [r for r in self.unplaced if round(c[r], 9) == best]
        reason = f"max c_i = {_fmt(c[ref])} ({info.formula})"
        if len(ties) > 1:
            reason += "; ничья — по Σ_{j∈E} r_ij, затем по обозначению"
        return ref, reason

    # -- выбор позиции -------------------------------------------------------
    def _obstacles(self) -> list[BBox]:
        return [fp_bbox(self._fp[r]) for r in self.placed]

    def _target_center(self) -> Point:
        if self.placed:
            cs = [_center(self._fp[r]) for r in self.placed]
            return sum(c[0] for c in cs) / len(cs), sum(c[1] for c in cs) / len(cs)
        eb = self.eb
        if self.first_at == "top-left":
            return eb[0], eb[1]
        return (eb[0] + eb[2]) / 2, (eb[1] + eb[3]) / 2

    def _candidates(self, ref: str) -> list[Candidate]:
        fp = self._fp[ref]
        m = self.matrix
        i = m.index(ref)
        board = self.board
        slack = 2 * board.snap
        spacing = self.spacing + slack
        margin = self.edge_margin + slack
        grid = self.grid
        eb = self.eb
        poly = outline_polygon(board)
        boxes = self._obstacles()
        links = [(self._fp[r], _center(self._fp[r]), m.r[i][m.index(r)]) for r in self.placed
                 if m.r[i][m.index(r)]]
        placed_set = set(self.placed)
        net_coef = {n.code: n.coef for n in m.nets}
        # площадки размещённых по цепям: {цепь: {ref: [точки]}}
        net_pts: dict[int, dict[str, list[Point]]] = {}
        if self.pad_level:
            for n in m.nets:
                for r in n.members:
                    if r in placed_set and r != ref:
                        f = self._fp[r]
                        net_pts.setdefault(n.code, {})[r] = [pad_center(f, p) for p in f.pads
                                                             if p.net == n.code]
        tx, ty = self._target_center()
        st = _save_orient(fp)
        geoms = []
        for d in self.rotations:
            if d:
                fp.rotate(d)
            geoms.append(_Geom(fp, d))
            _restore_orient(fp, st)
        ctx = (eb, margin, spacing, grid, boxes, poly, [(cj, r) for _, cj, r in links],
               net_coef, net_pts, self.pad_level, self.metric, (tx, ty), st[0])
        jobs = []
        for gi, g in enumerate(geoms):
            off = g.off
            kx0 = int(math.ceil((eb[0] + margin - off[0]) / grid - 1e-9))
            kx1 = int(math.floor((eb[2] - margin - off[2]) / grid + 1e-9))
            ky0 = int(math.ceil((eb[1] + margin - off[1]) / grid - 1e-9))
            ky1 = int(math.floor((eb[3] - margin - off[3]) / grid + 1e-9))
            gd = (gi, g.delta, off, g.center, g.pads)
            if self.workers > 1 and ky1 >= ky0:
                n = ky1 - ky0 + 1
                k = min(self.workers, n)
                bounds = [ky0 + n * t // k for t in range(k + 1)]
                jobs += [(gd, bounds[t], bounds[t + 1] - 1, kx0, kx1) for t in range(k)
                         if bounds[t + 1] > bounds[t]]
            else:
                jobs.append((gd, ky0, ky1, kx0, kx1))
        out: list[tuple] = []
        if self.workers > 1 and len(jobs) > 1:
            pool = self._get_pool()
            for part in pool.map(_score_block, [(ctx, j) for j in jobs]):
                out += part
        else:
            for j in jobs:
                out += _score_block((ctx, j))
        out.sort(key=lambda t: t[:5])
        return [t[5] for t in out]

    def _get_pool(self):
        if self._pool is None:
            self._pool = shared_pool(self.workers)
        return self._pool

    def close(self) -> None:
        """Остановить процессы перебора позиций (``workers > 1``)."""
        # пул общий (:func:`shared_pool`) — процессы остаются для следующих размещений
        self._pool = None

    # -- шаг -----------------------------------------------------------------
    def _clear(self) -> None:
        fps = [self._fp[r] for r in self.unplaced]
        if fps:
            _spread(self.board, fps, 2.0, 5.0, None)

    def step(self) -> StepRecord:
        """Выполнить один шаг: выбрать элемент и поставить его. ``RuntimeError`` — если уже всё."""
        if self.done:
            raise RuntimeError("размещение завершено: неразмещённых элементов нет")
        if not self._started:
            self._started = True
            if self.clear_first:
                self._clear()
        m = self.matrix
        c = self.choice_values()
        ref, reason = self._choose(c)
        i = m.index(ref)
        links = {r: m.r[i][m.index(r)] for r in self.placed if m.r[i][m.index(r)]}
        before = list(self.placed)
        cands = self._candidates(ref)
        fp = self._fp[ref]
        self.unplaced.remove(ref)
        if cands:
            best = cands[0]
            if best.delta:
                fp.rotate(best.delta)
            fp.x, fp.y = self.board.snap_value(best.x), self.board.snap_value(best.y)
            self.placed.append(ref)
            rec = StepRecord(len(self.steps) + 1, self.rule, c, ref, reason, links, fp.x, fp.y, fp.rot,
                             best.delta, best.cost, False, cands[:self.top_n], cands, before)
        else:
            self.failed.append(ref)
            _spread(self.board, [fp], 2.0, 5.0, None)
            rec = StepRecord(len(self.steps) + 1, self.rule, c, ref, reason + "; места нет — вынесен "
                             "за контур", links, None, None, None, None, None, True, [], [], before)
        self.steps.append(rec)
        if self.done and len(self.failed) > 1:
            _spread(self.board, [self._fp[r] for r in self.failed], 2.0, 5.0, None)
        return rec

    def run(self) -> list[StepRecord]:
        """Выполнить оставшиеся шаги; вернуть их записи."""
        out = []
        try:
            while not self.done:
                out.append(self.step())
        finally:
            self.close()
        return out

    def total_length(self) -> float:
        """Текущая Σ_{i<j} r_ij·d_ij."""
        return weighted_length(self.board, self.matrix, self.metric, self.pad_level)

    def result(self) -> PlacementResult:
        return PlacementResult(list(self.steps), list(self.failed), self.total_length(),
                               ratsnest_length(self.board), self.before_total_length,
                               self.before_ratsnest_length, self.matrix, dict(self.params),
                               list(self.fixed))


def conn_autoplace(board: Board, **opts) -> PlacementResult:
    """Разместить все незакреплённые корпуса (параметры — как у :class:`ConnPlacer`)."""
    placer = ConnPlacer(board, **opts)
    placer.run()
    return placer.result()


# ---------------------------------------------------------------------------
# Протокол
# ---------------------------------------------------------------------------

def _as_result(obj: Union[PlacementResult, ConnPlacer]) -> PlacementResult:
    return obj.result() if isinstance(obj, ConnPlacer) else obj


def _md_table(head: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def protocol_markdown(obj: Union[PlacementResult, ConnPlacer]) -> str:
    """Протокол размещения в Markdown (для отчёта): параметры, цепи, матрица R, шаги
    (таблица c_i, выбранный элемент, позиция, L) и итог."""
    res = _as_result(obj)
    p, m = res.params, res.matrix
    info = RULES[p["rule"]]
    lines = ["# Протокол последовательного размещения по связности", "", "## Параметры", ""]
    lines += [
        f"- Правило выбора элемента: {info.name}, формула ({info.formula}): `{info.expr}`",
        f"- λ = {p['lam']}; r_ij = Σ_{{s∈J_ij}} ((ρ_s + λ)/ρ_s)·ω_s (3.3.2)",
        f"- Метрика: {METRICS[p['metric']]}"
        + ("; длины между площадками общих цепей" if p["pad_level"] else "; между центрами корпусов"),
        f"- Сетка {_fmt(p['grid'])} мм, зазор {_fmt(p['spacing'])} мм, отступ от контура "
        f"{_fmt(p['edge_margin'])} мм; повороты: {', '.join(_fmt(r) for r in p['rotations'])}°",
        f"- Закреплённые (E₀): {', '.join(res.fixed) or '—'}",
    ]
    if p.get("weights"):
        lines.append("- Веса цепей: " + ", ".join(f"{k} = {_fmt(v)}" for k, v in p["weights"].items()))
    if m.ignored:
        lines.append("- Не учтены цепи: " + ", ".join(m.ignored))
    lines += ["", "## Цепи", ""]
    lines += _md_table(["Цепь", "ρ_s", "ω_s", "(ρ_s+λ)/ρ_s·ω_s", "Элементы"],
                       [[n.name, str(n.rho), _fmt(n.weight), _fmt(n.coef), ", ".join(n.members)]
                        for n in m.nets])
    lines += ["", "## Матрица соединений R", ""]
    lines += _md_table([""] + m.refs + ["Σ"],
                       [[a] + [_fmt(v) if i != j else "—" for j, v in enumerate(m.r[i])]
                        + [_fmt(sum(m.r[i]))] for i, a in enumerate(m.refs)])
    lines += ["", "## Шаги", ""]
    for s in res.steps:
        lines += [f"### Шаг {s.index}: {s.ref}", "",
                  f"E_k = {{{', '.join(s.placed_before)}}}" if s.placed_before else "E_k = ∅", ""]
        if s.c:
            lines += _md_table(["Элемент", "c_i"],
                               [[f"**{r}**" if r == s.ref else r, _fmt(v)] for r, v in
                                sorted(s.c.items(), key=lambda kv: natural_key(kv[0]))])
            lines.append("")
        lines.append(f"Выбран **{s.ref}**: {s.reason}.")
        if s.links:
            lines.append("Связи с размещёнными: " + ", ".join(f"r({s.ref},{r}) = {_fmt(v)}"
                                                              for r, v in s.links.items()) + ".")
        if s.failed:
            lines.append("Свободной позиции внутри контура нет — элемент вынесен за контур.")
        else:
            lines.append(f"Позиция: X = {_fmt(s.x, 4)}, Y = {_fmt(s.y, 4)} мм, поворот {_fmt(s.rot)}°; "
                         f"L = {_fmt(s.cost)} (кандидатов: {len(s.candidates)}).")
        lines.append("")
    lines += ["## Итог", "",
              f"- Σ r_ij·d_ij: до размещения {_fmt(res.before_total_length)}, после "
              f"{_fmt(res.total_length)}",
              f"- Длина линий связей: до {_fmt(res.before_ratsnest_length)} мм, после "
              f"{_fmt(res.ratsnest_length)} мм",
              f"- Не поместились: {', '.join(res.failed) or 'нет'}", ""]
    return "\n".join(lines)


def protocol_csv(obj: Union[PlacementResult, ConnPlacer]) -> str:
    """Протокол в CSV: по строке на (шаг, неразмещённый элемент) — c_i и, для выбранного,
    позиция и L. Разделитель — «;»."""
    res = _as_result(obj)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\n")
    w.writerow(["шаг", "элемент", "c_i", "выбран", "x", "y", "поворот", "L", "не поместился"])
    for s in res.steps:
        for r in sorted(s.c, key=natural_key):
            sel = r == s.ref
            w.writerow([s.index, r, _fmt(s.c[r], 6), int(sel),
                        _fmt(s.x, 4) if sel and not s.failed else "",
                        _fmt(s.y, 4) if sel and not s.failed else "",
                        _fmt(s.rot) if sel and not s.failed else "",
                        _fmt(s.cost, 6) if sel and not s.failed else "", int(sel and s.failed)])
    return buf.getvalue()
