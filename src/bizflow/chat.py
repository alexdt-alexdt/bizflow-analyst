"""终端会话：与用户讨论业务本质，确认流程定义、流程图和文档，优化定稿后整理模板。"""

from __future__ import annotations

import copy
import json
import os
import re
import zipfile
from pathlib import Path
from typing import Callable

from . import prompts
from .analyze import Log, now
from .ingest import load_corpus
from .llm import LLMClient, LLMError
from .model import (MAX_QUESTIONS, RELATION_TYPES, SUGGESTION_KINDS, UNDERSTANDING_FIELDS, UNDERSTANDING_LISTS, normalize,
                    parent_map)
from .output import ACCEPTANCE, FILES, SUBS, list_versions, load_definition, write_outputs
from .pipeline import Pipeline, _ask, compact, outline
from .templates import FOLDER
from .validate import acceptance, replay, validate

SESSION = "session.json"
PACKAGE = "delivery-package.zip"
STEPS = {
    "understanding": "理解业务本质",
    "definition": "确认流程和阶段定义",
    "review": "确认流程图和流程文档",
    "optimize": "优化/更新",
    "templates": "确认配套模板",
    "delivered": "已交付",
}
LEGACY = {"skeleton": "understanding", "activities": "definition", "coverage": "definition", "done": "optimize"}

CONTINUE = {"确认", "继续", "好", "好的", "可以", "行", "对", "是", "是的", "没问题", "同意", "下一步", "确定",
            "确认继续", "ok", "okay", "y", "yes", "next", "continue", "写入", "确认写入"}
CANCEL = {"取消", "放弃", "不要", "算了", "撤销", "cancel", "n", "no"}
EXIT = {"退出", "结束", "离开", "保存退出", "exit", "quit", "q"}
SHOW = {"查看", "显示", "重看", "show"}
HELP = {"帮助", "help", "?", "？"}
SUGGEST = {"建议", "提建议", "改进建议", "给我建议", "suggest"}
FINALIZE = {"定稿", "流程定稿", "确认定稿", "finalize"}

HELP_TEXT = """可以直接用自然语言回复，例如：
  确认 / 继续                认可当前内容，进入下一步；有拟改内容时写入修改
  采纳 A01 / 不采纳 A02      回应 AI 提出的事项
  把 S1 和 S2 合并           修改流程、阶段、角色或活动
  把 010 拆细                把某个活动拆成子活动
  把 040 拆成子流程          把某个活动展开为独立子流程
  建议                       请 AI 对照资料提出改进建议
  案例 名称: START,010,END   记录一个真实业务案例用于回放
  定稿                       结束优化，开始整理配套模板
  为什么……？                 询问依据
  取消                       放弃拟改内容
  查看                       重新显示当前内容
  退出                       保存进度并离开，之后用同样的命令继续
行尾加 \\ 可以输入多行；输入 /file 路径 可以读取文件内容作为回复。"""

PROMPTS = {
    "understanding": "请回应上面的理解和事项。理解一致后输入“确认”，开始生成流程和阶段定义。",
    "definition": "输入“确认”生成流程图和流程文档，或直接说明要修改的内容。",
    "review": "请查看流程图和流程文档。输入“确认”进入优化/更新，或直接提出修改。",
    "optimize": "可以继续提出修改，输入“建议”请 AI 提改进建议，完成后输入“定稿”。",
    "templates": "请查看模板。输入“确认”生成交付资料包，或直接说明要修改的模板。",
    "delivered": "资料包已生成。继续修改会回到优化/更新，输入“退出”结束。",
}


def _key(text: str) -> str:
    return text.strip().strip("。.!！~～ ").lower()


def describe_understanding(u: dict) -> str:
    lines = [u["summary"]] if u["summary"] else []
    for k, label in UNDERSTANDING_FIELDS.items():
        if u[k]["text"]:
            lines.append(f"{label}：{u[k]['text']}")
    for k, label in UNDERSTANDING_LISTS.items():
        if u[k]:
            lines.append(f"{label}：")
            lines += [f"  - {c['text']}" for c in u[k]]
    return "\n".join(lines)


def describe_suggestions(items: list[dict]) -> str:
    state = {"open": "", "accepted": "（已认可）", "rejected": "（未采纳）"}
    lines = []
    for s in items:
        lines.append(f"  {s['id']} [{SUGGESTION_KINDS[s['kind']]}] {s['text']}{state[s['state']]}")
        if s["reason"] and s["state"] == "open":
            lines.append(f"      依据：{s['reason']}")
    return "\n".join(lines)


