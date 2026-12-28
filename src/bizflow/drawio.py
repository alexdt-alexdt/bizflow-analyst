"""把布局写成 draw.io 文件。"""

from __future__ import annotations

import html
from xml.etree import ElementTree as ET

from .layout import FRAME_H, Layout, Shape

FONT = "fontFamily=Microsoft YaHei;"
KIND_STYLE = {
    "rect": "",
    "round": "rounded=1;",
    "diamond": "rhombus;",
    "ellipse": "ellipse;",
    "document": "shape=document;boundedLbl=1;size=0.15;spacingBottom=3;",
    "connector": "shape=offPageConnector;size=0.3;",
    "text": "text;",
    "frame": f"swimlane;startSize={FRAME_H};collapsible=0;swimlaneFillColor=none;rounded=1;arcSize=4;",
}


def _label(s: Shape) -> str:
    body = html.escape(s.text)
    if s.kind == "frame":
        return f"<b>{html.escape(s.header)}</b> {body}"
    if s.header:
        sep = "<br>" if s.kind == "diamond" else "<div style='border-top:1px solid #000;margin:1px 0 2px 0'></div>"
        return f"<b>{html.escape(s.header)}</b>{sep}{body}"
    return body


def _style(s: Shape) -> str:
    st = KIND_STYLE[s.kind] + FONT + "html=1;whiteSpace=wrap;"
    fill = s.stroke if s.kind == "frame" else s.fill
    color = "#FFFFFF" if s.kind == "frame" else s.color
    st += f"fillColor={fill or 'none'};strokeColor={s.stroke or 'none'};strokeWidth={s.width};"
    st += f"fontSize={s.size};fontColor={color};align={s.align};spacing=3;"
    if s.align == "left":
        st += "spacingLeft=10;"
    if s.bold:
        st += "fontStyle=1;"
    if s.dash:
        st += "dashed=1;dashPattern=6 4;"
    return st


def _cell(root, id_, label, ref, **attrs):
    if ref is not None:
        o = ET.SubElement(root, "object", id=id_, label=label, ref=ref)
        return ET.SubElement(o, "mxCell", **attrs)
    return ET.SubElement(root, "mxCell", id=id_, value=label, **attrs)


def to_drawio(layout: Layout, name: str) -> str:
    mx = ET.Element("mxfile", host="bizflow-analyst")
    dg = ET.SubElement(mx, "diagram", id="bizflow", name=name)
    model = ET.SubElement(dg, "mxGraphModel", grid="0", gridSize="10", guides="1", tooltips="1", connect="1",
                          arrows="1", fold="1", page="0", pageScale="1", pageWidth=str(int(layout.width)),
                          pageHeight=str(int(layout.height)), math="0", shadow="0", background="#FFFFFF")
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", id="1", parent="0")
    shapes = {s.id: s for s in layout.shapes}
    for s in layout.shapes:
        c = _cell(root, s.id, _label(s), s.ref, style=_style(s), vertex="1", parent="1")
        ET.SubElement(c, "mxGeometry", x=f"{s.x:.0f}", y=f"{s.y:.0f}", width=f"{s.w:.0f}", height=f"{s.h:.0f}",
                      **{"as": "geometry"})
    for e in layout.edges:
        src, dst = shapes[e.source], shapes[e.target]
        (x0, y0), (x1, y1) = e.points[0], e.points[-1]
        st = (f"edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;{FONT}fontSize=11;labelBackgroundColor=#FFFFFF;"
              f"strokeColor={e.color};fontColor={e.color};strokeWidth=1.4;endArrow=block;endFill=1;endSize=6;"
              f"exitX={(x0 - src.x) / src.w:.4f};exitY={(y0 - src.y) / src.h:.4f};exitDx=0;exitDy=0;exitPerimeter=0;"
              f"entryX={(x1 - dst.x) / dst.w:.4f};entryY={(y1 - dst.y) / dst.h:.4f};entryDx=0;entryDy=0;entryPerimeter=0;")
        if e.dash == "dash":
            st += "dashed=1;dashPattern=6 3;"
        elif e.dash == "dot":
            st += "dashed=1;dashPattern=2 3;"
        c = _cell(root, e.id, html.escape(e.label), e.ref, style=st, edge="1", parent="1", source=e.source, target=e.target)
        g = ET.SubElement(c, "mxGeometry", relative="1", **{"as": "geometry"})
        if len(e.points) > 2:
            arr = ET.SubElement(g, "Array", **{"as": "points"})
            for px, py in e.points[1:-1]:
                ET.SubElement(arr, "mxPoint", x=f"{px:.0f}", y=f"{py:.0f}")
    ET.indent(mx)
    return ET.tostring(mx, encoding="unicode", xml_declaration=True)
