"""Чтение и запись плат: :func:`load`, :func:`loads`, :func:`save`, :func:`dumps`.

Формат определяется по содержимому: ``PCBNEW-BOARD`` — старый ``.brd`` (pcbnew-2011),
``(kicad_pcb`` — S-выражение KiCad 4–10.
"""

from __future__ import annotations

import os
import tempfile
from os import PathLike
from pathlib import Path

from .brd import BrdError, parse_brd, write_brd
from .kicad_pcb import KicadPcbError, parse_kicad_pcb, write_kicad_pcb
from .model import Board

__all__ = ["load", "loads", "save", "dumps", "detect_format", "BoardFormatError"]


class BoardFormatError(ValueError):
    """Неизвестный формат файла платы."""


def detect_format(text: str) -> str:
    """``'brd'`` или ``'kicad_pcb'`` (иначе :class:`BoardFormatError`)."""
    head = text.lstrip("﻿ \t\r\n")
    if head.startswith("PCBNEW-BOARD"):
        return "brd"
    if head.startswith("(kicad_pcb"):
        return "kicad_pcb"
    raise BoardFormatError("Неизвестный формат: ожидается .brd (PCBNEW-BOARD) или .kicad_pcb")


def loads(text: str) -> Board:
    text = text.lstrip("﻿")
    fmt = detect_format(text)
    return parse_brd(text) if fmt == "brd" else parse_kicad_pcb(text)


def load(path: str | PathLike) -> Board:
    data = Path(path).read_bytes()
    return loads(data.decode("utf-8", "surrogateescape"))


def dumps(board: Board) -> str:
    return write_brd(board) if board.format == "brd" else write_kicad_pcb(board)


def save(board: Board, path: str | PathLike) -> None:
    """Атомарная запись (временный файл рядом, ``os.replace``); переводы строк — как в исходнике."""
    path = Path(path)
    data = dumps(board).encode("utf-8", "surrogateescape")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent or "."))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
