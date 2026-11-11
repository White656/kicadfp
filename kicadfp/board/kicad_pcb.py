"""Чтение и запись плат ``.kicad_pcb`` (KiCad 4 – 10) поверх дерева :mod:`kicadfp.sexpr`.

Файл целиком разбирается в дерево ``Node`` (без потерь); модель платы
(:class:`~kicadfp.board.model.Board`) хранит ссылки на узлы. Запись правит только узлы,
значения которых изменились (числа, не отличающиеся от исходных, остаются исходным текстом),
так что

* не изменённая плата записывается **как исходный текст** (байт в байт);
* изменённая — деревом KiCad 8 (Prettify; для файлов KiCad 8/9/10 это тот же стиль);
* неизвестные узлы и атрибуты сохраняются.

Поддержано: v4/v5 (``module``, ``fp_text``, верхние ``net``, ``net_class``, ``(net N)``) и
v6–v10 (``footprint``, ``property``, ``(net N "имя")`` в площадках, числовые ссылки на цепи
в ``segment``/``via`` до v8, имена цепей в v9+). Дуговые дорожки ``arc`` (v6+) читаются как
медь (для связности и зазоров) и пишутся без изменений.
"""

from __future__ import annotations

import uuid as _uuid
from dataclasses import dataclass, field
from typing import Optional

from .. import sexpr
from ..sexpr import Node, Str, Sym, is_number
from .model import (ArcTrack, Board, BoardFootprint, BoardPad, EdgeItem, FpGraphic, FpText, Handle,
                    Net, NetClass, Track, Via, arc_from_three_points)

__all__ = ["parse_kicad_pcb", "write_kicad_pcb", "KicadPcbError"]


class KicadPcbError(ValueError):
    """Файл не является платой ``.kicad_pcb``."""


NAMED_NETS_VERSION = 20241229   # KiCad 9: в segment/via/pad цепи указаны именем
UUID_VERSION = 20240108         # KiCad 8: токен uuid вместо tstamp
TSTAMP_VERSION = 20210000       # KiCad 6+: tstamp у графики, дорожек и переходов
STROKE_VERSION = 20221018       # KiCad 7: (stroke (width) (type)) у графики


@dataclass
class _Meta:
    root: Node
    orig_text: str
    orig_compact: str
    eol: str
    quote_layers: bool
    nets_by_name: bool
    modeled: set = field(default_factory=set)      # id() узлов, ставших объектами модели


# ---------------------------------------------------------------------------
# Вспомогательные функции над узлами
# ---------------------------------------------------------------------------

def _f(a) -> float:
    return float(a) if is_number(a) else 0.0


def _nums(node: Optional[Node]) -> list[float]:
    if node is None:
        return []
    return [float(a) for a in node.items if not isinstance(a, Node) and is_number(a)]


def _xy(node: Optional[Node], name: str) -> tuple[float, float]:
    n = _nums(node.find(name)) if node is not None else []
    return (n[0] if n else 0.0, n[1] if len(n) > 1 else 0.0)


def _atom(node: Optional[Node], i: int) -> str:
    if node is None:
        return ""
    a = node.atom(i)
    return "" if a is None else str(a)


def _num(node: Optional[Node], name: str, default: float = 0.0) -> float:
    if node is None:
        return default
    v = node.number(name, 0)
    return default if v is None else v


def _width(node: Node) -> float:
    w = node.find("width")
    if w is None:
        st = node.find("stroke")
        w = st.find("width") if st is not None else None
    return _f(w.atom(0)) if w is not None and w.atom(0) is not None else 0.15


def _flag(node: Node, name: str, skip_first: bool = False) -> bool:
    """Голый флаг ``name`` среди атомов или ``(name yes)``."""
    for i, x in enumerate(node.items):
        if skip_first and i == 0:
            continue
        if isinstance(x, Sym) and x == name:
            return True
    c = node.find(name)
    return c is not None and _atom(c, 0) in ("yes", "")


def _silk_side(name: str) -> Optional[str]:
    if name.startswith("F."):
        return "F"
    if name.startswith("B."):
        return "B"
    return None


def _cu_layer(name: str) -> str:
    return "F" if name == "F.Cu" else "B" if name == "B.Cu" else name


def _cu_name(layer: str) -> str:
    return "F.Cu" if layer == "F" else "B.Cu" if layer == "B" else layer


