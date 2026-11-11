"""Проверка правил проектирования (DRC): зазоры, отверстия, контур платы, неразведённые связи."""

from __future__ import annotations

from dataclasses import dataclass

from .connectivity import ratsnest
from .model import (EPS, Board, BoardPad, Shape, capsule_shape, edge_bbox, fp_bbox, pad_center, pad_has_copper,
                    pad_hole_shape, pad_shapes, shape_bbox, shape_dist, track_pieces, via_shape)

__all__ = ["DrcError", "drc"]


@dataclass
class DrcError:
    x: float
    y: float
    msg: str
    kind: str = "clearance"       # clearance | hole | outline | unrouted


def _fmt(v: float) -> str:
    r = round(v, 6)
    return ("%.6f" % r).rstrip("0").rstrip(".") or "0"


def _gap(a: tuple, b: tuple) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _different(a: int, b: int) -> bool:
    return a != b or a == 0


class _Item:
    __slots__ = ("shapes", "bbox", "net", "layers", "obj", "label", "pos", "group", "fp")

    def __init__(self, shapes: list[Shape], net: int, layers: list[str], obj, label: str, pos, group=-1, fp=None):
        self.shapes = shapes
        bs = [shape_bbox(s) for s in shapes]
        self.bbox = (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
        self.net = net
        self.layers = layers
        self.obj = obj
        self.label = label
        self.pos = pos
        self.group = group
        self.fp = fp


def _min_dist(a: _Item, b: _Item, limit: float) -> float:
    """Минимальный зазор между фигурами элементов (с отсечением по габаритам)."""
    if _gap(a.bbox, b.bbox) > limit:
        return limit + 1
    return min(shape_dist(s1, s2) for s1 in a.shapes for s2 in b.shapes)


def drc(board: Board, include_unrouted: bool = True) -> list[DrcError]:
    """Список нарушений. Отверстия площадок блокируют оба слоя; между площадками соседних
    цепей и корпусов проверяется зазор; ``kind='unrouted'`` — неразведённые связи."""
    errs: list[DrcError] = []
    clr = board.clearance

    pads: list[_Item] = []
    holes: list[_Item] = []
    for fp in board.footprints:
        for p in fp.pads:
            c = pad_center(fp, p)
            if pad_has_copper(p):
                pads.append(_Item(pad_shapes(fp, p), p.net, p.layers, p, f"{fp.ref}:{p.num}", c, fp=fp))
            h = pad_hole_shape(fp, p)
            if h is not None:
                holes.append(_Item([h], p.net, ["F", "B"], p, f"{fp.ref}:{p.num}", c, fp=fp))
    tracks: list[_Item] = []
    for gi, t in enumerate(board.tracks):
        for a, b in track_pieces(t):
            tracks.append(_Item([capsule_shape(a, b, t.w / 2)], t.net, [t.layer], t, "",
                                ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), group=gi))
    vias = [_Item([via_shape(v)], v.net, ["F", "B"], v, "", (v.x, v.y)) for v in board.vias]

    def report(d: float, c: float, x: float, y: float, text: str, kind: str = "clearance") -> None:
        errs.append(DrcError(x, y, f"{text}: зазор {_fmt(max(0.0, d))} < {_fmt(c)} мм", kind))

    def hole_applies(other_net: int, h: _Item, layer_ok: bool) -> bool:
        """Отверстие проверяется отдельно, если оно чужое и его медь не проверена как площадка."""
        if not (_different(other_net, h.net) or h.net == 0):
            return False
        pad: BoardPad = h.obj
        if h.net != 0 and pad_has_copper(pad) and layer_ok:
            return False
        return True

    # дорожка – дорожка / площадка / переход / отверстие
    for i, a in enumerate(tracks):
        for b in tracks[i + 1:]:
            if a.layers[0] != b.layers[0] or a.group == b.group or not _different(a.net, b.net):
                continue
            c = clr(a.net, b.net)
            d = _min_dist(a, b, c)
            if d < c - EPS:
                report(d, c, a.pos[0], a.pos[1], "Дорожка–дорожка")
                errs[-1].msg += f" ({board.net_name(a.net)} / {board.net_name(b.net)})"
        for p in pads:
            if a.layers[0] not in p.layers or not _different(a.net, p.net):
                continue
            c = clr(a.net, p.net)
            d = _min_dist(a, p, c)
            if d < c - EPS:
                report(d, c, p.pos[0], p.pos[1], f"Дорожка–площадка {p.label}")
        for v in vias:
            if not _different(a.net, v.net):
                continue
            c = clr(a.net, v.net)
            d = _min_dist(a, v, c)
            if d < c - EPS:
                report(d, c, v.pos[0], v.pos[1], "Дорожка–переход")
        for h in holes:
            if not hole_applies(a.net, h, a.layers[0] in h.obj.layers):
                continue
            c = clr(a.net, h.net)
            d = _min_dist(a, h, c)
            if d < c - EPS:
                report(d, c, h.pos[0], h.pos[1], f"Дорожка–отверстие {h.label}", "hole")
    # переход – переход / площадка / отверстие
    for i, v in enumerate(vias):
        for w in vias[i + 1:]:
            if not _different(v.net, w.net):
                continue
            c = clr(v.net, w.net)
            d = _min_dist(v, w, c)
            if d < c - EPS:
                report(d, c, v.pos[0], v.pos[1], "Переход–переход")
        for p in pads:
            if not _different(v.net, p.net):
                continue
            c = clr(v.net, p.net)
            d = _min_dist(v, p, c)
            if d < c - EPS:
                report(d, c, v.pos[0], v.pos[1], f"Переход–площадка {p.label}")
        for h in holes:
            if not hole_applies(v.net, h, True):
                continue
            c = clr(v.net, h.net)
            d = _min_dist(v, h, c)
            if d < c - EPS:
                report(d, c, v.pos[0], v.pos[1], f"Переход–отверстие {h.label}", "hole")
    # площадка – площадка
    for i, p in enumerate(pads):
        for q in pads[i + 1:]:
            if not set(p.layers) & set(q.layers):
                continue
            if p.fp is q.fp and p.net == q.net:
                continue
            if p.net == q.net and p.net != 0:
                continue
            c = clr(p.net, q.net)
            d = _min_dist(p, q, c)
            if d < c - EPS:
                report(d, c, p.pos[0], p.pos[1], f"Площадка–площадка {p.label} / {q.label}")
    # контур платы
    eb = edge_bbox(board)
    if eb:
        for fp in board.footprints:
            b = fp_bbox(fp)
            if b[0] < eb[0] - EPS or b[1] < eb[1] - EPS or b[2] > eb[2] + EPS or b[3] > eb[3] + EPS:
                errs.append(DrcError(fp.x, fp.y, f"Корпус {fp.ref} выходит за контур платы", "outline"))
        for t in board.tracks:
            for pt in ((t.x1, t.y1), (t.x2, t.y2)):
                if pt[0] < eb[0] - EPS or pt[1] < eb[1] - EPS or pt[0] > eb[2] + EPS or pt[1] > eb[3] + EPS:
                    errs.append(DrcError(pt[0], pt[1], "Дорожка за контуром платы", "outline"))
    if include_unrouted:
        edges, _ = ratsnest(board)
        for e in edges:
            errs.append(DrcError((e.a.x + e.b.x) / 2, (e.a.y + e.b.y) / 2,
                                 f"Не разведено: {board.net_name(e.net)} ({_fmt(e.length)} мм)", "unrouted"))
    return errs
