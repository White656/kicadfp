"""Экспорт производственных файлов: Gerber RS-274X (метрические) и сверловка Excellon.

Слои: ``F.Cu``, ``B.Cu`` (дорожки, площадки, переходы), ``F.Mask``, ``B.Mask`` (окна маски:
площадки, увеличенные на зазор маски), ``F.SilkS`` (шёлк корпусов без подписей), ``Edge.Cuts``.
Формат координат ``%FSLAX46Y46*%`` (микрометры с тремя лишними знаками), единицы ``%MOMM*%``.
Ось Y перевёрнута (в Gerber Y растёт вверх), начало координат — левый нижний угол
габарита платы с отступом; файл сверловки использует то же начало, поэтому слои совмещаются.
Дуги и окружности выводятся ломаными (допуск 5 мкм); прямоугольные площадки под
произвольным углом и многоугольники — областями ``G36/G37``.
"""

from __future__ import annotations

import datetime as _dt
import math
import os
from typing import Optional

from .model import (Board, BoardFootprint, BoardPad, Shape, arc_polyline, board_bbox, edge_segments, fp_bbox,
                    fp_to_world, pad_center, pad_has_copper, pad_hole_shape, pad_shapes, track_pieces)

__all__ = ["export_gerbers", "gerber_layer", "excellon_drill", "DEFAULT_MASK_MARGIN"]

DEFAULT_MASK_MARGIN = 0.15
_SCALE = 1_000_000


class _Frame:
    """Преобразование координат платы в координаты Gerber/Excellon (Y вверх, начало слева-снизу)."""

    def __init__(self, board: Board) -> None:
        x0, y0, x1, y1 = board_bbox(board)
        for fp in board.footprints:
            b = fp_bbox(fp)
            x0, y0, x1, y1 = min(x0, b[0]), min(y0, b[1]), max(x1, b[2]), max(y1, b[3])
        for t in board.tracks:
            x0, y0 = min(x0, t.x1, t.x2), min(y0, t.y1, t.y2)
            x1, y1 = max(x1, t.x1, t.x2), max(y1, t.y1, t.y2)
        self.ox = x0 - 2.0
        self.oy = y1 + 2.0

    def xy(self, x: float, y: float) -> tuple[float, float]:
        return x - self.ox, self.oy - y


class _Plot:
    def __init__(self, frame: _Frame) -> None:
        self.f = frame
        self.aps: dict[tuple, int] = {}
        self.body: list[str] = []
        self.cur: Optional[int] = None
        self.ops = 0

    # -- апертуры --------------------------------------------------------
    def ap(self, kind: str, *dims: float) -> int:
        key = (kind,) + tuple(round(max(d, 0.001), 6) for d in dims)
        if key not in self.aps:
            self.aps[key] = 10 + len(self.aps)
        return self.aps[key]

    def select(self, code: int) -> None:
        if self.cur != code:
            self.body.append(f"D{code}*")
            self.cur = code

    def _c(self, x: float, y: float) -> str:
        fx, fy = self.f.xy(x, y)
        return f"X{int(round(fx * _SCALE))}Y{int(round(fy * _SCALE))}"

    # -- примитивы -------------------------------------------------------
    def flash(self, code: int, x: float, y: float) -> None:
        self.select(code)
        self.body.append(self._c(x, y) + "D03*")
        self.ops += 1

    def stroke(self, code: int, pts: list[tuple[float, float]]) -> None:
        if not pts:
            return
        if len(pts) == 1 or all(p == pts[0] for p in pts):
            self.flash(code, *pts[0])
            return
        self.select(code)
        self.body.append(self._c(*pts[0]) + "D02*")
        for p in pts[1:]:
            self.body.append(self._c(*p) + "D01*")
        self.ops += 1

    def region(self, pts: list[tuple[float, float]]) -> None:
        if len(pts) < 3:
            return
        self.body.append("G36*")
        self.body.append(self._c(*pts[0]) + "D02*")
        for p in pts[1:] + [pts[0]]:
            self.body.append(self._c(*p) + "D01*")
        self.body.append("G37*")
        self.ops += 1

    # -- вывод -----------------------------------------------------------
    def text(self, name: str) -> str:
        head = ["G04 kicadfp Gerber RS-274X*", f"G04 Layer: {name}*",
                f"G04 Created {_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*",
                "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%"]
        for key, code in self.aps.items():
            kind, dims = key[0], key[1:]
            head.append(f"%ADD{code}{kind},{'X'.join('%.6f' % d for d in dims)}*%")
        return "\n".join(head + ["G01*"] + self.body + ["M02*"]) + "\n"


