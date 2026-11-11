"""Связность: медные объекты платы и линии связей (остовное дерево минимальной длины на цепь)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .model import (Board, BoardFootprint, BoardPad, Shape, dist, pad_center, pad_has_copper, pad_shapes,
                    pt_seg_dist, shape_dist, track_pieces, via_shape, circle_shape, capsule_shape)

__all__ = ["CopperItem", "Anchor", "RatEdge", "copper_items", "ratsnest", "TOUCH_TOL"]

TOUCH_TOL = 0.005


@dataclass
class CopperItem:
    kind: str                     # 'pad' | 'track' | 'via'
    net: int
    layers: list[str]
    obj: Any                      # BoardPad | Track | Via
    shape: Shape                  # для площадки/перехода (у дорожки — отрезок)
    center: tuple[float, float]
    a: tuple[float, float] = (0.0, 0.0)   # дорожка: концы отрезка
    b: tuple[float, float] = (0.0, 0.0)
    w: float = 0.0
    fp: BoardFootprint | None = None
    shapes: list[Shape] = field(default_factory=list)
    ref: str = ""
    group: int = -1               # дорожка: номер исходного объекта (кусочки дуги — один)


@dataclass
class Anchor:
    x: float
    y: float
    layers: list[str]
    item: CopperItem


@dataclass
class RatEdge:
    net: int
    a: Anchor
    b: Anchor
    length: float


def copper_items(board: Board) -> list[CopperItem]:
    items: list[CopperItem] = []
    for fp in board.footprints:
        for p in fp.pads:
            if p.net > 0 and p.layers and pad_has_copper(p):
                shs = pad_shapes(fp, p)
                items.append(CopperItem("pad", p.net, list(p.layers), p, shs[0], pad_center(fp, p), fp=fp,
                                        shapes=shs, ref=f"{fp.ref}:{p.num}"))
    for gi, t in enumerate(board.tracks):
        if t.net > 0:
            for a, b in track_pieces(t):
                items.append(CopperItem("track", t.net, [t.layer], t, capsule_shape(a, b, t.w / 2), a, a=a, b=b,
                                        w=t.w, group=gi))
    for v in board.vias:
        if v.net > 0:
            items.append(CopperItem("via", v.net, ["F", "B"], v, via_shape(v), (v.x, v.y)))
    return items


def touches(a: CopperItem, b: CopperItem) -> bool:
    if not any(l in b.layers for l in a.layers):
        return False
    tol = TOUCH_TOL
    if a.kind == "track" and b.kind == "track":
        return (pt_seg_dist(a.a, b.a, b.b) <= b.w / 2 + tol or pt_seg_dist(a.b, b.a, b.b) <= b.w / 2 + tol or
                pt_seg_dist(b.a, a.a, a.b) <= a.w / 2 + tol or pt_seg_dist(b.b, a.a, a.b) <= a.w / 2 + tol)
    if a.kind == "track" or b.kind == "track":
        t, o = (a, b) if a.kind == "track" else (b, a)
        shs = o.shapes or [o.shape]
        pa, pb = circle_shape(t.a, 0), circle_shape(t.b, 0)
        return any(shape_dist(pa, s) <= tol or shape_dist(pb, s) <= tol for s in shs)
    if a.kind == "via" and b.kind == "via":
        return dist(a.center, b.center) <= max(a.obj.dia, b.obj.dia) / 2
    if a.kind == "pad" and b.kind == "pad":
        return False
    pd, vi = (a, b) if a.kind == "pad" else (b, a)
    pt = circle_shape(vi.center, 0)
    return any(shape_dist(pt, s) <= tol for s in (pd.shapes or [pd.shape]))


def _anchors(it: CopperItem) -> list[Anchor]:
    if it.kind == "pad":
        return [Anchor(it.center[0], it.center[1], it.layers, it)]
    if it.kind == "via":
        return [Anchor(it.center[0], it.center[1], ["F", "B"], it)]
    return [Anchor(it.a[0], it.a[1], it.layers, it), Anchor(it.b[0], it.b[1], it.layers, it)]


def ratsnest(board: Board) -> tuple[list[RatEdge], int]:
    """Линии связей: (список :class:`RatEdge`, число несоединённых связей)."""
    items = copper_items(board)
    by_net: dict[int, list[CopperItem]] = {}
    for it in items:
        by_net.setdefault(it.net, []).append(it)
    edges: list[RatEdge] = []
    for net, lst in by_net.items():
        par = list(range(len(lst)))

        def find(i: int) -> int:
            while par[i] != i:
                par[i] = par[par[i]]
                i = par[i]
            return i

        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                if find(i) != find(j) and touches(lst[i], lst[j]):
                    par[find(i)] = find(j)
        groups: dict[int, list[CopperItem]] = {}
        for i, it in enumerate(lst):
            groups.setdefault(find(i), []).append(it)
        cl = [g for g in groups.values() if any(it.kind == "pad" for it in g)]
        if len(cl) < 2:
            continue
        anch = [[a for it in g for a in _anchors(it)] for g in cl]
        in_tree = [0]
        rest = list(range(1, len(cl)))
        while rest:
            best = None
            for ti in in_tree:
                for ri in rest:
                    for a in anch[ti]:
                        for b in anch[ri]:
                            d = dist((a.x, a.y), (b.x, b.y))
                            if best is None or d < best[0]:
                                best = (d, a, b, ri)
            d, a, b, ri = best
            edges.append(RatEdge(net, a, b, d))
            in_tree.append(ri)
            rest.remove(ri)
    return edges, len(edges)
