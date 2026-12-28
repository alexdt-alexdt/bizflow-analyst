"""读取资料目录中的各类文件，统一转换为带出处的文本片段和图片。"""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

import docx
import openpyxl
import pptx
import pymupdf
import xlrd
from docx.table import Table
from docx.text.paragraph import Paragraph
from PIL import Image

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
LEGACY = {".doc": "docx", ".ppt": "pptx", ".vsd": "pdf"}
SUPPORTED = {".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".xls", ".csv", ".vsdx", ".txt", ".md", ".drawio"} | IMAGE_EXTS | set(LEGACY)

MAX_IMAGE_SIDE = 1600


@dataclass
class Segment:
    file: str
    location: str
    text: str


@dataclass
class Picture:
    file: str
    location: str
    png: bytes
    reason: str


@dataclass
class Document:
    file: str
    kind: str
    units: int
    segments: list[Segment] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)


@dataclass
class Corpus:
    root: Path
    documents: list[Document] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def segments(self) -> list[Segment]:
        return [s for d in self.documents for s in d.segments]

    @property
    def pictures(self) -> list[Picture]:
        return [p for d in self.documents for p in d.pictures]

    def locations(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for d in self.documents:
            out[d.file] = {s.location for s in d.segments} | {p.location for p in d.pictures}
        return out


def _png(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
        im.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()


def _embedded(data: bytes) -> bytes | None:
    """内嵌图片过小时视为图标或装饰，跳过识别。"""
    with Image.open(io.BytesIO(data)) as im:
        if min(im.size) < 120 or im.size[0] * im.size[1] < 40000:
            return None
    return _png(data)


def _rows_to_text(rows) -> str:
    lines = []
    for row in rows:
        cells = ["" if c is None else str(c).strip().replace("\n", " ") for c in row]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _is_diagram_page(page: pymupdf.Page, text: str) -> bool:
    """判断 PDF 页面是否像流程图或扫描页，需要交给视觉模型查看。"""
    drawings = page.get_drawings()
    images = page.get_images()
    if not text.strip():
        return bool(drawings or images)
    fills = {tuple(round(c, 2) for c in d["fill"]) for d in drawings if d.get("fill")}
    curves = sum(1 for d in drawings for item in d["items"] if item[0] == "c")
    landscape = page.rect.width > page.rect.height
    if landscape and (len(drawings) > 20 or images):
        return True
    if curves > 8 and len(fills) >= 3:
        return True
    return len(fills) >= 5 and len(drawings) > 40


def read_pdf(path: Path, name: str) -> Document:
    with pymupdf.open(path) as pdf:
        doc = Document(name, "pdf", len(pdf))
        for i, page in enumerate(pdf, 1):
            loc = f"第{i}页"
            text = "\n".join(ln.rstrip() for ln in page.get_text("text", sort=True).splitlines() if ln.strip())
            doc.segments.append(Segment(name, loc, text))
            if _is_diagram_page(page, text):
                pix = page.get_pixmap(dpi=150)
                doc.pictures.append(Picture(name, loc, _png(pix.tobytes("png")), "疑似流程图或扫描页"))
    return doc


def read_docx(path: Path, name: str) -> Document:
    d = docx.Document(str(path))
    doc = Document(name, "docx", 0)
    blocks: list[tuple[str, list[str]]] = [("正文", [])]
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, d)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name or "") if p.style is not None else ""
            if style.lower().startswith(("heading", "标题")):
                blocks.append((text[:30], [text]))
            else:
                blocks[-1][1].append(text)
        elif tag == "tbl":
            t = Table(child, d)
            blocks[-1][1].append(_rows_to_text([[c.text for c in r.cells] for r in t.rows]))
    n = 0
    for title, lines in blocks:
        if not lines:
            continue
        n += 1
        doc.segments.append(Segment(name, f"第{n}节（{title}）", "\n".join(lines)))
    doc.units = n
    for i, rel in enumerate(d.part.rels.values(), 1):
        if "image" in rel.reltype and not rel.is_external:
            try:
                png = _embedded(rel.target_part.blob)
                if png:
                    doc.pictures.append(Picture(name, f"内嵌图片{i}", png, "Word 内嵌图片"))
            except OSError:
                pass
    return doc