def _is_orth(rot: float) -> Optional[bool]:
    """True — угол кратен 180, False — кратен 90 (нечётно), None — произвольный."""
    r = rot % 180
    if min(r, 180 - r) < 1e-6:
        return True
    if abs(r - 90) < 1e-6:
        return False
    return None


def _flash_pad(pl: _Plot, fp: BoardFootprint, pad: BoardPad, grow: float = 0.0) -> None:
    c = pad_center(fp, pad)
    sx, sy = pad.sx + 2 * grow, pad.sy + 2 * grow
    if sx <= 0 or sy <= 0:
        return
    if pad.shape == "circle":
        pl.flash(pl.ap("C", max(sx, sy)), *c)
        return
    if pad.shape == "oval":
        o = _is_orth(pad.rot)
        if abs(sx - sy) < 1e-9:
            pl.flash(pl.ap("C", sx), *c)
        elif o is not None:
            pl.flash(pl.ap("O", *((sx, sy) if o else (sy, sx))), *c)
        else:
            sh = pad_shapes(fp, pad, grow)[0]
            pl.stroke(pl.ap("C", 2 * sh.r), [sh.pts[0], sh.pts[1]])
        return
    if pad.shape == "custom" and pad.prims:
        for sh in pad_shapes(fp, pad, grow):
            _fill_shape(pl, sh)
        return
    o = _is_orth(pad.rot)          # rect, roundrect, trapezoid
    if o is not None:
        pl.flash(pl.ap("R", *((sx, sy) if o else (sy, sx))), *c)
    else:
        _fill_shape(pl, pad_shapes(fp, pad, 0.0)[0], grow)


def _fill_shape(pl: _Plot, sh: Shape, grow: float = 0.0) -> None:
    r = sh.r + grow
    if not sh.closed:
        pl.stroke(pl.ap("C", 2 * r), [tuple(p) for p in sh.pts])
        return
    pl.region([tuple(p) for p in sh.pts])
    if r > 1e-9:       # раздутый многоугольник: контур обводится круглой апертурой
        pts = [tuple(p) for p in sh.pts]
        pl.stroke(pl.ap("C", 2 * r), pts + [pts[0]])


def _poly_segments(pts: list[tuple[float, float]], closed: bool = False) -> list[tuple[float, float]]:
    return pts + [pts[0]] if closed and pts else pts


def _fp_silk(pl: _Plot, fp: BoardFootprint, side: str) -> None:
    for g in fp.gfx:
        if g.fab or g.layer != side:
            continue
        w = g.w if g.w > 0 else 0.1
        code = pl.ap("C", w)

        def W(x: float, y: float) -> tuple[float, float]:
            return fp_to_world(fp, x, y)
        if g.type == "line":
            pl.stroke(code, [W(g.x1, g.y1), W(g.x2, g.y2)])
        elif g.type == "rect":
            pts = [W(g.x1, g.y1), W(g.x2, g.y1), W(g.x2, g.y2), W(g.x1, g.y2)]
            pl.stroke(code, pts + [pts[0]])
        elif g.type == "circle":
            r = math.hypot(g.x2 - g.x1, g.y2 - g.y1)
            pl.stroke(code, [W(*p) for p in arc_polyline(g.x1, g.y1, g.x1 + r, g.y1, 360.0)])
        elif g.type == "arc":
            pl.stroke(code, [W(*p) for p in arc_polyline(g.x1, g.y1, g.x2, g.y2, g.angle)])
        elif g.type == "poly" and g.pts:
            pts = [W(*p) for p in g.pts]
            pl.stroke(code, pts + [pts[0]])


