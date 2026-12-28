import json

from sample import FILE, sample
from test_ingest import make_pdf

from bizflow.cli import main
from bizflow.llm import parse_json
from bizflow.output import FILES, check_consistency, load_definition
from bizflow.validate import Report


def test_analyze_and_revise(tmp_path, fake_llm, capsys):
    src = tmp_path / "资料"
    src.mkdir()
    make_pdf(src / FILE)
    out = tmp_path / "out"

    assert main(["analyze", str(src), "-o", str(out), "--quick"]) == 0
    for name in FILES.values():
        assert (out / name).stat().st_size > 0
    req = fake_llm.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["auth"] == "Bearer test-key"
    assert req["body"]["model"] == "test-model"
    assert "第二页内容" in req["body"]["messages"][1]["content"]

    d = load_definition(out)
    assert [q["id"] for q in d["questions"]] == ["Q01"]

    revised = sample()
    revised["stages"][2]["exit_criteria"] = [{"text": "由仓库确定验收标准", "status": "confirmed",
                                              "sources": [{"confirmation": "C01"}]}]
    revised["questions"] = []
    fake_llm.responses.append(revised)
    assert main(["revise", str(out), "-r", "Q01: 由仓库确定", "--author", "张三"]) == 0

    d2 = load_definition(out)
    assert d2["meta"]["version"] == 2
    conf = d2["confirmations"][0]
    assert conf["id"] == "C01" and conf["question_id"] == "Q01" and conf["author"] == "张三"
    assert d2["questions"] == []
    assert "由仓库确定验收标准" in (out / FILES["doc"]).read_text(encoding="utf-8")
    assert (out / "versions" / "v001" / FILES["definition"]).exists()
    assert (out / "versions" / "v002" / FILES["png"]).exists()

    assert main(["check", str(out)]) == 0
    assert main(["replay", str(out)]) == 0
    assert main(["history", str(out)]) == 0
    assert main(["restore", str(out), "1"]) == 0
    assert load_definition(out)["meta"]["version"] == 3
    assert main(["render", str(out)]) == 0
    assert "test-key" not in (out / FILES["definition"]).read_text(encoding="utf-8")


def test_repair_round(tmp_path, fake_llm):
    src = tmp_path / "in"
    src.mkdir()
    make_pdf(src / FILE)
    broken = sample()
    broken["relations"][0]["to"] = "missing-node"
    fake_llm.responses += [broken, sample()]
    out = tmp_path / "out"
    assert main(["analyze", str(src), "-o", str(out), "--quick"]) == 0
    assert len(fake_llm.requests) == 2
    assert main(["check", str(out)]) == 0


def test_consistency_detects_tampering(tmp_path, fake_llm):
    src = tmp_path / "in"
    src.mkdir()
    make_pdf(src / FILE)
    out = tmp_path / "out"
    main(["analyze", str(src), "-o", str(out), "--quick"])
    d = load_definition(out)
    xml = (out / FILES["drawio"]).read_text(encoding="utf-8").replace("提交采购申请", "别的名称")
    rep = Report()
    check_consistency(d, xml, (out / FILES["doc"]).read_text(encoding="utf-8"), rep)
    assert any(i.criterion == "consistency" for i in rep.errors)


def test_missing_key(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for k in ("BIZFLOW_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert main(["analyze", str(tmp_path)]) == 1
    assert "BIZFLOW_API_KEY" in capsys.readouterr().err


def test_parse_json_variants():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('结果如下 {"a": 2}') == {"a": 2}
    assert json.loads(json.dumps(parse_json('{"b": 3}'))) == {"b": 3}
