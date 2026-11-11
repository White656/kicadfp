"""Автотрассировка из интерфейса и отложенный пересчёт при перетаскивании (offscreen)."""

from __future__ import annotations

import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("pytestqt")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QToolButton  # noqa: E402

from kicadfp import board as kb  # noqa: E402
from kicadfp.gui.board_document import TOUCH_DELAY_MS  # noqa: E402
from kicadfp.gui.board_window import BoardWindow  # noqa: E402

from ._board_helpers import BRD  # noqa: E402

pytestmark = pytest.mark.gui


@pytest.fixture
def win(qtbot, tmp_path):
    path = tmp_path / "346_8.brd"
    shutil.copy(BRD, path)
    w = BoardWindow()
    qtbot.addWidget(w)
    w.resize(1000, 700)
    w.show()
    w.show_error = lambda title, text: pytest.fail(f"{title}: {text}")
    w.ask_save_changes = lambda: "discard"
    assert w.open_board(path)
    return w


def _button(w, text):
    for b in w.toolbar.findChildren(QToolButton):
        if b.defaultAction() is not None and b.defaultAction().text() == text:
            return b
    raise AssertionError(text)


def test_autoroute_toolbar_click_routes_and_reports(win, qtbot):
    QTest.mouseClick(_button(win, "Автотрасс. всё"), Qt.MouseButton.LeftButton)
    assert win.document.unrouted == 0 and win.board.tracks
    assert "разведено 12 из 12" in win.statusBar().currentMessage()
    assert win.canvas.failed == []


def test_autoroute_shortcut_action(win):
    assert win.act_auto_all.shortcut().toString() == "Ctrl+Shift+R"
    win.act_auto_all.trigger()
    assert win.document.unrouted == 0


def test_autoroute_outside_board_reports_and_highlights(win):
    kb.move_all_outside(win.board)
    win.document.touch()
    res = win.autoroute(())
    assert res.ok == 0 and res.failed
    text = win.statusBar().currentMessage()
    assert "разведено 0 из" in text and "вне контура" in text
    assert win.canvas.failed            # неразведённые подсвечены
    assert win.board.tracks == []       # ничего не испорчено


def test_drag_recompute_is_debounced(win, qtbot):
    doc = win.document
    calls = []
    doc.changed.connect(lambda: calls.append(1))
    fp = next(f for f in win.board.footprints if not f.locked)
    for i in range(10):
        fp.x += 0.5
        doc.touch_deferred()
    assert calls == [] and doc.touch_pending
    qtbot.wait(TOUCH_DELAY_MS + 150)
    assert len(calls) == 1 and not doc.touch_pending


def test_static_cache_reused_between_paints(win):
    c = win.canvas
    c.repaint()
    pm = c._static_pm
    assert pm is not None
    c.repaint()
    assert c._static_pm is pm          # без изменений слой не перерисовывается
    win.document.touch(mark=False)
    c.repaint()
    assert c._static_pm is not pm


def test_failed_summary_names_pads_and_shows_in_status(win):
    """Неразведённая связь в итоге — с площадками «REF:pad — REF:pad»; итог виден в строке состояния."""
    b = win.board
    kb.conn_autoplace(b, grid=1.27, edge_margin=0.5, spacing=1.0)
    win._doc.touch()
    res = win.autoroute(skip=())
    assert res is not None and res.ok > 0
    text = win.last_autoroute_text
    assert win.statusBar().currentMessage() == text
    for e in res.failed:
        assert f"{e.a.item.ref} — {e.b.item.ref}" in text
