#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
图纸标准化审核 - 坐标归一化与底图渲染

职责：
  1. 把 DXF 模型空间坐标 / PDF 页面坐标统一归一化为底图相对坐标 (nx, ny)，原点左上、y 向下
  2. 把图纸渲染为底图 PNG（PDF 用 PyMuPDF；DXF 用 ezdxf + matplotlib）
  3. 为审核条目匹配真实坐标锚点：只使用从图纸实体取到的坐标，匹配不到就不给，绝不编造位置
"""

import math
import re
from pathlib import Path


def norm_point(x, y, extents, flip_y):
    """把图纸坐标归一化到底图 [0,1] 相对坐标（原点左上）。"""
    if not extents:
        return None
    min_x, min_y, max_x, max_y = extents
    w, h = max_x - min_x, max_y - min_y
    if w <= 0 or h <= 0:
        return None
    nx = (x - min_x) / w
    ny = (max_y - y) / h if flip_y else (y - min_y) / h
    return (round(max(0.0, min(1.0, nx)), 5), round(max(0.0, min(1.0, ny)), 5))


def backfill_norm_coords(sheet):
    """按 sheet.extents 回填 texts / dims 的归一化坐标。"""
    if not sheet.extents:
        return
    flip_y = (sheet.fmt == "dxf")
    for t in getattr(sheet, "texts", []):
        p = t.get("pos")
        if p is not None:
            n = norm_point(p[0], p[1], sheet.extents, flip_y)
            if n:
                t["nx"], t["ny"] = n
    for d in getattr(sheet, "dims", []):
        p = d.get("pos")
        if p is not None:
            n = norm_point(p[0], p[1], sheet.extents, flip_y)
            if n:
                d["nx"], d["ny"] = n


def _extract_tokens(detail, evidence):
    """从判定说明与证据里提取可用于匹配图纸文字的检索词。"""
    tokens = []
    for e in (evidence or []):
        s = str(e).strip()
        if len(s) >= 2:
            tokens.append(s)
    for s in re.findall(r"「([^」]{1,40})」", detail or ""):
        if len(s.strip()) >= 2:
            tokens.append(s.strip())
    # 比例、图号、尺寸等具象线索
    for s in re.findall(r"(?<!\d)(\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)(?!\d)", detail or ""):
        tokens.append(s.replace(" ", ""))
    out, seen = [], set()
    for s in tokens:
        k = s.strip().lower()
        if k not in seen:
            seen.add(k)
            out.append(s.strip())
    return out


def locate_anchors(sheet, status, detail, evidence, limit=3):
    """
    为单条审核发现匹配真实坐标锚点。
    匹配不到返回空列表——由网页端人工贴点，不编造坐标。
    manual（通用检查点）与缺失类不自动定位。
    """
    if status in ("manual", "missing", "na", "skip", "ok"):
        return []
    if not sheet.extents or not sheet.texts:
        return []
    tokens = _extract_tokens(detail, evidence)
    if not tokens:
        return []
    pool = [t for t in sheet.texts if t.get("nx") is not None]
    if not pool:
        return []
    anchors, seen = [], set()
    for tok in tokens:
        key = tok.lower().replace(" ", "")
        for t in pool:
            txt = (t.get("text") or "").strip()
            if not txt or key not in txt.lower().replace(" ", ""):
                continue
            k = (t["nx"], t["ny"])
            if k in seen:
                continue
            seen.add(k)
            anchors.append({
                "nx": t["nx"], "ny": t["ny"],
                "text": txt[:60], "source": "text"
            })
            if len(anchors) >= limit:
                return anchors
    return anchors


def render_base_image(sheet, out_png, dpi=150):
    """
    渲染底图 PNG。返回写入的文件名；失败返回 None（不阻断审核）。
    底图范围与 sheet.extents 严格一致，保证归一化气泡坐标与像素对齐。
    """
    out_png = Path(out_png)
    if sheet.fmt == "pdf":
        return _render_pdf(sheet, out_png)
    if sheet.fmt == "dxf":
        return _render_dxf(sheet, out_png, dpi)
    return None


def _render_pdf(sheet, out_png):
    try:
        import fitz
        src = sheet.origin_path if getattr(sheet, "origin_path", None) else sheet.path
        doc = fitz.open(str(src))
        page = doc[0]
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        pix.save(str(out_png))
        doc.close()
        return out_png.name
    except Exception:
        return None


def _render_dxf(sheet, out_png, dpi=150):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from ezdxf.addons.drawing import RenderContext, Frontend
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        from ezdxf.addons.drawing.config import Configuration, BackgroundPolicy, ColorPolicy
        import ezdxf

        matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
        matplotlib.rcParams["axes.unicode_minus"] = False

        dxf_text = getattr(sheet, "dxf_text", None)
        if dxf_text:
            import io
            doc = ezdxf.read(io.StringIO(dxf_text))
        else:
            src = sheet.origin_path if getattr(sheet, "origin_path", None) else sheet.path
            doc = ezdxf.readfile(str(src))
        # DXF 常见 txt.shx / 宋体样式会被映射到无中文字形的 Arial → 渲染成方框；
        # 仅在内存副本上替换为中文字体，不改动原文件
        cjk_font = "msyh.ttc"
        for st in doc.styles:
            try:
                st.dxf.font = cjk_font
                st.dxf.bigfont = ""
            except Exception:
                pass
        msp = doc.modelspace()
        min_x, min_y, max_x, max_y = sheet.extents
        w, h = max_x - min_x, max_y - min_y
        if w <= 0 or h <= 0:
            return None
        # 画布宽高比与 extents 一致，axis 铺满，确保坐标严格线性映射
        long_side = 11.0
        if w >= h:
            figsize = (long_side, long_side * h / w)
        else:
            figsize = (long_side * w / h, long_side)
        fig = plt.figure(figsize=figsize, dpi=dpi, facecolor="white")
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_facecolor("white")
        ctx = RenderContext(doc)
        cfg = Configuration(background_policy=BackgroundPolicy.WHITE,
                            color_policy=ColorPolicy.BLACK)
        backend = MatplotlibBackend(ax)
        Frontend(ctx, backend, config=cfg).draw_layout(msp, finalize=False)
        ax.set_xlim(min_x, max_x)
        ax.set_ylim(min_y, max_y)
        ax.set_aspect("equal", adjustable="box")
        ax.axis("off")
        fig.savefig(str(out_png), dpi=dpi, facecolor="white", bbox_inches=None, pad_inches=0)
        plt.close(fig)
        return out_png.name
    except Exception:
        return None


def anchor_index(sheet, limit=500):
    """导出供网页使用的图纸文字坐标索引（仅真实解析出的坐标）。"""
    out = []
    for t in sheet.texts[:limit]:
        if t.get("nx") is not None:
            out.append({"text": (t.get("text") or "")[:80], "nx": t["nx"], "ny": t["ny"]})
    return out
