"""Общие помощники тестов модуля kicadfp.board."""

from __future__ import annotations

import re
from pathlib import Path

from kicadfp import board as kb
from kicadfp.board.model import IU_PER_MM

BOARDS = Path(__file__).parent / "fixtures" / "boards"
BRD = BOARDS / "346_8.brd"
V4 = BOARDS / "v4.kicad_pcb"
V7 = BOARDS / "v7.kicad_pcb"
ALL_BOARDS = [BRD, V4, V7]
EXTRA_BOARDS = Path(__file__).parent.parent / ".cache" / "board-work" / "dl"


def raw_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", "surrogateescape")


def load_brd() -> kb.Board:
    return kb.load(BRD)


def clearance_errors(board: kb.Board) -> list:
    """Нарушения DRC без неразведённых связей и без габаритов за контуром."""
    return [e for e in kb.drc(board, include_unrouted=False) if e.kind in ("clearance", "hole")]


def unrouted(board: kb.Board) -> int:
    return len(kb.ratsnest(board)[0])


def on_iu_grid(v: float) -> bool:
    return abs(v * IU_PER_MM - round(v * IU_PER_MM)) < 1e-6


def make_smd_board(pads: list[tuple[str, float, float, int]], with_outline: bool = True) -> kb.Board:
    """Небольшая плата в памяти: по одному корпусу с площадкой SMD 1×1 мм (имя, x, y, цепь)."""
    b = kb.Board(format="kicad_pcb", version=20221018)
    b.nets = [kb.Net(0, ""), kb.Net(1, "A"), kb.Net(2, "B")]
    b.classes = [kb.NetClass("Default", "", 0.2, 0.25, 0.8, 0.4, [])]
    for ref, x, y, net in pads:
        fp = kb.BoardFootprint(lib="T:P", ref=ref, x=x, y=y)
        fp.pads.append(kb.BoardPad(num="1", shape="rect", kind="smd", sx=1.0, sy=1.0, net=net,
                                   layers=["F"], mask=["F"]))
        b.footprints.append(fp)
    if with_outline:
        kb.add_outline_rect(b, 0, 0, 40, 30)
    return b


# ---------------------------------------------------------------------------
# Самопроверка Gerber / Excellon
# ---------------------------------------------------------------------------

_COORD = re.compile(r"^(X-?\d+)?(Y-?\d+)?D0([123])\*$")


def check_gerber(text: str) -> dict:
    """Разбор RS-274X: проверяет синтаксис и возвращает статистику."""
    lines = text.splitlines()
    assert lines[-1] == "M02*", "файл должен оканчиваться M02*"
    assert "%FSLAX46Y46*%" in lines and "%MOMM*%" in lines
    defined: dict[int, str] = {}
    used: set[int] = set()
    cur = None
    region = False
    n01 = n02 = n03 = 0
    for ln in lines:
        if ln.startswith("%ADD"):
            m = re.fullmatch(r"%ADD(\d+)([CRO]),([0-9.]+(?:X[0-9.]+)?)\*%", ln)
            assert m, f"плохое определение апертуры: {ln}"
            code = int(m.group(1))
            assert code >= 10 and code not in defined
            dims = [float(d) for d in m.group(3).split("X")]
            assert all(d > 0 for d in dims)
            assert (m.group(2) == "C") == (len(dims) == 1)
            defined[code] = m.group(2)
        elif ln.startswith("%"):
            assert ln.endswith("%")
        elif ln.startswith("G04"):
            assert ln.endswith("*")
        elif re.fullmatch(r"D(\d+)\*", ln):
            cur = int(ln[1:-1])
            assert cur in defined, f"D{cur} не определён"
            used.add(cur)
        elif ln in ("G01*", "M02*"):
            pass
        elif ln == "G36*":
            assert not region
            region = True
        elif ln == "G37*":
            assert region
            region = False
        else:
            m = _COORD.match(ln)
            assert m, f"непонятная строка Gerber: {ln!r}"
            op = m.group(3)
            if op == "1":
                n01 += 1
            elif op == "2":
                n02 += 1
            else:
                n03 += 1
            assert cur is not None or region, "операция без выбранной апертуры"
    assert not region
    return {"defined": defined, "used": used, "d01": n01, "d02": n02, "d03": n03}


def check_drill(text: str) -> dict:
    """Разбор Excellon: возвращает {'tools': {n: диаметр}, 'holes': {n: [(x, y)]}, 'slots': [...]}"""
    lines = text.splitlines()
    assert lines[0] == "M48" and lines[-1] == "M30" and lines[-2] == "T0"
    assert "METRIC,TZ" in lines
    end = lines.index("%")
    tools: dict[int, float] = {}
    for ln in lines[1:end]:
        m = re.fullmatch(r"T(\d+)C(\d+\.\d+)", ln)
        if m:
            tools[int(m.group(1))] = float(m.group(2))
    assert tools, "таблица инструментов пуста"
    assert lines[end + 1:end + 3] == ["G90", "G05"]
    holes: dict[int, list] = {}
    slots: list = []
    cur = None
    for ln in lines[end + 3:-2]:
        if ln == "M71" or ln == "G05":
            continue
        m = re.fullmatch(r"T(\d+)", ln)
        if m:
            cur = int(m.group(1))
            assert cur in tools, f"инструмент T{cur} не определён"
            continue
        m = re.fullmatch(r"X(-?\d+\.\d+)Y(-?\d+\.\d+)", ln)
        if m:
            assert cur is not None
            holes.setdefault(cur, []).append((float(m.group(1)), float(m.group(2))))
            continue
        m = re.fullmatch(r"X(-?\d+\.\d+)Y(-?\d+\.\d+)G85X(-?\d+\.\d+)Y(-?\d+\.\d+)", ln)
        assert m, f"непонятная строка сверловки: {ln!r}"
        slots.append((cur, (float(m.group(1)), float(m.group(2))), (float(m.group(3)), float(m.group(4)))))
    return {"tools": tools, "holes": holes, "slots": slots}
