"""Автотрассировщик: полнота, чистый DRC после записи/чтения, исправления по ревью."""

from __future__ import annotations

import math

import pytest

from kicadfp import board as kb
from kicadfp.board import model as m
from kicadfp.board.model import IU_PER_MM

from ._board_helpers import V4, clearance_errors, load_brd, make_smd_board, on_iu_grid, unrouted


def _reload(b: kb.Board) -> kb.Board:
    return kb.loads(kb.dumps(b))


def test_346_8_non_power_all_routed_and_drc_clean_after_save():
    b = load_brd()
    r = kb.autoroute(b, skip_classes=["Power"])
    assert (r.ok, r.total, len(r.failed)) == (9, 9, 0)
    b2 = _reload(b)
    assert clearance_errors(b2) == []
    assert not [e for e in kb.drc(b2) if e.kind == "outline"]
    left = unrouted(b2)
    assert left == 3                       # Power (GND, Vcc) пропущены
    assert all(b2.class_of_net(e.net).name == "Power" for e in kb.ratsnest(b2)[0])


def test_346_8_all_routed():
    b = load_brd()
    r = kb.autoroute(b)
    assert (r.ok, r.total) == (12, 12)
    b2 = _reload(b)
    assert unrouted(b2) == 0 and kb.drc(b2) == []


def test_router_output_snapped_to_iu_no_degenerate_segments():
    b = load_brd()
    kb.autoroute(b)
    b2 = _reload(b)
    for t in b2.tracks:
        length = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        assert length >= 1.5 / IU_PER_MM, f"слишком короткий отрезок {t}"
    raw = [t for t in b.tracks]
    for t in raw:
        assert all(on_iu_grid(v) for v in (t.x1, t.y1, t.x2, t.y2, t.w))
    for v in b.vias:
        assert on_iu_grid(v.x) and on_iu_grid(v.y)
    # в файле нет нулевых отрезков
    text = kb.dumps(b)
    for ln in text.split("\r\n"):
        if ln.startswith("Po 0 ") and ln.count(" ") >= 7:
            p = ln.split()
            assert (p[2], p[3]) != (p[4], p[5])


def test_router_safety_margin_after_rounding():
    """Ревью: сдвинутый и повёрнутый корпус + широкий класс Power: после записи DRC чистый."""
    b = load_brd()
    r1 = b.footprint("R1")
    r1.rotate(90)
    r1.x += 1.27
    b.classes[1].width = 0.9
    r = kb.autoroute(b)
    assert r.ok == r.total == 12
    assert clearance_errors(_reload(b)) == []


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_router_random_placements(seed):
    import random
    random.seed(seed)
    b = load_brd()
    for fp in b.footprints:
        if not fp.locked:
            fp.x += random.uniform(-3, 3)
            fp.y += random.uniform(-2, 2)
    b.footprint("R1").rotate(random.choice([0, 90, 45]))
    r = kb.autoroute(b)
    b2 = _reload(b)
    assert clearance_errors(b2) == []
    assert unrouted(b2) == len(r.failed)


def test_router_avoids_drilled_holes_on_both_layers():
    """Ревью: отверстие блокирует оба слоя - маршрут обходит его, в том числе на F."""
    b = make_smd_board([("A", 5, 15, 1), ("B", 25, 15, 1)])
    hole_fp = m.BoardFootprint(lib="T:H", ref="H1", x=15, y=15)
    hole_fp.pads.append(m.BoardPad(num="", shape="circle", kind="hole", sx=3, sy=3, drill=3, drill_y=3,
                                   net=0, layers=["B"], mask=["F", "B"]))
    b.footprints.append(hole_fp)
    r = kb.autoroute(b)
    assert r.ok == 1
    need = 1.5 + 0.2 + 0.125
    for t in b.tracks:
        d = m.shape_dist(m.capsule_shape((t.x1, t.y1), (t.x2, t.y2), 0), m.circle_shape((15, 15), 0))
        assert d >= need - 1e-6, f"дорожка {t} слишком близко к отверстию ({d:.3f})"
    assert clearance_errors(b) == []
    assert unrouted(b) == 0


def test_router_via_when_front_blocked():
    """Преграда на F по всей ширине: трасса уходит на B через переходы, DRC чистый."""
    b = make_smd_board([("A", 5, 15, 1), ("B", 35, 15, 1), ("W1", 20, 5, 2), ("W2", 20, 25, 2)])
    wall = kb.Track(20, 3, 20, 27, 1.0, "F", 2)
    b.tracks.append(wall)
    r = kb.autoroute(b, net=1)
    assert r.ok == 1 and len(b.vias) >= 2
    assert {t.layer for t in b.tracks if t.net == 1} >= {"F", "B"}
    assert clearance_errors(b) == []


def test_router_fails_gracefully():
    b = make_smd_board([("A", 5, 15, 1), ("B", 35, 15, 1)])
    for layer in ("F", "B"):
        b.tracks.append(kb.Track(20, 0.5, 20, 29.5, 1.0, layer, 2))
    r = kb.autoroute(b)
    assert r.ok == 0 and len(r.failed) == 1


def test_autoroute_kicad_v4():
    b = kb.load(V4)
    r = kb.autoroute(b)
    assert r.ok == r.total == 2
    b2 = _reload(b)
    assert unrouted(b2) == 0
    assert clearance_errors(b2) == []
    # новые дорожки записаны в стиле файла v4
    text = kb.dumps(b)
    assert "(segment" in text and "(layer F.Cu)" in text or "(layer B.Cu)" in text


def test_route_into_existing_tracks_other_nets_respected():
    b = load_brd()
    kb.autoroute(b, skip_classes=["Power"])
    n_before = len(b.tracks)
    r = kb.autoroute(b)                      # Power допроложить рядом с готовыми дорожками
    assert r.ok == 3 and len(b.tracks) > n_before
    assert clearance_errors(_reload(b)) == []
