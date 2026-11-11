"""Единое окно WorkspaceWindow (pytest-qt, offscreen): создание окна, открытие платы и корпуса
во вкладках, смена меню при переключении вкладок, сочетания клавиш неактивных вкладок,
закрытие вкладок (с вопросом о несохранённых изменениях), недавние файлы, «Редактор
корпусов…» платы, режим «Библиотеки», тема, настройки и точки входа."""

from __future__ import annotations

import os
import shutil
import sys
import types
import importlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QSettings  # noqa: E402

from kicadfp import cli  # noqa: E402
from kicadfp.gui.board_window import BoardWindow  # noqa: E402
from kicadfp.gui.mainwindow import MainWindow  # noqa: E402
from kicadfp.gui.theme import build_stylesheet, initial_theme, make_icon, theme_colors  # noqa: E402
from kicadfp.gui.workspace import MODES, WorkspaceWindow  # noqa: E402

from .conftest import FIXTURES  # noqa: E402

pytestmark = pytest.mark.gui

BRD = FIXTURES / "boards" / "346_8.brd"
DIP_LIB = FIXTURES / "kicad8" / "Package_DIP.pretty"
DIP14 = DIP_LIB / "DIP-14_W7.62mm.kicad_mod"
DIP8 = DIP_LIB / "DIP-8_W7.62mm.kicad_mod"


