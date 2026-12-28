"""生成全部输出文件，并检查图文与定义是否一致。"""

from __future__ import annotations

import html
import json
import shutil
from pathlib import Path
from xml.etree import ElementTree as ET

from .doc import acceptance_md, process_md, questions_md, report_md
from .drawio import to_drawio
from .image import font_path, to_png
from .layout import build_layout
from .model import children_of, parent_map
from .templates import FOLDER, write_templates
from .validate import Report, acceptance, validate

FILES = {
    "definition": "process-definition.json",
    "doc": "process-doc.md",
    "questions": "open-questions.md",
    "drawio": "flowchart.drawio",
    "png": "flowchart.png",
    "report": "validation-report.md",
}


def check_consistency(d: dict, drawio_xml: str, doc: str, rep: Report) -> None:
    root = ET.fromstring(drawio_xml)
    objs = {o.get("id"): o for o in root.iter("object")}
    cells = {c.get("id"): c for c in root.iter("mxCell") if c.get("id")}
    ids = set(objs) | set(cells)

    def err(msg: str) -> None:
        rep.add("consistency", "error", msg)

    def geom(i: str):
        el = objs[i].find("mxCell") if i in objs else cells[i]
        g = el.find("mxGeometry")
        return tuple(float(g.get(k)) for k in ("x", "y", "width", "height"))

    kids = children_of(d)
    parents = parent_map(d)
    for a in d["activities"]:
        o = objs.get(f"n_{a['id']}")
        if o is None:
            err(f"流程图缺少活动 {a['id']}")
            continue
        if html.escape(a["name"]["text"]) not in o.get("label", ""):
            err(f"流程图中活动 {a['id']} 的名称与定义不一致")
        lane = f"lane_{a['role']}"
        pid = parents.get(a["id"])
        if pid and f"n_{pid}" in objs:
            x, y, w, h = geom(f"n_{a['id']}")
            px, py, pw, ph = geom(f"n_{pid}")
            if not (px <= x and py <= y and x + w <= px + pw and y + h <= py + ph):
                err(f"流程图中子活动 {a['id']} 不在父活动 {pid} 的框内")
        if a["role"] and lane in cells and a["id"] not in kids:
            _, y, _, h = geom(f"n_{a['id']}")
            _, ly, _, lh = geom(lane)
            if not (ly <= y and y + h <= ly + lh):
                err(f"流程图中活动 {a['id']} 不在所属角色的泳道内")
        if a["deliverables"] and f"d_{a['id']}_0" not in objs:
            err(f"流程图缺少活动 {a['id']} 的交付件")
        if f"| {a['id']} |" not in doc:
            err(f"文档缺少活动 {a['id']}")
    for g in d["groups"]:
        if g["members"] and f"n_{g['id']}" not in objs:
            err(f"流程图缺少活动组 {g['id']}")
    for r in d["relations"]:
        o = objs.get(f"e_{r['id']}")
        if o is None:
            err(f"流程图缺少关系 {r['id']}")
            continue
        c = o.find("mxCell")
        s, t = c.get("source"), c.get("target")
        if s not in ids or t not in ids:
            err(f"流程图中关系 {r['id']} 的端点无效")
            continue
        if s != f"n_{r['from']}":
            err(f"流程图中关系 {r['id']} 的起点与定义不一致")
        target_ref = objs[t].get("ref") if t in objs else None
        member_group = next((g["id"] for g in d["groups"] if r["to"] in g["members"]), parents.get(r["to"]))
        if target_ref not in (r["to"], member_group):
            err(f"流程图中关系 {r['id']} 的终点与定义不一致")
        if f"| {r['id']} |" not in doc:
            err(f"文档缺少关系 {r['id']}")
    for s in d["stages"]:
        if any(a["stage"] == s["id"] for a in d["activities"]) and f"stage_{s['id']}" not in objs:
            err(f"流程图缺少阶段 {s['id']}")
    for q in d["questions"]:
        if q["question"].replace("|", "\\|").replace("\n", " ") not in doc:
            err(f"文档缺少待确认问题 {q['id']}")


SUBS = "subprocesses"
ACCEPTANCE = "acceptance-report.md"


def write_outputs(d: dict, out: Path, *, archive: bool = True, parent: str = "") -> Report:
    out.mkdir(parents=True, exist_ok=True)
    if not parent:
        write_templates(d, out)
        sub_root = out / SUBS
        if sub_root.exists():
            shutil.rmtree(sub_root)
        for sp in d.get("subprocesses") or []:
            sub = sp["definition"]
            sub["meta"] = dict(sub.get("meta") or {}, version=d["meta"].get("version", 1),
                               created_at=d["meta"].get("created_at", ""))
            sub["sources"], sub["confirmations"] = d["sources"], d["confirmations"]
            write_outputs(sub, sub_root / sp["id"], archive=False,
                          parent=f"{d['process']['name']['text']} / {sp['owner']}")
    rep = validate(d)
    layout = build_layout(d)
    xml = to_drawio(layout, d["process"]["name"]["text"] or "业务流程")
    doc = process_md(d, rep, parent=parent)
    check_consistency(d, xml, doc, rep)
    if font_path() is None:
        rep.add("consistency", "warning", "未找到中文字体，图片中的中文可能无法显示。请设置 BIZFLOW_FONT。")
    (out / FILES["definition"]).write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / FILES["doc"]).write_text(doc, encoding="utf-8")
    (out / FILES["questions"]).write_text(questions_md(d), encoding="utf-8")
    (out / FILES["drawio"]).write_text(xml, encoding="utf-8")
    to_png(layout, out / FILES["png"])
    (out / FILES["report"]).write_text(report_md(d, rep), encoding="utf-8")
    if not parent:
        (out / ACCEPTANCE).write_text(acceptance_md(d, acceptance(d, rep)), encoding="utf-8")
    if archive:
        vdir = out / "versions" / f"v{int(d['meta'].get('version', 1)):03d}"
        if vdir.exists():
            shutil.rmtree(vdir)
        vdir.mkdir(parents=True, exist_ok=True)
        for name in list(FILES.values()) + [ACCEPTANCE]:
            shutil.copy2(out / name, vdir / name)
        for folder in (FOLDER, SUBS):
            if (out / folder).is_dir() and any((out / folder).iterdir()):
                shutil.copytree(out / folder, vdir / folder)
    return rep


def load_definition(out: Path, version: int | None = None) -> dict:
    path = (out / "versions" / f"v{version:03d}" if version else out) / FILES["definition"]
    if not path.is_file():
        raise FileNotFoundError(f"找不到流程定义：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def list_versions(out: Path) -> list[dict]:
    res = []
    for p in sorted((out / "versions").glob("v*/" + FILES["definition"])):
        res.append(json.loads(p.read_text(encoding="utf-8"))["meta"])
    return res
