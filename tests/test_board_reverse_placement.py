"""Метод обратного размещения (раздел 3.4): оценки c_i и d_j, одновременная расстановка."""

from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest

from kicadfp import board as kb
from kicadfp import cli
from kicadfp.board import conn_placement as cp
from kicadfp.board import model as m
from kicadfp.board import reverse_placement as rp

from ._board_helpers import BRD

EXAMPLES = Path(__file__).parent.parent / "examples" / "boards"
V5 = EXAMPLES / "вариант5.brd"

# Пример учебника (раздел 3.4)
C = [[0, 1, 1, 3, 5], [1, 0, 0, 1, 0], [1, 0, 0, 1, 0], [3, 1, 1, 0, 2], [5, 0, 0, 2, 0]]
D = [[0, 1, 1, 2, 2], [1, 0, 2, 1, 1], [1, 2, 0, 1, 3], [2, 1, 1, 0, 2], [2, 1, 3, 2, 0]]


def _length(pos):
    n = len(C)
    return sum(C[i][j] * D[pos[i]][pos[j]] for i in range(n) for j in range(i + 1, n))


# ---------------------------------------------------------------------------
# reverse_assign — чистое правило учебника
# ---------------------------------------------------------------------------

def test_textbook_example():
    c = [sum(r) for r in C]
    d = [sum(r) for r in D]
    assert c == [10, 2, 2, 7, 7] and d == [6, 5, 7, 6, 8]
    pos = rp.reverse_assign(c, d)
    # e1→p2, e2→p5, e3→p3, e4→p1, e5→p4
    assert pos == [1, 4, 2, 0, 3]
    assert _length(list(range(5))) == 24
    assert _length(pos) == 18


def test_extra_positions_keep_most_central():
    # 3 элемента, 5 позиций: остаются 3 позиции с наименьшим d (1, 3, 4), затем правило
    c = [5.0, 1.0, 3.0]
    d = [10.0, 2.0, 9.0, 4.0, 3.0]
    pos = rp.reverse_assign(c, d)
    assert sorted(pos) == [1, 3, 4]
    assert pos == [1, 3, 4]          # наименее связанный → наибольшее d среди оставленных
    # ничья по d: при равных оценках — меньший номер позиции
    assert rp.reverse_assign([1.0, 2.0], [7.0, 1.0, 1.0, 1.0]) == [1, 2]


def test_assign_ties_and_errors():
    assert rp.reverse_assign([1, 1, 1], [3, 3, 3]) == [0, 1, 2]
    assert rp.reverse_assign([], [1.0]) == []
    with pytest.raises(ValueError):
        rp.reverse_assign([1, 2, 3], [1, 2])


# ---------------------------------------------------------------------------
# reverse_place на синтетической плате
# ---------------------------------------------------------------------------