def _respond_hint(items: list[dict]) -> str:
    s = next((x for x in items if x["kind"] == "improve"), items[0])
    return f"输入“采纳 {s['id']}”或“不采纳 {s['id']}”回应；需要补充做法时，直接写在编号后面。"


def _join(items: list[dict]) -> str:
    return "；".join(c["text"] for c in items) or "—"


def _flow(d: dict) -> str:
    """按阶段展示目标、交付件、合格标准、活动和关系。"""
    text = outline(d)
    for st in d["stages"]:
        head = f"【{st['id']} {st['name']['text']}】{st['goal']['text']}"
        docs = st.get("deliverables") or [x for a in d["activities"] if a["stage"] == st["id"] for x in a["deliverables"]]
        extra = f"\n  交付件：{_join(docs)}\n  合格标准：{_join(st['exit_criteria'])}"
        text = text.replace(head, head + extra, 1)
    for k, label in RELATION_TYPES.items():
        text = text.replace(f" [{k}]", f" [{label}]")
    return text


def describe_definition(d: dict) -> str:
    p = d["process"]
    lines = [f"流程：{p['name']['text']}", f"目标：{p['purpose']['text']}",
             f"起点：{p['start']['text']}　终点：{p['end']['text']}",
             f"输入：{_join(p['inputs'])}　输出：{_join(p['outputs'])}", "", "角色与职责："]
    lines += [f"  {r['name']}：{_join(r['responsibilities'])}" for r in d["roles"]]
    lines += ["", _flow(d)]
    for sp in d.get("subprocesses") or []:
        lines += ["", f"子流程 {sp['id']}（{sp['owner']}）：", _flow(sp["definition"])]
    if d["questions"]:
        lines += ["", "待确认问题："] + [f"  {q['id']} {q['question']}" for q in d["questions"]]
    return "\n".join(lines)


def describe_templates(items: list[dict]) -> str:
    lines = []
    for t in items:
        origin = f"基于 {t['based_on']} 优化" if t["based_on"] else "新建"
        lines.append(f"{t['id']} {t['name']}（{t['kind']}，{t['format']}，{origin}）")
        lines.append(f"  用途：{t['purpose'] or '—'}；使用活动：{'、'.join(t['activities']) or '—'}；"
                     f"填写：{t['owner'] or '—'}；接收：{t['receiver'] or '—'}")
        for sec in t["sections"]:
            names = [f["name"] for f in sec["fields"]] + sec["columns"]
            lines.append(f"  {sec['title'] or '内容'}：{'、'.join(names)}")
        lines += [f"  改动：{c}" for c in t["changes"]]
        if t.get("file"):
            lines.append(f"  文件：{t['file']}")
    return "\n".join(lines) or "没有模板。"


