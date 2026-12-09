"""Испытания модуля размещения по связности и локальной оптимизации (ЛР 5).

Для каждой платы перебираются: правило выбора (3.3.1, 3.3.3–3.3.6), первый элемент (по
размеру / по связности), его место (центр / левый верхний угол), метрика (манхэттенская /
евклидова). Каждая настройка запускается ``--runs`` раз на каждом числе процессов
``--workers``; длины берутся из первого прогона (размещение детерминировано, совпадение
проверяется), время — среднее. После размещения выполняется локальная оптимизация (ЛО):
локальные сдвиги на шаг сетки, затем парные перестановки (матричный метод).

Запуск::

    python scripts/lr5_bench.py run  BOARD.brd ... -o work/ --runs 10 --workers 1,2,4,12
    python scripts/lr5_bench.py svg  BOARD.brd ... -o work/      # рисунки плат до/после

Результат — ``work/results.jsonl`` (по строке на настройку и плату; при повторном запуске
готовые строки пропускаются) и ``work/boards.json`` (характеристики плат).
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kicadfp.board import io as bio  # noqa: E402
from kicadfp.board import conn_optimize as co  # noqa: E402
from kicadfp.board import conn_placement as cp  # noqa: E402
from kicadfp.board.connectivity import ratsnest  # noqa: E402
from kicadfp.board.model import edge_bbox, fp_bbox, outline_polygon  # noqa: E402

RULES = ["kurtzberg", "sum", "nets", "vazhenin", "relative"]
FIRST_BY = ["size", "connectivity"]
FIRST_AT = ["center", "top-left"]
METRICS = ["manhattan", "euclid"]
PARAMS = {"edge_margin": 2.0, "spacing": 2.0, "grid": 1.27, "lam": 0}


def rn_len(board) -> float:
    return sum(e.length for e in ratsnest(board)[0])


def poly_area(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2


def board_info(path: Path) -> dict:
    b = bio.load(path)
    edges, _ = ratsnest(b)
    poly = outline_polygon(b)
    eb = edge_bbox(b)
    area = poly_area(poly) if poly else (eb[2] - eb[0]) * (eb[3] - eb[1])
    return {"name": path.stem, "footprints": len(b.footprints), "connections": len(edges),
            "area": area, "width": eb[2] - eb[0], "height": eb[3] - eb[1],
            "ratsnest_before": sum(e.length for e in edges)}


def place(path: Path, rule, first_by, first_at, metric, workers):
    b = bio.load(path)
    w = cp.pad_count_weights(b)
    t0 = time.perf_counter()
    res = cp.conn_autoplace(b, rule=rule, first_by=first_by, first_at=first_at, metric=metric,
                            workers=workers, weights=w, **PARAMS)
    dt = time.perf_counter() - t0
    return b, res, dt


def local_opt(board, res, metric):
    kw = dict(grid=PARAMS["grid"], spacing=PARAMS["spacing"],
              edge_margin=PARAMS["edge_margin"], metric=metric)
    t0 = time.perf_counter()
    r1 = co.optimize(board, "local", matrix=res.matrix, **kw)
    r2 = co.optimize(board, "pairs-matrix", matrix=res.matrix, **kw)
    return r1, r2, time.perf_counter() - t0


def cmd_run(ns) -> int:
    out = Path(ns.output)
    out.mkdir(parents=True, exist_ok=True)
    boards = [Path(p) for p in ns.boards]
    (out / "boards.json").write_text(json.dumps([board_info(p) for p in boards], ensure_ascii=False,
                                                indent=1), encoding="utf-8")
    res_path = out / "results.jsonl"
    done = set()
    if res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            done.add((d["board"], d["rule"], d["first_by"], d["first_at"], d["metric"]))
    workers = [int(x) for x in ns.workers.split(",")]
    combos = list(itertools.product(boards, RULES, FIRST_BY, FIRST_AT, METRICS))
    t_all = time.perf_counter()
    for k, (path, rule, fby, fat, metric) in enumerate(combos, 1):
        key = (path.stem, rule, fby, fat, metric)
        if key in done:
            continue
        times: dict[str, list[float]] = {}
        ref_pos = None
        first = None
        for w in workers:
            for _ in range(ns.runs):
                b, res, dt = place(path, rule, fby, fat, metric, w)
                times.setdefault(str(w), []).append(dt)
                pos = [(f.ref, round(f.x, 4), round(f.y, 4)) for f in b.footprints]
                if ref_pos is None:
                    ref_pos, first = pos, (b, res)
                elif pos != ref_pos:
                    raise SystemExit(f"{key}: результат зависит от прогона/процессов")
        b, res = first
        rn_after = rn_len(b)
        r1, r2, t_lo = local_opt(b, res, metric)
        row = {
            "board": path.stem, "rule": rule, "formula": cp.RULES[rule].formula, "first_by": fby,
            "first_at": fat, "metric": metric, "first_ref": res.steps[0].ref if res.steps else None,
            "failed": res.failed, "rn_before": res.before_ratsnest_length, "rn_after": rn_after,
            "F_before": res.before_total_length, "F_after": res.total_length,
            "time": {w: statistics.mean(v) for w, v in times.items()},
            "time_all": times,
            "lo_local": {"F": r1.F_after, "moves": len(r1.moves), "rn": r1.ratsnest_after},
            "lo_pairs": {"F": r2.F_after, "moves": len(r2.moves), "rn": r2.ratsnest_after},
            "lo_time": t_lo, "rn_lo": r2.ratsnest_after, "F_lo": r2.F_after,
            "positions": [(f.ref, f.x, f.y, f.rot) for f in b.footprints],
        }
        with res_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        el = time.perf_counter() - t_all
        print(f"[{k}/{len(combos)}] {path.stem} {rule} {fby} {fat} {metric}: "
              f"{res.before_ratsnest_length:.1f} -> {rn_after:.1f} -> ЛО {r2.ratsnest_after:.1f}; "
              f"t1={statistics.mean(times[str(workers[0])]):.2f}s; прошло {el / 60:.1f} мин",
              flush=True)
    return 0


# ---------------------------------------------------------------------------
# Рисунки
# ---------------------------------------------------------------------------

def board_svg(board, title: str = "", scale: float = 4.0) -> str:
    eb = edge_bbox(board)
    xs = [eb[0], eb[2]]
    ys = [eb[1], eb[3]]
    for fp in board.footprints:
        bb = fp_bbox(fp)
        xs += [bb[0], bb[2]]
        ys += [bb[1], bb[3]]
    x0, y0 = min(xs) - 3, min(ys) - 3
    w, h = (max(xs) + 3 - x0) * scale, (max(ys) + 3 - y0) * scale

    def P(x, y):
        return f"{(x - x0) * scale:.1f},{(y - y0) * scale:.1f}"

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
           f'viewBox="0 0 {w:.0f} {h:.0f}" font-family="Times New Roman, serif">',
           f'<rect width="100%" height="100%" fill="#fff"/>']
    poly = outline_polygon(board) or [(eb[0], eb[1]), (eb[2], eb[1]), (eb[2], eb[3]), (eb[0], eb[3])]
    out.append(f'<polygon points="{" ".join(P(*p) for p in poly)}" fill="#f3f6ef" '
               f'stroke="#222" stroke-width="2"/>')
    for fp in board.footprints:
        bb = fp_bbox(fp)
        out.append(f'<rect x="{(bb[0] - x0) * scale:.1f}" y="{(bb[1] - y0) * scale:.1f}" '
                   f'width="{(bb[2] - bb[0]) * scale:.1f}" height="{(bb[3] - bb[1]) * scale:.1f}" '
                   f'fill="#dfe8f5" stroke="#2b4c7e" stroke-width="1.2"/>')
    for e in ratsnest(board)[0]:
        out.append(f'<line x1="{(e.a.x - x0) * scale:.1f}" y1="{(e.a.y - y0) * scale:.1f}" '
                   f'x2="{(e.b.x - x0) * scale:.1f}" y2="{(e.b.y - y0) * scale:.1f}" '
                   f'stroke="#c0392b" stroke-width="0.8" stroke-opacity="0.75"/>')
    fs = max(9.0, min(14.0, 2.2 * scale))
    for fp in board.footprints:
        bb = fp_bbox(fp)
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        out.append(f'<text x="{(cx - x0) * scale:.1f}" y="{(cy - y0) * scale + fs / 3:.1f}" '
                   f'font-size="{fs:.0f}" text-anchor="middle" fill="#111">{fp.ref}</text>')
    out.append("</svg>")
    return "\n".join(out)


def cmd_svg(ns) -> int:
    out = Path(ns.output)
    (out / "svg").mkdir(parents=True, exist_ok=True)
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    for p in map(Path, ns.boards):
        b = bio.load(p)
        (out / "svg" / f"{p.stem}_before.svg").write_text(board_svg(b), encoding="utf-8")
        mine = [r for r in rows if r["board"] == p.stem]
        if not mine:
            continue
        best = min(mine, key=lambda r: r["rn_after"])
        b2, res, _ = place(p, best["rule"], best["first_by"], best["first_at"], best["metric"], 1)
        (out / "svg" / f"{p.stem}_best.svg").write_text(board_svg(b2), encoding="utf-8")
        local_opt(b2, res, best["metric"])
        (out / "svg" / f"{p.stem}_best_lo.svg").write_text(board_svg(b2), encoding="utf-8")
        print(p.stem, "лучшее:", best["rule"], best["first_by"], best["first_at"], best["metric"])
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "svg"):
        sp = sub.add_parser(name)
        sp.add_argument("boards", nargs="+")
        sp.add_argument("-o", "--output", default="work")
        sp.add_argument("--runs", type=int, default=10)
        sp.add_argument("--workers", default="1,2,4,12")
    ns = ap.parse_args(argv)
    return cmd_run(ns) if ns.cmd == "run" else cmd_svg(ns)


if __name__ == "__main__":
    raise SystemExit(main())