def _same(a: list[float], b: list[float]) -> bool:
    return len(a) == len(b) and all(abs(x - y) < 1e-6 for x, y in zip(a, b))


def _sync(node: Node, name: str, vals: list[float]) -> None:
    """Привести числа дочернего узла ``name`` к ``vals`` (не трогая, если совпадают)."""
    child = node.find(name)
    if child is not None and _same(_nums(child), vals):
        return
    node.set(name, *vals)


def _sync_at(parent: Node, x: float, y: float, rot: float) -> None:
    at = parent.find("at")
    if at is None:
        at = Node("at")
        parent.items.insert(min(2, len(parent.items)), at)
    nums = _nums(at)
    cur = (nums + [0.0, 0.0, 0.0])[:3]
    if abs(cur[0] - x) < 1e-6 and abs(cur[1] - y) < 1e-6 and abs(cur[2] - rot) < 1e-6:
        return
    extras = [a for a in at.items if not isinstance(a, Node) and not is_number(a)]
    vals: list = [x, y]
    if rot or len(nums) >= 3:
        vals.append(rot)
    at.items = [sexpr._coerce(float(v)) for v in vals] + extras


def _geom(x: Node, kind: str) -> Optional[dict]:
    """Графика ``gr_*``/``fp_*`` -> словарь полей (EdgeItem/FpGraphic)."""
    w = _width(x)
    if kind in ("line", "rect"):
        a, b = _xy(x, "start"), _xy(x, "end")
        return dict(type=kind, x1=a[0], y1=a[1], x2=b[0], y2=b[1], w=w)
    if kind == "circle":
        c, e = _xy(x, "center"), _xy(x, "end")
        return dict(type="circle", x1=c[0], y1=c[1], x2=e[0], y2=e[1], w=w)
    if kind == "arc":
        if x.find("mid") is not None:
            s, m, e = _xy(x, "start"), _xy(x, "mid"), _xy(x, "end")
            res = arc_from_three_points(s, m, e)
            if res is None:
                return dict(type="line", x1=s[0], y1=s[1], x2=e[0], y2=e[1], w=w)
            c, sweep = res
            return dict(type="arc", x1=c[0], y1=c[1], x2=s[0], y2=s[1], angle=sweep, w=w)
        c, s = _xy(x, "start"), _xy(x, "end")
        return dict(type="arc", x1=c[0], y1=c[1], x2=s[0], y2=s[1], angle=_num(x, "angle"), w=w)
    if kind == "poly":
        pts = x.find("pts")
        return dict(type="poly", pts=[(_f(p.atom(0)), _f(p.atom(1))) for p in (pts.find_all("xy") if pts else [])], w=w)
    return None


def _prims(x: Node) -> list[tuple]:
    out: list[tuple] = []
    pr = x.find("primitives")
    if pr is None:
        return out
    for p in pr.nodes():
        kind = p.name[3:] if p.name.startswith("gr_") else ""
        w = _width(p) if p.find("width") is not None or p.find("stroke") is not None else 0.0
        filled = p.find("fill") is not None and _atom(p.find("fill"), 0) in ("yes", "solid")
        if kind == "poly":
            pts = p.find("pts")
            out.append(("poly", [(_f(q.atom(0)), _f(q.atom(1))) for q in (pts.find_all("xy") if pts else [])], w, True))
        elif kind == "line":
            out.append(("line", [_xy(p, "start"), _xy(p, "end")], w, False))
        elif kind == "circle":
            out.append(("circle", [_xy(p, "center"), _xy(p, "end")], w, filled))
        elif kind == "rect":
            out.append(("rect", [_xy(p, "start"), _xy(p, "end")], w, filled))
    return out


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------

