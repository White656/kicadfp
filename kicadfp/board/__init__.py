"""Платы KiCad (этап 2): модель, чтение/запись, связность, DRC, автотрассировка, Gerber.

Публичный API (ядро — только стандартная библиотека; мм и градусы, система координат KiCad)::

    load(path) / loads(text) -> Board          save(board, path) / dumps(board) -> str
    ratsnest(board) -> (list[RatEdge], n)      drc(board, include_unrouted=True) -> list[DrcError]
    autoroute(board, skip_classes=(), net=None, res=0.25, via_cost=12.0) -> AutorouteResult
    route_connection(board, edge, ...) -> RouteResult | None
    export_gerbers(board, out_dir, basename, mask_margin=None, tent_vias=True) -> list[str]
    gerber_layer(board, layer, ...) -> str     excellon_drill(board) -> str
    move_all_outside(board) / autoplace(board, grid=1.25, spacing=1.0) -> list[BoardFootprint]
    connection_matrix(board, lam=0, ...) -> ConnMatrix       ConnPlacer(board, rule=...).step()/run()
    conn_autoplace(board, rule='relative', ...) -> PlacementResult   (размещение по связности)
    reverse_place(board, matrix=None, ...) -> ReverseResult   reverse_assign(c, d)   (обратное, 3.4)
    add_edge_line / add_outline_rect / remove_edge     (контур Edge.Cuts)

Модель — dataclass'ы :mod:`kicadfp.board.model` (``Board.copy()`` — копия для отмены действий).
"""

from .io import load, loads, save, dumps, detect_format, BoardFormatError  # noqa: F401
from .model import *  # noqa: F401,F403
from .connectivity import ratsnest, copper_items, RatEdge, Anchor, CopperItem  # noqa: F401
from .drc import drc, DrcError  # noqa: F401
from .autoroute import autoroute, route_connection, AutorouteResult, RouteResult  # noqa: F401
from .gerber import export_gerbers, gerber_layer, excellon_drill  # noqa: F401
from .placement import move_all_outside, autoplace  # noqa: F401
from .conn_placement import (RULES, ConnMatrix, ConnPlacer, PlacementResult, StepRecord,  # noqa: F401
                             connection_matrix, conn_autoplace, protocol_csv, protocol_markdown)
from .reverse_placement import ReverseResult, ReverseRow, reverse_assign, reverse_place  # noqa: F401
from .outline import add_edge_line, add_outline_rect, remove_edge  # noqa: F401