def diff_definitions(a: dict, b: dict) -> list[str]:
    out = []
    sa = {s["id"]: s for s in a["stages"]}
    sb = {s["id"]: s for s in b["stages"]}
    for k in sb.keys() - sa.keys():
        out.append(f"新增阶段 {k} {sb[k]['name']['text']}")
    for k in sa.keys() - sb.keys():
        out.append(f"删除阶段 {k} {sa[k]['name']['text']}")
    for k in sa.keys() & sb.keys():
        if compact(sa[k]) != compact(sb[k]):
            out.append(f"调整阶段 {k} {sb[k]['name']['text']}")
    if [k for k in sa if k in sb] != [k for k in sb if k in sa]:
        out.append("调整阶段顺序：" + " → ".join(s["name"]["text"] for s in b["stages"]))
    aa = {x["id"]: x for x in a["activities"]}
    ab = {x["id"]: x for x in b["activities"]}
    for k, x in ab.items():
        tag = f"（{x['parent']} 的子活动）" if x.get("parent") else ""
        if k not in aa:
            out.append(f"新增活动 {k} {x['name']['text']}{tag}")
        elif compact(aa[k]) != compact(x):
            out.append(f"修改活动 {k} {x['name']['text']}{tag}")
    for k, x in aa.items():
        if k not in ab:
            out.append(f"删除活动 {k} {x['name']['text']}")
    ra = {(r["from"], r["to"], r["type"], r["condition"]) for r in a["relations"]}
    rb = {(r["from"], r["to"], r["type"], r["condition"]) for r in b["relations"]}
    for f, t, ty, c in sorted(rb - ra):
        out.append(f"新增关系 {f} → {t} [{ty}]" + (f"（{c}）" if c else ""))
    for f, t, ty, c in sorted(ra - rb):
        out.append(f"删除关系 {f} → {t} [{ty}]" + (f"（{c}）" if c else ""))
    for k, label in (("process", "流程概述"), ("roles", "角色"), ("rules", "通用规则"), ("variants", "特例要求"),
                     ("questions", "待确认问题"), ("understanding", "业务理解")):
        if compact(a.get(k)) != compact(b.get(k)):
            out.append(f"更新{label}")
    old = {sp["id"]: outline(sp["definition"]) for sp in a.get("subprocesses") or []}
    for sp in b.get("subprocesses") or []:
        new = outline(sp["definition"])
        if old.get(sp["id"]) != new:
            out.append(f"子流程 {sp['id']}：\n{new}")
    ta = {t["name"]: compact(dict(t, file="")) for t in a.get("templates") or []}
    tb = {t["name"]: t for t in b.get("templates") or []}
    for n, t in tb.items():
        if ta.get(n) != compact(dict(t, file="")):
            out.append(("更新模板\n" if n in ta else "新增模板\n") + describe_templates([dict(t, file="")]))
    out += [f"删除模板 {n}" for n in ta if n not in tb]
    return out


WORK_KEYS = ("understanding", "suggestions", "definition", "confirmations")


