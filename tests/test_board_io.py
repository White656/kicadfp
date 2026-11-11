"""Чтение/запись плат: round-trip, правка -> запись -> повторное чтение."""

from __future__ import annotations

import pytest

from kicadfp import board as kb
from kicadfp import sexpr

from ._board_helpers import (ALL_BOARDS, BRD, EXTRA_BOARDS, V4, V7, load_brd, raw_text)


@pytest.mark.parametrize("path", ALL_BOARDS, ids=lambda p: p.name)
def test_roundtrip_identity(path, tmp_path):
    raw = raw_text(path)
    b = kb.load(path)
    assert kb.dumps(b) == raw
    out = tmp_path / path.name
    kb.save(b, out)
    assert out.read_bytes() == path.read_bytes()
    assert kb.detect_format(raw) == b.format


def test_brd_crlf_preserved():
    raw = raw_text(BRD)
    assert "\r\n" in raw
    out = kb.dumps(load_brd())
    assert out.count("\r\n") == raw.count("\r\n") and "\n" not in out.replace("\r\n", "")


@pytest.mark.parametrize("path", sorted(EXTRA_BOARDS.glob("*")) if EXTRA_BOARDS.is_dir() else [],
                         ids=lambda p: p.name)
def test_roundtrip_real_world_boards(path):
    """Реальные платы KiCad (если лежат в .cache): запись без изменений идентична."""
    if path.suffix not in (".brd", ".kicad_pcb"):
        pytest.skip("не плата")
    raw = raw_text(path)
    assert kb.dumps(kb.loads(raw)) == raw


@pytest.mark.parametrize("path", [V4, V7], ids=lambda p: p.name)
def test_kicad_tree_is_lossless(path):
    """Дерево S-выражений не теряет данных: Prettify-вывод равен исходному дереву."""
    root = sexpr.parse(raw_text(path))
    again = sexpr.parse(sexpr.dumps(root, style="kicad8"))
    assert sexpr.equal(root, again)
    # и через модель: правка и откат дают то же дерево
    b = kb.load(path)
    fp = b.footprints[0]
    fp.x += 1
    changed = kb.dumps(b)
    assert changed != raw_text(path)
    fp.x -= 1
    assert kb.dumps(b) == raw_text(path)


def test_model_counts():
    b = load_brd()
    assert [fp.ref for fp in b.footprints] == ["X1", "DD1", "R1"]
    assert b.footprint("X1").locked and not b.footprint("DD1").locked
    assert len(b.edges) == 4 and not b.tracks and not b.vias
    assert [c.name for c in b.classes] == ["Default", "Power"]
    assert b.net_name(4) == "GND" and b.net_code("Vcc") == 10
    pad = b.footprint("DD1").pads[4]
    assert pad.num == "5" and pad.net == 8
    v4 = kb.load(V4)
    assert [fp.ref for fp in v4.footprints] == ["R1", "X1"] and v4.footprints[1].locked
    assert v4.footprints[1].pads[3].layers == ["F"] and v4.footprints[1].pads[3].mask == ["F"]
    v7 = kb.load(V7)
    assert v7.version == 20221018 and len(v7.tracks) == 1 and v7.tracks[0].layer == "B"
    assert v7.footprints[0].pads[0].net == 1 and v7.net_name(2) == "/A"
    assert v7.edges[0].type == "rect"


def test_brd_edit_roundtrip():
    raw = raw_text(BRD)
    b = load_brd()
    r1, dd1, x1 = b.footprint("R1"), b.footprint("DD1"), b.footprint("X1")
    r1.x += 3.0
    r1.rotate(90)
    dd1.y -= 1.27
    x1.locked = False
    b.classes[1].width = 0.9
    out = kb.dumps(b)
    assert out != raw
    b2 = kb.loads(out)
    r2 = b2.footprint("R1")
    assert abs(r2.x - r1.x) < 0.002 and r2.rot == 90 and all(p.rot == 90 for p in r2.pads)
    assert all(t.rot == 90 for t in r2.texts)
    assert abs(b2.footprint("DD1").y - dd1.y) < 0.002
    assert not b2.footprint("X1").locked
    assert abs(b2.classes[1].width - 0.9) < 0.0013
    # менялись только ожидаемые строки
    diff = [(a, c) for a, c in zip(raw.split("\r\n"), out.split("\r\n")) if a != c]
    assert len(diff) <= 12
    assert all(a.split()[0] == c.split()[0] for a, c in diff)


def test_brd_tracks_and_vias_roundtrip():
    b = load_brd()
    b.tracks.append(kb.Track(60.0, 70.0, 65.0, 70.0, 0.5, "F", 1))
    b.tracks.append(kb.Track(60.0, 71.0, 65.0, 71.0, 0.5, "B", 2))
    b.vias.append(kb.Via(65.0, 70.0, 1.0, 0.5, 1))
    out = kb.dumps(b)
    assert "Ntrack 3" in out
    b2 = kb.loads(out)
    assert len(b2.tracks) == 2 and len(b2.vias) == 1
    assert (b2.tracks[1].layer, b2.tracks[1].net) == ("B", 2)
    assert abs(b2.vias[0].dia - 1.0) < 0.0013
    # изменение существующей дорожки: ширина
    b2.tracks[0].w = 0.9
    b3 = kb.loads(kb.dumps(b2))
    assert abs(b3.tracks[0].w - 0.9) < 0.0013 and abs(b3.tracks[1].w - 0.5) < 0.0013
    # без изменений - идентично
    assert kb.dumps(b3) == kb.dumps(kb.loads(kb.dumps(b3)))


