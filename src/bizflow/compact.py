"""模型输入输出的精简格式：出处只在对象上标注一次，修改只返回变化部分。"""

from __future__ import annotations

import copy
import re
from typing import Any

from .ingest import Segment
from .model import (UNDERSTANDING_FIELDS, UNDERSTANDING_LISTS, _status, claim, normalize, normalize_suggestions,
                    normalize_template, normalize_understanding, sources, to_claim)

PROCESS_FIELDS = ("name", "purpose", "scope", "start", "end", "overview")
STAGE_LISTS = ("inputs", "outputs", "deliverables", "exit_criteria")
ACT_LISTS = ("inputs", "outputs", "deliverables")


def _items(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _list(value: Any) -> list:
    if value in (None, "", []):
        return []
    return value if isinstance(value, list) else [value]


class Refs:
    """资料片段的短编号 M1、M2……"""

    def __init__(self, segments: list[Segment]):
        self.segments = segments
        self.by_key: dict[tuple[str, str], str] = {}
        self.by_id: dict[str, dict] = {}
        for s in segments:
            key = (s.file, s.location)
            if key not in self.by_key:
                rid = f"M{len(self.by_id) + 1}"
                self.by_key[key] = rid
                self.by_id[rid] = {"file": s.file, "location": s.location}

    def fmt(self, segments: list[Segment]) -> str:
        return "\n\n".join(f"### [{self.by_key.get((s.file, s.location), '')}] 文件：{s.file}｜位置：{s.location}\n{s.text}"
                           for s in segments if s.text.strip())

    def resolve(self, value: Any) -> list[dict]:
        out: list[dict] = []
        for v in _list(value):
            if isinstance(v, str):
                parts = [x for x in re.split(r"[,，、\s]+", v.strip().strip("[]")) if x]
                if parts and all(x.strip("[]") in self.by_id or re.fullmatch(r"C\d+", x.strip("[]")) for x in parts):
                    found = [dict(self.by_id[x.strip("[]")]) if x.strip("[]") in self.by_id
                             else {"confirmation": x.strip("[]")} for x in parts]
                else:
                    found = sources(v)
            else:
                found = sources(v)
            out += [f for f in found if f not in out]
        return out

    def short(self, refs: list[dict]) -> list[str]:
        out = []
        for r in refs:
            if "confirmation" in r:
                out.append(r["confirmation"])
            else:
                out.append(self.by_key.get((r.get("file"), r.get("location"))) or f"{r.get('file')}#{r.get('location')}")
        return out

    def guess(self, text: str) -> list[dict]:
        """模型没有给出处时，找内容最接近的片段。"""
        if not self.segments:
            return []
        grams = {text[i:i + 2] for i in range(len(text) - 1)}
        best = max(self.segments, key=lambda s: sum(1 for g in grams if g in s.text))
        return [{"file": best.file, "location": best.location}]


def _text_of(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        return " ".join(_text_of(v) for k, v in obj.items() if k not in ("id", "src", "sources", "status"))
    if isinstance(obj, list):
        return " ".join(_text_of(v) for v in obj)
    return ""


class Expander:
    def __init__(self, refs: Refs, default: list[dict] | None = None):
        self.refs = refs
        self.default = default or []

    def own(self, obj: Any) -> list[dict]:
        if not isinstance(obj, dict):
            return []
        return self.refs.resolve(obj.get("src") or obj.get("sources"))

    def base(self, obj: Any, fallback: list[dict] | None = None) -> tuple[list[dict], str]:
        refs = self.own(obj)
        status = obj.get("status") if isinstance(obj, dict) else None
        if not refs:
            refs = fallback or self.default
        if not refs:
            refs, status = self.refs.guess(_text_of(obj)), status or "inference"
        return refs, self._status(status, refs)

    @staticmethod
    def _status(status: Any, refs: list[dict]) -> str:
        confirmed = any("confirmation" in r for r in refs)
        st = _status(status, "confirmed" if confirmed else "fact")
        if st == "confirmed" and not confirmed:
            st = "fact"
        return st

    def one(self, v: Any, base: tuple[list[dict], str]) -> dict:
        refs, status = base
        if isinstance(v, dict):
            own = self.own(v)
            if own:
                refs, status = own, self._status(v.get("status"), own)
            elif v.get("status"):
                status = self._status(v["status"], refs)
            c = claim(str(v.get("text") or v.get("name") or "").strip(), status, copy.deepcopy(refs))
            for k in ("note", "condition"):
                if v.get(k):
                    c[k] = str(v[k])
            return c
        text = "" if v is None else str(v).strip()
        return claim(text, status, copy.deepcopy(refs)) if text else claim("", "missing")

    def many(self, v: Any, base: tuple[list[dict], str]) -> list[dict]:
        return [c for c in (self.one(x, base) for x in _list(v)) if c["text"]]

    def understanding(self, u: dict, fallback: list[dict] | None = None) -> dict:
        base = self.base(u, fallback)
        out: dict[str, Any] = {"summary": str(u.get("summary") or "").strip()}
        for k in UNDERSTANDING_FIELDS:
            out[k] = self.one(u.get(k), base)
        for k in UNDERSTANDING_LISTS:
            out[k] = self.many(u.get(k), base)
        return out

    def suggestions(self, items: Any) -> list[dict]:
        fixed = []
        for s in _list(items):
            if isinstance(s, dict):
                s = dict(s, sources=self.own(s))
            fixed.append(s)
        return normalize_suggestions(fixed)

    def process(self, p: dict, base: tuple[list[dict], str]) -> dict:
        out: dict[str, Any] = {}
        for k in PROCESS_FIELDS + ("split_suggestion",):
            if p.get(k):
                out[k] = self.one(p[k], base)
        for k in ("inputs", "outputs"):
            if k in p:
                out[k] = self.many(p[k], base)
        if "terms" in p:
            out["terms"] = [{"name": t.get("name"), "definition": self.one(t.get("definition"), base)}
                            for t in _items(p["terms"])]
        return out

    def role(self, r: dict, base) -> dict:
        out = {k: r[k] for k in ("id", "name") if k in r}
        if "responsibilities" in r:
            out["responsibilities"] = self.many(r["responsibilities"], base)
        return out

    def stage(self, s: dict, base) -> dict:
        out = {k: s[k] for k in ("id",) if k in s}
        for k in ("name", "goal"):
            if k in s:
                out[k] = self.one(s[k], base)
        for k in STAGE_LISTS:
            if k in s:
                out[k] = self.many(s[k], base)
        return out

    def activity(self, a: dict, base) -> dict:
        out = {k: a[k] for k in ("id", "kind", "stage", "role", "parent", "sub_mode", "subprocess") if k in a}
        for k in ("name", "description"):
            if k in a:
                out[k] = self.one(a[k], base)
        for k in ACT_LISTS:
            if k in a:
                out[k] = self.many(a[k], base)
        if a.get("sub_activities"):
            out["sub_activities"] = []
            for sub in _list(a["sub_activities"]):
                sub = {"name": sub} if isinstance(sub, str) else sub
                if isinstance(sub, dict):
                    out["sub_activities"].append(self.activity(sub, self.base(sub, base[0])))
        return out

    def relation(self, r: dict, base) -> dict:
        refs, status = base
        out = {k: r[k] for k in ("id", "from", "to", "type", "condition", "note") if k in r}
        if not out.get("type") and out.get("condition"):
            out["type"] = "branch"
        out.update(status=status, sources=copy.deepcopy(refs))
        return out

    def group(self, g: dict, base) -> dict:
        out = {k: g[k] for k in ("id", "mode", "members") if k in g}
        if "name" in g:
            out["name"] = self.one(g["name"], base)
        return out

    def variant(self, v: dict, base) -> dict:
        return {"condition": v.get("condition") or "", "requirement": self.one(v.get("requirement"), base),
                "activities": v.get("activities") or []}

    def conflict(self, c: dict, base) -> dict:
        return {"topic": c.get("topic") or "", "alternatives": self.many(c.get("alternatives"), (base[0], "conflict")),
                "adopted": c.get("adopted") or "", "resolved_by": c.get("resolved_by")}

    def case(self, c: dict, base) -> dict:
        return {"name": c.get("name"), "origin": c.get("origin") or "source", "path": c.get("path") or [],
                "expected": self.one(c.get("expected"), base)}

    def question(self, q: dict, base) -> dict:
        out = {k: q[k] for k in ("id", "topic", "question", "impact", "current") if k in q}
        out.update(status=_status(q.get("status"), "missing"), sources=copy.deepcopy(base[0]))
        return out


def _named(ex: Expander, obj: dict, fallback: list[dict] | None = None) -> tuple[list[dict], str]:
    """对象的出处：优先 src，其次名称结论自带的出处。"""
    name = obj.get("name")
    if not ex.own(obj) and isinstance(name, dict) and ex.own(name):
        return ex.base(name)
    return ex.base(obj, fallback)


def expand_definition(res: dict, refs: Refs, understanding: dict | None = None) -> dict:
    root = refs.resolve(res.get("src"))
    ex = Expander(refs, root)
    proc = res.get("process") if isinstance(res.get("process"), dict) else {}
    pbase = _named(ex, proc)
    out: dict[str, Any] = {"process": ex.process(proc, pbase)}
    u = understanding or {}
    if not out["process"].get("scope") and (u.get("boundary") or {}).get("text"):
        out["process"]["scope"] = copy.deepcopy(u["boundary"])
    shared = pbase[0]

    out["roles"] = []
    for r in _list(res.get("roles")):
        r = {"name": r} if isinstance(r, str) else r
        if isinstance(r, dict):
            out["roles"].append(ex.role(r, ex.base(r, shared)))

    stage_base: dict[str, list[dict]] = {}
    out["stages"] = []
    for i, s in enumerate(_items(res.get("stages")), 1):
        b = _named(ex, s, shared)
        st = ex.stage(dict(s, id=str(s.get("id") or f"S{i}")), b)
        stage_base[st["id"]] = b[0]
        stage_base[to_claim(st.get("name"))["text"]] = b[0]
        out["stages"].append(st)

    act_base: dict[str, tuple[list[dict], str]] = {}
    out["activities"] = []
    for i, a in enumerate(_items(res.get("activities")), 1):
        b = _named(ex, a, stage_base.get(str(a.get("stage"))) or shared)
        act = ex.activity(dict(a, id=str(a.get("id") or f"{i * 10:03d}")), b)
        act_base[act["id"]] = b
        for sub in act.get("sub_activities") or []:
            if sub.get("id"):
                act_base[str(sub["id"])] = b
        out["activities"].append(act)

    out["groups"] = []
    for i, g in enumerate(_items(res.get("groups")), 1):
        members = [str(m) for m in _list(g.get("members"))]
        fb = next((act_base[m][0] for m in members if m in act_base), shared)
        b = _named(ex, g, fb)
        grp = ex.group(dict(g, id=str(g.get("id") or f"G{i}"), name=g.get("name") or "并行活动"), b)
        act_base[grp["id"]] = b
        out["groups"].append(grp)

    out["relations"] = []
    for r in _items(res.get("relations")):
        fb = act_base.get(str(r.get("from"))) or act_base.get(str(r.get("to"))) or pbase
        b = ex.base(r) if ex.own(r) else (fb[0], ex._status(r.get("status"), fb[0]) if r.get("status") else fb[1])
        out["relations"].append(ex.relation(r, b))

    if isinstance(res.get("start"), dict):
        st = dict(res["start"])
        if st.get("name"):
            st["name"] = ex.one(st["name"], pbase)
        out["start"] = st
    out["ends"] = [dict(e, name=ex.one(e["name"], pbase)) if e.get("name") else dict(e) for e in _items(res.get("ends"))]
    out["rules"] = ex.many(res.get("rules"), pbase)
    out["variants"] = [ex.variant(v, ex.base(v, shared)) for v in _items(res.get("variants"))]
    out["conflicts"] = [ex.conflict(c, ex.base(c, shared)) for c in _items(res.get("conflicts"))]
    out["cases"] = [ex.case(c, ex.base(c, shared)) for c in _items(res.get("cases"))]
    out["questions"] = [ex.question(q, (ex.own(q) or shared, "missing")) for q in _items(res.get("questions"))]
    _fill_flows(out)
    return out


def _fill_flows(d: dict) -> None:
    """补齐精简输出中省略的阶段输入输出，并把阶段交付件挂到活动上。"""
    prev: list[dict] = d["process"].get("inputs") or []
    for s in d["stages"]:
        acts = [a for a in d["activities"] if str(a.get("stage")) == s["id"] and a.get("kind") not in
                ("start", "end", "external")]
        docs = s.get("deliverables") or []
        act_docs = [x for a in acts for x in a.get("deliverables") or []]
        if docs and acts and not act_docs:
            acts[-1]["deliverables"] = copy.deepcopy(docs)
        if act_docs and not docs:
            s["deliverables"] = copy.deepcopy(act_docs)
        if not s.get("outputs"):
            outs = s.get("deliverables") or [x for a in acts for x in a.get("outputs") or []]
            if outs:
                s["outputs"] = copy.deepcopy(outs)
        if not s.get("inputs") and prev:
            s["inputs"] = copy.deepcopy(prev)
        prev = s.get("outputs") or prev
    p = d["process"]
    if not p.get("outputs") and d["stages"] and d["stages"][-1].get("outputs"):
        p["outputs"] = copy.deepcopy(d["stages"][-1]["outputs"])


# ---------- 给模型阅读的精简形式 ----------

def shrink(value: Any, refs: Refs) -> Any:
    if isinstance(value, list):
        return [shrink(v, refs) for v in value]
    if not isinstance(value, dict):
        return value
    if "text" in value and "status" in value and "sources" in value and "id" not in value:
        return value["text"]
    out = {}
    for k, v in value.items():
        if k in ("sources", "status", "note") and "from" in value:
            continue
        if k == "sources":
            out["src"] = refs.short(sources(v))
            continue
        v = shrink(v, refs)
        if v in (None, "", [], {}):
            continue
        if (k == "sub_mode" and v == "sequence") or (k == "kind" and v == "task"):
            continue
        if k == "type" and v == "sequence" and "from" in value:
            continue
        out[k] = v
    name = value.get("name")
    if isinstance(name, dict) and name.get("sources"):
        out["src"] = refs.short(name["sources"])
    return out


# ---------- 增量修改 ----------

def _keep(old: Any, new: Any) -> Any:
    """内容没有变化时沿用原来的结论。"""
    if isinstance(new, dict) and isinstance(old, dict) and "text" in new and old.get("text") == new["text"]:
        return old
    if isinstance(new, list) and isinstance(old, list) and new and isinstance(new[0], dict) and "text" in new[0]:
        prev = {c.get("text"): c for c in old if isinstance(c, dict)}
        return [prev.get(c["text"], c) for c in new]
    return new


def _merge(target: dict, changes: dict) -> None:
    for k, v in changes.items():
        if k == "id":
            continue
        target[k] = _keep(target.get(k), v)


def _upsert(items: list[dict], changes: list[dict], prefix: str) -> None:
    index = {str(x["id"]): x for x in items}
    for c in changes:
        cid = str(c.get("id") or "")
        if cid in index:
            _merge(index[cid], c)
            continue
        if not c.get("name"):
            continue
        n = len(items) + 1
        while not cid or cid in index:
            cid = f"{prefix}{n}"
            n += 1
        c = dict(c, id=cid)
        items.append(c)
        index[cid] = c


def _ids(value: Any) -> set[str]:
    return {str(x) for x in _list(value)}


def apply_patch(d: dict, patch: dict, refs: Refs, conf_id: str | None = None, stage: str | None = None) -> dict:
    d = copy.deepcopy(d)
    default = [{"confirmation": conf_id}] if conf_id else []
    ex = Expander(refs, refs.resolve(patch.get("src")) or default)

    def base(obj: dict, current: dict | None = None):
        if ex.own(obj) or ex.default:
            return ex.base(obj)
        name = (current or {}).get("name")
        return ex.base(obj, name.get("sources") if isinstance(name, dict) else None)

    remove = patch.get("remove") if isinstance(patch.get("remove"), dict) else {}

    if isinstance(patch.get("process"), dict):
        p = patch["process"]
        _merge(d["process"], ex.process(p, base(p, d["process"])))

    for key, prefix, conv in (("roles", "R", ex.role), ("stages", "S", ex.stage), ("groups", "G", ex.group)):
        index = {x["id"]: x for x in d[key]}
        changes = [conv(x, base(x, index.get(str(x.get("id"))))) for x in _items(patch.get(key))]
        _upsert(d[key], changes, prefix)

    if _list(patch.get("stage_order")):
        order = [str(x) for x in _list(patch["stage_order"])]
        d["stages"].sort(key=lambda s: order.index(s["id"]) if s["id"] in order else len(order))

    index = {a["id"]: a for a in d["activities"]}
    changes = []
    for a in _items(patch.get("activities")):
        cur = index.get(str(a.get("id")))
        c = ex.activity(a, base(a, cur))
        if not cur and stage and not c.get("stage"):
            c["stage"] = stage
        if c.get("sub_activities"):
            for j, sub in enumerate(c.pop("sub_activities"), 1):
                sub.update(id=str(sub.get("id") or f"{c.get('id')}.{j}"), parent=str(c.get("id")))
                changes.append(sub)
        changes.append(c)
    _upsert(d["activities"], changes, "N")

    gone = _ids(remove.get("activities")) | _ids(remove.get("groups"))
    gone |= {a["id"] for a in d["activities"] if a.get("parent") in gone}
    if gone:
        _bridge(d, gone)
    d["activities"] = [a for a in d["activities"] if a["id"] not in gone]
    d["groups"] = [g for g in d["groups"] if g["id"] not in gone]
    for key in ("roles", "stages", "questions"):
        drop = _ids(remove.get(key))
        if drop:
            d[key] = [x for x in d[key] if x["id"] not in drop]

    for r in _list(remove.get("relations")):
        if isinstance(r, dict):
            f, t = str(r.get("from")), str(r.get("to"))
        elif isinstance(r, list) and len(r) >= 2:
            f, t = str(r[0]), str(r[1])
        else:
            parts = re.split(r"\s*(?:→|->|>)\s*", str(r))
            if len(parts) != 2:
                d["relations"] = [x for x in d["relations"] if x["id"] != str(r)]
                continue
            f, t = parts
        d["relations"] = [x for x in d["relations"] if not (x["from"] == f and x["to"] == t)]
    acts = {str(a["id"]): a for a in d["activities"]}
    for r in _items(patch.get("relations")):
        f, t = str(r.get("from")), str(r.get("to"))
        cur = next((x for x in d["relations"] if x["from"] == f and x["to"] == t), None)
        new = ex.relation(r, base(r, acts.get(f)))
        new.pop("id", None)
        if cur:
            cur.update({k: v for k, v in new.items()})
        else:
            d["relations"].append(dict(new, id=""))

    if "rules" in patch:
        d["rules"] = _keep(d["rules"], ex.many(patch["rules"], ex.base({})))
    if "variants" in patch:
        d["variants"] = [ex.variant(v, ex.base(v)) for v in _items(patch["variants"])]
    if "conflicts" in patch:
        d["conflicts"] = [ex.conflict(c, ex.base(c)) for c in _items(patch["conflicts"])]
    for c in _items(patch.get("cases")):
        new = ex.case(c, ex.base(c))
        d["cases"] = [x for x in d["cases"] if x["name"] != new["name"]] + [new]
    qindex = {q["id"]: q for q in d["questions"]}
    for q in _items(patch.get("questions")):
        cur = qindex.get(str(q.get("id")))
        if cur:
            cur.update({k: q[k] for k in ("topic", "question", "current") if q.get(k)})
        elif q.get("question"):
            d["questions"].append(ex.question(q, (ex.own(q) or ex.default or refs.guess(str(q["question"])), "missing")))
    return normalize(d)


def _bridge(d: dict, gone: set[str]) -> None:
    """删除节点后，把前后节点接起来。"""
    flow = [r for r in d["relations"] if r["type"] not in ("rework", "monitor", "call")]

    def after(n: str, seen: set[str]) -> list[str]:
        out = []
        for r in flow:
            if r["from"] == n and r["to"] not in seen:
                seen.add(r["to"])
                out += after(r["to"], seen) if r["to"] in gone else [r["to"]]
        return out

    added = []
    for r in flow:
        if r["to"] in gone and r["from"] not in gone:
            for t in after(r["to"], {r["to"]}):
                if t != r["from"]:
                    added.append(dict(r, id="", to=t))
    d["relations"] = [r for r in d["relations"] if r["from"] not in gone and r["to"] not in gone] + added


def patch_understanding(u: dict, changes: Any, refs: Refs, conf_id: str) -> dict:
    if not isinstance(changes, dict) or not changes:
        return u
    ex = Expander(refs, refs.resolve(changes.get("src")) or [{"confirmation": conf_id}])
    new = ex.understanding(changes)
    out = copy.deepcopy(u)
    for k in changes:
        if k in out and new.get(k):
            out[k] = _keep(out[k], new[k])
    return normalize_understanding(out)


def patch_suggestions(items: list[dict], changes: Any, refs: Refs) -> list[dict]:
    out = copy.deepcopy(items)
    index = {s["id"]: s for s in out}
    ex = Expander(refs)
    for c in _list(changes):
        if isinstance(c, str):
            c = {"text": c}
        if not isinstance(c, dict):
            continue
        cur = index.get(str(c.get("id")))
        if cur is None:
            cur = next((s for s in out if c.get("text") and s["text"] == str(c["text"]).strip()), None)
        if cur:
            for k in ("kind", "text", "reason", "state", "response"):
                if c.get(k):
                    cur[k] = c[k]
        elif c.get("text"):
            n = len(out) + 1
            while f"A{n:02d}" in index:
                n += 1
            new = ex.suggestions([dict(c, id=f"A{n:02d}")])[0]
            out.append(new)
            index[new["id"]] = new
    return normalize_suggestions(out)


def patch_templates(items: list[dict], res: dict) -> list[dict]:
    drop = _ids(res.get("remove"))
    out = [copy.deepcopy(t) for t in items if t["id"] not in drop and t["name"] not in drop]
    for t in _items(res.get("templates")):
        cur = next((x for x in out if x["id"] == str(t.get("id")) or (t.get("name") and x["name"] == t["name"])), None)
        if cur:
            merged = dict(cur, **{k: v for k, v in t.items() if k not in ("id", "file")})
            cur.update(normalize_template(dict(merged, file="")))
        elif t.get("name"):
            used = {x["id"] for x in out}
            n = len(out) + 1
            while f"T{n:02d}" in used:
                n += 1
            out.append(normalize_template(dict(t, id=f"T{n:02d}", file="")))
    return out

