"""按七项检验标准检查流程定义。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .model import children_of, iter_claims, parent_map

CRITERIA = {
    "correctness": "正确性",
    "completeness": "完整性",
    "abstraction": "抽象性",
    "logic": "逻辑性",
    "credibility": "可信性",
    "consistency": "一致性",
    "verifiability": "可验证性",
}


@dataclass
class Issue:
    criterion: str
    level: str  # error | warning
    message: str


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    replays: list[dict] = field(default_factory=list)

    def add(self, criterion: str, level: str, message: str) -> None:
        self.issues.append(Issue(criterion, level, message))

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    @property
    def warnings(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "warning"]


def graph(d: dict):
    member_of = {m: g["id"] for g in d["groups"] for m in g["members"]}
    for c, p in parent_map(d).items():
        member_of[c] = member_of.get(p, p)
    succ: dict[str, set[str]] = defaultdict(set)
    for r in d["relations"]:
        succ[r["from"]].add(r["to"])
    return member_of, succ


def replay(d: dict, case: dict) -> dict:
    """检查案例路径中相邻两步之间是否存在流转关系。"""
    member_of, succ = graph(d)
    groups = {g["id"]: g for g in d["groups"]}
    known = {a["id"] for a in d["activities"]} | set(groups)
    kids = children_of(d)

    def aliases(n: str) -> set[str]:
        s = {n}
        if n in member_of:
            s.add(member_of[n])
        if n in groups:
            s.update(groups[n]["members"])
        for x in list(s):
            s.update(kids.get(x, []))
        return s

    problems = []
    path = case["path"]
    if len(path) < 2:
        problems.append("路径少于两步")
    for n in path:
        if n not in known:
            problems.append(f"未知节点 {n}")
    for a, b in zip(path, path[1:]):
        if a not in known or b not in known:
            continue
        if member_of.get(a, a) == member_of.get(b, b) and a != b:
            continue
        targets = aliases(b)
        if not any(succ[x] & targets for x in aliases(a)):
            problems.append(f"{a} 到 {b} 之间没有流转关系")
    return {"name": case["name"], "origin": case["origin"], "passed": not problems, "problems": problems}


def validate(d: dict, known_sources: dict[str, set[str]] | None = None) -> Report:
    rep = Report()
    acts = d["activities"]
    act_ids = [a["id"] for a in acts]
    grp_ids = [g["id"] for g in d["groups"]]
    node_ids = set(act_ids) | set(grp_ids)
    role_ids = {r["id"] for r in d["roles"]}
    stage_ids = {s["id"] for s in d["stages"]}

    # 完整性
    p = d["process"]
    for k, label in (("name", "流程名称"), ("purpose", "流程目标"), ("start", "流程起点"), ("end", "流程终点")):
        if not p[k]["text"]:
            rep.add("completeness", "error", f"缺少{label}")
    if not p["inputs"]:
        rep.add("completeness", "warning", "缺少流程输入")
    if not p["outputs"]:
        rep.add("completeness", "warning", "缺少流程输出")
    if not d["roles"]:
        rep.add("completeness", "error", "没有角色定义")
    if not d["stages"]:
        rep.add("completeness", "error", "没有阶段定义")
    if not acts:
        rep.add("completeness", "error", "没有活动定义")
    for r in d["roles"]:
        if not r["responsibilities"]:
            rep.add("completeness", "warning", f"角色 {r['name']} 缺少职责")
    for s in d["stages"]:
        sn = s["name"]["text"] or s["id"]
        if not s["goal"]["text"]:
            rep.add("completeness", "warning", f"阶段 {sn} 缺少阶段目标")
        if not s["exit_criteria"]:
            rep.add("completeness", "warning", f"阶段 {sn} 缺少通过标准")
        if not s["outputs"]:
            rep.add("completeness", "warning", f"阶段 {sn} 缺少输出")
        if not any(a["stage"] == s["id"] for a in acts):
            rep.add("completeness", "warning", f"阶段 {sn} 下没有活动")
    for a in acts:
        if a["kind"] in ("task", "decision"):
            if not a["role"]:
                rep.add("completeness", "warning", f"活动 {a['id']} 缺少负责角色")
            if not a["stage"]:
                rep.add("completeness", "warning", f"活动 {a['id']} 未归属阶段")
    if not any(a["deliverables"] for a in acts):
        rep.add("completeness", "warning", "没有记录任何交付件")

    cov = d.get("coverage")
    if cov:
        for it in cov["omissions"]:
            if not it.get("resolved"):
                rep.add("completeness", "warning", f"资料中的业务事项可能遗漏（{it['id']}）：{it['content']['text']}")

    # 逻辑性
    for ids, label in ((act_ids + grp_ids, "节点"), ([r["id"] for r in d["roles"]], "角色"),
                       ([s["id"] for s in d["stages"]], "阶段"), ([r["id"] for r in d["relations"]], "关系")):
        seen = set()
        for i in ids:
            if i in seen:
                rep.add("logic", "error", f"{label}编号重复：{i}")
            seen.add(i)
    for a in acts:
        if a["role"] and a["role"] not in role_ids:
            rep.add("logic", "error", f"活动 {a['id']} 引用了不存在的角色 {a['role']}")
        if a["stage"] and a["stage"] not in stage_ids:
            rep.add("logic", "error", f"活动 {a['id']} 引用了不存在的阶段 {a['stage']}")
    member_count: dict[str, int] = defaultdict(int)
    for g in d["groups"]:
        if not g["members"]:
            rep.add("logic", "error", f"活动组 {g['id']} 没有成员")
        for m in g["members"]:
            member_count[m] += 1
            if m not in act_ids:
                rep.add("logic", "error", f"活动组 {g['id']} 的成员 {m} 不存在")
    for m, n in member_count.items():
        if n > 1:
            rep.add("logic", "error", f"活动 {m} 同时属于多个活动组")
    for a in acts:
        pid = a.get("parent")
        if not pid:
            continue
        par = next((x for x in acts if x["id"] == pid), None)
        if par is None or par is a:
            rep.add("logic", "error", f"子活动 {a['id']} 引用了不存在的父活动 {pid}")
        elif par.get("parent"):
            rep.add("logic", "error", f"子活动 {a['id']} 嵌套过深，目前只支持一层子活动")
        elif a["id"] in member_count or pid in member_count:
            rep.add("logic", "error", f"父子活动 {pid}/{a['id']} 不能同时放进活动组")
    member_of, _ = graph(d)
    out_edges: dict[str, list[dict]] = defaultdict(list)
    in_edges: dict[str, list[dict]] = defaultdict(list)
    for r in d["relations"]:
        bad = [x for x in (r["from"], r["to"]) if x not in node_ids]
        if bad:
            rep.add("logic", "error", f"关系 {r['id']} 引用了不存在的节点 {', '.join(bad)}")
            continue
        if r["from"] == r["to"]:
            rep.add("logic", "error", f"关系 {r['id']} 指向自身")
            continue
        f, t = member_of.get(r["from"], r["from"]), member_of.get(r["to"], r["to"])
        if f != t:
            out_edges[f].append(r)
            in_edges[t].append(r)
        if r["type"] == "branch" and not r["condition"]:
            rep.add("logic", "warning", f"分支 {r['id']} 缺少条件")
    by_id = {a["id"]: a for a in acts}
    top = [a["id"] for a in acts if a["id"] not in member_of] + grp_ids
    for n in top:
        kind = by_id[n]["kind"] if n in by_id else "group"
        if kind == "external":
            if not in_edges[n] and not out_edges[n]:
                rep.add("logic", "warning", f"外部流程 {n} 没有与主流程连接")
            continue
        if out_edges[n] and all(r["type"] == "monitor" for r in out_edges[n]) and not in_edges[n]:
            continue
        if kind != "start" and not in_edges[n]:
            rep.add("logic", "error", f"节点 {n} 没有入口")
        if kind != "end" and not [r for r in out_edges[n] if r["type"] != "monitor"]:
            rep.add("logic", "warning", f"节点 {n} 没有出口")
        if kind == "decision":
            branches = [r for r in out_edges[n] if r["type"] != "monitor"]
            if len(branches) < 2:
                rep.add("logic", "warning", f"判断 {n} 少于两个出口")
            elif any(not r["condition"] for r in branches):
                rep.add("logic", "warning", f"判断 {n} 的部分出口缺少条件")
    starts = [a["id"] for a in acts if a["kind"] == "start"]
    if starts:
        seen, stack = set(), list(starts)
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            stack.extend(member_of.get(r["to"], r["to"]) for r in out_edges[n])
        for n in top:
            kind = by_id[n]["kind"] if n in by_id else "group"
            if out_edges[n] and all(r["type"] == "monitor" for r in out_edges[n]):
                continue
            if n not in seen and kind != "external":
                rep.add("logic", "warning", f"节点 {n} 无法从起点到达")
    # 未标记为回退的环
    fwd = defaultdict(list)
    for r in d["relations"]:
        if r["type"] not in ("rework", "monitor") and r["from"] in node_ids and r["to"] in node_ids:
            f, t = member_of.get(r["from"], r["from"]), member_of.get(r["to"], r["to"])
            if f != t:
                fwd[f].append(t)
    state: dict[str, int] = {}

    def dfs(n: str) -> None:
        state[n] = 1
        for m in fwd[n]:
            if state.get(m) == 1:
                rep.add("logic", "warning", f"{n} 到 {m} 形成回路，建议标记为回退")
            elif not state.get(m):
                dfs(m)
        state[n] = 2

    for n in top:
        if not state.get(n):
            dfs(n)

    # 可信性
    conf_ids = {c["id"] for c in d["confirmations"]}
    if known_sources is None:
        known_sources = {s["file"]: set(s.get("locations") or []) for s in d["sources"]}
    for where, c in iter_claims(d):
        if "text" in c and not c["text"]:
            continue
        if not c["sources"]:
            level = "warning" if c["status"] == "missing" else "error"
            rep.add("credibility", level, f"{where} 缺少出处")
            continue
        for s in c["sources"]:
            if "confirmation" in s:
                if s["confirmation"] not in conf_ids:
                    rep.add("credibility", "error", f"{where} 引用了不存在的人工确认 {s['confirmation']}")
                continue
            f = s["file"]
            if f not in known_sources:
                rep.add("credibility", "error", f"{where} 引用了不存在的文件 {f}")
            elif known_sources[f] and s["location"] not in known_sources[f]:
                rep.add("credibility", "warning", f"{where} 的出处位置无法对应：{f} {s['location'] or '（未注明位置）'}")
        if c["status"] == "confirmed" and not any("confirmation" in s for s in c["sources"]):
            rep.add("credibility", "error", f"{where} 标为人工确认，但没有引用确认记录")
    for c in d["conflicts"]:
        if len(c["alternatives"]) < 2:
            rep.add("credibility", "warning", f"冲突“{c['topic']}”少于两种说法")

    # 抽象性
    for v in d["variants"]:
        if not v["condition"]:
            rep.add("abstraction", "warning", "有一条特例要求没有写明适用条件")
        for x in v["activities"]:
            if x not in node_ids:
                rep.add("abstraction", "error", f"特例“{v['condition']}”引用了不存在的活动 {x}")
    if not d["rules"] and not d["variants"]:
        rep.add("abstraction", "warning", "未区分通用规则与特例要求")

    # 正确性：案例回放
    if not d["cases"]:
        rep.add("correctness", "warning", "没有可用于回放的案例")
    for case in d["cases"]:
        res = replay(d, case)
        rep.replays.append(res)
        if not res["passed"]:
            rep.add("correctness", "error", f"案例“{case['name']}”回放失败：" + "；".join(res["problems"]))
    if d["cases"] and not any(c["origin"] == "source" for c in d["cases"]):
        rep.add("correctness", "warning", "回放案例均为推演路径，尚无来自资料的真实案例")

    # 可验证性
    open_items = [c for _, c in iter_claims(d) if c["status"] in ("missing", "conflict")]
    if open_items and not d["questions"]:
        rep.add("verifiability", "warning", "存在缺失或冲突，但没有待确认问题")
    for q in d["questions"]:
        if not q["current"]:
            rep.add("verifiability", "warning", f"问题 {q['id']} 没有说明当前处理方式")
    return rep


def acceptance(d: dict, rep: Report) -> list[dict]:
    """按最终交付的六条验收标准汇总检查结果。"""
    def issues(*keys):
        return [i.message for i in rep.issues if i.criterion in keys]

    items = []

    def add(name, problems, human=""):
        items.append({"name": name, "problems": problems, "human": human})

    real = [r for r in rep.replays if r["origin"] == "source"]
    probs = [f"案例“{r['name']}”回放失败" for r in rep.replays if not r["passed"]]
    if not real:
        probs.append("还没有用真实业务案例回放")
    add("符合业务实际", probs, "业务方确认流程准确反映业务运转方式")

    probs = issues("completeness")
    for s in d["stages"]:
        if not s.get("deliverables") and not any(a["deliverables"] for a in d["activities"] if a["stage"] == s["id"]):
            probs.append(f"阶段 {s['name']['text']} 缺少输出交付件")
    probs += [f"待确认问题 {q['id']}：{q['question']}" for q in d["questions"]]
    add("要素完整", probs)

    probs = issues("logic")
    acts = {a["id"]: a for a in d["activities"]}
    for sp in d.get("subprocesses") or []:
        sub = validate(sp["definition"])
        probs += [f"子流程 {sp['id']}：{i.message}" for i in sub.errors]
        if sp["owner"] not in acts:
            probs.append(f"子流程 {sp['id']} 没有对应的主流程活动")
    add("逻辑通顺", probs)

    probs = issues("consistency")
    known = set(acts) | {f"{sp['id']}:{a['id']}" for sp in d.get("subprocesses") or []
                         for a in sp["definition"]["activities"]}
    for t in d.get("templates") or []:
        bad = [a for a in t["activities"] if a not in known]
        if bad:
            probs.append(f"模板 {t['name']} 引用了不存在的活动 {'、'.join(bad)}")
    add("内容一致", probs)

    tpls = d.get("templates") or []
    probs = [] if tpls else ["尚未整理配套模板"]
    for t in tpls:
        if not any(s["fields"] or s["columns"] for s in t["sections"]):
            probs.append(f"模板 {t['name']} 没有可填写的内容")
        if not t["activities"]:
            probs.append(f"模板 {t['name']} 没有关联活动")
    add("模板可用", probs, "业务方确认模板符合文档习惯并可直接使用")

    m = d["meta"]
    probs = [] if m.get("finalized") else ["流程尚未定稿"]
    if not m.get("templates_confirmed"):
        probs.append("模板尚未确认")
    add("可交付开发", probs, "业务方确认资料包，电子流开发人员可据此开展开发")
    return items
