import json

import httpx
from sample import FILE, SOURCES, sample
from staged import definition

from bizflow.analyze import finalize
from bizflow.compact import Refs, apply_patch, expand_definition, patch_templates, shrink
from bizflow.ingest import Segment
from bizflow.llm import LLMClient, LLMConfig
from bizflow.model import normalize_template
from bizflow.pipeline import tidy
from bizflow.validate import validate

REFS = Refs([Segment(FILE, "第1页", "采购申请"), Segment(FILE, "第2页", "验收入库")])


def test_expand_compact_definition():
    raw = definition()
    raw["stages"][2]["src"] = "M2"
    raw["stages"][2]["exit_criteria"] = [{"text": "验收标准待定", "status": "missing"}]
    d = finalize(expand_definition(raw, REFS), sources=SOURCES, confirmations=[], meta={"version": 1})
    tidy(d)
    assert not validate(d).errors
    act = next(a for a in d["activities"] if a["id"] == "050")
    assert act["name"]["sources"] == [{"file": FILE, "location": "第2页"}]
    assert d["stages"][2]["exit_criteria"][0]["status"] == "missing"
    assert d["stages"][1]["outputs"][0]["text"] == "采购订单"
    assert shrink(act, REFS)["src"] == ["M2"]


def test_missing_sources_fall_back():
    raw = definition()
    raw.pop("src")
    for s in raw["stages"]:
        s.pop("src")
    d = finalize(expand_definition(raw, REFS), sources=SOURCES, confirmations=[], meta={"version": 1})
    assert not [e for e in validate(d).errors if e.criterion == "credibility"]


def test_patch_changes_only_named_fields():
    d = finalize(sample(), sources=SOURCES, confirmations=[], meta={"version": 1})
    new = apply_patch(d, {
        "stages": [{"id": "S1", "exit_criteria": ["部门负责人审批通过", "预算已确认"]}],
        "activities": [{"id": "045", "name": "签订合同", "role": "R3"}],
        "relations": [{"from": "040", "to": "045"}, {"from": "045", "to": "050"}],
        "remove": {"activities": ["060"], "relations": [["040", "050"]]},
    }, REFS, "C01", stage="S2")
    s1 = new["stages"][0]
    assert s1["goal"] == d["stages"][0]["goal"]
    assert s1["exit_criteria"][0]["status"] == "fact" and s1["exit_criteria"][1]["status"] == "confirmed"
    added = next(a for a in new["activities"] if a["id"] == "045")
    assert added["stage"] == "S2"
    edges = {(r["from"], r["to"]) for r in new["relations"]}
    assert ("050", "END") in edges and ("040", "050") not in edges and ("045", "050") in edges


def test_patch_templates():
    items = [normalize_template({"id": "T01", "name": "甲"}), normalize_template({"id": "T02", "name": "乙"})]
    out = patch_templates(items, {"templates": [{"id": "T01", "purpose": "新用途"}, {"name": "丙"}], "remove": ["T02"]})
    assert [(t["id"], t["name"]) for t in out] == [("T01", "甲"), ("T02", "丙")]
    assert out[0]["purpose"] == "新用途"


def test_effort_and_streaming():
    cfg = LLMConfig("k", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-4-neon", "gemini-4-neon")
    assert cfg.effort(cfg.model) == "medium" and cfg.effort(cfg.model, light=True) == "low"
    assert LLMConfig("k", "http://x", "gpt-4o", "gpt-4o").effort("gpt-4o") is None

    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        chunks = [{"choices": [{"delta": {"content": '{"a": '}}]},
                  {"choices": [{"delta": {"content": "1}"}, "finish_reason": "stop"}]}]
        body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    client = LLMClient(cfg, transport=httpx.MockTransport(handler))
    assert client.chat_json([{"role": "user", "content": "x"}], fast=True) == {"a": 1}
    assert seen[0]["stream"] and seen[0]["reasoning_effort"] == "low"