def parse_kicad_pcb(text: str) -> Board:
    try:
        root = sexpr.parse(text)
    except sexpr.SexprSyntaxError as e:
        raise KicadPcbError(str(e)) from e
    if root.name != "kicad_pcb":
        raise KicadPcbError("это не файл .kicad_pcb")
    B = Board(format="kicad_pcb")
    v = root.number("version", 0)
    B.version = int(v) if v is not None else 0
    meta = _Meta(root=root, orig_text=text, orig_compact=sexpr.to_compact(root),
                 eol="\r\n" if "\r\n" in text else "\n", quote_layers=B.version >= TSTAMP_VERSION,
                 nets_by_name=False)
    B.meta = Handle(meta)

    top_nets = root.find_all("net")
    for n in top_nets:
        code = int(_f(n.atom(0)))
        if code:
            B.nets.append(Net(code, _atom(n, 1)))

    def net_of(n: Optional[Node]) -> tuple[int, str]:
        if n is None:
            return 0, ""
        a0 = n.atom(0)
        if a0 is None:
            return 0, ""
        if is_number(a0) and not isinstance(a0, Str):
            code = int(float(a0))
            name = _atom(n, 1)
            if code and name and not any(x.code == code for x in B.nets):
                B.nets.append(Net(code, name))
            return code, B.net_name(code) or name
        meta.nets_by_name = True
        name = str(a0)
        return B.ensure_net(name), name

    # классы цепей
    for c in root.find_all("net_class"):
        def g(h: str, d: float, c=c) -> float:
            return _num(c, h, d)
        B.classes.append(NetClass(
            name=_atom(c, 0), desc=_atom(c, 1), clearance=g("clearance", 0.2), width=g("trace_width", 0.25),
            via_dia=g("via_dia", 0.8), via_drill=g("via_drill", 0.4),
            nets=[_atom(n, 0) for n in c.find_all("add_net")], src=Handle(c)))
    if not any(c.name == "Default" for c in B.classes):
        setup = root.find("setup")
        sv = (lambda h, d: _num(setup, h, d)) if setup is not None else (lambda h, d: d)
        B.classes.insert(0, NetClass("Default", "", sv("trace_clearance", 0.2), sv("last_trace_width", 0.25),
                                     sv("via_size", 0.8), sv("via_drill", 0.4), []))
    setup = root.find("setup")
    if setup is not None and setup.find("pad_to_mask_clearance") is not None:
        B.mask_margin = _num(setup, "pad_to_mask_clearance", 0.0)

    # корпуса
    for m in root.nodes():
        if m.name not in ("module", "footprint"):
            continue
        meta.modeled.add(id(m))
        at = m.find("at")
        nums = _nums(at)
        lay = _atom(m.find("layer"), 0)
        fp = BoardFootprint(lib=_atom(m, 0), x=nums[0] if nums else 0.0, y=nums[1] if len(nums) > 1 else 0.0,
                            rot=nums[2] if len(nums) > 2 else 0.0, side="B" if lay == "B.Cu" else "F",
                            locked=_flag(m, "locked", skip_first=True), src=Handle(m))
        for x in m.nodes():
            h = x.name
            if h in ("fp_text", "property"):
                kind = _atom(x, 0).lower()
                txt = _atom(x, 1)
                if kind == "reference" and not fp.ref:
                    fp.ref = txt
                if kind == "value" and not fp.value:
                    fp.value = txt
                tat = x.find("at")
                if tat is None:
                    continue
                eff = x.find("effects")
                font = eff.find("font") if eff is not None else None
                size = _nums(font.find("size")) if font is not None and font.find("size") is not None else []
                hidden = _flag(x, "hide") or (eff is not None and _flag(eff, "hide"))
                tn = _nums(tat)
                fp.texts.append(FpText(
                    kind=0 if kind == "reference" else 1 if kind == "value" else 2,
                    lx=tn[0] if tn else 0.0, ly=tn[1] if len(tn) > 1 else 0.0, rot=tn[2] if len(tn) > 2 else 0.0,
                    size=size[0] if size else 1.0,
                    hidden=hidden or (h == "property" and kind not in ("reference", "value")),
                    layer=_silk_side(_atom(x.find("layer"), 0)) or "F", text=txt, src=Handle(x)))
            elif h in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"):
                lname = _atom(x.find("layer"), 0)
                if not any(s in lname for s in ("SilkS", "Fab", "CrtYd")):
                    continue
                g = _geom(x, h[3:])
                if g:
                    fp.gfx.append(FpGraphic(layer=_silk_side(lname) or "F", layer_name=lname,
                                            fab="SilkS" not in lname, **g))
            elif h == "pad":
                fp.pads.append(_parse_pad(x, net_of))
        B.footprints.append(fp)

    # верхний уровень
    for x in root.nodes():
        h = x.name
        if h in ("gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly"):
            if _atom(x.find("layer"), 0) != "Edge.Cuts":
                continue
            g = _geom(x, h[3:])
            if g:
                meta.modeled.add(id(x))
                B.edges.append(EdgeItem(layer_name="Edge.Cuts", src=Handle(x), **g))
        elif h in ("segment", "arc"):
            a, b = _xy(x, "start"), _xy(x, "end")
            net, _ = net_of(x.find("net"))
            kw = dict(x1=a[0], y1=a[1], x2=b[0], y2=b[1], w=_num(x, "width"), layer=_cu_layer(_atom(x.find("layer"), 0)),
                      net=net, src=Handle(x))
            meta.modeled.add(id(x))
            if h == "arc":
                mid = _xy(x, "mid")
                B.tracks.append(ArcTrack(mx=mid[0], my=mid[1], **kw))
            else:
                B.tracks.append(Track(**kw))
        elif h == "via":
            p = _xy(x, "at")
            net, _ = net_of(x.find("net"))
            meta.modeled.add(id(x))
            B.vias.append(Via(x=p[0], y=p[1], dia=_num(x, "size"), drill=_num(x, "drill"), net=net, src=Handle(x)))

    # стиль кавычек у слоёв и цепей в файле
    for x in root.nodes():
        if x.name in ("module", "footprint", "segment", "gr_line"):
            ln = x.find("layer")
            if ln is not None and ln.atom(0) is not None:
                meta.quote_layers = isinstance(ln.atom(0), Str)
                break
    if not top_nets and B.version >= NAMED_NETS_VERSION:
        meta.nets_by_name = True
    return B


