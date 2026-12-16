"""Док-панель «Размещение по связности» (:mod:`kicadfp.gui.placement_panel`): pytest-qt,
платформа offscreen, плата ``tests/fixtures/boards/346_8.brd`` (копия во временном каталоге).
Сценарии: шаг меняет позицию и пишет журнал, отмена и повтор, «До конца», «Сброс», протокол
.md/.csv, исключение цепей питания, оверлей канвы и строка состояния; параллельный режим и
«Сравнить 1 и N процессов»; обратное размещение (3.4) — одна операция отмены, вкладка,
ошибка нехватки позиций, закреплённые корпуса, оптимизация после него."""

from __future__ import annotations

import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from kicadfp.board import conn_placement as cp  # noqa: E402
from kicadfp.board.model import edge_bbox, fp_bbox  # noqa: E402
from kicadfp.gui.board_document import Sel  # noqa: E402
from kicadfp.gui.board_window import BoardWindow  # noqa: E402
from kicadfp.gui.placement_panel import PlacementPanel, board_poses, default_workers  # noqa: E402

from ._board_helpers import BRD  # noqa: E402

pytestmark = pytest.mark.gui


@pytest.fixture
def win(qtbot, tmp_path):
    path = tmp_path / "346_8.brd"
    shutil.copy(BRD, path)
    w = BoardWindow()
    qtbot.addWidget(w)
    w.resize(1400, 850)
    w.show()
    w.show_error = lambda title, text: pytest.fail(f"{title}: {text}")
    w.ask_save_changes = lambda: "discard"
    assert w.open_board(path)
    return w


@pytest.fixture
def panel(win) -> PlacementPanel:
    p = win.show_conn_placement()
    assert win.dock_placement.isVisible()
    return p


def fp_pos(win, ref):
    fp = next(f for f in win.board.footprints if f.ref == ref)
    return fp.x, fp.y


def test_menu_action_and_initial_state(win):
    acts = [a.text() for a in win.menu_place.actions()]
    assert "Размещение по связности…" in acts
    assert not win.dock_placement.isVisible()
    win.act_conn_place.trigger()
    p = win.placement_panel
    assert win.dock_placement.isVisible()
    assert not p.active and p.total_steps == 2
    # формулы в комбобоксе, по умолчанию 3.3.6
    texts = [p.rule_combo.itemText(i) for i in range(p.rule_combo.count())]
    for f in ("3.3.1", "3.3.3", "3.3.4", "3.3.5", "3.3.6"):
        assert any(f in t for t in texts)
    assert p.rule == "relative"
    # матрица R: X1–DD1 = 8, ненулевые подсвечены
    t = p.matrix_table
    assert t.rowCount() == 3 and t.item(0, 1).text() == "8"
    assert t.item(0, 1).background().color().alpha() > 0
    assert p.nets_table.rowCount() >= 3


def test_step_moves_and_logs(win, panel):
    before = fp_pos(win, "DD1")
    rec = panel.step()
    assert rec is not None and rec.ref == "DD1" and not rec.failed
    assert fp_pos(win, "DD1") == (rec.x, rec.y) != before
    assert win.document.is_modified and win.document.can_undo
    assert panel.steps_table.rowCount() == 1
    assert panel.steps_table.item(0, 1).text() == "DD1"
    # c_i: выбранный выделен
    assert panel.c_table.item(0, 0).text() == "DD1"
    assert panel.c_table.item(0, 0).font().bold()
    # строка состояния
    assert panel.status_text.startswith("Шаг 1/2, элемент DD1, L = ")
    assert "суммарная длина" in panel.status_text
    assert win.placement_label.text() == panel.status_text
    # оверлей: текущий, размещённые, тепловая карта
    ov = win.canvas.overlay
    assert ov is not None and ov.current == "DD1" and "X1" in ov.fixed
    assert ov.heat and ov.best is not None
    assert min(c for _x, _y, c in ov.heat) == pytest.approx(rec.cost)
    # параметры заблокированы на время сессии
    assert not panel.rule_combo.isEnabled()
    win.canvas.grab()      # отрисовка с оверлеем и легендой не падает
    panel.heat_check.setChecked(False)
    assert not win.canvas.overlay.show_heat
    win.canvas.grab()


