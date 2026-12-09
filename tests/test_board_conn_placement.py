"""Последовательное размещение по связности: матрица R (3.3.2), правила выбора (3.3.1–3.3.6),
выбор позиции, протокол и команда ``kicadfp place``."""

from __future__ import annotations

import csv
import io
import itertools
import math

import pytest

from kicadfp import board as kb
from kicadfp import cli
from kicadfp.board import conn_placement as cp
from kicadfp.board import model as m

from ._board_helpers import BRD, V4, V7, load_brd

# ---------------------------------------------------------------------------
# Ручной пример: A, B — закреплены (E₀), C, D, E, G — размещаются
#
#   C: 4 цепи {A,C}                       r_AC = 4
#   D: 3 цепи {A,B,D}, 1 цепь {D,G}       r_AD = r_BD = r_AB = 3, r_DG = 1
#   E: 3 цепи {A,E}, 2 цепи {B,E}, 2 цепи {E,G}   r_AE = 3, r_BE = 2, r_EG = 2
#
# При E_k = {A, B}:
#   правило       C     D      E      G       выбор
#   3.3.1 max     4     3      3      0       C
#   3.3.3 Σ       4     6      5      0       D
#   3.3.4 цепи    4     3      5      0       E
#   3.3.5         4     6−1=5  5−2=3  0−3     D
#   3.3.6         4/4   6/7    5/7    0       C
# ---------------------------------------------------------------------------

NETS = (
    [("C", ["A", "C"])] * 4
    + [("D", ["A", "B", "D"])] * 3 + [("DG", ["D", "G"])]
    + [("E", ["A", "E"])] * 3 + [("EB", ["B", "E"])] * 2 + [("EG", ["E", "G"])] * 2
)


def make_board(locked=("A", "B"), outline=(0, 0, 60, 40)) -> kb.Board:
    b = kb.Board(format="kicad_pcb", version=20221018)
    b.classes = [kb.NetClass("Default", "", 0.2, 0.25, 0.8, 0.4, [])]
    pads: dict[str, list[int]] = {r: [] for r in "ABCDEG"}
    for k, (_, members) in enumerate(NETS, start=1):
        b.nets.append(kb.Net(k, f"N{k}"))
        for r in members:
            pads[r].append(k)
    pos = {"A": (10, 10), "B": (45, 30), "C": (100, 5), "D": (100, 15), "E": (100, 25), "G": (100, 35)}
    for ref, nets in pads.items():
        fp = kb.BoardFootprint(lib="T:P", ref=ref, x=pos[ref][0], y=pos[ref][1], locked=ref in locked)
        for n, net in enumerate(nets):
            fp.pads.append(kb.BoardPad(num=str(n + 1), shape="rect", kind="smd", lx=1.27 * n, sx=1.0,
                                       sy=1.0, net=net, net_name=f"N{net}", layers=["F"], mask=["F"]))
        b.footprints.append(fp)
    if outline:
        kb.add_outline_rect(b, *outline)
    return b


def _overlap(a, c, gap=0.0):
    return a[0] < c[2] + gap and a[2] + gap > c[0] and a[1] < c[3] + gap and a[3] + gap > c[1]


def _check_layout(b, failed=(), gap=1.0):
    eb = m.edge_bbox(b)
    inside = [fp for fp in b.footprints if fp.ref not in failed]
    for fp in inside:
        bb = m.fp_bbox(fp)
        assert eb[0] <= bb[0] and bb[2] <= eb[2] and eb[1] <= bb[1] and bb[3] <= eb[3], fp.ref
    for f1, f2 in itertools.combinations(inside, 2):
        if f1.locked and f2.locked:
            continue
        assert not _overlap(m.fp_bbox(f1), m.fp_bbox(f2), gap - 1e-6), (f1.ref, f2.ref)
    for ref in failed:
        assert m.fp_bbox(b.footprint(ref))[0] >= eb[2]


# ---------------------------------------------------------------------------
# Матрица соединений
# ---------------------------------------------------------------------------

def test_matrix_lambda_0():
    R = cp.connection_matrix(make_board())
    assert R.refs == ["A", "B", "C", "D", "E", "G"]
    exp = {("A", "B"): 3, ("A", "C"): 4, ("A", "D"): 3, ("B", "D"): 3, ("D", "G"): 1,
           ("A", "E"): 3, ("B", "E"): 2, ("E", "G"): 2}
    for a, b in itertools.product(R.refs, R.refs):
        want = exp.get((a, b), exp.get((b, a), 0))
        assert R.value(a, b) == pytest.approx(want), (a, b)
    assert R.total("E") == pytest.approx(7)
    assert R.elem_nets["D"] == {"N5", "N6", "N7", "N8"}
    assert {n.rho for n in R.nets} == {2, 3}


