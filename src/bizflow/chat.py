"""终端会话：分步分析业务流，并与用户逐轮确认和修正。"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Callable

from . import prompts
from .analyze import Log, now
from .ingest import load_corpus
from .llm import LLMClient, LLMError
from .model import MAX_QUESTIONS, UNDERSTANDING_FIELDS, UNDERSTANDING_LISTS, normalize, parent_map
from .output import FILES, list_versions, load_definition, write_outputs
from .pipeline import Pipeline, _ask, _json, compact, fill_omissions, outline, skeleton_of, stage_part
from .validate import validate

SESSION = "session.json"
STEPS = {
    "understanding": "第 1 步：理解业务本质",
    "skeleton": "第 2 步：划分阶段骨架",
    "activities": "第 3 步：拆解活动与子活动",
    "coverage": "第 4 步：检查遗漏",
    "done": "已输出",
}
ORDER = list(STEPS)

CONTINUE = {"确认", "继续", "好", "好的", "可以", "行", "对", "是", "是的", "没问题", "同意", "下一步", "确定",
            "确认继续", "ok", "okay", "y", "yes", "next", "continue", "写入", "确认写入"}
CANCEL = {"取消", "放弃", "不要", "算了", "撤销", "cancel", "n", "no"}
EXIT = {"退出", "结束", "离开", "保存退出", "exit", "quit", "q"}
SHOW = {"查看", "显示", "重看", "show"}
HELP = {"帮助", "help", "?", "？"}

HELP_TEXT = """可以直接用自然语言回复，例如：
  确认 / 继续                认可当前内容，进入下一步；有拟改内容时写入修改
  这项业务的核心其实是……      修改业务理解
  把 S1 和 S2 合并           合并、拆分或调整阶段
  把 010 拆细                回读原文，把某个活动拆成子活动
  重新理解 S2                回读原文，重新拆解某个阶段
  补充遗漏                   把检查出的遗漏事项补进流程
  为什么……？                 询问依据
  取消                       放弃拟改内容
  查看                       重新显示当前内容
  退出                       保存进度并离开，之后用同样的命令继续