def _parse_pad(x: Node, net_of) -> BoardPad:
    at, size, dr, lay = x.find("at"), x.find("size"), x.find("drill"), x.find("layers")
    names = [str(a) for a in lay.atoms()] if lay is not None else []
    layers = []
    if any(n in ("*.Cu", "F.Cu", "F&B.Cu") for n in names):
        layers.append("F")
    if any(n in ("*.Cu", "B.Cu", "F&B.Cu") for n in names):
        layers.append("B")
    mask = []
    if any(n in ("*.Mask", "F.Mask") for n in names):
        mask.append("F")
    if any(n in ("*.Mask", "B.Mask") for n in names):
        mask.append("B")
    drill = drill_y = 0.0
    if dr is not None:
        dn = _nums(dr)
        if _atom(dr, 0) == "oval":
            drill = dn[0] if dn else 0.0
            drill_y = dn[1] if len(dn) > 1 else drill
        else:
            drill = dn[0] if dn else 0.0
            drill_y = drill
    typ, shp = _atom(x, 1), _atom(x, 2)
    sn = _nums(size)
    an = _nums(at)
    net, name = net_of(x.find("net"))
    return BoardPad(
        num=_atom(x, 0), kind="smd" if typ in ("smd", "connect") else "hole" if typ == "np_thru_hole" else "thru",
        shape=shp if shp in ("circle", "oval", "rect", "trapezoid", "roundrect", "custom") else "rect",
        lx=an[0] if an else 0.0, ly=an[1] if len(an) > 1 else 0.0, rot=an[2] if len(an) > 2 else 0.0,
        sx=sn[0] if sn else 0.0, sy=(sn[1] if len(sn) > 1 else (sn[0] if sn else 0.0)), drill=drill, drill_y=drill_y,
        net=net, net_name=name, layers=layers, mask=mask, prims=_prims(x) if shp == "custom" else [], src=Handle(x))


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------

def _id_token(version: int) -> Optional[str]:
    if version >= UUID_VERSION:
        return "uuid"
    if version >= TSTAMP_VERSION:
        return "tstamp"
    return None


def _layer_atom(meta: _Meta, name: str):
    return Str(name) if meta.quote_layers else Sym(name)


def _set_net(node: Node, B: Board, meta: _Meta, code: int) -> None:
    """Узел ``net`` дорожки/перехода: число или имя — как принято в файле."""
    cur = node.find("net")
    if cur is not None:
        a = cur.atom(0)
        if a is not None and is_number(a) and not isinstance(a, Str):
            if int(float(a)) == code:
                return
        elif a is not None and str(a) == B.net_name(code):
            return
    if meta.nets_by_name:
        node.set("net", Str(B.net_name(code)))
    else:
        node.set("net", int(code))


def _new_track_node(B: Board, meta: _Meta, t: Track) -> Node:
    n = Node("segment")
    n.append(Node("start", [float(t.x1), float(t.y1)]))
    n.append(Node("end", [float(t.x2), float(t.y2)]))
    n.append(Node("width", [float(t.w)]))
    n.append(Node("layer", [_layer_atom(meta, _cu_name(t.layer))]))
    _set_net(n, B, meta, t.net)
    tok = _id_token(B.version)
    if tok:
        n.append(Node(tok, [Str(str(_uuid.uuid4()))]))
    return n


