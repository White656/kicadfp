"""Размещение корпусов: вынос за контур и автоматическая расстановка внутри контура."""

from __future__ import annotations

import math
from typing import Optional

from .model import (Board, BoardFootprint, edge_bbox, fp_bbox, outline_polygon, pad_center, point_in_poly)

__all__ = ["move_all_outside", "autoplace"]

BBox = tuple[float, float, float, float]


def _reference_bbox(board: Board, skip: set[int]) -> BBox:
    """Габарит «занятой» области: контур платы и неподвижные корпуса."""
    boxes: list[BBox] = []
    eb = edge_bbox(board)
    if eb:
        boxes.append(eb)
    boxes += [fp_bbox(fp) for fp in board.footprints if id(fp) not in skip]
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _spread(board: Board, fps: list[BoardFootprint], spacing: float, margin: float,
            row_width: Optional[float]) -> None:
    if not fps:
        return
    ref = _reference_bbox(board, {id(f) for f in fps})
    sizes = []
    for fp in fps:
        b = fp_bbox(fp)
        sizes.append((b[2] - b[0], b[3] - b[1]))
    if row_width is None:
        row_width = max(60.0, 2.0 * math.sqrt(sum((w + spacing) * (h + spacing) for w, h in sizes)))
    x0, y0 = ref[2] + margin, ref[1]
    x, y, row_h = x0, y0, 0.0
    for fp, (w, h) in zip(fps, sizes):
        if x > x0 and x + w > x0 + row_width:
            x, y, row_h = x0, y + row_h + spacing, 0.0
        b = fp_bbox(fp)
        fp.x = board.snap_value(fp.x + x - b[0])
        fp.y = board.snap_value(fp.y + y - b[1])
        x += w + spacing
        row_h = max(row_h, h)


def move_all_outside(board: Board, *, spacing: float = 2.0, margin: float = 5.0,
                     row_width: Optional[float] = None) -> list[BoardFootprint]:
    """Вынести все неблокированные корпуса справа от контура платы рядами без перекрытий
    (аналог «Переместить все модули» pcbnew). Возвращает перемещённые корпуса."""
    fps = [fp for fp in board.footprints if not fp.locked]
    _spread(board, fps, spacing, margin, row_width)
    return fps


def autoplace(board: Board, *, grid: float = 1.25, spacing: float = 1.0, edge_margin: float = 0.5,
              ) -> list[BoardFootprint]:
    """Расставить неблокированные корпуса внутри контура Edge.Cuts.

    Позиции начала корпуса — на сетке ``grid``; габариты не перекрываются и разнесены не менее
    чем на ``spacing``; блокированные корпуса не сдвигаются и не перекрываются. Жадно, от
    больших корпусов к малым, выбирается позиция с минимальной длиной связей до уже
    размещённых площадок тех же цепей. Корпуса, которым не нашлось места, выносятся за контур
    (как :func:`move_all_outside`) и возвращаются списком."""
    eb = edge_bbox(board)
    if eb is None:
        raise ValueError("у платы нет контура Edge.Cuts: расставлять корпуса некуда")
    slack = 2 * board.snap          # запас на привязку координат к шагу файла
    spacing += slack
    edge_margin += slack
    poly = outline_polygon(board)
    locked = [fp for fp in board.footprints if fp.locked]
    movable = [fp for fp in board.footprints if not fp.locked]
    placed_boxes: list[BBox] = [fp_bbox(fp) for fp in locked]
    net_pts: dict[int, list[tuple[float, float]]] = {}
    for fp in locked:
        for p in fp.pads:
            if p.net > 0:
                net_pts.setdefault(p.net, []).append(pad_center(fp, p))

    def area(fp: BoardFootprint) -> float:
        b = fp_bbox(fp)
        return (b[2] - b[0]) * (b[3] - b[1])

    movable.sort(key=area, reverse=True)
    failed: list[BoardFootprint] = []
    cx0, cy0 = (eb[0] + eb[2]) / 2, (eb[1] + eb[3]) / 2
    for fp in movable:
        b = fp_bbox(fp)
        off = (b[0] - fp.x, b[1] - fp.y, b[2] - fp.x, b[3] - fp.y)
        pads = [(p.net,) + tuple(c - o for c, o in zip(pad_center(fp, p), (fp.x, fp.y)))
                for p in fp.pads if p.net > 0]
        kx0 = int(math.ceil((eb[0] + edge_margin - off[0]) / grid))
        kx1 = int(math.floor((eb[2] - edge_margin - off[2]) / grid))
        ky0 = int(math.ceil((eb[1] + edge_margin - off[1]) / grid))
        ky1 = int(math.floor((eb[3] - edge_margin - off[3]) / grid))
        if placed_boxes:
            cx = sum((q[0] + q[2]) / 2 for q in placed_boxes) / len(placed_boxes)
            cy = sum((q[1] + q[3]) / 2 for q in placed_boxes) / len(placed_boxes)
        else:
            cx, cy = cx0, cy0
        best = None
        for ky in range(ky0, ky1 + 1):
            y = ky * grid
            for kx in range(kx0, kx1 + 1):
                x = kx * grid
                box = (x + off[0], y + off[1], x + off[2], y + off[3])
                if any(box[0] < q[2] + spacing and box[2] + spacing > q[0] and
                       box[1] < q[3] + spacing and box[3] + spacing > q[1] for q in placed_boxes):
                    continue
                if poly is not None and not _inside_poly(box, poly):
                    continue
                score = 0.0
                for net, dx, dy in pads:
                    pts = net_pts.get(net)
                    if pts:
                        px, py = x + dx, y + dy
                        score += min(math.hypot(px - qx, py - qy) for qx, qy in pts)
                score += 0.001 * math.hypot(x - cx, y - cy)
                if best is None or score < best[0] - 1e-9:
                    best = (score, x, y, box)
        if best is None:
            failed.append(fp)
            continue
        _, x, y, box = best
        fp.x, fp.y = board.snap_value(x), board.snap_value(y)
        b2 = fp_bbox(fp)
        placed_boxes.append(b2)
        for p in fp.pads:
            if p.net > 0:
                net_pts.setdefault(p.net, []).append(pad_center(fp, p))
    if failed:
        _spread(board, failed, 2.0, 5.0, None)
    return failed


def _inside_poly(box: BBox, poly: list[tuple[float, float]]) -> bool:
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]
    if not all(point_in_poly(c, poly) for c in corners):
        return False
    return not any(box[0] < px < box[2] and box[1] < py < box[3] for px, py in poly)
