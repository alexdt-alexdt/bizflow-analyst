"""把流程定义排成泳道流程图。draw.io 和图片都由这里的同一份布局生成。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .model import children_of

LANE_COLORS = ("#DBEEF3", "#F2DCDA")
STAGE_COLOR = "#CCCCFF"
CONFIRMED = "#1F5FBF"
INFERRED = "#E67E22"

EDGE_STYLES = {
    "fact": ("#000000", None),
    "confirmed": (CONFIRMED, None),
    "inference": (INFERRED, "dash"),
    "missing": (INFERRED, "dot"),
    "conflict": ("#C0392B", "dash"),
}

BW, BH = 140, 60
DW, DH = 150, 92
DOC_H = 40
COL_W = 230
LEFT = 120
TITLE_H = 46
STAGE_H = 40
BASE_LANE = 128
FRAME_H = 28
FRAME_COLOR = "#2E7D6B"
SUB_FILL = "#F4FBF8"


@dataclass
class Shape:
    id: str
    kind: str  # rect, round, diamond, ellipse, document, connector, text
    x: float
    y: float
    w: float
    h: float
    text: str = ""
    header: str = ""
    fill: str | None = "#FFFFFF"
    stroke: str | None = "#000000"
    width: float = 1.2
    dash: bool = False
    size: int = 13
    bold: bool = False
    color: str = "#000000"
    align: str = "center"
    ref: str | None = None

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class Edge:
    id: str
    source: str
    target: str
    points: list[tuple[float, float]]
    label: str = ""
    color: str = "#000000"
    dash: str | None = None
    arrow: bool = True
    ref: str | None = None


@dataclass
class Layout:
    width: float
    height: float
    shapes: list[Shape] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)


def _ranks(nodes: list[str], edges: list[tuple[str, str]]) -> dict[str, int]:
    succ = defaultdict(list)
    for a, b in edges:
        succ[a].append(b)
    # 去掉回边
    state: dict[str, int] = {}
    dag: list[tuple[str, str]] = []
    for root in nodes:
        if root in state:
            continue
        stack = [(root, iter(succ[root]))]
        state[root] = 1
        while stack:
            n, it = stack[-1]
            m = next(it, None)
            if m is None:
                state[n] = 2
                stack.pop()
            elif state.get(m) == 1:
                continue
            else:
                dag.append((n, m))
                if m not in state:
                    state[m] = 1
                    stack.append((m, iter(succ[m])))
    indeg = {n: 0 for n in nodes}
    out = defaultdict(list)
    for a, b in dag:
        out[a].append(b)
        indeg[b] += 1
    rank = {n: 0 for n in nodes}
    queue = [n for n in nodes if indeg[n] == 0]
    while queue:
        n = queue.pop(0)
        for m in out[n]:
            rank[m] = max(rank[m], rank[n] + 1)
            indeg[m] -= 1
            if indeg[m] == 0:
                queue.append(m)
    return rank


def build_layout(d: dict) -> Layout:
    acts = {a["id"]: a for a in d["activities"]}
    groups = {g["id"]: dict(g, members=[m for m in g["members"] if m in acts]) for g in d["groups"]}
    groups = {k: g for k, g in groups.items() if g["members"]}
    member_of = {m: gid for gid, g in groups.items() for m in g["members"]}
    frames = {pid: [c for c in cs if c not in member_of] for pid, cs in children_of(d).items() if pid not in member_of}
    frames = {pid: cs for pid, cs in frames.items() if cs}
    for pid, cs in frames.items():
        groups[pid] = {"id": pid, "name": acts[pid]["name"], "mode": acts[pid].get("sub_mode", "sequence"),
                       "members": cs, "frame": True}
        for c in cs:
            member_of[c] = pid
    rels = [r for r in d["relations"] if (r["from"] in acts or r["from"] in groups) and (r["to"] in acts or r["to"] in groups)]

    def top(n: str) -> str:
        return member_of.get(n, n)

    nodes = [a for a in acts if a not in member_of and a not in frames] + list(groups)
    forward = [(top(r["from"]), top(r["to"])) for r in rels
               if r["type"] not in ("rework", "monitor") and top(r["from"]) != top(r["to"])]
    rank = _ranks(nodes, forward)
    linked = {n for e in forward for n in e}
    for r in rels:
        f, t = top(r["from"]), top(r["to"])
        if r["type"] == "monitor" and f not in linked:
            rank[f] = rank[t]

    stage_index = {s["id"]: i for i, s in enumerate(d["stages"])}
    preds, succs = defaultdict(list), defaultdict(list)
    for a, b in forward:
        succs[a].append(b)
        preds[b].append(a)

    def own_stage(n: str):
        a = acts[groups[n]["members"][0]] if n in groups and n not in frames else acts[n]
        return stage_index.get(a["stage"])

    stage_of: dict[str, int] = {}
    for n in sorted(nodes, key=lambda n: rank[n]):
        s = own_stage(n)
        if s is None:
            ps = [stage_of[p] for p in preds[n] if p in stage_of]
            if ps:
                s = max(ps)
            else:
                ss = [own_stage(x) for x in succs[n] if own_stage(x) is not None]
                s = min(ss) if ss else 0
        stage_of[n] = s

    lanes = [r["id"] for r in d["roles"]]
    lane_names = {r["id"]: r["name"] for r in d["roles"]}

    def own_lane(n: str):
        a = acts[groups[n]["members"][0]] if n in groups and n not in frames else acts[n]
        return a["role"] if a["role"] in lane_names else None

    lane_of: dict[str, str] = {}
    for aid, a in acts.items():
        if a["role"] in lane_names:
            lane_of[aid] = a["role"]
    for aid in acts:
        if aid in lane_of:
            continue
        n = top(aid)
        cand = [own_lane(x) for x in preds[n] + succs[n] if own_lane(x)]
        if not cand:
            cand = [own_lane(top(r["from"])) for r in rels if top(r["to"]) == n and own_lane(top(r["from"]))]
        if cand and acts[aid]["kind"] == "external" and len(lanes) > 1:
            i = lanes.index(cand[0])
            lane_of[aid] = lanes[i + 1] if i + 1 < len(lanes) else lanes[i - 1]
        elif cand:
            lane_of[aid] = cand[0]
        else:
            if "_none" not in lane_names:
                lanes.append("_none")
                lane_names["_none"] = "未指定角色"
            lane_of[aid] = "_none"

    def node_lanes(n: str) -> list[str]:
        if n in frames:
            return [lane_of[n]] + [lane_of[m] for m in frames[n]]
        return [lane_of[m] for m in groups[n]["members"]] if n in groups else [lane_of[n]]

    # 列：先按阶段，再按拓扑层级
    order = sorted(nodes, key=lambda n: (stage_of[n], rank[n], nodes.index(n)))
    columns: list[list[str]] = []
    col_stage: list[int] = []
    col_of: dict[str, int] = {}
    for n in order:
        s = stage_of[n]
        need = max([col_of[p] + 1 for p in preds[n] if p in col_of and stage_of[p] == s] + [0])
        first = next((i for i, cs in enumerate(col_stage) if cs == s), len(columns))
        c = max(first, need)
        while True:
            if c == len(columns):
                columns.append([])
                col_stage.append(s)
            occupied = {l for m in columns[c] for l in node_lanes(m)}
            mine = node_lanes(n)
            clash = occupied & set(mine)
            if n in groups or any(m in groups for m in columns[c]):
                clash = clash or (columns[c] and True)
            if not clash:
                break
            c += 1
        columns[c].append(n)
        col_of[n] = c

    # 同一组内同一泳道有多个成员时，组占多列
    span = {}
    inner: dict[str, int] = {}
    for gid, g in groups.items():
        if gid in frames:
            inner.update(_frame_columns(frames[gid], g["mode"], rels, lane_of))
            span[gid] = max(inner[c] for c in frames[gid]) + 1
            continue
        per = defaultdict(int)
        for m in g["members"]:
            per[lane_of[m]] += 1
        span[gid] = max(per.values())
    col_x: list[float] = []
    x = LEFT + 40
    for c in columns:
        col_x.append(x)
        w = max([span.get(n, 1) for n in c] + [1])
        x += COL_W * w
    right = x + 20

    # 回退和跨度大的升级关系用连接符表示
    rework_targets: dict[str, str] = {}
    connector_rels = []
    def internal(r: dict) -> bool:
        f = top(r["from"])
        return f in frames and f == top(r["to"])

    for r in rels:
        f, t = top(r["from"]), top(r["to"])
        if internal(r):
            continue
        far = abs(col_of[t] - col_of[f]) > 3 or col_of[t] <= col_of[f]
        if r["type"] == "rework" or (r["type"] == "escalate" and far) or (col_of[t] <= col_of[f] and r["type"] != "monitor"):
            connector_rels.append(r)
            if t not in rework_targets:
                rework_targets[t] = f"R{len(rework_targets) + 1}"
    conn_ids = {r["id"] for r in connector_rels}

    def node_h(a: dict) -> float:
        if a["kind"] == "decision":
            return DH
        h = BH
        if a["deliverables"]:
            h += 6 + DOC_H
        return h

    extra = defaultdict(float)
    for r in connector_rels:
        extra[max(node_lanes(r["from"]), key=lanes.index)] = 80
    head = defaultdict(float)
    for t in rework_targets:
        first = min(node_lanes(t), key=lanes.index)
        head[first] = 40
    frame_head = defaultdict(float)
    frame_foot = defaultdict(float)
    for gid, g in groups.items():
        ls = node_lanes(gid)
        last = max(ls, key=lanes.index)
        if gid in frames:
            frame_head[min(ls, key=lanes.index)] = FRAME_H + 4
            foot = 8 + (DOC_H + 8 if acts[gid]["deliverables"] else 0)
            frame_foot[last] = max(frame_foot[last], foot)
        else:
            extra[last] += 18
    for l, h in frame_head.items():
        head[l] += h
    lane_h = {}
    for l in lanes:
        hs = [node_h(acts[a]) for a in acts if lane_of[a] == l and a not in frames]
        lane_h[l] = max(BASE_LANE, (max(hs) if hs else 0) + 24) + extra[l] + head[l] + frame_foot[l]
    lane_y = {}
    y = TITLE_H + STAGE_H
    for l in lanes:
        lane_y[l] = y
        y += lane_h[l]
    bottom = y

    L = Layout(right, bottom)
    S = L.shapes.append
    version = d["meta"].get("version", 1)
    S(Shape("title", "rect", 0, 0, right, TITLE_H, f"{d['process']['name']['text']}　第{version}版",
            size=22, bold=True, align="left"))
    S(Shape("stagehead", "rect", 0, TITLE_H, LEFT, STAGE_H, "阶段", fill=STAGE_COLOR, size=15, bold=True))
    for i, s in enumerate(d["stages"]):
        cs = [c for c, st in enumerate(col_stage) if st == i]
        if not cs:
            continue
        x0 = LEFT if cs[0] == 0 else col_x[cs[0]] - 40
        nxt = cs[-1] + 1
        x1 = right if nxt >= len(columns) else col_x[nxt] - 40
        mark = " *" if s["name"]["status"] == "inference" else ""
        S(Shape(f"stage_{s['id']}", "rect", x0, TITLE_H, x1 - x0, STAGE_H, f"{s['id']} {s['name']['text']}{mark}",
                fill=STAGE_COLOR, size=15, bold=True, ref=s["id"]))
        if cs[0] > 0:
            S(Shape(f"sep_{s['id']}", "rect", x0, TITLE_H + STAGE_H, 1, bottom - TITLE_H - STAGE_H,
                    fill="#A8A8D8", stroke=None))
    seps = [sh for sh in L.shapes if sh.id.startswith("sep_")]
    L.shapes = [sh for sh in L.shapes if not sh.id.startswith("sep_")]
    S = L.shapes.append
    for i, l in enumerate(lanes):
        fill = LANE_COLORS[i % 2]
        S(Shape(f"lane_{l}", "rect", LEFT, lane_y[l], right - LEFT, lane_h[l], fill=fill))
        S(Shape(f"laneh_{l}", "rect", 0, lane_y[l], LEFT, lane_h[l], lane_names[l], fill=fill, size=15, bold=True,
                ref=l if l != "_none" else None))
    L.shapes.extend(seps)

    pos: dict[str, Shape] = {}

    def place(aid: str, x: float) -> None:
        a = acts[aid]
        y = lane_y[lane_of[aid]] + 12 + head[lane_of[aid]]
        name = a["name"]["text"] + (" *" if a["name"]["status"] == "inference" else "")
        if a.get("subprocess"):
            name += f"\n（子流程 {a['subprocess']}）"
        st = a["name"]["status"]
        dst = a["description"]["status"] if a["description"]["text"] else st
        stroke, width = "#000000", 1.2
        if "confirmed" in (st, dst):
            stroke, width = CONFIRMED, 2.5
        elif "conflict" in (st, dst):
            stroke, width = "#C0392B", 2.5
        k = a["kind"]
        if k == "decision":
            sh = Shape(f"n_{aid}", "diamond", x - 5, y, DW, DH, name, header=aid, fill="#33CC33", ref=aid)
        elif k in ("start", "end"):
            sh = Shape(f"n_{aid}", "ellipse", x + 15, y, BW - 30, BH, name, fill="#C5D9F1", ref=aid)
        elif k == "external":
            sh = Shape(f"n_{aid}", "ellipse", x, y, BW, BH, name, dash=True, width=1.5, ref=aid)
        elif member_of.get(aid) in frames:
            sh = Shape(f"n_{aid}", "round", x, y, BW, BH, name, header=aid, fill=SUB_FILL,
                       stroke=stroke if width > 1.2 else FRAME_COLOR, width=width, ref=aid)
        else:
            sh = Shape(f"n_{aid}", "rect", x, y, BW, BH, name, header=aid, stroke=stroke, width=width, ref=aid,
                       fill="#EDE7F6" if a.get("subprocess") else "#FFFFFF")
        pos[aid] = sh
        S(sh)
        place_docs(aid, x, y + sh.h + 6)

    def place_docs(aid: str, x: float, y: float) -> None:
        docs = acts[aid]["deliverables"]
        if docs:
            shown = docs[:2]
            labels = [o["text"] + (f"（{o['condition']}）" if o.get("condition") else "") for o in shown]
            if len(docs) > 2:
                labels[1] += f" 等{len(docs) - 1}项"
            n = len(labels)
            w = BW + 10 if n == 1 else 88
            dx = x + (BW - (w * n + 4 * (n - 1))) / 2
            for i, lab in enumerate(labels):
                S(Shape(f"d_{aid}_{i}", "document", dx + i * (w + 4), y, w, DOC_H, lab,
                        fill="#FFFF00", size=11, ref=f"{aid}.deliverables"))

    for gid, g in groups.items():
        c = col_of[gid]
        gx = col_x[c]
        if gid in frames:
            ls = node_lanes(gid)
            first, last = min(ls, key=lanes.index), max(ls, key=lanes.index)
            y0 = lane_y[first] + head[first] - frame_head[first] + 4
            y1 = lane_y[last] + lane_h[last] - extra[last] - 4
            w = BW + (span[gid] - 1) * COL_W + 40
            a = acts[gid]
            name = a["name"]["text"] + (" *" if a["name"]["status"] == "inference" else "")
            st = {a["name"]["status"], a["description"]["status"] if a["description"]["text"] else ""}
            stroke = CONFIRMED if "confirmed" in st else "#C0392B" if "conflict" in st else FRAME_COLOR
            box = Shape(f"n_{gid}", "frame", gx - 20, y0, w, y1 - y0, name, header=gid, fill=None,
                        stroke=stroke, width=2, size=13, bold=True, ref=gid)
            pos[gid] = box
            S(box)
            for m in frames[gid]:
                place(m, gx + inner[m] * COL_W)
            place_docs(gid, gx, y1 - DOC_H - 6)
            continue
        ls = [lane_of[m] for m in g["members"]]
        y0 = min(lane_y[l] + head[l] for l in ls) + 3
        y1 = max(lane_y[l] + lane_h[l] for l in ls) - 3
        w = BW + (span[gid] - 1) * COL_W + 50
        box = Shape(f"n_{gid}", "rect", gx - 25, y0, w, y1 - y0, fill=None, stroke="#333333", width=1.5, dash=True, ref=gid)
        pos[gid] = box
        S(box)
        label = g["name"]["text"] + ("（并行）" if g["mode"] == "parallel" else "")
        S(Shape(f"gl_{gid}", "text", gx - 25, y1 - 18, w, 16, label, fill=None, stroke=None, size=11, color="#333333"))
        used = defaultdict(int)
        for m in g["members"]:
            l = lane_of[m]
            place(m, gx + used[l] * COL_W)
            used[l] += 1
    for n in nodes:
        if n not in groups:
            place(n, col_x[col_of[n]])

    # 连线
    def style(r: dict) -> tuple[str, str | None]:
        if r["type"] == "monitor":
            return "#777777", "dot"
        return EDGE_STYLES.get(r["status"], EDGE_STYLES["fact"])

    def anchor_y(sh: Shape, other: Shape) -> float:
        if sh.ref in frames:
            return min(max(other.cy, sh.y + FRAME_H + 20), sh.y + sh.h - 20)
        if sh.ref in groups:
            return min(max(other.cy, sh.y + 30), sh.y + sh.h - 30)
        return sh.cy

    obstacles = [sh for sh in L.shapes if sh.id.startswith(("n_", "d_"))]
    out_count = defaultdict(int)
    for r in rels:
        if r["id"] in conn_ids:
            continue
        s, t = pos[r["from"]], pos[r["to"]]
        color, dash = style(r)
        sy, ty = anchor_y(s, t), anchor_y(t, s)
        if internal(r) and (s.ref in frames or t.ref in frames):
            # 父活动与其子活动之间的关系，连到父活动框的边
            box, kid = (s, t) if s.ref in frames else (t, s)
            if s is box:
                pts = [(box.x, kid.cy), (kid.x, kid.cy)]
            else:
                pts = [(kid.x + kid.w, kid.cy), (box.x + box.w, kid.cy)]
        elif internal(r) and t.x <= s.x + s.w and abs(s.x - t.x) > 1:
            low = max(s.y + s.h, t.y + t.h) + 8
            pts = [(s.cx, s.y + s.h), (s.cx, low), (t.cx, low), (t.cx, t.y + t.h)]
        elif t.x > s.x + s.w:
            k = out_count[r["to"]]
            out_count[r["to"]] += 1
            mx = t.x - 22 - (k % 3) * 8
            mx = max(mx, s.x + s.w + 10)
            pts = [(s.x + s.w, sy), (mx, sy), (mx, ty), (t.x, ty)] if abs(sy - ty) > 1 else [(s.x + s.w, sy), (t.x, ty)]
            if _blocked(pts, obstacles, s, t):
                pts = _detour(s, t, sy, ty, obstacles, lane_y, lane_h)
        else:
            # 同列或反向的跟踪关系
            if t.y > s.y:
                pts = [(s.cx, s.y + s.h), (s.cx, t.y)] if abs(s.cx - t.cx) < 1 else [(s.cx, s.y + s.h), (s.cx, (s.y + s.h + t.y) / 2), (t.cx, (s.y + s.h + t.y) / 2), (t.cx, t.y)]
            else:
                pts = [(s.cx, s.y), (s.cx, (s.y + t.y + t.h) / 2), (t.cx, (s.y + t.y + t.h) / 2), (t.cx, t.y + t.h)]
        L.edges.append(Edge(f"e_{r['id']}", s.id, t.id, pts, r["condition"], color, dash, True, r["id"]))

    for t, tag in rework_targets.items():
        sh = pos[t]
        cid = f"cin_{t}"
        cx = sh.x + 20
        S(Shape(cid, "connector", cx, sh.y - 46, 36, 32, tag, fill="#FF0000", color="#FFFFFF", size=10, bold=True, ref=t))
        L.edges.append(Edge(f"cine_{t}", cid, sh.id, [(cx + 18, sh.y - 14), (cx + 18, sh.y)]))
    per_src = defaultdict(int)
    for r in connector_rels:
        s = pos[r["from"]]
        t = top(r["to"])
        i = per_src[r["from"]]
        per_src[r["from"]] += 1
        a = acts.get(r["from"]) if r["from"] not in frames else None
        base = s.y + (node_h(a) if a else s.h) + 14
        cx = s.x + 10 + i * 80
        cid = f"cout_{r['id']}"
        S(Shape(cid, "connector", cx, base, 40, 36, rework_targets[t], fill="#FF0000", color="#FFFFFF", size=11, bold=True, ref=t))
        if r["condition"]:
            S(Shape(f"cl_{r['id']}", "text", cx - 20, base + 36, 80, 26, r["condition"], fill=None, stroke=None, size=10))
        color, dash = style(r)
        sx = s.cx if s.kind in ("diamond", "ellipse") else min(max(cx + 20, s.x + 10), s.x + s.w - 10)
        L.edges.append(Edge(f"e_{r['id']}", s.id, cid, [(sx, s.y + s.h), (sx, base - 6), (cx + 20, base - 6), (cx + 20, base)],
                            "", color, dash, True, r["id"]))

    _legend(L, d, bottom)
    return L


def _frame_columns(kids: list[str], mode: str, rels: list[dict], lane_of: dict[str, str]) -> dict[str, int]:
    """安排父活动内部子活动所在的列。"""
    inside = set(kids)
    edges = [(r["from"], r["to"]) for r in rels
             if r["from"] in inside and r["to"] in inside and r["type"] not in ("rework", "monitor")]
    if edges:
        rank = _ranks(kids, edges)
    elif mode == "parallel":
        rank = {k: 0 for k in kids}
    else:
        rank = {k: i for i, k in enumerate(kids)}
    used: set[tuple[int, str]] = set()
    out: dict[str, int] = {}
    for k in sorted(kids, key=lambda k: (rank[k], kids.index(k))):
        c = max([rank[k]] + [out[a] + 1 for a, b in edges if b == k and a in out])
        while (c, lane_of[k]) in used:
            c += 1
        used.add((c, lane_of[k]))
        out[k] = c
    return out


def _hits(a, b, o: Shape) -> bool:
    x0, x1 = sorted((a[0], b[0]))
    y0, y1 = sorted((a[1], b[1]))
    return x1 > o.x + 1 and x0 < o.x + o.w - 1 and y1 > o.y + 1 and y0 < o.y + o.h - 1


def _blocked(pts, obstacles, s: Shape, t: Shape) -> bool:
    for o in obstacles:
        if o is s or o is t:
            continue
        # 组成员与所在组框之间不算阻挡
        if any(o.x <= e.x and o.y <= e.y and o.x + o.w >= e.x + e.w and o.y + o.h >= e.y + e.h for e in (s, t)):
            continue
        if any(e.x <= o.x and e.y <= o.y and e.x + e.w >= o.x + o.w and e.y + e.h >= o.y + o.h for e in (s, t)):
            continue
        if any(_hits(a, b, o) for a, b in zip(pts, pts[1:])):
            return True
    return False


def _detour(s: Shape, t: Shape, sy: float, ty: float, obstacles, lane_y, lane_h):
    sx, tx = s.x + s.w, t.x
    cands = []
    for mx in (sx + 18, sx + 30, tx - 18):
        cands.append([(sx, sy), (mx, sy), (mx, ty), (tx, ty)])
    lanes_y = sorted({y + 6 for y in lane_y.values()} | {lane_y[l] + lane_h[l] - 6 for l in lane_y},
                     key=lambda y: abs(y - sy) + abs(y - ty))
    for y in lanes_y:
        cands.append([(sx, sy), (sx + 14, sy), (sx + 14, y), (tx - 14, y), (tx - 14, ty), (tx, ty)])
    for c in cands:
        if not _blocked(c, obstacles, s, t):
            return c
    return cands[0]


def _legend(L: Layout, d: dict, bottom: float) -> None:
    y = bottom + 16
    width = max(L.width, 1600)
    L.width = width
    S = L.shapes.append
    S(Shape("lg_bg", "rect", 0, y, width, 120))
    S(Shape("lg_t", "text", 14, y + 22, 60, 24, "图例", fill=None, stroke=None, size=15, bold=True, align="left"))
    items = [
        ("rect", "活动", "#FFFFFF", False), ("diamond", "判断", "#33CC33", False),
        ("document", "交付件", "#FFFF00", False), ("ellipse", "外部流程", "#FFFFFF", True),
        ("rect", "活动组", "#FFFFFF", True), ("ellipse", "起止", "#C5D9F1", False),
    ]
    x = 80
    for i, (k, t, f, dash) in enumerate(items):
        S(Shape(f"lg_{i}", k, x, y + 12, 90, 42, t, fill=f, dash=dash, size=12))
        x += 104
    S(Shape("lg_c", "connector", x, y + 14, 40, 38, "R1", fill="#FF0000", color="#FFFFFF", size=11, bold=True))
    S(Shape("lg_ct", "text", x + 40, y + 24, 100, 20, "回退/跳转", fill=None, stroke=None, size=12, align="left"))
    x += 140
    for i, (st, lab) in enumerate((("fact", "事实"), ("confirmed", "人工确认"), ("inference", "推断"), ("missing", "缺失"), ("conflict", "冲突"))):
        color, dash = EDGE_STYLES[st]
        a, b = f"lga{i}", f"lgb{i}"
        S(Shape(a, "rect", x, y + 33, 1, 1, fill=None, stroke=None))
        S(Shape(b, "rect", x + 45, y + 33, 1, 1, fill=None, stroke=None))
        L.edges.append(Edge(f"lge{i}", a, b, [(x, y + 33), (x + 45, y + 33)], "", color, dash))
        S(Shape(f"lgt{i}", "text", x + 44, y + 24, 80, 20, lab, fill=None, stroke=None, size=12, align="left"))
        x += 125
    sub = "带标题栏的外框表示父活动，框内圆角框表示子活动。" if children_of(d) else ""
    S(Shape("lg_txt", "text", 80, y + 66, width - 100, 20,
            "名称后带 * 表示推断。蓝色边框表示人工确认，红色边框表示冲突。灰色点线表示跟踪。" + sub,
            fill=None, stroke=None, size=12, align="left"))
    files = "；".join(s["file"] for s in d["sources"])
    if len(files) > 120:
        files = files[:117] + "..."
    S(Shape("lg_src", "text", 80, y + 90, width - 100, 20, f"依据：{files}", fill=None, stroke=None, size=12,
            color="#555555", align="left"))
    L.height = y + 120