def _new_via_node(B: Board, meta: _Meta, v: Via) -> Node:
    n = Node("via")
    n.append(Node("at", [float(v.x), float(v.y)]))
    n.append(Node("size", [float(v.dia)]))
    n.append(Node("drill", [float(B.via_drill(v))]))
    n.append(Node("layers", [_layer_atom(meta, "F.Cu"), _layer_atom(meta, "B.Cu")]))
    _set_net(n, B, meta, v.net)
    tok = _id_token(B.version)
    if tok:
        n.append(Node(tok, [Str(str(_uuid.uuid4()))]))
    return n


def _stroke_or_width(B: Board, w: float) -> list[Node]:
    if B.version >= STROKE_VERSION:
        return [Node("stroke", [Node("width", [float(w)]), Node("type", [Sym("default")])])]
    return []


def _new_edge_node(B: Board, meta: _Meta, e: EdgeItem) -> Node:
    n = Node("gr_" + e.type)
    lay = Node("layer", [_layer_atom(meta, "Edge.Cuts")])
    if e.type in ("line", "rect"):
        n.append(Node("start", [float(e.x1), float(e.y1)]))
        n.append(Node("end", [float(e.x2), float(e.y2)]))
    elif e.type == "circle":
        n.append(Node("center", [float(e.x1), float(e.y1)]))
        n.append(Node("end", [float(e.x2), float(e.y2)]))
    elif e.type == "arc":
        if B.version >= TSTAMP_VERSION:
            from .model import arc_end, arc_polyline
            pl = arc_polyline(e.x1, e.y1, e.x2, e.y2, e.angle)
            mid = arc_polyline(e.x1, e.y1, e.x2, e.y2, e.angle / 2)[-1]
            n.append(Node("start", [float(e.x2), float(e.y2)]))
            n.append(Node("mid", [float(mid[0]), float(mid[1])]))
            end = arc_end(e)
            n.append(Node("end", [float(end[0]), float(end[1])]))
        else:
            n.append(Node("start", [float(e.x1), float(e.y1)]))
            n.append(Node("end", [float(e.x2), float(e.y2)]))
            n.append(Node("angle", [float(e.angle)]))
    else:
        raise ValueError(f"запись элемента контура типа {e.type!r} не поддерживается")
    if B.version >= STROKE_VERSION:
        for s in _stroke_or_width(B, e.w):
            n.append(s)
        if e.type in ("rect", "circle"):
            n.append(Node("fill", [Sym("none")]))
        n.append(lay)
    else:
        n.append(lay)
        n.append(Node("width", [float(e.w)]))
    tok = _id_token(B.version)
    if tok:
        n.append(Node(tok, [Str(str(_uuid.uuid4()))]))
    return n


def _sync_edge(B: Board, node: Node, e: EdgeItem) -> None:
    if e.type in ("line", "rect"):
        _sync(node, "start", [e.x1, e.y1])
        _sync(node, "end", [e.x2, e.y2])
    elif e.type == "circle":
        _sync(node, "center", [e.x1, e.y1])
        _sync(node, "end", [e.x2, e.y2])
    elif e.type == "arc" and node.find("mid") is None:
        _sync(node, "start", [e.x1, e.y1])
        _sync(node, "end", [e.x2, e.y2])
        _sync(node, "angle", [e.angle])
    st = node.find("stroke")
    holder = st if st is not None else node
    if holder.find("width") is None:
        holder.set("width", float(e.w))
    else:
        _sync(holder, "width", [e.w])


def _sync_footprint(B: Board, meta: _Meta, fp: BoardFootprint) -> None:
    m: Node = fp.src.v
    _sync_at(m, fp.x, fp.y, fp.rot)
    for p in fp.pads:
        if p.src is not None:
            _sync_at(p.src.v, p.lx, p.ly, p.rot)
    for t in fp.texts:
        if t.src is not None:
            _sync_at(t.src.v, t.lx, t.ly, t.rot)
    # locked
    bare = [i for i, a in enumerate(m.items) if isinstance(a, Sym) and a == "locked" and i > 0]
    child = m.find("locked")
    if child is not None:
        want = "yes" if fp.locked else "no"
        if _atom(child, 0) != want:
            child.items = [Sym(want)]
    elif fp.locked and not bare:
        if B.version >= 20231014:
            m.items.insert(next((i for i, a in enumerate(m.items) if isinstance(a, Node)), len(m.items)),
                           Node("locked", [Sym("yes")]))
        else:
            m.items.insert(1, Sym("locked"))
    elif not fp.locked and bare:
        for i in reversed(bare):
            del m.items[i]