def test_undo_redo_one_operation_per_step(win, panel):
    origin = board_poses(win.board)
    panel.step()
    after1 = board_poses(win.board)
    panel.step()
    assert panel.step_count == 2
    assert win.undo()
    assert board_poses(win.board) == after1
    assert panel.step_count == 1 and panel.steps_table.rowCount() == 1
    assert win.undo()
    assert board_poses(win.board) == origin
    assert panel.step_count == 0 and win.canvas.overlay is None
    assert win.redo()
    assert panel.step_count == 1 and board_poses(win.board) == after1
    # шаг после отмены переписывает «хвост» и совпадает с прежним (алгоритм детерминирован)
    panel.step()
    assert panel.step_count == 2 and panel.placer.done


def test_run_all_places_everything(win, panel):
    n = panel.run_all()
    assert n == 2 and panel.placer.done and not panel.placer.failed
    assert panel.steps_table.rowCount() == 2
    assert not panel.step_button.isEnabled()
    res = panel.placer.result()
    assert res.total_length < res.before_total_length
    assert "Шаг 2/2" in panel.status_text
    # «До конца» — одна операция отмены
    assert win.undo()
    assert panel.step_count == 0


def test_reset_restores_origin(win, panel):
    origin = board_poses(win.board)
    panel.step()
    assert panel.reset()
    assert board_poses(win.board) == origin
    assert not panel.active and panel.rule_combo.isEnabled()
    assert panel.steps_table.rowCount() == 0 and win.canvas.overlay is None
    # сброс отменяется
    assert win.undo()
    assert board_poses(win.board) != origin


def test_manual_edit_breaks_session(win, panel):
    panel.step()
    fp = next(f for f in win.board.footprints if f.ref == "R1")
    win.document.select(Sel("fp", fp))
    assert win.set_footprint_pose(fp.x + 5, fp.y, fp.rot)
    assert not panel.active
    assert "вручную" in panel.status_label.text()


def test_protocol_saved(win, panel, tmp_path):
    assert not panel.protocol_button.isEnabled()
    panel.run_all()
    md = tmp_path / "prot.md"
    win.ask_save_file = lambda title, flt, suggested: str(md)     # панель спрашивает через окно
    assert panel.save_protocol_interactive() == md
    text = md.read_text(encoding="utf-8")
    assert "DD1" in text and "R1" in text
    csv = panel.save_protocol(tmp_path / "prot.csv")
    assert ";" in csv.read_text(encoding="utf-8").splitlines()[0]
    # отказ от выбора файла
    win.ask_save_file = lambda title, flt, suggested: None
    assert panel.save_protocol_interactive() is None


def test_params_power_and_rule(win, panel):
    assert panel.exclude_power() >= 2          # GND, Vcc
    ignored = panel.ignored_nets()
    assert "GND" in ignored and "Vcc" in ignored
    m = cp.connection_matrix(win.board, ignore_nets=ignored)
    assert panel.matrix_table.item(0, 1).text() == f"{m.value('X1', 'DD1'):g}"
    panel.include_all_nets()
    assert panel.ignored_nets() == []
    panel.set_rule("vazhenin")
    panel.lam_spin.setValue(2)
    panel.set_net_weight("GND", 3)
    opts = panel.options()
    assert opts["rule"] == "vazhenin" and opts["lam"] == 2 and opts["weights"] == {"GND": 3.0}
    rec = panel.step()
    assert rec.rule == "vazhenin" and panel.placer.matrix.lam == 2


