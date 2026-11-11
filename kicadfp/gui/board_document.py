"""Документ редактора плат: :class:`BoardDocument` (плата, путь, отмена по снимкам, выделение).

Модель платы — :class:`kicadfp.board.Board` (обычные dataclass'ы). Отмена и повтор —
снимки: перед каждым изменением вызывается :meth:`BoardDocument.push_undo` (глубокая копия
``Board.copy()``; ссылки на исходные данные файла общие, не размножаются), после изменения —
:meth:`BoardDocument.touch`. Снимки хранятся в количестве не более :data:`UNDO_LIMIT`.
Если действие в итоге ничего не изменило, снимок снимают :meth:`BoardDocument.cancel_undo`.

Объекты платы после отмены и повтора — другие экземпляры, поэтому выделение при этом
сбрасывается.

Сигналы: ``changed`` (модель изменилась, связи и DRC пересчитаны), ``selection_changed``,
``loaded`` (открыта другая плата), ``modified_changed``, ``drc_changed``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from .. import board as kb

__all__ = ["BoardDocument", "Sel", "UNDO_LIMIT", "DRC_AUTO_LIMIT", "TOUCH_DELAY_MS"]

#: Наибольшее число снимков отмены.
UNDO_LIMIT = 100
#: Если проверка DRC длится дольше, секунд, она не пересчитывается после каждой правки.
DRC_AUTO_LIMIT = 0.3
#: Задержка пересчёта связей/DRC при перетаскивании (:meth:`BoardDocument.touch_deferred`), мс.
TOUCH_DELAY_MS = 100


@dataclass
class Sel:
    """Выделенный объект: ``kind`` — ``'fp'``, ``'track'``, ``'via'`` или ``'edge'``;
    ``pad`` — площадка корпуса под курсором (для ``'fp'``)."""

    kind: str
    obj: Any
    pad: Any = None

    @property
    def net(self) -> int:
        if self.pad is not None:
            return int(self.pad.net)
        if self.kind in ("track", "via"):
            return int(self.obj.net)
        return 0


class BoardDocument(QObject):
    """Открытая плата с путём, отменой по снимкам, выделением, связями и результатом DRC."""

    changed = Signal()
    selection_changed = Signal(object)
    loaded = Signal()
    modified_changed = Signal(bool)
    drc_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.board: kb.Board | None = None
        self.path: Path | None = None
        self._undo: list[kb.Board] = []
        self._redo: list[kb.Board] = []
        self._selected: Sel | None = None
        self._modified = False
        #: Линии связей и число неразведённых связей.
        self.rats: list[Any] = []
        self.unrouted = 0
        #: Результат DRC (``None`` — не запускалась или устарел).
        self.drc: list[kb.DrcError] | None = None
        self._drc_time = 0.0
        #: Отложенный пересчёт (перетаскивание): один на серию движений мыши.
        self._touch_timer = QTimer(self)
        self._touch_timer.setSingleShot(True)
        self._touch_timer.setInterval(TOUCH_DELAY_MS)
        self._touch_timer.timeout.connect(lambda: self.touch(mark=False))

    # --- свойства -----------------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self.path.name if self.path else "без имени"

    @property
    def is_modified(self) -> bool:
        return self._modified

    @property
    def selected(self) -> Sel | None:
        return self._selected

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def _set_modified(self, value: bool) -> None:
        if value != self._modified:
            self._modified = value
            self.modified_changed.emit(value)

    # --- открытие и запись --------------------------------------------------------------------
    def open(self, path: str | PathLike[str]) -> None:
        """Прочитать плату из файла; ошибки чтения — исключения (``OSError``, ``ValueError``)."""
        p = Path(path).expanduser()
        board = kb.load(p)
        self.set_board(board, p.resolve())

    def set_board(self, board: kb.Board, path: Path | None = None) -> None:
        """Заменить плату (стеки отмены и выделение сбрасываются)."""
        self._touch_timer.stop()
        self.board = board
        self.path = path
        self._undo.clear()
        self._redo.clear()
        self._selected = None
        self.drc = None
        self._recompute()
        self._set_modified(False)
        self.loaded.emit()
        self.selection_changed.emit(None)
        self.changed.emit()

    def save(self, path: str | PathLike[str] | None = None) -> Path:
        """Записать плату (``path`` — «Сохранить как»); вернуть путь."""
        if self.board is None:
            raise ValueError("нет открытой платы")
        target = Path(path).expanduser() if path is not None else self.path
        if target is None:
            raise ValueError("не указан путь для записи")
        kb.save(self.board, target)
        self.path = target.resolve()
        self._set_modified(False)
        self.changed.emit()
        return self.path

    # --- отмена -------------------------------------------------------------------------------
    def push_undo(self) -> None:
        """Запомнить текущее состояние перед изменением."""
        if self.board is None:
            return
        self._undo.append(self.board.copy())
        if len(self._undo) > UNDO_LIMIT:
            del self._undo[0]
        self._redo.clear()

    def cancel_undo(self, restore: bool = False) -> None:
        """Снять последний снимок (действие ничего не изменило); ``restore`` — вернуть плату
        в состояние снимка (действие не удалось)."""
        if not self._undo:
            return
        snap = self._undo.pop()
        if restore:
            self.board = snap
            self._selected = None
            self.touch(mark=False)
            self.selection_changed.emit(None)

    def undo(self) -> bool:
        if not self._undo or self.board is None:
            return False
        self._redo.append(self.board.copy())
        self.board = self._undo.pop()
        self._after_restore()
        return True

    def redo(self) -> bool:
        if not self._redo or self.board is None:
            return False
        self._undo.append(self.board.copy())
        self.board = self._redo.pop()
        self._after_restore()
        return True

    def _after_restore(self) -> None:
        self._selected = None
        self.touch()
        self.selection_changed.emit(None)

    # --- изменения ----------------------------------------------------------------------------
    def touch_deferred(self) -> None:
        """Модель меняется непрерывно (перетаскивание): пересчитать связи и DRC через
        :data:`TOUCH_DELAY_MS` мс после последнего вызова, а не на каждое движение."""
        self._touch_timer.start()

    @property
    def touch_pending(self) -> bool:
        return self._touch_timer.isActive()

    def touch(self, mark: bool = True) -> None:
        """Модель изменена: пересчитать связи (и DRC, если он быстрый), пометить плату
        изменённой (``mark``) и известить виджеты."""
        self._touch_timer.stop()
        self._recompute()
        if mark:
            self._set_modified(True)
        self.changed.emit()

    def _recompute(self) -> None:
        if self.board is None:
            self.rats, self.unrouted = [], 0
            self.drc = None
            return
        self.rats, self.unrouted = kb.ratsnest(self.board)
        if self.drc is not None:
            if self._drc_time > DRC_AUTO_LIMIT:
                self.drc = None
                self.drc_changed.emit()
            else:
                self._run_drc()

    def _run_drc(self) -> None:
        t0 = time.perf_counter()
        self.drc = kb.drc(self.board)
        self._drc_time = time.perf_counter() - t0
        self.drc_changed.emit()

    def run_drc(self) -> list[kb.DrcError]:
        """Выполнить проверку правил и вернуть замечания."""
        if self.board is None:
            return []
        self._run_drc()
        return list(self.drc or [])

    # --- выделение ----------------------------------------------------------------------------
    def select(self, sel: Sel | None) -> None:
        self._selected = sel
        self.selection_changed.emit(sel)