def _sync_track(B: Board, meta: _Meta, t: Track) -> None:
    n: Node = t.src.v
    if not isinstance(t, ArcTrack):
        _sync(n, "start", [t.x1, t.y1])
        _sync(n, "end", [t.x2, t.y2])
    _sync(n, "width", [t.w])
    ln = n.find("layer")
    if ln is None or _atom(ln, 0) != _cu_name(t.layer):
        was_quoted = ln is not None and isinstance(ln.atom(0), Str)
        n.set("layer", Str(_cu_name(t.layer)) if (was_quoted or ln is None and meta.quote_layers) else Sym(_cu_name(t.layer)))
    _set_net(n, B, meta, t.net)


def _sync_via(B: Board, meta: _Meta, v: Via) -> None:
    n: Node = v.src.v
    _sync(n, "at", [v.x, v.y])
    _sync(n, "size", [v.dia])
    if v.drill > 0:
        _sync(n, "drill", [v.drill])
    _set_net(n, B, meta, v.net)


def _insert_after_last(items: list, pred, new: list) -> None:
    pos = None
    for i, x in enumerate(items):
        if isinstance(x, Node) and pred(x):
            pos = i + 1
    if pos is None:
        pos = len(items)
    items[pos:pos] = new


def _build_root(B: Board) -> Node:
    meta: _Meta = B.meta.v
    root = meta.root
    for fp in B.footprints:
        _sync_footprint(B, meta, fp)
    for c in B.classes:
        if c.src is not None:
            n: Node = c.src.v
            for h, val in (("clearance", c.clearance), ("trace_width", c.width), ("via_dia", c.via_dia),
                           ("via_drill", c.via_drill)):
                if n.find(h) is not None:
                    _sync(n, h, [val])
    live: set[int] = set()
    new_tracks: list[Node] = []
    new_edges: list[Node] = []
    for t in B.tracks:
        if t.src is not None:
            live.add(id(t.src.v))
            _sync_track(B, meta, t)
        elif (round(t.x1, 6), round(t.y1, 6)) != (round(t.x2, 6), round(t.y2, 6)):
            node = _new_track_node(B, meta, t)
            t.src = Handle(node)
            new_tracks.append(node)
    for v in B.vias:
        if v.src is not None:
            live.add(id(v.src.v))
            _sync_via(B, meta, v)
        else:
            node = _new_via_node(B, meta, v)
            v.src = Handle(node)
            new_tracks.append(node)
    for e in B.edges:
        if e.src is not None:
            live.add(id(e.src.v))
            _sync_edge(B, e.src.v, e)
        else:
            node = _new_edge_node(B, meta, e)
            e.src = Handle(node)
            new_edges.append(node)
    for fp in B.footprints:
        live.add(id(fp.src.v))
    items = []
    for x in root.items:
        if isinstance(x, Node) and id(x) in meta.modeled and id(x) not in live:
            continue
        items.append(x)
    # новые цепи
    known = {int(_f(n.atom(0))) for n in items if isinstance(n, Node) and n.name == "net"}
    if not meta.nets_by_name:
        add = [Node("net", [int(n.code), Str(n.name)]) for n in B.nets if n.code and n.code not in known]
        if add:
            _insert_after_last(items, lambda n: n.name == "net", add)
    if new_edges:
        _insert_after_last(items, lambda n: n.name.startswith("gr_"), new_edges)
    if new_tracks:
        _insert_after_last(items, lambda n: n.name in ("segment", "via", "arc"), new_tracks)
    out = Node("kicad_pcb", [])
    out.items = items
    out.comments = list(root.comments)
    return out


def write_kicad_pcb(B: Board) -> str:
    """Текст ``.kicad_pcb``: исходный, если плата не менялась, иначе — Prettify KiCad 8."""
    meta: _Meta = B.meta.v
    root = _build_root(B)
    if sexpr.to_compact(root) == meta.orig_compact:
        return meta.orig_text
    text = sexpr.dumps(root, style="kicad8")
    if meta.eol == "\r\n":
        text = text.replace("\n", "\r\n")
    return text
