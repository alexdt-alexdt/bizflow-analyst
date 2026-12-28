"""由流程定义生成 Markdown 文档。"""

from __future__ import annotations

from collections import OrderedDict

from .model import (KINDS, RELATION_TYPES, STATUSES, SUGGESTION_KINDS, UNDERSTANDING_FIELDS, UNDERSTANDING_LISTS,
                    children_of, iter_claims, node_name, parent_map)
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


def _t(c: dict) -> str:
    if not c or not c.get("text"):
        return "—"
    t = c["text"] + (f"（{c['condition']}）" if c.get("condition") else "")
    mark = {"inference": "〔推断〕", "missing": "〔待补充〕", "conflict": "〔有冲突〕"}.get(c["status"], "")
    return t + mark


def _ts(items: list[dict], sep: str = "；") -> str:
    return sep.join(_t(i) for i in items) or "—"


def _row(*cells: str) -> str:
    return "| " + " | ".join(_cell(str(x)) for x in cells) + " |"


def process_md(d: dict, rep: Report | None = None, *, parent: str = "") -> str:
    f = _Fmt(d)
    p = d["process"]
    m = d["meta"]
    roles = {r["id"]: r["name"] for r in d["roles"]}
    kids, parents = children_of(d), parent_map(d)
    by_id = {a["id"]: a for a in d["activities"]}
    subs = {sp["id"]: sp for sp in d.get("subprocesses") or []}
    templates = d.get("templates") or []
    tpl_of: dict[str, list[str]] = {}
    for t in templates:
        link = f"[{t['name']}]({t['file']})" if t.get("file") else t["name"]
        for a in t["activities"]:
            tpl_of.setdefault(a, []).append(link)
    u = d.get("understanding")
    L: list[str] = []
    w = L.append

    w(f"# {p['name']['text']}流程文件" if not p["name"]["text"].endswith("流程") else f"# {p['name']['text']}文件")
    w("")
    w(f"版本：第 {m.get('version', 1)} 版｜{m.get('created_at', '')}")
    if parent:
        w("")
        w(f"所属主流程：{parent}")
    w("")

    w("## 1. 概述")
    w("")
    ov = p.get("overview") or {}
    w(_t(ov) if ov.get("text") else (u or {}).get("summary") or _t(p["scope"]))
    w("")
    w("## 2. 目的")
    w("")
    w(_t(p["purpose"]))
    w("")
    w("## 3. 术语")
    w("")
    terms = p.get("terms") or []
    if terms:
        w("| 名称 | 定义 |")
        w("|---|---|")
        L.extend(_row(t["name"], _t(t["definition"])) for t in terms)
    elif u and u["terms"]:
        L.extend(f"- {_t(c)}" for c in u["terms"])
    else:
        w("无")
    w("")
    w("## 4. 流程范围")
    w("")
    w("| 项目 | 说明 |")
    w("|---|---|")
    w(_row("适用范围", _t(p["scope"])))
    w(_row("流程起点", _t(p["start"])))
    w(_row("流程终点", _t(p["end"])))
    w(_row("输入", _ts(p["inputs"], "<br>")))
    w(_row("输出", _ts(p["outputs"], "<br>")))
    w(_row("阶段", " → ".join(s["name"]["text"] for s in d["stages"])))
    w("")

    w("## 5. 角色与职责")
    w("")
    w("| 角色名称 | 职责 |")
    w("|---|---|")
    L.extend(_row(r["name"], _ts(r["responsibilities"], "<br>")) for r in d["roles"])
    w("")

    w("## 6. 流程图")
    w("")
    w(f"![{p['name']['text']}流程图](flowchart.png)")
    w("")
    w("可编辑版本：[flowchart.drawio](flowchart.drawio)")
    w("")

    w("## 7. 流程说明")
    w("")

    def table(acts):
        w("| 活动编码 | 活动名称 | 活动内容 | 角色 | 输入 | 输出 | 模板/检查清单 |")
        w("|---|---|---|---|---|---|---|")
        index = {a["id"]: a for a in acts}
        ordered = []
        for a in acts:
            if parents.get(a["id"]) in index:
                continue
            ordered.append(a)
            ordered += [index[c] for c in kids.get(a["id"], []) if c in index]
        for a in ordered:
            name = _t(a["name"])
            if a["id"] in parents:
                name = f"└ {name}（{parents[a['id']]} 的子活动）"
            elif a["kind"] in ("decision", "external"):
                name += f"（{KINDS[a['kind']]}）"
            if a.get("subprocess") in subs:
                sid = a["subprocess"]
                name += f"（[子流程 {sid}](subprocesses/{sid}/process-doc.md)）"
            outs = a["outputs"] + [x for x in a["deliverables"] if x["text"] not in {o["text"] for o in a["outputs"]}]
            w(_row(a["id"], name, _t(a["description"]), roles.get(a["role"], "—"), _ts(a["inputs"], "<br>"),
                   _ts(outs, "<br>"), "<br>".join(tpl_of.get(a["id"], [])) or "—"))
        w("")

    for i, s in enumerate(d["stages"], 1):
        acts = [a for a in d["activities"] if a["stage"] == s["id"]]
        w(f"### 7.{i} {s['name']['text']}")
        w("")
        w(f"- 阶段目标：{_t(s['goal'])}")
        w(f"- 输入：{_ts(s['inputs'])}")
        w(f"- 输出：{_ts(s['outputs'])}")
        docs = s.get("deliverables") or [x for a in acts for x in a["deliverables"]]
        w(f"- 输出交付件：{_ts(docs)}")
        w(f"- 合格标准：{_ts(s['exit_criteria'])}")
        w("")
        if acts:
            table(acts)
        ids = {a["id"] for a in acts} | {g["id"] for g in d["groups"] if set(g["members"]) & {a["id"] for a in acts}}
        branches = [r for r in d["relations"] if r["from"] in ids and (r["condition"] or r["type"] != "sequence")]
        for g in d["groups"]:
            if g["id"] in ids:
                w(f"- {g['name']['text']}：{'、'.join(g['members'])} {'并行开展' if g['mode'] == 'parallel' else '依次开展'}")
        for r in branches:
            cond = f"当“{r['condition']}”时，" if r["condition"] else ""
            verb = {"rework": "返回", "escalate": "提交", "monitor": "跟踪", "call": "调用"}.get(r["type"], "进入")
            w(f"- {r['from']} {node_name(d, r['from'])}：{cond}{verb} {r['to']} {node_name(d, r['to'])}")
        if branches or ids & {g["id"] for g in d["groups"]}:
            w("")
    stage_ids = {s["id"] for s in d["stages"]}
    others = [a for a in d["activities"] if a["stage"] not in stage_ids]
    if others:
        w("### 起止节点与其他节点")
        w("")
        table(others)

    if d["rules"] or d["variants"]:
        w("### 业务规则")
        w("")
        L.extend(f"- {_t(r)}" for r in d["rules"])
        for v in d["variants"]:
            where = f"（涉及 {'、'.join(v['activities'])}）" if v["activities"] else ""
            w(f"- {v['condition']}{where}：{_t(v['requirement'])}")
        w("")

    w("## 8. 相关文件")
    w("")
    if templates:
        w("| 编号 | 文件名称 | 类型 | 使用活动 | 填写人 | 接收人 |")
        w("|---|---|---|---|---|---|")
        for t in templates:
            name = f"[{t['name']}]({t['file']})" if t.get("file") else t["name"]
            w(_row(t["id"], name, t["kind"], "、".join(t["activities"]) or "—", t["owner"] or "—", t["receiver"] or "—"))
        w("")
        notes = [f"- {t['name']}" + (f"（基于 {t['based_on']}）" if t["based_on"] else "") + "：" + "；".join(t["changes"])
                 for t in templates if t["based_on"] or t["changes"]]
        if notes:
            L.extend(notes + [""])
    for sid, sp in subs.items():
        w(f"- 子流程 {sid}：[{sp['definition']['process']['name']['text']}](subprocesses/{sid}/process-doc.md)"
          f"（对应活动 {sp['owner']}）")
    if subs:
        w("")
    if not templates and not subs:
        w("暂无")
        w("")

    # 附录：分析记录
    w("---")
    w("")
    w("## 附录 A 资料来源")
    w("")
    L.extend(f"- {f.alias[s['file']]}：{s['file']}" for s in d["sources"])
    w("")
    w("正文中标有〔推断〕〔待补充〕〔有冲突〕的内容需要业务方留意。各条结论的性质和出处见附录 D。")
    w("")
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
    if p.get("split_suggestion"):
        w(f"拆分建议：{f.c(p['split_suggestion'])}")
        w("")

    w("## 附录 B 活动关系")
    w("")
    w("| 编号 | 从 | 到 | 关系 | 条件 | 交接 | 依据 |")
    w("|---|---|---|---|---|---|---|")
    for r in d["relations"]:
        a, b = by_id.get(r["from"]), by_id.get(r["to"])
        hand = "是" if a and b and a["role"] and b["role"] and a["role"] != b["role"] else ""
        basis = f.tag(r) + (f" {r['note']}" if r.get("note") else "")
        w(_row(r["id"], f"{r['from']} {node_name(d, r['from'])}", f"{r['to']} {node_name(d, r['to'])}",
               RELATION_TYPES[r["type"]], r["condition"], hand, basis))
    w("")

    w("## 附录 C 讨论与确认记录")
    w("")
    if d["confirmations"]:
        w("| 编号 | 问题 | 答复 | 确认人 | 时间 | 版本 |")
        w("|---|---|---|---|---|---|")
        for c in d["confirmations"]:
            q = f"{c['question_id']}：{c['question']}" if c.get("question_id") else "补充说明"
            w(_row(c["id"], q, c["answer"], c.get("author", ""), c.get("at", ""), c.get("version", "")))
        w("")
    sugg = d.get("suggestions") or []
    if sugg:
        w("### AI 提出的事项")
        w("")
        state = {"open": "未处理", "accepted": "已认可", "rejected": "未采纳"}
        for s in sugg:
            resp = f"。回应：{s['response']}" if s["response"] else ""
            w(f"- {s['id']} [{SUGGESTION_KINDS[s['kind']]}｜{state[s['state']]}] {s['text']}{resp}")
        w("")
    if d["conflicts"]:
        w("### 资料冲突")
        w("")
        for c in d["conflicts"]:
            st = f"已由 {c['resolved_by']} 确认" if c["resolved_by"] else f"当前采用：{c['adopted'] or '—'}"
            w(f"- **{c['topic']}**（{st}）")
            L.extend(f"  - {f.c(alt)}" for alt in c["alternatives"])
        w("")
    w("### 待确认问题")
    w("")
    if d["questions"]:
        w("| 编号 | 主题 | 问题 | 性质与出处 | 当前处理 |")
        w("|---|---|---|---|---|")
        L.extend(_row(q["id"], q["topic"], q["question"], f.tag(q), q["current"]) for q in d["questions"])
    else:
        w("当前没有待确认问题。")
    w("")
    w("### 案例回放")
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
    cov = d.get("coverage")
    if cov:
        w("### 资料覆盖检查")
        w("")
        for it in cov["omissions"]:
            w(f"- {it['id']}（{'已补充' if it['resolved'] else '可能遗漏'}）{f.c(it['content'])}")
        w("")

    w("## 附录 D 结论出处")
    w("")
    w("| 位置 | 结论 | 性质与出处 |")
    w("|---|---|---|")
    for where, c in iter_claims(d):
        if where.startswith(("relations.", "questions.", "understanding.")) or not c.get("text"):
            continue
        w(_row(where, c["text"], f.tag(c)))
    w("")
    if m.get("warnings"):
        w("## 附录 E 资料读取提醒")
        w("")
        L.extend(f"- {x}" for x in m["warnings"])
        w("")
    return "\n".join(L)


def acceptance_md(d: dict, items: list[dict]) -> str:
    L = [f"# {d['process']['name']['text']}：交付验收", "", f"版本：第 {d['meta'].get('version', 1)} 版", ""]
    for i, it in enumerate(items, 1):
        L += [f"## {i}. {it['name']}：{'需关注' if it['problems'] else '自动检查通过'}", ""]
        L += [f"- {x}" for x in it["problems"]] or ["- 未发现问题"]
        if it["human"]:
            L.append(f"- 人工确认项：{it['human']}")
        L.append("")
    return "\n".join(L)
