"""Связность, линии связей, дуги и геометрия модели платы."""

from __future__ import annotations

import math

import pytest

from kicadfp import board as kb
from kicadfp.board import model as m

from ._board_helpers import V4, V7, load_brd, make_smd_board, unrouted

KICAD5_ARC = ("(kicad_pcb (version 4) (host pcbnew 4.0.7)\n"
              '  (layers (0 F.Cu signal) (31 B.Cu signal) (44 Edge.Cuts user))\n'
              '  (net 0 "") (net 1 A)\n'
              "  (gr_arc (start 0 0) (end 10 0) (angle 90) (layer Edge.Cuts) (width 0.15))\n)\n")
KICAD7_ARC = ('(kicad_pcb (version 20221018) (generator pcbnew)\n'
              '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
              '  (net 0 "") (net 1 "A")\n'
              '  (gr_arc (start 10 0) (mid 7.07 -7.07) (end 0 -10) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n)\n')
KICAD7_ARC_TRACK = ('(kicad_pcb (version 20221018) (generator pcbnew)\n'
                    '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
                    '  (net 0 "") (net 1 "A")\n'
                    '  (footprint "X:P" (layer "F.Cu") (at 9 10)\n'
                    '    (property "Reference" "P1" (at 0 0) (layer "F.SilkS"))\n'
                    '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "A")))\n'
                    '  (footprint "X:P" (layer "F.Cu") (at 11 10)\n'
                    '    (property "Reference" "P2" (at 0 0) (layer "F.SilkS"))\n'
                    '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "A")))\n'
                    '  %s)\n')


def test_ratsnest_346_8():
    b = load_brd()
    edges, n = kb.ratsnest(b)
    assert n == 12 and len(edges) == 12
    nets = {e.net for e in edges}
    assert b.net_name(4) == "GND" and 4 in nets
    assert all(e.length > 0 for e in edges)


def test_ratsnest_v4_v7():
    assert unrouted(kb.load(V4)) == 2
    assert unrouted(kb.load(V7)) == 2


def test_ratsnest_mst_and_route_closure():
    b = make_smd_board([("A", 5, 5, 1), ("B", 15, 5, 1), ("C", 25, 5, 1)])
    edges, n = kb.ratsnest(b)
    assert n == 2
    assert sorted(round(e.length, 3) for e in edges) == [10.0, 10.0]   # остов: A-B и B-C, но не A-C
    b.tracks.append(kb.Track(5, 5, 15, 5, 0.25, "F", 1))
    assert unrouted(b) == 1
    b.tracks.append(kb.Track(15, 5, 25, 5, 0.25, "F", 1))
    assert unrouted(b) == 0
    b.tracks[1].layer = "B"          # другой слой - не соединяет
    assert unrouted(b) == 1


def test_via_connects_layers():
    b = make_smd_board([("A", 5, 5, 1), ("B", 15, 5, 1)])
    b.tracks.append(kb.Track(5, 5, 10, 5, 0.25, "F", 1))
    b.tracks.append(kb.Track(10, 5, 15, 5, 0.25, "B", 1))
    assert unrouted(b) == 1          # на B нет площадки: B-дорожка не касается SMD на F
    b.vias.append(kb.Via(10, 5, 0.8, 0.4, 1))
    # переход соединяет F- и B-дорожки, но SMD-площадка B на F: конец B-дорожки у площадки B не касается
    assert unrouted(b) == 1
    b.tracks[1] = kb.Track(10, 5, 15, 5, 0.25, "F", 1)
    assert unrouted(b) == 0


def test_arc_sign_convention_v5():
    b = kb.loads(KICAD5_ARC)
    e = b.edges[0]
    assert e.type == "arc" and e.angle == 90
    end = m.arc_end(e)
    assert end == pytest.approx((0, 10), abs=1e-9)         # по часовой на экране: вправо -> вниз
    bb = m.edge_bbox(b)
    assert bb == pytest.approx((0, 0, 10, 10), abs=1e-9)


def test_arc_sign_convention_v7_mid():
    b = kb.loads(KICAD7_ARC)
    e = b.edges[0]
    assert e.type == "arc" and e.angle == pytest.approx(-90, abs=0.05)
    assert m.arc_end(e) == pytest.approx((0, -10), abs=0.05)
    bb = m.edge_bbox(b)
    assert bb == pytest.approx((0, -10, 10, 0), abs=0.05)   # дуга лежит выше оси X


