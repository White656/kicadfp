"""DRC платы."""

from __future__ import annotations

from kicadfp import board as kb
from kicadfp.board import model as m

from ._board_helpers import V7, clearance_errors, load_brd, make_smd_board


def test_initial_346_8_only_unrouted():
    errs = kb.drc(load_brd())
    assert len(errs) == 12 and {e.kind for e in errs} == {"unrouted"}
    assert all(e.msg.startswith("Не разведено") for e in errs)
    assert kb.drc(load_brd(), include_unrouted=False) == []


def test_track_vs_track_clearance():
    b = make_smd_board([("A", 5, 5, 1), ("B", 15, 5, 1)])
    b.tracks.append(kb.Track(5, 5, 15, 5, 0.25, "F", 1))
    b.tracks.append(kb.Track(5, 5.3, 15, 5.3, 0.25, "F", 2))     # зазор 0.05 < 0.2
    errs = clearance_errors(b)
    assert any(e.msg.startswith("Дорожка–дорожка") for e in errs)
    b.tracks[1].layer = "B"
    assert not any(e.msg.startswith("Дорожка–дорожка") for e in clearance_errors(b))


def test_track_over_mounting_hole_blocks_both_layers():
    """Ревью: сквозь неметаллизированное отверстие нельзя вести медь ни по F, ни по B."""
    for layer in ("F", "B"):
        b = load_brd()
        x1 = b.footprint("X1")
        hole = next(p for p in x1.pads if p.kind == "hole")
        cx, cy = m.pad_center(x1, hole)
        b.tracks.append(kb.Track(cx - 5, cy, cx + 5, cy, 0.25, layer, 1))
        errs = [e for e in kb.drc(b) if e.kind == "hole"]
        assert errs, f"отверстие на слое {layer} не замечено"
        assert "отверстие" in errs[0].msg
    b = load_brd()
    x1 = b.footprint("X1")
    hole = next(p for p in x1.pads if p.kind == "hole")
    cx, cy = m.pad_center(x1, hole)
    b.tracks.append(kb.Track(cx - 5, cy + 3, cx + 5, cy + 3, 0.25, "F", 1))   # далеко - без замечаний
    assert not [e for e in kb.drc(b) if e.kind == "hole"]


def test_via_over_hole_and_via_via():
    b = load_brd()
    x1 = b.footprint("X1")
    hole = next(p for p in x1.pads if p.kind == "hole")
    cx, cy = m.pad_center(x1, hole)
    b.vias.append(kb.Via(cx, cy, 0.9, 0.5, 1))
    assert any(e.msg.startswith("Переход–отверстие") for e in kb.drc(b))
    b2 = make_smd_board([("A", 5, 5, 1)])
    b2.vias.append(kb.Via(20, 20, 0.8, 0.4, 1))
    b2.vias.append(kb.Via(20.9, 20, 0.8, 0.4, 2))
    assert any(e.msg.startswith("Переход–переход") for e in kb.drc(b2))


def test_pad_pad_clearance():
    """Ревью: площадки разных цепей, наложенные друг на друга, - ошибка."""
    b = load_brd()
    dd1, r1 = b.footprint("DD1"), b.footprint("R1")
    target = m.pad_center(dd1, dd1.pads[3])                  # DD1:4, цепь /3
    pc = m.pad_center(r1, r1.pads[0])                        # R1:1, цепь GND
    r1.x += target[0] - pc[0]
    r1.y += target[1] - pc[1]
    errs = [e for e in kb.drc(b) if e.msg.startswith("Площадка–площадка")]
    assert errs and "R1:1" in errs[0].msg and "DD1:4" in errs[0].msg
    # одинаковые цепи наложение не нарушает
    b2 = make_smd_board([("A", 5, 5, 1), ("B", 5.2, 5, 1)])
    assert not [e for e in kb.drc(b2) if e.msg.startswith("Площадка–площадка")]
    b3 = make_smd_board([("A", 5, 5, 1), ("B", 5.2, 5, 2)])
    assert [e for e in kb.drc(b3) if e.msg.startswith("Площадка–площадка")]


def test_outline_check():
    b = load_brd()
    b.footprint("R1").x = 200
    errs = [e for e in kb.drc(b) if e.kind == "outline"]
    assert any("R1" in e.msg for e in errs)
    b2 = make_smd_board([("A", 5, 5, 1)])
    b2.tracks.append(kb.Track(5, 5, 100, 5, 0.25, "F", 1))
    assert any(e.msg == "Дорожка за контуром платы" for e in kb.drc(b2))


def test_arc_outline_bbox_in_drc():
    """Ревью: дуга контура v6+ в габарите платы стоит на правильной стороне."""
    b = kb.loads(raw_v7_with_arc_outline())
    bb = m.edge_bbox(b)
    assert bb[1] < 0 <= bb[3] <= 1e-6 + 0.0
    fp_inside = [e for e in kb.drc(b) if e.kind == "outline"]
    assert fp_inside                                            # корпусы далеко от дуги


def raw_v7_with_arc_outline() -> str:
    return ('(kicad_pcb (version 20221018) (generator pcbnew)\n'
            '  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
            '  (net 0 "")\n'
            '  (footprint "X:P" (layer "F.Cu") (at 5 -5)\n'
            '    (property "Reference" "P1" (at 0 0) (layer "F.SilkS"))\n'
            '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")))\n'
            '  (footprint "X:P" (layer "F.Cu") (at 5 5)\n'
            '    (property "Reference" "P2" (at 0 0) (layer "F.SilkS"))\n'
            '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask")))\n'
            '  (gr_arc (start 10 0) (mid 7.07 -7.07) (end 0 -10) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n'
            '  (gr_line (start 0 -10) (end 0 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n'
            '  (gr_line (start 0 0) (end 10 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))\n)\n')


def test_v7_fixture_drc_runs():
    b = kb.load(V7)
    errs = kb.drc(b)
    assert {e.kind for e in errs} <= {"unrouted", "outline", "clearance", "hole"}
