"""Размещение корпусов: вынос за контур и автоматическая расстановка."""

from __future__ import annotations

import itertools

import pytest

from kicadfp import board as kb
from kicadfp.board import model as m

from ._board_helpers import V4, load_brd, make_smd_board


def _boxes(b, fps=None):
    return {fp.ref: m.fp_bbox(fp) for fp in (fps or b.footprints)}


def _overlap(a, c, gap=0.0):
    return a[0] < c[2] + gap and a[2] + gap > c[0] and a[1] < c[3] + gap and a[3] + gap > c[1]


def _snapshot(fp):
    return (fp.x, fp.y, fp.rot)


def test_move_all_outside_346_8():
    b = load_brd()
    x1_before = _snapshot(b.footprint("X1"))
    moved = kb.move_all_outside(b)
    assert {fp.ref for fp in moved} == {"DD1", "R1"}
    assert _snapshot(b.footprint("X1")) == x1_before
    eb = m.edge_bbox(b)
    boxes = _boxes(b, moved)
    for ref, bb in boxes.items():
        assert bb[0] >= eb[2], f"{ref} не справа от контура"
    for (r1, b1), (r2, b2) in itertools.combinations(boxes.items(), 2):
        assert not _overlap(b1, b2), (r1, r2)
    # после записи положения сохраняются
    b2 = kb.loads(kb.dumps(b))
    assert abs(b2.footprint("DD1").x - b.footprint("DD1").x) < 0.002


def test_move_all_outside_many_footprints_rows_no_overlap():
    b = make_smd_board([(f"R{i}", 5, 5, 1) for i in range(40)])
    moved = kb.move_all_outside(b, spacing=1.0, margin=3.0, row_width=30)
    assert len(moved) == 40
    boxes = list(_boxes(b).values())
    for a, c in itertools.combinations(boxes, 2):
        assert not _overlap(a, c)
    assert len({round(bb[1], 3) for bb in boxes}) > 1             # несколько рядов
    eb = m.edge_bbox(b)
    assert all(bb[0] >= eb[2] + 3.0 - 1e-6 for bb in boxes)


def test_autoplace_346_8_inside_outline_no_overlap():
    b = load_brd()
    x1_before = _snapshot(b.footprint("X1"))
    x1_box = m.fp_bbox(b.footprint("X1"))
    b.footprint("DD1").x, b.footprint("DD1").y = 10, 10      # заведомо вне контура
    b.footprint("R1").x, b.footprint("R1").y = 300, 10
    failed = kb.autoplace(b)
    assert failed == []
    assert _snapshot(b.footprint("X1")) == x1_before and m.fp_bbox(b.footprint("X1")) == x1_box
    eb = m.edge_bbox(b)
    boxes = _boxes(b)
    for ref, bb in boxes.items():
        assert bb[0] >= eb[0] and bb[1] >= eb[1] and bb[2] <= eb[2] and bb[3] <= eb[3], ref
    for (r1, b1), (r2, b2) in itertools.combinations(boxes.items(), 2):
        assert not _overlap(b1, b2, gap=1.0 - 1e-6), (r1, r2)
    for ref in ("DD1", "R1"):
        fp = b.footprint(ref)
        assert abs(fp.x - 1.25 * round(fp.x / 1.25)) < 0.002 and abs(fp.y - 1.25 * round(fp.y / 1.25)) < 0.002
    assert [e for e in kb.drc(b) if e.kind == "outline"] == []
    # запись/чтение: расстановка сохраняется, DRC без наложений
    b2 = kb.loads(kb.dumps(b))
    assert [e for e in kb.drc(b2) if e.kind in ("outline", "clearance")] == []


def test_autoplace_minimizes_ratsnest_vs_outside():
    b = load_brd()
    kb.move_all_outside(b)
    outside_len = sum(e.length for e in kb.ratsnest(b)[0])
    kb.autoplace(b)
    inside_len = sum(e.length for e in kb.ratsnest(b)[0])
    assert inside_len < outside_len


def test_autoplace_connected_parts_close():
    b = make_smd_board([("A", 10, 10, 1), ("B", 12, 12, 1), ("C", 14, 14, 2), ("D", 16, 16, 2)])
    b.footprints[0].locked = True
    kb.autoplace(b)
    a, c = b.footprints[0], b.footprints[1]
    d_ab = ((a.x - c.x) ** 2 + (a.y - c.y) ** 2) ** 0.5
    assert d_ab < 4.0                                              # B встал рядом с A (одна цепь)


def test_autoplace_reports_misfits_and_moves_them_out():
    b = make_smd_board([(f"P{i}", 1, 1, 1) for i in range(30)], with_outline=False)
    kb.add_outline_rect(b, 0, 0, 12, 8)
    failed = kb.autoplace(b)
    assert 0 < len(failed) < 30
    placed = [fp for fp in b.footprints if fp not in failed]
    eb = m.edge_bbox(b)
    for fp in placed:
        bb = m.fp_bbox(fp)
        assert bb[0] >= eb[0] and bb[2] <= eb[2] and bb[1] >= eb[1] and bb[3] <= eb[3]
    for fp in failed:
        assert m.fp_bbox(fp)[0] >= eb[2]                          # вынесены за контур
    boxes = [m.fp_bbox(fp) for fp in b.footprints]
    for x, y in itertools.combinations(boxes, 2):
        assert not _overlap(x, y)


def test_autoplace_respects_locked_and_non_rect_outline():
    b = make_smd_board([("L", 10, 10, 1), ("A", 1, 1, 1), ("B", 2, 2, 1)], with_outline=False)
    b.footprints[0].locked = True
    # Г-образный контур: вырез в правом верхнем углу
    pts = [(0, 0), (30, 0), (30, 10), (15, 10), (15, 25), (0, 25)]
    for p, q in zip(pts, pts[1:] + pts[:1]):
        kb.add_edge_line(b, *p, *q)
    assert m.outline_polygon(b) is not None
    kb.autoplace(b)
    poly = m.outline_polygon(b)
    for fp in b.footprints[1:]:
        bb = m.fp_bbox(fp)
        assert not _overlap(bb, m.fp_bbox(b.footprints[0]), gap=1.0 - 1e-6)
        for c in ((bb[0], bb[1]), (bb[2], bb[1]), (bb[2], bb[3]), (bb[0], bb[3])):
            assert m.point_in_poly(c, poly)
    assert (b.footprints[0].x, b.footprints[0].y) == (10, 10)


def test_autoplace_without_outline_raises():
    b = make_smd_board([("A", 1, 1, 1)], with_outline=False)
    with pytest.raises(ValueError):
        kb.autoplace(b)


def test_autoplace_kicad_board(tmp_path):
    b = kb.load(V4)
    kb.autoplace(b)
    out = tmp_path / "p.kicad_pcb"
    kb.save(b, out)
    b2 = kb.load(out)
    assert [e for e in kb.drc(b2) if e.kind == "outline"] == []
    assert b2.footprints[1].locked and (b2.footprints[1].x, b2.footprints[1].y) == (132.5, 115.0)
