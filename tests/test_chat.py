import json

import pytest
from sample import FILE, SOURCES, act, rel, sample
from staged import Model
from test_ingest import make_pdf

from bizflow import prompts
from bizflow.analyze import finalize
from bizflow.chat import SESSION, open_session, run_chat
from bizflow.cli import main
from bizflow.ingest import Segment
from bizflow.layout import build_layout
from bizflow.llm import LLMClient, LLMConfig, LLMError
from bizflow.model import children_of, normalize
from bizflow.output import FILES, load_definition, write_outputs
from bizflow.pipeline import select_segments
from bizflow.validate import replay, validate


@pytest.fixture
def env(tmp_path, fake_llm):
    src = tmp_path / "资料"
    src.mkdir()
    make_pdf(src / FILE)
    model = Model()
    fake_llm.handler = model
    return src, tmp_path / "out", model


def chat(src, out, replies, **kw):
    said = []
    s = open_session(LLMClient(LLMConfig.from_env()), src, out, say=said.append, log=lambda m: None, **kw)
    it = iter(replies)

    def read(_):
        try:
            return next(it)
        except StopIteration:
            raise EOFError

    run_chat(s, read)
    return s, "\n".join(said)


def test_staged_analyze(env):
    src, out, model = env
    assert main(["analyze", str(src), "-o", str(out)]) == 0
    systems = [s for s, _ in model.calls]
    assert systems[0] == prompts.UNDERSTAND_SYSTEM
    assert systems[1] == prompts.SKELETON_SYSTEM
    assert systems.count(prompts.STAGE_SYSTEM) == 3
    assert prompts.COVERAGE_SYSTEM in systems
    assert prompts.REPAIR_SYSTEM not in systems
    d = load_definition(out)
    assert d["understanding"]["essence"]["text"]
    assert children_of(d)["040"] == ["040.1", "040.2"]
    sub = next(a for a in d["activities"] if a["id"] == "040.1")
    assert sub["stage"] == "S2" and sub["description"]["sources"]
    assert d["coverage"]["omissions"][0]["resolved"]
    assert any(a["id"] == "070" for a in d["activities"])
    assert not validate(d).errors
    doc = (out / FILES["doc"]).read_text(encoding="utf-8")
    assert "子活动（属于 040）" in doc and "业务理解" in doc and "资料覆盖检查" in doc
    assert main(["check", str(out)]) == 0


def test_chat_flow_resume_and_reopen(env):
    src, out, model = env
    s, said = chat(src, out, ["确认"])
    assert s.step == "skeleton"
    assert "理解业务本质" in said and "划分阶段骨架" in said
    assert not (out / FILES["definition"]).exists()

    n = len(model.calls)
    s, said = chat(src, out, ["继续", "继续"])
    assert "继续之前的会话" in said
    assert s.step == "coverage"
    assert model.calls[n][0] == prompts.STAGE_SYSTEM
    assert "入库后通知申请人" in said

    s, said = chat(src, out, ["确认", "退出"])
    assert s.step == "done"
    assert load_definition(out)["meta"]["version"] == 1

    s, said = chat(src, out, ["把050拆细", "确认", "退出"])
    d = load_definition(out)
    assert d["meta"]["version"] == 2
    assert children_of(d)["050"] == ["050.1", "050.2"]
    assert d["confirmations"][-1]["answer"] == "把050拆细"
    assert d["confirmations"][-1]["version"] == 2
    refine_call = next(u for sys_, u in model.calls if sys_ == prompts.REFINE_SYSTEM)
    assert "第二页内容" in refine_call


def test_proposal_needs_confirmation(env):
    src, out, model = env
    s, said = chat(src, out, ["这项业务的核心是控制成本"])
    assert "拟改内容（尚未写入）" in said
    assert s.draft["understanding"]["essence"]["text"] == "保证采购需求真实合理并按需到货"
    assert s.state["pending"]

    s, said = chat(src, out, ["取消"])
    assert s.state["pending"] is None and not s.draft["confirmations"]

    s, said = chat(src, out, ["这项业务的核心是控制成本", "确认"])
    assert s.step == "understanding"
    assert s.draft["understanding"]["essence"]["text"] == "以合理成本及时获得合格物资"
    assert len(s.draft["confirmations"]) == 1