def gerber_layer(board: Board, layer: str, *, mask_margin: Optional[float] = None, tent_vias: bool = True,
                 frame: Optional[_Frame] = None) -> str:
    """Текст Gerber для слоя ``F.Cu``/``B.Cu``/``F.Mask``/``B.Mask``/``F.SilkS``/``B.SilkS``/``Edge.Cuts``."""
    frame = frame or _Frame(board)
    pl = _Plot(frame)
    margin = mask_margin if mask_margin is not None else (
        board.mask_margin if board.mask_margin is not None and board.mask_margin >= 0 else DEFAULT_MASK_MARGIN)
    if layer in ("F.Cu", "B.Cu"):
        side = "F" if layer == "F.Cu" else "B"
        for t in board.tracks:
            if t.layer == side:
                code = pl.ap("C", t.w)
                for a, b in track_pieces(t):
                    pl.stroke(code, [a, b])
        for fp in board.footprints:
            for p in fp.pads:
                if side in p.layers and pad_has_copper(p):
                    _flash_pad(pl, fp, p)
        for v in board.vias:
            pl.flash(pl.ap("C", v.dia), v.x, v.y)
    elif layer in ("F.Mask", "B.Mask"):
        side = "F" if layer == "F.Mask" else "B"
        for fp in board.footprints:
            for p in fp.pads:
                if side in p.mask:
                    _flash_pad(pl, fp, p, margin)
        if not tent_vias:
            for v in board.vias:
                pl.flash(pl.ap("C", v.dia + 2 * margin), v.x, v.y)
    elif layer in ("F.SilkS", "B.SilkS"):
        side = "F" if layer == "F.SilkS" else "B"
        for fp in board.footprints:
            _fp_silk(pl, fp, side)
    elif layer == "Edge.Cuts":
        for e in board.edges:
            code = pl.ap("C", e.w if e.w > 0 else 0.15)
            segs = edge_segments(e)
            # соединённые отрезки выводим одной ломаной
            chain: list[tuple[float, float]] = []
            for a, b in segs:
                if chain and math.hypot(chain[-1][0] - a[0], chain[-1][1] - a[1]) < 1e-9:
                    chain.append(b)
                else:
                    if chain:
                        pl.stroke(code, chain)
                    chain = [a, b]
            if chain:
                pl.stroke(code, chain)
    else:
        raise ValueError(f"неизвестный слой Gerber: {layer!r}")
    return pl.text(layer)


def excellon_drill(board: Board, frame: Optional[_Frame] = None) -> str:
    """Файл сверловки Excellon (метрический, десятичные координаты, как ``gendrill.cpp``)."""
    frame = frame or _Frame(board)
    round_holes: list[tuple[float, float, float]] = []
    slots: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
    for fp in board.footprints:
        for p in fp.pads:
            h = pad_hole_shape(fp, p)
            if h is None:
                continue
            if h.kind == "circle":
                round_holes.append((round(2 * h.r, 3), h.pts[0][0], h.pts[0][1]))
            else:
                slots.append((round(2 * h.r, 3), h.pts[0], h.pts[1]))
    for v in board.vias:
        d = board.via_drill(v)
        if d > 0:
            round_holes.append((round(d, 3), v.x, v.y))
    tools = sorted({d for d, *_ in round_holes} | {d for d, *_ in slots})
    num = {d: i + 1 for i, d in enumerate(tools)}

    def co(x: float, y: float) -> str:
        fx, fy = frame.xy(x, y)
        return "X%.3fY%.3f" % (fx, fy)

    out = ["M48", f";DRILL file {{kicadfp}} date {_dt.datetime.now().strftime('%d/%m/%Y-%H:%M:%S')}",
           ";FORMAT={-:-/ absolute / metric / decimal}", "FMAT,2", "METRIC,TZ"]
    for d in tools:
        out.append("T%dC%.3f" % (num[d], d))
    out += ["%", "G90", "G05", "M71"]
    for d in tools:
        pts = [(x, y) for dd, x, y in round_holes if dd == d]
        if pts:
            out.append("T%d" % num[d])
            out += [co(x, y) for x, y in sorted(pts, key=lambda p: (round(p[0], 3), round(p[1], 3)))]
    for d in tools:
        sl = [(a, b) for dd, a, b in slots if dd == d]
        if sl:
            out.append("T%d" % num[d])
            for a, b in sl:
                out.append(co(*a) + "G85" + co(*b))
                out.append("G05")
    out += ["T0", "M30"]
    return "\n".join(out) + "\n"


def export_gerbers(board: Board, out_dir: str | os.PathLike, basename: str, *, mask_margin: Optional[float] = None,
                   tent_vias: bool = True) -> list[str]:
    """Записать Gerber-слои и сверловку; вернуть список путей.

    Файлы: ``<base>-F_Cu.gbr``, ``-B_Cu.gbr``, ``-F_Mask.gbr``, ``-B_Mask.gbr``, ``-F_SilkS.gbr``,
    ``-Edge_Cuts.gbr`` и ``<base>.drl``. ``mask_margin`` — зазор маски вокруг площадок, мм
    (по умолчанию из платы, иначе 0,15); ``tent_vias`` — переходы закрыты маской."""
    os.makedirs(out_dir, exist_ok=True)
    frame = _Frame(board)
    written: list[str] = []
    for layer in ("F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.SilkS", "Edge.Cuts"):
        path = os.path.join(out_dir, f"{basename}-{layer.replace('.', '_')}.gbr")
        with open(path, "w", encoding="ascii", newline="\n") as f:
            f.write(gerber_layer(board, layer, mask_margin=mask_margin, tent_vias=tent_vias, frame=frame))
        written.append(path)
    path = os.path.join(out_dir, f"{basename}.drl")
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(excellon_drill(board, frame))
    written.append(path)
    return written
