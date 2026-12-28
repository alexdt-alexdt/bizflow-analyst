from sample import SOURCES, c, sample

from bizflow.analyze import finalize, parse_reply
from bizflow.model import normalize
from bizflow.validate import replay, validate


def build(raw=None):
    return finalize(raw or sample(), sources=SOURCES, confirmations=[], meta={"version": 1})


def test_sample_is_valid():
    d = build()
    rep = validate(d)
    assert not rep.errors
    assert rep.replays[0]["passed"]


def test_questions_are_limited_to_skeleton():
    raw = sample()
    raw["questions"] += [dict(raw["questions"][0], id=f"X{i}", question=f"问题{i}") for i in range(8)]
    d = build(raw)
    assert len(d["questions"]) == 5
    assert all(q["impact"] == "skeleton" for q in d["questions"])
    assert [q["id"] for q in d["questions"]] == ["Q01", "Q02", "Q03", "Q04", "Q05"]


def test_normalize_accepts_loose_input():
    d = normalize({"process": {"name": "流程"}, "roles": [{"id": "R1", "name": "申请人"}],
                   "activities": [{"id": "010", "name": {"text": "申请", "status": "事实", "sources": [{"file": "a.pdf", "page": 2}]},
                                   "role": "申请人"}]})
    a = d["activities"][0]
    assert a["role"] == "R1"
    assert a["name"]["status"] == "fact"
    assert a["name"]["sources"] == [{"file": "a.pdf", "location": "第2页"}]
    assert d["process"]["name"]["status"] == "inference"


def test_terminals_are_added():
    raw = sample()
    raw["activities"] = [a for a in raw["activities"] if a["kind"] not in ("start", "end")]
    raw["relations"] = [r for r in raw["relations"] if r["from"] != "START" and r["to"] != "END"]
    d = build(raw)
    kinds = {a["kind"] for a in d["activities"]}
    assert {"start", "end"} <= kinds


def test_detects_problems():
    raw = sample()
    raw["relations"].append({"id": "F99", "from": "010", "to": "999", "status": "fact", "sources": []})
    raw["activities"][1]["description"] = {"text": "无出处", "status": "fact"}
    raw["cases"][0]["path"] = ["START", "060"]
    raw["variants"][0]["activities"] = ["nope"]
    raw["process"]["purpose"] = c("")
    rep = validate(build(raw))
    crit = {i.criterion for i in rep.errors}
    assert {"logic", "credibility", "correctness", "abstraction", "completeness"} <= crit


def test_replay_through_group_member():
    d = build()
    assert replay(d, {"name": "x", "origin": "source", "path": ["020", "030-1", "040"]})["passed"]


def test_parse_reply():
    qs = [{"id": "Q01"}, {"id": "Q02"}]
    assert parse_reply("Q01: 是\nQ02: 否", qs) == [("Q01", "是"), ("Q02", "否")]
    assert parse_reply("1. 是\n2. 否", qs) == [("Q01", "是"), ("Q02", "否")]
    assert parse_reply("整体说明", qs) == [(None, "整体说明")]