def test_stage_edits(env):
    src, out, model = env
    model.intents["把S2和S3合并"] = {"action": "skeleton"}
    model.intents["为什么要审批？"] = {"action": "answer"}
    model.intents["Q01: 由仓库确定"] = {"action": "edit"}
    s, said = chat(src, out, ["确认", "确认", "重新理解S1", "确认", "为什么要审批？", "Q01: 由仓库确定", "确认"])
    d = s.draft["definition"]
    assert next(a for a in d["activities"] if a["id"] == "010")["description"]["text"] == "重新理解后的工作内容"
    assert "因为管理办法第1页有规定。" in said
    assert d["questions"] == []
    assert s.draft["confirmations"][-1]["question_id"] == "Q01"
    assert d["understanding"]

    s, said = chat(src, out, ["确认", "补充遗漏", "确认", "把S2和S3合并", "确认", "确认"])
    d = load_definition(out)
    assert [x["id"] for x in d["stages"]] == ["S1", "S2"]
    assert not validate(d).errors


def test_interrupted_stage_resumes(env):
    src, out, model = env
    s, _ = chat(src, out, ["确认"])
    original = s.p.decompose

    def flaky(sid, **kw):
        if sid == "S2":
            raise LLMError("超时")
        return original(sid, **kw)

    s.p.decompose = flaky
    with pytest.raises(LLMError):
        s.handle("确认")
    state = json.loads((out / SESSION).read_text(encoding="utf-8"))
    assert list(state["draft"]["parts"]) == ["S1"]
    n = len(model.calls)
    s, _ = chat(src, out, [])
    assert [x for x, _ in model.calls[n:]].count(prompts.STAGE_SYSTEM) == 2
    assert s.draft["definition"]


def test_chat_adopts_existing_output(env):
    src, out, model = env
    d = finalize(sample(), sources=SOURCES, confirmations=[], meta={"version": 1, "source_dir": str(src)})
    write_outputs(d, out)
    s, said = chat(src, out, ["把010拆细", "确认"])
    assert "已载入现有的流程结果" in said
    assert load_definition(out)["meta"]["version"] == 2
    assert main(["check", str(out)]) == 0


def test_cli_chat(env, monkeypatch, capsys):
    src, out, _ = env
    replies = iter(["帮助", "退出"])
    monkeypatch.setattr("builtins.input", lambda _="": next(replies))
    assert main(["chat", str(src), "-o", str(out)]) == 0
    assert "会话进度已保存" in capsys.readouterr().out


def test_sub_activity_model_and_layout(tmp_path):
    raw = sample()
    raw["activities"] += [dict(act("040.1", "签订合同", "R3", "S2"), parent="040"),
                          dict(act("040.2", "财务复核", "R4", "S2"), parent="040")]
    raw["relations"].append(rel(20, "040.1", "040.2"))
    d = finalize(raw, sources=SOURCES, confirmations=[], meta={"version": 1})
    assert not validate(d).errors
    assert replay(d, {"name": "x", "origin": "source", "path": ["G1", "040.1", "040.2", "050"]})["passed"]
    shapes = {s.id: s for s in build_layout(d).shapes}
    assert shapes["n_040"].kind == "frame"
    assert shapes["n_040.2"].x > shapes["n_040.1"].x
    rep = write_outputs(d, tmp_path)
    assert not rep.errors

    bad = normalize(dict(raw, activities=raw["activities"] + [dict(act("x", "坏", "R3", "S2"), parent="nope")]))
    bad["sources"] = SOURCES
    assert any("父活动" in i.message for i in validate(bad).errors)


def test_select_segments_prefers_refs():
    segs = [Segment("a.pdf", f"第{i}页", "无关内容" * 100) for i in range(10)]
    segs[7] = Segment("a.pdf", "第7页", "验收标准" * 100)
    picked = select_segments(segs, [{"file": "a.pdf", "location": "第3页"}], "验收标准", budget=1300)
    locs = [s.location for s in picked]
    assert "第3页" in locs
    assert select_segments(segs[:2], [], "", budget=5000) == segs[:2]
