#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
图纸标准化审核 - 结果自检（verify）

用法:
    python verify.py <审核输出目录> [--name 报告名] [--rules-dir 规则目录]

自检项:
  R*  规则库完整性（重复ID、标准号未登记、字段缺失、枚举非法、判定方式未实现）
  A*  报告完整性（findings 是否覆盖全部规则、状态/等级合法性、hint 不得出“确定不合规”）
  X*  交付物检查（md/json/xlsx 是否齐备、xlsx 是否含“汇总”并写入结论）
  V*  坐标与底图检查（visual 段、坐标系声明、extents、底图文件、anchors 合法性）
  H*  单文件气泡网页检查（HTML 齐备、内嵌底图、关键分区、无外部依赖、占位符已替换）
"""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "assets"
ALLOWED_KINDS = {"sheet_size", "frame_margin", "ratio_series", "text_height", "layer_lineweight",
                 "layer_linetype", "layer_standard", "text_present", "regex", "title_field",
                 "sign_field", "seq_continuous", "doc_no_match", "manual"}
REQUIRED_RULE_FIELDS = ["rule_id", "category", "source", "title", "requirement", "applies",
                        "check", "severity", "level", "fix"]
ALLOWED_STATUS = {"ok", "issue", "suspect", "missing", "manual", "na", "skip"}
ALLOWED_SEV = {"A", "B", "C"}
ALLOWED_LEVEL = {"confirmed", "hint"}


def load_rules(rules_dir):
    d = Path(rules_dir) if rules_dir else ASSETS
    rules, errors = [], []
    for p in sorted(d.glob("rules_*.json")):
        obj = json.loads(p.read_text(encoding="utf-8"))
        rules += obj.get("rules", [])
    return rules


def check_rules(rules, registry):
    errors, warns = [], []
    seen = {}
    for r in rules:
        rid = r.get("rule_id", "?")
        for f in REQUIRED_RULE_FIELDS:
            if f not in r or r[f] in ("", None, []):
                errors.append(f"[R1] {rid} 缺字段 {f}")
        if rid in seen:
            errors.append(f"[R2] rule_id 重复: {rid}")
        seen[rid] = 1
        sev = r.get("severity")
        if sev not in ALLOWED_SEV:
            errors.append(f"[R3] {rid} severity 非法: {sev}")
        lv = r.get("level")
        if lv not in ALLOWED_LEVEL:
            errors.append(f"[R3] {rid} level 非法: {lv}")
        src = r.get("source", {})
        if src.get("type") == "gb":
            if src.get("std") not in registry:
                errors.append(f"[R4] {rid} 引用了未登记的标准: {src.get('std')}")
        elif src.get("type") == "practice":
            pass
        else:
            errors.append(f"[R4] {rid} source.type 非法: {src.get('type')}")
        kind = r.get("check", {}).get("kind")
        if kind not in ALLOWED_KINDS:
            errors.append(f"[R5] {rid} check.kind 未实现: {kind}")
    return errors, warns


def check_report(out_dir, base, rules):
    errors, warns = [], []
    jp = out_dir / (base + ".json")
    if not jp.exists():
        errors.append(f"[A1] 缺少 {jp.name}")
        return errors, warns
    obj = json.loads(jp.read_text(encoding="utf-8"))
    findings = obj.get("findings", [])
    rule_ids = [r["rule_id"] for r in rules]
    by_id = {f["rule_id"]: f for f in findings}
    missing = [rid for rid in rule_ids if rid not in by_id]
    if missing:
        errors.append(f"[A2] 报告未覆盖 {len(missing)} 条规则: {missing[:5]}")
    for f in findings:
        rid = f.get("rule_id")
        st = f.get("status")
        if st not in ALLOWED_STATUS:
            errors.append(f"[A3] {rid} 状态非法: {st}")
        if not f.get("detail"):
            errors.append(f"[A4] {rid} 缺少判定说明")
        if f.get("level") == "hint" and st == "issue":
            errors.append(f"[A5] {rid} level=hint 却给出确定结论(issue)，违反等级约束")
    return errors, warns


def check_outputs(out_dir, base):
    errors, warns = [], []
    md = out_dir / (base + ".md")
    xl = out_dir / (base + ".xlsx")
    for p in (md, xl):
        if not p.exists():
            errors.append(f"[X1] 缺少交付物 {p.name}")
            continue
        if p.stat().st_size == 0:
            errors.append(f"[X2] {p.name} 为 0 字节")
    if md.exists():
        t = md.read_text(encoding="utf-8")
        if "人工检查项" not in t:
            warns.append("[X3] md 未列出人工检查项")
        if "问题清单" not in t:
            errors.append("[X4] md 缺少标题")
    if xl.exists():
        try:
            from openpyxl import load_workbook
            wb = load_workbook(str(xl), read_only=True)
            if "汇总" not in wb.sheetnames:
                errors.append("[X5] xlsx 缺少“汇总”工作表")
            ws = wb["汇总"]
            vals = [str(c.value or "") for row in ws.iter_rows(values_only=True) for c in []]
            texts = "\n".join(str(x) for row in ws.iter_rows(values_only=True) for x in row if x)
            if "结论" not in texts:
                errors.append("[X6] xlsx 未写结论")
            wb.close()
        except Exception as ex:
            errors.append(f"[X7] 打不开 xlsx: {ex}")
    return errors, warns


NO_ANCHOR_STATUS = {"manual", "na", "skip"}


def check_visual(out_dir, base, obj):
    """坐标与底图自检：坐标归一化声明、extents、底图文件、anchors 不越界不编造。"""
    errors, warns = [], []
    vis = obj.get("visual")
    if not isinstance(vis, dict):
        errors.append("[V1] json 缺少 visual 坐标段")
        return errors, warns
    if vis.get("coord_system") != "normalized-top-left":
        errors.append("[V2] visual.coord_system 非法（应为 normalized-top-left）")
    ext = vis.get("extents")
    if (not isinstance(ext, list) or len(ext) != 4
            or not all(isinstance(x, (int, float)) for x in ext)
            or ext[2] <= ext[0] or ext[3] <= ext[1]):
        errors.append("[V3] visual.extents 非法")
    bi = vis.get("base_image")
    if bi:
        p = out_dir / bi
        if not p.exists() or p.stat().st_size == 0:
            errors.append(f"[V4] 底图文件缺失或为空: {bi}")
    else:
        warns.append("[V4] 未生成底图 PNG（气泡网页无底图）")
    for t in vis.get("text_index", []):
        for k in ("nx", "ny"):
            v = t.get(k)
            if v is not None and not (0 <= v <= 1):
                errors.append(f"[V5] text_index 坐标越界 {k}={v}")
                break
    for f in obj.get("findings", []):
        anchors = f.get("anchors", [])
        st = f.get("status")
        if st in NO_ANCHOR_STATUS and anchors:
            errors.append(f"[V6] {f.get('rule_id')} 状态={st} 却带坐标（不得为人工/未判定项编造位置）")
        for a in anchors:
            if not isinstance(a, dict):
                errors.append(f"[V7] {f.get('rule_id')} anchor 结构非法")
                continue
            nx, ny = a.get("nx"), a.get("ny")
            if not isinstance(nx, (int, float)) or not isinstance(ny, (int, float)) or not (0 <= nx <= 1 and 0 <= ny <= 1):
                errors.append(f"[V7] {f.get('rule_id')} anchor 坐标越界: ({nx},{ny})")
    return errors, warns


HTML_MARKERS = ['id="baseImg"', 'id="bubbleLayer"', 'id="generics"',
                'id="opinions"', 'id="pendings"', 'id="btnExport"']


def check_html(out_dir, base, obj):
    """单文件气泡网页自检：文件齐备、内嵌底图、分区齐全、无外部依赖。"""
    errors, warns = [], []
    hp = out_dir / (base + ".html")
    if not hp.exists():
        errors.append(f"[H1] 缺少气泡网页交付物 {hp.name}")
        return errors, warns
    if hp.stat().st_size == 0:
        errors.append(f"[H2] {hp.name} 为 0 字节")
        return errors, warns
    t = hp.read_text(encoding="utf-8", errors="replace")
    for m in HTML_MARKERS:
        if m not in t:
            errors.append(f"[H3] {hp.name} 缺少页面结构 {m}")
    if "GENERIC_HINT_PLACEHOLDER" in t or "__DATA__" in t:
        errors.append(f"[H4] {hp.name} 存在未替换的占位符")
    if 'fetch(' in t or 'http://' in t or 'https://' in t:
        errors.append(f"[H5] {hp.name} 含外部网络依赖（须单文件离线可用）")
    vis = obj.get("visual") or {}
    if vis.get("base_image") and 'data:image/png;base64,' not in t:
        errors.append(f"[H6] {hp.name} 未内嵌底图 base64")
    return errors, warns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--name", default=None)
    ap.add_argument("--rules-dir", default=None)
    a = ap.parse_args()
    out_dir = Path(a.out_dir)
    registry_p = ASSETS / "standards_registry.json"
    registry = {}
    if registry_p.exists():
        registry = {x["std"]: x for x in json.loads(registry_p.read_text(encoding="utf-8")).get("registry", [])}
    rules = load_rules(a.rules_dir)
    errors, warns = [], []
    e, w = check_rules(rules, registry); errors += e; warns += w
    bases = [a.name] if a.name else sorted({p.stem for p in out_dir.glob("审核_*.json")})
    if not bases:
        errors.append("[A0] 输出目录中未找到 审核_*.json")
    for b in bases:
        e, w = check_report(out_dir, b, rules); errors += e; warns += w
        e, w = check_outputs(out_dir, b); errors += e; warns += w
        obj = json.loads((out_dir / (b + ".json")).read_text(encoding="utf-8"))
        e, w = check_visual(out_dir, b, obj); errors += e; warns += w
        e, w = check_html(out_dir, b, obj); errors += e; warns += w
    for x in warns:
        print("WARN", x)
    for x in errors:
        print("FAIL", x)
    print(f"rules={len(rules)}  reports={len(bases)}  errors={len(errors)}  warns={len(warns)}")
    print("PASS" if not errors else "FAILED")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