def test_arc_bbox_includes_extremes():
    e = m.EdgeItem(type="arc", x1=0, y1=0, x2=10, y2=0, angle=180)   # через низ (Y вниз) до (-10, 0)
    pts = m.arc_bbox_points(e)
    assert max(p[1] for p in pts) == pytest.approx(10)              # крайняя точка не совпадает с концами
    assert min(p[0] for p in pts) == pytest.approx(-10)


def test_arc_polyline_follows_sign():
    pl = m.arc_polyline(0, 0, 10, 0, 90)
    assert pl[0] == (10, 0) and pl[-1] == pytest.approx((0, 10), abs=1e-9)
    assert all(abs(math.hypot(*p) - 10) < 0.01 for p in pl)
    mid = pl[len(pl) // 2]
    assert mid[0] > 0 and mid[1] > 0                                # первая четверть экрана (X вправо, Y вниз)


def test_arc_track_is_copper():
    arc = "(arc (start 9 10) (mid 10 9) (end 11 10) (width 0.25) (layer \"F.Cu\") (net 1))"
    text = KICAD7_ARC_TRACK % arc
    b = kb.loads(text)
    assert len(b.tracks) == 1 and isinstance(b.tracks[0], m.ArcTrack)
    assert unrouted(b) == 0
    b0 = kb.loads(KICAD7_ARC_TRACK % "")
    assert unrouted(b0) == 1
    # узел дуги остаётся нетронутым при записи; правка ширины меняет только ширину
    assert kb.dumps(b) == text
    b.tracks[0].w = 0.4
    out = kb.dumps(b)
    assert "(arc" in out and "(mid 10 9)" in out and "(width 0.4)" in out


def test_pad_shapes_and_holes():
    b = load_brd()
    x1 = b.footprint("X1")
    holes = [p for p in x1.pads if p.kind == "hole"]
    assert len(holes) == 2
    h = m.pad_hole_shape(x1, holes[0])
    assert h.kind == "circle" and h.r == pytest.approx(1.5, abs=0.001)
    assert not m.pad_has_copper(holes[0])                     # поясок отсутствует (размер = сверло)
    dd1 = b.footprint("DD1")
    shs = m.pad_shapes(dd1, dd1.pads[0])
    assert shs[0].kind == "circle" or shs[0].kind == "poly"
    oval = m.BoardPad(shape="oval", sx=2.0, sy=1.0, rot=90, drill=0.5, drill_y=1.5)
    fp = m.BoardFootprint(x=10, y=10)
    cap = m.pad_shapes(fp, oval)[0]
    assert cap.kind == "capsule" and cap.r == 0.5
    # овал 2x1 повёрнут на 90: длинная ось вертикальна
    assert abs(cap.pts[0][0] - cap.pts[1][0]) < 1e-9 and abs(cap.pts[0][1] - cap.pts[1][1]) == pytest.approx(1.0)
    hole = m.pad_hole_shape(fp, oval)
    assert hole.kind == "capsule" and hole.r == pytest.approx(0.25)


def test_shape_distances():
    a = m.circle_shape((0, 0), 1)
    b = m.circle_shape((5, 0), 1)
    assert m.shape_dist(a, b) == pytest.approx(3)
    sq = m.poly_shape([(10, -1), (12, -1), (12, 1), (10, 1)])
    assert m.shape_dist(a, sq) == pytest.approx(9)
    assert m.shape_dist(m.capsule_shape((11, -5), (11, 5), 0.1), sq) == pytest.approx(-0.1)  # пересечение
    inner = m.poly_shape([(10.5, -0.5), (11.5, -0.5), (11.5, 0.5), (10.5, 0.5)])
    assert m.shape_dist(inner, sq) == 0
    assert m.shape_dist(m.inflate(a, 2), b) == pytest.approx(1)


def test_rot_pt_matches_kicad():
    x, y = m.rot_pt(1, 0, 90)
    assert (round(x, 9), round(y, 9)) == (0, -1)               # против часовой на экране (Y вниз)
    fp = m.BoardFootprint(x=10, y=10, rot=90)
    assert m.fp_to_world(fp, 2, 0) == pytest.approx((10, 8))
