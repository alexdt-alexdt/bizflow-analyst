import zipfile

import openpyxl
import pytest
from sample import FILE, SOURCES, act, rel, sample
from staged import TEMPLATE, Model
from test_ingest import make_pdf

from bizflow import prompts
from bizflow.analyze import finalize
from bizflow.chat import PACKAGE, open_session, run_chat
from bizflow.cli import main
from bizflow.ingest import Segment
from bizflow.layout import build_layout
from bizflow.llm import LLMClient, LLMConfig, LLMError
from bizflow.model import children_of, normalize, normalize_template
from bizflow.output import ACCEPTANCE, FILES, load_definition, write_outputs
from bizflow.pipeline import select_segments
from bizflow.templates import write_templates
from bizflow.validate import acceptance, replay, validate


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
    it = iter(replies)

    def read(_):
        try:
            return next(it)
        except StopIteration:
            raise EOFError

    s = open_session(LLMClient(LLMConfig.from_env()), src, out, say=said.append, log=lambda m: None, read=read, **kw)
    if s:
        run_chat(s, read)
    return s, "\n".join(said)


def test_analyze_defines_main_activities(env):
    src, out, model = env
    assert main(["analyze", str(src), "-o", str(out)]) == 0
    assert [s for s, _ in model.calls] == [prompts.UNDERSTAND_SYSTEM, prompts.DEFINE_SYSTEM]
    d = load_definition(out)
    assert not children_of(d)
    assert d["stages"][0]["deliverables"][0]["sources"]
    assert not validate(d).errors
    doc = (out / FILES["doc"]).read_text(encoding="utf-8")
    for h in ("## 1. 概述", "## 3. 术语", "## 6. 流程图", "## 7. 流程说明", "## 8. 相关文件", "(flowchart.png)"):
        assert h in doc
    assert (out / ACCEPTANCE).exists()
    assert main(["check", str(out)]) == 0


def test_full_session(env):
    src, out, model = env
    s, said = chat(src, out, ["核心是控制成本，A01 同意"])
    assert s.step == "understanding"
    assert "小额采购可以简化审批" in said and "明白，已更新理解。" in said
    u = s.draft["understanding"]
    assert u["essence"]["text"] == "以合理成本及时获得合格物资" and u["essence"]["status"] == "confirmed"
    assert u["object"]["text"] == "采购需求" and u["object"]["sources"][0]["file"] == FILE
    assert s.draft["suggestions"][0]["state"] == "accepted"

    s, said = chat(src, out, ["确认"])
    assert "继续之前的会话" in said and s.step == "definition"
    assert "用户已认可的事项" in model.calls[-1][1]
    assert not (out / FILES["definition"]).exists()

    s, said = chat(src, out, ["确认"])
    assert s.step == "review" and load_definition(out)["meta"]["version"] == 1

    s, said = chat(src, out, ["确认", "把050拆细", "确认", "把030拆成子流程", "确认"])
    assert s.step == "optimize"
    assert "角色与职责" in said and "合格标准：" in said and "值得讨论的改进点" in said
    assert sum(x == prompts.SUGGEST_SYSTEM for x, _ in model.calls) == 1
    d = load_definition(out)
    assert d["meta"]["version"] == 3
    assert children_of(d)["050"] == ["050.1", "050.2"]
    assert d["subprocesses"][0]["owner"] == "030"
    assert (out / "subprocesses" / "SP1" / FILES["png"]).exists()
    assert "第二页内容" in next(u for x, u in model.calls if x == prompts.REFINE_SYSTEM)

    s, said = chat(src, out, ["案例 实际单: START,010,020,030", "建议", "采纳 A04", "确认", "不采纳 A05"])
    assert "案例“实际单”回放通过" in said
    d = load_definition(out)
    assert next(a for a in d["activities"] if a["id"] == "050")["description"]["text"] == "修改后的工作内容"
    assert children_of(d)["050"] == ["050.1", "050.2"]
    assert "已记录不采纳 A05" in said

    s, said = chat(src, out, ["定稿", "采购申请单增加预算字段", "确认", "确认", "退出"])
    assert s.step == "delivered"
    d = load_definition(out)
    t = d["templates"][0]
    wb = openpyxl.load_workbook(out / t["file"])
    values = [c.value for row in wb.active.iter_rows() for c in row]
    assert "预算" in values and "物资" in values
    doc = (out / FILES["doc"]).read_text(encoding="utf-8")
    assert f"[采购申请单]({t['file']})" in doc
    names = zipfile.ZipFile(out / PACKAGE).namelist()
    assert t["file"] in names and f"subprocesses/SP1/{FILES['doc']}" in names and ACCEPTANCE in names
    items = {i["name"]: i for i in acceptance(d, validate(d))}
    assert not items["可交付开发"]["problems"] and not items["模板可用"]["problems"]
    assert main(["check", str(out)]) == 0