def test_new_board_ends_session(win, panel, tmp_path):
    panel.step()
    path = tmp_path / "again.brd"
    shutil.copy(BRD, path)
    assert win.open_board(path)
    assert not panel.active and win.canvas.overlay is None


def test_abc_params_and_lock_sync(win, panel):
    panel.edge_spin.setValue(1.0)
    panel.spacing_spin.setValue(2.0)
    panel.grid_spin.setValue(0.5)
    o = panel.options()
    assert (o["edge_margin"], o["spacing"], o["grid"]) == (1.0, 2.0, 0.5)
    assert panel.opt_params()["spacing"] == 2.0
    refs = [panel.fp_table.item(r, 1).text() for r in range(panel.fp_table.rowCount())]
    assert set(refs) == {fp.ref for fp in win.board.footprints}
    # флажок в таблице -> fp.locked, одна операция отмены
    r = refs.index("R1")
    panel.fp_table.item(r, 0).setCheckState(Qt.CheckState.Checked)
    assert "R1" in panel.locked_refs() and panel.total_steps == 1
    assert panel.first_combo.findData("R1") < 0
    win.undo()
    assert "R1" not in panel.locked_refs()
    assert panel.fp_table.item(r, 0).checkState() == Qt.CheckState.Unchecked
    # действие окна «Заблокировать» синхронизирует таблицу
    fp = next(f for f in win.board.footprints if f.ref == "R1")
    win.document.select(Sel("fp", fp))
    assert win.toggle_lock()
    assert panel.fp_table.item(r, 0).checkState() == Qt.CheckState.Checked
    # первый элемент
    panel.fp_table.item(r, 0).setCheckState(Qt.CheckState.Unchecked)
    panel.first_combo.setCurrentIndex(panel.first_combo.findData("R1"))
    assert panel.step().ref == "R1"


def test_optimize_buttons_compare_and_protocol(win, panel, tmp_path):
    panel.run_all()
    res = panel.optimize("pairs-matrix")
    assert res is not None and not panel.active
    assert "F = Σ r·d" in panel.result_label.text() and "мс" in panel.result_label.text()
    results = panel.compare_all()
    assert [r.method for r in results] == ["local", "pairs-classic", "pairs-matrix"]
    assert panel.compare_table.rowCount() == 3
    assert panel.delta_table.rowCount() == len(results[2].movable)
    out = panel.save_protocol(tmp_path / "p.md")
    text = out.read_text(encoding="utf-8")
    assert "DD1" in text and "Сравнение методов" in text and "через матрицы" in text
    assert panel.protocol_button.isEnabled()


def test_optimize_one_undo(win, panel):
    fp = next(f for f in win.board.footprints if f.ref == "DD1")
    win.document.select(Sel("fp", fp))
    win.set_footprint_pose(fp.x + 7.62, fp.y + 5.08, fp.rot)
    before = board_poses(win.board)
    n_undo = len(win.document._undo)
    res = panel.optimize("local")
    if res.moves:
        assert board_poses(win.board) != before
        assert len(win.document._undo) == n_undo + 1
        win.undo()
        assert board_poses(win.board) == before
    else:
        assert len(win.document._undo) == n_undo


def test_lab5_controls(panel):
    from kicadfp.board import conn_placement as cp
    panel.first_by_combo.setCurrentIndex(1)
    panel.first_at_combo.setCurrentIndex(1)
    panel.workers_spin.setValue(1)
    o = panel.options()
    assert (o["first_by"], o["first_at"], o["workers"]) == ("size", "top-left", 1)
    panel.set_pad_count_weights()
    expected = {k: v for k, v in cp.pad_count_weights(panel.doc.board).items()
                if round(v, 4) != 1.0}
    got = panel.options()["weights"]
    assert set(got) <= set(cp.pad_count_weights(panel.doc.board))
    assert len(got) >= len(expected) - 1


