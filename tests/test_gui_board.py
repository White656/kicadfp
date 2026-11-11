"""Редактор плат (окно BoardWindow, канва BoardCanvas, документ BoardDocument): pytest-qt,
платформа offscreen. Сценарии: открытие платы, ручная трассировка щелчками, перетаскивание
и поворот корпуса, автотрассировка, DRC, отмена/повтор, контур, Gerber, запись и повторное
чтение, закрытие с несохранёнными изменениями, панели, точки входа и снимок окна."""

from __future__ import annotations

import os
import re
import shutil
import sys
import types
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from kicadfp import board as kb  # noqa: E402
from kicadfp import cli  # noqa: E402
from kicadfp.board import model as bm  # noqa: E402
from kicadfp.gui.board_window import BoardWindow, RectOutlineDialog  # noqa: E402

from ._board_helpers import BRD, V4, V7  # noqa: E402

pytestmark = pytest.mark.gui

LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier
SCREENSHOT = Path(__file__).resolve().parents[1] / "docs" / "img" / "gui_board.png"


# ---------------------------------------------------------------------------------------------
# помощники
# ---------------------------------------------------------------------------------------------

@pytest.fixture
def win(qtbot, tmp_path):
    """Окно с платой 346_8 (копия во временном каталоге); диалоги подменены."""
    path = tmp_path / "346_8.brd"
    shutil.copy(BRD, path)
    w = BoardWindow()
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    w.show_error = lambda title, text: pytest.fail(f"{title}: {text}")
    w.ask_save_changes = lambda: "discard"      # закрытие в конце теста не должно блокироваться
    assert w.open_board(path)
    qtbot.wait(20)
    return w


def pos(win: BoardWindow, x: float, y: float) -> QPoint:
    return win.canvas.world_to_screen(x, y).toPoint()


def click(win: BoardWindow, x: float, y: float, button=LEFT) -> None:
    QTest.mouseClick(win.canvas, button, NOMOD, pos(win, x, y))


def pad_xy(win: BoardWindow, ref: str, num: str) -> tuple[float, float]:
    fp = win.board.footprint(ref)
    pad = next(p for p in fp.pads if p.num == num)
    return bm.pad_center(fp, pad)


def clearance_errors(win: BoardWindow) -> list:
    return [e for e in kb.drc(win.board, include_unrouted=False) if e.kind in ("clearance", "hole")]


# ---------------------------------------------------------------------------------------------
# открытие
# ---------------------------------------------------------------------------------------------

def test_open_board_shows_info(win):
    d = win.document
    assert d.board.format == "brd" and len(d.board.footprints) == 3
    assert d.unrouted == 12 and not d.is_modified
    assert win.windowTitle().startswith("346_8.brd")
    assert win.info_labels["format"].text() == "pcbnew 2011 (.brd)"
    assert win.info_labels["fps"].text() == "3" and "12" in win.info_labels["unrouted"].text()
    assert win.class_table.rowCount() == 2 and win.class_table.item(1, 0).text() == "Power"
    assert not win.act_undo.isEnabled()
    # вся плата видна в окне
    c = win.canvas
    x0, y0, x1, y1 = bm.board_bbox(win.board)
    for p in ((x0, y0), (x1, y1)):
        s = c.world_to_screen(*p)
        assert 0 <= s.x() <= c.width() and 0 <= s.y() <= c.height()


@pytest.mark.parametrize("path", [BRD, V4, V7], ids=lambda p: p.name)
def test_open_and_render_all_formats(qtbot, tmp_path, path):
    w = BoardWindow()
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    assert w.open_board(path)
    img = w.canvas.grab().toImage()
    assert not img.isNull() and img.width() > 100
    w.autoroute(())     # рисование дорожек и переходов не падает
    assert not w.canvas.grab().toImage().isNull()
    w.document.cancel_undo()
    w.document.set_board(w.board)   # без изменений — закрытие без вопроса


def test_open_error_shows_message(qtbot, tmp_path):
    w = BoardWindow()
    qtbot.addWidget(w)
    errors = []
    w.show_error = lambda t, m: errors.append((t, m))
    bad = tmp_path / "bad.brd"
    bad.write_text("это не плата", encoding="utf-8")
    assert w.open_board(bad) is False
    assert errors and "bad.brd" in errors[0][1] and w.board is None
    assert w.open_board(tmp_path / "нет.brd") is False and len(errors) == 2


# ---------------------------------------------------------------------------------------------
# ручная трассировка
# ---------------------------------------------------------------------------------------------