def _settings(tmp_path) -> QSettings:
    return QSettings(str(tmp_path / "ws.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def ws(qtbot, tmp_path):
    """Окно с настройками во временном INI; диалоги подменены."""
    w = WorkspaceWindow(settings=_settings(tmp_path), restore_settings=False, theme="dark")
    qtbot.addWidget(w)
    w.show_error = lambda t, m: pytest.fail(f"{t}: {m}")
    answers: list[str] = []
    w.answers = answers

    def prepare(child):
        child.show_error = lambda t, m: pytest.fail(f"{t}: {m}")
        child.ask_save_changes = lambda: answers.pop(0) if answers else "discard"
    w.prepare_child = prepare
    w.resize(1200, 800)
    w.show()
    yield w
    w.answers.extend(["discard"] * 10)
    w.close()


@pytest.fixture
def brd(tmp_path):
    p = tmp_path / "346_8.brd"
    shutil.copy(BRD, p)
    return p


@pytest.fixture
def dip(tmp_path):
    lib = tmp_path / "Lib.pretty"
    lib.mkdir()
    shutil.copy(DIP14, lib / DIP14.name)
    shutil.copy(DIP8, lib / DIP8.name)
    return lib / DIP14.name


def test_window_created(ws):
    assert ws.mode == "start"
    assert list(ws.mode_bar.buttons) == list(MODES)
    assert ws.menu_titles() == ["Файл", "Окно", "Справка"]
    assert ws.active_document() is None
    for mode in MODES:
        ws.set_mode(mode)
        assert ws.mode == mode and ws.mode_bar.buttons[mode].isChecked()
    with pytest.raises(ValueError):
        ws.set_mode("нет")


def test_open_board_and_footprint_tabs(ws, brd, dip):
    b = ws.open_board(brd)
    assert isinstance(b, BoardWindow) and b.board is not None
    assert ws.mode == "board" and ws.board_tabs.count() == 1
    assert ws.board_tabs.tabText(0) == "346_8.brd"
    assert ws.active_document() is b
    assert "Трассировка" in ws.menu_titles() and "Корпус" not in ws.menu_titles()
    assert not b.menuBar().isVisible()

    f = ws.open_footprint(dip)
    assert isinstance(f, MainWindow) and f.document.fp is not None
    assert ws.mode == "footprint" and ws.footprint_tabs.count() == 1
    assert ws.footprint_tabs.tabText(0) == dip.stem
    titles = ws.menu_titles()
    assert "Корпус" in titles and "Трассировка" not in titles
    assert titles[0] == "Файл" and titles[-2:] == ["Окно", "Справка"]
    # то же — без новой вкладки
    assert ws.open_footprint(dip) is f and ws.footprint_tabs.count() == 1
    assert ws.open_path(brd) and ws.board_tabs.count() == 1 and ws.mode == "board"
    assert ws.find_document(dip) is f


def test_switching_changes_menus_and_shortcuts(ws, brd, dip):
    b = ws.open_board(brd)
    f = ws.open_footprint(dip)
    # активна вкладка корпуса: сочетания платы сняты
    assert f.act_save.shortcuts() and not b.act_save.shortcuts()
    file_texts = [a.text() for a in ws.menu_file.actions()]
    assert "Экспорт SVG…" in file_texts and "Экспорт Gerber и сверловки…" not in file_texts
    ws.set_mode("board")
    assert b.act_save.shortcuts() and not f.act_save.shortcuts()
    assert "Плата" in ws.menu_titles()
    file_texts = [a.text() for a in ws.menu_file.actions()]
    assert "Экспорт Gerber и сверловки…" in file_texts
    ws.set_mode("library")
    assert not b.act_save.shortcuts() and not f.act_save.shortcuts()
    assert "Библиотека" in ws.menu_titles()
    # общие сочетания у встроенных окон сняты насовсем
    ws.set_mode("board")
    assert not b.act_open.shortcuts() and not b.act_close.shortcuts()
    ws.set_mode("footprint")
    assert not f.act_new.shortcuts() and not f.act_quit.shortcuts()


def test_modified_star_and_close_tab(ws, brd):
    b = ws.open_board(brd)
    b.document.push_undo()
    b.document.touch()
    assert ws.board_tabs.tabText(0) == "346_8.brd *"
    ws.answers.append("cancel")
    assert not ws.close_current_tab()
    assert ws.board_tabs.count() == 1
    ws.answers.append("discard")
    assert ws.close_current_tab()
    assert ws.board_tabs.count() == 0 and ws.active_document() is None
    assert ws.menu_titles() == ["Файл", "Окно", "Справка"]


def test_close_unmodified_footprint(ws, dip):
    f = ws.open_footprint(dip)
    assert ws.close_document(f)
    assert ws.footprint_tabs.count() == 0


def test_recent_files(ws, tmp_path, brd, dip):
    ws.open_board(brd)
    ws.open_footprint(dip)
    assert ws.recent_files()[:2] == [str(dip), str(brd)]
    assert [a.data() for a in ws.recent_actions()][:2] == [str(dip), str(brd)]
    assert ws.start_page.recent_paths()[:2] == [str(dip), str(brd)]
    w2 = WorkspaceWindow(settings=_settings(tmp_path))
    try:
        assert w2.recent_files()[:2] == [str(dip), str(brd)]
    finally:
        w2.deleteLater()
    missing = tmp_path / "нет.brd"
    ws.add_recent_file(missing)
    errors = []
    ws.show_error = lambda t, m: errors.append(t)
    assert not ws.open_recent(str(missing))
    assert errors and str(missing) not in ws.recent_files()
    ws.clear_recent_files()
    assert ws.recent_files() == [] and ws.recent_actions() == []


def test_footprint_editor_from_board_opens_tab(ws, brd, dip):
    b = ws.open_board(brd)
    fe = b.open_footprint_editor()
    assert isinstance(fe, MainWindow) and ws.mode == "footprint"
    assert ws.footprint_tabs.count() == 1 and fe.document.fp is None
    # через пункт меню — та же вкладка
    ws.set_mode("board")
    b.act_fp_editor.trigger()
    assert ws.mode == "footprint" and ws.footprint_tabs.count() == 1
    # пустая вкладка используется для открытого корпуса
    assert ws.open_footprint(dip) is fe and ws.footprint_tabs.count() == 1


def test_library_mode(ws, tmp_path, dip):
    assert ws.open_library(dip.parent)
    assert ws.mode == "library"
    page = ws.library_page
    assert sorted(page.visible_names()) == sorted([DIP14.stem, DIP8.stem])
    page.filter_edit.setText("dip-8")
    assert page.visible_names() == [DIP8.stem]
    page.filter_edit.clear()
    assert ws.library_tree.select_path(dip)
    assert page.preview_path == dip and page.preview_document.fp is not None
    page.open_button.click()
    assert ws.mode == "footprint" and ws.footprint_tabs.count() == 1
    assert str(dip.parent) in ws.recent_files()


def test_new_documents(ws):
    b = ws.new_board()
    assert b.board is not None and len(b.board.edges) == 4
    assert ws.board_tabs.count() == 1 and ws.mode == "board"
    ws.ask_text = lambda *a: "MyFp"
    f = ws.new_footprint_interactive()
    assert f is not None and f.document.fp.name == "MyFp"
    assert ws.footprint_tabs.tabText(0) == "MyFp"


def test_open_path_dispatch_and_errors(ws, brd, tmp_path):
    errors = []
    ws.show_error = lambda t, m: errors.append(m)
    bad = tmp_path / "x.txt"
    bad.write_text("x")
    assert not ws.open_path(bad) and "Неизвестный тип" in errors[-1]
    assert not ws.open_path(tmp_path / "нет.brd")
    assert ws.open_paths([brd, DIP_LIB])
    assert ws.board_tabs.count() == 1 and ws.mode == "library"


def test_theme_and_settings(ws, tmp_path):
    ws.set_theme("light")
    assert ws.theme == "light" and ws.theme_actions["light"].isChecked()
    assert theme_colors("light").window in ws.styleSheet()
    ws.toggle_theme()
    assert ws.theme == "dark"
    ws.set_mode("library")
    ws.save_settings()
    w2 = WorkspaceWindow(settings=_settings(tmp_path))
    try:
        assert w2.mode == "library" and w2.theme == "dark"
    finally:
        w2.deleteLater()
    with pytest.raises(ValueError):
        ws.set_theme("purple")


def test_theme_helpers(monkeypatch):
    monkeypatch.delenv("KICADFP_THEME", raising=False)
    assert initial_theme() == "dark"
    assert initial_theme(saved="light") == "light"
    monkeypatch.setenv("KICADFP_THEME", "light")
    assert initial_theme(saved="dark") == "light"
    assert initial_theme("dark") == "dark"
    for t in ("dark", "light"):
        assert "#ModeBar" in build_stylesheet(t)
        assert not make_icon("board", t).isNull()


def test_cli_gui_uses_workspace(capsys, monkeypatch):
    calls = []
    fake = types.ModuleType("kicadfp.gui")
    fake.main = lambda argv: calls.append(("legacy", argv)) or 0
    fake.workspace_main = lambda argv: calls.append(("ws", argv)) or 0
    monkeypatch.setitem(sys.modules, "kicadfp.gui", fake)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: object())
    assert cli.main(["gui", str(BRD)]) == 0
    assert cli.main(["gui", "--legacy"]) == 0
    assert calls == [("ws", [str(BRD)]), ("legacy", [])]


def test_workspace_main_help(capsys):
    import kicadfp.gui as gui
    assert gui.workspace_main(["--help"]) == 0
    assert "Единое окно" in capsys.readouterr().out
