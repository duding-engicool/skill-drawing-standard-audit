#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
图纸标准化审核 - 单文件气泡网页报告生成器

用法:
    python make_report_html.py <审核_xxx.json> [--out <报告.html>]

把审核 JSON + 底图 PNG 合成一个独立 HTML（底图内嵌 base64，无 fetch、无外部依赖，双击即开）：
  - 通用检查点（manual）置顶，无编号、无气泡，可「转为图纸核查点」
  - 自动判定项按序号气泡标在图纸上，气泡与下方审核意见双向联动
  - 人工贴点：点「添加核查点」或「转为图纸核查点」后在图纸上点选位置，生成带编号的气泡与意见
  - 人工核实结论：逐条勾选「确认合格 / 确认问题」并可写备注，支持导出核实结果 JSON
  - 判定语义不混说：hint/疑似/未见只写「需确认」，na/skip 不计通过
"""

import argparse
import base64
import json
import sys
from pathlib import Path

STATUS_LABEL = {
    "issue": ("❌ 不符合", "issue"),
    "suspect": ("⚠️ 疑似", "warn"),
    "missing": ("⚠️ 未见", "warn"),
    "manual": ("🔍 人工检查项", "generic"),
    "na": ("— 未判定", "muted"),
    "ok": ("✅ 通过", "ok"),
    "skip": ("— 不适用", "muted"),
}
GENERIC_HINT = "通用性问题（不对应唯一图纸位置，不编气泡编号）"


def _b64_png(path):
    try:
        data = Path(path).read_bytes()
        return "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    except Exception:
        return ""


def build_data(obj, base_dir):
    """把审核 JSON 转成网页所需的数据结构。"""
    vis = obj.get("visual") or {}
    img_rel = vis.get("base_image")
    img_src = _b64_png(base_dir / img_rel) if img_rel else ""

    items, generics, pending, others = [], [], [], []
    seq = 0
    for f in obj.get("findings", []):
        st = f.get("status", "na")
        label, tone = STATUS_LABEL.get(st, ("—", "muted"))
        src = f.get("source") or {}
        std = src.get("std", "") if src.get("type") == "gb" else "通用要求"
        row = {
            "rule_id": f.get("rule_id", ""),
            "status": st,
            "label": label,
            "tone": tone,
            "severity": f.get("severity", ""),
            "level": f.get("level", ""),
            "category": f.get("category", ""),
            "std": std,
            "anchor_text": src.get("anchor", ""),
            "title": f.get("title", ""),
            "detail": f.get("detail", ""),
            "evidence": f.get("evidence") or [],
            "fix": f.get("fix", ""),
            "anchors": f.get("anchors") or [],
            "origin": "auto",
            "conclusion": "",
            "note": "",
        }
        if st == "manual":
            row["generic_hint"] = GENERIC_HINT
            generics.append(row)
        elif st in ("issue", "suspect", "missing") and row["anchors"]:
            seq += 1
            row["no"] = seq
            items.append(row)
        elif st in ("issue", "suspect", "missing"):
            # 判定有问题但无真实坐标：不编造位置，列在待定位区供人工贴点
            pending.append(row)
        else:
            others.append(row)

    stat = {}
    for f in obj.get("findings", []):
        stat[f.get("status", "na")] = stat.get(f.get("status", "na"), 0) + 1

    return {
        "file": Path(obj.get("file", "")).name,
        "format": obj.get("origin_fmt") or obj.get("format", ""),
        "page_mm": obj.get("page_mm"),
        "rules_count": (obj.get("rules") or {}).get("count"),
        "rules_version": (obj.get("rules") or {}).get("version"),
        "stat": stat,
        "base_image": img_src,
        "coord_system": vis.get("coord_system", "normalized-top-left"),
        "text_index": vis.get("text_index") or [],
        "items": items,
        "generics": generics,
        "pending": pending,
        "others": others,
        "conclusion_text": _conclusion_text(stat),
    }


def _conclusion_text(stat):
    issue = stat.get("issue", 0)
    warn = stat.get("suspect", 0) + stat.get("missing", 0)
    manual = stat.get("manual", 0)
    na = stat.get("na", 0) + stat.get("skip", 0)
    if issue:
        core = f"存在应修改项（{issue} 条），建议修改后重新送审。"
    elif warn:
        core = f"未发现确定不合规项；有 {warn} 条需确认（疑似/未见），确认前不得视为通过。"
    else:
        core = "未发现自动判定不合规项（人工项未全部确认前不得视为通过）。"
    return core + f" 人工项 {manual} 条需逐项确认；未判定/不适用 {na} 条不等于通过。"


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root{
  --brand:#C8102E; --ink:#1f2937; --sub:#6b7280; --line:#e5e7eb; --bg:#f4f6f8;
  --issue:#C8102E; --warn:#d97706; --manual:#2563eb; --ok:#15803d; --muted:#9ca3af;
  --card:#ffffff;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Microsoft YaHei","SimHei",system-ui,sans-serif;font-size:14px;line-height:1.7}
.wrap{max-width:1400px;margin:0 auto;padding:20px}
header{background:var(--card);border-top:4px solid var(--brand);border-radius:6px;padding:18px 22px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
h1{margin:0 0 8px;font-size:22px;color:var(--brand)}
.meta{display:flex;flex-wrap:wrap;gap:8px 22px;color:var(--sub);font-size:13px}
.stat{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.chip{padding:3px 10px;border-radius:14px;background:#f3f4f6;font-size:12px;border:1px solid var(--line)}
.chip.issue{background:#fee2e2;color:#991b1b;border-color:#fecaca}
.chip.warn{background:#fef3c7;color:#92400e;border-color:#fde68a}
.chip.manual{background:#dbeafe;color:#1e40af;border-color:#bfdbfe}
.concl{margin-top:10px;padding:9px 12px;background:#fff7ed;border-left:3px solid var(--warn);border-radius:3px;font-size:13px}
.bar{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
button{cursor:pointer;border:1px solid var(--line);background:#fff;color:var(--ink);padding:7px 13px;border-radius:4px;font-size:13px;font-family:inherit}
button:hover{border-color:var(--brand);color:var(--brand)}
button.primary{background:var(--brand);border-color:var(--brand);color:#fff}
button.primary:hover{background:#a50d26;color:#fff}
button.active{background:var(--manual);border-color:var(--manual);color:#fff}
button.mini{padding:3px 8px;font-size:12px}
section.panel{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:16px 20px;margin-bottom:16px}
h2{margin:0 0 10px;font-size:16px;border-left:3px solid var(--brand);padding-left:9px}
.hint{color:var(--sub);font-size:12px;margin:-4px 0 10px}
.canvas-box{overflow:auto;background:#eef1f4;border:1px solid var(--line);border-radius:4px;padding:14px;text-align:center}
.canvas{position:relative;display:inline-block;line-height:0;background:#fff;box-shadow:0 1px 6px rgba(0,0,0,.15)}
.canvas img{display:block;width:100%;height:auto;max-width:none;user-select:none}
.canvas.picking{cursor:crosshair}
.canvas.picking:after{content:"点击图纸放置气泡";position:absolute;top:8px;right:8px;background:rgba(37,99,235,.9);color:#fff;padding:3px 9px;border-radius:3px;font-size:12px;line-height:1.6}
.bubble{position:absolute;transform:translate(-50%,-50%);width:30px;height:30px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  color:#fff;font-weight:700;font-size:13px;line-height:1;box-shadow:0 2px 6px rgba(0,0,0,.35);cursor:pointer;border:2px solid #fff;z-index:3;transition:transform .12s}
.bubble:hover{transform:translate(-50%,-50%) scale(1.18)}
.bubble.selected{outline:3px solid #111;outline-offset:2px;z-index:5}
.bubble.issue{background:var(--issue)} .bubble.warn{background:var(--warn)}
.bubble.manual{background:var(--manual)} .bubble.pass{background:var(--ok)} .bubble.bad{background:#7f1d1d}
.no-image{padding:36px;color:var(--sub)}
.opinion{border:1px solid var(--line);border-left:4px solid var(--line);border-radius:4px;padding:11px 14px;margin-bottom:10px;background:#fff;scroll-margin-top:16px}
.opinion.issue{border-left-color:var(--issue)} .opinion.warn{border-left-color:var(--warn)}
.opinion.manual,.opinion.pending{border-left-color:var(--manual)}
.opinion.selected{box-shadow:0 0 0 2px #111;background:#fafafa}
.op-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:5px}
.no{display:inline-flex;align-items:center;justify-content:center;min-width:26px;height:26px;padding:0 6px;border-radius:13px;background:var(--ink);color:#fff;font-weight:700;font-size:12px}
.no.issue{background:var(--issue)} .no.warn{background:var(--warn)} .no.manual{background:var(--manual)}
.tag{font-size:12px;padding:2px 7px;border-radius:3px;background:#f3f4f6;color:var(--sub)}
.tag.issue{background:#fee2e2;color:#991b1b} .tag.warn{background:#fef3c7;color:#92400e}
.tag.manual{background:#dbeafe;color:#1e40af} .tag.ok{background:#dcfce7;color:#166534}
.op-title{font-weight:700;font-size:14px}
.op-body{font-size:13px;color:#374151}
.op-body div{margin:2px 0}
.kv{color:var(--sub)}
.verdict{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:8px;padding-top:8px;border-top:1px dashed var(--line)}
.verdict label{font-size:12px;color:var(--sub)}
.verdict input[type=radio]{accent-color:var(--brand)}
.verdict input[type=text]{flex:1;min-width:180px;padding:4px 8px;border:1px solid var(--line);border-radius:3px;font-size:12px;font-family:inherit}
details summary{cursor:pointer;font-weight:600;color:var(--sub)}
.empty{color:var(--sub);font-size:13px;padding:8px 0}
@media print{.bar,.mini{display:none}body{background:#fff}section.panel{break-inside:avoid}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>图纸标准化审核 · 气泡标注报告</h1>
  <div class="meta" id="meta"></div>
  <div class="stat" id="stat"></div>
  <div class="concl" id="concl"></div>
</header>

<div class="bar">
  <button id="btnPick" class="primary">＋ 添加人工核查点</button>
  <button id="btnCancel" style="display:none">取消贴点</button>
  <button id="btnExport">导出核实结果（JSON）</button>
  <button id="btnPrint">打印 / 存为 PDF</button>
  <span class="hint" id="pickHint" style="margin:0;align-self:center"></span>
</div>

<section class="panel" id="genericPanel">
  <h2>一、通用检查点（无编号 · 通用性问题）</h2>
  <p class="hint">以下为跨图纸通用核查点，不对应唯一位置，因此不编气泡编号。可逐项给出人工核实结论，或点「转为图纸核查点」后在图纸上贴点。</p>
  <div id="generics"></div>
</section>

<section class="panel" id="drawingPanel">
  <h2>二、图纸气泡标注</h2>
  <p class="hint">序号与下方审核意见一一对应；点气泡定位意见，点意见高亮气泡。自动项由图纸实体真实坐标生成，人工项由贴点产生。</p>
  <div class="canvas-box">
    <div class="canvas" id="canvas">
      <img id="baseImg" alt="图纸底图">
      <div id="bubbleLayer"></div>
    </div>
    <div id="noImage" class="no-image" style="display:none">底图未生成（不影响编号意见与人工核实结论）</div>
  </div>
</section>

<section class="panel" id="opinionPanel">
  <h2>三、审核意见（按序号）</h2>
  <div id="opinions"></div>
</section>

<section class="panel" id="pendingPanel">
  <h2>四、待定位问题（有判定、无自动坐标）</h2>
  <p class="hint">以下条目已判为需确认/不符合，但未从图纸文字取到真实坐标，不编造位置；点「定位到图纸」后贴点即可获得序号与气泡。</p>
  <div id="pendings"></div>
</section>

<section class="panel">
  <details>
    <summary>五、通过 / 未判定 / 不适用（<span id="otherCount">0</span> 条，未审不等于通过）</summary>
    <div id="others" style="margin-top:10px"></div>
  </details>
</section>
</div>

<script>
const DATA = __DATA__;
let items = DATA.items.slice();
let generics = DATA.generics.slice();
let pendings = DATA.pending.slice();
let others = DATA.others.slice();
let picking = null;   // {mode:'new'|'generic'|'pending', ref:object|null}
let selectedNo = null;

const $ = id => document.getElementById(id);
const esc = s => String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function initMeta(){
  const pm = DATA.page_mm ? `${DATA.page_mm[0]}×${DATA.page_mm[1]} mm` : '未取到';
  $('meta').innerHTML = [
    `<span>文件：<b>${esc(DATA.file)}</b></span>`,
    `<span>格式：${esc(DATA.format||'-')}</span>`,
    `<span>幅面：${pm}</span>`,
    `<span>规则库：${DATA.rules_count||'-'} 条 / v${esc(DATA.rules_version||'-')}</span>`,
    `<span>气泡编号：<b id="bubbleCount">0</b></span>`
  ].join('');
  const st = DATA.stat||{};
  const chips = [
    ['issue','❌不符合',st.issue||0],['suspect','⚠️疑似',st.suspect||0],
    ['missing','⚠️未见',st.missing||0],['manual','🔍人工项',st.manual||0],
    ['na','—未判定',st.na||0],['ok','✅通过',st.ok||0],['skip','—不适用',st.skip||0]
  ];
  $('stat').innerHTML = chips.map(([c,l,n])=>`<span class="chip ${c}">${l} ${n}</span>`).join('');
  $('concl').textContent = DATA.conclusion_text || '';
  $('otherCount').textContent = others.length;
  if(DATA.base_image){ $('baseImg').src = DATA.base_image; }
  else { $('canvas').style.display='none'; $('noImage').style.display='block'; }
  render();
}

function verdictHtml(o, compact){
  const val = o.conclusion||'';
  return `<div class="verdict">
    <label>人工核实结论：</label>
    <label><input type="radio" name="v_${o.uid}" value="pass" ${val==='pass'?'checked':''}> 确认合格</label>
    <label><input type="radio" name="v_${o.uid}" value="bad" ${val==='bad'?'checked':''}> 确认问题</label>
    <input type="text" placeholder="核实备注（可选）" value="${esc(o.note||'')}">
    ${compact?'':''}
  </div>`;
}

function assignUid(){
  let n = 1;
  [...items,...generics,...pendings].forEach(o=>{ o.uid = 'u' + (n++); });
}

function render(){
  assignUid();
  // 序号气泡与意见同步
  items.forEach((o,i)=>{ o.no = i+1; });
  $('bubbleCount').textContent = items.length;

  // 1. 通用检查点：无编号、无气泡
  $('generics').innerHTML = generics.length ? generics.map(o=>`
    <div class="opinion manual" data-uid="${o.uid}">
      <div class="op-head"><span class="tag manual">${esc(o.label)}</span>
        <span class="op-title">${esc(o.title||o.rule_id)}</span>
        <span class="tag">${esc(o.rule_id)}</span>
        <span class="tag">${esc(o.std)}</span>
        <span class="kv">${esc(GENERIC_HINT_PLACEHOLDER)}</span>
        <button class="mini" data-act="pick-generic" data-uid="${o.uid}">转为图纸核查点</button>
      </div>
      <div class="op-body"><div>${esc(o.detail||'')}</div>
        ${o.fix?`<div class="kv">建议：${esc(o.fix)}</div>`:''}</div>
      ${verdictHtml(o,true)}
    </div>`).join('') : '<div class="empty">无通用检查点</div>';

  // 2. 气泡层
  $('bubbleLayer').innerHTML = items.flatMap(o =>
    (o.anchors||[]).map(a=>`<div class="bubble ${bubbleTone(o)} ${selectedNo===o.no?'selected':''}"
      style="left:${(a.nx*100).toFixed(3)}%;top:${(a.ny*100).toFixed(3)}%"
      data-no="${o.no}" title="序号 ${o.no}：${esc(o.title||o.rule_id)}">${o.no}</div>`)
  ).join('');

  // 3. 编号审核意见
  $('opinions').innerHTML = items.length ? items.map(o=>`
    <div class="opinion ${o.tone} ${selectedNo===o.no?'selected':''}" id="op_${o.no}" data-no="${o.no}" data-uid="${o.uid}">
      <div class="op-head"><span class="no ${o.tone}">${o.no}</span>
        <span class="tag ${o.tone}">${esc(o.label)}</span>
        <span class="op-title">${esc(o.title||o.rule_id)}</span>
        <span class="tag">${esc(o.rule_id)}</span>
        <span class="tag">${esc(o.std)}</span>
        ${o.severity?`<span class="tag">严重度 ${esc(o.severity)}</span>`:''}
        ${o.anchor_text?`<span class="kv">检索词：${esc(o.anchor_text)}</span>`:''}
        <span class="kv">${o.origin==='manual'?'人工贴点':'自动定位'}</span>
      </div>
      <div class="op-body">
        <div>${esc(o.detail||'')}</div>
        ${(o.evidence||[]).length?`<div class="kv">证据：${esc(o.evidence.join('；'))}</div>`:''}
        ${o.fix?`<div class="kv">建议：${esc(o.fix)}</div>`:''}
        ${(o.anchors||[]).length?`<div class="kv">图纸坐标：${
          o.anchors.map(a=>`(${Math.round(a.nx*100)}%, ${Math.round(a.ny*100)}%)${a.text?' · '+esc(a.text):''}`).join('；')
        }</div>`:''}
      </div>
      ${verdictHtml(o,false)}
    </div>`).join('') : '<div class="empty">暂无带编号的图纸问题；可从「通用检查点」或「待定位问题」转为图纸核查点。</div>';

  // 4. 待定位问题
  $('pendings').innerHTML = pendings.length ? pendings.map(o=>`
    <div class="opinion pending" data-uid="${o.uid}">
      <div class="op-head"><span class="tag ${o.tone}">${esc(o.label)}</span>
        <span class="op-title">${esc(o.title||o.rule_id)}</span>
        <span class="tag">${esc(o.rule_id)}</span>
        <button class="mini" data-act="pick-pending" data-uid="${o.uid}">定位到图纸</button>
      </div>
      <div class="op-body"><div>${esc(o.detail||'')}</div></div>
    </div>`).join('') : '<div class="empty">无待定位问题</div>';

  // 5. 其它
  $('others').innerHTML = others.length ? others.map(o=>
    `<div style="padding:3px 0;font-size:12px;color:var(--sub)">${esc(o.rule_id)} · ${esc(o.label)} · ${esc(o.detail||'')}</div>`
  ).join('') : '<div class="empty">无</div>';

  bindEvents();
}

function bubbleTone(o){
  if(o.conclusion==='pass') return 'pass';
  if(o.conclusion==='bad') return 'bad';
  return o.tone;
}

function selectNo(no){
  selectedNo = no;
  document.querySelectorAll('.bubble').forEach(b=>b.classList.toggle('selected', +b.dataset.no===no));
  document.querySelectorAll('#opinions .opinion').forEach(d=>d.classList.toggle('selected', +d.dataset.no===no));
  const el = $('op_'+no);
  if(el) el.scrollIntoView({behavior:'smooth',block:'center'});
}

function setPicking(p){
  picking = p;
  const on = !!p;
  $('canvas').classList.toggle('picking',on);
  $('btnCancel').style.display = on?'':'none';
  $('pickHint').textContent = on ? '贴点模式：请在图纸上点击对应位置' : '';
}

function bindEvents(){
  document.querySelectorAll('.bubble').forEach(b=>b.addEventListener('click',e=>{
    e.stopPropagation(); selectNo(+b.dataset.no);
  }));
  document.querySelectorAll('#opinions .opinion').forEach(d=>d.addEventListener('click',e=>{
    if(e.target.tagName==='INPUT') return;
    selectNo(+d.dataset.no);
  }));
  document.querySelectorAll('[data-act]').forEach(b=>b.addEventListener('click',e=>{
    e.stopPropagation();
    const o = [...generics,...pendings].find(x=>x.uid===b.dataset.uid);
    if(o) setPicking({mode:b.dataset.act==='pick-generic'?'generic':'pending', ref:o});
  }));
  document.querySelectorAll('.verdict input').forEach(el=>el.addEventListener('change',e=>{
    const box = e.target.closest('.opinion');
    const o = [...items,...generics].find(x=>x.uid===box.dataset.uid);
    if(!o) return;
    const name = e.target.name;
    if(e.target.type==='radio') o.conclusion = e.target.value;
    else if(e.target.type==='text') o.note = e.target.value;
    if(name && name.startsWith('v_')){
      const radios = box.querySelectorAll(`input[name="${name}"]`);
      if(radios.length) o.conclusion = (radios[0].checked?'pass':(radios[1].checked?'bad':''));
      const note = box.querySelector('.verdict input[type=text]');
      if(note) o.note = note.value;
    }
    render();
  }));
}

$('btnPick').addEventListener('click',()=>setPicking({mode:'new',ref:null}));
$('btnCancel').addEventListener('click',()=>setPicking(null));
$('canvas').addEventListener('click',e=>{
  if(!picking) return;
  const img = $('baseImg');
  const r = img.getBoundingClientRect();
  if(!r.width || !r.height) return;
  const nx = Math.max(0,Math.min(1,(e.clientX-r.left)/r.width));
  const ny = Math.max(0,Math.min(1,(e.clientY-r.top)/r.height));
  const mode = picking.mode;
  if(mode==='generic' || mode==='pending'){
    const o = picking.ref;
    o.anchors = [{nx:+nx.toFixed(5),ny:+ny.toFixed(5),text:'',source:'manual'}];
    o.origin = 'manual';
    if(mode==='generic') generics = generics.filter(x=>x.uid!==o.uid);
    else pendings = pendings.filter(x=>x.uid!==o.uid);
    items.push(o);
    setPicking(null);
    render();
    selectNo(items.length);
  } else {
    const o = {
      uid:'new_'+Date.now(), no:items.length+1, rule_id:'MANUAL-PIN', status:'manual',
      label:'🔍 人工核查点', tone:'manual', severity:'', level:'', category:'人工贴点',
      std:'人工核查', anchor_text:'', title:'人工核查点', detail:'', evidence:[], fix:'',
      anchors:[{nx:+nx.toFixed(5),ny:+ny.toFixed(5),text:'',source:'manual'}],
      origin:'manual', conclusion:'', note:''
    };
    items.push(o);
    setPicking(null);
    render();
    selectNo(items.length);
    const box = $('op_'+items.length);
    const title = box && box.querySelector('.op-title');
    if(title){ title.contentEditable='true'; title.focus(); }
  }
});

$('btnExport').addEventListener('click',()=>{
  const out = {
    file: DATA.file, exported_at: new Date().toISOString(),
    items: items.map(({uid,...rest})=>rest),
    generics: generics.map(({uid,...rest})=>rest),
    pending: pendings.map(({uid,...rest})=>rest),
    summary: {
      pinned: items.length,
      confirmed_pass: [...items,...generics].filter(o=>o.conclusion==='pass').length,
      confirmed_problem: [...items,...generics].filter(o=>o.conclusion==='bad').length,
      unchecked: [...items,...generics].filter(o=>!o.conclusion).length
    }
  };
  const blob = new Blob([JSON.stringify(out,null,2)],{type:'application/json;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = DATA.file.replace(/\.(pdf|dxf|dwg)$/i,'') + '_核实结果.json';
  a.click();
  URL.revokeObjectURL(a.href);
});
$('btnPrint').addEventListener('click',()=>window.print());
initMeta();
</script>
</body>
</html>
"""


def make_html(json_path, out_path=None, title=None):
    json_path = Path(json_path)
    obj = json.loads(json_path.read_text(encoding="utf-8"))
    data = build_data(obj, json_path.parent)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML.replace("__DATA__", payload)
    html = html.replace("GENERIC_HINT_PLACEHOLDER", json.dumps(GENERIC_HINT, ensure_ascii=False))
    if title:
        html = html.replace("__TITLE__", title)
    else:
        html = html.replace("__TITLE__", f"图纸标准化审核 · {data['file']}")
    out = Path(out_path) if out_path else json_path.with_suffix(".html")
    out.write_text(html, encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser(description="生成单文件气泡审核报告 HTML")
    ap.add_argument("json_file")
    ap.add_argument("--out", default=None)
    ap.add_argument("--title", default=None)
    a = ap.parse_args()
    out = make_html(a.json_file, a.out, a.title)
    print(f"[ok] {out.name}  ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