def test_manual_route_pad_to_pad(win):
    c, d = win.canvas, win.document
    a, b = pad_xy(win, "DD1", "3"), pad_xy(win, "DD1", "11")     # цепь N-000006
    assert d.board.footprint("DD1").pads[2].net == d.board.footprint("DD1").pads[10].net != 0
    before = d.unrouted
    win.act_route_tool.trigger()
    assert c.tool == "route" and win.tool_actions["route"].isChecked()
    click(win, *a)
    assert c.route is not None and c.route.net == d.board.footprint("DD1").pads[2].net
    assert abs(c.route.w - d.board.class_of_net(c.route.net).width) < 1e-9
    click(win, b[0] + 0.1, b[1] - 0.1)       # рядом с центром: «магнит» к площадке той же цепи
    assert c.route is None                    # щелчок по площадке цепи завершает дорожку
    assert 1 <= len(d.board.tracks) <= 2      # 45°: прямой участок или излом
    t = d.board.tracks
    assert t[0].layer == "F" and t[0].net == d.board.footprint("DD1").pads[2].net
    assert (t[0].x1, t[0].y1) == pytest.approx(a, abs=0.02)
    assert (t[-1].x2, t[-1].y2) == pytest.approx(b, abs=0.02)
    for tr in t:        # только 0/45/90°
        dx, dy = abs(tr.x2 - tr.x1), abs(tr.y2 - tr.y1)
        assert dx < 0.05 or dy < 0.05 or abs(dx - dy) < 0.05
    assert d.unrouted == before - 1 and d.is_modified
    assert win.act_undo.isEnabled()
    win.undo()                                # вся дорожка — одно действие отмены
    assert not d.board.tracks and d.unrouted == before
    win.redo()
    assert len(d.board.tracks) == len(t) and d.unrouted == before - 1


def test_manual_route_posture_and_free_angles(win):
    c, d = win.canvas, win.document
    a = pad_xy(win, "DD1", "3")
    win.act_route_tool.trigger()
    # две раскладки излома: «/» меняет их
    p0, p1 = (10.0, 10.0), (17.5, 12.5)
    L0 = c.legs(p0, p1)
    QTest.keyClick(c, Qt.Key.Key_Slash)
    L1 = c.legs(p0, p1)
    assert len(L0) == len(L1) == 3 and L0[1] != L1[1]
    got = sorted([L0[1], L1[1]])                      # излом: сначала диагональ или сначала ось
    assert got[0] == pytest.approx((12.5, 12.5), abs=0.01) and got[1] == pytest.approx((15.0, 10.0), abs=0.01)
    c.set_ortho45(False)
    assert c.legs(p0, p1) == [p0, p1]
    c.set_ortho45(True)
    click(win, *a)
    click(win, a[0] + 2.5, a[1])       # свободная точка на сетке 1.25
    assert len(d.board.tracks) == 1 and c.route is not None
    QTest.keyClick(c, Qt.Key.Key_Escape)  # Esc заканчивает дорожку, сделанное остаётся
    assert c.route is None and len(d.board.tracks) == 1 and d.is_modified


def test_route_refuses_other_net_and_blank_start(win):
    c, d = win.canvas, win.document
    win.act_route_tool.trigger()
    msgs = []
    c.message.connect(msgs.append)
    click(win, 70.0, 60.0)                  # пустое место: начать нельзя
    assert c.route is None and msgs and "Начните дорожку" in msgs[-1]
    click(win, *pad_xy(win, "DD1", "3"))
    assert c.route is not None
    n = len(d.board.tracks)
    click(win, *pad_xy(win, "DD1", "1"))    # площадка другой цепи
    assert "Нельзя" in msgs[-1] and len(d.board.tracks) == n and c.route is not None
    click(win, *pad_xy(win, "DD1", "2"))    # площадка без цепи — тоже нельзя
    assert len(d.board.tracks) == n
    c.end_route()
    assert not d.board.tracks and not d.is_modified and not win.act_undo.isEnabled()


