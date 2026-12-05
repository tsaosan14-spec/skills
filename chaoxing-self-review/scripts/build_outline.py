#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_outline.py —— 生成复习大纲 HTML 骨架

把一份打磨过的样式体系（CSS）固化下来，避免每次从零写大纲。
骨架自带：顶栏、hero 信息卡、sticky 侧栏目录、章节锚点、打印样式、目录高亮脚本。

用法：
    python build_outline.py --title "计算机组成原理" --subtitle "期末复习大纲" \
        --sections sections.json --meta "课件=8 份 / 183 页" --out 大纲.html

sections.json 格式：
    [{"no":"01","title":"数据表示与进制转换","pages":"COAS1 P1-12","level":3}]
    level: 3=★★★必考 2=★★常考 1=★了解
"""

import argparse
import datetime
import json
import os
import sys

# --------------------------------------------------------------------------
# 样式体系：从实战大纲中提炼，新增样式前先找这里有没有现成的 class
# --------------------------------------------------------------------------
CSS = r"""
  :root {
    --bg: #f6f7f9;
    --surface: #ffffff;
    --surface-2: #fbfcfd;
    --border: #e3e8ef;
    --border-strong: #cdd6e1;
    --text: #1a2332;
    --text-2: #4a5568;
    --text-3: #7a8699;
    --accent: #1e4e79;
    --accent-2: #2d6fa8;
    --accent-soft: #eaf2f9;
    --hot: #b83232;
    --hot-soft: #fdf0f0;
    --warn: #98650c;
    --warn-soft: #fdf6e6;
    --ok: #2b6b4e;
    --ok-soft: #eef7f2;
    --code-bg: #f2f5f9;
    --mono: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
            "Hiragino Sans GB", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif;
    --radius: 10px;
  }

  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }

  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 15px;
    line-height: 1.72;
    -webkit-font-smoothing: antialiased;
  }

  /* ---------- 顶栏 ---------- */
  .topbar {
    position: sticky; top: 0; z-index: 50;
    background: rgba(255,255,255,.92);
    backdrop-filter: saturate(180%) blur(12px);
    border-bottom: 1px solid var(--border);
  }
  .topbar-inner {
    max-width: 1280px; margin: 0 auto; padding: 0 32px;
    height: 54px; display: flex; align-items: center; gap: 12px;
  }
  .brand { font-weight: 700; font-size: 14.5px; letter-spacing: -.01em; }
  .brand span { color: var(--accent); }
  .topbar-sub { color: var(--text-3); font-size: 13px; }
  .topbar-sep { color: var(--border-strong); }
  .topbar-right { margin-left: auto; display: flex; gap: 7px; }

  .pill {
    font-size: 11.5px; font-weight: 600; padding: 2px 9px;
    border-radius: 20px; border: 1px solid var(--border-strong);
    color: var(--text-2); background: var(--surface);
    white-space: nowrap;
  }
  .pill-hot { color: var(--hot); border-color: #e8bcbc; background: var(--hot-soft); }
  .pill-ok  { color: var(--ok);  border-color: #bcd9c9; background: var(--ok-soft); }

  /* ---------- Hero ---------- */
  .hero {
    background: linear-gradient(180deg, #ffffff 0%, #f9fbfd 100%);
    border-bottom: 1px solid var(--border);
  }
  .hero-inner { max-width: 1280px; margin: 0 auto; padding: 38px 32px 32px; }
  .hero-kicker {
    font-size: 11.5px; font-weight: 700; letter-spacing: .14em;
    color: var(--accent-2); text-transform: uppercase; margin-bottom: 10px;
  }
  .hero h1 {
    margin: 0 0 10px; font-size: 31px; line-height: 1.25;
    font-weight: 750; letter-spacing: -.02em; text-wrap: balance;
  }
  .hero-lead {
    margin: 0 0 22px; font-size: 15px; color: var(--text-2);
    max-width: 760px; text-wrap: pretty;
  }
  .hero-lead b { color: var(--text); font-weight: 650; }

  .meta-grid {
    display: flex; flex-wrap: wrap;
    gap: 1px; background: var(--border);
    border: 1px solid var(--border); border-radius: var(--radius);
    overflow: hidden;
  }
  .meta-cell { background: var(--surface); padding: 12px 15px; flex: 1 1 150px; }
  .meta-k { font-size: 11.5px; color: var(--text-3); margin-bottom: 3px; }
  .meta-v { font-size: 14px; font-weight: 620; color: var(--text); }

  /* ---------- 布局 ---------- */
  .layout {
    max-width: 1280px; margin: 0 auto; padding: 30px 32px 70px;
    display: grid; grid-template-columns: 232px minmax(0, 1fr); gap: 40px;
    align-items: start;
  }
  /* 关键：grid 子元素默认 min-width:auto 会导致长内容撑破布局 */
  main { min-width: 0; }

  /* ---------- 侧栏目录 ---------- */
  .toc {
    position: sticky; top: 78px;
    max-height: calc(100vh - 100px); overflow-y: auto;
    font-size: 13px; padding-right: 4px;
  }
  .toc-title {
    font-size: 11.5px; font-weight: 700; letter-spacing: .1em;
    color: var(--text-3); text-transform: uppercase;
    margin: 0 0 10px 10px;
  }
  .toc a {
    display: flex; gap: 8px; align-items: baseline;
    padding: 6px 10px; border-radius: 7px;
    color: var(--text-2); text-decoration: none;
    border-left: 2px solid transparent;
    transition: background .14s, color .14s;
  }
  .toc a:hover { background: var(--surface); color: var(--accent); }
  .toc a.active {
    background: var(--accent-soft); color: var(--accent);
    border-left-color: var(--accent); font-weight: 600;
  }
  .toc .n {
    font-family: var(--mono); font-size: 11px;
    color: var(--text-3); min-width: 15px;
  }
  .toc a.active .n { color: var(--accent-2); }

  /* ---------- 章节 ---------- */
  section { margin-bottom: 46px; scroll-margin-top: 76px; }

  .sec-head {
    display: flex; align-items: flex-start; gap: 14px;
    padding-bottom: 12px; margin-bottom: 20px;
    border-bottom: 2px solid var(--border);
  }
  .sec-num {
    flex: none; width: 38px; height: 38px; border-radius: 9px;
    background: var(--accent); color: #fff;
    display: grid; place-items: center;
    font-family: var(--mono); font-size: 15px; font-weight: 700;
    margin-top: 1px;
  }
  .sec-head h2 {
    margin: 0; font-size: 21px; font-weight: 700;
    letter-spacing: -.015em; line-height: 1.35;
  }
  .sec-meta {
    margin-top: 4px; font-size: 12.5px; color: var(--text-3);
    display: flex; gap: 10px; flex-wrap: wrap; align-items: center;
  }
  .sec-meta .dot { color: var(--border-strong); }

  h3 {
    font-size: 16.5px; font-weight: 680; margin: 26px 0 11px;
    letter-spacing: -.01em; display: flex; align-items: baseline; gap: 9px;
    flex-wrap: wrap;
  }
  h3:first-of-type { margin-top: 0; }
  h4 {
    font-size: 14px; font-weight: 650; margin: 18px 0 8px;
    color: var(--text); letter-spacing: -.005em;
  }

  p { margin: 0 0 11px; }
  ul, ol { margin: 0 0 12px; padding-left: 21px; }
  li { margin-bottom: 5px; }
  li::marker { color: var(--text-3); }
  b, strong { font-weight: 650; }

  .lead { color: var(--text-2); font-size: 14.3px; }

  /* ---------- 星级 ---------- */
  .star {
    font-size: 11px; font-weight: 700; letter-spacing: .06em;
    padding: 1.5px 7px; border-radius: 5px; white-space: nowrap;
    font-family: var(--mono);
  }
  .s3 { color: var(--hot); background: var(--hot-soft); border: 1px solid #f0cfcf; }
  .s2 { color: var(--warn); background: var(--warn-soft); border: 1px solid #eddcb8; }
  .s1 { color: var(--text-3); background: #f2f4f7; border: 1px solid var(--border); }

  /* ---------- 卡片 ---------- */
  .card {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 16px 18px; margin: 0 0 14px;
    min-width: 0;
  }
  .card-title {
    font-size: 13.5px; font-weight: 680; margin: 0 0 8px;
    display: flex; align-items: center; gap: 8px;
  }
  .card-title .tag {
    font-size: 10.5px; font-weight: 700; padding: 1px 6px;
    border-radius: 4px; background: var(--accent-soft); color: var(--accent);
    letter-spacing: .04em;
  }

  .cols { display: grid; gap: 14px; }
  .cols-2 { grid-template-columns: repeat(auto-fit, minmax(255px, 1fr)); }
  .cols-3 { grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); }

  /* ---------- 提示框 ---------- */
  .note {
    border-radius: var(--radius); padding: 13px 16px; margin: 13px 0;
    border: 1px solid; font-size: 14px;
  }
  .note p:last-child, .note ul:last-child, .note ol:last-child { margin-bottom: 0; }
  .note-title {
    display: block; font-weight: 700; font-size: 12.5px;
    letter-spacing: .02em; margin-bottom: 5px;
  }
  .n-hot  { background: var(--hot-soft);  border-color: #f0cfcf; }
  .n-hot  .note-title { color: var(--hot); }
  .n-warn { background: var(--warn-soft); border-color: #eddcb8; }
  .n-warn .note-title { color: var(--warn); }
  .n-info { background: var(--accent-soft); border-color: #cfe0ee; }
  .n-info .note-title { color: var(--accent); }
  .n-ok   { background: var(--ok-soft);   border-color: #c9e2d4; }
  .n-ok   .note-title { color: var(--ok); }

  /* ---------- 代码 / 公式 ---------- */
  code {
    font-family: var(--mono); font-size: 12.8px;
    background: var(--code-bg); border: 1px solid var(--border);
    padding: 1px 5px; border-radius: 4px; color: #1b3a55;
    white-space: nowrap;
  }
  /* 关键：pre-wrap 不能少，否则多行公式会挤成一行 */
  .f {
    font-family: var(--mono); font-size: 13.2px;
    background: var(--code-bg); border: 1px solid var(--border);
    border-radius: 7px; padding: 10px 14px; margin: 9px 0;
    overflow-x: auto; color: #16324b; line-height: 1.95;
    white-space: pre-wrap; tab-size: 4;
  }
  .f .lbl {
    color: var(--text-3); font-size: 11.5px; font-family: var(--sans);
    display: inline; letter-spacing: .02em;
  }
  .ov { text-decoration: overline; }

  .ov-eq {
    font-family: var(--mono); font-size: 15px;
    background: var(--code-bg); border: 1px solid var(--border);
    border-radius: 7px; padding: 13px 14px; margin: 10px 0;
    text-align: center; color: #16324b; white-space: nowrap; overflow-x: auto;
  }

  pre {
    background: var(--code-bg); border: 1px solid var(--border);
    border-radius: 7px; padding: 11px 14px; overflow-x: auto;
    font-family: var(--mono); font-size: 12.5px; line-height: 1.7;
    margin: 9px 0; color: #16324b; white-space: pre-wrap;
  }
  pre.tree { line-height: 1.62; }

  /* ---------- 图容器 ---------- */
  .fig {
    border: 1px solid var(--border); border-radius: var(--radius);
    background: var(--surface); padding: 14px 16px; margin: 12px 0;
  }
  .fig svg { display: block; width: 100%; height: auto; font-family: var(--sans); }

  /* ---------- 二进制竖式（比 pre 空格对齐可靠） ---------- */
  .ov-case { display: flex; flex-direction: column; margin: 0; }
  .ov-case .verdict {
    margin: auto 0 0; padding-top: 9px;
    border-top: 1px solid var(--border);
    font-size: 12.9px; color: var(--text-2); line-height: 1.62;
  }
  table.binadd {
    width: max-content; align-self: center;
    border-collapse: collapse;
    font-family: var(--mono); font-size: 12.8px;
    margin: 10px 0 4px; color: #16324b;
  }
  table.binadd tbody td {
    padding: 1px 0; border-bottom: 0; text-align: center;
    width: 18px; min-width: 18px; line-height: 1.52;
  }
  table.binadd tbody tr:hover { background: transparent; }
  table.binadd td.op { width: 13px; text-align: left; color: var(--text-3); }
  table.binadd tr.rs td { border-top: 1.5px solid #9aa7b8; padding-top: 5px; }
  table.binadd tr.cr td { color: #8a9bb0; }
  table.binadd tr.cr td.co { color: #b83232; font-weight: 700; }
  table.binadd tr.cr td.ci { color: #6b4fb8; font-weight: 700; }
  table.binadd td.co { color: #b83232; font-weight: 700; }
  table.binadd td.ci { color: #6b4fb8; font-weight: 700; }
  table.binadd td.dr { color: #9aa7b8; }
  table.binadd td.hot { color: var(--hot); font-weight: 700; }
  .c-in  { color: #6b4fb8; font-weight: 650; }
  .c-out { color: var(--hot); font-weight: 650; }
  .op { color: var(--accent-2); font-weight: 600; }
  .res { color: var(--hot); font-weight: 700; }
  .dim { color: var(--text-3); }

  /* ---------- 表格 ---------- */
  .tbl-wrap {
    border: 1px solid var(--border); border-radius: var(--radius);
    overflow-x: auto; margin: 11px 0 15px; background: var(--surface);
  }
  table { width: 100%; border-collapse: collapse; font-size: 13.4px; }
  thead th {
    background: var(--surface-2); text-align: left;
    font-weight: 680; font-size: 12.3px; color: var(--text-2);
    letter-spacing: .02em; padding: 9px 13px;
    border-bottom: 1px solid var(--border-strong);
    white-space: nowrap;
  }
  tbody td {
    padding: 9px 13px; border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  tbody tr:last-child td { border-bottom: 0; }
  tbody tr:hover { background: #fafbfd; }
  td.mono, th.mono { font-family: var(--mono); font-size: 12.6px; white-space: nowrap; }
  td.c, th.c { text-align: center; }
  .t-hot { color: var(--hot); font-weight: 650; }
  .t-ok  { color: var(--ok); font-weight: 650; }
  .t-dim { color: var(--text-3); }

  /* 真值表紧凑版 */
  .tt { font-family: var(--mono); font-size: 12.6px; }
  .tt td, .tt th { padding: 5px 11px; text-align: center; }
  .tt .out { background: #f7fafc; font-weight: 650; }
  /* 关键：容器 fit-content 时表格本身要 width:auto，否则循环计算导致右边缘被裁 */
  .tbl-tight { width: fit-content; max-width: 100%; }
  .tbl-tight > table { width: auto; }
  @media (max-width: 600px) {
    .tbl-tight .tt td, .tbl-tight .tt th { padding: 4px 5px; }
  }

  /* ---------- 步骤 ---------- */
  .steps { counter-reset: st; margin: 11px 0; padding: 0; list-style: none; }
  .steps > li {
    counter-increment: st; position: relative;
    padding-left: 30px; margin-bottom: 8px; font-size: 14px;
  }
  .steps > li::before {
    content: counter(st);
    position: absolute; left: 0; top: 1px;
    width: 20px; height: 20px; border-radius: 50%;
    background: var(--accent-soft); color: var(--accent);
    font-size: 11.5px; font-weight: 700;
    display: grid; place-items: center;
    font-family: var(--mono);
  }

  /* ---------- 左右对照 ---------- */
  .vs { display: grid; grid-template-columns: 1fr auto 1fr; gap: 12px; align-items: stretch; margin: 13px 0; }
  .vs-box {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 13px 15px; min-width: 0;
  }
  .vs-box h5 { margin: 0 0 6px; font-size: 13.5px; font-weight: 700; color: var(--accent); }
  .vs-box p { margin: 0; font-size: 13.6px; color: var(--text-2); }
  .vs-mid { display: grid; place-items: center; color: var(--text-3); font-size: 12px; font-weight: 700; padding: 0 2px; }

  /* ---------- 自测清单 ---------- */
  .check { list-style: none; padding: 0; margin: 0; }
  .check li {
    display: flex; gap: 10px; align-items: flex-start;
    padding: 9px 0; border-bottom: 1px dashed var(--border);
    font-size: 14px;
  }
  .check li:last-child { border-bottom: 0; }
  .check li::before {
    content: ""; flex: none; width: 15px; height: 15px;
    border: 1.5px solid var(--border-strong); border-radius: 4px;
    margin-top: 4px; background: var(--surface);
  }
  .check .q { flex: 1; }
  .check .lv {
    flex: none; font-size: 10.5px; font-weight: 700;
    padding: 1px 6px; border-radius: 4px; margin-top: 3px;
    font-family: var(--mono);
  }

  /* ---------- 页脚 ---------- */
  .footer { border-top: 1px solid var(--border); background: var(--surface); }
  .footer-inner {
    max-width: 1280px; margin: 0 auto; padding: 22px 32px 30px;
    font-size: 12.5px; color: var(--text-3);
  }
  .footer-inner b { color: var(--text-2); font-weight: 600; }

  /* ---------- 响应式 ---------- */
  @media (max-width: 900px) {
    .layout { grid-template-columns: minmax(0, 1fr); gap: 0; padding: 22px 18px 50px; }
    .toc { display: none; }
    .hero-inner { padding: 28px 18px 24px; }
    .hero h1 { font-size: 24px; }
    .topbar-inner { padding: 0 18px; }
    .topbar-sub, .topbar-sep { display: none; }
    .footer-inner { padding: 18px; }
    .sec-head h2 { font-size: 18.5px; }
    .vs { grid-template-columns: 1fr; }
    .vs-mid { padding: 2px 0; }
  }

  @media (max-width: 720px) {
    table { font-size: 12.5px; }
    thead th, tbody td { padding: 8px 10px; }
    .tt td, .tt th { padding: 4px 8px; }
    .hero h1 { font-size: 22px; }
    .sec-head h2 { font-size: 18px; }
    .card { padding: 14px 15px; }
    .note { padding: 12px 14px; }
    .f, pre { font-size: 12.4px; }
  }

  /* ---------- 打印 ---------- */
  @media print {
    body { background: #fff; font-size: 10.5pt; }
    .topbar, .toc, .footer { display: none; }
    .layout { display: block; max-width: none; padding: 0; max-width: none; }
    .hero { background: #fff; border-bottom: 1px solid #ccc; }
    section { page-break-inside: auto; margin-bottom: 22px; }
    .sec-head { page-break-after: avoid; }
    h3 { page-break-after: avoid; }
    .card, .note, .tbl-wrap, .f, pre, .fig, .ov-eq, table.binadd { page-break-inside: avoid; }
    a { color: inherit; text-decoration: none; }
  }
"""

# 目录高亮：滚动时把当前章节对应的 toc 项标为 active
SCRIPT = r"""
<script>
(function () {
  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a'));
  var sections = links.map(function (a) {
    return document.querySelector(a.getAttribute('href'));
  }).filter(Boolean);
  if (!sections.length) return;

  function onScroll() {
    var pos = window.scrollY + 110;
    var idx = 0;
    for (var i = 0; i < sections.length; i++) {
      if (sections[i].offsetTop <= pos) idx = i;
    }
    links.forEach(function (a, i) { a.classList.toggle('active', i === idx); });
  }

  var ticking = false;
  window.addEventListener('scroll', function () {
    if (!ticking) {
      window.requestAnimationFrame(function () { onScroll(); ticking = false; });
      ticking = true;
    }
  }, { passive: true });
  onScroll();
})();
</script>
"""

STAR = {3: ('s3', '★★★ 必考'), 2: ('s2', '★★ 常考'), 1: ('s1', '★ 了解')}


def build_toc(sections):
    rows = ['    <p class="toc-title">目录</p>']
    for s in sections:
        no = s.get('no', '00')
        rows.append(
            '    <a href="#s{sid}"><span class="n">{no}</span><span>{title}</span></a>'.format(
                sid=no, no=no, title=_esc(s.get('title', ''))
            )
        )
    return '\n'.join(rows)


def build_sections(sections):
    out = []
    for s in sections:
        no = s.get('no', '00')
        title = _esc(s.get('title', ''))
        level = int(s.get('level', 2))
        cls, label = STAR.get(level, STAR[2])
        meta_bits = []
        if s.get('pages'):
            meta_bits.append('<span>{}</span>'.format(_esc(s['pages'])))
        meta_bits.append('<span class="star {}">{}</span>'.format(cls, label))
        if s.get('note'):
            meta_bits.append('<span>{}</span>'.format(_esc(s['note'])))
        # 分隔符统一由 join 插入，各分支不要自己加 "·"，否则会双点
        meta_html = '<span class="dot">·</span>'.join(meta_bits) if len(meta_bits) > 1 else meta_bits[0]

        out.append(
            '\n'.join([
                '  <section id="s{no}">'.format(no=no),
                '    <div class="sec-head">',
                '      <div class="sec-num">{no}</div>'.format(no=no),
                '      <div>',
                '        <h2>{title}</h2>'.format(title=title),
                '        <div class="sec-meta">{meta}</div>'.format(meta=meta_html),
                '      </div>',
                '    </div>',
                '',
                '    <!-- ▼▼ 在此填写本节内容 ▼▼ -->',
                '    <div class="note n-info">',
                '      <span class="note-title">待补充</span>',
                '      <p>本节内容尚未填写。请按 SKILL.md 阶段 4 的要点补充：先给一句话结论，再展开；'
                '公式配手算算例；易错点单独用 <code>.note.n-hot</code> 框。</p>',
                '    </div>',
                '    <!-- ▲▲ 填写结束 ▲▲ -->',
                '',
                '  </section>',
            ])
        )
    return '\n'.join(out)


def _esc(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


HTML = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@@TITLE@@ · @@SUBTITLE@@</title>
<style>@@CSS@@</style>
</head>
<body>

<header class="topbar">
  <div class="topbar-inner">
    <div class="brand">@@TITLE@@ <span>@@SUBTITLE@@</span></div>
    <span class="topbar-sep">|</span>
    <span class="topbar-sub">按课件章节整理，标注为考点推断</span>
    <div class="topbar-right">
      <span class="pill pill-hot">★★★ 必考</span>
      <span class="pill">★★ 常考</span>
      <span class="pill">★ 了解</span>
    </div>
  </div>
</header>

<section class="hero">
  <div class="hero-inner">
    <div class="hero-kicker">Self Review Outline</div>
    <h1>@@TITLE@@ · @@SUBTITLE@@</h1>
    <p class="hero-lead">
      本大纲按<b>知识依赖顺序</b>重排课件章节，而不是照搬讲课顺序。
      每节先给结论再展开，公式配手算算例，易错点单独标出。
      末尾附自测清单，可打印成纸质版。
    </p>
    <div class="meta-grid">
@@META@@
    </div>
  </div>
</section>

<div class="layout">
  <aside class="toc">
@@TOC@@
  </aside>

  <main>
@@BODY@@
  </main>
</div>

<footer class="footer">
  <div class="footer-inner">
    <b>@@TITLE@@ · @@SUBTITLE@@</b> —— 由课件反向整理，用于个人复习。<br>
    生成时间 @@DATE@@ ｜ 共 @@NSEC@@ 节 ｜ 标注星级为依据「课件篇幅 + 例题频次」的推断，非老师口径。
  </div>
</footer>

@@SCRIPT@@
</body>
</html>
'''


def render(title, subtitle, sections, metas):
    meta_html = '\n'.join(
        '      <div class="meta-cell"><div class="meta-k">{k}</div>'
        '<div class="meta-v">{v}</div></div>'.format(k=_esc(k), v=_esc(v))
        for k, v in metas
    )
    html = (HTML
            .replace('@@CSS@@', CSS)
            .replace('@@SCRIPT@@', SCRIPT)
            .replace('@@TOC@@', build_toc(sections))
            .replace('@@BODY@@', build_sections(sections))
            .replace('@@META@@', meta_html)
            .replace('@@NSEC@@', str(len(sections)))
            .replace('@@DATE@@', datetime.date.today().isoformat())
            .replace('@@TITLE@@', _esc(title))
            .replace('@@SUBTITLE@@', _esc(subtitle)))
    return html


def main(argv=None):
    ap = argparse.ArgumentParser(description='生成复习大纲 HTML 骨架')
    ap.add_argument('--title', required=True, help='课程名')
    ap.add_argument('--subtitle', default='期末复习大纲', help='副标题')
    ap.add_argument('--sections', required=True, help='sections.json 路径')
    ap.add_argument('--meta', action='append', default=[], help='信息卡条目，格式 key=value，可重复')
    ap.add_argument('--out', required=True, help='输出 html 路径')
    args = ap.parse_args(argv)

    with open(args.sections, encoding='utf-8') as f:
        sections = json.load(f)
    if not isinstance(sections, list) or not sections:
        print('[错误] sections.json 必须是非空数组', file=sys.stderr)
        return 2

    metas = []
    for m in args.meta:
        if '=' in m:
            k, v = m.split('=', 1)
            metas.append((k.strip(), v.strip()))
    if not metas:
        metas = [('课件来源', '待填'), ('章节数', str(len(sections)))]

    html = render(args.title, args.subtitle, sections, metas)

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
    with open(out, 'w', encoding='utf-8') as f:
        f.write(html)

    print('已生成: {}'.format(out))
    print('  章节 {} 节 | HTML {} 字符 | CSS {} 字符'.format(len(sections), len(html), len(CSS)))
    print('  下一步: 填写每节内容 → verify_render.py 验证渲染')
    return 0


if __name__ == '__main__':
    sys.exit(main())
