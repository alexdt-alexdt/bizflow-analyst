"""把布局绘制成 PNG 图片。"""

from __future__ import annotations

import math
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .layout import FRAME_H, Edge, Layout, Shape

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
]


@lru_cache(maxsize=1)
def font_path() -> str | None:
    env = os.environ.get("BIZFLOW_FONT")
    if env and Path(env).is_file():
        return env
    return next((p for p in FONT_CANDIDATES if Path(p).is_file()), None)


@lru_cache(maxsize=64)
def _font(size: int):
    p = font_path()
    return ImageFont.truetype(p, size) if p else ImageFont.load_default(size)


def _wrap(text: str, font, width: float) -> list[str]:
    lines = []
    for para in text.split("\n"):
        cur = ""
        for ch in para:
            if cur and font.getlength(cur + ch) > width:
                lines.append(cur)
                cur = ch.lstrip()
            else:
                cur += ch
        lines.append(cur)
    return lines


def _dashed(dr: ImageDraw.ImageDraw, pts, color, width, dash, scale):
    on, off = (8 * scale, 4 * scale) if dash == "dash" else (2.5 * scale, 3.5 * scale)
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        length = math.hypot(x1 - x0, y1 - y0)
        if not length:
            continue
        ux, uy = (x1 - x0) / length, (y1 - y0) / length
        t = 0.0
        while t < length:
            e = min(t + on, length)
            dr.line([(x0 + ux * t, y0 + uy * t), (x0 + ux * e, y0 + uy * e)], fill=color, width=width)
            t += on + off


def _poly(dr, pts, fill, stroke, width, dash, scale):
    if fill:
        dr.polygon(pts, fill=fill)
    if stroke:
        ring = list(pts) + [pts[0]]
        if dash:
            _dashed(dr, ring, stroke, width, "dash", scale)
        else:
            dr.line(ring, fill=stroke, width=width, joint="curve")


def _text(dr, text, box, size, color, align, bold, scale):
    if not text:
        return
    x, y, w, h = box
    pad = 6 * scale
    fs = size
    while True:
        font = _font(int(fs * scale))
        lines = _wrap(text, font, max(w - 2 * pad, 10))
        lh = fs * scale * 1.25
        if len(lines) * lh <= h or fs <= 8:
            break
        fs -= 1
    ty = y + (h - len(lines) * lh) / 2
    for ln in lines:
        tw = font.getlength(ln)
        tx = x + pad + 4 * scale if align == "left" else x + (w - tw) / 2
        dr.text((tx, ty), ln, font=font, fill=color)
        if bold:
            dr.text((tx + 0.6 * scale, ty), ln, font=font, fill=color)
        ty += lh