def test_route_via_layer_switch_backspace(win):
    c, d = win.canvas, win.document
    a = pad_xy(win, "DD1", "3")
    win.act_route_tool.trigger()
    click(win, *a)
    click(win, a[0] + 2.5, a[1])
    assert len(d.board.tracks) == 1
    QTest.keyClick(c, Qt.Key.Key_V)         # переход + смена слоя
    assert len(d.board.vias) == 1 and c.layer == "B" and win.layer_actions["B"].isChecked()
    v = d.board.vias[0]
    cls = d.board.class_of_net(v.net)
    assert (v.dia, v.drill) == (cls.via_dia, cls.via_drill) and (v.x, v.y) == pytest.approx((a[0] + 2.5, a[1]), abs=0.02)
    click(win, a[0] + 2.5, a[1] + 2.5)
    assert d.board.tracks[-1].layer == "B" and len(d.board.tracks) == 2
    QTest.keyClick(c, Qt.Key.Key_Backspace)  # убрать сегмент на Back (переход остаётся)
    assert len(d.board.tracks) == 1 and len(d.board.vias) == 1
    QTest.keyClick(c, Qt.Key.Key_Backspace)  # убрать участок на Front вместе с переходом
    assert not d.board.tracks and not d.board.vias
    QTest.keyClick(c, Qt.Key.Key_PageUp)
    assert c.layer == "F"
    QTest.keyClick(c, Qt.Key.Key_PageDown)
    assert c.layer == "B" and "Back" in win.layer_label.text()
    c.end_route()
    assert not d.is_modified                 # ничего не добавили — отмена снята


def test_route_starts_from_track_end_and_right_click_ends(win):
    c, d = win.canvas, win.document
    a = pad_xy(win, "DD1", "3")
    win.act_route_tool.trigger()
    click(win, *a)
    click(win, a[0], a[1] + 3.75)
    QTest.mouseClick(c, Qt.MouseButton.RightButton, NOMOD, pos(win, 40, 40))    # правая кнопка — конец
    assert c.route is None and len(d.board.tracks) == 1
    end = (d.board.tracks[0].x2, d.board.tracks[0].y2)
    click(win, *end)                          # продолжить с конца дорожки
    assert c.route is not None and c.route.net == d.board.tracks[0].net
    c.end_route()


# ---------------------------------------------------------------------------------------------
# перетаскивание, поворот, блокировка
# ---------------------------------------------------------------------------------------------

def test_drag_footprint_snaps_to_grid_and_undo(win):
    c, d = win.canvas, win.document
    fp = d.board.footprint("DD1")
    x0, y0 = fp.x, fp.y
    start = pad_xy(win, "DD1", "2")
    s = pos(win, *start)
    QTest.mousePress(c, LEFT, NOMOD, s)
    assert d.selected and d.selected.kind == "fp" and d.selected.obj is fp
    QTest.mouseMove(c, s + QPoint(int(5 * c.scale), int(2.5 * c.scale)))
    QTest.mouseRelease(c, LEFT, NOMOD, s + QPoint(int(5 * c.scale), int(2.5 * c.scale)))
    assert fp.x != x0 and d.is_modified
    for v in (fp.x, fp.y):                    # начало корпуса — на сетке 1.25 (с точностью до 1 IU)
        assert abs(v / 1.25 - round(v / 1.25)) < 0.01 / 1.25
    assert fp.x - x0 == pytest.approx(5.0, abs=1.3) and fp.y - y0 == pytest.approx(2.5, abs=1.3)
    # панель свойств показывает новые координаты
    assert win.selection_panel.fp_x.value() == pytest.approx(fp.x, abs=1e-3)
    win.undo()
    cur = d.board.footprint("DD1")
    assert (cur.x, cur.y) == (x0, y0)
    win.redo()
    assert d.board.footprint("DD1").x == pytest.approx(fp.x)


def test_click_without_move_keeps_undo_clean(win):
    d = win.document
    click(win, *pad_xy(win, "DD1", "2"))
    assert d.selected.kind == "fp" and not d.is_modified and not d.can_undo
    click(win, 55.0, 55.0)                    # пусто — выделение снято
    assert d.selected is None


def test_locked_footprint_refuses_drag_and_rotate(win):
    c, d = win.canvas, win.document
    x1 = d.board.footprint("X1")
    assert x1.locked
    msgs = []
    c.message.connect(msgs.append)
    s = pos(win, *pad_xy(win, "X1", "1"))
    QTest.mousePress(c, LEFT, NOMOD, s)
    QTest.mouseMove(c, s + QPoint(40, 40))
    QTest.mouseRelease(c, LEFT, NOMOD, s + QPoint(40, 40))
    assert "заблокирован" in msgs[-1] and (x1.x, x1.y) == pytest.approx((83.74888, 75.00112))
    assert win.rotate_selected() is False and x1.rot == 0
    assert not d.is_modified
    assert win.toggle_lock() and not d.board.footprint("X1").locked   # L — разблокировать
    win.undo()
    assert d.board.footprint("X1").locked