def test_parallel_checkbox(win, panel):
    assert panel.parallel_check.isChecked()
    assert panel.workers_spin.value() == default_workers() and panel.workers_spin.isEnabled()
    assert panel.options()["workers"] == default_workers()
    panel.parallel_check.setChecked(False)
    assert not panel.workers_spin.isEnabled() and panel.options()["workers"] == 1
    panel.parallel_check.setChecked(True)
    panel.workers_spin.setValue(1)
    assert panel.workers_spin.isEnabled() and panel.options()["workers"] == 1
    # на время сессии флажок и поле заблокированы, после «Сброса» — снова доступны
    panel.parallel_check.setChecked(False)
    panel.step()
    assert panel.placer.params["workers"] == 1
    assert not panel.parallel_check.isEnabled() and not panel.workers_spin.isEnabled()
    panel.reset()
    assert panel.parallel_check.isEnabled() and not panel.workers_spin.isEnabled()
    panel.parallel_check.setChecked(True)
    assert panel.workers_spin.isEnabled()


def test_compare_processes_leaves_board(win, panel):
    n = min(2, panel.workers_spin.maximum())
    panel.workers_spin.setValue(n)
    expect = n if n > 1 else default_workers()
    before = board_poses(win.board)
    n_undo = len(win.document._undo)
    modified = win.document.is_modified
    res = panel.compare_processes()
    assert res is not None and res.workers == expect and res.same
    assert res.t1 > 0 and res.tn > 0 and res.speedup > 0
    assert board_poses(win.board) == before
    assert len(win.document._undo) == n_undo and win.document.is_modified == modified
    t = panel.procs_table
    assert t.rowCount() == 2
    assert (t.item(0, 0).text(), t.item(1, 0).text()) == ("1", str(expect))
    assert t.item(0, 2).text() == "1"
    assert panel.tabs.currentWidget() is t
    text = panel.result_label.text()
    assert f"Сравнение: 1 и {expect} процессов" in text and "Результат совпадает" in text
    assert "<b>да</b>" in text
    # во время сессии: сессия и плата не меняются
    panel.step()
    mid = board_poses(win.board)
    n_undo = len(win.document._undo)
    res2 = panel.compare_processes()
    assert res2.same and panel.active and panel.step_count == 1
    assert board_poses(win.board) == mid and len(win.document._undo) == n_undo


def test_compare_processes_n1_uses_default(win, panel):
    panel.workers_spin.setValue(1)
    res = panel.compare_processes()
    assert res.workers == default_workers() and res.same


def test_reverse_place_one_undo_and_tab(win, panel, tmp_path):
    # исходная расстановка 346_8 уже лучше решётки из двух позиций (X1 — крупное препятствие),
    # поэтому сначала уводим DD1 в левый верхний угол платы: F растёт, обратное — уменьшает
    fp = next(f for f in win.board.footprints if f.ref == "DD1")
    eb, bb = edge_bbox(win.board), fp_bbox(fp)
    win.document.select(Sel("fp", fp))
    assert win.set_footprint_pose(fp.x + eb[0] + 1 - bb[0], fp.y + eb[1] + 1 - bb[1], fp.rot)
    before = board_poses(win.board)
    x1 = fp_pos(win, "X1")
    n_undo = len(win.document._undo)
    res = panel.reverse_place()
    assert res is not None and res.method == "reverse"
    assert board_poses(win.board) != before
    assert len(win.document._undo) == n_undo + 1
    assert fp_pos(win, "X1") == x1            # X1 закреплён (E₀)
    assert "X1" in res.fixed and set(res.placed) == {"DD1", "R1"}
    assert res.F_after < res.F_before
    assert res.slots_total >= len(res.placed)
    # вкладка «Обратное (3.4)»: от самого связанного к наименее связанному
    t = panel.reverse_table
    assert t.rowCount() == len(res.rows) == len(res.placed)
    assert [t.item(r, 0).text() for r in range(t.rowCount())] == [row.ref for row in res.rows]
    cs = [row.c for row in res.rows]
    assert cs == sorted(cs, reverse=True)
    assert panel.tabs.currentWidget() is t
    text = panel.result_label.text()
    assert "Обратное размещение (3.4)" in text and "F = Σ r·d" in text
    assert "Позиций m / корпусов n" in text and "резинок" in text
    assert panel.status_text.startswith("Обратное размещение (3.4): F ")
    # корпуса стоят центрами габаритов в центрах позиций
    for row in res.rows:
        fp = next(f for f in win.board.footprints if f.ref == row.ref)
        b = fp_bbox(fp)
        assert (b[0] + b[2]) / 2 == pytest.approx(row.x, abs=0.01)
        assert (b[1] + b[3]) / 2 == pytest.approx(row.y, abs=0.01)
    # протокол
    text = panel.save_protocol(tmp_path / "rev.md").read_text(encoding="utf-8")
    assert "c_i" in text and "d_j" in text
    assert panel.protocol_button.isEnabled()
    # одна операция отмены
    assert win.undo()
    assert board_poses(win.board) == before