def test_proposal_needs_confirmation(env):
    src, out, model = env
    model.intents["为什么要审批？"] = {"action": "answer"}
    s, said = chat(src, out, ["确认", "Q01: 由仓库确定"])
    assert "拟改内容（尚未写入）" in said
    assert s.draft["definition"]["questions"]
    s, said = chat(src, out, ["取消", "为什么要审批？"])
    assert s.state["pending"] is None and "因为管理办法第1页有规定。" in said
    s, said = chat(src, out, ["Q01: 由仓库确定", "确认"])
    assert s.step == "definition" and s.draft["definition"]["questions"] == []
    assert s.draft["confirmations"][-1]["question_id"] == "Q01"


def test_interrupted_step_resumes(env):
    src, out, model = env
    s, _ = chat(src, out, [])

    def flaky():
        raise LLMError("超时")

    s.p.define = flaky
    with pytest.raises(LLMError):
        s.handle("确认")
    s, _ = chat(src, out, [])
    assert s.step == "definition" and s.draft["definition"]


def test_chat_adopts_existing_output(env):
    src, out, model = env
    d = finalize(sample(), sources=SOURCES, confirmations=[], meta={"version": 1, "source_dir": str(src)})
    write_outputs(d, out)
    s, said = chat(src, out, ["退出"])
    assert s is None and "已有流程结果" in said and not model.calls
    s, said = chat(src, out, ["沿用", "把010拆细", "确认"])
    assert "已载入现有的流程结果" in said and "S3 缺少入库通知" in said
    assert load_definition(out)["meta"]["version"] == 2
    assert main(["check", str(out)]) == 0


def test_chat_restarts_over_existing_output(env):
    src, out, model = env
    d = finalize(sample(), sources=SOURCES, confirmations=[], meta={"version": 1, "source_dir": str(src)})
    write_outputs(d, out)
    s, said = chat(src, out, ["2"])
    assert s.step == "understanding" and s.draft["definition"] is None
    assert model.calls[0][0] == prompts.UNDERSTAND_SYSTEM


def test_cli_chat(env, monkeypatch, capsys):
    src, out, _ = env
    replies = iter(["帮助", "退出"])
    monkeypatch.setattr("builtins.input", lambda _="": next(replies))
    assert main(["chat", str(src), "-o", str(out)]) == 0
    assert "会话进度已保存" in capsys.readouterr().out


def test_template_formats(tmp_path):
    d = finalize(sample(), sources=SOURCES, confirmations=[], meta={"version": 1})
    d["templates"] = [normalize_template(dict(TEMPLATE, id=f"T0{i}", format=f)) for i, f in
                      enumerate(("xlsx", "docx", "md"), 1)]
    write_templates(d, tmp_path)
    for t in d["templates"]:
        assert (tmp_path / t["file"]).stat().st_size > 0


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
    picked = select_segments(segs, [{"file": "a.pdf", "location": "第3页"}], "验收标准", budget=1300)
    assert "第3页" in [s.location for s in picked]
    assert select_segments(segs[:2], [], "", budget=5000) == segs[:2]
