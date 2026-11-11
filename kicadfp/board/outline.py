"""Контур платы (слой Edge.Cuts): добавление и удаление элементов."""

from __future__ import annotations

from .model import Board, EdgeItem

__all__ = ["add_edge_line", "add_outline_rect", "remove_edge"]


def add_edge_line(board: Board, x1: float, y1: float, x2: float, y2: float, width: float = 0.15) -> EdgeItem:
    """Добавить отрезок контура; координаты привязываются к шагу файла (1 IU для ``.brd``)."""
    s = board.snap_value
    e = EdgeItem(type="line", x1=s(x1), y1=s(y1), x2=s(x2), y2=s(y2), w=s(width) if board.snap else width)
    board.edges.append(e)
    return e


def add_outline_rect(board: Board, x0: float, y0: float, w: float, h: float, width: float = 0.15) -> list[EdgeItem]:
    """Добавить прямоугольный контур (четыре отрезка) с углом ``(x0, y0)`` и размерами ``w``×``h``."""
    x1, y1 = x0 + w, y0 + h
    return [add_edge_line(board, x0, y0, x1, y0, width), add_edge_line(board, x1, y0, x1, y1, width),
            add_edge_line(board, x1, y1, x0, y1, width), add_edge_line(board, x0, y1, x0, y0, width)]


def remove_edge(board: Board, edge: EdgeItem) -> None:
    """Удалить элемент контура (по идентичности объекта); при записи он исчезает из файла."""
    for i, e in enumerate(board.edges):
        if e is edge:
            del board.edges[i]
            return
    raise ValueError("элемент контура не принадлежит плате")
