"""Канва редактора плат: :class:`BoardCanvas` (``QWidget`` + ``QPainter``).

Порт интерфейса JS-редактора плат (``editor.src.html``): панорама средней/правой кнопкой,
масштаб колесом к курсору, сетка, слои (Front — красный, Back — зелёный, шелкография —
голубой, контур — жёлтый), площадки с поворотом и отверстиями, переходы, дорожки, связи,
маркеры DRC, выделение, рамка заблокированных корпусов, ручная трассировка и рисование
контура. Канва не владеет моделью: она читает и меняет плату документа
(:class:`~kicadfp.gui.board_document.BoardDocument`), перед изменением делая снимок для
отмены.

Инструменты (:attr:`BoardCanvas.tool`): ``'select'`` — выбор и перетаскивание корпусов;
``'route'`` — дорожка; ``'outline'`` — «Линия контура».

Ручная трассировка (как в JS): начать на площадке, конце дорожки или переходе с цепью;
щелчки — изломы (при включённом «45°» участок строится двумя отрезками, ``/`` или ``.``
меняет излом); щелчок по площадке/концу/переходу той же цепи завершает дорожку; площадка
другой цепи — отказ; ``V`` — переход на другой слой; ``Backspace`` — убрать сегмент;
``Esc``, двойной щелчок, правая кнопка — закончить.

Клавиши канвы: ``Esc``, ``Backspace``, ``/``, ``PgUp``/``PgDn``, ``Home`` обрабатываются
самой канвой; остальные команды (``R``, ``L``, ``Del``, ``V``, ``X``, ``S``) уходят
сигналом :attr:`BoardCanvas.command` — окно связывает их со своими действиями.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QKeyEvent, QMouseEvent, QPainter,
                           QPen, QPixmap, QPolygonF, QWheelEvent)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import board as kb
from ..board import model as bm
from .board_document import BoardDocument, Sel

__all__ = ["BoardCanvas", "GRID_STEPS", "COLORS", "RouteState", "PlacementOverlay", "HEAT_RAMP"]

#: Шаги сетки, мм (по умолчанию 1.25).
GRID_STEPS = (0.25, 0.5, 1.25, 2.5, 10.0, 1.27)
DEFAULT_GRID = 1.25
OUTLINE_GRID = 10.0
MIN_SCALE, MAX_SCALE = 0.5, 400.0
#: Отклонение от оси или от 45°, меньшее этого значения (мм), не даёт излома дорожки.
LEG_TOL = 0.05

COLORS = {
    "bg": "#0b0d10", "F": "#d83a3a", "B": "#3fae4f", "silk": "#3fd0d8", "edge": "#e6d33a",
    "rats": "#f2f2f2", "via": "#c9c9c9", "sel": "#ffffff", "warn": "#ff5c8a",
    "fab": "#7a7f8a", "text": "#8fb7bb", "nohole": "#555566", "grid": "#ffffff",
}
_LIGHT = {"F": "#ff8a8a", "B": "#8ef09a"}

# Русская раскладка: буква -> латинская клавиша команды
_CYR = {"ч": "x", "ы": "s", "к": "r", "д": "l", "м": "v"}


def _qc(key: str, alpha: float = 1.0) -> QColor:
    c = QColor(COLORS.get(key, key))
    c.setAlphaF(alpha)
    return c


#: Шкала тепловой карты стоимости: от минимума L (зелёный) к максимуму (красный).
HEAT_RAMP = ("#1a9850", "#91cf60", "#fee08b", "#fc8d59", "#d73027")


def heat_color(t: float, alpha: float = 1.0) -> QColor:
    """Цвет шкалы :data:`HEAT_RAMP` для доли ``t`` ∈ [0, 1]."""
    t = min(1.0, max(0.0, t)) * (len(HEAT_RAMP) - 1)
    i = min(int(t), len(HEAT_RAMP) - 2)
    a, b = QColor(HEAT_RAMP[i]), QColor(HEAT_RAMP[i + 1])
    f = t - i
    c = QColor.fromRgbF(a.redF() + (b.redF() - a.redF()) * f, a.greenF() + (b.greenF() - a.greenF()) * f,
                        a.blueF() + (b.blueF() - a.blueF()) * f)
    c.setAlphaF(alpha)
    return c


@dataclass
class PlacementOverlay:
    """Оверлей размещения по связности (рисует канва поверх платы).

    ``current`` — корпус, выбранный на шаге; ``placed`` — уже размещённые (E_k);
    ``fixed`` — закреплённые (E₀); корпуса задаются обозначениями (объекты платы после
    отмены — другие экземпляры). ``heat`` — кандидаты позиций ``(cx, cy, L)`` (центры
    габарита), ``cell`` — размер клетки тепловой карты, мм; ``best`` — центр выбранной
    позиции; ``show_heat`` — показывать ли тепловую карту; ``title`` — подпись легенды."""

    current: str = ""
    placed: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    heat: list[tuple[float, float, float]] = field(default_factory=list)
    cell: float = 1.27
    best: tuple[float, float] | None = None
    show_heat: bool = True
    title: str = ""


@dataclass
class RouteState:
    """Ручная трассировка в процессе."""

    net: int
    pts: list[tuple[float, float]]
    w: float
    added: list[Any] = field(default_factory=list)


class BoardCanvas(QWidget):
    """Канва платы. Сигналы: ``cursor_moved(x, y)``, ``hint_changed(текст)``,
    ``message(текст)``, ``layer_changed('F'|'B')``, ``tool_changed(имя)``,
    ``grid_changed(мм)``, ``command(имя)``."""

    cursor_moved = Signal(float, float)
    hint_changed = Signal(str)
    message = Signal(str)
    layer_changed = Signal(str)
    tool_changed = Signal(str)
    grid_changed = Signal(float)
    command = Signal(str)

    def __init__(self, document: BoardDocument, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.doc = document
        self.scale = 8.0
        self.ox = 0.0
        self.oy = 0.0
        self._tool = "select"
        self._layer = "F"
        self._grid = DEFAULT_GRID
        self.ortho45 = True
        self.posture = 0
        self.mouse = QPointF(0.0, 0.0)
        self.hl_net = 0
        self.show_layers = {"F": True, "B": True, "silk": True, "rats": True, "ref": True}
        self.route: RouteState | None = None
        #: Цепочка линий контура: последняя точка / первая точка / число добавленных линий.
        self.outline_last: tuple[float, float] | None = None
        self._outline_first: tuple[float, float] | None = None
        self._outline_added = 0
        self._auto_fit = True
        self._pan: dict[str, Any] | None = None
        self._drag: dict[str, Any] | None = None
        self._font = QFont("sans-serif")
        self._font.setPixelSize(100)
        #: Оверлей размещения по связности (:class:`PlacementOverlay`) или ``None``.
        self.overlay: PlacementOverlay | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.CrossCursor)
        #: Кеш статичного слоя (сетка, контур, медь, шелкография): pixmap и его ключ.
        self._static_pm: QPixmap | None = None
        self._static_key: tuple | None = None
        self._gen = 0
        #: Связи, которые автотрассировка не развела (подсвечиваются до следующей правки).
        self.failed: list[Any] = []
        self.doc.changed.connect(self._on_changed)
        self.doc.selection_changed.connect(self._on_selection)
        self.doc.drc_changed.connect(self.update)
        self.doc.loaded.connect(self._on_loaded)

    # ------------------------------------------------------------------------------------------
    # состояние
    # ------------------------------------------------------------------------------------------
    @property
    def board(self) -> kb.Board | None:
        return self.doc.board

    @property
    def tool(self) -> str:
        return self._tool

    @property
    def layer(self) -> str:
        return self._layer

    @property
    def grid(self) -> float:
        return self._grid

    def set_grid(self, step: float) -> None:
        step = float(step)
        if step > 0 and abs(step - self._grid) > 1e-12:
            self._grid = step
            self.grid_changed.emit(step)
            self.update()

    def set_layer(self, layer: str) -> None:
        if layer not in ("F", "B"):
            return
        if layer != self._layer:
            self._layer = layer
            self.layer_changed.emit(layer)
            self._hint()
        self.update()

    def set_tool(self, tool: str) -> None:
        """Выбрать инструмент (``'select'``, ``'route'``, ``'outline'``); незаконченная
        дорожка или цепочка контура завершается."""
        if tool not in ("select", "route", "outline"):
            return
        self.end_interaction()
        if tool != self._tool:
            self._tool = tool
            self.tool_changed.emit(tool)
        self._hint()
        self.update()

    def set_ortho45(self, on: bool) -> None:
        self.ortho45 = bool(on)
        self.update()

    def set_visible(self, name: str, on: bool) -> None:
        if name in self.show_layers:
            self.show_layers[name] = bool(on)
            self.update()

    def set_overlay(self, overlay: PlacementOverlay | None) -> None:
        """Показать оверлей размещения по связности (``None`` — убрать)."""
        self.overlay = overlay
        self.update()

    def _on_loaded(self) -> None:
        self.route = None
        self.outline_last = None
        self._outline_first = None
        self._outline_added = 0
        self.hl_net = 0
        self._drag = None
        self.failed = []
        self._auto_fit = True
        self.fit()

    def _on_changed(self) -> None:
        self.failed = []
        self.invalidate_cache()
        self.update()

    def set_failed(self, edges: list[Any]) -> None:
        """Подсветить неразведённые связи (:class:`RatEdge`); пустой список — снять."""
        self.failed = list(edges)
        self.update()

    def invalidate_cache(self) -> None:
        """Сбросить кеш статичного слоя (модель изменилась мимо ``doc.changed``)."""
        self._gen += 1
        self._static_pm = None

    def _on_selection(self, sel: Sel | None) -> None:
        self.hl_net = sel.net if sel else 0
        self.update()

    def snap(self, v: float) -> float:
        """Привязка к сетке (и к шагу координат файла)."""
        r = round(v / self._grid) * self._grid
        b = self.board
        return b.snap_value(r) if b else r

    def _snap_pt(self, x: float, y: float) -> tuple[float, float]:
        return (self.snap(x), self.snap(y))

    def _file_snap(self, p: tuple[float, float]) -> tuple[float, float]:
        b = self.board
        return (b.snap_value(p[0]), b.snap_value(p[1])) if b else p

    # ------------------------------------------------------------------------------------------
    # вид
    # ------------------------------------------------------------------------------------------
    def world_to_screen(self, x: float, y: float) -> QPointF:
        return QPointF((x - self.ox) * self.scale, (y - self.oy) * self.scale)

    def screen_to_world(self, pos: QPointF | Any) -> QPointF:
        return QPointF(pos.x() / self.scale + self.ox, pos.y() / self.scale + self.oy)

    def fit(self) -> None:
        """Показать всю плату."""
        b = self.board
        if b is None:
            return
        x0, y0, x1, y1 = bm.board_bbox(b)
        m = 30
        w, h = max(self.width(), 100), max(self.height(), 100)
        self.scale = max(MIN_SCALE, min(MAX_SCALE, min((w - 2 * m) / max(1.0, x1 - x0),
                                                        (h - 2 * m) / max(1.0, y1 - y0))))
        self.ox = (x0 + x1) / 2 - w / 2 / self.scale
        self.oy = (y0 + y1) / 2 - h / 2 / self.scale
        self.update()

    def center_on(self, x: float, y: float) -> None:
        self._auto_fit = False
        self.ox = x - self.width() / 2 / self.scale
        self.oy = y - self.height() / 2 / self.scale
        self.update()

    def zoom_at(self, pos: QPointF, factor: float) -> None:
        self._auto_fit = False
        before = self.screen_to_world(pos)
        self.scale = max(MIN_SCALE, min(MAX_SCALE, self.scale * factor))
        self.ox = before.x() - pos.x() / self.scale
        self.oy = before.y() - pos.y() / self.scale
        self.update()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        """Пока пользователь не двигал вид, плата вписывается заново при каждом изменении размера."""
        super().resizeEvent(event)
        if self._auto_fit and self.board is not None:
            self.fit()

    # ------------------------------------------------------------------------------------------
    # поиск под курсором
    # ------------------------------------------------------------------------------------------
    def pad_at(self, p: tuple[float, float], layer: str | None = None) -> tuple[Any, Any] | None:
        """Площадка с медью под точкой ``p`` (предпочтительно на слое ``layer``): (корпус, площадка)."""
        best = None
        best_on = False
        probe = bm.circle_shape(p, 0.0)
        for fp in self.board.footprints:
            for pad in fp.pads:
                if not pad.layers:
                    continue
                if any(bm.shape_dist(probe, sh) <= 0 for sh in bm.pad_shapes(fp, pad)):
                    on = bool(layer and layer in pad.layers)
                    if best is None or (on and not best_on):
                        best, best_on = (fp, pad), on
        return best

    def hit(self, p: tuple[float, float]) -> Sel | None:
        """Что лежит под точкой (переход, дорожка, площадка, контур, корпус)."""
        b = self.board
        tol = 4 / self.scale
        for v in b.vias:
            if bm.dist(p, (v.x, v.y)) <= v.dia / 2 + tol:
                return Sel("via", v)
        for layer in (self._layer, "B" if self._layer == "F" else "F"):
            if not self.show_layers.get(layer, True):
                continue
            for t in b.tracks:
                if t.layer == layer and any(bm.pt_seg_dist(p, s0, s1) <= t.w / 2 + tol
                                            for s0, s1 in bm.track_pieces(t)):
                    return Sel("track", t)
        pd = self.pad_at(p, self._layer)
        if pd:
            return Sel("fp", pd[0], pd[1])
        for e in b.edges:
            if any(bm.pt_seg_dist(p, s0, s1) <= max(e.w, 0.1) / 2 + tol for s0, s1 in bm.edge_segments(e)):
                return Sel("edge", e)
        best, area = None, math.inf
        for fp in b.footprints:
            x0, y0, x1, y1 = bm.fp_bbox(fp)
            if x0 <= p[0] <= x1 and y0 <= p[1] <= y1:
                a = (x1 - x0) * (y1 - y0)
                if a < area:
                    best, area = fp, a
        return Sel("fp", best) if best else None

    # ------------------------------------------------------------------------------------------
    # ручная трассировка
    # ------------------------------------------------------------------------------------------
    def _net_name(self, net: int) -> str:
        return self.board.net_name(net) or "—"

    def route_target(self, p: tuple[float, float]) -> dict[str, Any]:
        """Куда «притянется» дорожка при щелчке в ``p``: словарь ``pt`` и, возможно, ``end``
        (конец дорожки) или ``bad`` (причина отказа)."""
        r, b = self.route, self.board
        pd = self.pad_at(p, self._layer)
        if pd and pd[1].net == r.net and self._layer in pd[1].layers:
            return {"pt": self._file_snap(bm.pad_center(*pd)), "end": True}
        for v in b.vias:
            if v.net == r.net and bm.dist(p, (v.x, v.y)) <= v.dia / 2:
                return {"pt": self._file_snap((v.x, v.y)), "end": True}
        for t in b.tracks:
            if t.net == r.net and t.layer == self._layer:
                for q in ((t.x1, t.y1), (t.x2, t.y2)):
                    if bm.dist(p, q) <= t.w / 2:
                        return {"pt": self._file_snap(q), "end": True}
        if pd and pd[1].net != r.net:
            return {"pt": self._snap_pt(*p), "bad": f"другая цепь: {self._net_name(pd[1].net) if pd[1].net else 'без цепи'}"}
        return {"pt": self._snap_pt(*p)}

    def legs(self, a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]]:
        """Участок от ``a`` до ``b``: при «45°» — прямой или с изломом (два отрезка)."""
        if not self.ortho45:
            return [a, b]
        dx, dy = b[0] - a[0], b[1] - a[1]
        ax, ay = abs(dx), abs(dy)
        # почти прямой или почти 45° (площадки не лежат на узлах сетки) — без микроизлома
        if ax < LEG_TOL or ay < LEG_TOL or abs(ax - ay) < LEG_TOL:
            return [a, b]
        sx, sy = math.copysign(1, dx), math.copysign(1, dy)
        d = min(ax, ay)
        if self.posture:
            m = (a[0] + sx * d, a[1] + sy * d)
        elif ax > ay:
            m = (a[0] + sx * (ax - d), a[1])
        else:
            m = (a[0], a[1] + sy * (ay - d))
        return [a, self._file_snap(m), b]

    def start_route(self, p: tuple[float, float]) -> bool:
        """Начать дорожку в точке ``p``: площадка, конец дорожки или переход с цепью."""
        b = self.board
        start, net = None, 0
        pd = self.pad_at(p, self._layer)
        if pd and pd[1].net > 0:
            fp, pad = pd
            if self._layer not in pad.layers and pad.layers:
                self.set_layer(pad.layers[0])
            start, net = bm.pad_center(fp, pad), pad.net
        else:
            for v in b.vias:
                if v.net and bm.dist(p, (v.x, v.y)) <= v.dia / 2:
                    start, net = (v.x, v.y), v.net
            if start is None:
                for t in b.tracks:
                    if t.net and t.layer == self._layer:
                        for q in ((t.x1, t.y1), (t.x2, t.y2)):
                            if bm.dist(p, q) <= t.w / 2 + 3 / self.scale:
                                start, net = q, t.net
        if start is None:
            self.message.emit("Начните дорожку с площадки, конца дорожки или перехода, у которых есть цепь")
            return False
        self.doc.push_undo()
        self.route = RouteState(net, [self._file_snap(start)], b.class_of_net(net).width)
        self.hl_net = net
        self._hint()
        self.update()
        return True

    def _commit_to(self, pt: tuple[float, float]) -> None:
        r, b = self.route, self.board
        a = r.pts[-1]
        L = self.legs(a, pt)
        for i in range(1, len(L)):
            if bm.dist(L[i - 1], L[i]) > 1e-9:
                t = kb.Track(L[i - 1][0], L[i - 1][1], L[i][0], L[i][1], r.w, self._layer, r.net)
                b.tracks.append(t)
                r.added.append(t)
        r.pts.append(pt)

    def click_route(self, p: tuple[float, float]) -> None:
        """Щелчок инструментом «Дорожка» в мировой точке ``p``."""
        if self.route is None:
            self.start_route(p)
            return
        tg = self.route_target(p)
        if "bad" in tg:
            self.message.emit("Нельзя: " + tg["bad"])
            return
        self._commit_to(tg["pt"])
        self.doc.touch(mark=False)
        if tg.get("end") and len(self.route.pts) > 1:
            self.end_route()

    def end_route(self) -> None:
        r = self.route
        if r is None:
            return
        n = len(r.added)
        if not n:
            self.doc.cancel_undo()
        self.route = None
        if n:
            self.doc.touch()
        self._hint()
        self.update()

    def place_via(self) -> bool:
        """``V``: поставить переход в последней точке дорожки и сменить слой."""
        r = self.route
        if r is None:
            return False
        p = r.pts[-1]
        cls = self.board.class_of_net(r.net)
        v = kb.Via(p[0], p[1], cls.via_dia, cls.via_drill, r.net)
        self.board.vias.append(v)
        r.added.append(v)
        self.set_layer("B" if self._layer == "F" else "F")
        self.doc.touch(mark=False)
        return True

    def backspace_route(self) -> None:
        r, b = self.route, self.board
        if r is None or len(r.pts) < 2:
            return
        r.pts.pop()
        last = r.pts[-1]
        while r.added:
            o = r.added[-1]
            if isinstance(o, kb.Via) and abs(o.x - last[0]) < 1e-9 and abs(o.y - last[1]) < 1e-9:
                break
            r.added.pop()
            if isinstance(o, kb.Via):
                b.vias[:] = [v for v in b.vias if v is not o]
            else:
                b.tracks[:] = [t for t in b.tracks if t is not o]
                if abs(o.x1 - last[0]) < 1e-9 and abs(o.y1 - last[1]) < 1e-9:
                    break
        self.doc.touch(mark=False)

    # ------------------------------------------------------------------------------------------
    # контур платы
    # ------------------------------------------------------------------------------------------
    def click_outline(self, p: tuple[float, float]) -> None:
        """Щелчок инструментом «Линия контура»: первая точка, затем цепочка линий."""
        pt = self._snap_pt(*p)
        if self.outline_last is None:
            self.doc.push_undo()
            self.outline_last = self._outline_first = pt
            self._outline_added = 0
            self._hint()
            self.update()
            return
        if bm.dist(pt, self.outline_last) < 1e-9:
            return
        a = self.outline_last
        kb.add_edge_line(self.board, a[0], a[1], pt[0], pt[1])
        self._outline_added += 1
        self.outline_last = pt
        self.doc.touch(mark=False)
        if self._outline_added >= 2 and bm.dist(pt, self._outline_first) < 1e-9:
            self.end_outline()

    def end_outline(self) -> None:
        if self.outline_last is None:
            return
        n = self._outline_added
        if not n:
            self.doc.cancel_undo()
        self.outline_last = self._outline_first = None
        self._outline_added = 0
        if n:
            self.doc.touch()
        self._hint()
        self.update()

    def end_interaction(self) -> None:
        """Завершить дорожку или цепочку контура (перед отменой, сменой инструмента и т. п.)."""
        if self.route is not None:
            self.end_route()
        if self.outline_last is not None:
            self.end_outline()

    def _hint(self) -> None:
        r = self.route
        if r is not None:
            txt = (f"Дорожка: цепь {self._net_name(r.net)}, ширина {r.w:g} мм — щелчок: излом, "
                   "V: переход, /: излом, Backspace: назад, Esc: конец")
        elif self._tool == "route":
            txt = "Щёлкните по площадке, чтобы начать дорожку"
        elif self._tool == "outline":
            txt = ("Щёлкните следующую точку контура, Esc — закончить" if self.outline_last
                   else "Щёлкните первую точку контура")
        else:
            txt = ""
        self.hint_changed.emit(txt)

    # ------------------------------------------------------------------------------------------
    # мышь и клавиатура
    # ------------------------------------------------------------------------------------------
    def _world(self, event: QMouseEvent) -> tuple[float, float]:
        w = self.screen_to_world(event.position())
        return (w.x(), w.y())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.setFocus()
        if self.board is None:
            return
        btn = event.button()
        p = self._world(event)
        if btn in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            if btn == Qt.MouseButton.RightButton and (self.route or self.outline_last):
                self.end_interaction()
                return
            self._auto_fit = False
            self._pan = {"x": event.position().x(), "y": event.position().y(), "ox": self.ox, "oy": self.oy}
            return
        if btn != Qt.MouseButton.LeftButton:
            return
        if self._tool == "route":
            self.click_route(p)
            self._hint()
            self.update()
            return
        if self._tool == "outline":
            self.click_outline(p)
            return
        sel = self.hit(p)
        self.doc.select(sel)
        if sel and sel.kind == "fp":
            if sel.obj.locked:
                self.message.emit(f"{sel.obj.ref} заблокирован (L — разблокировать)")
            else:
                self.doc.push_undo()
                self._drag = {"fp": sel.obj, "dx": sel.obj.x - p[0], "dy": sel.obj.y - p[1], "moved": False}
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self.board is None:
            return
        w = self.screen_to_world(event.position())
        self.mouse = w
        self.cursor_moved.emit(w.x(), w.y())
        if self._pan:
            self.ox = self._pan["ox"] - (event.position().x() - self._pan["x"]) / self.scale
            self.oy = self._pan["oy"] - (event.position().y() - self._pan["y"]) / self.scale
            self.update()
            return
        if self._drag:
            fp = self._drag["fp"]
            nx, ny = self.snap(w.x() + self._drag["dx"]), self.snap(w.y() + self._drag["dy"])
            if abs(nx - fp.x) > 1e-12 or abs(ny - fp.y) > 1e-12:
                fp.x, fp.y = nx, ny
                self._drag["moved"] = True
                self.doc.touch_deferred()   # связи и DRC — с задержкой, не на каждое движение
                self.update()
            return
        if self.route or self._tool in ("route", "outline"):
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._pan and event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._pan = None
        if self._drag and event.button() == Qt.MouseButton.LeftButton:
            d, self._drag = self._drag, None
            if d["moved"]:
                self.doc.touch()
            else:
                self.doc.cancel_undo()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and (self.route or self.outline_last):
            p = self._world(event)
            if self.route:      # как в JS: второй щелчок ставит точку, затем дорожка кончается
                self.click_route(p)
            else:
                self.click_outline(p)
            self.end_interaction()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        dy = event.angleDelta().y()
        if dy:
            self.zoom_at(event.position(), 1.0015 ** dy)
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.board is None or event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                                      | Qt.KeyboardModifier.MetaModifier):
            super().keyPressEvent(event)
            return
        k = event.key()
        text = (event.text() or "").lower()
        text = _CYR.get(text, text)
        K = Qt.Key
        if k == K.Key_Escape:
            if self.route or self.outline_last:
                self.end_interaction()
            else:
                self.doc.select(None)
                self.command.emit("tool_select")
        elif k == K.Key_Backspace:
            if self.route:
                self.backspace_route()
            else:
                self.command.emit("delete")
        elif k == K.Key_Delete:
            self.command.emit("delete")
        elif k == K.Key_PageUp:
            self.set_layer("F")
        elif k == K.Key_PageDown:
            self.set_layer("B")
        elif k == K.Key_Home:
            self.fit()
        elif text in ("/", "."):
            self.posture ^= 1
            self.update()
        elif text == "x":
            self.command.emit("tool_route")
        elif text == "s":
            self.command.emit("tool_select")
        elif text == "r":
            self.command.emit("rotate")
        elif text == "l":
            self.command.emit("lock")
        elif text == "v":
            self.command.emit("via")
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------------------------------------
    # рисование
    # ------------------------------------------------------------------------------------------
    def _pen(self, color: QColor, width: float) -> QPen:
        pen = QPen(color, max(width, 1.0 / self.scale))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return pen

    @staticmethod
    def _cpen(color: QColor, pixels: float) -> QPen:
        """Косметическое перо толщиной ``pixels`` экранных пикселей (рисуется быстрее
        геометрического, особенно пунктиром)."""
        pen = QPen(color, pixels)
        pen.setCosmetic(True)
        return pen

    def _fill_shape(self, p: QPainter, sh: bm.Shape, color: QColor) -> None:
        brush = QBrush(color)
        if sh.kind == "circle":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(brush)
            p.drawEllipse(QPointF(*sh.pts[0]), sh.r, sh.r)
        elif sh.kind == "capsule":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(self._pen(color, 2 * sh.r))
            p.drawLine(QPointF(*sh.pts[0]), QPointF(*sh.pts[1]))
        else:
            poly = QPolygonF([QPointF(*q) for q in sh.pts])
            p.setBrush(brush)
            p.setPen(self._pen(color, 2 * sh.r) if sh.r > 0 else Qt.PenStyle.NoPen)
            p.drawPolygon(poly)

    def _path_gfx(self, p: QPainter, g: Any) -> None:
        """Линия/прямоугольник/окружность/дуга/многоугольник (``EdgeItem`` или ``FpGraphic``)."""
        t = g.type
        if t == "line":
            p.drawLine(QPointF(g.x1, g.y1), QPointF(g.x2, g.y2))
        elif t == "rect":
            p.drawRect(QRectF(QPointF(min(g.x1, g.x2), min(g.y1, g.y2)),
                              QPointF(max(g.x1, g.x2), max(g.y1, g.y2))))
        elif t == "circle":
            r = math.hypot(g.x2 - g.x1, g.y2 - g.y1)
            p.drawEllipse(QPointF(g.x1, g.y1), r, r)
        elif t == "arc":
            pl = bm.arc_polyline(g.x1, g.y1, g.x2, g.y2, g.angle)
            p.drawPolyline(QPolygonF([QPointF(*q) for q in pl]))
        elif t == "poly" and g.pts:
            p.drawPolygon(QPolygonF([QPointF(*q) for q in g.pts]))

    def _draw_grid(self, p: QPainter) -> None:
        g = self._grid
        if g * self.scale < 6:
            return
        W, H = self.width() / self.scale, self.height() / self.scale
        pts = []
        x = math.floor(self.ox / g) * g
        while x < self.ox + W:
            y = math.floor(self.oy / g) * g
            while y < self.oy + H:
                pts.append(QPointF((x - self.ox) * self.scale, (y - self.oy) * self.scale))
                y += g
            x += g
        p.setPen(QPen(_qc("grid", 0.22), 1.5))
        p.drawPoints(QPolygonF(pts))

    def _cache_key(self, b: kb.Board) -> tuple:
        ov = self.overlay
        ov_sig = None
        if ov is not None and ov.show_heat and ov.heat:
            ov_sig = (id(ov), hash(tuple(ov.heat)), ov.cell, ov.best)
        drag = id(self._drag["fp"]) if self._drag else 0
        dpr = self.devicePixelRatioF()
        return (self._gen, id(b), len(b.tracks), len(b.vias), len(b.footprints), len(b.edges),
                self.width(), self.height(), dpr, self.scale, self.ox, self.oy, self._grid,
                self._layer, tuple(sorted(self.show_layers.items())), self.hl_net, ov_sig, drag)

    def _render_static(self, b: kb.Board, key: tuple) -> QPixmap:
        dpr = self.devicePixelRatioF()
        pm = QPixmap(max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(_qc("bg"))
        q = QPainter(pm)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._draw_grid(q)
        q.scale(self.scale, self.scale)
        q.translate(-self.ox, -self.oy)
        skip = self._drag["fp"] if self._drag else None
        fps = [fp for fp in b.footprints if fp is not skip]
        self._draw_static(q, b, 1.0 / self.scale, fps, full=True)
        q.end()
        self._static_pm, self._static_key = pm, key
        return pm

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        p = QPainter(self)
        b = self.board
        if b is None:
            p.fillRect(self.rect(), _qc("bg"))
            p.setPen(_qc("#9aa1ad"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "Откройте плату KiCad: Файл — Открыть плату… (.brd или .kicad_pcb)")
            return
        key = self._cache_key(b)
        pm = self._static_pm if self._static_key == key and self._static_pm is not None \
            else self._render_static(b, key)
        p.drawPixmap(0, 0, pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.save()
        p.scale(self.scale, self.scale)
        p.translate(-self.ox, -self.oy)
        px = 1.0 / self.scale
        if self._drag:
            self._draw_static(p, b, px, [self._drag["fp"]], full=False)
        self._draw_dynamic(p, b, px)
        p.restore()
        self._draw_heat_legend(p)
        p.end()

    def _draw_board(self, p: QPainter, b: kb.Board, px: float) -> None:
        """Нарисовать плату целиком без кеша (в мировых координатах)."""
        self._draw_static(p, b, px, list(b.footprints), full=True)
        self._draw_dynamic(p, b, px)

    def _draw_static(self, p: QPainter, b: kb.Board, px: float, fps: list, full: bool) -> None:
        """Статичный слой: контур, тепловая карта, дорожки и переходы (``full``), площадки,
        отверстия, шелкография, надписи и рамки блокировки корпусов ``fps``."""
        sh = self.show_layers
        if full:
            p.setBrush(Qt.BrushStyle.NoBrush)
            for e in b.edges:
                p.setPen(self._pen(_qc("edge"), e.w or 0.1))
                self._path_gfx(p, e)
            self._draw_heat(p)
        hl = self.hl_net
        order = ("B", "F") if self._layer == "F" else ("F", "B")
        for L in order:
            if not sh[L]:
                continue
            p.setOpacity(0.45 if L != self._layer else 1.0)
            base = _qc(L)
            light = _qc(_LIGHT[L])
            for t in (b.tracks if full else ()):
                if t.layer == L:
                    p.setPen(self._pen(light if hl and t.net == hl else base, t.w))
                    for s0, s1 in bm.track_pieces(t):
                        p.drawLine(QPointF(*s0), QPointF(*s1))
            for fp in fps:
                for pad in fp.pads:
                    if L in pad.layers:
                        col = light if hl and pad.net == hl else base
                        for s in bm.pad_shapes(fp, pad):
                            self._fill_shape(p, s, col)
            p.setOpacity(1.0)
        # отверстия и переходы
        bg = _qc("bg")
        for fp in fps:
            for pad in fp.pads:
                h = bm.pad_hole_shape(fp, pad)
                if h is not None:
                    self._fill_shape(p, h, bg if pad.layers else _qc("nohole"))
        for v in (b.vias if full else ()):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_qc("sel") if hl and v.net == hl else _qc("via"))
            p.drawEllipse(QPointF(v.x, v.y), v.dia / 2, v.dia / 2)
            p.setBrush(bg)
            d = (b.via_drill(v) or v.dia / 2) / 2
            p.drawEllipse(QPointF(v.x, v.y), d, d)
        # шелкография и надписи
        p.setBrush(Qt.BrushStyle.NoBrush)
        if sh["silk"]:
            for fp in fps:
                p.save()
                p.translate(fp.x, fp.y)
                p.rotate(-fp.rot)
                for g in fp.gfx:
                    if g.layer in ("F", "B") and not sh[g.layer]:
                        continue
                    p.setOpacity(0.5 if g.layer == "B" else 1.0)
                    p.setPen(self._pen(_qc("fab" if g.fab else "silk"), g.w or 0.12))
                    self._path_gfx(p, g)
                p.restore()
            p.setOpacity(1.0)
        if sh["ref"]:
            for fp in fps:
                for t in fp.texts:
                    if t.hidden or not t.text or t.size * self.scale < 5:
                        continue
                    cx, cy = bm.fp_to_world(fp, t.lx, t.ly)
                    a = t.rot % 360
                    if 90 < a <= 270:
                        a -= 180
                    p.save()
                    p.translate(cx, cy)
                    p.rotate(-a)
                    k = t.size / 100.0
                    p.scale(k, k)
                    p.setFont(self._font)
                    p.setPen(_qc("silk" if t.kind == 0 else "text"))
                    fm = QFontMetricsF(self._font)
                    w = fm.horizontalAdvance(t.text)
                    p.drawText(QPointF(-w / 2, fm.ascent() / 2 - fm.descent() / 2), t.text)
                    p.restore()
        # заблокированные корпуса
        for fp in fps:
            if fp.locked:
                x0, y0, x1, y1 = bm.fp_bbox(fp)
                pen = self._cpen(_qc("edge", 0.5), 1)
                pen.setStyle(Qt.PenStyle.CustomDashLine)
                pen.setDashPattern([4, 3])
                p.setPen(pen)
                p.drawRect(QRectF(x0 - 0.3, y0 - 0.3, x1 - x0 + 0.6, y1 - y0 + 0.6))
                # значок замка в левом верхнем углу: дужка + корпус
                s = max(0.6, 10 * px)
                lx, ly = x0 - 0.3, y0 - 0.3 - s * 1.2
                p.setPen(self._pen(_qc("edge", 0.9), px * 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(QRectF(lx + s * 0.2, ly, s * 0.6, s * 0.7), 0, 180 * 16)
                p.setBrush(_qc("edge", 0.9))
                p.drawRect(QRectF(lx, ly + s * 0.35, s, s * 0.65))
                p.setBrush(Qt.BrushStyle.NoBrush)

    def _draw_dynamic(self, p: QPainter, b: kb.Board, px: float) -> None:
        """Изменчивый слой поверх кеша: связи, рамки оверлея, выделение, DRC, предпросмотр."""
        sh = self.show_layers
        # связи
        if sh["rats"] and self.doc.rats:
            p.setOpacity(0.85)
            p.setPen(self._cpen(_qc("rats"), 1))
            for e in self.doc.rats:
                p.drawLine(QPointF(e.a.x, e.a.y), QPointF(e.b.x, e.b.y))
            p.setOpacity(1.0)
        if self.failed:
            p.setPen(self._cpen(_qc("warn", 0.9), 3))
            r = 5 * px
            for e in self.failed:
                p.drawLine(QPointF(e.a.x, e.a.y), QPointF(e.b.x, e.b.y))
                for q in (e.a, e.b):
                    p.drawEllipse(QPointF(q.x, q.y), r, r)
        self._draw_overlay_frames(p, b, px)
        self._draw_selection(p, px)
        # DRC
        if self.doc.drc:
            r = 6 * px
            p.setPen(self._cpen(_qc("warn"), 2))
            for m in self.doc.drc:
                p.drawLine(QPointF(m.x - r, m.y - r), QPointF(m.x + r, m.y + r))
                p.drawLine(QPointF(m.x + r, m.y - r), QPointF(m.x - r, m.y + r))
        self._draw_previews(p, px)

    # --- оверлей размещения по связности -------------------------------------------------------
    def _heat_range(self) -> tuple[float, float] | None:
        ov = self.overlay
        if ov is None or not ov.show_heat or not ov.heat:
            return None
        costs = [c for _x, _y, c in ov.heat]
        return min(costs), max(costs)

    def _draw_heat(self, p: QPainter) -> None:
        rng = self._heat_range()
        if rng is None:
            return
        ov = self.overlay
        lo, hi = rng
        span = hi - lo
        half = max(ov.cell, 0.1) * 0.45
        p.setPen(Qt.PenStyle.NoPen)
        for x, y, c in ov.heat:
            p.setBrush(heat_color((c - lo) / span if span > 1e-12 else 0.0, 0.55))
            p.drawRect(QRectF(x - half, y - half, 2 * half, 2 * half))
        if ov.best is not None:
            bx, by = ov.best
            r = max(half * 1.6, 1.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(self._pen(_qc("sel"), 0.25))
            p.drawEllipse(QPointF(bx, by), r, r)

    def _draw_overlay_frames(self, p: QPainter, b: kb.Board, px: float) -> None:
        ov = self.overlay
        if ov is None:
            return
        by_ref = {fp.ref: fp for fp in b.footprints}
        p.setBrush(Qt.BrushStyle.NoBrush)

        def frame(ref: str, color: str, width: float, pad: float, dash: bool = False) -> None:
            fp = by_ref.get(ref)
            if fp is None:
                return
            x0, y0, x1, y1 = bm.fp_bbox(fp)
            pen = self._cpen(QColor(color), width * self.scale)
            if dash:
                pen.setStyle(Qt.PenStyle.CustomDashLine)
                pen.setDashPattern([3, 2])
            p.setPen(pen)
            p.drawRect(QRectF(x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad))

        for ref in ov.fixed:
            frame(ref, "#5aa0ff", 2 * px, 0.8, dash=True)
        for ref in ov.placed:
            if ref != ov.current and ref not in ov.fixed:
                frame(ref, "#7ee08a", 2 * px, 0.8)
        if ov.current:
            frame(ov.current, "#ffa53a", 3.5 * px, 1.1)

    def _draw_heat_legend(self, p: QPainter) -> None:
        rng = self._heat_range()
        if rng is None:
            return
        lo, hi = rng
        title = self.overlay.title or "Стоимость L"
        p.save()
        font = QFont(self.font())
        font.setPixelSize(12)
        p.setFont(font)
        fm = QFontMetricsF(font)
        bar_w, bar_h, pad = 180.0, 10.0, 8.0
        lo_s, hi_s = f"мин {lo:.2f}", f"макс {hi:.2f}"
        w = max(bar_w, fm.horizontalAdvance(title), fm.horizontalAdvance(lo_s + "   " + hi_s)) + 2 * pad
        h = 2 * fm.height() + bar_h + 3 * pad
        box = QRectF(10, self.height() - h - 10, w, h)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.setBrush(QColor(11, 13, 16, 215))
        p.drawRoundedRect(box, 4, 4)
        p.setPen(QColor("#d8dde6"))
        p.drawText(QPointF(box.left() + pad, box.top() + pad + fm.ascent()), title)
        top = box.top() + 2 * pad + fm.height()
        n = 36
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            p.setBrush(heat_color(i / (n - 1)))
            p.drawRect(QRectF(box.left() + pad + bar_w * i / n, top, bar_w / n + 0.5, bar_h))
        p.setPen(QColor("#d8dde6"))
        ty = top + bar_h + pad / 2 + fm.ascent()
        p.drawText(QPointF(box.left() + pad, ty), lo_s)
        p.drawText(QPointF(box.left() + pad + bar_w - fm.horizontalAdvance(hi_s), ty), hi_s)
        p.restore()

    def _draw_selection(self, p: QPainter, px: float) -> None:
        s = self.doc.selected
        if not s:
            return
        pen = self._cpen(_qc("sel"), 2)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([2.5, 1.5])
        p.setBrush(Qt.BrushStyle.NoBrush)
        o = s.obj
        if s.kind == "fp":
            x0, y0, x1, y1 = bm.fp_bbox(o)
            p.setPen(pen)
            p.drawRect(QRectF(x0 - 0.5, y0 - 0.5, x1 - x0 + 1, y1 - y0 + 1))
        elif s.kind in ("track", "edge"):
            w = (o.w if s.kind == "track" else max(o.w, 0.1)) + 4 * px
            p.setOpacity(0.5)
            p.setPen(self._pen(_qc("sel"), w))
            segs = bm.track_pieces(o) if s.kind == "track" else bm.edge_segments(o)
            for s0, s1 in segs:
                p.drawLine(QPointF(*s0), QPointF(*s1))
            p.setOpacity(1.0)
        elif s.kind == "via":
            p.setPen(pen)
            p.drawEllipse(QPointF(o.x, o.y), o.dia / 2 + 3 * px, o.dia / 2 + 3 * px)

    def _draw_previews(self, p: QPainter, px: float) -> None:
        mouse = (self.mouse.x(), self.mouse.y())
        cross = None
        if self.route:
            r = self.route
            tg = self.route_target(mouse)
            L = self.legs(r.pts[-1], tg["pt"])
            col = _qc("warn") if "bad" in tg else _qc(_LIGHT[self._layer])
            p.setOpacity(0.7)
            p.setPen(self._pen(col, r.w))
            p.drawPolyline(QPolygonF([QPointF(*q) for q in L]))
            p.setOpacity(1.0)
            cross = tg["pt"]
        elif self._tool == "outline":
            pt = self._snap_pt(*mouse)
            if self.outline_last:
                p.setPen(self._pen(_qc("edge", 0.7), 0.15))
                p.drawLine(QPointF(*self.outline_last), QPointF(*pt))
            cross = pt
        elif self._tool == "route":
            cross = self._snap_pt(*mouse)
        if cross is not None:
            p.setPen(self._cpen(_qc("sel"), 1))
            r = 8 * px
            p.drawLine(QPointF(cross[0] - r, cross[1]), QPointF(cross[0] + r, cross[1]))
            p.drawLine(QPointF(cross[0], cross[1] - r), QPointF(cross[0], cross[1] + r))