def test_reverse_place_ends_session_keeps_protocol(win, panel, tmp_path):
    panel.step()
    assert panel.active
    res = panel.reverse_place()
    assert res is not None and not panel.active and panel.rule_combo.isEnabled()
    text = panel.save_protocol(tmp_path / "p.md").read_text(encoding="utf-8")
    assert "Шаг" in text and "d_j" in text


def test_reverse_place_error_leaves_board(win, panel):
    errors = []
    win.show_error = lambda title, text: errors.append((title, text))
    panel.edge_spin.setValue(50.0)
    before = board_poses(win.board)
    n_undo = len(win.document._undo)
    assert panel.reverse_place() is None
    assert errors and errors[0][0] == "Обратное размещение (3.4)"
    assert "недостаточно позиций" in errors[0][1]
    assert board_poses(win.board) == before and len(win.document._undo) == n_undo
    assert panel.reverse_table.rowCount() == 0


def test_reverse_place_locked_untouched(win, panel):
    assert panel.set_locked("R1", True)
    x1, r1 = fp_pos(win, "X1"), fp_pos(win, "R1")
    res = panel.reverse_place()
    assert res is not None and res.placed == ["DD1"] and set(res.fixed) == {"X1", "R1"}
    assert fp_pos(win, "X1") == x1 and fp_pos(win, "R1") == r1


def test_optimize_after_reverse(win, panel):
    rev = panel.reverse_place()
    assert rev is not None
    # решётка позиций крупная — локальные сдвиги на шаг С заметно уменьшают F
    loc = panel.optimize("local")
    assert loc.moves and loc.F_after < loc.F_before - 1.0
    assert loc.F_before == pytest.approx(rev.F_after)
    for meth in ("pairs-classic", "pairs-matrix"):
        res = panel.optimize(meth)
        assert res is not None
        if res.moves:
            assert res.F_after != pytest.approx(res.F_before)
    # «Сравнить все» от расстановки после обратного размещения (отмена локальных сдвигов)
    assert win.undo()
    results = panel.compare_all()
    assert results[0].F_before == pytest.approx(rev.F_after)
    assert any(r.moves for r in results)
    for r in results:
        if r.moves:
            assert r.F_after < r.F_before


def test_sequential_button_places_all_from_start(win, panel):
    """Кнопка «Последовательное размещение (3.3)» размещает все корпуса; повторное нажатие
    начинает заново и даёт тот же результат."""
    assert panel.sequential_button.text() == "Последовательное размещение (3.3)"
    panel.sequential_button.click()
    first = [(f.ref, f.x, f.y) for f in win.board.footprints]
    assert panel.placer is not None and not panel.placer.unplaced
    panel.sequential_button.click()
    assert [(f.ref, f.x, f.y) for f in win.board.footprints] == first