def make_board(n=8, seed=3, size=(42, 22)) -> kb.Board:
    """n корпусов в «плохом» порядке, цепочка связей 1-2-…-n + доп. связи к U3; первый
    корпус заблокирован."""
    import random
    rnd = random.Random(seed)
    b = kb.Board(format="kicad_pcb", version=20221018)
    b.classes = [kb.NetClass("Default", "", 0.2, 0.25, 0.8, 0.4, [])]
    order = list(range(n))
    rnd.shuffle(order)
    nets = [(k, k + 1) for k in range(n - 1)] + [(0, n - 1), (2, 5), (2, 6), (2, 4)]
    pads: dict[int, list[int]] = {k: [] for k in range(n)}
    for code, (a, c) in enumerate(nets, start=1):
        b.nets.append(kb.Net(code, f"N{code}"))
        pads[a].append(code)
        pads[c].append(code)
    for k in range(n):
        slot = order[k]
        fp = kb.BoardFootprint(lib="T:P", ref=f"U{k + 1}", x=5 + 10 * (slot % 4),
                               y=5 + 10 * (slot // 4), locked=k == 0)
        for p, net in enumerate(pads[k]):
            fp.pads.append(kb.BoardPad(num=str(p + 1), shape="rect", kind="smd",
                                       lx=-1.5 + 0.9 * p, sx=0.8, sy=0.8, net=net,
                                       net_name=f"N{net}", layers=["F"], mask=["F"]))
        fp.pads.append(kb.BoardPad(num="x", shape="rect", kind="smd", lx=2, ly=2, sx=0.8, sy=0.8,
                                   layers=["F"], mask=["F"]))
        b.footprints.append(fp)
    kb.add_outline_rect(b, 0, 0, size[0], size[1])
    return b


def _no_overlap(b, gap):
    for f1, f2 in itertools.combinations(b.footprints, 2):
        a, c = m.fp_bbox(f1), m.fp_bbox(f2)
        assert not (a[0] < c[2] + gap - 1e-6 and a[2] + gap - 1e-6 > c[0]
                    and a[1] < c[3] + gap - 1e-6 and a[3] + gap - 1e-6 > c[1]), (f1.ref, f2.ref)


def _inside(b, margin, refs=None):
    eb = m.edge_bbox(b)
    for fp in b.footprints:
        if refs is not None and fp.ref not in refs:
            continue
        bb = m.fp_bbox(fp)
        assert eb[0] + margin - 1e-6 <= bb[0] and bb[2] <= eb[2] - margin + 1e-6, fp.ref
        assert eb[1] + margin - 1e-6 <= bb[1] and bb[3] <= eb[3] - margin + 1e-6, fp.ref


def _pos(b):
    return [(f.ref, f.x, f.y, f.rot) for f in b.footprints]


def test_place_valid_layout():
    b = make_board(size=(60, 40))
    u1 = (b.footprints[0].x, b.footprints[0].y)
    u4 = b.footprint("U4")
    u4_pos = (u4.x, u4.y)
    res = rp.reverse_place(b, spacing=1.5, edge_margin=2.0, grid=1.0, fixed_refs=["U4"])
    assert (b.footprints[0].x, b.footprints[0].y) == u1
    assert (u4.x, u4.y) == u4_pos
    assert set(res.fixed) == {"U1", "U4"}
    assert set(res.placed) == {f"U{k}" for k in (2, 3, 5, 6, 7, 8)}
    _no_overlap(b, 1.5)
    _inside(b, 2.0, refs=set(res.placed))
    assert res.method == "reverse" and res.slots_total >= len(res.placed)
    assert len(res.rows) == len(res.placed)
    # строки — от самого связанного к наименее связанному
    cs = [row.c for row in res.rows]
    assert cs == sorted(cs, reverse=True)
    # самый связанный — в позицию с наименьшим d
    ds = [row.d for row in res.rows]
    assert ds[0] == pytest.approx(min(ds))
    assert ds == sorted(ds)
    # центр габарита корпуса — в центре позиции
    for row in res.rows:
        cx, cy = cp._center(b.footprint(row.ref))
        assert cx == pytest.approx(row.x, abs=1e-5) and cy == pytest.approx(row.y, abs=1e-5)
    # c_i — по всей матрице R (3.4.1)
    mat = cp.connection_matrix(b)
    for row in res.rows:
        assert row.c == pytest.approx(mat.total(row.ref))
    assert res.connections_count > 0 and res.ratsnest_edges > 0
    assert res.F_after == pytest.approx(cp.weighted_length(b, mat))
    assert res.ratsnest_after == pytest.approx(cp.ratsnest_length(b))
    text = rp.protocol_markdown(res)
    for s in ("c_i", "d_j", "Позиция", "U3", "→"):
        assert s in text


def test_most_connected_at_min_d_slot():
    b = make_board(size=(60, 40))
    b.footprints[0].locked = False
    res = rp.reverse_place(b, spacing=1.0, edge_margin=1.0, grid=1.0)
    top = res.rows[0]
    mat = cp.connection_matrix(b)
    best = max(mat.refs, key=lambda r: (mat.total(r), -mat.refs.index(r)))
    assert top.ref == best == "U3"
    assert top.d == pytest.approx(min(r.d for r in res.rows))


def test_determinism():
    r1 = rp.reverse_place(b1 := make_board(size=(60, 40)), spacing=1.0, edge_margin=1.0)
    r2 = rp.reverse_place(b2 := make_board(size=(60, 40)), spacing=1.0, edge_margin=1.0)
    assert _pos(b1) == _pos(b2)
    assert [(r.ref, r.slot) for r in r1.rows] == [(r.ref, r.slot) for r in r2.rows]
    assert r1.F_after == r2.F_after


def test_matrix_from_other_copy():
    src = make_board(size=(60, 40))
    matrix = cp.connection_matrix(src)
    work = src.copy()
    res = rp.reverse_place(work, matrix, spacing=1.0, edge_margin=1.0)
    assert res.F_before == pytest.approx(cp.weighted_length(src, matrix))
    assert res.F_after == pytest.approx(cp.weighted_length(work, cp.connection_matrix(work)))
    assert _pos(src) == _pos(make_board(size=(60, 40)))      # исходная плата не тронута


def test_matrix_options_apply():
    b = make_board(size=(60, 40))
    mat = cp.connection_matrix(b, lam=1, ignore_nets=["N1*"])
    res = rp.reverse_place(b, mat, spacing=1.0, edge_margin=1.0)
    for row in res.rows:
        assert row.c == pytest.approx(mat.total(row.ref))


def test_slot_lattice_and_grid():
    b = make_board(size=(60, 40))
    res = rp.reverse_place(b, spacing=1.0, edge_margin=1.0, grid=1.0)
    xs = sorted({round(r.x, 6) for r in res.rows})
    for x in xs:
        assert abs(x - round(x)) < 1e-6          # центры позиций — на сетке С
    w, h = res.params["cell"]
    assert w >= res.params["max_size"][0] + 1.0 - 1e-9
    assert h >= res.params["max_size"][1] + 1.0 - 1e-9


def test_not_enough_slots():
    b = make_board(size=(25, 12))
    with pytest.raises(ValueError, match="недостаточно позиций"):
        rp.reverse_place(b, spacing=2.0, edge_margin=1.0)


def test_no_outline():
    b = make_board()
    b.edges = []
    with pytest.raises(ValueError):
        rp.reverse_place(b)


def test_fixed_footprint_is_obstacle():
    b = make_board(size=(60, 40))
    for fp in b.footprints:
        fp.locked = False
    big = b.footprint("U5")
    big.locked = True
    big.x, big.y = 30, 20                       # в центре платы
    res = rp.reverse_place(b, spacing=1.5, edge_margin=1.0)
    assert (big.x, big.y) == (30, 20)
    _no_overlap(b, 1.5)
    assert "U5" in res.fixed


def test_non_rect_outline():
    """L-образный контур: позиции только внутри многоугольника."""
    b = make_board(size=(60, 40))
    b.edges = []
    pts = [(0, 0), (60, 0), (60, 20), (30, 20), (30, 40), (0, 40)]
    for a, c in zip(pts, pts[1:] + pts[:1]):
        kb.add_edge_line(b, a[0], a[1], c[0], c[1])
    assert m.outline_polygon(b) is not None
    res = rp.reverse_place(b, spacing=1.0, edge_margin=1.0)
    poly = m.outline_polygon(b)
    from kicadfp.board.placement import _inside_poly
    for ref in res.placed:
        bb = m.fp_bbox(b.footprint(ref))
        assert _inside_poly(bb, poly), ref
        assert not (bb[2] > 30 - 1.0 + 1e-6 and bb[3] > 20 - 1.0 + 1e-6), ref
    _no_overlap(b, 1.0)


def test_metric_manhattan_and_bad_metric():
    b = make_board(size=(60, 40))
    res = rp.reverse_place(b, spacing=1.0, edge_margin=1.0, metric="manhattan")
    assert res.F_after == pytest.approx(cp.weighted_length(b, cp.connection_matrix(b),
                                                           "manhattan"))
    with pytest.raises(ValueError):
        rp.reverse_place(make_board(size=(60, 40)), metric="x")


def test_d_over_all_slots():
    b = make_board(size=(80, 60))
    res = rp.reverse_place(b, spacing=1.0, edge_margin=1.0)
    assert res.slots_total > len(res.placed)
    centers = res.slots
    assert len(centers) == res.slots_total
    for row in res.rows:
        x, y = centers[row.slot]
        assert (x, y) == pytest.approx((row.x, row.y))
        assert row.d == pytest.approx(sum(math.hypot(x - u, y - v) for u, v in centers))


# ---------------------------------------------------------------------------
# Реальные платы
# ---------------------------------------------------------------------------

def _check_real(b, res, gap, margin, weights=False):
    """Нет перекрытий, подвижные внутри контура, F и ratsnest — по итоговой плате."""
    _no_overlap(b, gap)
    _inside(b, margin, refs=set(res.placed))
    fresh = cp.connection_matrix(b, weights=cp.pad_count_weights(b) if weights else None)
    assert res.F_after == pytest.approx(cp.weighted_length(b, fresh))
    assert res.ratsnest_after == pytest.approx(cp.ratsnest_length(b))
    assert len(res.rows) == len(res.placed) > 0


V5_BIG = ["DD1", "DD2", "DD3", "DD4", "DD5", "X1", "VD2-VD5"]


@pytest.mark.skipif(not V5.is_file(), reason="нет examples/boards/вариант5.brd")
def test_real_board_variant5():
    # все 26 корпусов в одинаковые ячейки по габариту DD (16,8×31,8 мм) не помещаются:
    # корпуса ставятся в узлы сетки по d_j — все на плате, без наложений
    b = kb.load(V5)
    before = _pos(b)
    mat = cp.connection_matrix(b, weights=cp.pad_count_weights(b))
    res0 = rp.reverse_place(b, mat, spacing=2.0, edge_margin=2.0)
    assert res0.params["packed"] and len(res0.placed) == 26
    _check_real(b, res0, 2.0, 2.0, weights=True)
    b = kb.load(V5)
    # крупные корпуса закреплены — остальные расставляются вокруг них
    res = rp.reverse_place(b, mat, spacing=0.5, edge_margin=0.5, fixed_refs=V5_BIG)
    assert set(res.fixed) == set(V5_BIG) and len(res.placed) == 19
    _check_real(b, res, 0.5, 0.5, weights=True)
    for ref in V5_BIG:
        assert next(p for p in before if p[0] == ref) == next(p for p in _pos(b) if p[0] == ref)


@pytest.mark.parametrize("name", ["вариант3.brd", "вариант7.brd"])
def test_real_boards_all_movable(name):
    path = EXAMPLES / name
    if not path.is_file():
        pytest.skip(f"нет examples/boards/{name}")
    b = kb.load(path)
    mat = cp.connection_matrix(b, weights=cp.pad_count_weights(b))
    res = rp.reverse_place(b, mat, spacing=2.0, edge_margin=2.0)
    _check_real(b, res, 2.0, 2.0, weights=True)
    assert res.F_after < res.F_before


def test_real_board_brd():
    b = kb.load(BRD)
    res = rp.reverse_place(b, spacing=1.0, edge_margin=0.5)
    _no_overlap(b, 1.0)
    _inside(b, 0.5, refs=set(res.placed))
    assert res.F_after == pytest.approx(cp.weighted_length(b, cp.connection_matrix(b)))


# ---------------------------------------------------------------------------
# Командная строка
# ---------------------------------------------------------------------------

def test_cli_place_reverse(tmp_path, capsys):
    src = tmp_path / "in.brd"
    src.write_bytes(BRD.read_bytes())
    out, md = tmp_path / "out.brd", tmp_path / "p.md"
    rc = cli.main(["place", str(src), "--method", "reverse", "--edge", "0.5", "--spacing", "1",
                   "--weights", "pads", "-o", str(out), "--protocol", str(md)])
    assert rc == 0
    text = capsys.readouterr().out
    assert "обратного размещения" in text and "c_i" in text and "d_j" in text
    assert "F = Σ r_ij·d_ij" in text and "длина линий связей" in text
    assert src.read_bytes() == BRD.read_bytes()
    b = kb.load(out)
    _no_overlap(b, 1.0)
    assert "Метод обратного размещения" in md.read_text(encoding="utf-8")


def test_cli_place_reverse_then_optimize(tmp_path, capsys):
    src = tmp_path / "in.brd"
    src.write_bytes(BRD.read_bytes())
    csvf = tmp_path / "p.csv"
    rc = cli.main(["place", str(src), "--method", "reverse", "--optimize", "pairs-matrix",
                   "--protocol", str(csvf)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "pairs-matrix: F" in out
    assert csvf.read_text(encoding="utf-8").startswith("элемент;c_i")


def test_cli_place_reverse_not_enough(tmp_path, capsys):
    src = tmp_path / "in.brd"
    src.write_bytes(BRD.read_bytes())
    assert cli.main(["place", str(src), "--method", "reverse", "--spacing", "40"]) == 2
    assert "недостаточно позиций" in capsys.readouterr().err


def test_cli_place_default_method_sequential(tmp_path, capsys):
    src = tmp_path / "in.brd"
    src.write_bytes(BRD.read_bytes())
    assert cli.main(["place", str(src)]) == 0
    assert "шаг 1:" in capsys.readouterr().out
    assert cli.main(["place", str(src), "--method", "x"]) == 2