def test_matrix_lambda_2_and_minus_1():
    R = cp.connection_matrix(make_board(), lam=2)
    # ρ=2: (2+2)/2 = 2; ρ=3: (3+2)/3 = 5/3
    assert R.value("A", "C") == pytest.approx(8)
    assert R.value("A", "D") == pytest.approx(5)
    assert R.value("A", "B") == pytest.approx(5)
    assert R.value("A", "E") == pytest.approx(6)
    assert R.value("B", "E") == pytest.approx(4)
    assert R.value("D", "G") == pytest.approx(2)
    R = cp.connection_matrix(make_board(), lam=-1)
    assert R.value("A", "C") == pytest.approx(2)            # 4 · 1/2
    assert R.value("A", "D") == pytest.approx(2)            # 3 · 2/3


def test_matrix_weights_ignore_and_max_size():
    R = cp.connection_matrix(make_board(), weights={"N1": 3.0})
    assert R.value("A", "C") == pytest.approx(6)
    R = cp.connection_matrix(make_board(), ignore_nets=["n1", "N2"])
    assert R.value("A", "C") == pytest.approx(2) and "N1" in R.ignored
    R = cp.connection_matrix(make_board(), ignore_nets=["N*"])
    assert all(v == 0 for row in R.r for v in row)
    R = cp.connection_matrix(make_board(), max_net_size=2)
    assert R.value("A", "B") == 0 and R.value("A", "D") == 0 and R.value("A", "C") == 4


def test_matrix_rho_counts_distinct_footprints():
    b = make_board()
    a = b.footprint("A")
    # вторая площадка A в цепи N1 (A,C) — ρ остаётся 2; цепь только внутри G — не учитывается
    a.pads.append(kb.BoardPad(num="99", kind="smd", lx=-5, net=1, layers=["F"]))
    b.nets.append(kb.Net(99, "ONLY_G"))
    g = b.footprint("G")
    g.pads += [kb.BoardPad(num="98", kind="smd", lx=-3, net=99, layers=["F"]),
               kb.BoardPad(num="97", kind="smd", lx=-6, net=99, layers=["F"])]
    R = cp.connection_matrix(b)
    assert R.value("A", "C") == pytest.approx(4)
    assert next(n for n in R.nets if n.name == "N1").rho == 2
    assert "ONLY_G" in R.ignored and "ONLY_G" not in R.elem_nets["G"]


@pytest.mark.parametrize("lam", [-2, 1.5, True, "0"])
def test_matrix_lambda_validation(lam):
    with pytest.raises(ValueError):
        cp.connection_matrix(make_board(), lam=lam)


def test_rules_constant():
    assert list(cp.RULES) == ["kurtzberg", "sum", "nets", "vazhenin", "relative"]
    assert [r.formula for r in cp.RULES.values()] == ["3.3.1", "3.3.3", "3.3.4", "3.3.5", "3.3.6"]
    assert all(r.name for r in cp.RULES.values())


# ---------------------------------------------------------------------------
# Правила выбора
# ---------------------------------------------------------------------------

EXPECTED_C = {
    "kurtzberg": {"C": 4, "D": 3, "E": 3, "G": 0},
    "sum": {"C": 4, "D": 6, "E": 5, "G": 0},
    "nets": {"C": 4, "D": 3, "E": 5, "G": 0},
    "vazhenin": {"C": 4, "D": 5, "E": 3, "G": -3},
    "relative": {"C": 1, "D": 6 / 7, "E": 5 / 7, "G": 0},
}
EXPECTED_CHOICE = {"kurtzberg": "C", "sum": "D", "nets": "E", "vazhenin": "D", "relative": "C"}


@pytest.mark.parametrize("rule", list(cp.RULES))
def test_rule_values_and_choice(rule):
    pl = cp.ConnPlacer(make_board(), rule=rule)
    assert pl.fixed == ["A", "B"] and pl.unplaced == ["C", "D", "E", "G"]
    c = pl.choice_values()
    assert c == pytest.approx(EXPECTED_C[rule])
    rec = pl.step()
    assert rec.ref == EXPECTED_CHOICE[rule]
    assert rec.c == pytest.approx(EXPECTED_C[rule])
    assert rec.placed_before == ["A", "B"]


def test_vazhenin_and_relative_differ():
    b = make_board()
    assert cp.ConnPlacer(b, rule="vazhenin").step().ref == "D"
    assert cp.ConnPlacer(make_board(), rule="relative").step().ref == "C"


