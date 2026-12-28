"""分步分析：理解业务本质、划分阶段骨架、逐阶段拆解、对照原文检查遗漏。"""

from __future__ import annotations

import copy
import json
import os
import re
from collections import defaultdict
from typing import Any

from . import prompts
from .analyze import CHUNK_CHARS, Log, _chunks, _fix_sources, _fmt, _repair, describe_pictures, finalize, gather_material, now
from .ingest import Corpus, Segment
from .llm import LLMClient, LLMError
from .model import (MAX_QUESTIONS, children_of, claim, iter_claims, normalize, normalize_coverage,
                    normalize_understanding, parent_map, sources, to_claim, to_claims)


def context_chars() -> int:
    try:
        return max(4000, int(os.environ.get("BIZFLOW_CONTEXT_CHARS") or CHUNK_CHARS))
    except ValueError:
        return CHUNK_CHARS


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _ask(client: LLMClient, system: str, user: str) -> dict:
    res = client.chat_json([{"role": "system", "content": system}, {"role": "user", "content": user}])
    if not isinstance(res, dict):
        raise LLMError("模型返回的 JSON 不是对象")
    return res


def _items(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def compact(value: Any) -> Any:
    """去掉空字段，缩短发给模型的内容。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            v = compact(v)
            if v in (None, "", [], {}):
                continue
            if isinstance(v, dict) and set(v) <= {"text", "status", "sources"} and not v.get("text"):
                continue
            out[k] = v
        return out
    if isinstance(value, list):
        return [compact(v) for v in value]
    return value


def inherit(act: dict) -> dict:
    """活动内部写成字符串的结论沿用活动名称的出处。"""
    act = copy.deepcopy(act)
    name = to_claim(act.get("name"))

    def fill(v):
        if isinstance(v, str) and v.strip() and name["sources"]:
            return claim(v.strip(), name["status"], copy.deepcopy(name["sources"]))
        if isinstance(v, dict) and v.get("text") and not v.get("sources") and name["sources"]:
            return dict(v, status=v.get("status") or name["status"], sources=copy.deepcopy(name["sources"]))
        return v

    if act.get("description") is not None:
        act["description"] = fill(act["description"])
    for k in ("inputs", "outputs", "deliverables"):
        v = act.get(k)
        if isinstance(v, list):
            act[k] = [fill(x) for x in v]
        elif v:
            act[k] = [fill(v)]
    subs = []
    for sub in act.get("sub_activities") or []:
        if isinstance(sub, str):
            sub = {"name": sub}
        if not isinstance(sub, dict):
            continue
        sub = dict(sub)
        sub["name"] = fill(sub.get("name"))
        subs.append(inherit(sub))
    act["sub_activities"] = subs
    return act


def _grams(text: str) -> set[str]:
    words = set(re.findall(r"[A-Za-z0-9_]{2,}", text.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(run[i:i + 2] for i in range(len(run) - 1))
    return words


def select_segments(segments: list[Segment], refs: list[dict], query: str, budget: int | None = None) -> list[Segment]:
    """挑选与目标相关的原文片段。资料不长时返回全部原文。"""
    budget = budget or context_chars()
    segs = [s for s in segments if s.text.strip()]
    if sum(len(s.text) for s in segs) <= budget:
        return segs
    wanted = {(r.get("file"), r.get("location")) for r in refs if "file" in r}
    grams = _grams(query)

    def score(i: int) -> float:
        s = segs[i]
        hit = 1000 if (s.file, s.location) in wanted else 0
        near = 200 if any(0 <= j < len(segs) and (segs[j].file, segs[j].location) in wanted for j in (i - 1, i + 1)) else 0
        return hit + near + len(grams & _grams(s.text))

    chosen, used = [], 0
    for i in sorted(range(len(segs)), key=lambda i: -score(i)):
        n = len(segs[i].text)
        if used + n > budget:
            if not chosen:
                chosen.append(i)
                break
            continue
        chosen.append(i)
        used += n
    out = [segs[i] for i in sorted(chosen)]
    if len(out) == 1 and len(out[0].text) > budget:
        s = out[0]
        out = [Segment(s.file, s.location, s.text[:budget])]
    return out


def _refs_of(obj: Any) -> list[dict]:
    found: list[dict] = []

    def walk(v):
        if isinstance(v, dict):
            if "sources" in v:
                found.extend(sources(v["sources"]))
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(obj)
    return found


def _texts(obj: Any) -> str:
    out: list[str] = []

    def walk(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                if k not in ("sources", "refs", "status", "id"):
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(obj)
    return " ".join(out)


class Pipeline:
    """围绕一份可持久化的草稿执行各个分析步骤。"""

    def __init__(self, client: LLMClient, draft: dict, log: Log = print):
        self.client = client
        self.draft = draft
        self.log = log
        self.segments = [Segment(**s) for s in draft["segments"]]

    # ---------- 准备 ----------
    @classmethod
    def start(cls, client: LLMClient, corpus: Corpus, *, log: Log = print, max_images: int = 12,
              max_questions: int = MAX_QUESTIONS, hint: str = "") -> "Pipeline":
        segments = list(corpus.segments) + describe_pictures(client, corpus, max_images, log)
        if not any(s.text.strip() for s in segments):
            raise LLMError("没有从资料中读到任何内容。如果资料是图片，请确认模型支持图片识别。")
        locs = corpus.locations()
        draft = {
            "segments": [{"file": s.file, "location": s.location, "text": s.text} for s in segments if s.text.strip()],
            "sources": [{"file": doc.file, "kind": doc.kind, "units": doc.units,
                         "locations": sorted(locs[doc.file])} for doc in corpus.documents],
            "source_dir": str(corpus.root),
            "warnings": list(corpus.warnings),
            "hint": hint,
            "max_questions": max_questions,
            "overview": "",
            "understanding": None,
            "skeleton": None,
            "parts": {},
            "definition": None,
            "confirmations": [],
        }
        return cls(client, draft, log)

    def overview(self) -> str:
        if not self.draft.get("overview"):
            text = _fmt(self.segments)
            limit = context_chars()
            self.draft["overview"] = text if len(text) <= limit else gather_material(
                self.client, self.segments, self.log, limit=limit)
        return self.draft["overview"]

    def material(self, focus: Any = None, query: str = "") -> str:
        refs = _refs_of(focus) + sources(focus.get("refs")) if isinstance(focus, dict) else _refs_of(focus)
        return _fmt(select_segments(self.segments, refs, query + " " + _texts(focus)))

    def _context(self) -> str:
        parts = []
        if self.draft.get("hint"):
            parts.append(f"用户补充说明：{self.draft['hint']}")
        confs = self.draft.get("confirmations") or []
        if confs:
            parts.append("已有的人工确认：\n" + "\n".join(f"{c['id']}：{c['answer']}" for c in confs))
        return "\n\n".join(parts) + ("\n\n" if parts else "")

    def _fix(self, obj: dict) -> dict:
        """规范化并修正出处。"""
        d = normalize(obj)
        d["sources"] = self.draft["sources"]
        _fix_sources(d)
        return d

    # ---------- 1. 业务理解 ----------
    def understand(self, instruction: str = "", conf: dict | None = None) -> tuple[dict, str]:
        self.log("正在理解业务本质")
        user = self._context()
        system = prompts.UNDERSTAND_SYSTEM
        if instruction:
            system = prompts.correction_system(system)
            user += f"当前业务理解：\n{_json(compact(self.draft['understanding']))}\n\n{_request(instruction, conf)}"
        res = _ask(self.client, system, user + "原始资料：\n\n" + self.overview())
        raw = res.get("understanding") if isinstance(res.get("understanding"), dict) else res
        u = normalize_understanding(raw)
        if not u or not (u["summary"] or u["essence"]["text"] or u["object"]["text"]):
            raise LLMError("模型没有给出业务理解结果")
        u = self._fix({"understanding": u})["understanding"]
        note = str(res.get("summary") or "") if raw is not res else ""
        return u, note

    # ---------- 2. 阶段骨架 ----------
    def skeleton(self, instruction: str = "", conf: dict | None = None, understanding: dict | None = None) -> tuple[dict, str]:
        self.log("正在划分阶段骨架")
        u = understanding or self.draft["understanding"]
        user = self._context() + f"业务理解：\n{_json(compact(u))}\n\n"
        system = prompts.SKELETON_SYSTEM
        if instruction:
            system = prompts.correction_system(system)
            user += f"当前阶段骨架：\n{_json(compact(self.draft['skeleton']))}\n\n{_request(instruction, conf)}"
        res = _ask(self.client, system, user + "原始资料：\n\n" + self.overview())
        d = self._fix({"process": res.get("process"), "roles": res.get("roles"), "stages": _items(res.get("stages"))})
        if not d["stages"]:
            raise LLMError("模型没有给出阶段骨架")
        raw_stages = _items(res.get("stages"))
        seen = set()
        for i, s in enumerate(d["stages"]):
            raw = raw_stages[i] if i < len(raw_stages) else {}
            if s["id"] in seen:
                s["id"] = f"S{i + 1}_"
            seen.add(s["id"])
            s["outline"] = [str(x.get("name") if isinstance(x, dict) else x) for x in raw.get("outline") or []]
            s["refs"] = sources(raw.get("refs"))
        return {"process": d["process"], "roles": d["roles"], "stages": d["stages"]}, str(res.get("summary") or "")

    # ---------- 3. 逐阶段拆解 ----------
    def stage_ids(self, sk: dict | None = None) -> list[str]:
        return [s["id"] for s in (sk or self.draft["skeleton"])["stages"]]

    def decompose(self, sid: str, *, sk: dict | None = None, understanding: dict | None = None,
                  instruction: str = "", conf: dict | None = None, current: dict | None = None) -> tuple[dict, str]:
        sk = sk or self.draft["skeleton"]
        u = understanding or self.draft["understanding"]
        idx = self.stage_ids(sk).index(sid)
        stage = sk["stages"][idx]
        self.log(f"正在拆解阶段 {idx + 1}/{len(sk['stages'])}：{stage['name']['text']}")
        others = "\n".join(f"{s['id']} {s['name']['text']}：{'、'.join(s.get('outline') or [])}" for s in sk["stages"])
        roles = "\n".join(f"{r['id']} {r['name']}" for r in sk["roles"])
        user = (self._context() + f"业务理解：\n{_json(compact(u))}\n\n全部阶段：\n{others}\n\n角色：\n{roles}\n\n"
                f"本阶段：\n{_json(compact(stage))}\n\n编号起点：{(idx + 1) * 100}\n\n")
        system = prompts.STAGE_SYSTEM
        if instruction:
            system = prompts.correction_system(system)
            if current:
                user += f"本阶段当前拆解：\n{_json(compact(nest(current)))}\n\n"
            user += _request(instruction, conf)
        focus = dict(stage, current=current or {})
        res = _ask(self.client, system, user + "原始资料：\n\n" + self.material(focus, instruction))
        part = self._part(res, sid, sk, idx)
        return part, str(res.get("summary") or "")

    def _part(self, res: dict, sid: str, sk: dict, idx: int) -> dict:
        acts = []
        for i, a in enumerate(_items(res.get("activities"))):
            a = inherit(a)
            if a.get("kind") in ("start", "end"):
                continue
            a["id"] = str(a.get("id") or (idx + 1) * 100 + i * 10)
            a["stage"] = sid
            for sub in a["sub_activities"]:
                sub["stage"] = sid
            acts.append(a)
        if not acts:
            raise LLMError(f"模型没有为阶段 {sid} 拆出活动")
        d = self._fix({"roles": sk["roles"], "stages": sk["stages"], "activities": acts,
                       "relations": _items(res.get("relations")), "rules": res.get("rules"),
                       "variants": _items(res.get("variants")), "questions": _items(res.get("questions"))})
        role_ids = {r["id"] for r in sk["roles"]}
        for a in d["activities"]:
            if a["role"] and a["role"] not in role_ids:
                a["role"] = None
        ids = {a["id"] for a in d["activities"]}
        rels = [r for r in d["relations"] if r["from"] in ids and r["to"] in ids and r["from"] != r["to"]]
        variants = [dict(v, activities=[x for x in v["activities"] if x in ids]) for v in d["variants"]]
        return {"activities": d["activities"], "relations": rels, "rules": d["rules"],
                "variants": variants, "questions": d["questions"]}

    def assemble(self, parts: dict[str, dict] | None = None, *, sk: dict | None = None,
                 understanding: dict | None = None, confirmations: list[dict] | None = None) -> dict:
        sk = sk or self.draft["skeleton"]
        parts = parts if parts is not None else self.draft["parts"]
        u = understanding or self.draft["understanding"]
        acts, rels, rules, variants, questions = [], [], [], [], []
        taken: set[str] = {"START", "END"}
        for sid in self.stage_ids(sk):
            part = _unique(parts[sid], sid, taken)
            acts += part["activities"]
            rels += part["relations"]
            rules += part["rules"]
            variants += part["variants"]
            questions += part["questions"]
        base = {"process": sk["process"], "roles": sk["roles"], "stages": sk["stages"],
                "activities": acts, "relations": rels, "understanding": u}
        self.log("正在连接各阶段")
        user = (self._context() + f"业务理解：\n{_json(compact(u))}\n\n流程概述：\n{_json(compact(sk['process']))}\n\n"
                f"已拆解的流程：\n{outline(base)}\n\n已有的规则和问题：\n"
                f"{_json(compact({'rules': rules, 'variants': variants, 'questions': questions}))}\n\n"
                "原始资料：\n\n" + self.overview())
        res = _ask(self.client, prompts.ASSEMBLE_SYSTEM, user)
        raw = dict(base, rules=rules + to_claims(res.get("rules")),
                   variants=variants + _items(res.get("variants")),
                   conflicts=_items(res.get("conflicts")), cases=_items(res.get("cases")),
                   questions=_items(res.get("questions")) or questions)
        raw["relations"] = rels + _items(res.get("relations"))
        raw["activities"] = list(acts)
        _add_terminals(raw, res)
        return self.finish(raw, confirmations=confirmations)

    def finish(self, raw: dict, confirmations: list[dict] | None = None, meta: dict | None = None) -> dict:
        confs = confirmations if confirmations is not None else self.draft["confirmations"]
        meta = meta or {"version": 1, "created_at": now(), "source_dir": self.draft["source_dir"],
                        "change": "首次分析", "model": self.client.config.model, "warnings": self.draft["warnings"]}
        mq = self.draft.get("max_questions", MAX_QUESTIONS)
        d = finalize(raw, sources=self.draft["sources"], confirmations=copy.deepcopy(confs), meta=meta, max_questions=mq)
        tidy(d)
        d = finalize(d, sources=d["sources"], confirmations=d["confirmations"], meta=meta, max_questions=mq)
        return _repair(self.client, d, self.log, mq)

    # ---------- 4. 遗漏检查 ----------
    def coverage(self, d: dict) -> dict:
        chunks = _chunks(self.segments, context_chars())
        summary = outline(d)
        checked, omissions = 0, []
        stage_ids = {s["id"] for s in d["stages"]}
        by_name = {s["name"]["text"]: s["id"] for s in d["stages"]}
        for i, ch in enumerate(chunks, 1):
            self.log(f"正在对照原文检查遗漏 {i}/{len(chunks)}")
            res = _ask(self.client, prompts.COVERAGE_SYSTEM,
                       self._context() + f"当前流程：\n{summary}\n\n原始资料：\n\n{_fmt(ch)}")
            try:
                checked += int(res.get("checked") or 0)
            except (TypeError, ValueError):
                pass
            for it in _items(res.get("omissions")):
                content = to_claim(it.get("content"))
                if not content["sources"]:
                    content["sources"] = sources(it.get("sources"))
                    if not content["sources"]:
                        continue
                it = dict(it, content=content)
                st = it.get("stage")
                st = st if st in stage_ids else by_name.get(st)
                omissions.append(dict(it, id=f"M{len(omissions) + 1:02d}", stage=st, resolved=False))
        cov = normalize_coverage({"checked": checked, "omissions": omissions})
        cov = self._fix({"coverage": cov})["coverage"]
        cited = {(s["file"], s["location"]) for _, c in iter_claims(d) for s in c["sources"] if "file" in s}
        uncited = []
        for s in self.segments:
            key = (s.file, s.location)
            if key not in cited and len(s.text.strip()) > 40:
                cited.add(key)
                uncited.append({"file": s.file, "location": s.location})
        cov["uncited"] = uncited
        return cov

    # ---------- 局部修正 ----------
    def refine(self, d: dict, aid: str, instruction: str, conf: dict | None = None) -> tuple[dict | None, str]:
        d = copy.deepcopy(d)
        by_id = {a["id"]: a for a in d["activities"]}
        parent = by_id[aid]
        old = children_of(d).get(aid, [])
        stage = next((s for s in d["stages"] if s["id"] == parent["stage"]), {})
        roles = "\n".join(f"{r['id']} {r['name']}" for r in d["roles"])
        self.log(f"正在拆细活动 {aid} {parent['name']['text']}")
        user = (self._context() + f"业务理解：\n{_json(compact(d.get('understanding')))}\n\n角色：\n{roles}\n\n"
                f"所在阶段：\n{_json(compact(stage))}\n\n要拆细的活动：\n{_json(compact(parent))}\n\n")
        if old:
            user += f"现有子活动：\n{_json(compact([by_id[c] for c in old]))}\n\n"
        focus = {"a": parent, "s": stage, "refs": self._stage_refs(parent["stage"])}
        res = _ask(self.client, prompts.REFINE_SYSTEM,
                   user + _request(instruction, conf) + "原始资料：\n\n" + self.material(focus, instruction))
        summary = str(res.get("summary") or "")
        subs = [s for s in (res.get("sub_activities") or []) if isinstance(s, (dict, str))]
        if not subs:
            return None, summary or "资料中没有找到可以拆分的依据，请补充这个活动包含哪些步骤。"
        holder = inherit(dict(parent, sub_activities=subs))
        taken = {a["id"] for a in d["activities"] if a["id"] not in old} | {g["id"] for g in d["groups"]}
        rename = {}
        for i, s in enumerate(holder["sub_activities"], 1):
            orig = str(s.get("id") or f"{aid}.{i}")
            nid = orig if orig not in taken else f"{aid}.{i}"
            while nid in taken:
                nid += "_"
            taken.add(nid)
            rename[orig] = nid
            s.update(id=nid, stage=parent["stage"], parent=aid)
        parent["sub_mode"] = "parallel" if res.get("sub_mode") == "parallel" else "sequence"
        new = normalize({"roles": d["roles"], "stages": d["stages"], "activities": [parent] + holder["sub_activities"],
                         "relations": _items(res.get("relations"))})
        kids = new["activities"][1:]
        role_ids = {r["id"] for r in d["roles"]}
        for k in kids:
            if k["role"] not in role_ids:
                k["role"] = parent["role"]
        kid_ids = {k["id"] for k in kids}
        gone = set(old)
        rels = []
        for r in d["relations"]:
            if r["from"] in gone and r["to"] in gone:
                continue
            r = dict(r, **{"from": aid if r["from"] in gone else r["from"], "to": aid if r["to"] in gone else r["to"]})
            if r["from"] != r["to"]:
                rels.append(r)
        for r in new["relations"]:
            f, t = rename.get(r["from"], r["from"]), rename.get(r["to"], r["to"])
            if f in kid_ids and t in kid_ids and f != t:
                rels.append(dict(r, **{"from": f, "to": t}))
        acts = []
        for a in d["activities"]:
            if a["id"] in gone:
                continue
            acts.append(a)
            if a["id"] == aid:
                acts += kids
        d["activities"], d["relations"] = acts, rels
        for g in d["groups"]:
            if aid in g["members"]:
                g["members"] = [m for m in g["members"] if m != aid]
        for c in d["cases"]:
            c["path"] = [aid if x in gone else x for x in c["path"]]
        for v in d["variants"]:
            v["activities"] = [aid if x in gone else x for x in v["activities"]]
        return d, summary

    def _stage_refs(self, sid: str | None) -> list[dict]:
        sk = self.draft.get("skeleton") or {}
        return next((s.get("refs") or [] for s in sk.get("stages", []) if s["id"] == sid), [])

    def replace_stage(self, d: dict, sid: str, part: dict) -> dict:
        """用新的阶段拆解替换流程中的一个阶段，并接回跨阶段关系。"""
        d = copy.deepcopy(d)
        old = [a for a in d["activities"] if a["stage"] == sid and a["kind"] not in ("start", "end")]
        old_ids = {a["id"] for a in old}
        old_groups = [g for g in d["groups"] if g["members"] and set(g["members"]) <= old_ids]
        old_ids |= {g["id"] for g in old_groups}
        old_heads, old_tails = _ends(old, [r for r in d["relations"] if r["from"] in old_ids and r["to"] in old_ids],
                                     old_groups)
        keep = [a for a in d["activities"] if a["id"] not in old_ids]
        taken = {a["id"] for a in keep} | {g["id"] for g in d["groups"] if g["id"] not in old_ids}
        part = _unique(part, sid, taken)
        new_ids = {a["id"] for a in part["activities"]}
        new_heads, new_tails = _ends(part["activities"], part["relations"], [])
        by_name = {a["name"]["text"]: a["id"] for a in part["activities"]}
        old_name = {a["id"]: a["name"]["text"] for a in old}
        old_name.update({g["id"]: g["name"]["text"] for g in old_groups})

        def remap(x: str, entering: bool) -> str | None:
            if x not in old_ids:
                return x
            if x in new_ids and by_name.get(old_name.get(x)) in (x, None):
                return x
            if old_name.get(x) in by_name:
                return by_name[old_name[x]]
            cands = new_heads if entering else new_tails
            return cands[0] if cands else None

        rels = []
        for r in d["relations"]:
            f_in, t_in = r["from"] in old_ids, r["to"] in old_ids
            if f_in and t_in:
                continue
            if f_in or t_in:
                f, t = remap(r["from"], False), remap(r["to"], True)
                # 阶段首尾被延长时，把跨阶段的主线接到新的首尾
                if r["type"] in ("sequence", "join"):
                    if f_in and r["from"] in old_tails and f not in new_tails and new_tails:
                        f = new_tails[-1]
                    if t_in and r["to"] in old_heads and t not in new_heads and new_heads:
                        t = new_heads[0]
                r = dict(r, **{"from": f, "to": t})
                if not r["from"] or not r["to"]:
                    continue
            rels.append(r)
        d["activities"] = keep + part["activities"]
        d["groups"] = [g for g in d["groups"] if g["id"] not in old_ids]
        for g in d["groups"]:
            g["members"] = [m for m in g["members"] if m not in old_ids]
        d["relations"] = rels + part["relations"]
        d["rules"] += [c for c in part["rules"] if c["text"] not in {x["text"] for x in d["rules"]}]
        for v in d["variants"]:
            v["activities"] = [y for y in (remap(x, True) for x in v["activities"]) if y]
        d["variants"] += [v for v in part["variants"] if v["condition"] not in {x["condition"] for x in d["variants"]}]
        known_q = {q["question"] for q in d["questions"]}
        d["questions"] += [q for q in part["questions"] if q["question"] not in known_q]
        for c in d["cases"]:
            path = []
            for x in c["path"]:
                y = remap(x, True)
                if y and (not path or path[-1] != y):
                    path.append(y)
            c["path"] = path
        return d


def _request(instruction: str, conf: dict | None) -> str:
    tag = f"（确认编号 {conf['id']}）" if conf else ""
    return f"用户要求{tag}：{instruction}\n\n"


def nest(part: dict) -> dict:
    """把扁平的父子活动还原成嵌套形式，便于模型阅读。"""
    kids = children_of(part)
    by_id = {a["id"]: a for a in part["activities"]}
    child_ids = {c for cs in kids.values() for c in cs}
    acts = []
    for a in part["activities"]:
        if a["id"] in child_ids:
            continue
        a = dict(a)
        if a["id"] in kids:
            a["sub_activities"] = [by_id[c] for c in kids[a["id"]]]
        acts.append(a)
    return dict(part, activities=acts)


def stage_part(d: dict, sid: str) -> dict:
    acts = [copy.deepcopy(a) for a in d["activities"] if a["stage"] == sid and a["kind"] not in ("start", "end")]
    ids = {a["id"] for a in acts}
    rels = [copy.deepcopy(r) for r in d["relations"] if r["from"] in ids and r["to"] in ids]
    return {"activities": acts, "relations": rels, "rules": [], "variants": [], "questions": []}


def _unique(part: dict, sid: str, taken: set[str]) -> dict:
    part = copy.deepcopy(part)
    rename = {}
    for a in part["activities"]:
        nid = a["id"]
        if nid in taken:
            nid = f"{sid}-{a['id']}"
            while nid in taken:
                nid += "_"
            rename[a["id"]] = nid
        taken.add(nid)
        a["id"] = nid
    if rename:
        for a in part["activities"]:
            if a.get("parent") in rename:
                a["parent"] = rename[a["parent"]]
        for r in part["relations"]:
            r["from"], r["to"] = rename.get(r["from"], r["from"]), rename.get(r["to"], r["to"])
        for v in part["variants"]:
            v["activities"] = [rename.get(x, x) for x in v["activities"]]
    return part


def _ends(acts: list[dict], rels: list[dict], groups: list[dict]) -> tuple[list[str], list[str]]:
    owner = {m: g["id"] for g in groups for m in g["members"]}
    owner.update({a["id"]: a["parent"] for a in acts if a.get("parent")})
    nodes = []
    for a in acts:
        if a["kind"] in ("start", "end", "external"):
            continue
        n = owner.get(a["id"], a["id"])
        if n not in nodes:
            nodes.append(n)
    flow = [(owner.get(r["from"], r["from"]), owner.get(r["to"], r["to"])) for r in rels
            if r["type"] not in ("rework", "monitor", "call")]
    flow = [(f, t) for f, t in flow if f != t]
    ins, outs = {t for _, t in flow}, {f for f, _ in flow}
    heads = [n for n in nodes if n not in ins] or nodes[:1]
    tails = [n for n in nodes if n not in outs] or nodes[-1:]
    return heads, tails


def _add_terminals(raw: dict, res: dict) -> None:
    ids = {a["id"] for a in raw["activities"]}
    start = res.get("start") if isinstance(res.get("start"), dict) else {}
    targets = [str(x) for x in start.get("to") or [] if str(x) in ids]
    if targets:
        name = to_claim(start.get("name")) if start.get("name") else copy.deepcopy(raw["process"]["start"])
        raw["activities"].insert(0, {"id": "START", "name": name, "kind": "start"})
        for t in targets:
            raw["relations"].append({"from": "START", "to": t, "type": "sequence",
                                     "status": name["status"], "sources": name["sources"]})
    n = 0
    for e in _items(res.get("ends")):
        froms = [str(x) for x in e.get("from") or [] if str(x) in ids]
        if not froms:
            continue
        n += 1
        eid = "END" if n == 1 else f"END{n}"
        name = to_claim(e.get("name")) if e.get("name") else copy.deepcopy(raw["process"]["end"])
        raw["activities"].append({"id": eid, "name": name, "kind": "end"})
        cond = str(e.get("condition") or "")
        for f in froms:
            raw["relations"].append({"from": f, "to": eid, "type": "branch" if cond else "sequence",
                                     "condition": cond, "status": name["status"], "sources": name["sources"]})


def _rel(f: str, t: str, src: dict, note: str) -> dict:
    return {"id": "", "from": f, "to": t, "type": "sequence", "condition": "", "status": "inference",
            "sources": copy.deepcopy(src["sources"]), "note": note}


def tidy(d: dict) -> None:
    """清理无效引用，补上阶段之间缺失的连接，并修正案例路径。"""
    by_id = {a["id"]: a for a in d["activities"]}
    for a in d["activities"]:
        pid = a.get("parent")
        if pid and (pid not in by_id or pid == a["id"]):
            a["parent"] = None
        elif pid and by_id[pid].get("parent"):
            root, seen = pid, {a["id"]}
            while by_id.get(root, {}).get("parent") and root not in seen:
                seen.add(root)
                root = by_id[root]["parent"]
            a["parent"] = root if root in by_id and root != a["id"] else None
    parents = parent_map(d)
    kids = children_of(d)
    for g in d["groups"]:
        g["members"] = [m for m in g["members"] if m in by_id and m not in parents and m not in kids]
    d["groups"] = [g for g in d["groups"] if g["members"]]
    nodes = set(by_id) | {g["id"] for g in d["groups"]}

    rels, seen = [], set()
    for r in d["relations"]:
        f, t = r["from"], r["to"]
        if f not in nodes or t not in nodes or f == t:
            continue
        pf, pt = parents.get(f), parents.get(t)
        if (pf or pt) and pf != pt:
            f, t = pf or f, pt or t
            if f == t:
                continue
        key = (f, t, r["type"], r["condition"])
        if key in seen:
            continue
        seen.add(key)
        rels.append(dict(r, **{"from": f, "to": t}))
    d["relations"] = rels

    owner = {m: g["id"] for g in d["groups"] for m in g["members"]}
    owner.update(parents)

    def top(x):
        return owner.get(x, x)

    stages = [s for s in d["stages"] if any(a["stage"] == s["id"] for a in d["activities"])]
    spans = []
    for s in stages:
        acts = [a for a in d["activities"] if a["stage"] == s["id"] and a["kind"] not in ("start", "end")]
        ids = {a["id"] for a in acts} | {top(a["id"]) for a in acts}
        inner = [r for r in rels if r["from"] in ids and r["to"] in ids]
        heads, tails = _ends(acts, inner, d["groups"])
        spans.append((s, ids, heads, tails))
    for (s1, ids1, _, tails), (s2, ids2, heads, _) in zip(spans, spans[1:]):
        linked = any(r["from"] in ids1 and r["to"] in ids2 for r in rels)
        if not linked and tails and heads:
            rels.append(_rel(tails[0], heads[0], s2["name"], "按阶段顺序连接"))

    # 阶段内部没有入口的节点，接到前一个节点
    for s, ids, heads, tails in spans:
        incoming = {top(r["to"]) for r in rels if top(r["from"]) != top(r["to"])}
        order = []
        for a in d["activities"]:
            if a["id"] in ids and a["kind"] in ("task", "decision") and top(a["id"]) not in order:
                order.append(top(a["id"]))
        has_start = any(a["kind"] == "start" for a in d["activities"])
        for i, n in enumerate(order):
            if n in incoming:
                continue
            outs = [r for r in rels if top(r["from"]) == n]
            if outs and all(r["type"] == "monitor" for r in outs):
                continue
            if i > 0:
                rels.append(_rel(order[i - 1], n, s["name"], "按阶段内顺序连接"))
                incoming.add(n)
            elif has_start:
                start = next(a for a in d["activities"] if a["kind"] == "start")
                rels.append(_rel(start["id"], n, start["name"], "补充入口"))
                incoming.add(n)

    used = set()
    for i, r in enumerate(rels, 1):
        rid = r.get("id") or ""
        if not rid or rid in used:
            k = i
            while f"F{k:02d}" in used or any(x.get("id") == f"F{k:02d}" for x in rels[i:]):
                k += 1
            rid = f"F{k:02d}"
        r["id"] = rid
        used.add(rid)

    for v in d["variants"]:
        v["activities"] = list(dict.fromkeys(x for x in v["activities"] if x in nodes))
    rules, texts = [], set()
    for c in d["rules"]:
        if c["text"] not in texts:
            texts.add(c["text"])
            rules.append(c)
    d["rules"] = rules
    _fix_cases(d, owner)


def _fix_cases(d: dict, owner: dict[str, str]) -> None:
    succ = defaultdict(list)
    for r in d["relations"]:
        f, t = owner.get(r["from"], r["from"]), owner.get(r["to"], r["to"])
        if f != t:
            succ[f].append(t)
    nodes = {a["id"] for a in d["activities"]} | {g["id"] for g in d["groups"]}

    def between(a, b):
        prev, queue = {a: None}, [a]
        while queue:
            n = queue.pop(0)
            if n == b:
                path = []
                while n != a:
                    path.append(n)
                    n = prev[n]
                return path[::-1]
            for m in succ[n]:
                if m not in prev:
                    prev[m] = n
                    queue.append(m)
        return None

    cases = []
    for c in d["cases"]:
        path = [owner.get(x, x) for x in c["path"] if x in nodes]
        fixed = path[:1]
        for x in path[1:]:
            if x == fixed[-1]:
                continue
            hop = between(fixed[-1], x)
            if hop is None:
                fixed = []
                break
            fixed += hop
        if len(fixed) >= 2:
            cases.append(dict(c, path=fixed))
    if not cases:
        start = next((a["id"] for a in d["activities"] if a["kind"] == "start"), None)
        ends = [a["id"] for a in d["activities"] if a["kind"] == "end"]
        if start and ends:
            hop = between(start, ends[0])
            if hop:
                cases.append({"name": "主流程", "origin": "derived", "path": [start] + hop,
                              "expected": copy.deepcopy(d["process"]["end"])})
    d["cases"] = cases


def outline(d: dict) -> str:
    """流程的文字概要，供模型和用户阅读。"""
    roles = {r["id"]: r["name"] for r in d["roles"]}
    kids, parents = children_of(d), parent_map(d)
    by_id = {a["id"]: a for a in d["activities"]}
    lines = []

    def line(a, indent):
        role = roles.get(a["role"], "未指定角色")
        kind = {"decision": "［判断］", "external": "［外部］", "start": "［开始］", "end": "［结束］"}.get(a["kind"], "")
        desc = a["description"]["text"]
        docs = "、".join(x["text"] for x in a["deliverables"])
        s = f"{indent}{a['id']} {kind}{a['name']['text']}（{role}）"
        if desc:
            s += f"：{desc}"
        if docs:
            s += f"；交付件：{docs}"
        lines.append(s)

    stage_ids = {s["id"] for s in d["stages"]}
    for s in d["stages"]:
        lines.append(f"\n【{s['id']} {s['name']['text']}】{s['goal']['text']}")
        for a in d["activities"]:
            if a["stage"] == s["id"] and a["id"] not in parents:
                line(a, "  ")
                for c in kids.get(a["id"], []):
                    line(by_id[c], "      └ ")
    rest = [a for a in d["activities"] if a["stage"] not in stage_ids and a["id"] not in parents]
    if rest:
        lines.append("\n【其他节点】")
        for a in rest:
            line(a, "  ")
            for c in kids.get(a["id"], []):
                line(by_id[c], "      └ ")
    if d["relations"]:
        lines.append("\n关系：")
        for r in d["relations"]:
            cond = f"（{r['condition']}）" if r["condition"] else ""
            lines.append(f"  {r['from']} → {r['to']} [{r['type']}]{cond}")
    for c in d.get("rules") or []:
        lines.append(f"规则：{c['text']}")
    for v in d.get("variants") or []:
        lines.append(f"特例（{v['condition']}）：{v['requirement']['text']}")
    return "\n".join(lines).strip()


def fill_omissions(p: Pipeline, d: dict, instruction: str = "", conf: dict | None = None) -> tuple[dict, str]:
    cov = copy.deepcopy(d.get("coverage") or {"checked": 0, "omissions": [], "uncited": []})
    todo = [o for o in cov["omissions"] if not o["resolved"]]
    if not todo:
        return d, "没有需要补充的遗漏事项。"
    sk = skeleton_of(d, p.draft.get("skeleton"))
    default = sk["stages"][0]["id"]
    grouped: dict[str, list[dict]] = defaultdict(list)
    for o in todo:
        grouped[o["stage"] or default].append(o)
    notes = []
    for sid, items in grouped.items():
        text = "\n".join(f"- {o['content']['text']}。建议：{o['suggestion']}" for o in items)
        req = f"请把以下遗漏的业务事项补进本阶段，保留已有内容：\n{text}" + (f"\n用户补充：{instruction}" if instruction else "")
        part, summary = p.decompose(sid, sk=sk, understanding=d.get("understanding"), instruction=req, conf=conf,
                                    current=stage_part(d, sid))
        d = p.replace_stage(d, sid, part)
        for o in items:
            o["resolved"] = True
        notes.append(summary or f"已补充阶段 {sid} 的 {len(items)} 项遗漏")
    d["coverage"] = cov
    return d, "\n".join(notes)


def skeleton_of(d: dict, sk: dict | None = None) -> dict:
    old = {s["id"]: s for s in (sk or {}).get("stages", [])}
    stages = []
    for s in d["stages"]:
        o = old.get(s["id"], {})
        acts = [a["name"]["text"] for a in d["activities"] if a["stage"] == s["id"] and not a.get("parent")]
        stages.append(dict(copy.deepcopy(s), outline=acts or o.get("outline", []), refs=o.get("refs", [])))
    return {"process": copy.deepcopy(d["process"]), "roles": copy.deepcopy(d["roles"]), "stages": stages}


def run(client: LLMClient, corpus: Corpus, *, log: Log = print, max_images: int = 12,
        max_questions: int = MAX_QUESTIONS, hint: str = "") -> dict:
    p = Pipeline.start(client, corpus, log=log, max_images=max_images, max_questions=max_questions, hint=hint)
    p.draft["understanding"], _ = p.understand()
    p.draft["skeleton"], _ = p.skeleton()
    for sid in p.stage_ids():
        p.draft["parts"][sid], _ = p.decompose(sid)
    d = p.assemble()
    d["coverage"] = p.coverage(d)
    if d["coverage"]["omissions"]:
        log(f"发现 {len(d['coverage']['omissions'])} 项可能遗漏，正在补充")
        try:
            filled, _ = fill_omissions(p, d)
            d = p.finish(filled)
        except LLMError as exc:
            log(f"补充遗漏失败：{exc}")
    return d