def _shape_texts(shapes) -> list[str]:
    out = []
    for sh in shapes:
        if sh.shape_type == 6:  # group
            out.extend(_shape_texts(sh.shapes))
            continue
        if getattr(sh, "has_table", False) and sh.has_table:
            out.append(_rows_to_text([[c.text for c in r.cells] for r in sh.table.rows]))
        elif sh.has_text_frame and sh.text_frame.text.strip():
            out.append(sh.text_frame.text.strip())
    return out


def read_pptx(path: Path, name: str) -> Document:
    prs = pptx.Presentation(str(path))
    doc = Document(name, "pptx", len(prs.slides))
    for i, slide in enumerate(prs.slides, 1):
        loc = f"第{i}张幻灯片"
        parts = _shape_texts(slide.shapes)
        connectors = _pptx_connectors(slide)
        if connectors:
            parts.append("连线：" + "；".join(connectors))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append("备注：" + notes)
        doc.segments.append(Segment(name, loc, "\n".join(parts)))
        for sh in slide.shapes:
            if sh.shape_type == 13:
                try:
                    png = _embedded(sh.image.blob)
                    if png:
                        doc.pictures.append(Picture(name, loc, png, "PPT 内嵌图片"))
                except OSError:
                    pass
    return doc


def _pptx_connectors(slide) -> list[str]:
    names = {}
    for sh in slide.shapes:
        if sh.has_text_frame and sh.text_frame.text.strip():
            names[str(sh.shape_id)] = sh.text_frame.text.strip().replace("\n", " ")
    out = []
    for sh in slide.shapes:
        el = sh._element
        st = el.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}stCxn")
        en = el.find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}endCxn")
        if st is not None and en is not None:
            a, b = names.get(st.get("id")), names.get(en.get("id"))
            if a and b:
                out.append(f"{a} → {b}")
    return out


def read_xlsx(path: Path, name: str) -> Document:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    doc = Document(name, "xlsx", len(wb.sheetnames))
    for ws in wb.worksheets:
        doc.segments.append(Segment(name, f"工作表{ws.title}", _rows_to_text(ws.iter_rows(values_only=True))))
    wb.close()
    return doc


def read_xls(path: Path, name: str) -> Document:
    wb = xlrd.open_workbook(str(path))
    doc = Document(name, "xls", wb.nsheets)
    for sh in wb.sheets():
        rows = (sh.row_values(i) for i in range(sh.nrows))
        doc.segments.append(Segment(name, f"工作表{sh.name}", _rows_to_text(rows)))
    return doc


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_csv(path: Path, name: str) -> Document:
    rows = csv.reader(io.StringIO(_read_text_file(path)))
    return Document(name, "csv", 1, [Segment(name, "全文", _rows_to_text(rows))])


def read_text(path: Path, name: str) -> Document:
    return Document(name, "text", 1, [Segment(name, "全文", _read_text_file(path).strip())])


def read_image(path: Path, name: str) -> Document:
    return Document(name, "image", 1, [], [Picture(name, "图片", _png(path.read_bytes()), "图片资料")])


VSDX_NS = {"v": "http://schemas.microsoft.com/office/visio/2012/main"}


