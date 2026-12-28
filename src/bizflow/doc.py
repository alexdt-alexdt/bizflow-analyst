"""由流程定义生成 Markdown 文档。"""

from __future__ import annotations

from collections import OrderedDict

from .model import (KINDS, RELATION_TYPES, STATUSES, UNDERSTANDING_FIELDS, UNDERSTANDING_LISTS, children_of,
                    node_name, parent_map)
from .validate import CRITERIA, Report


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


class _Fmt:
    def __init__(self, d: dict):
        self.alias = {s["file"]: f"D{i}" for i, s in enumerate(d["sources"], 1)}

    def src(self, sources: list[dict]) -> str:
        g: OrderedDict[str, list[str]] = OrderedDict()
        conf = []
        for s in sources:
            if "confirmation" in s:
                conf.append(s["confirmation"])
            else:
                g.setdefault(self.alias.get(s["file"], s["file"]), []).append(s["location"])
        return "；".join(conf + [f"{k} {'、'.join(l for l in v if l)}".strip() for k, v in g.items()]) or "无出处"

    def tag(self, c: dict) -> str:
        return f"〔{STATUSES[c['status']]}｜{self.src(c['sources'])}〕"

    def c(self, c: dict, note: bool = True) -> str:
        if not c.get("text"):
            return "—"
        t = c["text"] + (f"（{c['condition']}）" if c.get("condition") else "") + " " + self.tag(c)
        if note and c.get("note"):
            t += f"。说明：{c['note']}"
        return t

    def cs(self, items: list[dict], sep: str = "；") -> str:
        return sep.join(self.c(i) for i in items) or "—"


def questions_md(d: dict) -> str:
    f = _Fmt(d)
    L = [f"# {d['process']['name']['text']}：待确认问题清单", "",
         f"版本：第 {d['meta'].get('version', 1)} 版", ""]
    if not d["questions"]:
        L.append("当前没有待确认问题。")
    for q in d["questions"]:
        L += [f"## {q['id']} {q['topic']}", "", q["question"], "",
              f"- 性质与出处：{f.tag(q)}", f"- 当前处理：{q['current'] or '—'}", ""]
    if d["questions"]:
        L += ["答复方式：运行 `bizflow revise <输出目录>`，按问题编号逐条答复，例如 `Q01: ……`；"
              "也可以运行 `bizflow chat <资料目录> -o <输出目录>` 在会话中讨论。"]
    return "\n".join(L) + "\n"


def report_md(d: dict, rep: Report) -> str:
    L = [f"# {d['process']['name']['text']}：检验报告", "",
         f"错误 {len(rep.errors)} 项，提醒 {len(rep.warnings)} 项。", ""]
    for key, label in CRITERIA.items():
        items = [i for i in rep.issues if i.criterion == key]
        L.append(f"## {label}：{'通过' if not items else '需关注' if all(i.level == 'warning' for i in items) else '未通过'}")
        L.append("")
        if key == "correctness":
            for r in rep.replays:
                origin = "资料案例" if r["origin"] == "source" else "推演路径"
                L.append(f"- 回放“{r['name']}”（{origin}）：{'通过' if r['passed'] else '失败'}")
        for i in items:
            L.append(f"- [{'错误' if i.level == 'error' else '提醒'}] {i.message}")
        if not items and not (key == "correctness" and rep.replays):
            L.append("- 未发现问题")
        L.append("")
    return "\n".join(L)


