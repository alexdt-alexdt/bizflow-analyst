"""流程定义的数据结构和规范化。"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterator

SCHEMA_VERSION = "2.0"

STATUSES = {
    "fact": "事实",
    "confirmed": "人工确认",
    "inference": "推断",
    "missing": "缺失",
    "conflict": "冲突",
}
STATUS_ALIASES = {v: k for k, v in STATUSES.items()}

KINDS = {"task": "活动", "decision": "判断", "start": "开始", "end": "结束", "external": "外部流程"}

RELATION_TYPES = {
    "sequence": "先后",
    "branch": "分支",
    "parallel": "并行",
    "join": "汇合",
    "rework": "回退",
    "escalate": "升级",
    "monitor": "跟踪",
    "call": "调用外部流程",
}

MAX_QUESTIONS = 5


def claim(text: str, status: str = "fact", sources: list | None = None, note: str = "") -> dict:
    c = {"text": text, "status": status, "sources": sources or []}
    if note:
        c["note"] = note
    return c


def _status(value: Any, default: str = "inference") -> str:
    v = str(value or "").strip()
    v = STATUS_ALIASES.get(v, v.lower())
    return v if v in STATUSES else default


def _source(s: Any) -> dict | None:
    if isinstance(s, str):
        s = s.strip()
        if re.fullmatch(r"C\d+", s):
            return {"confirmation": s}
        m = re.match(r"(.+?)\s*[#|｜]\s*(.+)", s)
        return {"file": m.group(1), "location": m.group(2)} if m else ({"file": s, "location": ""} if s else None)
    if not isinstance(s, dict):
        return None
    if s.get("confirmation"):
        return {"confirmation": str(s["confirmation"])}
    f = s.get("file")
    if not f:
        return None
    loc = s.get("location")
    if loc in (None, "") and s.get("page") not in (None, ""):
        loc = f"第{s['page']}页"
    if isinstance(loc, int) or (isinstance(loc, str) and loc.isdigit()):
        loc = f"第{loc}页"
    return {"file": str(f), "location": str(loc or "")}


def sources(value: Any) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        value = [value]
    out = []
    for s in value:
        n = _source(s)
        if n and n not in out:
            out.append(n)
    return out


def to_claim(value: Any, default_status: str = "inference") -> dict:
    if isinstance(value, dict):
        c = claim(str(value.get("text") or value.get("name") or "").strip(),
                  _status(value.get("status"), default_status), sources(value.get("sources")))
        if value.get("note"):
            c["note"] = str(value["note"])
        if value.get("condition"):
            c["condition"] = str(value["condition"])
        return c
    text = "" if value is None else str(value).strip()
    return claim(text, default_status if text else "missing")


def to_claims(value: Any) -> list[dict]:
    if value in (None, "", []):
        return []
    if not isinstance(value, list):
        value = [value]
    return [c for c in (to_claim(v) for v in value) if c["text"]]


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _id(value: Any, fallback: str) -> str:
    s = str(value).strip() if value not in (None, "") else ""
    return s or fallback


def normalize(raw: dict) -> dict:
    """把模型输出整理成固定结构，补齐缺省字段。"""
    d = copy.deepcopy(raw)
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    out["meta"] = d.get("meta") or {}
    out["sources"] = _list(d.get("sources"))
    out["confirmations"] = _list(d.get("confirmations"))

    p = d.get("process") or {}
    proc = {k: to_claim(p.get(k)) for k in ("name", "purpose", "scope", "start", "end")}
    proc["inputs"] = to_claims(p.get("inputs"))
    proc["outputs"] = to_claims(p.get("outputs"))
    split = p.get("split_suggestion")
    proc["split_suggestion"] = to_claim(split) if split and to_claim(split)["text"] else None
    proc["overview"] = to_claim(p.get("overview"))
    proc["terms"] = [{"name": str(t.get("name") or "").strip(), "definition": to_claim(t.get("definition"))}
                     for t in _list(p.get("terms")) if isinstance(t, dict) and t.get("name")]
    out["process"] = proc
    out["understanding"] = normalize_understanding(d.get("understanding"))

    roles = []
    for i, r in enumerate(_list(d.get("roles")), 1):
        if isinstance(r, str):
            r = {"name": r}
        roles.append({"id": _id(r.get("id"), f"R{i}"), "name": str(r.get("name") or r.get("id") or f"角色{i}"),
                      "responsibilities": to_claims(r.get("responsibilities"))})
    out["roles"] = roles
    role_by_name = {r["name"]: r["id"] for r in roles}

    stages = []
    for i, s in enumerate(_list(d.get("stages")), 1):
        stages.append({
            "id": _id(s.get("id"), f"S{i}"),
            "name": to_claim(s.get("name")),
            "goal": to_claim(s.get("goal")),
            "inputs": to_claims(s.get("inputs")),
            "outputs": to_claims(s.get("outputs")),
            "exit_criteria": to_claims(s.get("exit_criteria")),
            "deliverables": to_claims(s.get("deliverables")),
        })
    out["stages"] = stages
    stage_by_name = {s["name"]["text"]: s["id"] for s in stages}

    flat = []
    for i, a in enumerate(_list(d.get("activities")), 1):
        if not isinstance(a, dict):
            continue
        aid = _id(a.get("id"), f"A{i:02d}")
        a["id"] = aid
        flat.append(a)
        for j, sub in enumerate(_list(a.get("sub_activities") or a.get("children")), 1):
            if isinstance(sub, str):
                sub = {"name": sub}
            if isinstance(sub, dict):
                sub = dict(sub, parent=aid, id=_id(sub.get("id"), f"{aid}.{j}"))
                flat.append(sub)

    acts = []
    for i, a in enumerate(flat, 1):
        kind = str(a.get("kind") or "task").lower()
        role = a.get("role")
        role = role_by_name.get(role, role) if role else None
        stage = a.get("stage")
        stage = stage_by_name.get(stage, stage) if stage else None
        acts.append({
            "id": _id(a.get("id"), f"A{i:02d}"),
            "name": to_claim(a.get("name")),
            "kind": kind if kind in KINDS else "task",
            "stage": str(stage) if stage else None,
            "role": str(role) if role else None,
            "description": to_claim(a.get("description")),
            "inputs": to_claims(a.get("inputs")),
            "outputs": to_claims(a.get("outputs")),
            "deliverables": to_claims(a.get("deliverables")),
            "parent": str(a["parent"]) if a.get("parent") not in (None, "") else None,
            "sub_mode": "parallel" if a.get("sub_mode") == "parallel" else "sequence",
            "subprocess": str(a["subprocess"]) if a.get("subprocess") else None,
        })
    by_id = {a["id"]: a for a in acts}
    by_name = {a["name"]["text"]: a["id"] for a in acts if not a["parent"]}
    for a in acts:
        if a["parent"]:
            a["parent"] = a["parent"] if a["parent"] in by_id else by_name.get(a["parent"], a["parent"])
            par = by_id.get(a["parent"])
            if par and par is not a:
                a["stage"] = a["stage"] or par["stage"]
                a["role"] = a["role"] or par["role"]
    out["activities"] = acts

    groups = []
    for i, g in enumerate(_list(d.get("groups")), 1):
        groups.append({
            "id": _id(g.get("id"), f"G{i}"),
            "name": to_claim(g.get("name")),
            "mode": g.get("mode") if g.get("mode") in ("parallel", "sequence") else "parallel",
            "members": [str(m) for m in _list(g.get("members"))],
        })
    out["groups"] = groups

    rels = []
    for i, r in enumerate(_list(d.get("relations")), 1):
        t = str(r.get("type") or "sequence").lower()
        rel = {
            "id": _id(r.get("id"), f"F{i:02d}"),
            "from": str(r.get("from") or ""),
            "to": str(r.get("to") or ""),
            "type": t if t in RELATION_TYPES else "sequence",
            "condition": str(r.get("condition") or ""),
            "status": _status(r.get("status")),
            "sources": sources(r.get("sources")),
        }
        if r.get("note"):
            rel["note"] = str(r["note"])
        rels.append(rel)
    out["relations"] = rels

    out["rules"] = to_claims(d.get("rules"))
    out["variants"] = [{
        "condition": str(v.get("condition") or ""),
        "requirement": to_claim(v.get("requirement")),
        "activities": [str(x) for x in _list(v.get("activities"))],
    } for v in _list(d.get("variants"))]
    out["conflicts"] = [{
        "topic": str(c.get("topic") or ""),
        "alternatives": to_claims(c.get("alternatives")),
        "adopted": str(c.get("adopted") or ""),
        "resolved_by": c.get("resolved_by") or None,
    } for c in _list(d.get("conflicts"))]
    out["cases"] = [{
        "name": str(c.get("name") or f"案例{i}"),
        "origin": "source" if c.get("origin") == "source" else "derived",
        "path": [str(x) for x in _list(c.get("path"))],
        "expected": to_claim(c.get("expected")),
    } for i, c in enumerate(_list(d.get("cases")), 1)]

    qs = []
    for i, q in enumerate(_list(d.get("questions")), 1):
        if not str(q.get("question") or "").strip():
            continue
        qs.append({
            "id": _id(q.get("id"), f"Q{i:02d}"),
            "topic": str(q.get("topic") or ""),
            "question": str(q["question"]).strip(),
            "impact": q.get("impact") if q.get("impact") in ("skeleton", "detail") else "skeleton",
            "status": _status(q.get("status"), "missing"),
            "sources": sources(q.get("sources")),
            "current": str(q.get("current") or ""),
        })
    out["questions"] = qs
    out["coverage"] = normalize_coverage(d.get("coverage"))
    out["suggestions"] = normalize_suggestions(d.get("suggestions"))
    out["subprocesses"] = []
    for i, sp in enumerate(_list(d.get("subprocesses")), 1):
        if isinstance(sp, dict) and isinstance(sp.get("definition"), dict):
            sub = normalize(dict(sp["definition"], subprocesses=[], templates=[]))
            out["subprocesses"].append({"id": _id(sp.get("id"), f"SP{i}"), "owner": str(sp.get("owner") or ""),
                                        "definition": sub})
    out["templates"] = [normalize_template(t, i) for i, t in enumerate(_list(d.get("templates")), 1)
                        if isinstance(t, dict) and t.get("name")]
    return out


SUGGESTION_KINDS = {"question": "疑问", "gap": "缺失", "conflict": "冲突", "improve": "改进建议"}


def normalize_suggestions(value: Any) -> list[dict]:
    out = []
    for i, s in enumerate(_list(value), 1):
        if isinstance(s, str):
            s = {"text": s}
        if not isinstance(s, dict) or not str(s.get("text") or "").strip():
            continue
        kind = s.get("kind") if s.get("kind") in SUGGESTION_KINDS else "improve"
        state = s.get("state") if s.get("state") in ("open", "accepted", "rejected") else "open"
        out.append({"id": _id(s.get("id"), f"A{i:02d}"), "kind": kind, "text": str(s["text"]).strip(),
                    "reason": str(s.get("reason") or ""), "sources": sources(s.get("sources")),
                    "state": state, "response": str(s.get("response") or "")})
    return out


TEMPLATE_FORMATS = ("xlsx", "docx", "md")


def normalize_template(t: dict, i: int = 1) -> dict:
    sections = []
    for sec in _list(t.get("sections")):
        if not isinstance(sec, dict):
            continue
        fields = []
        for f in _list(sec.get("fields")):
            if isinstance(f, str):
                f = {"name": f}
            if isinstance(f, dict) and f.get("name"):
                fields.append({"name": str(f["name"]), "type": str(f.get("type") or "文本"),
                               "required": bool(f.get("required")),
                               "options": [str(o) for o in _list(f.get("options"))],
                               "note": str(f.get("note") or "")})
        columns = [str(c.get("name") if isinstance(c, dict) else c) for c in _list(sec.get("columns"))]
        rows = [[str(x) for x in row] for row in _list(sec.get("rows")) if isinstance(row, list)]
        sections.append({"title": str(sec.get("title") or ""), "fields": fields, "columns": columns, "rows": rows})
    return {
        "id": _id(t.get("id"), f"T{i:02d}"),
        "name": str(t["name"]).strip(),
        "kind": str(t.get("kind") or "表单"),
        "format": t.get("format") if t.get("format") in TEMPLATE_FORMATS else "xlsx",
        "purpose": str(t.get("purpose") or ""),
        "activities": [str(x) for x in _list(t.get("activities"))],
        "owner": str(t.get("owner") or ""),
        "receiver": str(t.get("receiver") or ""),
        "based_on": str(t.get("based_on") or ""),
        "changes": [str(x) for x in _list(t.get("changes"))],
        "sections": sections,
        "file": str(t.get("file") or ""),
    }


UNDERSTANDING_FIELDS = {
    "object": "业务对象",
    "essence": "业务本质",
    "value": "业务价值",
    "boundary": "业务边界",
}
UNDERSTANDING_LISTS = {
    "participants": "参与方",
    "decisions": "关键决策",
    "lifecycle": "状态变化",
    "terms": "关键术语",
    "materials": "资料关系",
}


def normalize_understanding(u: Any) -> dict | None:
    if not isinstance(u, dict) or not u:
        return None
    out: dict[str, Any] = {"summary": str(u.get("summary") or "").strip()}
    for k in UNDERSTANDING_FIELDS:
        out[k] = to_claim(u.get(k))
    for k in UNDERSTANDING_LISTS:
        out[k] = to_claims(u.get(k))
    return out


def normalize_coverage(c: Any) -> dict | None:
    if not isinstance(c, dict):
        return None
    items = []
    for i, it in enumerate(_list(c.get("omissions")), 1):
        if not isinstance(it, dict):
            continue
        content = to_claim(it.get("content"))
        if not content["text"]:
            continue
        items.append({
            "id": _id(it.get("id"), f"M{i:02d}"),
            "content": content,
            "stage": str(it["stage"]) if it.get("stage") else None,
            "suggestion": str(it.get("suggestion") or ""),
            "resolved": bool(it.get("resolved")),
        })
    return {"checked": int(c.get("checked") or 0), "omissions": items,
            "uncited": sources(c.get("uncited"))}


def children_of(d: dict) -> dict[str, list[str]]:
    """父活动编号到子活动编号的映射。只认一层有效的父子关系。"""
    by_id = {a["id"]: a for a in d["activities"]}
    out: dict[str, list[str]] = {}
    for a in d["activities"]:
        pid = a.get("parent")
        par = by_id.get(pid) if pid else None
        if par is not None and par is not a and not par.get("parent"):
            out.setdefault(pid, []).append(a["id"])
    return out


def parent_map(d: dict) -> dict[str, str]:
    return {c: p for p, cs in children_of(d).items() for c in cs}


def limit_questions(d: dict, limit: int = MAX_QUESTIONS) -> None:
    """只保留影响流程骨架的问题，并限制数量。"""
    qs = [q for q in d["questions"] if q["impact"] == "skeleton"]
    qs.sort(key=lambda q: {"conflict": 0, "missing": 1, "inference": 2}.get(q["status"], 3))
    qs = qs[:limit]
    for i, q in enumerate(qs, 1):
        q["id"] = f"Q{i:02d}"
    d["questions"] = qs


def ensure_terminals(d: dict) -> None:
    """没有开始或结束节点时，按流程起终点补上。"""
    acts = d["activities"]
    if not acts:
        return
    member_of = {m: g["id"] for g in d["groups"] for m in g["members"]}
    parents = parent_map(d)
    owner = dict(member_of)
    owner.update({c: member_of.get(p, p) for c, p in parents.items()})
    nodes = [a["id"] for a in acts if a["id"] not in owner] + [g["id"] for g in d["groups"]]
    flow = [r for r in d["relations"] if r["type"] not in ("rework", "monitor", "call")
            and owner.get(r["from"], r["from"]) != owner.get(r["to"], r["to"])]
    incoming = {owner.get(r["to"], r["to"]) for r in flow}
    outgoing = {owner.get(r["from"], r["from"]) for r in flow}
    by_id = {a["id"]: a for a in acts}
    ids = set(by_id) | {g["id"] for g in d["groups"]}

    def add(kind: str, nid: str, src: dict, targets: list[str]) -> None:
        while nid in ids:
            nid += "_"
        ids.add(nid)
        name = copy.deepcopy(src) if src["text"] else claim("开始" if kind == "start" else "结束", "inference")
        acts.append({"id": nid, "name": name, "kind": kind, "stage": None, "role": None,
                     "description": claim("", "missing"), "inputs": [], "outputs": [], "deliverables": [],
                     "parent": None, "sub_mode": "sequence", "subprocess": None})
        for t in targets:
            f, to = (nid, t) if kind == "start" else (t, nid)
            d["relations"].append({"id": f"F{len(d['relations']) + 1:02d}x", "from": f, "to": to, "type": "sequence",
                                   "condition": "", "status": name["status"], "sources": copy.deepcopy(name["sources"])})

    def eligible(n: str) -> bool:
        a = by_id.get(n)
        return a is None or a["kind"] in ("task", "decision")

    if not any(a["kind"] == "start" for a in acts):
        heads = [n for n in nodes if n not in incoming and eligible(n)]
        if heads:
            add("start", "START", d["process"]["start"], heads)
    if not any(a["kind"] == "end" for a in acts):
        tails = [n for n in nodes if n not in outgoing and eligible(n)]
        if tails:
            add("end", "END", d["process"]["end"], tails)


def iter_claims(d: dict) -> Iterator[tuple[str, dict]]:
    """遍历定义中所有带出处的结论。"""
    p = d["process"]
    for k in ("name", "purpose", "scope", "start", "end"):
        yield f"process.{k}", p[k]
    for k in ("inputs", "outputs"):
        for i, c in enumerate(p[k]):
            yield f"process.{k}[{i}]", c
    if p.get("split_suggestion"):
        yield "process.split_suggestion", p["split_suggestion"]
    if (p.get("overview") or {}).get("text"):
        yield "process.overview", p["overview"]
    for i, t in enumerate(p.get("terms") or []):
        if t["definition"]["text"]:
            yield f"process.terms[{i}]", t["definition"]
    u = d.get("understanding")
    if u:
        for k in UNDERSTANDING_FIELDS:
            if u[k]["text"]:
                yield f"understanding.{k}", u[k]
        for k in UNDERSTANDING_LISTS:
            for i, c in enumerate(u[k]):
                yield f"understanding.{k}[{i}]", c
    cov = d.get("coverage")
    if cov:
        for it in cov["omissions"]:
            yield f"coverage.{it['id']}", it["content"]
    for r in d["roles"]:
        for i, c in enumerate(r["responsibilities"]):
            yield f"roles.{r['id']}.responsibilities[{i}]", c
    for s in d["stages"]:
        yield f"stages.{s['id']}.name", s["name"]
        yield f"stages.{s['id']}.goal", s["goal"]
        for k in ("inputs", "outputs", "exit_criteria", "deliverables"):
            for i, c in enumerate(s.get(k) or []):
                yield f"stages.{s['id']}.{k}[{i}]", c
    for a in d["activities"]:
        yield f"activities.{a['id']}.name", a["name"]
        if a["description"]["text"]:
            yield f"activities.{a['id']}.description", a["description"]
        for k in ("inputs", "outputs", "deliverables"):
            for i, c in enumerate(a[k]):
                yield f"activities.{a['id']}.{k}[{i}]", c
    for g in d["groups"]:
        yield f"groups.{g['id']}.name", g["name"]
    for r in d["relations"]:
        yield f"relations.{r['id']}", r
    for i, c in enumerate(d["rules"]):
        yield f"rules[{i}]", c
    for i, v in enumerate(d["variants"]):
        yield f"variants[{i}]", v["requirement"]
    for i, c in enumerate(d["conflicts"]):
        for j, alt in enumerate(c["alternatives"]):
            yield f"conflicts[{i}].alternatives[{j}]", alt
    for i, c in enumerate(d["cases"]):
        if c["expected"]["text"]:
            yield f"cases[{i}].expected", c["expected"]
    for q in d["questions"]:
        yield f"questions.{q['id']}", q


def node_name(d: dict, nid: str) -> str:
    for a in d["activities"]:
        if a["id"] == nid:
            return a["name"]["text"]
    for g in d["groups"]:
        if g["id"] == nid:
            return g["name"]["text"]
    return nid
