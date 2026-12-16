"""Улучшение размещения: локальные сдвиги и парные перестановки (классика и матрицы)."""

from __future__ import annotations

import itertools

import pytest

from kicadfp import board as kb
from kicadfp import cli
from kicadfp.board import conn_optimize as co
from kicadfp.board import conn_placement as cp
from kicadfp.board import model as m

from ._board_helpers import BRD


def make_board(n=8, seed=3) -> kb.Board:
    """n одинаковых корпусов на сетке 4×2 в «плохом» порядке, цепочка связей 1-2-…-n,
    первый корпус заблокирован."""
    import random
    rnd = random.Random(seed)
    b = kb.Board(format="kicad_pcb", version=20221018)
    b.classes = [kb.NetClass("Default", "", 0.2, 0.25, 0.8, 0.4, [])]
    order = list(range(n))
    rnd.shuffle(order)
    nets = [(k, k + 1) for k in range(n - 1)] + [(0, n - 1), (2, 5)]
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
            fp.pads.append(kb.BoardPad(num=str(p + 1), shape="rect", kind="smd", lx=-1.5 + 1.0 * p,
                                       sx=0.8, sy=0.8, net=net, net_name=f"N{net}", layers=["F"],
                                       mask=["F"]))
        fp.pads.append(kb.BoardPad(num="x", shape="rect", kind="smd", lx=2, ly=2, sx=0.8, sy=0.8,
                                   layers=["F"], mask=["F"]))
        b.footprints.append(fp)
    kb.add_outline_rect(b, 0, 0, 42, 22)
    return b


def _no_overlap(b, gap):
    for f1, f2 in itertools.combinations(b.footprints, 2):
        a, c = m.fp_bbox(f1), m.fp_bbox(f2)
        assert not (a[0] < c[2] + gap - 1e-6 and a[2] + gap - 1e-6 > c[0]
                    and a[1] < c[3] + gap - 1e-6 and a[3] + gap - 1e-6 > c[1]), (f1.ref, f2.ref)


def test_pairs_classic_equals_matrix():
    b1, b2 = make_board(), make_board()
    r1 = co.pairwise_classic(b1, spacing=1.0, edge_margin=0.5)
    r2 = co.pairwise_matrix(b2, spacing=1.0, edge_margin=0.5)
    assert r1.F_after == pytest.approx(r2.F_after, abs=1e-6)
    assert [mv.refs for mv in r1.moves] == [mv.refs for mv in r2.moves]
    assert r1.F_after < r1.F_before and r1.improvement_pct > 0
    assert r1.moves and r2.first_delta is not None
    # формула приращения совпадает с полным пересчётом
    for mv1, mv2 in zip(r1.moves, r2.moves):
        assert mv1.delta == pytest.approx(mv2.delta, abs=1e-6)
    assert r2.F_after == pytest.approx(cp.weighted_length(b2, cp.connection_matrix(b2)), abs=1e-6)


@pytest.mark.parametrize("method", co.METHODS)
def test_methods_valid(method):
    b = make_board()
    x0 = (b.footprints[0].x, b.footprints[0].y)
    res = co.optimize(b, method, grid=1.0, spacing=1.0, edge_margin=0.5, directions=4)
    assert res.F_after <= res.F_before + 1e-9 and res.improvement_pct >= 0
    assert (b.footprints[0].x, b.footprints[0].y) == x0
    assert "U1" not in res.movable
    _no_overlap(b, 1.0)
    eb = m.edge_bbox(b)
    for fp in b.footprints:
        bb = m.fp_bbox(fp)
        assert eb[0] + 0.5 - 1e-6 <= bb[0] and bb[2] <= eb[2] - 0.5 + 1e-6
    assert res.connections_count == 9 and res.ratsnest_edges > 0
    text = co.protocol_markdown(res)
    assert "F = " in text and "С — шаг сетки" in text


def test_annealing_and_compare():
    b = make_board()
    res = co.local_shift(b, temperature=5.0, seed=1, max_passes=30)
    assert res.F_after <= res.F_before + 1e-9
    rows = co.compare_methods(make_board())
    assert [r.method for r in rows] == list(co.METHODS)
    assert "pairs-matrix" in co.compare_markdown(rows)


def test_cli_place_optimize(tmp_path, capsys):
    src = tmp_path / "b.brd"
    src.write_bytes(BRD.read_bytes())
    proto = tmp_path / "p.md"
    code = cli.main(["place", str(src), "--optimize", "pairs-matrix", "--optimize", "local",
                     "--edge", "0.5", "--spacing", "1", "--grid", "1", "--protocol", str(proto)])
    assert code in (0, 1)
    out = capsys.readouterr().out
    assert "pairs-matrix" in out and "local" in out
    assert "Матрица улучшений" in proto.read_text(encoding="utf-8")


@pytest.mark.parametrize("method", co.METHODS)
def test_f_after_uses_optimized_board_when_matrix_from_other_copy(method):
    """Панель строит R по плате документа, а оптимизирует её копию: F «после» должно
    считаться по оптимизированной плате, а не по корпусам, к которым привязана матрица."""
    src = make_board()
    matrix = cp.connection_matrix(src)
    work = src.copy()
    res = co.optimize(work, method, matrix=matrix, grid=1.0, spacing=0.5, edge_margin=0.5)
    assert res.moves, "на «плохой» расстановке должны быть улучшения"
    fresh = cp.connection_matrix(work)
    assert res.F_after == pytest.approx(cp.weighted_length(work, fresh))
    assert res.F_after < res.F_before - 1e-6
    assert res.F_before == pytest.approx(cp.weighted_length(src, matrix))
