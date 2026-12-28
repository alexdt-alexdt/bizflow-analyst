import zipfile

import docx
import openpyxl
import pptx
import pymupdf
import pytest
from PIL import Image

from bizflow.ingest import load_corpus


def make_pdf(path, pages=("第一页内容", "第二页内容")):
    doc = pymupdf.open()
    for t in pages:
        page = doc.new_page()
        page.insert_text((72, 72), t, fontname="china-s")
    doc.save(path)


def make_vsdx(path):
    xml = """<?xml version="1.0"?>
<PageContents xmlns="http://schemas.microsoft.com/office/visio/2012/main">
  <Shapes>
    <Shape ID="1"><Text>提交申请</Text></Shape>
    <Shape ID="2"><Text>审批</Text></Shape>
    <Shape ID="3"><Text>通过</Text></Shape>
  </Shapes>
  <Connects>
    <Connect FromSheet="3" FromCell="BeginX" ToSheet="1"/>
    <Connect FromSheet="3" FromCell="EndX" ToSheet="2"/>
  </Connects>
</PageContents>"""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("visio/pages/page1.xml", xml)


def test_reads_all_formats(tmp_path):
    make_pdf(tmp_path / "a.pdf")
    d = docx.Document()
    d.add_heading("目的", 1)
    d.add_paragraph("规范采购")
    t = d.add_table(rows=1, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "角色", "职责"
    d.save(tmp_path / "b.docx")
    p = pptx.Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = "流程概览"
    p.save(tmp_path / "c.pptx")
    wb = openpyxl.Workbook()
    wb.active.title = "清单"
    wb.active.append(["步骤", "负责人"])
    wb.save(tmp_path / "d.xlsx")
    Image.new("RGB", (40, 30), "white").save(tmp_path / "e.png")
    make_vsdx(tmp_path / "f.vsdx")
    (tmp_path / "g.bin").write_bytes(b"x")

    c = load_corpus(tmp_path)
    docs = {d.file: d for d in c.documents}
    assert set(docs) == {"a.pdf", "b.docx", "c.pptx", "d.xlsx", "e.png", "f.vsdx"}
    assert docs["a.pdf"].segments[1].location == "第2页"
    assert "第二页内容" in docs["a.pdf"].segments[1].text
    assert "角色 | 职责" in docs["b.docx"].segments[0].text
    assert docs["c.pptx"].segments[0].location == "第1张幻灯片"
    assert docs["d.xlsx"].segments[0].location == "工作表清单"
    assert docs["e.png"].pictures
    assert "提交申请 → 审批（通过）" in docs["f.vsdx"].segments[0].text
    assert any("g.bin" in w for w in c.warnings)


def test_empty_dir(tmp_path):
    with pytest.raises(ValueError):
        load_corpus(tmp_path)