def test_rotate_footprint_key_r_and_panel(win):
    c, d = win.canvas, win.document
    click(win, *pad_xy(win, "DD1", "2"))
    fp = d.selected.obj
    pad0 = bm.pad_center(fp, fp.pads[0])
    QTest.keyClick(c, Qt.Key.Key_R)
    fp = d.board.footprint("DD1")
    assert fp.rot == 90 and all(p.rot % 90 == 0 for p in fp.pads)
    assert bm.pad_center(fp, fp.pads[0]) != pytest.approx(pad0)
    assert win.selection_panel.fp_angle.value() == 90
    for _ in range(3):
        win.rotate_selected()
    assert d.board.footprint("DD1").rot == 0        # 4 × 90° = 360° -> 0
    # поле «Угол» в панели
    win.selection_panel.fp_angle.setValue(180)
    assert d.board.footprint("DD1").rot == 180
    win.undo()
    assert d.board.footprint("DD1").rot == 0


def test_selection_panel_position_and_lock(win):
    d = win.document
    click(win, *pad_xy(win, "R1", "1"))
    sp = win.selection_panel
    fp = d.selected.obj
    assert sp.fp_ref.text() == "R1" and not sp.fp_locked.isChecked()
    sp.fp_x.setValue(80.0)
    sp.fp_y.setValue(95.0)
    fp = d.board.footprint("R1")
    assert (fp.x, fp.y) == pytest.approx((80.0, 95.0), abs=0.02)
    sp.fp_locked.setChecked(True)
    assert d.board.footprint("R1").locked
    sp.fp_x.setValue(70.0)                          # заблокированный не двигается
    assert d.board.footprint("R1").x == pytest.approx(80.0, abs=0.02)
    assert sp.fp_x.value() == pytest.approx(80.0, abs=0.02)


# ---------------------------------------------------------------------------------------------
# автотрассировка, DRC, отмена
# ---------------------------------------------------------------------------------------------

def test_autoroute_without_power_then_all(win):
    d = win.document
    res = win.autoroute(("Power",))
    assert (res.ok, res.total) == (9, 9) and d.unrouted == 3 and d.is_modified
    assert d.board.tracks and win.info_labels["items"].text().startswith(str(len(d.board.tracks)))
    res = win.autoroute(())
    assert (res.ok, res.total) == (3, 3) and d.unrouted == 0
    assert clearance_errors(win) == []
    win.undo()
    assert d.unrouted == 3
    win.undo()
    assert d.unrouted == 12 and not d.board.tracks
    win.redo()
    win.redo()
    assert d.unrouted == 0


def test_drc_list_and_click_centres_view(win):
    d, c = win.document, win.canvas
    errs = win.run_drc()
    assert len(errs) == 12 and all(e.kind == "unrouted" for e in errs)
    assert win.drc_list.count() == 12 and "замечаний" in win.drc_status.text()
    c.set_tool("select")
    win.drc_list.setCurrentRow(3)
    e = errs[3]
    ctr = c.screen_to_world(QPointF(c.width() / 2, c.height() / 2))
    assert (ctr.x(), ctr.y()) == pytest.approx((e.x, e.y), abs=0.01)
    # после автотрассировки DRC пересчитывается сам (быстрая плата)
    win.autoroute(())
    assert d.drc == [] and win.drc_list.count() == 0 and "ошибок нет" in win.drc_status.text()
    # нарушение зазора: дорожка поперёк чужой цепи
    d.push_undo()
    t = d.board.tracks[0]
    d.board.tracks.append(kb.Track(t.x1, t.y1, t.x1 + 0.1, t.y1, 0.25, "F", t.net + 1 if t.net < 9 else 1))
    d.touch()
    assert any(e.kind != "unrouted" for e in d.drc)
    assert win.drc_list.count() >= 1


def test_undo_redo_actions_and_route_interplay(win):
    d, c = win.document, win.canvas
    assert not win.act_undo.isEnabled() and not win.act_redo.isEnabled()
    win.rotate_selected()                            # нет выделения — ничего
    assert not d.can_undo
    click(win, *pad_xy(win, "R1", "1"))
    win.rotate_selected()
    assert win.act_undo.isEnabled() and not win.act_redo.isEnabled()
    win.act_undo.trigger()
    assert win.act_redo.isEnabled() and d.board.footprint("R1").rot == 0 and d.selected is None
    win.act_redo.trigger()
    assert d.board.footprint("R1").rot == 90
    # отмена во время трассировки сначала завершает дорожку, затем откатывает её
    win.act_route_tool.trigger()
    a = pad_xy(win, "DD1", "3")
    click(win, *a)
    click(win, a[0] + 2.5, a[1])
    assert c.route is not None and len(d.board.tracks) == 1
    win.undo()
    assert c.route is None and not d.board.tracks and d.board.footprint("R1").rot == 90