def _shape(dr, s: Shape, k: float):
    x, y, w, h = s.x * k, s.y * k, s.w * k, s.h * k
    lw = max(1, round(s.width * k))
    box = (x, y, w, h)
    if s.kind == "frame":
        fh = FRAME_H * k
        dr.rounded_rectangle([x, y, x + w, y + h], radius=6 * k, outline=s.stroke, width=lw)
        dr.rectangle([x, y, x + w, y + fh], fill=s.stroke)
        _text(dr, f"{s.header} {s.text}", (x, y, w, fh), s.size, "#FFFFFF", "left", True, k)
        return
    if s.kind == "round":
        dr.rounded_rectangle([x, y, x + w, y + h], radius=8 * k, fill=s.fill, outline=s.stroke, width=lw)
    elif s.kind == "rect":
        _poly(dr, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)], s.fill, s.stroke, lw, s.dash, k)
    elif s.kind == "diamond":
        _poly(dr, [(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)], s.fill, s.stroke, lw, s.dash, k)
        box = (x + w * 0.15, y + h * 0.2, w * 0.7, h * 0.6)
    elif s.kind == "ellipse":
        pts = [(x + w / 2 + w / 2 * math.cos(a * math.pi / 36), y + h / 2 + h / 2 * math.sin(a * math.pi / 36)) for a in range(72)]
        _poly(dr, pts, s.fill, s.stroke, lw, s.dash, k)
        box = (x + w * 0.08, y + h * 0.1, w * 0.84, h * 0.8)
    elif s.kind == "document":
        wave = h * 0.12
        pts = [(x, y), (x + w, y)] + [(x + w - w * i / 20, y + h - wave + wave * math.sin(i / 20 * 2 * math.pi)) for i in range(21)]
        _poly(dr, pts, s.fill, s.stroke, lw, s.dash, k)
        box = (x, y, w, h - wave)
    elif s.kind == "connector":
        _poly(dr, [(x, y), (x + w, y), (x + w, y + h * 0.7), (x + w / 2, y + h), (x, y + h * 0.7)], s.fill, s.stroke, lw, s.dash, k)
        box = (x, y, w, h * 0.8)
    if s.header and s.kind in ("rect", "round"):
        hh = 20 * k
        _text(dr, s.header, (x, y + 1 * k, w, hh), s.size, s.color, "center", True, k)
        dr.line([(x, y + hh + 2 * k), (x + w, y + hh + 2 * k)], fill=s.stroke or "#000000", width=max(1, round(k)))
        _text(dr, s.text, (x, y + hh + 2 * k, w, h - hh - 2 * k), s.size, s.color, s.align, s.bold, k)
    elif s.header:
        _text(dr, f"{s.header}\n{s.text}", box, s.size, s.color, s.align, s.bold, k)
    else:
        _text(dr, s.text, box, s.size, s.color, s.align, s.bold, k)


def _edge(dr, e: Edge, k: float):
    pts = [(px * k, py * k) for px, py in e.points]
    lw = max(1, round(1.4 * k))
    if e.dash:
        _dashed(dr, pts, e.color, lw, e.dash, k)
    else:
        dr.line(pts, fill=e.color, width=lw, joint="curve")
    if e.arrow:
        end = pts[-1]
        prev = next((p for p in reversed(pts[:-1]) if p != end), None)
        if prev:
            ang = math.atan2(end[1] - prev[1], end[0] - prev[0])
            L = 8 * k
            dr.polygon([end, (end[0] - L * math.cos(ang - 0.4), end[1] - L * math.sin(ang - 0.4)),
                        (end[0] - L * math.cos(ang + 0.4), end[1] - L * math.sin(ang + 0.4))], fill=e.color)


def _label(dr, e: Edge, k: float):
    if not e.label:
        return
    pts = [(px * k, py * k) for px, py in e.points]
    segs = [(a, b, math.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(pts, pts[1:])]
    a, b, _ = max(segs, key=lambda s: s[2])
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    font = _font(int(11 * k))
    lines = _wrap(e.label, font, 110 * k)
    lh = 14 * k
    tw = max(font.getlength(l) for l in lines)
    th = lh * len(lines)
    dr.rectangle([mx - tw / 2 - 2, my - th / 2 - 1, mx + tw / 2 + 2, my + th / 2 + 1], fill="#FFFFFF")
    for i, l in enumerate(lines):
        dr.text((mx - font.getlength(l) / 2, my - th / 2 + i * lh), l, font=font, fill=e.color)


def to_png(layout: Layout, path: Path, scale: float = 1.5) -> None:
    margin = 16
    # 控制图片尺寸，避免超大流程占用过多内存
    scale = min(scale, math.sqrt(40_000_000 / max(layout.width * layout.height, 1)))
    W, H = int((layout.width + 2 * margin) * scale), int((layout.height + 2 * margin) * scale)
    canvas = Image.new("RGB", (int(layout.width * scale) + 2, int(layout.height * scale) + 2), "#FFFFFF")
    dr = ImageDraw.Draw(canvas)
    for s in layout.shapes:
        _shape(dr, s, scale)
    for e in layout.edges:
        _edge(dr, e, scale)
    for e in layout.edges:
        _label(dr, e, scale)
    out = Image.new("RGB", (W, H), "#FFFFFF")
    out.paste(canvas, (int(margin * scale), int(margin * scale)))
    out.save(path, optimize=True)