def test_tie_broken_by_total_connectivity():
    # λ = 2, правило 3.3.3: D и E — по 10; Σ_E r: D 12, E 14 -> E
    pl = cp.ConnPlacer(make_board(), rule="sum", lam=2)
    c = pl.choice_values()
    assert c["D"] == pytest.approx(10) and c["E"] == pytest.approx(10)
    rec = pl.step()
    assert rec.ref == "E" and "ничья" in rec.reason


def test_tie_broken_by_natural_ref_order():
    b = make_board(locked=())
    for fp in b.footprints:
        fp.pads.clear()
    pl = cp.ConnPlacer(b, rule="sum", fixed_refs=["A"])
    assert [s.ref for s in pl.run()] == ["B", "C", "D", "E", "G"]


def test_relative_zero_denominator():
    b = make_board()
    for p in b.footprint("G").pads:
        p.net = 0
    c = cp.ConnPlacer(b, rule="relative").choice_values()
    assert c["G"] == 0


# ---------------------------------------------------------------------------
# Выбор позиции и прогон
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rule", list(cp.RULES))
def test_run_inside_no_overlap_locked_kept(rule):
    b = make_board()
    a_before = (b.footprint("A").x, b.footprint("A").y)
    res = cp.conn_autoplace(b, rule=rule)
    assert res.failed == []
    assert [s.index for s in res.steps] == [1, 2, 3, 4]
    assert sorted(s.ref for s in res.steps) == ["C", "D", "E", "G"]
    assert (b.footprint("A").x, b.footprint("A").y) == a_before
    _check_layout(b)
    for s in res.steps:
        fp = b.footprint(s.ref)
        assert abs(fp.x / 1.27 - round(fp.x / 1.27)) < 1e-6 and abs(fp.y / 1.27 - round(fp.y / 1.27)) < 1e-6
    assert res.total_length < res.before_total_length
    assert res.ratsnest_length < res.before_ratsnest_length


def test_step_cost_matches_formula_and_candidates_sorted():
    b = make_board()
    pl = cp.ConnPlacer(b, rule="kurtzberg", top_n=5)
    rec = pl.step()
    assert rec.ref == "C"
    c = m.fp_bbox(b.footprint("C"))
    a = m.fp_bbox(b.footprint("A"))
    d = math.hypot((c[0] + c[2]) / 2 - (a[0] + a[2]) / 2, (c[1] + c[3]) / 2 - (a[1] + a[3]) / 2)
    assert rec.cost == pytest.approx(4 * d, abs=1e-6)
    assert rec.links == {"A": 4}
    costs = [round(k.cost, 9) for k in rec.candidates]
    assert costs == sorted(costs) and rec.cost == pytest.approx(costs[0])
    assert len(rec.top) == 5 and rec.top == rec.candidates[:5]
    assert (rec.x, rec.y) == (rec.candidates[0].x, rec.candidates[0].y)


def test_deterministic():
    runs = []
    for _ in range(2):
        b = make_board()
        res = cp.conn_autoplace(b, rule="vazhenin", rotations=(0, 90, 180, 270))
        runs.append(([(s.ref, s.x, s.y, s.rot, s.cost) for s in res.steps],
                     [(fp.x, fp.y, fp.rot) for fp in b.footprints]))
    assert runs[0] == runs[1]


def test_rotations_manhattan_pad_level():
    b = make_board()
    res = cp.conn_autoplace(b, rule="relative", rotations=(0, 90, 180, 270), metric="manhattan",
                            pad_level=True)
    assert res.failed == []
    assert all(s.rot in (0, 90, 180, 270) for s in res.steps)
    assert {k.delta for k in res.steps[0].candidates} == {0, 90, 180, 270}
    _check_layout(b)
    assert res.total_length == pytest.approx(cp.weighted_length(b, res.matrix, "manhattan", True))


def test_pad_level_cost_uses_pads():
    b = make_board()
    pl = cp.ConnPlacer(b, rule="kurtzberg", pad_level=True)
    rec = pl.step()                                         # C: 4 цепи с A по одной площадке
    c, a = b.footprint("C"), b.footprint("A")
    want = 0.0
    for k in range(1, 5):
        pc = [m.pad_center(c, p) for p in c.pads if p.net == k]
        pa = [m.pad_center(a, p) for p in a.pads if p.net == k]
        want += min(math.dist(x, y) for x in pc for y in pa)
    assert rec.cost == pytest.approx(want, abs=1e-6)