def test_move_all_and_autoplace_with_undo(win):
    d = win.document
    n = win.move_all_outside()
    assert n == 2                                    # X1 заблокирован
    x0, _y0, x1, _y1 = bm.edge_bbox(d.board)
    for ref in ("DD1", "R1"):
        assert bm.fp_bbox(d.board.footprint(ref))[0] >= x1     # справа от контура
    assert d.board.footprint("X1").x == pytest.approx(83.74888)
    win.undo()
    assert d.board.footprint("DD1").x == pytest.approx(65.00114)
    win.move_all_outside()
    assert win.autoplace_all() == 0                  # все поместились
    for ref in ("DD1", "R1"):
        b = bm.fp_bbox(d.board.footprint(ref))
        assert b[0] >= x0 and b[2] <= x1
    # без контура авторазмещение отказывает с сообщением, плата не меняется
    d.board.edges.clear()
    d.touch()
    errors = []
    win.show_error = lambda t, m: errors.append(m)
    before = [(f.x, f.y) for f in d.board.footprints]
    assert win.autoplace_all() == -1 and errors
    assert [(f.x, f.y) for f in d.board.footprints] == before


def test_clear_tracks(win):
    d = win.document
    win.autoroute(())
    assert d.board.tracks
    assert win.clear_tracks() and not d.board.tracks and not d.board.vias and d.unrouted == 12
    win.undo()
    assert d.unrouted == 0


# ---------------------------------------------------------------------------------------------
# выбор и удаление дорожек, ширина, классы цепей
# ---------------------------------------------------------------------------------------------

def test_select_track_edit_width_delete(win):
    d, c = win.document, win.canvas
    win.autoroute(("Power",))
    t = d.board.tracks[0]
    mx, my = (t.x1 + t.x2) / 2, (t.y1 + t.y2) / 2
    c.set_layer(t.layer)
    click(win, mx, my)
    assert d.selected.kind == "track" and d.selected.obj is t
    assert c.hl_net == t.net
    sp = win.selection_panel
    sp.tr_width.setValue(0.6)
    assert d.board.tracks[0].w == pytest.approx(0.6)
    n = len(d.board.tracks)
    QTest.keyClick(c, Qt.Key.Key_Delete)
    assert len(d.board.tracks) == n - 1 and d.selected is None
    win.undo()
    assert len(d.board.tracks) == n


def test_delete_via_and_edge(win):
    d = win.document
    d.push_undo()
    d.board.vias.append(kb.Via(60.0, 60.0, 0.9, 0.4, 0))
    d.touch()
    click(win, 60.0, 60.0)
    assert d.selected.kind == "via"
    assert win.act_delete.isEnabled()
    win.act_delete.trigger()
    assert not d.board.vias
    x0, y0, x1, y1 = bm.edge_bbox(d.board)
    n = len(d.board.edges)
    click(win, (x0 + x1) / 2, y0)                    # верхняя сторона контура
    assert d.selected.kind == "edge"
    win.delete_selected()
    assert len(d.board.edges) == n - 1


def test_net_class_table_edits_and_undo(win):
    d = win.document
    t = win.class_table
    t.set_value(1, "width", 0.9)
    assert d.board.classes[1].width == pytest.approx(0.9) and d.is_modified
    t.set_value(0, "clearance", 0.35)
    assert d.board.classes[0].clearance == pytest.approx(0.35)
    win.undo()
    assert d.board.classes[0].clearance != pytest.approx(0.35)
    assert d.board.classes[1].width == pytest.approx(0.9)
    t.item(1, 1).setText("абв")                    # не число — отказ, таблица перечитана
    assert d.board.classes[1].width == pytest.approx(0.9) and t.item(1, 1).text() == "0.9"
    # новая ширина используется ручной трассировкой
    win.act_route_tool.trigger()
    click(win, *pad_xy(win, "X1", "1"))            # GND: класс Power
    assert win.canvas.route.w == pytest.approx(0.9)
    win.canvas.end_route()


# ---------------------------------------------------------------------------------------------
# контур платы
# ---------------------------------------------------------------------------------------------

