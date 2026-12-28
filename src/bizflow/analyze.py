"""调用大模型生成和修订流程定义。"""

from __future__ import annotations

import copy
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable

from . import prompts
from .ingest import Corpus, Segment
from .llm import LLMClient, LLMError, image_part
from .model import MAX_QUESTIONS, ensure_terminals, iter_claims, limit_questions, normalize
from .validate import validate

Log = Callable[[str], None]
CHUNK_CHARS = 60000


def _fmt(segments: list[Segment]) -> str:
    return "\n\n".join(f"### 文件：{s.file}｜位置：{s.location}\n{s.text}" for s in segments if s.text.strip())


def describe_pictures(client: LLMClient, corpus: Corpus, limit: int, log: Log) -> list[Segment]:
    if not client.config.vision or not corpus.pictures:
        return []
    pics = corpus.pictures
    # 独立图片优先，其次是疑似流程图页面
    pics = sorted(pics, key=lambda p: 0 if p.reason == "图片资料" else 1 if "流程图" in p.reason else 2)[:limit]
    if not pics:
        return []
    log(f"正在识别 {len(pics)} 张图片")

    def one(p):
        try:
            return client.chat([{"role": "user", "content": [
                {"type": "text", "text": prompts.VISION_PROMPT}, image_part(p.png)]}], vision=True), None
        except LLMError as exc:
            return "", exc

    with ThreadPoolExecutor(max_workers=min(client.config.concurrency, len(pics))) as pool:
        results = list(pool.map(one, pics))
    out = []
    for p, (text, exc) in zip(pics, results):
        if exc:
            corpus.warnings.append(f"图片识别失败 {p.file} {p.location}：{exc}")
        elif text.strip() and not text.strip().startswith("无关"):
            out.append(Segment(p.file, p.location, "【图片识别结果】\n" + text.strip()))
    return out


def _chunks(segments: list[Segment], size: int) -> list[list[Segment]]:
    chunks, cur, n = [], [], 0
    for s in segments:
        if cur and n + len(s.text) > size:
            chunks.append(cur)
            cur, n = [], 0
        cur.append(s)
        n += len(s.text)
    if cur:
        chunks.append(cur)
    return chunks


