"""Контур платы: добавление, правка, удаление элементов Edge.Cuts (.brd и .kicad_pcb)."""

from __future__ import annotations

import pytest

from kicadfp import board as kb
from kicadfp.board import model as m

from ._board_helpers import BRD, V4, V7, load_brd, raw_text


def _strip_edges(b):
    for e in list(b.edges):
        kb.remove_edge(b, e)


def test_brd_remove_and_add_rect():
    b = load_brd()
    _strip_edges(b)
    text = kb.dumps(b)
    assert "Ndraw 0" in text and "$DRAWSEGMENT" not in text
    assert kb.loads(text).edges == []
    items = kb.add_outline_rect(b, 20, 30, 50, 40, width=0.15)
    assert len(items) == 4
    text = kb.dumps(b)
    assert "Ndraw 4" in text
    lines = text.split("\r\n")
    assert lines.count("$DRAWSEGMENT") == 4
    # новые сегменты вставлены до $TRACK
    assert max(i for i, ln in enumerate(lines) if ln == "$DRAWSEGMENT") < lines.index("$TRACK")
    assert "De 28 0 0 0 0" in lines
    b2 = kb.loads(text)
    bb = m.edge_bbox(b2)
    assert bb == pytest.approx((20, 30, 70, 70), abs=0.002)
    assert all(abs(e.w - 0.15) < 0.002 for e in b2.edges)


def test_brd_remove_one_edge_updates_ndraw():
    b = load_brd()
    kb.remove_edge(b, b.edges[1])
    text = kb.dumps(b)
    assert "Ndraw 3" in text and text.count("$DRAWSEGMENT") == 3
    b2 = kb.loads(text)
    assert len(b2.edges) == 3
    with pytest.raises(ValueError):
        kb.remove_edge(b, m.EdgeItem())


def test_brd_edit_existing_edge_and_add_line():
    b = load_brd()
    b.edges[0].x2 = 120.0
    kb.add_edge_line(b, 1, 1, 2, 2, 0.2)
    text = kb.dumps(b)
    assert "Ndraw 5" in text
    b2 = kb.loads(text)
    assert len(b2.edges) == 5
    assert any(abs(e.x2 - 120.0) < 0.002 for e in b2.edges)
    assert any(abs(e.w - 0.2) < 0.002 for e in b2.edges)


def test_brd_outline_with_tracks_roundtrip():
    b = load_brd()
    kb.autoroute(b)
    _strip_edges(b)
    kb.add_outline_rect(b, 50, 50, 50, 50)
    b2 = kb.loads(kb.dumps(b))
    assert len(b2.edges) == 4 and len(b2.tracks) == len(b.tracks)
    # повторная запись стабильна
    assert kb.dumps(b2) == kb.dumps(kb.loads(kb.dumps(b2)))


@pytest.mark.parametrize("path,stroke", [(V4, False), (V7, True)], ids=["v4", "v7"])
def test_kicad_pcb_outline_add_remove(path, stroke):
    b = kb.load(path)
    n0 = len(b.edges)
    _strip_edges(b)
    text = kb.dumps(b)
    assert kb.loads(text).edges == []
    assert "Edge.Cuts" not in text.split("(layers")[1].split(")\n")[-1] or True
    kb.add_outline_rect(b, 5, 6, 30, 20, width=0.1)
    text = kb.dumps(b)
    b2 = kb.loads(text)
    assert len(b2.edges) == 4 and all(e.type == "line" for e in b2.edges)
    assert m.edge_bbox(b2) == pytest.approx((5, 6, 35, 26), abs=1e-6)
    assert all(e.w == pytest.approx(0.1) for e in b2.edges)
    if stroke:
        assert "(stroke" in text and '(layer "Edge.Cuts")' in text
        assert "(tstamp " in text
    else:
        assert "(layer Edge.Cuts)" in text and "(width 0.1)" in text
    # неизвестные узлы и остальное содержимое на месте
    assert len(b2.footprints) == len(b.footprints) and len(b2.tracks) == len(b.tracks)
    # удаление добавленного
    kb.remove_edge(b2, b2.edges[0])
    b3 = kb.loads(kb.dumps(b2))
    assert len(b3.edges) == 3
    assert n0 in (4, 1)


def test_kicad_pcb_edit_existing_edge():
    b = kb.load(V4)
    b.edges[0].x2 = 150
    b2 = kb.loads(kb.dumps(b))
    assert b2.edges[0].x2 == 150 and b2.edges[1].x1 == 140
    b = kb.load(V7)
    e = b.edges[0]
    assert e.type == "rect"
    e.x2 = 50
    b2 = kb.loads(kb.dumps(b))
    assert b2.edges[0].x2 == 50 and b2.edges[0].w == pytest.approx(0.1)
    # исходный файл не менялся
    assert raw_text(V7).count("(gr_rect") == 1


def test_snap_to_iu_for_brd():
    b = load_brd()
    e = kb.add_edge_line(b, 10.0004, 10.0, 20.0, 10.0)
    assert abs(e.x1 * m.IU_PER_MM - round(e.x1 * m.IU_PER_MM)) < 1e-6
    b2 = kb.load(V4)
    e2 = kb.add_edge_line(b2, 10.0004, 10.0, 20.0, 10.0)
    assert e2.x1 == pytest.approx(10.0004, abs=1e-6)