def test_outline_rect_dialog_uses_board_origin(win):
    d = win.document
    ox, oy = win.board_origin()
    assert (ox, oy) == pytest.approx((49.9999, 49.9999), abs=1e-3)
    seen = {}

    def fake_exec(dlg):
        assert isinstance(dlg, RectOutlineDialog)
        seen["origin"], seen["size"] = dlg.origin, dlg.size_mm()
        dlg.set_size(60.0, 40.0)
        return True

    win.exec_dialog = fake_exec
    assert win.outline_rect_interactive()
    assert seen["size"] == pytest.approx((50.0, 50.0), abs=0.01)
    edges = d.board.edges
    assert len(edges) == 4 and all(e.type == "line" for e in edges)
    b = bm.edge_bbox(d.board)
    assert (b[0], b[1]) == pytest.approx((ox, oy), abs=0.01)
    assert (b[2] - b[0], b[3] - b[1]) == pytest.approx((60.0, 40.0), abs=0.01)
    assert d.is_modified
    win.undo()
    assert bm.edge_bbox(d.board)[2] - bm.edge_bbox(d.board)[0] == pytest.approx(50.0, abs=0.01)
    # отмена в диалоге ничего не меняет
    win.exec_dialog = lambda dlg: False
    assert win.outline_rect_interactive() is False


def test_outline_rect_on_board_without_outline_starts_at_zero(win):
    d = win.document
    d.board.edges.clear()
    d.touch()
    assert win.board_origin() == (0.0, 0.0)
    assert win.outline_rect(30.0, 20.0)
    b = bm.edge_bbox(d.board)
    assert (b[0], b[1]) == pytest.approx((0, 0), abs=0.01)
    assert (b[2], b[3]) == pytest.approx((30, 20), abs=0.01)
    assert win.outline_rect(0, 10) is False


def test_outline_line_tool_chain_on_10mm_grid(win):
    d, c = win.document, win.canvas
    d.board.edges.clear()
    d.touch()
    d.set_board(d.board, d.path)                      # чистое состояние
    win.act_outline_line.trigger()
    assert c.tool == "outline" and c.grid == 10.0 and win.grid_combo.currentData() == 10.0
    pts = [(50, 50), (110, 50), (110, 90), (50, 90)]
    for x, y in pts:
        click(win, x + 0.7, y - 0.8)                  # щелчки мимо узлов — привязка к сетке 10 мм
    assert len(d.board.edges) == 3 and c.outline_last == pytest.approx((50.0, 90.0), abs=0.01)
    e0 = d.board.edges[0]
    assert (e0.x1, e0.y1, e0.x2, e0.y2) == pytest.approx((50, 50, 110, 50), abs=0.01)
    QTest.keyClick(c, Qt.Key.Key_Escape)              # Esc заканчивает цепочку
    assert c.outline_last is None and c.tool == "outline" and len(d.board.edges) == 3
    win.undo()                                        # вся цепочка — одно действие
    assert not d.board.edges
    win.act_outline_line.trigger()
    click(win, 50, 50)
    QTest.keyClick(c, Qt.Key.Key_Escape)              # ни одной линии — отмена снята
    assert not d.can_undo
    win.tool_actions["select"].trigger()
    assert c.tool == "select" and c.grid == 1.25      # сетка возвращена


def test_outline_line_closing_ends_chain(win):
    d, c = win.document, win.canvas
    d.board.edges.clear()
    d.touch()
    win.act_outline_line.trigger()
    for x, y in ((0, 0), (20, 0), (20, 10), (0, 0)):
        click(win, x, y)
    assert len(d.board.edges) == 3 and c.outline_last is None      # замкнули — цепочка закончена
    assert bm.outline_polygon(d.board) is not None


# ---------------------------------------------------------------------------------------------
# файлы: запись, Gerber, закрытие
# ---------------------------------------------------------------------------------------------

def test_save_and_reparse(win, tmp_path):
    d = win.document
    win.autoroute(("Power",))
    click(win, *pad_xy(win, "DD1", "2"))
    win.selection_panel.fp_x.setValue(70.0)
    win.selection_panel.fp_angle.setValue(90)
    t_count = len(d.board.tracks)
    win.class_table.set_value(1, "width", 0.7)
    assert d.is_modified and win.isWindowModified()
    assert win.save() and not d.is_modified and not win.isWindowModified()
    again = kb.load(d.path)
    fp = again.footprint("DD1")
    assert fp.x == pytest.approx(70.0, abs=0.01) and fp.rot == 90
    assert len(again.tracks) == t_count
    assert again.classes[1].width == pytest.approx(0.7, abs=0.002)   # в файле — целые IU
    assert kb.dumps(again) == kb.dumps(kb.loads(kb.dumps(again)))
    # «Сохранить как» без расширения добавляет его по формату
    target = tmp_path / "копия"
    assert win.save_as(target)
    assert (tmp_path / "копия.brd").is_file() and win.document.path.name == "копия.brd"
    assert kb.load(tmp_path / "копия.brd").footprint("DD1").rot == 90


