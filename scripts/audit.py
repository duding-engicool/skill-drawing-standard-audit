#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
图纸标准化审核 - 单张图纸审核引擎（非交互）

用法:
    python audit.py <图纸文件> [--out 输出目录] [--rules-dir 规则目录]
                     [--no-ocr] [--max-items 200]

支持: PDF / DXF / DWG（DWG 需本机有转换器 ODA File Converter 或 LibreDWG dwg2dxf）
输出: <out>/audit_<name>.md / .json / .xlsx
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "assets"
sys.path.insert(0, str(HERE))
import visual
import make_report_html


# ---------------------------------------------------------------- 工具函数
def mm(pt):
    return pt * 25.4 / 72.0


def fmt_num(x, n=2):
    if x is None:
        return "-"
    return f"{x:.{n}f}".rstrip("0").rstrip(".")


def load_rules(rules_dir=None):
    d = Path(rules_dir) if rules_dir else ASSETS
    rules = []
    for p in sorted(d.glob("rules_*.json")):
        obj = json.loads(p.read_text(encoding="utf-8"))
        for r in obj.get("rules", []):
            r["_file"] = p.name
            rules.append(r)
    return rules


def load_registry():
    p = ASSETS / "standards_registry.json"
    if not p.exists():
        return {}
    obj = json.loads(p.read_text(encoding="utf-8"))
    return {x["std"]: x for x in obj.get("registry", [])}


# ---------------------------------------------------------------- DWG 转换器探测
CONVERTER_CANDIDATES = [
    r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
    r"C:\Program Files\ODA\ODAFileConverter 26.4.0\ODAFileConverter.exe",
    r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
]


def find_dwg2dxf():
    """探测本机 DWG→DXF 能力，返回 ("dwg2dxf", 路径) / ("oda", 路径) / None"""
    # 1) 环境变量 / 配置文件
    for key in ("DWG2DXF", "DWG_AUDIT_DWG2DXF"):
        v = os.environ.get(key)
        if v and Path(v).exists():
            return ("dwg2dxf", v)
    cfg = Path.home() / ".workbuddy" / "dwg-audit.env"
    if cfg.exists():
        try:
            for line in cfg.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.upper().startswith("DWG2DXF="):
                    v = line.split("=", 1)[1].strip().strip('"')
                    if Path(v).exists():
                        return ("dwg2dxf", v)
        except OSError:
            pass
    # 2) PATH
    for d in os.environ.get("PATH", "").split(os.pathsep):
        for name in ("dwg2dxf.exe", "dwg2dxf"):
            p = Path(d) / name
            if p.exists():
                return ("dwg2dxf", str(p))
    # 3) ODA File Converter
    for p in CONVERTER_CANDIDATES:
        if Path(p).exists():
            return ("oda", p)
    return None


DWG_HELP = """⚠️ 这份图纸是 DWG 格式，本机没有找到 DWG 转换工具。
   DWG 是二进制专有格式，不转换读不出内容。可选三条路：
     A. 安装转换器后重试：ODA File Converter（免费）或 LibreDWG 的 dwg2dxf，
        装好后把 exe 路径写入环境变量 DWG2DXF（或 ~/.workbuddy/dwg-audit.env），再说“重试”。
     B. 在 CAD 里「另存为 DXF」后交给我 —— 最省事，图层/标注语义完整保留。
     C. 导出 PDF 交给我 —— 只能做“文字层”检查，图层/字高/CAD 制图规则等项会在报告里标「未审」。
   本次未出任何审核结论（不会把读不出来的图当作通过）。"""


