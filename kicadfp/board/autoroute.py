"""Автотрассировщик: волновой A* по сетке, два слоя, переходы.

Порт ``routeConnection``/``autoroute`` из JS-редактора с исправлениями по независимому ревью:

* отверстия площадок (в том числе неметаллизированные) блокируют **оба** слоя и переходы;
* препятствия раздуваются на ``зазор + ширина/2 + запас`` (запас по умолчанию 0,01 мм);
* координаты результата привязываются к шагу файла (1 IU для ``.brd``), нулевые и
  субмикронные отрезки отбрасываются, «хвосты» до центра площадки короче 0,02 мм
  сливаются с первым узлом пути;
* готовый маршрут проверяется точной геометрией против всех чужих объектов; при нарушении
  препятствие раздувается ещё и маршрут строится заново (до ``retries`` раз).
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Optional

from .connectivity import RatEdge, ratsnest
from .model import (Board, Shape, Track, Via, board_bbox, capsule_shape, edge_bbox, edge_segments,
                    pad_has_copper, pad_hole_shape, pad_shapes, point_in_poly, pt_seg_dist, shape_bbox,
                    shape_dist, track_pieces, via_shape)

__all__ = ["RouteResult", "AutorouteResult", "route_connection", "autoroute"]

MARGIN = 0.01          # запас на округление к сетке файла и погрешность клеток, мм
TAIL_MERGE = 0.02      # хвост до центра площадки короче этого сливается с узлом пути


@dataclass
class RouteResult:
    tracks: list[Track] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)


@dataclass
class AutorouteResult:
    ok: int
    failed: list[RatEdge]
    total: int
    #: Причины неудач: ``id(связи) -> текст`` (для подсказки в интерфейсе).
    reasons: dict[int, str] = field(default_factory=dict)

    def reason(self, e: RatEdge) -> str:
        return self.reasons.get(id(e), "путь не найден")


@dataclass
class _Obstacle:
    shape: Shape
    layers: tuple[str, ...]
    net: int
    kind: str                 # pad | hole | track | via | edge
    key: int = 0


def _pt_shape_dist(px: float, py: float, sh: Shape) -> float:
    pts = sh.pts
    if not sh.closed:
        if len(pts) == 1:
            return math.hypot(px - pts[0][0], py - pts[0][1]) - sh.r
        return pt_seg_dist((px, py), pts[0], pts[1]) - sh.r
    if point_in_poly((px, py), pts):
        return -sh.r
    n = len(pts)
    return min(pt_seg_dist((px, py), pts[i], pts[(i + 1) % n]) for i in range(n)) - sh.r


class _Grid:
    def __init__(self, bb: tuple[float, float, float, float], res: float) -> None:
        self.res = res
        self.x0 = math.floor(bb[0] / res) * res
        self.y0 = math.floor(bb[1] / res) * res
        self.nx = int(math.ceil((bb[2] - self.x0) / res)) + 1
        self.ny = int(math.ceil((bb[3] - self.y0) / res)) + 1
        self.n = self.nx * self.ny

    def key(self) -> tuple:
        return (self.x0, self.y0, self.nx, self.ny, self.res)

    def mark(self, arrs: list[bytearray], sh: Shape, d: float, cache: Optional[dict] = None) -> None:
        """Пометить клетки, центр которых ближе ``d`` к фигуре (``cache`` — уже посчитанные
        наборы клеток ``(фигура, d) -> клетки``; сетка у всех связей одной платы одна)."""
        if cache is not None:
            ck = (sh, round(d, 9))
            cells = cache.get(ck)
            if cells is None:
                cells = cache[ck] = self._cells(sh, d)
            for a in arrs:
                for k in cells:
                    a[k] = 1
            return
        cells = self._cells(sh, d)
        for a in arrs:
            for k in cells:
                a[k] = 1

    def _cells(self, sh: Shape, d: float) -> tuple[int, ...]:
        out: list[int] = []
        b = shape_bbox(sh)
        res = self.res
        i0 = max(0, int(math.floor((b[0] - d - self.x0) / res)))
        i1 = min(self.nx - 1, int(math.ceil((b[2] + d - self.x0) / res)))
        j0 = max(0, int(math.floor((b[1] - d - self.y0) / res)))
        j1 = min(self.ny - 1, int(math.ceil((b[3] + d - self.y0) / res)))
        for j in range(j0, j1 + 1):
            y = self.y0 + j * res
            for i in range(i0, i1 + 1):
                if _pt_shape_dist(self.x0 + i * res, y, sh) < d - 1e-9:
                    out.append(j * self.nx + i)
        return tuple(out)


def _obstacles(board: Board, net: int) -> list[_Obstacle]:
    obs: list[_Obstacle] = []

    def add(shape: Shape, layers, onet: int, kind: str) -> None:
        obs.append(_Obstacle(shape, tuple(layers), onet, kind, len(obs)))

    for fp in board.footprints:
        for p in fp.pads:
            if p.net == net and p.net != 0:
                continue
            if pad_has_copper(p):
                for sh in pad_shapes(fp, p):
                    add(sh, p.layers, p.net, "pad")
            h = pad_hole_shape(fp, p)
            if h is not None:
                add(h, ("F", "B"), p.net, "hole")
    for t in board.tracks:
        if t.net != net or t.net == 0:
            for a, b in track_pieces(t):
                add(capsule_shape(a, b, t.w / 2), (t.layer,), t.net, "track")
    for v in board.vias:
        if v.net != net or v.net == 0:
            add(via_shape(v), ("F", "B"), v.net, "via")
    for e in board.edges:
        for a, b in edge_segments(e):
            add(capsule_shape(a, b, (e.w or 0) / 2), ("F", "B"), 0, "edge")
    return obs


def _snap_pt(board: Board, x: float, y: float) -> tuple[float, float]:
    return board.snap_value(x), board.snap_value(y)


def _verify(board: Board, net: int, tracks: list[Track], vias: list[Via], obs: list[_Obstacle]) -> dict[int, float]:
    """Нарушения зазора результата против чужих объектов: ``{ключ препятствия: нехватка, мм}``."""
    bad: dict[int, float] = {}
    for o in obs:
        if o.kind == "edge":
            continue
        need = board.clearance(net, o.net)
        for t in tracks:
            if t.layer not in o.layers:
                continue
            d = shape_dist(capsule_shape((t.x1, t.y1), (t.x2, t.y2), t.w / 2), o.shape)
            if d < need - 1e-6:
                bad[o.key] = max(bad.get(o.key, 0.0), need - d)
        for v in vias:
            d = shape_dist(via_shape(v), o.shape)
            if d < need - 1e-6:
                bad[o.key] = max(bad.get(o.key, 0.0), need - d)
    return bad


def route_connection(board: Board, e: RatEdge, *, res: float = 0.25, via_cost: float = 12.0,
                     margin: float = MARGIN, max_iter: int = 600000, retries: int = 5,
                     cache: Optional[dict] = None) -> Optional[RouteResult]:
    """Проложить одну связь ``e`` (:class:`RatEdge`); ``None`` — путь не найден.

    ``cache`` — общий словарь растра препятствий для серии связей одной платы (ускоряет
    :func:`autoroute`; между изменениями правил/сетки его нужно сбрасывать)."""
    net = e.net
    cls = board.class_of_net(net)
    w = cls.width
    clr_all = max(c.clearance for c in board.classes)
    vr = cls.via_dia / 2
    bb = board_bbox(board)
    obs = _obstacles(board, net)
    extra: dict[int, float] = {}
    eb = edge_bbox(board)
    for _attempt in range(retries + 1):
        r = _route_once(board, e, obs, extra, res, via_cost, margin, max_iter, w, vr, clr_all, bb, eb, cls,
                        cache)
        if r is None:
            return None
        bad = _verify(board, net, r.tracks, r.vias, obs)
        if not bad:
            return r
        for k, deficit in bad.items():
            extra[k] = extra.get(k, 0.0) + max(deficit + 0.005, res * 0.25)
    return None


def _route_once(board: Board, e: RatEdge, obs: list[_Obstacle], extra: dict[int, float], res: float,
                via_cost: float, margin: float, max_iter: int, w: float, vr: float, clr_all: float,
                bb, eb, cls, cache: Optional[dict] = None) -> Optional[RouteResult]:
    G = _Grid(bb, res)
    if cache is not None:
        cache = cache.setdefault(G.key(), {})
    blk = {"F": bytearray(G.n), "B": bytearray(G.n)}
    vblk = bytearray(G.n)
    for o in obs:
        add = extra.get(o.key, 0.0)
        arrs = [blk[l] for l in o.layers if l in blk]
        G.mark(arrs, o.shape, clr_all + w / 2 + margin + add, cache)
        G.mark([vblk], o.shape, clr_all + vr + margin + add, cache)
    band_key = ("band", eb, round(clr_all + w / 2 + margin, 9), round(clr_all + vr + margin, 9))
    if eb and cache is not None and band_key in cache:
        bt, bv = cache[band_key]
        for l in ("F", "B"):
            a = blk[l]
            for k in bt:
                a[k] = 1
        for k in bv:
            vblk[k] = 1
    elif eb:
        band_t, band_v = clr_all + w / 2 + margin, clr_all + vr + margin
        bt_l: list[int] = []
        bv_l: list[int] = []
        for j in range(G.ny):
            y = G.y0 + j * res
            for i in range(G.nx):
                x = G.x0 + i * res
                d = min(x - eb[0], eb[2] - x, y - eb[1], eb[3] - y)
                k = j * G.nx + i
                if d < band_t:
                    blk["F"][k] = 1
                    blk["B"][k] = 1
                    bt_l.append(k)
                if d < band_v:
                    vblk[k] = 1
                    bv_l.append(k)
        if cache is not None:
            cache[band_key] = (tuple(bt_l), tuple(bv_l))

    A, Bp = (e.a.x, e.a.y), (e.b.x, e.b.y)
    si, sj = int(round((A[0] - G.x0) / res)), int(round((A[1] - G.y0) / res))
    gi, gj = int(round((Bp[0] - G.x0) / res)), int(round((Bp[1] - G.y0) / res))
    if not (0 <= si < G.nx and 0 <= sj < G.ny and 0 <= gi < G.nx and 0 <= gj < G.ny):
        return None
    sk, gk = sj * G.nx + si, gj * G.nx + gi
    LAY = ("F", "B")
    for l in LAY:
        if l in e.a.layers:
            blk[l][sk] = 0
        if l in e.b.layers:
            blk[l][gk] = 0
    n = G.n
    INF = float("inf")
    g = [INF] * (2 * n)
    par = [-1] * (2 * n)
    dir_of = [-1] * (2 * n)
    closed = bytearray(2 * n)
    heap: list = []
    cnt = 0
    nx = G.nx

    def h(k: int) -> float:
        dx, dy = abs(k % nx - gi), abs(k // nx - gj)
        return max(dx, dy) + 0.41421356 * min(dx, dy)

    for li in range(2):
        if LAY[li] in e.a.layers and not blk[LAY[li]][sk]:
            s = li * n + sk
            g[s] = 0.0
            heapq.heappush(heap, (h(sk), cnt, s))
            cnt += 1
    DIRS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
    turn_cost = 0.3
    found = -1
    it = 0
    while heap:
        it += 1
        if it > max_iter:
            break
        _, _, s = heapq.heappop(heap)
        if closed[s]:
            continue
        closed[s] = 1
        li = 1 if s >= n else 0
        k = s - li * n
        if k == gk and LAY[li] in e.b.layers:
            found = s
            break
        i, j = k % nx, k // nx
        b = blk[LAY[li]]
        gs = g[s]
        pd = dir_of[s]
        for d in range(8):
            ni, nj = i + DIRS[d][0], j + DIRS[d][1]
            if ni < 0 or nj < 0 or ni >= nx or nj >= G.ny:
                continue
            nk = nj * nx + ni
            if b[nk]:
                continue
            if d & 1 and (b[j * nx + ni] or b[nj * nx + i]):
                continue
            ns = li * n + nk
            if closed[ns]:
                continue
            c = gs + (1.41421356 if d & 1 else 1.0) + (turn_cost if pd >= 0 and pd != d else 0.0)
            if c < g[ns]:
                g[ns] = c
                par[ns] = s
                dir_of[ns] = d
                heapq.heappush(heap, (c + h(nk), cnt, ns))
                cnt += 1
        if not vblk[k] and not blk["F"][k] and not blk["B"][k]:
            ns = (1 - li) * n + k
            if not closed[ns] and gs + via_cost < g[ns]:
                g[ns] = gs + via_cost
                par[ns] = s
                dir_of[ns] = -1
                heapq.heappush(heap, (g[ns] + h(k), cnt, ns))
                cnt += 1
    if found < 0:
        return None
    path: list[tuple[float, float, str]] = []
    s = found
    while s >= 0:
        li = 1 if s >= n else 0
        k = s - li * n
        path.append((G.x0 + (k % nx) * res, G.y0 + (k // nx) * res, LAY[li]))
        s = par[s]
    path.reverse()
    return _build_route(board, e, path, w, cls)


def _build_route(board: Board, e: RatEdge, path: list[tuple[float, float, str]], w: float, cls) -> RouteResult:
    net = e.net
    A, Bp = (e.a.x, e.a.y), (e.b.x, e.b.y)
    # упрощение: убираем промежуточные узлы на прямых, переходы — на смене слоя
    nodes: list[tuple[float, float, str]] = [path[0]]
    vias_at: list[tuple[float, float]] = []
    pdir = None
    for idx in range(1, len(path)):
        p, prev = path[idx], path[idx - 1]
        if p[2] != prev[2]:
            nodes.append(prev)           # конец участка на старом слое
            vias_at.append((p[0], p[1]))
            nodes.append(p)              # начало на новом слое (тот же XY)
            pdir = None
            continue
        d = ((p[0] > prev[0]) - (p[0] < prev[0]), (p[1] > prev[1]) - (p[1] < prev[1]))
        if pdir is not None and d != pdir:
            nodes.append(prev)
        pdir = d
    nodes.append(path[-1])
    # хвосты до центров площадок
    first, last = nodes[0], nodes[-1]
    pre: list[tuple[float, float, str]] = []
    post: list[tuple[float, float, str]] = []
    if math.hypot(A[0] - first[0], A[1] - first[1]) < TAIL_MERGE:
        nodes[0] = (A[0], A[1], first[2])
    else:
        pre = [(A[0], A[1], first[2])]
    if math.hypot(Bp[0] - last[0], Bp[1] - last[1]) < TAIL_MERGE:
        nodes[-1] = (Bp[0], Bp[1], last[2])
    else:
        post = [(Bp[0], Bp[1], last[2])]
    nodes = pre + nodes + post
    # привязка к сетке файла и удаление повторов
    snapped: list[tuple[float, float, str]] = []
    for x, y, l in nodes:
        sx, sy = _snap_pt(board, x, y)
        if snapped and snapped[-1] == (sx, sy, l):
            continue
        snapped.append((sx, sy, l))
    res = RouteResult()
    for i in range(len(snapped) - 1):
        a, b = snapped[i], snapped[i + 1]
        if a[2] != b[2] or (a[0], a[1]) == (b[0], b[1]):
            continue
        res.tracks.append(Track(a[0], a[1], b[0], b[1], w, a[2], net))
    for vx, vy in vias_at:
        sx, sy = _snap_pt(board, vx, vy)
        res.vias.append(Via(sx, sy, cls.via_dia, cls.via_drill, net))
    return res


def autoroute(board: Board, *, skip_classes: tuple[str, ...] | list[str] = (), net: Optional[int] = None,
              res: float = 0.25, via_cost: float = 12.0) -> AutorouteResult:
    """Развести все неразведённые связи (кроме цепей классов ``skip_classes``).

    Новые дорожки и переходы добавляются в ``board.tracks``/``board.vias``; связи
    обрабатываются от коротких к длинным. Возвращает :class:`AutorouteResult`."""
    skip = set(skip_classes)
    edges, _ = ratsnest(board)
    todo = [x for x in edges if board.class_of_net(x.net).name not in skip and (net is None or x.net == net)]
    todo.sort(key=lambda x: x.length)
    failed: list[RatEdge] = []
    reasons: dict[int, str] = {}
    ok = 0
    cache: dict = {}
    eb = edge_bbox(board)
    for x in todo:
        if eb and not all(eb[0] <= p.x <= eb[2] and eb[1] <= p.y <= eb[3] for p in (x.a, x.b)):
            failed.append(x)
            reasons[id(x)] = "площадка вне контура платы"
            continue
        r = route_connection(board, x, res=res, via_cost=via_cost, cache=cache)
        if r is None:
            failed.append(x)
            continue
        board.tracks.extend(r.tracks)
        board.vias.extend(r.vias)
        ok += 1
    return AutorouteResult(ok, failed, len(todo), reasons)