class Session:
    def __init__(self, client: LLMClient, out: Path, state: dict, *, say: Callable[[str], None] = print,
                 log: Log = print, author: str = "用户"):
        self.client, self.out, self.state = client, out, state
        self.say, self.log, self.author = say, log, author
        self.p = Pipeline(client, state["draft"], log)

    @property
    def draft(self) -> dict:
        return self.state["draft"]

    @property
    def step(self) -> str:
        return self.state["step"]

    def save(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        self.state["updated_at"] = now()
        tmp = self.out / (SESSION + ".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.out / SESSION)

    def incomplete(self) -> bool:
        d = self.draft
        return ((self.step == "understanding" and not d["understanding"])
                or (self.step == "definition" and not d["definition"])
                or (self.step == "templates" and not self.state.get("templates_ready")))

    def ensure(self) -> None:
        d = self.draft
        if self.step == "understanding" and not d["understanding"]:
            d["understanding"], d["suggestions"] = self.p.understand()
            self.save()
        elif self.step == "definition" and not d["definition"]:
            d["definition"] = self.p.define()
            self.save()
        elif self.step == "templates" and not self.state.get("templates_ready"):
            d["definition"]["templates"], _ = self.p.templates(d["definition"])
            self.state["templates_ready"] = True
            self.write("整理配套模板")
            self.save()
        elif self.step == "optimize" and not self.state.get("suggested"):
            self.state["suggested"] = True
            try:
                self.suggest()
            except LLMError as exc:
                self.say(f"暂时没能生成改进建议：{exc}。稍后可以输入“建议”重试。")
            self.save()

    def suggest(self) -> list[dict]:
        d = self.draft["definition"]
        d["suggestions"] = self.p.suggest(d, describe_definition(d))
        self.draft["suggestions"] = d["suggestions"]
        return [s for s in d["suggestions"] if s["state"] == "open"]

    def show(self) -> None:
        d = self.draft
        self.say(f"\n===== {STEPS[self.step]} =====")
        if self.step == "understanding":
            self.say(describe_understanding(d["understanding"]))
            if d.get("suggestions"):
                self.say("\n想和你讨论的事项：\n" + describe_suggestions(d["suggestions"]))
        elif self.step == "definition":
            self.say(describe_definition(d["definition"]))
        elif self.step == "templates":
            self.say(describe_templates(d["definition"]["templates"]))
            self.say(f"\n模板目录：{(self.out / FOLDER).resolve()}")
        elif self.step == "delivered":
            self.say(f"交付资料包：{(self.out / PACKAGE).resolve()}")
        else:
            self.say(f"流程图：{(self.out / FILES['png']).resolve()}")
            self.say(f"流程文档：{(self.out / FILES['doc']).resolve()}")
            if self.step == "optimize":
                self.say("\n" + describe_definition(d["definition"]))
                open_items = [s for s in d["definition"].get("suggestions") or [] if s["state"] == "open"]
                if open_items:
                    self.say("\n值得讨论的改进点：\n" + describe_suggestions(open_items))
                    self.say(_respond_hint(open_items))
        if self.state.get("pending"):
            self._show_pending()
        else:
            self.say("\n" + PROMPTS[self.step])

    def goto(self, step: str) -> None:
        self.state["step"] = step
        self.save()
        self.ensure()
        self.show()

    def advance(self) -> None:
        if self.step == "understanding":
            self.goto("definition")
        elif self.step == "definition":
            self.write("首次分析" if not self.state.get("version") else "会话修订")
            self.goto("review")
        elif self.step == "review":
            self.goto("optimize")
        elif self.step == "optimize":
            self.say("流程确认无误后请输入“定稿”，开始整理配套模板。")
        elif self.step == "templates":
            self.deliver()
        else:
            self.say(PROMPTS["delivered"])

    def finalize(self) -> None:
        if self.step not in ("review", "optimize"):
            self.say("请先确认流程定义并生成流程图和文档，再定稿。")
            return
        d = self.draft["definition"]
        d["meta"] = dict(d["meta"], finalized=True, templates_confirmed=False)
        self.state["templates_ready"] = False
        self.goto("templates")

    def deliver(self) -> None:
        d = self.draft["definition"]
        d["meta"] = dict(d["meta"], finalized=True, templates_confirmed=True)
        rep = self.write("确认模板并交付")
        pkg = self.out / PACKAGE
        with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as z:
            for name in list(FILES.values()) + [ACCEPTANCE]:
                z.write(self.out / name, name)
            for folder in (FOLDER, SUBS):
                if (self.out / folder).exists():
                    for f in sorted((self.out / folder).rglob("*")):
                        if f.is_file():
                            z.write(f, f.relative_to(self.out).as_posix())
        self.state["step"] = "delivered"
        self.save()
        self.say(f"\n交付资料包：{pkg.resolve()}")
        for it in acceptance(d, rep):
            self.say(f"  {it['name']}：" + (f"{len(it['problems'])} 项需关注" if it["problems"] else "自动检查通过"))
        self.say(f"详见 {(self.out / ACCEPTANCE).resolve()}")

    def write(self, change: str):
        d = self.draft["definition"]
        prev = [int(m.get("version", 0)) for m in list_versions(self.out)]
        version = max(prev, default=0) + 1
        for c in d["confirmations"]:
            if not c.get("version"):
                c["version"] = version
        self.draft["confirmations"] = copy.deepcopy(d["confirmations"])
        d["meta"] = dict(d["meta"], version=version, created_at=now(), change=change, model=self.client.config.model)
        rep = write_outputs(d, self.out)
        self.state["version"] = version
        self.say(f"\n已写入第 {version} 版：{self.out.resolve()}")
        self.say(f"检验：{len(rep.errors)} 个错误，{len(rep.warnings)} 个提醒，详见 {FILES['report']}")
        return rep

    # ---------- 处理回复 ----------
    def handle(self, text: str) -> bool:
        text = text.strip()
        k = _key(text)
        if self.incomplete():
            if k in EXIT:
                return False
            self.ensure()
            self.show()
            return True
        if not text:
            return True
        if k in HELP:
            self.say(HELP_TEXT)
            return True
        self.state.setdefault("history", []).append({"at": now(), "step": self.step, "text": text})
        pending = self.state.get("pending")
        if self.step == "understanding" and k not in CONTINUE | EXIT | SHOW | CANCEL:
            self.discuss(text)
            self.save()
            return True
        m = re.match(r"案例\s+([^:：\n]+?)\s*[:：]\s*([\w.,，、\s→>-]+)$", text)
        if m and self.draft["definition"]:
            self.add_case(m.group(1), m.group(2))
            self.save()
            return True
        intent = self.intent(text)
        action = intent["action"]
        if action == "exit":
            self.save()
            return False
        if action == "continue":
            if pending:
                self.apply()
            else:
                self.advance()
        elif action == "cancel":
            self.say("已放弃拟改内容。" if pending else "当前没有拟改内容。")
            self.state["pending"] = None
        elif action == "show":
            self.show()
        elif action == "answer":
            self.answer(text)
        elif action == "finalize":
            if pending:
                self.say("还有未确认的拟改内容，请先确认或取消。")
            else:
                self.finalize()
        elif action == "suggest":
            items = self.suggest()
            self.state["suggested"] = True
            self.say("\n改进建议：\n" + (describe_suggestions(items) or "暂时没有新的建议。"))
            if items:
                self.say(_respond_hint(items))
        else:
            self.propose(action, intent.get("target") or "", text)
        self.save()
        return True

    def add_case(self, name: str, path: str) -> None:
        if self.state.get("pending"):
            self.say("还有未确认的拟改内容，请先确认或取消。")
            return
        d = self.draft["definition"]
        steps = [x for x in re.split(r"[,，、\s→>]+", path) if x]
        case = {"name": name, "origin": "source", "path": steps}
        res = replay(d, case)
        if not res["passed"]:
            self.say("案例回放失败：" + "；".join(res["problems"]) + "。请检查路径或先修改流程。")
            return
        conf = self._conf(d["confirmations"], f"真实案例 {name}：{' → '.join(steps)}")
        d["confirmations"].append(conf)
        self.draft["confirmations"] = copy.deepcopy(d["confirmations"])
        case["expected"] = {"text": f"按 {' → '.join(steps)} 流转", "status": "confirmed",
                            "sources": [{"confirmation": conf["id"]}]}
        d["cases"] = [c for c in d["cases"] if c["name"] != name] + [case]
        self.say(f"案例“{name}”回放通过，已记录。")
        if self.state.get("version") and self.step != "definition":
            self.write(f"记录案例 {name}")

    def _conf(self, confs: list[dict], text: str) -> dict:
        return {"id": f"C{len(confs) + 1:02d}", "question_id": None, "question": "", "answer": text,
                "author": self.author, "at": now(), "version": None}

    def discuss(self, text: str) -> None:
        confs = self.draft["confirmations"]
        conf = self._conf(confs, text)
        reply = self.p.discuss(text, conf)
        confs.append(conf)
        m = re.match(r"\s*(不)?(采纳|接受|同意|认可)\s*(A\d+)", text)
        if m:
            for s in self.draft.get("suggestions") or []:
                if s["id"] == m.group(3):
                    s.update(state="rejected" if m.group(1) else "accepted", response=s["response"] or text)
        self.say("\nAI> " + reply)
        items = [s for s in self.draft.get("suggestions") or [] if s["state"] == "open"]
        if items:
            self.say("\n仍待讨论：\n" + describe_suggestions(items))
        self.say("\n理解一致后输入“确认”。")

    def intent(self, text: str) -> dict:
        k = _key(text)
        for action, words in (("continue", CONTINUE), ("cancel", CANCEL), ("exit", EXIT), ("show", SHOW),
                              ("suggest", SUGGEST), ("finalize", FINALIZE)):
            if k in words:
                return {"action": action}
        if re.match(r"\s*(不)?(采纳|接受|同意|认可)\s*A\d+", text):
            return {"action": "suggestion"}
        if self.step == "templates":
            if re.search(r"为什么|是什么|[?？]$", text):
                return {"action": "answer"}
            return {"action": "template"}
        if re.search(r"子流程", text):
            aid = self.find_activity(text)
            if aid:
                return {"action": "subprocess", "target": aid}
        if re.search(r"拆细|细化|拆成子活动|拆分子活动", text):
            aid = self.find_activity(text)
            if aid:
                return {"action": "refine", "target": aid}
        if re.match(r"\s*Q\d+", text):
            return {"action": "edit"}
        pending = self.state.get("pending")
        user = f"当前步骤：{STEPS[self.step]}\n{self._index()}\n"
        if pending:
            user += f"当前有一项待确认的拟改内容：{pending['summary']}\n"
        res = _ask(self.client, prompts.INTENT_SYSTEM, user + f"\n用户回复：{text}", fast=True)
        action = str(res.get("action") or "")
        valid = {"continue", "cancel", "exit", "show", "answer", "understanding", "edit", "refine", "subprocess",
                 "suggest", "finalize", "template"}
        return {"action": action if action in valid else "edit", "target": str(res.get("target") or "")}

    def _index(self) -> str:
        d = self.draft["definition"]
        lines = ["阶段：" + "；".join(f"{s['id']} {s['name']['text']}" for s in d["stages"]),
                 "活动：" + "；".join(f"{a['id']} {a['name']['text']}" for a in d["activities"]
                                    if a["kind"] not in ("start", "end"))]
        if d["questions"]:
            lines.append("待确认问题：" + "；".join(f"{q['id']} {q['question']}" for q in d["questions"]))
        return "\n".join(lines)

    def find_activity(self, text: str) -> str | None:
        d = self.draft["definition"]
        if not d or not text:
            return None
        acts = [a for a in d["activities"] if a["kind"] not in ("start", "end")]
        for a in sorted(acts, key=lambda a: -len(a["id"])):
            if re.search(rf"(?<![\w.]){re.escape(a['id'])}(?![\w.])", text, re.ASCII):
                return a["id"]
        named = [a for a in acts if a["name"]["text"] and a["name"]["text"] in text]
        return max(named, key=lambda a: len(a["name"]["text"]))["id"] if named else None

    def find_stages(self, text: str) -> list[str]:
        d = self.draft["definition"]
        if not d or not text:
            return []
        return [s["id"] for s in d["stages"]
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(s['id'])}(?![A-Za-z0-9])", text)
                or (s["name"]["text"] and s["name"]["text"] in text)]

    def answer(self, text: str) -> None:
        d = self.draft["definition"]
        res = _ask(self.client, prompts.ANSWER_SYSTEM,
                   f"当前分析结果：\n{describe_definition(d)}\n\n用户问题：{text}\n\n原始资料：\n\n"
                   f"{self.p.material(d['stages'], text)}", fast=True)
        self.say("\n" + str(res.get("answer") or "暂时无法回答这个问题。"))

    # ---------- 拟改 ----------
    def propose(self, action: str, target: str, text: str) -> None:
        base = self.draft
        pending = self.state.get("pending")
        work = copy.deepcopy(pending["draft"] if pending else {k: base.get(k) for k in WORK_KEYS})
        confs = work["confirmations"]
        conf = self._conf(confs, text)
        m = re.match(r"\s*(Q\d+)", text)
        if m:
            q = next((q for q in work["definition"]["questions"] if q["id"] == m.group(1)), None)
            if q:
                conf.update(question_id=q["id"], question=q["question"])
        p = Pipeline(self.client, dict(base, **work), self.log)
        try:
            summary = self._change(p, work, action, target, text, conf)
        except ValueError as exc:
            self.say(str(exc))
            return
        if summary is None:
            return
        confs.append(conf)
        prev = work["definition"]
        if action == "template":
            prev["confirmations"] = copy.deepcopy(confs)
        else:
            work["definition"] = p.finish(prev, confirmations=confs, meta=prev["meta"])
        changes = diff_definitions(base["definition"], work["definition"])
        if not changes:
            self.say("没有产生修改。" + (summary or ""))
            return
        summaries = (pending["summaries"] if pending else []) + [summary or text]
        self.state["pending"] = {"draft": work, "summary": "\n".join(summaries), "summaries": summaries,
                                 "changes": changes}
        self._show_pending()

    def _change(self, p: Pipeline, work: dict, action: str, target: str, text: str, conf: dict) -> str | None:
        d = work["definition"]
        if action == "suggestion":
            m = re.match(r"\s*(不)?(采纳|接受|同意|认可)\s*(A\d+)", text)
            s = next((s for s in d.get("suggestions") or [] if s["id"] == m.group(3)), None)
            if not s:
                raise ValueError(f"没有找到建议 {m.group(3)}。")
            if m.group(1):
                holder = self.state["pending"]["draft"] if self.state.get("pending") else self.draft
                for x in holder["definition"]["suggestions"]:
                    if x["id"] == s["id"]:
                        x.update(state="rejected", response=text)
                holder["suggestions"] = holder["definition"]["suggestions"]
                self.say(f"已记录不采纳 {s['id']}。")
                return None
            s.update(state="accepted", response=text)
            work["suggestions"] = d["suggestions"]
            req = f"采纳以下建议并写入流程定义：{s['text']}。用户补充：{text}"
            stages = self.find_stages(s["text"])
            new, summary = p.edit(d, req, conf, stages[0] if len(stages) == 1 else None)
            new["suggestions"] = d["suggestions"]
            work["definition"] = new
            return summary
        if action == "understanding":
            p.draft["dialogue"] = []
            reply = p.discuss(text, conf)
            work["understanding"], work["suggestions"] = p.draft["understanding"], p.draft["suggestions"]
            new, summary = p.edit(d, f"业务理解已更新为：{p._view(work['understanding'])}。请据此调整定义。", conf)
            new["understanding"], new["suggestions"] = work["understanding"], work["suggestions"]
            work["definition"] = new
            return f"{reply}\n{summary}"
        if action in ("refine", "subprocess"):
            aid = self.find_activity(target) or self.find_activity(text)
            if not aid:
                raise ValueError("没有找到对应的活动，请说明活动编号或名称。")
            if action == "subprocess":
                work["definition"], summary = p.subprocess(d, aid, text, conf)
                return summary
            aid = parent_map(d).get(aid, aid)
            new, summary = p.refine(d, aid, text, conf)
            if new is None:
                self.say(summary)
                return None
            work["definition"] = new
            return summary or f"拆细活动 {aid}"
        if action == "template":
            d["templates"], summary = p.templates(d, text, conf)
            return summary or "修改模板"
        stages = self.find_stages(text)
        sid = target if target in {s["id"] for s in d["stages"]} else (stages[0] if len(stages) == 1 else None)
        if len(stages) > 1 or conf["question_id"] or re.search(r"合并|新增阶段|增加阶段|删除阶段|拆分阶段|角色", text):
            sid = None
        work["definition"], summary = p.edit(d, text, conf, sid)
        return summary

    def _show_pending(self) -> None:
        pd = self.state["pending"]
        self.say("\n----- 拟改内容（尚未写入） -----")
        self.say(pd["summary"])
        changes = pd["changes"]
        for c in changes[:40]:
            self.say(f"  · {c}")
        if len(changes) > 40:
            self.say(f"  · ……另有 {len(changes) - 40} 项")
        errs = validate(pd["draft"]["definition"]).errors
        if errs:
            self.say(f"注意：修改后仍有 {len(errs)} 个检验错误。")
        self.say("输入“确认”写入，输入“取消”放弃，或继续说明要怎么调整。")

    def apply(self) -> None:
        pd = self.state["pending"]
        self.draft.update(pd["draft"])
        self.state["pending"] = None
        change = "会话修订：" + pd["summaries"][0].splitlines()[0][:60]
        if self.step == "definition":
            self.save()
            self.say("已采纳修改。")
            self.show()
            return
        d = self.draft["definition"]
        if self.step in ("review", "delivered"):
            if self.step == "delivered":
                d["meta"] = dict(d["meta"], finalized=False, templates_confirmed=False)
            self.state["step"] = "optimize"
        self.write(change)
        self.save()
        if self.step == "optimize" and not self.state.get("suggested"):
            self.ensure()
            self.show()
            return
        self.say(PROMPTS[self.step])


REUSE = {"沿用", "沿用旧结果", "继续", "1", "reuse", "keep"}
RESTART = {"重新开始", "重来", "重新分析", "从头开始", "2", "restart"}


def choose_existing(d: dict, say: Callable[[str], None], read: Callable[[str], str]) -> str:
    """询问已有流程结果是沿用还是重新开始。"""
    m = d["meta"]
    when = f"，{m['created_at']}" if m.get("created_at") else ""
    say(f"输出目录中已有流程结果：{d['process']['name']['text'] or '未命名流程'}（第 {m.get('version', 1)} 版{when}）")
    say("  1. 沿用：在这份结果上继续优化")
    say("  2. 重新开始：从理解业务本质开始重新分析")
    while True:
        try:
            k = _key(read("请选择“沿用”或“重新开始”> "))
        except (EOFError, KeyboardInterrupt):
            return "exit"
        if k in REUSE:
            return "reuse"
        if k in RESTART:
            return "restart"
        if k in EXIT:
            return "exit"
        say("请输入 1（沿用）、2（重新开始）或“退出”。")


def open_session(client: LLMClient, src: Path, out: Path, *, say=print, log: Log = print, author: str = "用户",
                 max_images: int = 12, max_questions: int = MAX_QUESTIONS, hint: str = "",
                 restart: bool = False, read: Callable[[str], str] | None = None) -> Session | None:
    read = read or input
    path = out / SESSION
    has_def = (out / FILES["definition"]).exists()
    if path.exists() and not restart:
        state = json.loads(path.read_text(encoding="utf-8"))
        if state["step"] in LEGACY:
            state["step"] = LEGACY[state["step"]]
            state["pending"] = None
            if state["step"] == "understanding":
                state["draft"]["definition"] = None
        d = state["draft"]
        d.setdefault("suggestions", [])
        d.setdefault("dialogue", [])
        if d.get("definition"):
            d["definition"] = normalize(d["definition"])
        s = Session(client, out, state, say=say, log=log, author=author)
        if has_def and state.get("version"):
            latest = normalize(load_definition(out))
            if latest["meta"].get("version") != state.get("version"):
                _adopt(s.draft, latest)
                state["version"] = latest["meta"].get("version")
                state["pending"] = None
                state["suggested"] = False
                s.save()
        old = d.get("definition")
        if (s.step == "optimize" and old and not old.get("understanding") and not state.get("history")
                and not state.get("reused")):
            choice = choose_existing(old, say, read)
            if choice == "exit":
                return None
            if choice == "restart":
                state.update(step="understanding", pending=None, version=None, suggested=False)
                d.update(understanding=None, suggestions=[], dialogue=[], definition=None, confirmations=[],
                         sources=_sources(d))
                s.save()
                return s
            state["reused"] = True
            s.save()
            return s
        say(f"继续之前的会话（{STEPS[s.step]}）。")
        return s
    latest = None
    if has_def and not restart:
        latest = normalize(load_definition(out))
        choice = choose_existing(latest, say, read)
        if choice == "exit":
            return None
        if choice == "restart":
            latest = None
    corpus = load_corpus(src, exclude=out)
    log(f"读取了 {len(corpus.documents)} 个文件")
    for w in corpus.warnings:
        log(w)
    p = Pipeline.start(client, corpus, log=log, max_images=max_images, max_questions=max_questions, hint=hint)
    state = {"step": "understanding", "draft": p.draft, "pending": None, "history": [], "version": None}
    if latest:
        _adopt(p.draft, latest)
        state.update(step="optimize", version=latest["meta"].get("version"), reused=True)
        say("已载入现有的流程结果，可以在会话中继续修改。")
    s = Session(client, out, state, say=say, log=log, author=author)
    s.save()
    return s


def _sources(draft: dict) -> list[dict]:
    """重新开始时，补回会话中实际读到的资料位置。"""
    known = {x["file"]: copy.deepcopy(x) for x in draft["sources"]}
    for seg in draft["segments"]:
        entry = known.setdefault(seg["file"], {"file": seg["file"], "kind": "", "units": 0, "locations": []})
        locs = entry.setdefault("locations", [])
        if seg["location"] not in locs:
            locs.append(seg["location"])
    return list(known.values())


def _adopt(draft: dict, d: dict) -> None:
    draft["definition"] = d
    draft["confirmations"] = copy.deepcopy(d["confirmations"])
    draft["sources"] = d["sources"]
    draft["suggestions"] = d.get("suggestions") or []
    if d.get("understanding"):
        draft["understanding"] = d["understanding"]
    elif not draft.get("understanding"):
        draft["understanding"] = {"summary": d["process"]["purpose"]["text"],
                                  **{k: {"text": "", "status": "missing", "sources": []} for k in UNDERSTANDING_FIELDS},
                                  **{k: [] for k in UNDERSTANDING_LISTS}}


def read_reply(read: Callable[[str], str]) -> str:
    line = read("\n你> ")
    if line.strip().startswith("/file "):
        return Path(line.strip()[6:].strip()).read_text(encoding="utf-8")
    lines = []
    while line.endswith("\\"):
        lines.append(line[:-1])
        line = read("..> ")
    lines.append(line)
    return "\n".join(lines)


def run_chat(s: Session, read: Callable[[str], str] | None = None) -> int:
    read = read or input
    try:
        s.ensure()
        s.show()
        s.say("输入“帮助”查看用法。")
        while True:
            try:
                text = read_reply(read)
            except EOFError:
                break
            except OSError as exc:
                s.say(f"读取失败：{exc}")
                continue
            try:
                if not s.handle(text):
                    break
            except LLMError as exc:
                s.say(f"模型调用失败：{exc}\n进度已保存，可以重试。")
                s.save()
    except KeyboardInterrupt:
        s.say("")
    s.save()
    s.say(f"会话进度已保存到 {(s.out / SESSION).resolve()}")
    return 0