def gather_material(client: LLMClient, segments: list[Segment], log: Log, limit: int = CHUNK_CHARS) -> str:
    text = _fmt(segments)
    if len(text) <= limit:
        return text
    chunks = _chunks(segments, limit // 2)
    log(f"资料较长，分 {len(chunks)} 段提取证据")

    def one(ch):
        res = client.chat_json([{"role": "system", "content": prompts.EVIDENCE_SYSTEM},
                                {"role": "user", "content": _fmt(ch)}], fast=True)
        return res.get("evidence") or []

    with ThreadPoolExecutor(max_workers=min(client.config.concurrency, len(chunks))) as pool:
        evidence = [e for part in pool.map(one, chunks) for e in part]
    return "\n".join(f"### 文件：{e.get('file')}｜位置：{e.get('location')}\n{e.get('content')}" for e in evidence)


def _fix_sources(d: dict) -> None:
    """把模型写得不规范的文件名和位置尽量对应回实际资料。"""
    files = {s["file"]: s.get("locations") or [] for s in d["sources"]}
    for _, c in iter_claims(d):
        for s in c["sources"]:
            if "file" not in s:
                continue
            f = s["file"]
            if f not in files:
                hits = [k for k in files if k.endswith(f) or f.endswith(k) or k.rsplit(".", 1)[0] == f]
                if len(hits) == 1:
                    s["file"] = f = hits[0]
            locs = files.get(f)
            if locs and s["location"] not in locs:
                m = re.search(r"\d+", s["location"])
                if m:
                    cand = [l for l in locs if re.search(rf"(?<!\d){m.group()}(?!\d)", l)]
                    if len(cand) == 1:
                        s["location"] = cand[0]
                elif len(locs) == 1:
                    s["location"] = locs[0]


def finalize(raw: dict, *, sources: list[dict], confirmations: list[dict], meta: dict,
             max_questions: int = MAX_QUESTIONS) -> dict:
    d = normalize(raw)
    d["sources"] = sources
    d["confirmations"] = confirmations
    d["meta"] = meta
    _fix_sources(d)
    ensure_terminals(d)
    limit_questions(d, max_questions)
    return d


def keep_extras(old: dict, raw: dict) -> dict:
    """模型重写流程定义时，保留业务理解、覆盖检查和父子关系。"""
    raw = dict(raw)
    for k in ("understanding", "coverage", "suggestions", "subprocesses", "templates"):
        if old.get(k) and not raw.get(k):
            raw[k] = copy.deepcopy(old[k])
    if isinstance(raw.get("activities"), list):
        subs = {a["id"]: a["subprocess"] for a in old["activities"] if a.get("subprocess")}
        raw["activities"] = [dict(a, subprocess=subs[str(a.get("id"))])
                             if isinstance(a, dict) and "subprocess" not in a and str(a.get("id")) in subs else a
                             for a in raw["activities"]]
    parents = {a["id"]: a.get("parent") for a in old["activities"] if a.get("parent")}
    acts = raw.get("activities")
    if parents and isinstance(acts, list):
        ids = {str(a.get("id")) for a in acts if isinstance(a, dict)}
        raw["activities"] = [dict(a, parent=parents[str(a.get("id"))])
                             if isinstance(a, dict) and "parent" not in a and parents.get(str(a.get("id"))) in ids
                             else a for a in acts]
    return raw


def _repair(client: LLMClient, d: dict, log: Log, max_questions: int, rounds: int = 2) -> dict:
    for i in range(rounds):
        rep = validate(d)
        if not rep.errors:
            return d
        log(f"校验发现 {len(rep.errors)} 个错误，请模型修正（第 {i + 1} 次）")
        errs = "\n".join(f"- {e.message}" for e in rep.errors[:40])
        body = {k: v for k, v in d.items() if k not in ("meta",)}
        try:
            raw = client.chat_json([{"role": "system", "content": prompts.REPAIR_SYSTEM},
                                    {"role": "user", "content": f"错误：\n{errs}\n\n流程定义：\n{json.dumps(body, ensure_ascii=False)}"}])
        except LLMError as exc:
            log(f"自动修正失败：{exc}")
            return d
        raw = keep_extras(d, raw)
        fixed = finalize(raw, sources=d["sources"], confirmations=d["confirmations"], meta=d["meta"],
                         max_questions=max_questions)
        if len(validate(fixed).errors) > len(rep.errors):
            return d
        d = fixed
    return d


def analyze(client: LLMClient, corpus: Corpus, *, log: Log = print, max_images: int = 12,
            max_questions: int = MAX_QUESTIONS, hint: str = "") -> dict:
    segments = list(corpus.segments) + describe_pictures(client, corpus, max_images, log)
    material = gather_material(client, segments, log)
    if not material.strip():
        raise LLMError("没有从资料中读到任何内容。如果资料是图片，请确认模型支持图片识别。")
    log("正在分析业务流程")
    user = (f"用户补充说明：{hint}\n\n" if hint else "") + "以下是业务资料：\n\n" + material
    raw = client.chat_json([{"role": "system", "content": prompts.ANALYSIS_SYSTEM},
                            {"role": "user", "content": user}])
    locs = corpus.locations()
    sources = [{"file": doc.file, "kind": doc.kind, "units": doc.units,
                "locations": sorted(locs[doc.file])} for doc in corpus.documents]
    meta = {"version": 1, "created_at": now(), "source_dir": str(corpus.root), "change": "首次分析",
            "model": client.config.model, "warnings": corpus.warnings}
    d = finalize(raw, sources=sources, confirmations=[], meta=meta, max_questions=max_questions)
    return _repair(client, d, log, max_questions)


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_reply(reply: str, questions: list[dict]) -> list[tuple[str | None, str]]:
    """把答复拆成 (问题编号, 答复内容)。支持 “Q01: ...” 或 “1. ...” 的写法。"""
    qmap = {q["id"]: q for q in questions}
    matches = list(re.finditer(r"(?m)^\s*(Q\d+)\s*[:：.、]?\s*", reply))
    if not matches:
        matches = list(re.finditer(r"(?m)^\s*(\d{1,2})[.、:：]\s*", reply))
        nums = [int(m.group(1)) for m in matches]
        if nums != sorted(set(nums)) or any(f"Q{n:02d}" not in qmap for n in nums):
            matches = []
    if not matches:
        return [(None, reply.strip())]
    parts = []
    head = reply[:matches[0].start()].strip()
    if head:
        parts.append((None, head))
    for i, m in enumerate(matches):
        tag = m.group(1)
        qid = tag if tag.startswith("Q") else f"Q{int(tag):02d}"
        end = matches[i + 1].start() if i + 1 < len(matches) else len(reply)
        body = reply[m.end():end].strip()
        if body:
            parts.append((qid if qid in qmap else None, body))
    return parts


def revise(client: LLMClient, current: dict, reply: str, *, log: Log = print, author: str = "用户",
           max_questions: int = MAX_QUESTIONS, material: str = "") -> dict:
    if not reply.strip():
        raise ValueError("答复内容为空")
    qmap = {q["id"]: q for q in current["questions"]}
    version = int(current["meta"].get("version", 1)) + 1
    confirmations = copy.deepcopy(current["confirmations"])
    new = []
    for qid, answer in parse_reply(reply, current["questions"]):
        c = {"id": f"C{len(confirmations) + 1:02d}", "question_id": qid,
             "question": qmap[qid]["question"] if qid else "", "answer": answer,
             "author": author, "at": now(), "version": version}
        confirmations.append(c)
        new.append(c)
    log(f"记录 {len(new)} 条人工确认，正在修订流程")
    body = {k: v for k, v in current.items() if k not in ("meta", "sources")}
    user = ("当前流程定义：\n" + json.dumps(body, ensure_ascii=False) +
            "\n\n本次新增的人工确认：\n" + json.dumps(new, ensure_ascii=False, indent=1))
    if material:
        user += "\n\n原始资料：\n" + material
    raw = client.chat_json([{"role": "system", "content": prompts.REVISE_SYSTEM}, {"role": "user", "content": user}])
    meta = dict(current["meta"], version=version, created_at=now(),
                change="根据人工确认 " + "、".join(c["id"] for c in new) + " 修订", model=client.config.model)
    raw = keep_extras(current, raw)
    d = finalize(raw, sources=current["sources"], confirmations=confirmations, meta=meta, max_questions=max_questions)
    d = _repair(client, d, log, max_questions)
    used = {s.get("confirmation") for _, c in iter_claims(d) for s in c["sources"]}
    used |= {c.get("resolved_by") for c in d["conflicts"]}
    unused = [c["id"] for c in new if c["id"] not in used]
    if unused:
        d["meta"]["unapplied_confirmations"] = unused
        log("注意：以下确认没有体现在流程定义中：" + "、".join(unused))
    else:
        d["meta"].pop("unapplied_confirmations", None)
    return d
