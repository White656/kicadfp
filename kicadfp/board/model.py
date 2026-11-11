"""Модель платы (этап 2): плата, посадочные места, площадки, дорожки, переходы, классы цепей.

Единицы: миллиметры и градусы. Система координат KiCad: ось Y вниз, положительный угол
поворота — против часовой стрелки на экране (:func:`rot_pt`). Углы дуг (``angle`` у
:class:`EdgeItem` и графики корпуса) — как в KiCad ``GetArcEnd``: положительный угол
означает обход по часовой стрелке на экране (в «сырых» координатах ``atan2(dy, dx)`` угол
растёт). Объекты модели — обычные dataclass'ы: их можно копировать (:meth:`Board.copy`,
``copy.deepcopy``) для отмены действий. Ссылки на исходные данные файла (строки ``.brd``,
узлы дерева S-выражений) лежат в :class:`Handle` — при копировании они не размножаются.

Вся геометрия — на стандартной библиотеке.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Optional

__all__ = [
    "IU_PER_MM", "EPS", "Handle", "Shape", "Net", "NetClass", "FpGraphic", "FpText", "BoardPad",
    "BoardFootprint", "Track", "ArcTrack", "Via", "EdgeItem", "Board",
    "rot_pt", "dist", "pt_seg_dist", "seg_seg_dist", "point_in_poly", "shape_dist", "shape_bbox",
    "inflate", "circle_shape", "capsule_shape", "poly_shape", "fp_to_world", "pad_center",
    "pad_shapes", "pad_shape", "pad_hole_shape", "pad_has_copper", "track_shape", "via_shape",
    "fp_bbox", "edge_bbox", "board_bbox", "arc_end", "arc_polyline", "arc_bbox_points",
    "arc_from_three_points", "edge_segments", "track_pieces", "outline_polygon",
]

IU_PER_MM = 10000 / 25.4   # pcbnew 2011: 1 IU = 0,0001 дюйма
EPS = 1e-6

Point = tuple[float, float]


class Handle:
    """Ссылка на «сырые» данные файла (узел дерева, номера строк). Не копируется."""

    __slots__ = ("v",)

    def __init__(self, v: Any = None) -> None:
        self.v = v

    def __deepcopy__(self, memo: dict) -> "Handle":
        return self

    def __copy__(self) -> "Handle":
        return self

    def __repr__(self) -> str:  # pragma: no cover - отладка
        return "Handle(...)"


# ---------------------------------------------------------------------------
# Геометрия
# ---------------------------------------------------------------------------

def rot_pt(x: float, y: float, deg: float) -> Point:
    """``RotatePoint`` из KiCad (trig.cpp): поворот против часовой стрелки на экране (Y вниз)."""
    if not deg:
        return x, y
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return x * c + y * s, y * c - x * s


def dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def pt_seg_dist(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2 if l2 > 0 else 0.0
    t = max(0.0, min(1.0, t))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _orient(p: Point, q: Point, r: Point) -> float:
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def segs_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    d1, d2, d3, d4 = _orient(c, d, a), _orient(c, d, b), _orient(a, b, c), _orient(a, b, d)
    return ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4))


def seg_seg_dist(a: Point, b: Point, c: Point, d: Point) -> float:
    if segs_intersect(a, b, c, d):
        return 0.0
    return min(pt_seg_dist(a, c, d), pt_seg_dist(b, c, d), pt_seg_dist(c, a, b), pt_seg_dist(d, a, b))


def point_in_poly(p: Point, pts: Iterable[Point]) -> bool:
    pts = list(pts)
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        a, b = pts[i], pts[j]
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]:
            inside = not inside
        j = i
    return inside


@dataclass(frozen=True)
class Shape:
    """Фигура: «остов» (точка, отрезок или замкнутый многоугольник) плюс радиус скругления.

    * круг — одна точка и радиус; * капсула — два конца и радиус; * многоугольник — ``closed``
    и радиус 0 (или радиус раздутия, если его раздули).
    """

    pts: tuple[Point, ...]
    r: float = 0.0
    closed: bool = False

    @property
    def kind(self) -> str:
        if self.closed:
            return "poly"
        return "circle" if len(self.pts) == 1 else "capsule"


def circle_shape(c: Point, r: float) -> Shape:
    return Shape((tuple(c),), r)


def capsule_shape(a: Point, b: Point, r: float) -> Shape:
    return Shape((tuple(a), tuple(b)), r)


def poly_shape(pts: Iterable[Point], r: float = 0.0) -> Shape:
    return Shape(tuple(tuple(p) for p in pts), r, True)


def inflate(sh: Shape, d: float) -> Shape:
    return Shape(sh.pts, sh.r + d, sh.closed)


def _core_edges(sh: Shape) -> Iterator[tuple[Point, Point]]:
    n = len(sh.pts)
    if sh.closed:
        for i in range(n):
            yield sh.pts[i], sh.pts[(i + 1) % n]
    elif n == 1:
        yield sh.pts[0], sh.pts[0]
    else:
        yield sh.pts[0], sh.pts[1]


def shape_bbox(sh: Shape) -> tuple[float, float, float, float]:
    xs = [p[0] for p in sh.pts]
    ys = [p[1] for p in sh.pts]
    return min(xs) - sh.r, min(ys) - sh.r, max(xs) + sh.r, max(ys) + sh.r


def shape_dist(s1: Shape, s2: Shape) -> float:
    """Расстояние между границами фигур (отрицательное — глубина перекрытия кругов/капсул;
    для перекрывающихся многоугольников без радиуса — 0)."""
    if s1.closed and not s2.closed:
        s1, s2 = s2, s1
    core = None
    if not s1.closed and not s2.closed:
        a, b = next(_core_edges(s1))
        c, d = next(_core_edges(s2))
        core = seg_seg_dist(a, b, c, d)
    elif not s1.closed:      # s2 — многоугольник
        if point_in_poly(s1.pts[0], s2.pts) or point_in_poly(s1.pts[-1], s2.pts):
            core = 0.0
        else:
            a, b = next(_core_edges(s1))
            core = min(seg_seg_dist(a, b, c, d) for c, d in _core_edges(s2))
    else:
        if point_in_poly(s1.pts[0], s2.pts) or point_in_poly(s2.pts[0], s1.pts):
            core = 0.0
        else:
            core = min(seg_seg_dist(a, b, c, d) for a, b in _core_edges(s1) for c, d in _core_edges(s2))
    return core - s1.r - s2.r


# ---------------------------------------------------------------------------
# Объекты платы
# ---------------------------------------------------------------------------

@dataclass
class Net:
    code: int
    name: str


@dataclass
class NetClass:
    name: str = "Default"
    desc: str = ""
    clearance: float = 0.254
    width: float = 0.254
    via_dia: float = 1.016
    via_drill: float = 0.508
    nets: list[str] = field(default_factory=list)
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


@dataclass
class FpGraphic:
    """Графика корпуса (шёлк, сборочный чертёж, контур): координаты в системе корпуса."""

    type: str = "line"              # line | rect | circle | arc | poly
    x1: float = 0.0                 # line/rect: начало; circle/arc: центр
    y1: float = 0.0
    x2: float = 0.0                 # line/rect: конец; circle: точка на окружности; arc: начало дуги
    y2: float = 0.0
    angle: float = 0.0              # дуга: угол (по часовой на экране — положительный)
    pts: list[Point] = field(default_factory=list)
    w: float = 0.15
    layer: str = "F"                # F | B (по имени слоя)
    layer_name: str = ""
    fab: bool = False               # True — не шёлк (Fab, CrtYd)


@dataclass
class FpText:
    kind: int = 2                   # 0 — Reference, 1 — Value, 2 — прочее
    lx: float = 0.0
    ly: float = 0.0
    rot: float = 0.0
    size: float = 1.0
    hidden: bool = False
    layer: str = "F"
    text: str = ""
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


@dataclass
class BoardPad:
    num: str = ""
    shape: str = "circle"           # circle | rect | oval | trapezoid | roundrect | custom
    kind: str = "thru"              # thru | smd | hole (без металлизации)
    lx: float = 0.0                 # положение относительно начала корпуса (до поворота корпуса)
    ly: float = 0.0
    rot: float = 0.0                # абсолютный угол площадки (как в файле)
    sx: float = 1.0
    sy: float = 1.0
    drill: float = 0.0              # сверло по X (диаметр)
    drill_y: float = 0.0            # сверло по Y (овальное; для круглого равно drill)
    net: int = 0
    net_name: str = ""
    layers: list[str] = field(default_factory=list)   # медные слои: 'F', 'B'
    mask: list[str] = field(default_factory=list)     # стороны с окном маски: 'F', 'B'
    prims: list[tuple] = field(default_factory=list)  # custom: (kind, pts, w, filled) в системе площадки
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


@dataclass
class BoardFootprint:
    lib: str = ""
    ref: str = ""
    value: str = ""
    x: float = 0.0
    y: float = 0.0
    rot: float = 0.0
    side: str = "F"
    locked: bool = False
    pads: list[BoardPad] = field(default_factory=list)
    gfx: list[FpGraphic] = field(default_factory=list)
    texts: list[FpText] = field(default_factory=list)
    src: Optional[Handle] = field(default=None, repr=False, compare=False)

    def rotate(self, delta: float) -> None:
        """Повернуть корпус на ``delta`` градусов (площадки и подписи — вместе с ним)."""
        def n(a: float) -> float:
            return a % 360
        self.rot = n(self.rot + delta)
        for p in self.pads:
            p.rot = n(p.rot + delta)
        for t in self.texts:
            t.rot = n(t.rot + delta)


@dataclass
class Track:
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    w: float = 0.25
    layer: str = "F"                # 'F' | 'B' | имя прочего слоя ('In1.Cu', 'X5')
    net: int = 0
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


@dataclass
class ArcTrack(Track):
    """Дуговая дорожка KiCad 6+ (``arc``): начало (x1, y1), середина (mx, my), конец (x2, y2).

    Для связности и проверки зазоров заменяется ломаной (:func:`track_pieces`); геометрия при
    записи не меняется (узел файла остаётся как был, правятся только ширина/слой/цепь).
    """

    mx: float = 0.0
    my: float = 0.0


@dataclass
class Via:
    x: float = 0.0
    y: float = 0.0
    dia: float = 0.8
    drill: float = 0.4              # 0 — «по умолчанию» (из класса цепи)
    net: int = 0
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


@dataclass
class EdgeItem:
    """Графический элемент слоя Edge.Cuts (контур платы)."""

    type: str = "line"              # line | arc | circle | rect | poly
    x1: float = 0.0                 # line/rect: начало; circle/arc: центр
    y1: float = 0.0
    x2: float = 0.0                 # line/rect: конец; circle: точка на окружности; arc: начало дуги
    y2: float = 0.0
    w: float = 0.15
    angle: float = 0.0
    pts: list[Point] = field(default_factory=list)
    layer_name: str = "Edge.Cuts"
    src: Optional[Handle] = field(default=None, repr=False, compare=False)


# ---------------------------------------------------------------------------
# Дуги
# ---------------------------------------------------------------------------

def arc_end(e) -> Point:
    """Конец дуги (``GetArcEnd``): ``e`` — EdgeItem/FpGraphic с центром (x1, y1), началом (x2, y2)."""
    r = rot_pt(e.x2 - e.x1, e.y2 - e.y1, -e.angle)
    return e.x1 + r[0], e.y1 + r[1]


def arc_polyline(cx: float, cy: float, sx: float, sy: float, angle: float, tol: float = 0.005) -> list[Point]:
    """Ломаная, аппроксимирующая дугу (центр, начало, угол по правилу KiCad); концы точные."""
    r = math.hypot(sx - cx, sy - cy)
    if r < 1e-9 or abs(angle) < 1e-9:
        return [(sx, sy)]
    step = 2 * math.degrees(math.acos(max(0.0, 1 - tol / r))) if r > tol else 90.0
    step = max(1.0, min(step, 15.0))
    n = max(1, int(math.ceil(abs(angle) / step)))
    out = []
    for i in range(n + 1):
        d = rot_pt(sx - cx, sy - cy, -angle * i / n)
        out.append((cx + d[0], cy + d[1]))
    out[0] = (sx, sy)
    return out


def arc_bbox_points(e) -> list[Point]:
    """Концы дуги плюс её крайние точки (по осям), попавшие в сектор."""
    c = (e.x1, e.y1)
    r = math.hypot(e.x2 - e.x1, e.y2 - e.y1)
    end = arc_end(e)
    pts = [(e.x2, e.y2), end]
    a0 = math.degrees(math.atan2(e.y2 - e.y1, e.x2 - e.x1))
    lo, hi = (a0, a0 + e.angle) if e.angle >= 0 else (a0 + e.angle, a0)
    for k in range(-720, 721, 90):
        if lo - 1e-9 <= k <= hi + 1e-9:
            pts.append((c[0] + r * math.cos(math.radians(k)), c[1] + r * math.sin(math.radians(k))))
    return pts


def circumcenter(a: Point, b: Point, c: Point) -> Optional[Point]:
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-12:
        return None
    a2, b2, c2 = a[0] ** 2 + a[1] ** 2, b[0] ** 2 + b[1] ** 2, c[0] ** 2 + c[1] ** 2
    return ((a2 * (b[1] - c[1]) + b2 * (c[1] - a[1]) + c2 * (a[1] - b[1])) / d,
            (a2 * (c[0] - b[0]) + b2 * (a[0] - c[0]) + c2 * (b[0] - a[0])) / d)


def arc_from_three_points(s: Point, m: Point, e: Point) -> Optional[tuple[Point, float]]:
    """(центр, угол) дуги start/mid/end в соглашении KiCad (положительный — по часовой на экране).

    ``None`` — точки на одной прямой."""
    c = circumcenter(s, m, e)
    if c is None:
        return None

    def ang(p: Point) -> float:
        return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0]))

    def norm(v: float) -> float:
        return v % 360

    a1, am, a2 = ang(s), ang(m), ang(e)
    sweep = norm(a2 - a1)
    if norm(am - a1) > sweep:
        sweep -= 360
    return c, sweep


def track_pieces(t: Track) -> list[tuple[Point, Point]]:
    """Прямые отрезки дорожки: один для обычной, ломаная для дуговой."""
    if isinstance(t, ArcTrack):
        res = arc_from_three_points((t.x1, t.y1), (t.mx, t.my), (t.x2, t.y2))
        if res is not None:
            c, sweep = res
            pl = arc_polyline(c[0], c[1], t.x1, t.y1, sweep, 0.01)
            pl[-1] = (t.x2, t.y2)
            return [(pl[i], pl[i + 1]) for i in range(len(pl) - 1)]
    return [((t.x1, t.y1), (t.x2, t.y2))]


def edge_segments(e: EdgeItem) -> list[tuple[Point, Point]]:
    """Контур элемента Edge.Cuts в виде отрезков (дуги и окружности — ломаные)."""
    if e.type == "line":
        return [((e.x1, e.y1), (e.x2, e.y2))]
    if e.type == "rect":
        a, b, c, d = (e.x1, e.y1), (e.x2, e.y1), (e.x2, e.y2), (e.x1, e.y2)
        return [(a, b), (b, c), (c, d), (d, a)]
    if e.type == "arc":
        pl = arc_polyline(e.x1, e.y1, e.x2, e.y2, e.angle)
        return [(pl[i], pl[i + 1]) for i in range(len(pl) - 1)]
    if e.type == "circle":
        r = math.hypot(e.x2 - e.x1, e.y2 - e.y1)
        pl = arc_polyline(e.x1, e.y1, e.x1 + r, e.y1, 360.0)
        pl[-1] = pl[0]
        return [(pl[i], pl[i + 1]) for i in range(len(pl) - 1)]
    if e.type == "poly":
        n = len(e.pts)
        return [(tuple(e.pts[i]), tuple(e.pts[(i + 1) % n])) for i in range(n)] if n > 1 else []
    return []


# ---------------------------------------------------------------------------
# Площадки, корпуса
# ---------------------------------------------------------------------------

def fp_to_world(fp: BoardFootprint, lx: float, ly: float) -> Point:
    r = rot_pt(lx, ly, fp.rot)
    return fp.x + r[0], fp.y + r[1]


def pad_center(fp: BoardFootprint, pad: BoardPad) -> Point:
    return fp_to_world(fp, pad.lx, pad.ly)


def _pad_rect_pts(c: Point, hx: float, hy: float, rot: float) -> list[Point]:
    out = []
    for x, y in ((-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)):
        r = rot_pt(x, y, rot)
        out.append((c[0] + r[0], c[1] + r[1]))
    return out


def pad_shapes(fp: BoardFootprint, pad: BoardPad, infl: float = 0.0) -> list[Shape]:
    """Медные фигуры площадки в мировых координатах (у custom-площадки их несколько)."""
    c = pad_center(fp, pad)
    sx, sy = pad.sx / 2, pad.sy / 2
    if pad.shape == "circle":
        return [circle_shape(c, max(sx, sy) + infl)]
    if pad.shape == "oval":
        r, h = min(sx, sy), abs(sx - sy)
        v = rot_pt(h, 0, pad.rot) if sx >= sy else rot_pt(0, h, pad.rot)
        return [capsule_shape((c[0] - v[0], c[1] - v[1]), (c[0] + v[0], c[1] + v[1]), r + infl)]
    if pad.shape == "custom" and pad.prims:
        out: list[Shape] = []
        if min(sx, sy) > 0:
            out.append(poly_shape(_pad_rect_pts(c, sx, sy, pad.rot), infl))
        for kind, pts, w, _filled in pad.prims:
            wp = [(c[0] + q[0], c[1] + q[1]) for q in (rot_pt(px, py, pad.rot) for px, py in pts)]
            if kind == "poly" and len(wp) >= 3:
                out.append(poly_shape(wp, w / 2 + infl))
            elif kind == "line" and len(wp) == 2:
                out.append(capsule_shape(wp[0], wp[1], w / 2 + infl))
            elif kind == "circle" and len(wp) == 2:
                out.append(circle_shape(wp[0], dist(wp[0], wp[1]) + w / 2 + infl))
            elif kind == "rect" and len(wp) == 2:
                (ax, ay), (bx, by) = pts[0], pts[1]
                loc = [(ax, ay), (bx, ay), (bx, by), (ax, by)]
                rp = [(c[0] + q[0], c[1] + q[1]) for q in (rot_pt(px, py, pad.rot) for px, py in loc)]
                out.append(poly_shape(rp, w / 2 + infl))
        if out:
            return out
    return [poly_shape(_pad_rect_pts(c, sx, sy, pad.rot), infl)]


def pad_shape(fp: BoardFootprint, pad: BoardPad, infl: float = 0.0) -> Shape:
    return pad_shapes(fp, pad, infl)[0]


def pad_hole_shape(fp: BoardFootprint, pad: BoardPad) -> Optional[Shape]:
    """Фигура отверстия площадки (круг или паз) или ``None``."""
    if pad.drill <= 0:
        return None
    c = pad_center(fp, pad)
    dx, dy = pad.drill, (pad.drill_y or pad.drill)
    if abs(dx - dy) < 1e-9:
        return circle_shape(c, dx / 2)
    h = abs(dx - dy) / 2
    v = rot_pt(h, 0, pad.rot) if dx >= dy else rot_pt(0, h, pad.rot)
    return capsule_shape((c[0] - v[0], c[1] - v[1]), (c[0] + v[0], c[1] + v[1]), min(dx, dy) / 2)


def pad_has_copper(pad: BoardPad) -> bool:
    """Есть ли у площадки медь (не только отверстие без пояска)."""
    if not pad.layers:
        return False
    if pad.kind == "hole" and pad.drill > 0 and pad.sx <= pad.drill + 1e-6 and pad.sy <= (pad.drill_y or pad.drill) + 1e-6:
        return False
    return True


def track_shape(t: Track, infl: float = 0.0) -> Shape:
    return capsule_shape((t.x1, t.y1), (t.x2, t.y2), t.w / 2 + infl)


def via_shape(v: Via, infl: float = 0.0) -> Shape:
    return circle_shape((v.x, v.y), v.dia / 2 + infl)


def fp_bbox(fp: BoardFootprint) -> tuple[float, float, float, float]:
    """Габарит корпуса в мировых координатах (площадки + графика; подписи не входят)."""
    xs: list[float] = []
    ys: list[float] = []

    def add(p: Point) -> None:
        xs.append(p[0])
        ys.append(p[1])

    for p in fp.pads:
        for sh in pad_shapes(fp, p):
            b = shape_bbox(sh)
            add((b[0], b[1]))
            add((b[2], b[3]))
    for g in fp.gfx:
        if g.type in ("line", "rect"):
            add(fp_to_world(fp, g.x1, g.y1))
            add(fp_to_world(fp, g.x2, g.y2))
            if g.type == "rect":
                add(fp_to_world(fp, g.x1, g.y2))
                add(fp_to_world(fp, g.x2, g.y1))
        elif g.type in ("circle", "arc"):
            r = math.hypot(g.x2 - g.x1, g.y2 - g.y1)
            c = fp_to_world(fp, g.x1, g.y1)
            add((c[0] - r, c[1] - r))
            add((c[0] + r, c[1] + r))
        elif g.type == "poly":
            for q in g.pts:
                add(fp_to_world(fp, q[0], q[1]))
    if not xs:
        return fp.x, fp.y, fp.x, fp.y
    return min(xs), min(ys), max(xs), max(ys)


def edge_bbox(board: "Board") -> Optional[tuple[float, float, float, float]]:
    xs: list[float] = []
    ys: list[float] = []
    for e in board.edges:
        if e.type == "circle":
            r = math.hypot(e.x2 - e.x1, e.y2 - e.y1)
            xs += [e.x1 - r, e.x1 + r]
            ys += [e.y1 - r, e.y1 + r]
        elif e.type == "arc":
            for p in arc_bbox_points(e):
                xs.append(p[0])
                ys.append(p[1])
        elif e.type == "poly":
            for p in e.pts:
                xs.append(p[0])
                ys.append(p[1])
        else:
            xs += [e.x1, e.x2]
            ys += [e.y1, e.y2]
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def board_bbox(board: "Board") -> tuple[float, float, float, float]:
    eb = edge_bbox(board)
    if eb:
        return eb
    b = None
    for fp in board.footprints:
        f = fp_bbox(fp)
        b = f if b is None else (min(b[0], f[0]), min(b[1], f[1]), max(b[2], f[2]), max(b[3], f[3]))
    return b or (0.0, 0.0, 100.0, 100.0)


def outline_polygon(board: "Board", tol: float = 1e-3) -> Optional[list[Point]]:
    """Контур платы одним замкнутым многоугольником (если Edge.Cuts образует одну петлю)."""
    segs: list[tuple[Point, Point]] = []
    for e in board.edges:
        if e.type == "circle":
            pl = [s[0] for s in edge_segments(e)]
            return pl if len(board.edges) == 1 else None
        segs += edge_segments(e)
    if len(segs) < 3:
        return None
    rest = list(segs)
    a, b = rest.pop(0)
    chain = [a, b]
    while rest:
        for i, (p, q) in enumerate(rest):
            if dist(p, chain[-1]) <= tol:
                chain.append(q)
            elif dist(q, chain[-1]) <= tol:
                chain.append(p)
            else:
                continue
            rest.pop(i)
            break
        else:
            return None
    if dist(chain[0], chain[-1]) > tol:
        return None
    return chain[:-1]


# ---------------------------------------------------------------------------
# Плата
# ---------------------------------------------------------------------------

@dataclass
class Board:
    format: str = "brd"                     # 'brd' | 'kicad_pcb'
    version: int = 0                        # kicad_pcb: номер версии формата
    nets: list[Net] = field(default_factory=lambda: [Net(0, "")])
    classes: list[NetClass] = field(default_factory=list)
    footprints: list[BoardFootprint] = field(default_factory=list)
    edges: list[EdgeItem] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    mask_margin: Optional[float] = None     # зазор маски вокруг площадок (из файла)
    meta: Optional[Handle] = field(default=None, repr=False, compare=False)

    # -- цепи и классы -------------------------------------------------------
    def net_name(self, code: int) -> str:
        for n in self.nets:
            if n.code == code:
                return n.name
        return ""

    def net_code(self, name: str) -> int:
        for n in self.nets:
            if n.name == name:
                return n.code
        return 0

    def ensure_net(self, name: str) -> int:
        """Код цепи по имени; незнакомая цепь добавляется."""
        if not name:
            return 0
        c = self.net_code(name)
        if c:
            return c
        c = max(n.code for n in self.nets) + 1
        self.nets.append(Net(c, name))
        return c

    def class_of_net(self, code: int) -> NetClass:
        name = self.net_name(code)
        for c in self.classes:
            if c.name != "Default" and name in c.nets:
                return c
        for c in self.classes:
            if c.name == "Default":
                return c
        return self.classes[0]

    def clearance(self, n1: int, n2: int) -> float:
        return max(self.class_of_net(n1).clearance, self.class_of_net(n2).clearance)

    def via_drill(self, v: Via) -> float:
        """Диаметр сверла перехода (если не задан — из класса его цепи)."""
        return v.drill if v.drill > 0 else self.class_of_net(v.net).via_drill

    # -- поиск ---------------------------------------------------------------
    def footprint(self, ref: str) -> Optional[BoardFootprint]:
        for fp in self.footprints:
            if fp.ref == ref:
                return fp
        return None

    @property
    def snap(self) -> float:
        """Шаг координат в файле, мм (1 IU для ``.brd``), 0 — без привязки."""
        return 1 / IU_PER_MM if self.format == "brd" else 0.0

    def snap_value(self, v: float) -> float:
        s = self.snap
        return round(v / s) * s if s else round(v, 6)

    # -- копирование ---------------------------------------------------------
    def copy(self) -> "Board":
        """Глубокая копия модели для отмены действий (данные файла общие, не копируются)."""
        import copy as _copy
        return _copy.deepcopy(self)
