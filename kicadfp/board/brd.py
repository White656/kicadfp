"""Чтение и запись плат старого формата pcbnew-2011 (``PCBNEW-BOARD Version 1``, ``.brd``).

Порт ``parseBrd``/``writeBrd`` из JS-редактора. Плата читается в модель
(:class:`~kicadfp.board.model.Board`), но исходный текст построчно хранится в ``board.meta``:
запись заменяет только изменённые строки, поэтому

* не изменённая плата записывается **байт в байт** (включая CRLF);
* неизвестные секции (``$ZONE``, ``$TEXTPCB``, ``$SHAPE3D`` …) сохраняются как есть;
* новые и удалённые элементы контура (``$DRAWSEGMENT`` слоя 28) вставляются/убираются с
  обновлением ``Ndraw``; число дорожек ``Ntrack`` пересчитывается.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

from .model import (IU_PER_MM, Board, BoardFootprint, BoardPad, EdgeItem, FpGraphic, FpText,
                    Handle, Net, NetClass, Track, Via)

__all__ = ["parse_brd", "write_brd", "BrdError"]


class BrdError(ValueError):
    """Файл не является платой pcbnew (``.brd``) или повреждён."""


_LEG_LAYER = {15: "F", 0: "B"}
_LEG_SILK = {21: "F", 20: "B"}


def mm(iu_: float) -> float:
    return iu_ / IU_PER_MM


def iu(v: float) -> int:
    return int(math.floor(v * IU_PER_MM + 0.5))


def _deci(rot: float) -> int:
    return int(math.floor(rot * 10 + 0.5)) % 3600


def _unq(s: str) -> str:
    s = s.strip()
    if s[:1] == '"':
        s = s[1:]
        i = s.rfind('"')
        if i >= 0:
            s = s[:i]
        return s.replace('\\"', '"').replace("\\\\", "\\")
    return s


@dataclass
class _Meta:
    """Исходные данные файла (хранятся в ``board.meta``)."""

    lines: list[str]
    eol: str
    ntrack_line: Optional[int] = None
    ndraw_line: Optional[int] = None
    draw_total: int = 0                    # все $DRAWSEGMENT файла (любых слоёв)
    track_start: Optional[int] = None      # индекс строки «$TRACK»
    track_end: Optional[int] = None        # индекс строки «$EndTRACK»
    insert_at: int = 0                     # куда вставлять новые блоки (до $TRACK/$ZONE/$EndBOARD)
    edge_blocks: list[tuple[int, int]] = field(default_factory=list)  # (первая, последняя) строка
    orig_tracks: list[str] = field(default_factory=list)


_RE_PAD_SH = re.compile(r'^Sh\s+"([^"]*)"\s+(\S)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)')
_RE_TEXT = re.compile(r'^T(\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(\S)\s+(\S)\s+(\d+)\s*(.*)$')
_RE_NA = re.compile(r"^Na\s+(-?\d+)\s+(.*)$")


def parse_brd(text: str) -> Board:
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = re.split(r"\r?\n", text)
    if not re.match(r"^PCBNEW-BOARD", lines[0]):
        raise BrdError("это не файл платы pcbnew (.brd)")
    B = Board(format="brd")
    meta = _Meta(lines=lines, eol=eol)
    B.meta = Handle(meta)
    n = len(lines)
    i = 0
    seq = 0
    insert_at: Optional[int] = None
    while i < n:
        line = lines[i]
        if line.startswith("Ntrack "):
            meta.ntrack_line = i
        elif line.startswith("Ndraw "):
            meta.ndraw_line = i
        elif line.startswith("Pad2MaskClearance "):
            try:
                B.mask_margin = mm(int(line.split()[1]))
            except (IndexError, ValueError):
                pass
        if line == "$EQUIPOT":
            i += 1
            while i < n and lines[i] != "$EndEQUIPOT":
                m = _RE_NA.match(lines[i])
                if m:
                    code, name = int(m.group(1)), _unq(m.group(2))
                    if code != 0:
                        B.nets.append(Net(code, name))
                i += 1
        elif line == "$NCLASS":
            c = NetClass(name="", desc="", clearance=0.254, width=0.254, via_dia=1.016, via_drill=0.508)
            ln: dict[str, int] = {}
            i += 1
            while i < n and lines[i] != "$EndNCLASS":
                m = re.match(r"^(\S+)\s*(.*)$", lines[i])
                if m:
                    k, v = m.group(1), m.group(2)
                    if k == "Name":
                        c.name = _unq(v)
                    elif k == "Desc":
                        c.desc = _unq(v)
                    elif k == "AddNet":
                        c.nets.append(_unq(v))
                    elif k == "Clearance":
                        c.clearance = mm(int(v)); ln["clearance"] = i
                    elif k == "TrackWidth":
                        c.width = mm(int(v)); ln["width"] = i
                    elif k == "ViaDia":
                        c.via_dia = mm(int(v)); ln["via_dia"] = i
                    elif k == "ViaDrill":
                        c.via_drill = mm(int(v)); ln["via_drill"] = i
                i += 1
            c.src = Handle(ln)
            B.classes.append(c)
        elif line.startswith("$MODULE"):
            i = _parse_module(lines, i, B)
        elif line == "$DRAWSEGMENT":
            start = i
            po = de = None
            i += 1
            while i < n and lines[i] != "$EndDRAWSEGMENT":
                t = lines[i].split()
                if t and t[0] == "Po":
                    po = ([int(x) for x in t[1:]], i)
                elif t and t[0] == "De":
                    de = ([int(x) for x in t[1:]], i)
                i += 1
            meta.draw_total += 1
            if po and de and de[0][0] == 28:
                p, pi = po
                d = de[0]
                e = EdgeItem(x1=mm(p[1]), y1=mm(p[2]), x2=mm(p[3]), y2=mm(p[4]), w=mm(p[5]))
                if p[0] == 2:
                    e.type, e.angle = "arc", d[2] / 10
                elif p[0] == 3:
                    e.type = "circle"
                else:
                    e.type = "line"
                e.src = Handle({"start": start, "end": i, "po": pi})
                meta.edge_blocks.append((start, i))
                B.edges.append(e)
        elif line == "$TRACK":
            meta.track_start = i
            i += 1
            while i < n and lines[i] != "$EndTRACK":
                p = lines[i].split()[1:]
                d = (lines[i + 1] if i + 1 < n else "").split()
                try:
                    pv = [int(x) for x in p]
                    layer, typ, net = int(d[1]), int(d[2]), int(d[3])
                except (ValueError, IndexError):
                    i += 2
                    continue
                src = Handle({"po": i, "seq": seq, "raw": (lines[i], lines[i + 1])})
                seq += 1
                if typ == 1:
                    B.vias.append(Via(x=mm(pv[1]), y=mm(pv[2]), dia=mm(pv[5]),
                                      drill=mm(pv[6]) if pv[6] > 0 else 0.0, net=net, src=src))
                else:
                    B.tracks.append(Track(x1=mm(pv[1]), y1=mm(pv[2]), x2=mm(pv[3]), y2=mm(pv[4]), w=mm(pv[5]),
                                          layer=_LEG_LAYER.get(layer, "X%d" % layer), net=net, src=src))
                i += 2
            meta.track_end = i
        if insert_at is None and (lines[i] if i < n else "") in ("$TRACK", "$ZONE", "$EndBOARD"):
            insert_at = i
        i += 1
    if insert_at is None:
        insert_at = n - 1 if lines and lines[-1] == "" else n
    meta.insert_at = meta.track_start if meta.track_start is not None else insert_at
    if meta.track_start is not None and meta.track_end is not None:
        meta.orig_tracks = lines[meta.track_start + 1:meta.track_end]
    if not B.classes:
        B.classes.append(NetClass("Default", "", 0.254, 0.254, 1.143, 0.635, [], Handle({})))
    return B


def _parse_module(lines: list[str], i: int, B: Board) -> int:
    n = len(lines)
    line = lines[i]
    fp = BoardFootprint(lib=line[8:].strip())
    po_seen = False
    pad: Optional[BoardPad] = None
    i += 1
    while i < n and not lines[i].startswith("$EndMODULE"):
        s = lines[i]
        t = s.split()
        if s == "$PAD":
            pad = BoardPad(num="", shape="circle", kind="thru", layers=[], mask=[], src=Handle({}))
            i += 1
            continue
        if s == "$EndPAD":
            if pad is not None:
                fp.pads.append(pad)
            pad = None
            i += 1
            continue
        if s == "$SHAPE3D":
            while i < n and lines[i] != "$EndSHAPE3D":
                i += 1
            i += 1
            continue
        if pad is not None:
            if t and t[0] == "Sh":
                m = _RE_PAD_SH.match(s)
                if m:
                    pad.num = m.group(1)
                    pad.shape = {"C": "circle", "R": "rect", "O": "oval", "T": "trapezoid"}.get(m.group(2), "rect")
                    pad.sx, pad.sy = mm(int(m.group(3))), mm(int(m.group(4)))
                    pad.rot = int(m.group(7)) / 10
                    pad.src.v["sh"] = i
                    pad.src.v["rot"] = int(m.group(7)) % 3600
            elif t and t[0] == "Dr":
                pad.drill = mm(int(t[1]))
                pad.drill_y = mm(int(t[6])) if len(t) > 6 and t[4] == "O" else pad.drill
            elif t and t[0] == "At":
                mask = int(t[3], 16) if len(t) > 3 else 0
                pad.kind = {"SMD": "smd", "HOLE": "hole", "CONN": "smd"}.get(t[1], "thru")
                pad.layers = []
                if mask & 0x8000:
                    pad.layers.append("F")
                if mask & 1:
                    pad.layers.append("B")
                pad.mask = []
                if mask & 0x800000:
                    pad.mask.append("F")
                if mask & 0x400000:
                    pad.mask.append("B")
            elif t and t[0] == "Ne":
                pad.net = int(t[1])
                pad.net_name = _unq(re.sub(r"^Ne\s+-?\d+\s*", "", s))
            elif t and t[0] == "Po":
                pad.lx, pad.ly = mm(int(t[1])), mm(int(t[2]))
            i += 1
            continue
        if t and t[0] == "Po" and not po_seen:
            po_seen = True
            fp.x, fp.y, fp.rot = mm(int(t[1])), mm(int(t[2])), int(t[3]) / 10
            fp.side = "B" if int(t[4]) == 0 else "F"
            fp.locked = (t[7] if len(t) > 7 else "~")[:1] == "F"
            fp.src = Handle({"po": i})
        elif t and re.match(r"^T\d+$", t[0]):
            m = _RE_TEXT.match(s)
            if m:
                rest = m.group(11).strip()
                if re.match(r'^[NI](?=\s|")', rest):
                    rest = rest[1:].strip()
                tx = FpText(kind=int(m.group(1)), lx=mm(int(m.group(2))), ly=mm(int(m.group(3))),
                            size=mm(int(m.group(4))), rot=int(m.group(6)) / 10, hidden=m.group(9) == "I",
                            layer=_LEG_SILK.get(int(m.group(10)), "F"), text=_unq(rest),
                            src=Handle({"line": i, "rot": int(m.group(6)) % 3600}))
                if tx.kind == 0:
                    fp.ref = tx.text
                elif tx.kind == 1:
                    fp.value = tx.text
                fp.texts.append(tx)
        elif t and t[0] in ("DS", "DC", "DA"):
            try:
                v = [int(x) for x in t[1:]]
                if t[0] == "DS":
                    ly = v[5]
                    fp.gfx.append(FpGraphic("line", mm(v[0]), mm(v[1]), mm(v[2]), mm(v[3]), 0.0, [], mm(v[4]),
                                            _LEG_SILK.get(ly, "F"), "", ly not in _LEG_SILK))
                elif t[0] == "DC":
                    ly = v[5]
                    fp.gfx.append(FpGraphic("circle", mm(v[0]), mm(v[1]), mm(v[2]), mm(v[3]), 0.0, [], mm(v[4]),
                                            _LEG_SILK.get(ly, "F"), "", ly not in _LEG_SILK))
                else:
                    ly = v[6]
                    fp.gfx.append(FpGraphic("arc", mm(v[0]), mm(v[1]), mm(v[2]), mm(v[3]), v[4] / 10, [], mm(v[5]),
                                            _LEG_SILK.get(ly, "F"), "", ly not in _LEG_SILK))
            except (ValueError, IndexError):
                pass
        i += 1
    if fp.src is None:
        fp.src = Handle({})
    B.footprints.append(fp)
    return i


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------

def _layer_code(layer: str) -> int:
    if layer == "F":
        return 15
    if layer == "B":
        return 0
    try:
        return int(str(layer)[1:])
    except ValueError:
        return 15


def _patch_track_lines(raw: tuple[str, str], t: Track) -> list[str]:
    po, de = raw[0].split(" "), raw[1].split(" ")
    want_po = {2: iu(t.x1), 3: iu(t.y1), 4: iu(t.x2), 5: iu(t.y2), 6: iu(t.w)}
    if len(po) < 7 or len(de) < 4:
        return list(_new_track_lines(t))
    for k, v in want_po.items():
        if int(po[k]) != v:
            po[k] = str(v)
    if int(de[1]) != _layer_code(t.layer):
        de[1] = str(_layer_code(t.layer))
    if int(de[3]) != t.net:
        de[3] = str(t.net)
    return [" ".join(po), " ".join(de)]


def _new_track_lines(t: Track) -> tuple[str, str]:
    return (f"Po 0 {iu(t.x1)} {iu(t.y1)} {iu(t.x2)} {iu(t.y2)} {iu(t.w)} -1",
            f"De {_layer_code(t.layer)} 0 {t.net} 0 0")


def _patch_via_lines(raw: tuple[str, str], v: Via) -> list[str]:
    po, de = raw[0].split(" "), raw[1].split(" ")
    if len(po) < 8 or len(de) < 4:
        return list(_new_via_lines(v))
    drill = iu(v.drill) if v.drill else -1
    want = {2: iu(v.x), 3: iu(v.y), 4: iu(v.x), 5: iu(v.y), 6: iu(v.dia), 7: drill}
    for k, val in want.items():
        # «по умолчанию» (-1/0) считается совпадающим с drill == 0
        cur = int(po[k])
        if k == 7 and v.drill == 0 and cur <= 0:
            continue
        if cur != val:
            po[k] = str(val)
    if int(de[3]) != v.net:
        de[3] = str(v.net)
    return [" ".join(po), " ".join(de)]


def _new_via_lines(v: Via) -> tuple[str, str]:
    return (f"Po 3 {iu(v.x)} {iu(v.y)} {iu(v.x)} {iu(v.y)} {iu(v.dia)} {iu(v.drill) if v.drill else -1}",
            f"De 15 1 {v.net} 0 0")


def write_brd(B: Board) -> str:
    """Текст ``.brd``: исходные строки с точечными заменами."""
    meta: _Meta = B.meta.v
    lines = meta.lines
    patch: dict[int, str] = {}
    delete: set[int] = set()
    insert: dict[int, list[str]] = {}

    for fp in B.footprints:
        h = fp.src.v if fp.src else {}
        if "po" in h:
            t = lines[h["po"]].split(" ")
            if len(t) > 4:
                want = {1: iu(fp.x), 2: iu(fp.y), 3: _deci(fp.rot)}
                for k, v in want.items():
                    if int(t[k]) != v:
                        t[k] = str(v)
                if len(t) > 7 and t[7]:
                    first = "F" if fp.locked else "~"
                    if t[7][0] != first:
                        t[7] = first + t[7][1:]
                patch[h["po"]] = " ".join(t)
        for p in fp.pads:
            ph = p.src.v if p.src else {}
            if "sh" in ph and ph["rot"] != _deci(p.rot):
                patch[ph["sh"]] = re.sub(r"-?\d+\s*$", str(_deci(p.rot)), lines[ph["sh"]])
        for tx in fp.texts:
            th = tx.src.v if tx.src else {}
            if "line" in th and th["rot"] != _deci(tx.rot):
                patch[th["line"]] = re.sub(r"^(T\d+\s+-?\d+\s+-?\d+\s+-?\d+\s+-?\d+\s+)(-?\d+)",
                                           lambda m: m.group(1) + str(_deci(tx.rot)), lines[th["line"]])
    for c in B.classes:
        ln = c.src.v if c.src else {}
        for key, name, val in (("clearance", "Clearance", c.clearance), ("width", "TrackWidth", c.width),
                               ("via_dia", "ViaDia", c.via_dia), ("via_drill", "ViaDrill", c.via_drill)):
            if key in ln:
                cur = lines[ln[key]].split()
                if len(cur) < 2 or int(cur[1]) != iu(val):
                    patch[ln[key]] = f"{name} {iu(val)}"

    # контур
    present = set()
    new_blocks: list[str] = []
    for e in B.edges:
        h = e.src.v if e.src else None
        if h and "start" in h:
            present.add(h["start"])
            po = lines[h["po"]].split(" ")
            if len(po) >= 7 and e.type in ("line", "arc", "circle"):
                want = {2: iu(e.x1), 3: iu(e.y1), 4: iu(e.x2), 5: iu(e.y2), 6: iu(e.w)}
                for k, v in want.items():
                    if int(po[k]) != v:
                        po[k] = str(v)
                patch[h["po"]] = " ".join(po)
        else:
            shape = {"arc": 2, "circle": 3}.get(e.type, 0)
            if e.type in ("line", "arc", "circle"):
                new_blocks += ["$DRAWSEGMENT",
                               f"Po {shape} {iu(e.x1)} {iu(e.y1)} {iu(e.x2)} {iu(e.y2)} {iu(e.w)}",
                               f"De 28 0 {int(round(e.angle * 10)) if e.type == 'arc' else 0} 0 0",
                               "$EndDRAWSEGMENT"]
    n_new = len(new_blocks) // 4
    removed = 0
    for start, end in meta.edge_blocks:
        if start not in present:
            removed += 1
            delete.update(range(start, end + 1))

    # дорожки и переходы (в исходном порядке, затем новые)
    items = [(t.src.v["seq"] if t.src and "seq" in t.src.v else 10 ** 9 + k, 0, t) for k, t in enumerate(B.tracks)]
    items += [(v.src.v["seq"] if v.src and "seq" in v.src.v else 10 ** 9 + 10 ** 6 + k, 1, v) for k, v in enumerate(B.vias)]
    items.sort(key=lambda x: x[0])
    tl: list[str] = []
    kept = []
    for it in items:
        _, kind, o = it
        # новые отрезки, выродившиеся в точку после округления к IU, не пишем
        if kind == 0 and o.src is None and (iu(o.x1), iu(o.y1)) == (iu(o.x2), iu(o.y2)):
            continue
        kept.append(it)
    items = kept
    for _, kind, o in items:
        raw = o.src.v.get("raw") if o.src else None
        if kind == 0:
            tl += _patch_track_lines(raw, o) if raw else list(_new_track_lines(o))
        else:
            tl += _patch_via_lines(raw, o) if raw else list(_new_via_lines(o))
    ntrack = len(items)

    if meta.ntrack_line is not None:
        want = f"Ntrack {ntrack}"
        if lines[meta.ntrack_line] != want:
            patch[meta.ntrack_line] = want
    if meta.ndraw_line is not None and (n_new or removed):
        patch[meta.ndraw_line] = f"Ndraw {meta.draw_total - removed + n_new}"

    inserts_at_draw = list(new_blocks)
    if meta.track_start is not None and meta.track_end is not None:
        if tl != meta.orig_tracks:
            delete.update(range(meta.track_start + 1, meta.track_end))
            insert[meta.track_end] = tl
    elif tl:
        inserts_at_draw += ["$TRACK"] + tl + ["$EndTRACK"]
    if inserts_at_draw:
        insert.setdefault(meta.insert_at, [])
        insert[meta.insert_at] = inserts_at_draw + insert[meta.insert_at]

    out: list[str] = []
    for idx, ln in enumerate(lines):
        if idx in insert:
            out.extend(insert[idx])
        if idx in delete:
            continue
        out.append(patch.get(idx, ln))
    if len(lines) in insert:
        out.extend(insert[len(lines)])
    return meta.eol.join(out)
