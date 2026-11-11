"""Экспорт Gerber RS-274X и сверловки Excellon."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from kicadfp import board as kb
from kicadfp.board import model as m
from kicadfp.board.gerber import excellon_drill, gerber_layer

from ._board_helpers import V4, V7, check_drill, check_gerber, load_brd, make_smd_board

LAYER_FILES = ["F_Cu.gbr", "B_Cu.gbr", "F_Mask.gbr", "B_Mask.gbr", "F_SilkS.gbr", "Edge_Cuts.gbr"]


@pytest.fixture(scope="module")
def routed_board():
    b = load_brd()
    kb.autoroute(b)
    return b


def test_export_files_and_names(routed_board, tmp_path):
    paths = kb.export_gerbers(routed_board, tmp_path / "out", "plata")
    names = [Path(p).name for p in paths]
    assert names == ["plata-" + n for n in LAYER_FILES] + ["plata.drl"]
    assert all(Path(p).stat().st_size > 50 for p in paths)


def test_gerber_syntax_all_layers(routed_board, tmp_path):
    paths = kb.export_gerbers(routed_board, tmp_path, "b")
    stats = {}
    for p in paths:
        if p.endswith(".gbr"):
            stats[Path(p).name] = check_gerber(Path(p).read_text())
    for name, st in stats.items():
        assert st["used"] <= set(st["defined"]), name
        assert st["defined"], name
    fcu, bcu = stats["b-F_Cu.gbr"], stats["b-B_Cu.gbr"]
    # X1: 8 площадок, DD1: 14, R1: 2 -> 24 площадки с медью на каждой стороне
    assert fcu["d03"] >= 24 and bcu["d03"] >= 24
    assert fcu["d02"] > 0 and bcu["d02"] >= 0
    assert stats["b-Edge_Cuts.gbr"]["d01"] >= 4
    assert stats["b-F_SilkS.gbr"]["d01"] > 10


def test_copper_counts_match_model(routed_board, tmp_path):
    paths = kb.export_gerbers(routed_board, tmp_path, "c")
    text = Path(paths[0]).read_text()
    st = check_gerber(text)
    n_pads = sum(1 for fp in routed_board.footprints for p in fp.pads if "F" in p.layers and m.pad_has_copper(p))
    n_vias = len(routed_board.vias)
    assert st["d03"] == n_pads + n_vias
    n_tracks_f = sum(1 for t in routed_board.tracks if t.layer == "F")
    assert st["d02"] == n_tracks_f


def test_aperture_values_in_copper(routed_board):
    text = gerber_layer(routed_board, "F.Cu")
    defs = re.findall(r"%ADD\d+([CRO]),([0-9.X]+)\*%", text)
    kinds = {k: [d for kk, d in defs if kk == k] for k in "CRO"}
    assert "0.500380" in [d for d in kinds["C"]] or "0.500380" in "".join(kinds["C"])      # ширина дорожки 197 IU
    assert any(d.startswith("1.30") for d in kinds["R"])                                    # квадратная площадка 512 IU
    assert any(d.startswith("1.30") for d in kinds["C"])


def test_mask_openings_inflated(routed_board):
    text = gerber_layer(routed_board, "F.Mask", mask_margin=0.15)
    st = check_gerber(text)
    defs = re.findall(r"%ADD\d+([CRO]),([0-9.X]+)\*%", text)
    sizes = {float(d.split("X")[0]) for k, d in defs if k in "CR"}
    pad = routed_board.footprint("DD1").pads[1].sx
    assert any(abs(s - (pad + 0.3)) < 1e-4 for s in sizes), sizes
    # окон столько же, сколько площадок с окном маски; переходы закрыты
    n = sum(1 for fp in routed_board.footprints for p in fp.pads if "F" in p.mask)
    assert st["d03"] == n and n >= 24
    text2 = gerber_layer(routed_board, "F.Mask", tent_vias=False)
    assert check_gerber(text2)["d03"] == n + len(routed_board.vias)
    # размер зазора по умолчанию берётся из платы (Pad2MaskClearance 150 IU = 0,381 мм)
    d = gerber_layer(routed_board, "B.Mask")
    big = {float(x.split("X")[0]) for k, x in re.findall(r"%ADD\d+([CRO]),([0-9.X]+)\*%", d)}
    assert any(abs(s - (pad + 2 * routed_board.mask_margin)) < 1e-4 for s in big)


def test_rotated_pads_flash_and_regions():
    b = make_smd_board([("A", 10, 10, 1)])
    p = b.footprints[0].pads[0]
    p.sx, p.sy = 2.0, 1.0
    for rot, expect in ((0, "R,2.000000X1.000000"), (90, "R,1.000000X2.000000"), (180, "R,2.000000X1.000000")):
        p.rot = rot
        t = gerber_layer(b, "F.Cu")
        check_gerber(t)
        assert expect in t and "G36*" not in t
    p.rot = 30
    t = gerber_layer(b, "F.Cu")
    st = check_gerber(t)
    assert "G36*" in t and "G37*" in t and st["d03"] == 0
    # овал под углом - штрих круглой апертурой
    p.shape, p.rot = "oval", 30
    t = gerber_layer(b, "F.Cu")
    st = check_gerber(t)
    assert st["d01"] == 1 and "C,1.000000" in t
    p.rot = 90
    assert "O,1.000000X2.000000" in gerber_layer(b, "F.Cu")


def test_polygon_region_corners_are_rotated():
    b = make_smd_board([("A", 10, 10, 1)])
    p = b.footprints[0].pads[0]
    p.sx, p.sy, p.rot = 2.0, 1.0, 45
    t = gerber_layer(b, "F.Cu")
    pts = [(int(a) / 1e6, int(c) / 1e6) for a, c in re.findall(r"X(-?\d+)Y(-?\d+)D0[12]\*", t)]
    xs = sorted(set(round(x, 3) for x, _ in pts))
    # повёрнутый на 45 градусов прямоугольник 2x1: габарит по диагонали ~ 2.121
    assert max(x for x, _ in pts) - min(x for x, _ in pts) == pytest.approx(2.1213, abs=1e-3)
    assert len(xs) >= 3


def test_silk_and_edge_arcs_and_circles():
    b = kb.load(V4)
    t = gerber_layer(b, "F.SilkS")
    st = check_gerber(t)
    assert st["d01"] > 20                       # линии корпусов + окружность и дуга ломаными
    e = gerber_layer(b, "Edge.Cuts")
    assert check_gerber(e)["d01"] == 4
    b5 = kb.loads('(kicad_pcb (version 4) (layers (0 F.Cu signal) (44 Edge.Cuts user)) (net 0 "")\n'
                  "(gr_arc (start 0 0) (end 10 0) (angle 90) (layer Edge.Cuts) (width 0.15))\n"
                  "(gr_circle (center 20 20) (end 25 20) (layer Edge.Cuts) (width 0.15)))\n")
    ge = gerber_layer(b5, "Edge.Cuts")
    check_gerber(ge)
    pts = [(int(a) / 1e6, int(c) / 1e6) for a, c in re.findall(r"X(-?\d+)Y(-?\d+)D0[12]\*", ge)]
    assert len(pts) > 40


def test_vias_in_copper_and_unknown_layer():
    b = make_smd_board([("A", 10, 10, 1)])
    b.vias.append(m.Via(20, 20, 0.9, 0.5, 1))
    for layer in ("F.Cu", "B.Cu"):
        t = gerber_layer(b, layer)
        assert "C,0.900000" in t
    with pytest.raises(ValueError):
        gerber_layer(b, "In1.Cu")


def test_drill_file(routed_board):
    text = excellon_drill(routed_board)
    st = check_drill(text)
    assert st["tools"] == {1: 0.5, 2: 0.8, 3: 3.0} or set(st["tools"].values()) >= {0.8, 3.0}
    n = sum(len(v) for v in st["holes"].values())
    expected = sum(1 for fp in routed_board.footprints for p in fp.pads if p.drill > 0) + len(routed_board.vias)
    assert n == expected == 24 + 2 + len(routed_board.vias)
    by_dia = {st["tools"][k]: len(v) for k, v in st["holes"].items()}
    assert by_dia[0.8] == 24 and by_dia[3.0] == 2
    assert "G90" in text and "G05" in text and "METRIC,TZ" in text and text.endswith("T0\nM30\n")
    # координаты положительные и совпадают с кадром Gerber (общее начало)
    assert all(x > 0 and y > 0 for v in st["holes"].values() for x, y in v)


def test_drill_slots_g85():
    b = kb.load(V4)
    fp = b.footprints[1]
    oval = fp.pads[1]
    oval.drill, oval.drill_y = 0.8, 2.0
    st = check_drill(excellon_drill(b))
    assert len(st["slots"]) == 1
    tool, a, c = st["slots"][0]
    assert st["tools"][tool] == 0.8
    assert abs(((a[0] - c[0]) ** 2 + (a[1] - c[1]) ** 2) ** 0.5 - 1.2) < 1e-3   # (2.0 - 0.8) между центрами
    # круглых отверстий на один меньше
    n_round = sum(len(v) for v in st["holes"].values())
    total = sum(1 for f in b.footprints for p in f.pads if p.drill > 0)
    assert n_round == total - 1


def test_export_works_for_all_fixtures(tmp_path):
    for path in (V4, V7):
        b = kb.load(path)
        for p in kb.export_gerbers(b, tmp_path / path.stem, "t"):
            txt = Path(p).read_text()
            if p.endswith(".gbr"):
                check_gerber(txt)
            else:
                check_drill(txt)
