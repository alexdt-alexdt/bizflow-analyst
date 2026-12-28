"""把模板定义写成可填写的 Excel、Word 或 Markdown 文件。"""

from __future__ import annotations

import re
from pathlib import Path

import docx
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .model import node_name

FOLDER = "templates"
HEAD = PatternFill("solid", fgColor="DDEBF7")
LABEL = PatternFill("solid", fgColor="F2F2F2")
THIN = Side(style="thin", color="999999")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:60] or "template"


def usage(d: dict, t: dict) -> list[tuple[str, str]]:
    subs = {sp["id"]: sp["definition"] for sp in d.get("subprocesses") or []}
    acts = []
    for a in t["activities"]:
        sp, _, aid = a.partition(":")
        acts.append(f"{a} {node_name(subs[sp], aid)}" if aid and sp in subs else f"{a} {node_name(d, a)}")
    return [("用途", t["purpose"]), ("使用活动", "、".join(acts)), ("填写人", t["owner"]), ("接收人", t["receiver"])]


def _label(f: dict) -> str:
    return f["name"] + (" *" if f["required"] else "")


def _hint(f: dict) -> str:
    bits = [f["type"]]
    if f["options"]:
        bits.append("可选：" + "、".join(f["options"]))
    if f["note"]:
        bits.append(f["note"])
    return "；".join(bits)


def _xlsx(d: dict, t: dict, path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\\/*?:\[\]]", "", t["name"])[:31] or "模板"
    width = max([4] + [len(s["columns"]) for s in t["sections"]])
    for i in range(1, width + 1):
        ws.column_dimensions[get_column_letter(i)].width = 22
    row = 1

    def banner(text: str, size: int = 11) -> None:
        nonlocal row
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=width)
        c = ws.cell(row, 1, text)
        c.font = Font(bold=True, size=size)
        c.fill = HEAD
        c.alignment = Alignment(horizontal="center" if size > 11 else "left", vertical="center")
        row += 1

    def pair(label: str, value: str = "", hint: str = "") -> int:
        nonlocal row
        a = ws.cell(row, 1, label)
        a.fill, a.font, a.border = LABEL, Font(bold=True), BOX
        end = width - 1 if hint else width
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=end)
        for col in range(2, end + 1):
            ws.cell(row, col).border = BOX
        ws.cell(row, 2, value or None).alignment = Alignment(wrap_text=True, vertical="center")
        if hint:
            h = ws.cell(row, width, hint)
            h.font, h.border = Font(color="666666", size=9), BOX
            h.alignment = Alignment(wrap_text=True, vertical="center")
        row += 1
        return row - 1

    banner(t["name"], 14)
    for k, v in usage(d, t):
        if v:
            pair(k, v)
    row += 1
    for sec in t["sections"]:
        if sec["title"]:
            banner(sec["title"])
        for f in sec["fields"]:
            r = pair(_label(f), "", _hint(f))
            if f["options"]:
                formula = '"' + ",".join(o.replace(",", "，") for o in f["options"]) + '"'
                if len(formula) < 250:
                    dv = DataValidation(type="list", formula1=formula, allow_blank=True)
                    ws.add_data_validation(dv)
                    dv.add(ws.cell(r, 2))
        if sec["columns"]:
            for i, col in enumerate(sec["columns"], 1):
                c = ws.cell(row, i, col)
                c.fill, c.font, c.border = LABEL, Font(bold=True), BOX
                c.alignment = Alignment(horizontal="center", wrap_text=True)
            row += 1
            rows = sec["rows"] or [[] for _ in range(8)]
            for values in rows:
                for i in range(1, len(sec["columns"]) + 1):
                    c = ws.cell(row, i, values[i - 1] if i <= len(values) and values[i - 1] else None)
                    c.border = BOX
                    c.alignment = Alignment(wrap_text=True, vertical="center")
                row += 1
        row += 1
    ws.cell(row, 1, "带 * 的项目为必填项。").font = Font(color="666666", size=9)
    ws.freeze_panes = "A2"
    wb.save(path)


def _docx(d: dict, t: dict, path: Path) -> None:
    doc = docx.Document()
    doc.add_heading(t["name"], 0)
    for k, v in usage(d, t):
        if v:
            doc.add_paragraph(f"{k}：{v}")
    for sec in t["sections"]:
        if sec["title"]:
            doc.add_heading(sec["title"], 1)
        if sec["fields"]:
            tb = doc.add_table(rows=0, cols=3)
            tb.style = "Table Grid"
            for f in sec["fields"]:
                cells = tb.add_row().cells
                cells[0].text, cells[2].text = _label(f), _hint(f)
        if sec["columns"]:
            tb = doc.add_table(rows=1, cols=len(sec["columns"]))
            tb.style = "Table Grid"
            for i, col in enumerate(sec["columns"]):
                tb.rows[0].cells[i].text = col
            for values in sec["rows"] or [[]] * 5:
                cells = tb.add_row().cells
                for i, v in enumerate(values[:len(cells)]):
                    cells[i].text = v
    doc.save(str(path))


def _md(d: dict, t: dict, path: Path) -> None:
    L = [f"# {t['name']}", ""]
    L += [f"- {k}：{v}" for k, v in usage(d, t) if v]
    for sec in t["sections"]:
        L += ["", f"## {sec['title'] or '内容'}", ""]
        if sec["fields"]:
            L += ["| 项目 | 填写内容 | 说明 |", "|---|---|---|"]
            L += [f"| {_label(f)} |  | {_hint(f)} |" for f in sec["fields"]]
            L.append("")
        if sec["columns"]:
            n = len(sec["columns"])
            L += ["| " + " | ".join(sec["columns"]) + " |", "|" + "---|" * n]
            for values in sec["rows"] or [[]] * 3:
                vals = (values + [""] * n)[:n]
                L.append("| " + " | ".join(vals) + " |")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


WRITERS = {"xlsx": _xlsx, "docx": _docx, "md": _md}


def write_templates(d: dict, out: Path) -> None:
    folder = out / FOLDER
    items = d.get("templates") or []
    if folder.exists():
        for old in folder.iterdir():
            if old.is_file() and re.match(r"T\d+_", old.name):
                old.unlink()
    if not items:
        return
    folder.mkdir(parents=True, exist_ok=True)
    for t in items:
        name = f"{t['id']}_{_safe(t['name'])}.{t['format']}"
        WRITERS[t["format"]](d, t, folder / name)
        t["file"] = f"{FOLDER}/{name}"