def read_vsdx(path: Path, name: str) -> Document:
    with zipfile.ZipFile(path) as z:
        pages = sorted(
            (n for n in z.namelist() if n.startswith("visio/pages/page") and n.endswith(".xml") and "pages.xml" not in n),
            key=lambda n: int("".join(ch for ch in Path(n).stem if ch.isdigit()) or 0),
        )
        doc = Document(name, "vsdx", len(pages))
        for i, pg in enumerate(pages, 1):
            root = ET.fromstring(z.read(pg))
            texts: dict[str, str] = {}
            for shape in root.iter(f"{{{VSDX_NS['v']}}}Shape"):
                t = shape.find("v:Text", VSDX_NS)
                if t is not None:
                    s = "".join(t.itertext()).strip().replace("\n", " ")
                    if s:
                        texts[shape.get("ID")] = s
            links: dict[str, dict[str, str]] = {}
            for c in root.iter(f"{{{VSDX_NS['v']}}}Connect"):
                end = "from" if (c.get("FromCell") or "").startswith("Begin") else "to"
                links.setdefault(c.get("FromSheet"), {})[end] = c.get("ToSheet")
            lines = [f"[{k}] {v}" for k, v in texts.items() if k not in links]
            for conn, ends in links.items():
                a, b = texts.get(ends.get("from")), texts.get(ends.get("to"))
                if a and b:
                    label = f"（{texts[conn]}）" if conn in texts else ""
                    lines.append(f"{a} → {b}{label}")
            doc.segments.append(Segment(name, f"第{i}页", "\n".join(lines)))
    return doc


def read_drawio(path: Path, name: str) -> Document:
    root = ET.parse(path).getroot()
    doc = Document(name, "drawio", 0)
    for i, diagram in enumerate(root.iter("diagram"), 1):
        cells = {}
        for el in diagram.iter():
            if el.tag == "mxCell" and el.get("id"):
                cells[el.get("id")] = (el.get("value") or "", el)
            elif el.tag in ("object", "UserObject"):
                c = el.find("mxCell")
                if c is not None:
                    cells[el.get("id")] = (el.get("label") or "", c)
        lines = []
        for cid, (label, c) in cells.items():
            if c.get("vertex") and label:
                lines.append(label)
            if c.get("edge"):
                a = cells.get(c.get("source"), ("",))[0]
                b = cells.get(c.get("target"), ("",))[0]
                if a and b:
                    lines.append(f"{a} → {b}" + (f"（{label}）" if label else ""))
        doc.segments.append(Segment(name, f"第{i}页", "\n".join(lines)))
        doc.units += 1
    return doc


READERS = {
    ".pdf": read_pdf,
    ".docx": read_docx,
    ".pptx": read_pptx,
    ".xlsx": read_xlsx,
    ".xlsm": read_xlsx,
    ".xls": read_xls,
    ".csv": read_csv,
    ".vsdx": read_vsdx,
    ".txt": read_text,
    ".md": read_text,
    ".drawio": read_drawio,
}


def _convert_legacy(path: Path, target: str, workdir: Path) -> Path:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError(f"旧版格式 {path.suffix} 需要安装 LibreOffice 才能读取，或请先另存为 .{target}")
    subprocess.run([soffice, "--headless", "--convert-to", target, "--outdir", str(workdir), str(path)],
                   check=True, capture_output=True, timeout=180)
    out = workdir / f"{path.stem}.{target}"
    if not out.exists():
        raise RuntimeError(f"LibreOffice 未能转换 {path.name}")
    return out


def load_corpus(root: Path, exclude: Path | None = None) -> Corpus:
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"资料目录不存在：{root}")
    corpus = Corpus(root)
    exclude = exclude.resolve() if exclude else None
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name.startswith((".", "~$")):
            continue
        if exclude and exclude in path.resolve().parents:
            continue
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        name = path.relative_to(root).as_posix()
        ext = path.suffix.lower()
        if ext not in SUPPORTED:
            corpus.warnings.append(f"跳过不支持的文件：{name}")
            continue
        try:
            if ext in IMAGE_EXTS:
                doc = read_image(path, name)
            elif ext in LEGACY:
                with tempfile.TemporaryDirectory() as tmp:
                    target = LEGACY[ext]
                    doc = READERS["." + target](_convert_legacy(path, target, Path(tmp)), name)
                    doc.kind = ext[1:]
            else:
                doc = READERS[ext](path, name)
        except Exception as exc:  # 单个文件失败不应中断整批分析
            corpus.warnings.append(f"读取失败 {name}：{exc}")
            continue
        corpus.documents.append(doc)
    if not corpus.documents:
        raise ValueError(f"资料目录中没有可读取的文件：{root}" + ("\n" + "\n".join(corpus.warnings) if corpus.warnings else ""))
    return corpus