def test_save_as_interactive_and_kicad_pcb(qtbot, tmp_path):
    w = BoardWindow()
    qtbot.addWidget(w)
    w.show()
    src = tmp_path / "v7.kicad_pcb"
    shutil.copy(V7, src)
    assert w.open_board(src)
    n0 = len(w.board.tracks)
    w.autoroute(())
    out = tmp_path / "out.kicad_pcb"
    w.ask_save_file = lambda title, flt, sug: str(out)
    assert w.save_as_interactive()
    again = kb.load(out)
    assert again.format == "kicad_pcb" and len(again.tracks) >= n0
    assert len(again.footprints) == len(w.board.footprints)


def test_save_unchanged_is_identical(win):
    d = win.document
    original = Path(d.path).read_bytes()
    assert win.save()
    assert Path(d.path).read_bytes() == original


def test_export_gerbers_to_folder(win, tmp_path):
    out = tmp_path / "gerber"
    win.ask_directory = lambda title: str(out)
    win.autoroute(())
    files = win.export_gerbers_interactive()
    names = sorted(Path(f).name for f in files)
    assert names == sorted(["346_8-F_Cu.gbr", "346_8-B_Cu.gbr", "346_8-F_Mask.gbr", "346_8-B_Mask.gbr",
                            "346_8-F_SilkS.gbr", "346_8-Edge_Cuts.gbr", "346_8.drl"])
    for f in files:
        assert Path(f).stat().st_size > 50
    assert "Gerber" in win.statusBar().currentMessage()
    win.ask_directory = lambda title: None
    assert win.export_gerbers_interactive() == []


def test_close_with_unsaved_changes(win):
    d = win.document
    win.rotate_selected()
    click(win, *pad_xy(win, "R1", "1"))
    win.rotate_selected()
    assert d.is_modified
    answers = iter(["cancel", "discard"])
    win.ask_save_changes = lambda: next(answers)
    assert win.close() is False and win.isVisible()          # «Отмена»
    assert win.close() is True and not win.isVisible()       # «Не сохранять»


def test_close_saves_on_request(win):
    d = win.document
    click(win, *pad_xy(win, "R1", "1"))
    win.rotate_selected()
    win.ask_save_changes = lambda: "save"
    assert win.close()
    assert kb.load(d.path).footprint("R1").rot == 90


def test_open_other_board_asks_about_changes(win, tmp_path):
    click(win, *pad_xy(win, "R1", "1"))
    win.rotate_selected()
    other = tmp_path / "v4.kicad_pcb"
    shutil.copy(V4, other)
    win.ask_save_changes = lambda: "cancel"
    assert win.open_board(other) is False and win.document.path.name == "346_8.brd"
    win.ask_save_changes = lambda: "discard"
    assert win.open_board(other) and win.board.format == "kicad_pcb" and not win.document.is_modified
    win.ask_open_file = lambda t, f: None
    assert win.open_board_interactive() is False


# ---------------------------------------------------------------------------------------------
# вид
# ---------------------------------------------------------------------------------------------

def test_zoom_at_cursor_and_pan(win):
    c = win.canvas
    p = QPointF(300, 200)
    before = c.screen_to_world(p)
    s0 = c.scale
    ev = QWheelEvent(p, c.mapToGlobal(p), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton, NOMOD,
                     Qt.ScrollPhase.NoScrollPhase, False)
    c.wheelEvent(ev)
    assert c.scale > s0
    after = c.screen_to_world(p)
    assert (after.x(), after.y()) == pytest.approx((before.x(), before.y()), abs=1e-6)   # точка под курсором на месте
    ox, oy = c.ox, c.oy
    mid = Qt.MouseButton.MiddleButton
    QTest.mousePress(c, mid, NOMOD, QPoint(400, 300))
    QTest.mouseMove(c, QPoint(450, 330))
    QTest.mouseRelease(c, mid, NOMOD, QPoint(450, 330))
    assert c.ox == pytest.approx(ox - 50 / c.scale) and c.oy == pytest.approx(oy - 30 / c.scale)
    QTest.keyClick(c, Qt.Key.Key_Home)
    c.set_visible("rats", False)
    c.set_visible("silk", False)
    assert not c.grab().toImage().isNull()