def test_empty_e0_first_to_center():
    b = make_board(locked=())
    pl = cp.ConnPlacer(b, rule="sum")
    rec = pl.step()
    assert rec.ref == "A"                                   # наибольшая Σ r_ij = 13
    assert "E₀ пусто" in rec.reason
    bb = m.fp_bbox(b.footprint("A"))
    cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
    assert abs(cx - 30) <= 1.27 and abs(cy - 20) <= 1.27
    pl.run()
    assert pl.done and pl.failed == []
    _check_layout(b)


def test_first_ref_and_fixed_refs():
    b = make_board(locked=())
    pl = cp.ConnPlacer(b, first_ref="G", fixed_refs=["B"])
    assert pl.fixed == ["B"]
    assert pl.step().ref == "G"
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), fixed_refs=["NOPE"])
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), first_ref="A")         # A заблокирован
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), rule="random")
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), metric="chebyshev")


def _tiny_board():
    b = make_board(outline=(0, 0, 14, 8))
    b.footprint("A").x, b.footprint("A").y = 1, 1
    b.footprint("B").x, b.footprint("B").y = 1, 4
    return b


def test_no_room_failed_moved_outside():
    b = _tiny_board()
    res = cp.conn_autoplace(b, rule="sum")
    assert res.failed
    for ref in res.failed:
        rec = next(s for s in res.steps if s.ref == ref)
        assert rec.failed and rec.x is None and rec.cost is None
    _check_layout(b, res.failed)


def test_reset_and_step_after_done():
    b = make_board()
    before = [(fp.x, fp.y, fp.rot, [p.rot for p in fp.pads]) for fp in b.footprints]
    pl = cp.ConnPlacer(b, rotations=(0, 90))
    pl.run()
    assert pl.done and pl.unplaced == [] and set(pl.placed) == set("ABCDEG")
    with pytest.raises(RuntimeError):
        pl.step()
    pl.reset()
    assert [(fp.x, fp.y, fp.rot, [p.rot for p in fp.pads]) for fp in b.footprints] == before
    assert pl.steps == [] and pl.unplaced == ["C", "D", "E", "G"]
    assert len(pl.run()) == 4


def test_clear_first_moves_unplaced_outside():
    b = make_board()
    b.footprint("G").x, b.footprint("G").y = 30, 20
    pl = cp.ConnPlacer(b, rule="kurtzberg")
    pl.step()
    eb = m.edge_bbox(b)
    for ref in pl.unplaced:
        assert m.fp_bbox(b.footprint(ref))[0] >= eb[2]


def test_without_outline_raises():
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(outline=None))


# ---------------------------------------------------------------------------
# Протокол
# ---------------------------------------------------------------------------

def test_protocol_markdown_and_csv():
    pl = cp.ConnPlacer(make_board(), rule="vazhenin", lam=2)
    pl.run()
    md = cp.protocol_markdown(pl)
    assert "Правило Важенина" in md and "(3.3.5)" in md and "λ = 2" in md
    assert "## Матрица соединений R" in md and "| A | — | 5 | 8 | 5 | 6 | 0 | 24 |" in md
    for k in range(1, 5):
        assert f"### Шаг {k}:" in md
    assert "Позиция: X =" in md and "L =" in md
    rows = list(csv.reader(io.StringIO(cp.protocol_csv(pl.result())), delimiter=";"))
    assert rows[0][:4] == ["шаг", "элемент", "c_i", "выбран"]
    assert len(rows) == 1 + 4 + 3 + 2 + 1
    chosen = [r for r in rows[1:] if r[3] == "1"]
    assert [r[1] for r in chosen] == [s.ref for s in pl.steps] and all(r[4] and r[7] for r in chosen)


# ---------------------------------------------------------------------------
# Платы-образцы
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rule", list(cp.RULES))
def test_346_8_all_rules(rule):
    b = load_brd()
    x1 = (b.footprint("X1").x, b.footprint("X1").y)
    outside = load_brd()
    kb.move_all_outside(outside)
    outside_len = cp.ratsnest_length(outside)
    res = cp.conn_autoplace(b, rule=rule, rotations=(0, 90, 180, 270))
    assert (b.footprint("X1").x, b.footprint("X1").y) == x1
    assert sorted(s.ref for s in res.steps) == ["DD1", "R1"]
    _check_layout(b, res.failed)
    assert res.failed == []
    assert res.total_length <= res.before_total_length
    assert res.ratsnest_length < outside_len
    assert [e for e in kb.drc(b) if e.kind == "outline"] == []
    b2 = kb.loads(kb.dumps(b))
    assert abs(b2.footprint("DD1").x - b.footprint("DD1").x) < 0.002