@pytest.mark.parametrize("path", [V4, V7], ids=lambda p: p.name)
def test_kicad_edit_roundtrip(path):
    raw = raw_text(path)
    b = kb.load(path)
    a, c = b.footprints
    a.x += 2.5
    a.rotate(90)
    c.locked = not c.locked
    b.tracks.append(kb.Track(1, 2, 3, 4, 0.25, "F", 1))
    b.vias.append(kb.Via(5, 5, 0.9, 0.5, 1))
    out = kb.dumps(b)
    b2 = kb.loads(out)
    assert abs(b2.footprints[0].x - a.x) < 1e-6 and b2.footprints[0].rot == a.rot
    assert all(p.rot == a.pads[i].rot for i, p in enumerate(b2.footprints[0].pads))
    assert b2.footprints[1].locked == c.locked
    assert len(b2.tracks) == len(b.tracks) and len(b2.vias) == 1
    assert b2.tracks[-1].layer == "F" and b2.tracks[-1].net == 1
    # неизвестные узлы и теги на месте: вычитаем из результата новые элементы - остальное то же
    r0 = sexpr.parse(raw)
    r1 = sexpr.parse(out)
    names0 = [n.name for n in r0.nodes()]
    names1 = [n.name for n in r1.nodes()]
    for n in set(names0):
        assert names1.count(n) >= names0.count(n)
    assert r1.find("general") is not None or path == V7


def test_kicad_text_unlocked_flag_kept():
    raw = raw_text(V7).replace('(property "Reference" "R1" (at 0 -2 180)', '(property "Reference" "R1" (at 0 -2 180 unlocked)')
    raw = raw.replace('(fp_text reference "R1" (at 0 -2 180)', '(fp_text reference "R1" (at 0 -2 unlocked)')
    b = kb.loads(raw)
    b.footprints[0].rotate(90)
    out = kb.dumps(b)
    assert "(at 0 -2 270 unlocked)" in out
    assert "(at 0 -2 90 unlocked)" in out
    b.footprints[0].rotate(-90)
    b.footprints[0].texts[0].rot = 0
    out2 = kb.dumps(b)
    assert "(at 0 -2 unlocked)" in out2 or "(at 0 -2 0 unlocked)" in out2


def test_kicad_locked_forms():
    b = kb.loads(raw_text(V7))
    b.footprints[0].locked = True
    out = kb.dumps(b)
    assert '(footprint "Resistor_THT:R_Axial" locked' in out.replace("\n", " ").replace("\t", " ").replace("  ", " ") or "locked" in out
    assert kb.loads(out).footprints[0].locked
    b.footprints[0].locked = False
    assert not kb.loads(kb.dumps(b)).footprints[0].locked


def test_named_nets_kicad9_style():
    """KiCad 9/10: цепи указываются именем, верхнеуровневых (net N "...") нет."""
    text = ('(kicad_pcb (version 20241229) (generator "pcbnew")\n'
            '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
            '  (footprint "X:P" (layer "F.Cu") (uuid "a") (at 10 10)\n'
            '    (property "Reference" "P1" (at 0 0) (layer "F.SilkS") (effects (font (size 1 1))))\n'
            '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net "VCC") (uuid "b")))\n'
            '  (footprint "X:P" (layer "F.Cu") (uuid "c") (at 20 10)\n'
            '    (property "Reference" "P2" (at 0 0) (layer "F.SilkS") (effects (font (size 1 1))))\n'
            '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net "VCC") (uuid "d")))\n'
            ')\n')
    b = kb.loads(text)
    assert b.net_name(b.footprints[0].pads[0].net) == "VCC"
    assert len(kb.ratsnest(b)[0]) == 1
    kb.autoroute(b)
    out = kb.dumps(b)
    assert '(net "VCC")' in out and "(net 1)" not in out
    b2 = kb.loads(out)
    assert len(b2.tracks) >= 1 and all(b2.net_name(t.net) == "VCC" for t in b2.tracks)
    assert len(kb.ratsnest(b2)[0]) == 0


def test_board_copy_is_independent():
    b = load_brd()
    snap = b.copy()
    b.footprint("R1").x += 10
    b.tracks.append(kb.Track(0, 0, 1, 1, 0.3, "F", 1))
    b.edges.pop()
    assert len(snap.tracks) == 0 and len(snap.edges) == 4
    assert snap.footprint("R1").x != b.footprint("R1").x
    assert kb.dumps(snap) == raw_text(BRD)
    assert snap.meta is b.meta  # данные файла общие


def test_unknown_format():
    with pytest.raises(kb.BoardFormatError):
        kb.loads("hello")
    with pytest.raises(ValueError):
        kb.loads("(kicad_pcb (version 4")


def test_new_zero_length_tracks_are_not_written():
    b = load_brd()
    b.tracks.append(kb.Track(60.0, 70.0, 60.0001, 70.0, 0.5, "F", 1))      # < 1 IU: выродится в точку
    b.tracks.append(kb.Track(60.0, 71.0, 65.0, 71.0, 0.5, "F", 1))
    b2 = kb.loads(kb.dumps(b))
    assert len(b2.tracks) == 1
    k = kb.load(V4)
    k.tracks.append(kb.Track(1, 1, 1, 1, 0.25, "F", 1))
    assert len(kb.loads(kb.dumps(k)).tracks) == 0