def test_grid_combo_and_cursor_status(win):
    c = win.canvas
    i = win.grid_combo.findData(0.5)
    win.grid_combo.setCurrentIndex(i)
    assert c.grid == 0.5
    assert c.snap(10.26) == pytest.approx(10.5, abs=0.01)
    assert [win.grid_combo.itemData(k) for k in range(win.grid_combo.count())] == [0.25, 0.5, 1.25, 2.5, 10.0, 1.27]
    QTest.mouseMove(c, pos(win, 70.0, 80.0))
    nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", win.coords_label.text())]
    assert nums == pytest.approx([70.0, 80.0], abs=1.0 / c.scale)
    win.act_route_tool.trigger()
    assert "площадке" in win.hint_label.text()
    QTest.keyClick(c, Qt.Key.Key_Escape)             # Esc без дорожки — инструмент «Выбор»
    assert c.tool == "select" and win.tool_actions["select"].isChecked()
    QTest.keyClick(c, Qt.Key.Key_X)
    assert c.tool == "route"
    QTest.keyClick(c, Qt.Key.Key_S)
    assert c.tool == "select"
    win.check45.setChecked(False)
    assert not c.ortho45


# ---------------------------------------------------------------------------------------------
# точки входа
# ---------------------------------------------------------------------------------------------

def test_main_window_menu_opens_board_editor(qtbot, tmp_path):
    from kicadfp.gui.mainwindow import MainWindow
    mw = MainWindow(settings=QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat),
                    restore_settings=False)
    qtbot.addWidget(mw)
    assert "Открыть редактор плат…" in [a.text() for a in mw.menu_file.actions()]
    path = tmp_path / "346_8.brd"
    shutil.copy(BRD, path)
    mw.ask_open_file = lambda t, f: str(path)
    bw = mw.open_board_editor()
    qtbot.addWidget(bw)
    assert isinstance(bw, BoardWindow) and bw.isVisible() and bw.board is not None
    mw.ask_open_file = lambda t, f: None
    assert mw.open_board_editor() is None
    bw.close()


def test_cli_board_subcommand(capsys, monkeypatch, tmp_path):
    calls = []
    fake = types.ModuleType("kicadfp.gui.board_window")
    fake.main = lambda argv: calls.append(argv) or 0
    monkeypatch.setitem(sys.modules, "kicadfp.gui.board_window", fake)
    assert cli.main(["board", str(BRD)]) == 0 and calls == [[str(BRD)]]
    assert cli.main(["board"]) == 0 and calls[-1] == []
    capsys.readouterr()
    assert cli.main(["board", str(tmp_path / "нет.brd")]) == 2
    assert "не найден" in capsys.readouterr().err
    assert cli.main(["--help"]) == 0
    assert "board" in capsys.readouterr().out


def test_board_window_main_function(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication

    from kicadfp.gui import board_window as bwmod
    path = tmp_path / "b.brd"
    shutil.copy(BRD, path)
    opened = []

    def fake_exec(self):
        for w in QApplication.topLevelWidgets():
            if isinstance(w, BoardWindow) and w.document.path == path.resolve():
                opened.append(w)
        return 0

    monkeypatch.setattr(QApplication, "exec", fake_exec)
    assert bwmod.main([str(path)]) == 0
    assert opened and opened[0].board is not None
    qtbot.addWidget(opened[0])
    assert bwmod.main(["-h"]) == 0


# ---------------------------------------------------------------------------------------------
# снимок окна для документации
# ---------------------------------------------------------------------------------------------

def test_screenshot_after_autoroute(win):
    """Снимок окна с платой 346_8 после автотрассировки -> docs/img/gui_board.png."""
    win.resize(1400, 850)
    win.autoroute(())
    win.run_drc()
    click(win, *pad_xy(win, "DD1", "3"))
    win.canvas.set_layer("F")
    win.canvas.fit()
    QTest.qWait(30)
    img = win.grab()
    assert not img.isNull() and img.width() >= 1000
    SCREENSHOT.parent.mkdir(parents=True, exist_ok=True)
    assert img.save(str(SCREENSHOT), "PNG")
    assert SCREENSHOT.stat().st_size > 5000


def test_open_footprint_editor_from_board_window(win, qtbot):
    """«Файл → Редактор корпусов…» показывает главное окно этапа 1; повторный вызов — то же окно."""
    from kicadfp.gui.mainwindow import MainWindow
    fw = win.open_footprint_editor()
    qtbot.addWidget(fw)
    assert isinstance(fw, MainWindow) and fw.isVisible()
    assert win.open_footprint_editor() is fw
    assert win.act_fp_editor in win.menu_file.actions()