行尾加 \\ 可以输入多行；输入 /file 路径 可以读取文件内容作为回复。"""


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


def describe_skeleton(sk: dict) -> str:
    p = sk["process"]
    lines = [f"流程：{p['name']['text']}", f"目的：{p['purpose']['text']}",
             f"起点：{p['start']['text']}　终点：{p['end']['text']}",
             "角色：" + "、".join(r["name"] for r in sk["roles"])]
    for s in sk["stages"]:
        lines.append(f"\n{s['id']} {s['name']['text']}：{s['goal']['text']}")
        if s.get("outline"):
            lines.append("  主要活动：" + "、".join(s["outline"]))
        if s["exit_criteria"]:
            lines.append("  通过标准：" + "；".join(c["text"] for c in s["exit_criteria"]))
    return "\n".join(lines)


def describe_coverage(cov: dict) -> str:
    lines = [f"对照原文检查了 {cov['checked']} 项业务事项。"]
    todo = [o for o in cov["omissions"] if not o["resolved"]]
    if not todo:
        lines.append("没有发现遗漏的业务事项。")
    for o in todo:
        where = f"（{o['stage']}）" if o["stage"] else ""
        lines.append(f"  {o['id']}{where} {o['content']['text']}" + (f"\n      建议：{o['suggestion']}" if o["suggestion"] else ""))
    if cov["uncited"]:
        shown = "、".join(f"{s['file']} {s['location']}" for s in cov["uncited"][:10])
        more = f" 等 {len(cov['uncited'])} 处" if len(cov["uncited"]) > 10 else ""
        lines.append(f"未被引用的资料位置：{shown}{more}")
    return "\n".join(lines)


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
                     ("questions", "待确认问题")):
        if compact(a[k]) != compact(b[k]):
            out.append(f"更新{label}")
    return out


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

    # ---------- 推进步骤 ----------
    def ensure(self) -> None:
        """完成当前步骤尚未算完的部分。"""
        d = self.draft
        if self.step == "understanding" and not d["understanding"]:
            d["understanding"], _ = self.p.understand()
            self.save()
        elif self.step == "skeleton" and not d["skeleton"]:
            d["skeleton"], _ = self.p.skeleton()
            self.save()
        elif self.step == "activities" and not d["definition"]:
            for sid in self.p.stage_ids():
                if sid not in d["parts"]:
                    d["parts"][sid], _ = self.p.decompose(sid)
                    self.save()
            d["definition"] = self.p.assemble()
            self.save()
        elif self.step == "coverage" and not d["definition"].get("coverage"):
            d["definition"]["coverage"] = self.p.coverage(d["definition"])
            self.save()

    def show(self) -> None:
        d = self.draft
        self.say(f"\n===== {STEPS[self.step]} =====")
        if self.step == "understanding":
            self.say(describe_understanding(d["understanding"]))
        elif self.step == "skeleton":
            self.say(describe_skeleton(d["skeleton"]))
        elif self.step == "coverage":
            self.say(describe_coverage(d["definition"]["coverage"]))
        else:
            self.say(outline(d["definition"]))
            qs = d["definition"]["questions"]
            if qs:
                self.say("\n待确认问题：\n" + "\n".join(f"  {q['id']} {q['question']}" for q in qs))
        if self.state.get("pending"):
            self._show_pending()

    def advance(self) -> None:
        i = ORDER.index(self.step)
        if self.step == "done":
            self.say("结果已经输出。可以继续提出修改，或输入“退出”结束。")
            return
        nxt = ORDER[i + 1]
        if nxt == "done":
            self.write("首次分析" if not self.state.get("version") else "会话修订")
            self.state["step"] = "done"
            self.save()
            self.say("可以继续提出修改，或输入“退出”结束。之后再次运行同样的命令可以回到会话。")
            return
        self.state["step"] = nxt
        self.save()
        self.ensure()
        self.show()

    def write(self, change: str) -> None:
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

    # ---------- 处理回复 ----------
    def handle(self, text: str) -> bool:
        """处理一条回复。返回 False 表示结束会话。"""
        text = text.strip()
        if _incomplete(self):
            if _key(text) in EXIT:
                return False
            self.ensure()
            self.show()
            return True
        if not text:
            return True
        k = _key(text)
        if k in HELP:
            self.say(HELP_TEXT)
            return True
        self.state.setdefault("history", []).append({"at": now(), "step": self.step, "text": text})
        intent = self.intent(text)
        action = intent["action"]
        if action == "exit":
            self.save()
            return False
        pending = self.state.get("pending")
        if action == "continue":
            if pending:
                self.apply()
            else:
                self.advance()
        elif action == "cancel":
            if pending:
                self.state["pending"] = None
                self.say("已放弃拟改内容。")
            else:
                self.say("当前没有拟改内容。")
        elif action == "show":
            self.show()
        elif action == "answer":
            self.answer(text)
        else:
            self.propose(action, intent.get("target") or "", text, intent.get("instruction") or text)
        self.save()
        return True

    def intent(self, text: str) -> dict:
        k = _key(text)
        for action, words in (("continue", CONTINUE), ("cancel", CANCEL), ("exit", EXIT), ("show", SHOW)):
            if k in words:
                return {"action": action}
        pending = self.state.get("pending")
        local = self._local_intent(text)
        if local:
            return local
        ctx = self._index()
        user = f"当前步骤：{STEPS[self.step]}\n{ctx}\n"
        if pending:
            user += f"当前有一项待确认的拟改内容：{pending['summary']}\n"
        res = _ask(self.client, prompts.INTENT_SYSTEM, user + f"\n用户回复：{text}")
        action = str(res.get("action") or "")
        valid = {"continue", "cancel", "exit", "show", "answer", "understanding", "skeleton", "refine", "rethink",
                 "edit", "fill"}
        if action not in valid:
            action = {"understanding": "understanding", "skeleton": "skeleton"}.get(self.step, "edit")
        return {"action": action, "target": str(res.get("target") or ""),
                "instruction": str(res.get("instruction") or text)}

    def _local_intent(self, text: str) -> dict | None:
        if re.search(r"拆细|细化|拆成子活动|拆分子活动|展开", text):
            aid = self.find_activity(text)
            if aid:
                return {"action": "refine", "target": aid, "instruction": text}
        if re.search(r"重新理解|重新拆解|重新分析|重做", text):
            sid = self.find_stage(text)
            if sid:
                return {"action": "rethink", "target": sid, "instruction": text}
        if re.fullmatch(r"(补充|补上|补齐)(全部|所有)?遗漏(事项)?", _key(text)):
            return {"action": "fill", "instruction": text}
        return None

    def _index(self) -> str:
        d = self.draft
        lines = []
        sk = d["definition"] or d["skeleton"]
        if sk:
            lines.append("阶段：" + "；".join(f"{s['id']} {s['name']['text']}" for s in sk["stages"]))
        if d["definition"]:
            lines.append("活动：" + "；".join(f"{a['id']} {a['name']['text']}" for a in d["definition"]["activities"]
                                            if a["kind"] not in ("start", "end")))
            if d["definition"]["questions"]:
                lines.append("待确认问题：" + "；".join(f"{q['id']} {q['question']}" for q in d["definition"]["questions"]))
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

    def find_stage(self, text: str) -> str | None:
        sk = self.draft["definition"] or self.draft["skeleton"]
        if not sk or not text:
            return None
        for s in sk["stages"]:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(s['id'])}(?![A-Za-z0-9])", text):
                return s["id"]
        named = [s for s in sk["stages"] if s["name"]["text"] and s["name"]["text"] in text]
        return max(named, key=lambda s: len(s["name"]["text"]))["id"] if named else None

    def answer(self, text: str) -> None:
        d = self.draft
        cur = d["definition"] or {"understanding": d["understanding"], "skeleton": d["skeleton"]}
        body = outline(cur) if d["definition"] else _json(compact(cur))
        res = _ask(self.client, prompts.ANSWER_SYSTEM,
                   f"当前分析结果：\n{body}\n\n用户问题：{text}\n\n原始资料：\n\n{self.p.material(cur, text)}")
        self.say("\n" + str(res.get("answer") or "暂时无法回答这个问题。"))

    # ---------- 拟改 ----------
    def propose(self, action: str, target: str, text: str, instruction: str) -> None:
        base = self.draft
        pending = self.state.get("pending")
        work = copy.deepcopy(pending["draft"] if pending else {k: base[k] for k in WORK_KEYS})
        confs = work["confirmations"]
        conf = {"id": f"C{len(confs) + 1:02d}", "question_id": None, "question": "", "answer": text,
                "author": self.author, "at": now(), "version": None}
        m = re.match(r"\s*(Q\d+)", text)
        if m and work["definition"]:
            q = next((q for q in work["definition"]["questions"] if q["id"] == m.group(1)), None)
            if q:
                conf.update(question_id=q["id"], question=q["question"])
        req = text if instruction == text else f"{text}\n（整理：{instruction}）"

        p = Pipeline(self.client, dict(base, **work), self.log)
        has_def = bool(work["definition"])
        if action in ("refine", "rethink", "edit", "fill") and not has_def:
            action = "skeleton" if work["skeleton"] else "understanding"
        if action == "skeleton" and not work["skeleton"]:
            action = "understanding"

        try:
            summary = self._change(p, work, action, target, req, conf)
        except ValueError as exc:
            self.say(str(exc))
            return
        if summary is None:
            return
        confs.append(conf)
        if work["definition"]:
            prev = work["definition"]
            work["definition"] = p.finish(prev, confirmations=confs, meta=prev["meta"])
        changes = self._changes(base, work)
        if not changes:
            self.say("没有产生修改。" + (summary or ""))
            return
        summaries = (pending["summaries"] if pending else []) + [summary or text]
        self.state["pending"] = {"draft": work, "summary": "\n".join(summaries), "summaries": summaries,
                                 "changes": changes}
        self._show_pending()

    def _change(self, p: Pipeline, work: dict, action: str, target: str, req: str, conf: dict) -> str | None:
        d = work["definition"]
        if action == "understanding":
            u, summary = p.understand(req, conf)
            work["understanding"] = u
            if work["skeleton"]:
                sk, _ = p.skeleton(f"业务理解已更新，请据此调整阶段骨架。{req}", conf, understanding=u)
                self._set_skeleton(p, work, sk, req, conf)
                if work["definition"]:
                    work["definition"]["understanding"] = u
            return summary or "修改业务理解"
        if action == "skeleton":
            if d:
                p.draft["skeleton"] = skeleton_of(d, work["skeleton"])
            sk, summary = p.skeleton(req, conf)
            self._set_skeleton(p, work, sk, req, conf)
            return summary or "调整阶段骨架"
        if action == "refine":
            aid = self.find_activity(target) or self.find_activity(req)
            if not aid:
                raise ValueError("没有找到要拆细的活动，请说明活动编号或名称。")
            aid = parent_map(d).get(aid, aid)
            new, summary = p.refine(d, aid, req, conf)
            if new is None:
                self.say(summary)
                return None
            work["definition"] = new
            return summary or f"拆细活动 {aid}"
        if action in ("rethink", "edit"):
            sid = self.find_stage(target) or self.find_stage(req)
            if not sid:
                aid = self.find_activity(target) or self.find_activity(req)
                sid = next((a["stage"] for a in d["activities"] if a["id"] == aid), None) if aid else None
            if action == "edit" and (not sid or conf["question_id"]):
                return self._edit_all(p, work, req, conf)
            if not sid:
                raise ValueError("没有找到要重新理解的阶段，请说明阶段编号或名称。")
            sk = skeleton_of(d, work["skeleton"])
            ask = req if action == "edit" else f"请重新阅读原文，重新理解和拆解本阶段。{req}"
            part, summary = p.decompose(sid, sk=sk, understanding=d.get("understanding"), instruction=ask,
                                        conf=conf, current=stage_part(d, sid))
            work["definition"] = p.replace_stage(d, sid, part)
            return summary or f"更新阶段 {sid}"
        if action == "fill":
            if not d.get("coverage"):
                d["coverage"] = p.coverage(d)
            new, summary = fill_omissions(p, d, req, conf)
            work["definition"] = new
            return summary
        raise ValueError(f"无法处理的操作：{action}")

    def _edit_all(self, p: Pipeline, work: dict, req: str, conf: dict) -> str:
        d = work["definition"]
        body = {k: v for k, v in d.items() if k not in ("meta", "sources", "understanding", "coverage")}
        system = prompts.REVISE_SYSTEM + '\n在输出 JSON 的顶层增加 "summary" 字段，用中文说明改了什么。'
        res = _ask(self.client, system,
                   f"当前流程定义：\n{_json(compact(body))}\n\n本次新增的人工确认：\n{_json([conf])}\n\n"
                   f"用户要求：{req}\n\n原始资料：\n\n{p.material(d, req)}")
        summary = str(res.pop("summary", "") or "")
        if not res.get("activities"):
            raise LLMError("模型没有返回修改后的流程")
        new = normalize(dict(res, understanding=d.get("understanding"), coverage=d.get("coverage")))
        new["meta"], new["sources"] = d["meta"], d["sources"]
        work["definition"] = new
        work["skeleton"] = skeleton_of(new, work["skeleton"])
        return summary or "修改流程"

    def _set_skeleton(self, p: Pipeline, work: dict, sk: dict, req: str, conf: dict) -> None:
        old = work["skeleton"]
        work["skeleton"] = sk
        d = work["definition"]
        if not d:
            work["parts"] = {}
            return
        before = {s["id"]: s for s in skeleton_of(d, old)["stages"]}
        roles_changed = {r["id"] for r in d["roles"]} - {r["id"] for r in sk["roles"]}
        parts, changed = {}, False
        for s in sk["stages"]:
            prev = before.get(s["id"])
            same = prev and compact({k: v for k, v in prev.items() if k != "refs"}) == compact(
                {k: v for k, v in s.items() if k != "refs"})
            if same and not roles_changed:
                parts[s["id"]] = stage_part(d, s["id"])
                continue
            changed = True
            parts[s["id"]], _ = p.decompose(s["id"], sk=sk, understanding=work["understanding"],
                                            instruction=f"阶段骨架已调整，请据此更新本阶段。{req}", conf=conf,
                                            current=stage_part(d, s["id"]) if prev else None)
        if not changed and set(before) == set(parts) and list(before) == list(parts):
            d["process"], d["roles"] = copy.deepcopy(sk["process"]), copy.deepcopy(sk["roles"])
            return
        new = p.assemble(parts, sk=sk, understanding=work["understanding"],
                         confirmations=work["confirmations"] + [conf])
        new["rules"] = d["rules"] + new["rules"]
        new["variants"] = [dict(v, activities=[]) for v in d["variants"]] + new["variants"]
        new["meta"] = d["meta"]
        new["coverage"] = d.get("coverage")
        work["definition"] = new
        work["parts"] = {}

    def _changes(self, base: dict, work: dict) -> list[str]:
        out = []
        if base["understanding"] != work["understanding"]:
            out.append("更新业务理解：\n" + describe_understanding(work["understanding"]))
        if work["definition"] and base["definition"]:
            out += diff_definitions(base["definition"], work["definition"])
            if base["definition"].get("coverage") != work["definition"].get("coverage"):
                out.append("更新遗漏检查结果")
        elif base["skeleton"] != work["skeleton"] and work["skeleton"]:
            out.append("更新阶段骨架：\n" + describe_skeleton(work["skeleton"]))
        return out

    def _show_pending(self) -> None:
        pd = self.state["pending"]
        self.say("\n----- 拟改内容（尚未写入） -----")
        self.say(pd["summary"])
        changes = pd["changes"]
        for c in changes[:40]:
            self.say(f"  · {c}")
        if len(changes) > 40:
            self.say(f"  · ……另有 {len(changes) - 40} 项")
        d = pd["draft"]["definition"]
        if d:
            errs = validate(d).errors
            if errs:
                self.say(f"注意：修改后仍有 {len(errs)} 个检验错误。")
        self.say("输入“确认”写入，输入“取消”放弃，或继续说明要怎么调整。")

    def apply(self) -> None:
        pd = self.state["pending"]
        self.draft.update(pd["draft"])
        self.state["pending"] = None
        if self.step == "done":
            change = pd["summaries"][0].splitlines()[0][:60]
            self.write(f"会话修订：{change}")
            self.save()
        else:
            self.save()
            self.say("已采纳修改。")
            self.show()


WORK_KEYS = ("understanding", "skeleton", "parts", "definition", "confirmations")


def open_session(client: LLMClient, src: Path, out: Path, *, say=print, log: Log = print, author: str = "用户",
                 max_images: int = 12, max_questions: int = MAX_QUESTIONS, hint: str = "",
                 restart: bool = False) -> Session:
    path = out / SESSION
    has_def = (out / FILES["definition"]).exists()
    if path.exists() and not restart:
        state = json.loads(path.read_text(encoding="utf-8"))
        s = Session(client, out, state, say=say, log=log, author=author)
        if has_def and state.get("step") == "done":
            latest = normalize(load_definition(out))
            if latest["meta"].get("version") != state.get("version"):
                _adopt(s.draft, latest)
                state["version"] = latest["meta"].get("version")
                state["pending"] = None
                s.save()
        say(f"继续之前的会话（{STEPS[s.step]}）。")
        return s
    corpus = load_corpus(src, exclude=out)
    log(f"读取了 {len(corpus.documents)} 个文件")
    for w in corpus.warnings:
        log(w)
    p = Pipeline.start(client, corpus, log=log, max_images=max_images, max_questions=max_questions, hint=hint)
    state = {"step": "understanding", "draft": p.draft, "pending": None, "history": [], "version": None}
    if has_def and not restart:
        latest = normalize(load_definition(out))
        _adopt(p.draft, latest)
        state.update(step="done", version=latest["meta"].get("version"))
        say("已载入现有的流程结果，可以在会话中继续修改。")
    s = Session(client, out, state, say=say, log=log, author=author)
    s.save()
    return s


def _adopt(draft: dict, d: dict) -> None:
    draft["definition"] = d
    draft["confirmations"] = copy.deepcopy(d["confirmations"])
    draft["skeleton"] = skeleton_of(d, draft.get("skeleton"))
    draft["sources"] = d["sources"]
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
        s.say("\n输入“确认”继续，或直接说明要修改的内容。输入“帮助”查看用法。")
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


def _incomplete(s: Session) -> bool:
    d = s.draft
    return ((s.step == "understanding" and not d["understanding"]) or (s.step == "skeleton" and not d["skeleton"])
            or (s.step == "activities" and not d["definition"])
            or (s.step == "coverage" and not d["definition"].get("coverage")))