def process_md(d: dict, rep: Report | None = None) -> str:
    f = _Fmt(d)
    p = d["process"]
    roles = {r["id"]: r["name"] for r in d["roles"]}
    L: list[str] = []
    w = L.append
    w(f"# {p['name']['text']} 流程说明")
    w("")
    m = d["meta"]
    w(f"第 {m.get('version', 1)} 版｜{m.get('created_at', '')}｜{m.get('change', '')}")
    w("")
    w("本文档与流程图 `flowchart.drawio`、`flowchart.png` 均由 `process-definition.json` 生成。")
    w("")
    w("## 资料与标注")
    w("")
    for s in d["sources"]:
        w(f"- {f.alias[s['file']]}：{s['file']}")
    w("")
    w("每条结论后标注〔性质｜出处〕。性质分为：" + "、".join(STATUSES.values()) + "。")
    w("")
    if d["confirmations"]:
        w("## 人工确认记录")
        w("")
        w("| 编号 | 问题 | 答复 | 确认人 | 时间 | 版本 |")
        w("|---|---|---|---|---|---|")
        for c in d["confirmations"]:
            q = f"{c['question_id']}：{c['question']}" if c.get("question_id") else "补充说明"
            w(f"| {c['id']} | {_cell(q)} | {_cell(c['answer'])} | {c.get('author', '')} | {c.get('at', '')} | {c.get('version', '')} |")
        w("")

    w("## 1. 流程概述")
    w("")
    for k, label in (("purpose", "目的"), ("scope", "范围"), ("start", "起点"), ("end", "终点")):
        w(f"- {label}：{f.c(p[k])}")
    w(f"- 输入：{f.cs(p['inputs'])}")
    w(f"- 输出：{f.cs(p['outputs'])}")
    if p.get("split_suggestion"):
        w(f"- 拆分建议：{f.c(p['split_suggestion'])}")
    w("")
    w("阶段：" + " → ".join(s["name"]["text"] for s in d["stages"]))
    w("")
    u = d.get("understanding")
    if u:
        w("### 业务理解")
        w("")
        if u["summary"]:
            w(u["summary"])
            w("")
        for k, label in UNDERSTANDING_FIELDS.items():
            if u[k]["text"]:
                w(f"- {label}：{f.c(u[k])}")
        for k, label in UNDERSTANDING_LISTS.items():
            if u[k]:
                w(f"- {label}：")
                L.extend(f"  - {f.c(c)}" for c in u[k])
        w("")

    w("## 2. 角色与职责")
    w("")
    w("| 角色 | 职责 |")
    w("|---|---|")
    for r in d["roles"]:
        w(f"| {_cell(r['name'])} | {_cell(f.cs(r['responsibilities'], '<br>'))} |")
    w("")

    w("## 3. 阶段与活动")
    w("")

    kids, parents = children_of(d), parent_map(d)

    def table(acts):
        w("| 编号 | 活动 | 类型 | 角色 | 内容 | 输入 | 输出 | 交付件 |")
        w("|---|---|---|---|---|---|---|---|")
        index = {a["id"]: a for a in acts}
        ordered = []
        for a in acts:
            if parents.get(a["id"]) in index:
                continue
            ordered.append(a)
            ordered += [index[c] for c in kids.get(a["id"], []) if c in index]
        for a in ordered:
            kind = KINDS[a["kind"]]
            if a["id"] in parents:
                kind = f"子活动（属于 {parents[a['id']]}）"
            elif a["id"] in kids:
                mode = "并行" if a.get("sub_mode") == "parallel" else "依次"
                kind = f"父活动（{len(kids[a['id']])} 个子活动，{mode}）"
            w("| " + " | ".join(_cell(x) for x in (
                a["id"], f.c(a["name"]), kind, roles.get(a["role"], "—"), f.c(a["description"]),
                f.cs(a["inputs"], "<br>"), f.cs(a["outputs"], "<br>"), f.cs(a["deliverables"], "<br>"))) + " |")
        w("")

    for s in d["stages"]:
        w(f"### {s['id']} {s['name']['text']}")
        w("")
        w(f"- 阶段划分：{f.c(s['name'])}")
        w(f"- 阶段目标：{f.c(s['goal'])}")
        w(f"- 输入：{f.cs(s['inputs'])}")
        w(f"- 输出：{f.cs(s['outputs'])}")
        w(f"- 通过标准：{f.cs(s['exit_criteria'])}")
        w("")
        acts = [a for a in d["activities"] if a["stage"] == s["id"]]
        if acts:
            table(acts)
    stage_ids = {s["id"] for s in d["stages"]}
    others = [a for a in d["activities"] if a["stage"] not in stage_ids]
    if others:
        w("### 起止节点与其他节点")
        w("")
        table(others)

    w("## 4. 活动关系")
    w("")
    for g in d["groups"]:
        mode = "并行" if g["mode"] == "parallel" else "依次"
        w(f"- 活动组 {g['id']}（{mode}）：{f.c(g['name'])}，成员：{'、'.join(g['members'])}")
    if d["groups"]:
        w("")
    by_id = {a["id"]: a for a in d["activities"]}
    w("| 编号 | 从 | 到 | 关系 | 条件 | 交接 | 依据 |")
    w("|---|---|---|---|---|---|---|")
    for r in d["relations"]:
        a, b = by_id.get(r["from"]), by_id.get(r["to"])
        hand = "是" if a and b and a["role"] and b["role"] and a["role"] != b["role"] else ""
        basis = f.tag(r) + (f" {r['note']}" if r.get("note") else "")
        w("| " + " | ".join(_cell(x) for x in (
            r["id"], f"{r['from']} {node_name(d, r['from'])}", f"{r['to']} {node_name(d, r['to'])}",
            RELATION_TYPES[r["type"]], r["condition"], hand, basis)) + " |")
    w("")

    w("## 5. 交付件")
    w("")
    w("| 交付件 | 产出活动 | 负责角色 |")
    w("|---|---|---|")
    for a in d["activities"]:
        for o in a["deliverables"]:
            w(f"| {_cell(f.c(o, False))} | {_cell(a['id'] + ' ' + a['name']['text'])} | {_cell(roles.get(a['role'], '—'))} |")
    w("")

    w("## 6. 通用规则与特例")
    w("")
    w("### 通用规则")
    w("")
    L.extend([f"- {f.c(r)}" for r in d["rules"]] or ["- 无"])
    w("")
    w("### 特例要求")
    w("")
    if d["variants"]:
        for v in d["variants"]:
            where = f"（涉及 {'、'.join(v['activities'])}）" if v["activities"] else ""
            w(f"- {v['condition']}{where}：{f.c(v['requirement'])}")
    else:
        w("- 无")
    w("")

    w("## 7. 资料冲突")
    w("")
    if d["conflicts"]:
        for c in d["conflicts"]:
            state = f"已由 {c['resolved_by']} 确认" if c["resolved_by"] else f"当前采用：{c['adopted'] or '—'}"
            w(f"- **{c['topic']}**（{state}）")
            for alt in c["alternatives"]:
                w(f"  - {f.c(alt)}")
    else:
        w("- 未发现冲突")
    w("")

    w("## 8. 案例回放")
    w("")
    results = {r["name"]: r for r in rep.replays} if rep else {}
    for c in d["cases"]:
        r = results.get(c["name"])
        status = "" if not r else ("：通过" if r["passed"] else "：失败（" + "；".join(r["problems"]) + "）")
        origin = "资料案例" if c["origin"] == "source" else "推演路径"
        w(f"- **{c['name']}**（{origin}）{status}")
        w(f"  - 路径：{' → '.join(c['path'])}")
        if c["expected"]["text"]:
            w(f"  - 检查点：{f.c(c['expected'])}")
    if not d["cases"]:
        w("- 无")
    w("")

    w("## 9. 待确认问题")
    w("")
    if d["questions"]:
        w("| 编号 | 主题 | 问题 | 性质与出处 | 当前处理 |")
        w("|---|---|---|---|---|")
        for q in d["questions"]:
            w("| " + " | ".join(_cell(x) for x in (q["id"], q["topic"], q["question"], f.tag(q), q["current"])) + " |")
    else:
        w("当前没有待确认问题。")
    w("")
    cov = d.get("coverage")
    if cov:
        w("## 10. 资料覆盖检查")
        w("")
        w(f"对照原文检查了 {cov['checked']} 项业务事项。")
        w("")
        for it in cov["omissions"]:
            state = "已补充" if it["resolved"] else "可能遗漏"
            hint = f"。建议：{it['suggestion']}" if it["suggestion"] else ""
            w(f"- {it['id']}（{state}）{f.c(it['content'])}{hint}")
        if not cov["omissions"]:
            w("- 未发现遗漏的业务事项")
        if cov["uncited"]:
            w(f"- 未被任何结论引用的资料位置：{f.src(cov['uncited'])}")
        w("")
    if m.get("warnings"):
        w("## 资料读取提醒")
        w("")
        L.extend(f"- {x}" for x in m["warnings"])
        w("")
    return "\n".join(L)