def convert_dwg(src, tmpdir):
    """把 DWG 转成 DXF，返回 dxf 路径；找不到转换器返回 None"""
    found = find_dwg2dxf()
    if not found:
        return None
    kind, exe = found
    out = Path(tmpdir) / (Path(src).stem + ".dxf")
    if kind == "dwg2dxf":
        cmd = [exe, "-y", "-o", str(out), str(src)]
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return str(out) if out.exists() else None
    # ODA File Converter 命令：ODAFileConverter in_dir out_dir out_ver out_type recurse audit filter
    in_dir = Path(src).resolve().parent
    out_dir = Path(tmpdir).resolve()
    cmd = [exe, str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1", "*.DWG"]
    subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    cand = list(out_dir.glob("*.dxf")) + list(out_dir.glob("*.DXF"))
    return str(cand[0]) if cand else None


# ---------------------------------------------------------------- 图纸解析
class Sheet(object):
    def __init__(self, path):
        self.path = Path(path)
        self.fmt = None                  # dxf / pdf
        self.origin_fmt = None           # 原始格式（dwg 转 dxf 时不同）
        self.page_mm = None              # (w,h)
        self.pages = 0
        self.texts = []                  # [{text,height_mm,layer,kind}]
        self.all_text = ""
        self.dims = []                   # [{text,measurement,style,layer,height_mm}]
        self.layers = []                 # [{name,linetype,lineweight_mm}]
        self.entity_counts = {}
        self.attrs = {}
        self.blocks = []
        self.notes = []
        self.extents = None              # (min_x, min_y, max_x, max_y) 与底图一致
        self.origin_path = None          # 用于渲染底图的实际文件路径
        self.dxf_text = None             # DWG 转 DXF 后的内容缓存（临时目录会清理）
        self.base_image = None           # 底图 PNG 文件名

    @property
    def text_blob(self):
        return "\n".join(t["text"] for t in self.texts)


def parse_dxf(sheet, path):
    import ezdxf
    doc = ezdxf.readfile(str(path))
    sheet.fmt = "dxf"
    for layer in doc.layers:
        lw = layer.dxf.get("lineweight", -3)
        sheet.layers.append({
            "name": layer.dxf.name,
            "linetype": (layer.dxf.get("linetype") or "Continuous").lower(),
            "lineweight_mm": None if lw is None or lw < 0 else round(lw / 100.0, 2),
        })
    msp = doc.modelspace()
    for e in msp:
        t = e.dxftype()
        sheet.entity_counts[e.dxf.layer] = sheet.entity_counts.get(e.dxf.layer, 0) + 1
        try:
            if t == "TEXT":
                ins = e.dxf.get("insert")
                sheet.texts.append({"text": e.dxf.text or "", "height_mm": round(abs(e.dxf.height), 2),
                                    "layer": e.dxf.layer, "kind": "TEXT",
                                    "pos": (ins.x, ins.y) if ins is not None else None})
            elif t == "MTEXT":
                ins = e.dxf.get("insert")
                sheet.texts.append({"text": e.plain_text() or "", "height_mm": round(abs(e.dxf.char_height), 2),
                                    "layer": e.dxf.layer, "kind": "MTEXT",
                                    "pos": (ins.x, ins.y) if ins is not None else None})
            elif t == "DIMENSION":
                txt = e.dxf.get("text", "") or ""
                try:
                    meas = e.get_measurement()
                except Exception:
                    meas = None
                ins = e.dxf.get("text_midpoint") or e.dxf.get("defpoint")
                sheet.dims.append({"text": txt, "measurement": meas, "style": e.dxf.get("dimstyle"),
                                   "layer": e.dxf.layer, "height_mm": None,
                                   "pos": (ins.x, ins.y) if ins is not None else None})
            elif t == "INSERT":
                for a in e.attribs:
                    sheet.attrs[a.dxf.tag] = a.dxf.text
                sheet.blocks.append(e.dxf.name)
        except Exception as ex:  # 单个实体异常不影响整体
            sheet.notes.append(f"实体 {t} 解析失败: {ex}")
    sheet.all_text = sheet.text_blob + "\n" + "\n".join(
        f"{d['text']} {d['measurement']}" for d in sheet.dims if d["text"] or d["measurement"] is not None)

    # 坐标范围与纸张尺寸：图框外框 ∪ 全图内容，保证所有归一化坐标与底图严格对齐
    try:
        from ezdxf import bbox as ezb
        frame_layers = [l["name"] for l in sheet.layers
                        if any(k in l["name"].upper() for k in ("图框", "FRAME", "BORDER", "TITLE"))]
        ents = [e for e in msp if e.dxf.layer in frame_layers]
        f_ext = ezb.extents(ents) if ents else None
        a_ext = ezb.extents(msp)
        boxes = [x for x in (f_ext, a_ext) if x is not None and x.has_data]
        if boxes:
            x0 = min(b.extmin.x for b in boxes)
            y0 = min(b.extmin.y for b in boxes)
            x1 = max(b.extmax.x for b in boxes)
            y1 = max(b.extmax.y for b in boxes)
            if x1 > x0 and y1 > y0:
                sheet.extents = (x0, y0, x1, y1)
        if f_ext is not None and f_ext.has_data:
            w = f_ext.extmax.x - f_ext.extmin.x
            h = f_ext.extmax.y - f_ext.extmin.y
            if w > 0 and h > 0:
                sheet.page_mm = (round(w, 1), round(h, 1))
                sheet.notes.append(f"图框外框包围盒: {sheet.page_mm} mm")
    except Exception:
        pass
    if not sheet.page_mm:
        try:
            lay = doc.layouts.get("Layout1")
            w, h = lay.dxf.paper_width, lay.dxf.paper_height
            if w and h and (w, h) != (215.9, 279.4):
                sheet.page_mm = (round(w, 1), round(h, 1))
                sheet.notes.append("纸张尺寸取自布局设置")
        except Exception:
            pass
    sheet.pages = 1


def parse_pdf(sheet, path):
    import fitz
    doc = fitz.open(str(path))
    sheet.fmt = "pdf"
    sheet.pages = doc.page_count
    for pno, page in enumerate(doc):
        rect = page.rect
        if pno == 0:
            sheet.page_mm = (round(mm(rect.width), 1), round(mm(rect.height), 1))
            sheet.extents = (0.0, 0.0, rect.width, rect.height)
        d = page.get_text("dict")
        for blk in d.get("blocks", []):
            for line in blk.get("lines", []):
                for span in line.get("spans", []):
                    txt = span.get("text", "")
                    if txt.strip():
                        bbox = span.get("bbox")
                        cx = (bbox[0] + bbox[2]) / 2.0 if bbox else None
                        cy = (bbox[1] + bbox[3]) / 2.0 if bbox else None
                        sheet.texts.append({"text": txt, "height_mm": round(mm(span.get("size", 0)), 2),
                                            "layer": "", "kind": "PDF", "page": pno + 1,
                                            "pos": (cx, cy) if cx is not None else None})
    if sheet.pages > 1:
        sheet.notes.append(f"PDF 共 {sheet.pages} 页，底图取第 1 页")
    sheet.all_text = "\n".join(t["text"] for t in sheet.texts)


def load_sheet(path, allow_dwg=True):
    path = Path(path)
    ext = path.suffix.lower()
    sheets = []
    tmp = None
    try:
        if ext == ".dxf":
            sh = Sheet(path); sh.origin_path = path; parse_dxf(sh, path)
        elif ext == ".pdf":
            sh = Sheet(path); sh.origin_path = path; parse_pdf(sh, path)
        elif ext == ".dwg":
            if not allow_dwg:
                raise RuntimeError("DWG 未启用转换")
            tmp = tempfile.mkdtemp(prefix="dsa_")
            dxf_path = convert_dwg(path, tmp)
            if not dxf_path:
                raise RuntimeError("NEED_CONVERTER")
            sh = Sheet(path); sh.origin_fmt = "dwg"; sh.origin_path = dxf_path
            try:
                sh.dxf_text = Path(dxf_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            parse_dxf(sh, dxf_path)
        else:
            raise RuntimeError(f"不支持的格式: {ext}（支持 PDF / DXF / DWG）")
        sh.pages = sh.pages or 1
        sheets.append(sh)
    finally:
        if tmp:
            try:
                import shutil
                shutil.rmtree(tmp, ignore_errors=True)
            except Exception:
                pass
    return sheets


# ---------------------------------------------------------------- 检查器
def _txt_hits(sheet, pattern, flags=re.I):
    rx = re.compile(pattern, flags)
    return [t["text"] for t in sheet.texts if rx.search(t["text"] or "")]


def check_sheet_size(sheet, params):
    if not sheet.page_mm:
        return ("na", "无法获得幅面尺寸（DXF 未找到图框图层，也未取到布局纸张设置）", [])
    w, h = sheet.page_mm
    if params.get("mode") == "orientation":
        expect = params.get("expect", {})
        # 找出接近的标准幅面
        cand = None
        for code, (bw, bh) in (("A0", (1189, 841)), ("A1", (841, 594)), ("A2", (594, 420)), ("A3", (420, 297)), ("A4", (297, 210))):
            if (abs(w - bw) < 6 and abs(h - bh) < 6) or (abs(w - bh) < 6 and abs(h - bw) < 6):
                cand = code
                break
        if not cand:
            return ("na", f"未识别为标准幅面 {w}×{h}", [])
        want = expect.get(cand, "L")
        actual = "L" if w >= h else "P"
        if want != actual:
            return ("suspect", f"{cand} 幅面方向为{'横放' if actual=='L' else '竖放'}，标准建议{'横放' if want=='L' else '竖放'}", [])
        return ("ok", f"{cand} 方向符合", [])
    allowed = params.get("allowed_mm", [])
    tol = params.get("tolerance_mm", 3)
    for (aw, ah) in allowed:
        if (abs(w - aw) <= tol and abs(h - ah) <= tol) or (abs(w - ah) <= tol and abs(h - aw) <= tol):
            return ("ok", f"幅面 {w}×{h} 属于标准幅面", [])
    return ("issue", f"幅面 {w}×{h} mm 不属于标准基本幅面（A0–A4）", [])


def check_frame_margin(sheet, params):
    return ("na", "需 CAD 图框几何数据（当前仅支持按图框外框推幅面，留边需人工核对）", [])


def check_ratio(sheet, params):
    allowed = params.get("allowed", [])
    found = re.findall(r"(?<!\d)(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", sheet.all_text or "")
    cands = sorted({f"{a}:{b}" for a, b in found if not (a == "1" and b == "1")})
    cands = [c for c in cands if c not in ("1:1",)]  # 1:1 不列
    if not cands:
        return ("na", "未找到比例标注", [])
    bad = [c for c in cands if c not in allowed]
    if bad:
        return ("suspect", f"比例 {'、'.join(bad)} 不在标准比例系列内（识别到的比例如需确认是否为企业约定）", bad)
    return ("ok", f"比例 {'、'.join(cands)} 属标准系列", [])


def check_text_height(sheet, params):
    if sheet.fmt == "pdf":
        vals = {round(t["height_mm"], 1) for t in sheet.texts if t["height_mm"]}
        if not vals:
            return ("na", "未取到 PDF 文字字号", [])
        if params.get("min_mm"):
            small = sorted(v for v in vals if v < params["min_mm"] - 0.05)
            if small:
                return ("suspect", f"文字换算字高 {small[:5]} mm 小于 {params['min_mm']} mm（按页面 1:1 换算，仅供参考）", [str(x) for x in small[:5]])
            return ("ok", f"字高最小 {min(vals)} mm ≥ {params['min_mm']} mm", [])
        return ("na", f"PDF 字号集合 {sorted(vals)[:6]}（需按比例换算）", [])
    series = params.get("series_mm", [])
    if not series:
        return ("na", "无字高系列参数", [])
    off = {}
    for t in sheet.texts:
        h = t["height_mm"]
        if h is None:
            continue
        if all(abs(h - s) > max(0.05, s * 0.03) for s in series):
            off[round(h, 2)] = off.get(round(h, 2), 0) + 1
    if params.get("min_mm"):
        small = {h: n for h, n in off.items() if h < params["min_mm"]}
        if small:
            return ("suspect", f"字高 {sorted(small)} 小于 {params['min_mm']} mm（{sum(small.values())} 处）", [])
    if off:
        return ("suspect", f"字高 {sorted(off)} 不在标准字高系列内（{sum(off.values())} 处）", [])
    return ("ok", "字高均在标准系列内", [])


def check_layer_lineweight(sheet, params):
    if sheet.fmt != "dxf":
        return ("na", "非 CAD 源（PDF）无图层线宽信息", [])
    series = params.get("series_mm", [])
    lws = [(l["name"], l["lineweight_mm"]) for l in sheet.layers if l.get("lineweight_mm") is not None]
    if not lws:
        return ("na", "图层未设置线宽（默认线宽）", [])
    if params.get("ratio") or params.get("detect_outliers"):
        vals = sorted({lw for _, lw in lws})
        bad = [v for v in vals if series and all(abs(v - s) > max(0.02, s * 0.03) for s in series)]
        if bad:
            return ("suspect", f"图层线宽 {bad} 不在标准线宽组内", [])
        return ("ok", f"图层线宽 {vals} 均在标准线宽组内", [])
    return ("na", f"图层线宽 {sorted({lw for _, lw in lws})}", [])


def check_layer_linetype(sheet, params):
    if sheet.fmt != "dxf":
        return ("na", "非 CAD 源无图层线型信息", [])
    allowed = [a.lower() for a in params.get("allowed", [])]
    bad = []
    for l in sheet.layers:
        lt = (l["linetype"] or "").lower()
        if not lt:
            continue
        if not any(a in lt for a in allowed):
            bad.append((l["name"], l["linetype"]))
    if bad:
        return ("suspect", f"图层使用了非标准线型: {bad[:6]}", [])
    return ("ok", "图层线型均为标准线型或其同义线型", [])


def check_layer_standard(sheet, params):
    if sheet.fmt != "dxf":
        return ("na", "非 CAD 源无图层结构", [])
    issues = []
    forbidden = [f.lower() for f in params.get("forbidden_layers", [])]
    for name, cnt in sheet.entity_counts.items():
        if name.lower() in forbidden and cnt > 0:
            issues.append(f"图层 {name} 上绘制了 {cnt} 个实体")
    if issues:
        return ("suspect", "；".join(issues), [])
    names = [l["name"] for l in sheet.layers]
    if params.get("expected"):
        hit = [e for e in params["expected"] if any(e in n for n in names)]
        detail = f"现有图层: {names[:10]}{'…' if len(names)>10 else ''}；命中标准用途: {hit}"
        return ("ok", detail, [])
    return ("ok", f"图层: {names[:12]}", [])


def check_text_present(sheet, params):
    pats = params.get("patterns", [])
    if not pats:
        return ("na", "无检索词", [])
    blob = sheet.all_text or ""
    for p in pats:
        if p in blob or _txt_hits(sheet, re.escape(p)):
            return ("ok", f"找到「{p}」", [])
    # 类内正则兜底
    for p in pats:
        try:
            if re.search(p, blob, re.I):
                return ("ok", f"找到「{p}」", [])
        except re.error:
            pass
    if params.get("scope") == "assembly":
        return ("na", f"（仅装配图适用）未找到：{' / '.join(pats)}", [])
    return ("missing", f"未在文字层中找到：{' / '.join(pats)}", [])


def check_regex(sheet, params):
    blob = sheet.all_text or ""
    forb = params.get("forbidden", [])
    pats = params.get("patterns", [])
    hits = []
    for f in forb:
        try:
            m = re.findall(f, blob, re.I)
            if m:
                hits.append((f, m[:3]))
        except re.error:
            pass
    if hits:
        return ("suspect", f"命中需复核写法: {hits[:3]}", [str(h[0]) for h in hits])
    n = 0
    samples = []
    for p in pats:
        try:
            for m in re.finditer(p, blob, re.I):
                n += 1
                if len(samples) < 5:
                    samples.append(m.group(0)[:24])
        except re.error:
            pass
    if n:
        return ("na", f"识别到 {n} 处（仅作线索，写法需人工核对）：{'、'.join(samples)}", samples)
    if pats:
        return ("na", "未识别到该类标注（可能图中没有此类要素）", [])
    return ("na", "无可执行判据", [])


TITLE_ALIAS = {
    "图号": ["图号", "代号", "图样代号", "图样编号", "编码"],
    "名称": ["名称", "品名", "图样名称"],
    "材料": ["材料", "材质"],
    "比例": ["比例"],
    "页次": ["页次", "共", "页"],
    "重量": ["重量"],
    "版本": ["版本", "版次", "标记"],
}


def check_title_field(sheet, params):
    req = params.get("required", [])
    blob = sheet.all_text or ""
    attr_keys = list(sheet.attrs.keys())
    miss = []
    for f in req:
        cands = TITLE_ALIAS.get(f, [f])
        hit = any(c in blob for c in cands) or any(c in k for k in attr_keys for c in cands)
        if not hit and f == "材料" and re.search(r"(GB|CB|JB|YB|HB|QG|Q)/T\s?\d", blob):
            hit = True   # 有材料标准号即视为材料已标注
        if not hit:
            miss.append(f)
    if miss:
        return ("missing", f"标题栏未见字段: {'、'.join(miss)}（按文字标签检索，可能是模板未标字段名）", miss)
    return ("ok", "标题栏字段标签齐全", [])


SIGN_ALIAS = {"签名": ["签名", "签字"], "日期": ["日期"]}


def check_sign_field(sheet, params):
    blob = sheet.all_text or ""
    miss = []
    for f in params.get("required_sign", []) + params.get("change_zone", []):
        cands = SIGN_ALIAS.get(f, [f])
        if not any(c in blob for c in cands):
            miss.append(f)
    if miss:
        return ("missing", f"未见字段: {'、'.join(miss)}", miss)
    return ("ok", "签署/更改区字段标签齐全", [])


def check_seq_continuous(sheet, params):
    return ("na", "序号连续性需按图面核对（当前版本未自动提取序号）", [])


def check_doc_no_match(sheet, params):
    stem = sheet.path.stem
    blob = sheet.all_text or ""
    tokens = [t for t in re.split(r"[^0-9A-Za-z.\-]+", stem) if len(t) >= 5 and re.search(r"\d", t)]
    if not tokens:
        return ("na", f"文件名「{stem}」中无可比对的编号", [])
    if any(t.upper() in blob.upper() or t in blob for t in tokens):
        return ("ok", f"文件名编号 {tokens[0]} 在图中出现", [])
    return ("suspect", f"文件名编号 {tokens[:2]} 未在图纸文字中找到（可能图号与文件名不一致）", [])


def check_manual(sheet, params):
    return ("manual", params.get("hint", "需人工确认"), [])


CHECKERS = {
    "sheet_size": check_sheet_size,
    "frame_margin": check_frame_margin,
    "ratio_series": check_ratio,
    "text_height": check_text_height,
    "layer_lineweight": check_layer_lineweight,
    "layer_linetype": check_layer_linetype,
    "layer_standard": check_layer_standard,
    "text_present": check_text_present,
    "regex": check_regex,
    "title_field": check_title_field,
    "sign_field": check_sign_field,
    "seq_continuous": check_seq_continuous,
    "doc_no_match": check_doc_no_match,
    "manual": check_manual,
}


# ---------------------------------------------------------------- 审核主流程
def applies_to(rule, sheet):
    # 按“解析源”判定适用性：DWG 经转换后按 DXF 能力审核
    fmt = sheet.fmt
    return fmt in (rule.get("applies") or ["dxf", "pdf"])


def run_sheet(sheet, rules):
    findings = []
    for r in rules:
        if not applies_to(r, sheet):
            findings.append(dict(rule=r, status="skip", detail="本格式不适用", evidence=[]))
            continue
        kind = r["check"]["kind"]
        fn = CHECKERS.get(kind)
        if not fn:
            findings.append(dict(rule=r, status="na", detail=f"未实现的判定方式: {kind}"))
            continue
        try:
            status, detail, evidence = fn(sheet, r["check"].get("params", {}))
        except Exception as ex:
            status, detail, evidence = "na", f"判定异常: {ex}", []
        # level 控制：hint 级绝不写成确定结论
        if r.get("level") == "hint" and status in ("issue", "fail"):
            status = "suspect"
        anchors = visual.locate_anchors(sheet, status, detail, evidence)
        findings.append(dict(rule=r, status=status, detail=detail,
                             evidence=evidence, anchors=anchors))
    return findings


STATUS_META = {
    "issue": ("❌ 不符合", "缺陷"),
    "suspect": ("⚠️ 疑似", "需确认"),
    "missing": ("⚠️ 未见", "需确认"),
    "ok": ("✅ 通过", ""),
    "manual": ("🔍 人工检查项", ""),
    "na": ("— 未判定", ""),
    "skip": ("— 不适用", ""),
}


def summarize(findings, sheet):
    stat = {}
    for f in findings:
        stat[f["status"]] = stat.get(f["status"], 0) + 1
    return stat


# ---------------------------------------------------------------- 输出：Markdown
def make_md(sheet, findings, rules_meta):
    stat = summarize(findings, sheet)
    lines = []
    lines.append(f"# 图纸标准化审核 · 问题清单\n")
    lines.append(f"- 文件：`{sheet.path.name}`")
    lines.append(f"- 格式：{sheet.origin_fmt or sheet.fmt}（解析源：{sheet.fmt}）")
    lines.append(f"- 幅面：{sheet.page_mm[0]}×{sheet.page_mm[1]} mm" if sheet.page_mm else "- 幅面：未取到")
    lines.append(f"- 规则库：{rules_meta['count']} 条（{rules_meta['version']}）")
    lines.append(f"- 统计：❌不符合 {stat.get('issue',0)} ｜ ⚠️疑似/未见 {stat.get('suspect',0)+stat.get('missing',0)} ｜ ✅通过 {stat.get('ok',0)} ｜ 🔍人工项 {stat.get('manual',0)} ｜ —未判定 {stat.get('na',0)+stat.get('skip',0)}")
    lines.append("")
    order = ["issue", "suspect", "missing", "manual", "na", "ok", "skip"]
    for st in order:
        items = [f for f in findings if f["status"] == st]
        if not items:
            continue
        label = STATUS_META[st][0]
        lines.append(f"## {label}（{len(items)}）\n")
        for f in items:
            r = f["rule"]
            src = r["source"]
            tag = src["std"] if src["type"] == "gb" else "通用要求"
            lines.append(f"- **[{r['rule_id']}] {r['title']}**（{tag}｜严重度 {r['severity']}｜{label}）")
            lines.append(f"  - 判定：{f['detail']}")
            if f.get("evidence"):
                lines.append(f"  - 证据：{f['evidence']}")
            if st in ("issue", "suspect", "missing", "manual"):
                lines.append(f"  - 建议：{r['fix']}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- 输出：xlsx
def make_xlsx(sheet, findings, out_path, rules_meta):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "问题清单"
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head = ["序号", "规则ID", "类别", "依据", "条款/检索词", "问题描述", "严重度", "状态", "建议修改"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = border
    fill_warn = PatternFill("solid", fgColor="FFF2CC")
    fill_bad = PatternFill("solid", fgColor="FCE4D6")
    row = 2
    order = {"issue": 0, "suspect": 1, "missing": 1, "manual": 2, "na": 3, "ok": 4, "skip": 5}
    for f in sorted(findings, key=lambda x: order.get(x["status"], 9)):
        r = f["rule"]
        if f["status"] in ("skip",):
            continue
        src = r["source"]
        lines_text = src["std"] if src["type"] == "gb" else "通用要求"
        ws.cell(row, 1, row - 1)
        ws.cell(row, 2, r["rule_id"])
        ws.cell(row, 3, r["category"])
        ws.cell(row, 4, lines_text)
        ws.cell(row, 5, src.get("anchor", ""))
        ws.cell(row, 6, f"{r['title']}｜{f['detail']}")
        ws.cell(row, 7, r["severity"])
        ws.cell(row, 8, STATUS_META.get(f["status"], ("", ""))[0].split(" ")[-1] if f["status"] in ("issue", "suspect", "missing") else STATUS_META.get(f["status"], ("", ""))[0])
        ws.cell(row, 9, r["fix"])
        for c in ws[row]:
            c.border = border
            c.alignment = Alignment(vertical="top", wrap_text=True)
        if f["status"] == "issue":
            for c in ws[row]:
                c.fill = fill_bad
        elif f["status"] in ("suspect", "missing", "manual"):
            for c in ws[row]:
                c.fill = fill_warn
        row += 1
    for col, w in zip("ABCDEFGHI", [6, 16, 12, 20, 14, 50, 8, 10, 36]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("汇总")
    ws2.append(["项", "值"])
    ws2.append(["文件", sheet.path.name])
    ws2.append(["格式", f"{sheet.origin_fmt or sheet.fmt} → {sheet.fmt}"])
    if sheet.page_mm:
        ws2.append(["幅面(mm)", f"{sheet.page_mm[0]}×{sheet.page_mm[1]}"])
    stat = summarize(findings, sheet)
    for k, label in [("issue", "不符合"), ("suspect", "疑似"), ("missing", "未见"), ("manual", "人工检查项"), ("na", "未判定"), ("ok", "通过"), ("skip", "不适用")]:
        ws2.append([label, stat.get(k, 0)])
    ws2.append(["规则库", f"{rules_meta['count']} 条 / v{rules_meta['version']}"])
    ws2.append(["结论", "存在应修改项" if stat.get("issue") else ("存在需确认项" if stat.get("suspect") or stat.get("missing") else "未发现自动判定不合规项（人工项未全部确认前不得视为通过）")])
    ws2.column_dimensions["A"].width = 16
    ws2.column_dimensions["B"].width = 60
    ws2["A1"].font = Font(bold=True)
    ws2["B1"].font = Font(bold=True)
    wb.save(str(out_path))


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description="图纸标准化审核引擎（单张）")
    ap.add_argument("file")
    ap.add_argument("--out", default=None)
    ap.add_argument("--rules-dir", default=None)
    ap.add_argument("--max-items", type=int, default=0)
    ap.add_argument("--no-image", action="store_true", help="不渲染底图 PNG")
    ap.add_argument("--no-html", action="store_true", help="不生成单文件气泡报告 HTML")
    args = ap.parse_args()

    src = Path(args.file)
    if not src.exists():
        print(f"找不到文件: {src}", file=sys.stderr)
        return 2
    rules = load_rules(args.rules_dir)
    registry = load_registry()
    rules_meta = {"count": len(rules), "version": "0.1"}

    try:
        sheets = load_sheet(src)
    except RuntimeError as ex:
        if str(ex) == "NEED_CONVERTER":
            print(DWG_HELP)
            return 3
        print(f"无法解析: {ex}", file=sys.stderr)
        return 2

    sheet = sheets[0]
    visual.backfill_norm_coords(sheet)
    findings = run_sheet(sheet, rules)
    out_dir = Path(args.out) if args.out else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"审核_{src.stem}"
    md_path = out_dir / (base + ".md")
    json_path = out_dir / (base + ".json")
    xlsx_path = out_dir / (base + ".xlsx")

    # 底图渲染：与坐标归一化共用 sheet.extents，保证气泡与像素严格对齐
    if not args.no_image:
        sheet.base_image = visual.render_base_image(sheet, out_dir / (base + "_base.png"))

    md = make_md(sheet, findings, rules_meta)
    md_path.write_text(md, encoding="utf-8")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"file": str(src), "format": sheet.fmt, "origin_fmt": sheet.origin_fmt,
                   "page_mm": sheet.page_mm, "rules": rules_meta,
                   "visual": {
                       "base_image": sheet.base_image,
                       "coord_system": "normalized-top-left",
                       "extents": sheet.extents,
                       "flip_y": sheet.fmt == "dxf",
                       "text_index": visual.anchor_index(sheet),
                   },
                   "findings": [{"rule_id": f["rule"]["rule_id"], "status": f["status"],
                                 "detail": f["detail"], "evidence": f.get("evidence", []),
                                 "anchors": f.get("anchors", []),
                                 "severity": f["rule"]["severity"], "level": f["rule"]["level"]}
                                for f in findings]}, f, ensure_ascii=False, indent=2)
    make_xlsx(sheet, findings, xlsx_path, rules_meta)
    html_path = None
    if not args.no_html:
        html_path = make_report_html.make_html(json_path)

    stat = summarize(findings, sheet)
    n_anchor = sum(1 for f in findings if f.get("anchors"))
    print(f"[ok] {src.name} → {md_path.name} / {json_path.name} / {xlsx_path.name}"
          + (f" / {html_path.name}" if html_path else ""))
    print(f"  底图: {sheet.base_image or '未生成（不影响文本清单）'} ｜ 自动定位条目: {n_anchor}")
    print("  统计: " + " ｜ ".join(f"{k}={v}" for k, v in sorted(stat.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
