# 规则库字段说明与扩展指南

## 1. 文件组织

```
assets/
  standards_registry.json     # 35 项国标登记表（规则只能引用这里登记的标准号）
  rules_sheet.json            # 图面要素  56 条
  rules_annotation.json       # 标注规范  101 条
  rules_management.json       # 图样管理  46 条（含 32 条 practice）
```

- 文件名必须 `rules_*.json`，加载器按文件名排序读取所有 `rules_*.json`。
- 每个文件顶层：`{"schema": "drawing-audit-rules/1", "version", "updated", "note", "rules": [...]}`。
- 新增类别/新规则文件即可，不必改脚本；`rule_id` 全库唯一（`verify.py` R2 会拦）。

## 2. 单条规则字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `rule_id` | ✔ | 形如 `GB14689-01` / `PRAC-01`，全局唯一 |
| `category` | ✔ | `图面要素` / `标注规范` / `图样管理` |
| `source` | ✔ | `{"type":"gb","std":"GB/T 14689-2008","clause":"","anchor":"幅面"}`；无国标依据写 `"type":"practice","std":""` |
| `title` | ✔ | 一行结论式标题（问题清单直接显示） |
| `requirement` | ✔ | **条款要点转写**（不是标准原文），越过审核员也能看懂 |
| `applies` | ✔ | 适用格式数组：`["dxf","pdf"]` / `["dxf"]` / `["pdf"]` |
| `check` | ✔ | `{"kind": "...", "params": {...}}` |
| `severity` | ✔ | `A` 不能放行 / `B` 须修改 / `C` 建议 |
| `level` | ✔ | `confirmed` 可下结论 / `hint` 只能出"疑似" |
| `fix` | ✔ | 一句话改法（问题清单显示） |

> `clause` 是否填：没有正版标准文本前**保持空串**。有文本时按 `anchor` 检索词定位后补条款号，不得凭记忆猜。

## 3. `check.kind` 一览（audit.py 已实现）

| kind | params 关键字段 | 判定方式 | 能用于 |
|---|---|---|---|
| `sheet_size` | `allowed_mm`+`tolerance_mm`，或 `mode:"orientation"`+`expect` | 页面/图框外框尺寸对比标准幅面 | PDF 页面、DXF 图框包围盒 |
| `frame_margin` | `binding_mm` / `non_binding_mm` | 当前返回「未判定」（缺纸边数据） | — |
| `ratio_series` | `allowed` | 从全文抓 `x:y` 比例，看是否在标准系列 | PDF/DXF 文字 |
| `text_height` | `series_mm` / `min_mm` | 字高是否在标准字高系列；PDF 按 1:1 换算 mm | DXF TEXT/MTEXT、PDF span size |
| `layer_lineweight` | `series_mm` / `ratio` / `detect_outliers` | 图层线宽是否标准线宽组 | DXF |
| `layer_linetype` | `allowed` | 图层线型是否为标准线型（含同义名） | DXF |
| `layer_standard` | `forbidden_layers` / `expected` | 0/Defpoints 层是否画了实体；图层用途命中 | DXF |
| `text_present` | `patterns`（任一命中即通过）、可选 `scope:"assembly"` | 文字层是否出现规定表述 | 全文文字 |
| `regex` | `patterns`（识别→只给线索，状态记 na）或 `forbidden`（命中→suspect） | 标注写法的正则检查；patterns 只作线索不下结论 | 全文文字 / 标注文字 |
| `title_field` | `required`（字段名，支持别名表） | 标题栏字段标签/块属性是否存在 | 全文文字 + DXF 块属性 |
| `sign_field` | `required_sign` / `change_zone` | 签署/更改区字段标签是否存在 | 全文文字 |
| `seq_continuous` | — | 当前返回「未判定」（未做序号提取） | — |
| `doc_no_match` | — | 文件名中的编号是否在图面出现 | 文件名 + 文字 |
| `manual` | `hint` | 直接输出为「人工检查项」，不下结论 | 全部 |

参数写法示例（`text_present`）：

```json
{"kind": "text_present", "params": {"patterns": ["未注公差", "GB/T 1804"], "scope": "assembly"}}
```

## 4. `level` 的意义（抗幻觉的关键）

- `confirmed`：**图面有就是有、缺就是缺**的硬事实（如"未注公差声明"、"标题栏字段"、"序号连续"）。缺 → `missing`，报为"未见，需确认"。
- `hint`：需要看图层语义/几何关系/设计意图，脚本只能给线索。**即使命中 forbidden 也只能出 `suspect`**（audit.py 强制、verify.py A5 兜底拦截）。

## 5. 企业自定义规则

把公司自有规范写进新文件 `assets/rules_custom.json`：

```json
{
  "schema": "drawing-audit-rules/1",
  "version": "1.0",
  "rules": [
    {
      "rule_id": "CUSTOM-001",
      "category": "图面要素",
      "source": {"type": "custom", "std": "QP-QA-001 图纸绘制规定", "clause": "5.2", "anchor": "图层命名"},
      "title": "图层命名应符合公司图纸绘制规定",
      "requirement": "……公司规定的要求（用自己的话写判定要点）……",
      "applies": ["dxf"],
      "check": {"kind": "manual", "params": {"hint": "按 QP-QA-001 图层命名表核对"}},
      "severity": "B",
      "level": "hint",
      "fix": "改图层名并同步改标注样式。"
    }
  ]
}
```

注意：`source.type` 用 `custom` 时 `verify.py` 不校验 `std` 是否在国标登记表（R4 只查 `gb`）。新增文件后重跑 `verify.py`，并更新 `rules` 条数说明。

## 6. 数值表在哪

- GB/T 1804 的 f/m/c/v 未注公差数值、GB/T 1184 未注几何公差值、GB/T 14689 幅面尺寸、GB/T 4457.4 线宽组、GB/T 14691 字高系列、GB/T 14690 比例系列，目前**内嵌在对应规则的 `params` 里**（`allowed_mm` / `series_mm` / `allowed`），改参数即改判定门槛。