@pytest.mark.parametrize("path", [V4, V7])
def test_kicad_boards(path):
    b = kb.load(path)
    res = cp.conn_autoplace(b)
    assert res.failed == []
    _check_layout(b)


# ---------------------------------------------------------------------------
# Командная строка
# ---------------------------------------------------------------------------

def test_cli_place(tmp_path, capsys):
    src = tmp_path / "in.brd"
    src.write_bytes(BRD.read_bytes())
    out, md, csvf = tmp_path / "out.brd", tmp_path / "p.md", tmp_path / "p.csv"
    rc = cli.main(["place", str(src), "-o", str(out), "--rule", "vazhenin", "--lam", "1",
                   "--grid", "1.27", "--metric", "manhattan", "--rotations", "--protocol", str(md)])
    assert rc == 0
    text = capsys.readouterr().out
    assert "шаг 1: DD1" in text and "Σ r_ij·d_ij" in text
    assert src.read_bytes() == BRD.read_bytes()            # исходный файл не изменён
    b = kb.load(out)
    _check_layout(b)
    assert (b.footprint("DD1").x, b.footprint("DD1").y) != (kb.load(src).footprint("DD1").x,
                                                            kb.load(src).footprint("DD1").y)
    assert "Правило Важенина" in md.read_text(encoding="utf-8")
    assert cli.main(["place", str(src), "--fixed", "DD1", "--protocol", str(csvf)]) == 0
    assert csvf.read_text(encoding="utf-8").startswith("шаг;элемент")
    capsys.readouterr()
    assert cli.main(["place", str(src), "--rule", "random"]) == 2
    assert cli.main(["place", str(src), "--lam", "-2"]) == 2
    assert cli.main(["place", str(tmp_path / "нет.brd")]) == 2
    assert cli.main(["place", str(src), "--first", "X1"]) == 2


def test_cli_place_failed_exit_code(tmp_path, capsys):
    src = tmp_path / "v7.kicad_pcb"
    src.write_bytes(V7.read_bytes())
    assert cli.main(["place", str(src), "--spacing", "40", "--ignore-nets", "power",
                     "--max-net-size", "3"]) == 1
    assert "не поместились" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# ЛР5: выбор и место первого элемента, веса по числу площадок, процессы
# ---------------------------------------------------------------------------

def test_first_by_size_picks_largest_bbox():
    b = make_board(locked=())
    big = next(f for f in b.footprints if f.ref == "G")
    big.pads[0].sx = big.pads[0].sy = 9.0
    pl = cp.ConnPlacer(b, rule="nets", first_by="size")
    assert pl.step().ref == "G"
    b2 = make_board(locked=())
    assert cp.ConnPlacer(b2, rule="nets", first_by="connectivity").step().ref != "G"


def test_first_at_top_left_vs_center():
    b = make_board(locked=())
    rec = cp.ConnPlacer(b, rule="nets", first_at="top-left", edge_margin=2).step()
    fp = next(f for f in b.footprints if f.ref == rec.ref)
    box = m.fp_bbox(fp)
    assert box[0] < 2 + 1.27 + 1 and box[1] < 2 + 1.27 + 1
    b2 = make_board(locked=())
    rec2 = cp.ConnPlacer(b2, rule="nets", first_at="center").step()
    c = rec2.top[0]
    assert abs(c.cx - 30) < 2 and abs(c.cy - 20) < 2


def test_bad_first_options():
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), first_by="x")
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), first_at="x")
    with pytest.raises(ValueError):
        cp.ConnPlacer(make_board(), workers=0)


def test_pad_count_weights_mean_is_one():
    b = load_brd()
    w = cp.pad_count_weights(b)
    assert w and abs(sum(w.values()) / len(w) - 1.0) < 1e-9


@pytest.mark.parametrize("rule", ["kurtzberg", "nets"])
def test_workers_same_result(rule):
    res = []
    for workers in (1, 3):
        b = kb.load(V4)
        r = cp.conn_autoplace(b, rule=rule, workers=workers, first_by="size", first_at="top-left",
                              edge_margin=2, spacing=2)
        res.append(([(f.ref, f.x, f.y) for f in b.footprints], round(r.total_length, 6)))
    assert res[0] == res[1]


def test_cli_place_new_flags(tmp_path, capsys):
    rc = cli.main(["place", str(V4), "--rule", "nets", "--first-by", "size", "--first-at",
                   "top-left", "--weights", "pads", "--workers", "2"])
    assert rc in (0, 1)
    assert "Σ r_ij·d_ij" in capsys.readouterr().out
