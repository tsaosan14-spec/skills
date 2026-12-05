#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest.py —— 离线自检

不需要联网、不需要账号、不需要真实课件。验证：
  · build_outline 生成的 HTML 结构合法、关键 CSS 齐全
  · extract_courseware 的纯函数行为（slug / 标题猜测 / 宽高比）
  · verify_render 的标签检查能真的发现问题、且不被 style/script 干扰

用法：
    python selftest.py

任何 FAIL 都代表后续会静默出错，修完再继续。
"""

import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import build_outline          # noqa: E402
import extract_courseware     # noqa: E402
import verify_render          # noqa: E402

PASS = 0
FAIL = 0
FAILED = []


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print('  \033[32mPASS\033[0m {}'.format(name))
    else:
        FAIL += 1
        FAILED.append(name)
        print('  \033[31mFAIL\033[0m {} {}'.format(name, detail))


def section(title):
    print('')
    print('--- {} ---'.format(title))


# ==========================================================================
# 1. 纯函数：文件名校验
# ==========================================================================
section('extract_courseware · slug 与标题猜测')

check('中文名保留', extract_courseware.slugify('计算机组成原理.pdf') == '计算机组成原理')
check('特殊字符替换', extract_courseware.slugify('COAS_4&5.pdf') == 'COAS_4&5')
check('空格转下划线', extract_courseware.slugify('a  b.pptx') == 'a_b')
check('非法路径符替换', '/' not in extract_courseware.slugify('a/b.pdf'))
check('空名兜底', extract_courseware.slugify('') == 'untitled')
check('纯符号名兜底', extract_courseware.slugify('...') == 'untitled')

check('16:9 识别', extract_courseware.ratio_label(960, 540) == '16:9')
check('4:3 识别', extract_courseware.ratio_label(1024, 768) == '4:3')
check('A4 识别', extract_courseware.ratio_label(595, 842) == 'A4')
check('零尺寸不炸', extract_courseware.ratio_label(0, 0) == '')

check('跳过纯数字取标题',
      extract_courseware.guess_title('\n\n123\n标题在这\n正文') == '标题在这')
check('全数字返回空', extract_courseware.guess_title('123\n456') == '')
check('超长行不算标题',
      extract_courseware.guess_title('这是一个标题' * 30) == '')
check('空文本返回空', extract_courseware.guess_title('') == '')

# write_markdown 输出格式
tmpd = tempfile.mkdtemp(prefix='cx_review_')
md_path = os.path.join(tmpd, 't.md')
extract_courseware.write_markdown(
    md_path, 'demo.pdf',
    [{'no': 1, 'text': '第一页内容', 'w': 960, 'h': 540, 'imgs': 1},
     {'no': 2, 'text': '', 'w': 960, 'h': 540, 'imgs': 1}],
    {'type': 'pdf', 'ratio': '16:9'})
md = open(md_path, encoding='utf-8').read()
check('markdown 含页标题', '## P1' in md and '## P2' in md)
check('markdown 含元信息', '2 页' in md and '16:9' in md)
check('空页有占位', '无可提取文本' in md)

# ==========================================================================
# 2. 骨架生成
# ==========================================================================
section('build_outline · 骨架生成')

DEMO_SECTIONS = [
    {'no': '01', 'title': '数据表示', 'pages': 'COAS1 P1-12', 'level': 3},
    {'no': '02', 'title': '补码与溢出', 'pages': 'COAS_4&5 P8-14', 'level': 3,
     'note': '含 3 个算例'},
    {'no': '03', 'title': '浮点数', 'pages': 'COAS7 P1-8', 'level': 1},
]
html = build_outline.render('计算机组成原理', '期末复习大纲', DEMO_SECTIONS,
                            [('课件', '8 份 PDF'), ('总页数', '183')])

check('含 DOCTYPE', html.startswith('<!DOCTYPE html>'))
check('含 viewport', 'width=device-width' in html)
check('章节数正确', len(re.findall(r'<section id="s\d+">', html)) == 3)
check('目录项数正确', len(re.findall(r'class="toc-title"', html)) == 1
      and len(re.findall(r'<a href="#s\d+">', html)) == 3)
check('锚点与目录一致',
      re.findall(r'id="(s\d+)"', html) == re.findall(r'href="#(s\d+)"', html))
check('星级映射 s3', 'star s3' in html and '★★★' in html)
check('星级映射 s1', 'star s1' in html and '★ 了解' in html)
check('meta 信息卡', '8 份 PDF' in html and '183' in html)
check('标题已转义', '&amp;' in html)
check('占位提示存在', '待补充' in html)
check('meta 分隔符不重复', '<span class="dot">·</span><span class="dot">' not in html)

check('CSS 规模合理', len(build_outline.CSS) > 8000,
      '实际 {}'.format(len(build_outline.CSS)))

# 骨架必须能通过 verify_render 的静态检查
tags = verify_render.check_tags(html)
check('骨架标签配对', tags['ok'],
      str(tags['mismatch'][:3]))

css = verify_render.check_css(html)
check('骨架 CSS 规则齐全', css['ok'],
      str([r['rule'] for r in css['rules'] if not r['ok']]))

# ==========================================================================
# 3. 关键 CSS 规则逐条存在
# ==========================================================================
section('build_outline · 防返工 CSS 规则')

rules = [
    ('公式块 pre-wrap', r'\.f\s*\{[^}]*white-space:\s*pre-wrap'),
    ('pre 也 pre-wrap', r'pre\s*\{[^}]*white-space:\s*pre-wrap'),
    ('main min-width:0', r'main\s*\{[^}]*min-width:\s*0'),
    ('card min-width:0', r'\.card\s*\{[^}]*min-width:\s*0'),
    ('tbl-tight 容器', r'\.tbl-tight\s*\{[^}]*width:\s*fit-content'),
    ('tbl-tight 内表 auto', r'\.tbl-tight\s*>\s*table\s*\{[^}]*width:\s*auto'),
    ('竖式等宽格', r'table\.binadd\s+tbody\s+td\s*\{[^}]*width:\s*18px'),
    ('打印避免断图', r'@media\s+print[\s\S]*page-break-inside:\s*avoid'),
    ('窄屏断点 900', r'@media\s*\(max-width:\s*900px\)'),
    ('窄屏断点 720', r'@media\s*\(max-width:\s*720px\)'),
]
for name, pat in rules:
    check(name, bool(re.search(pat, build_outline.CSS, re.S)))

# ==========================================================================
# 4. verify_render · 标签检查的准确性
# ==========================================================================
section('verify_render · 标签检查')

ok_html = '<html><body><div><p>hi</p></div></body></html>'
check('正常结构判为通过', verify_render.check_tags(ok_html)['ok'])

bad_html = '<html><body><div><p>hi</p></body></html>'
r = verify_render.check_tags(bad_html)
check('缺闭合能检出', not r['ok'] and any(m['tag'] == 'div' for m in r['mismatch']),
      str(r['mismatch']))

# style / script 里的 < 不能干扰计数
tricky = '''<html><head><style>div { color: red; }</style></head>
<body><div>x</div>
<script>for (var i = 0; i < 10; i++) { if (i < 3) {} }</script>
</body></html>'''
check('script 里的 < 不干扰', verify_render.check_tags(tricky)['ok'])

self_close = '<html><body><svg><path d="M0 0"/><circle cx="1" cy="1" r="1"/></svg></body></html>'
check('SVG 自闭合不误报', verify_render.check_tags(self_close)['ok'])

# CSS 缺失能被发现
no_css = '<html><head><style>body{color:red}</style></head><body></body></html>'
check('CSS 缺失能检出', not verify_render.check_css(no_css)['ok'])

# ==========================================================================
# 5. 工具函数
# ==========================================================================
section('verify_render · 工具函数')

check('file_url 带协议', verify_render.file_url('a.html').startswith('file://'))
check('dev 探针非空', 'dbg-probe' in verify_render.DEBUG_JS)
check('探针比较 scrollWidth', 'scrollWidth > el.clientWidth' in verify_render.DEBUG_JS)
check('浏览器探测不抛异常', isinstance(verify_render.find_chrome(), (str, type(None))))

# ==========================================================================
# 6. 依赖检查（缺了只警告，不算失败）
# ==========================================================================
section('运行环境')

deps = [('fitz', 'pymupdf', '解析 PDF'), ('pptx', 'python-pptx', '解析 PPTX'),
        ('PIL', 'pillow', '截图切片')]
for mod, pkg, why in deps:
    try:
        __import__(mod)
        print('  \033[32mOK\033[0m   {} ({})'.format(pkg, why))
    except ImportError:
        print('  \033[33mWARN\033[0m {} 未安装（{}）→ pip install {}'.format(pkg, why, pkg))

chrome = verify_render.find_chrome()
if chrome:
    print('  \033[32mOK\033[0m   Chromium: {}'.format(chrome))
else:
    print('  \033[33mWARN\033[0m 未找到 Chrome/Edge，verify_render 只能做静态检查')

# 清理
try:
    import shutil
    shutil.rmtree(tmpd, ignore_errors=True)
except Exception:
    pass

# ==========================================================================
print('')
print('=' * 64)
total = PASS + FAIL
print('{} / {} 项通过'.format(PASS, total))
if FAIL:
    print('失败项：')
    for f in FAILED:
        print('  · {}'.format(f))
    print('=' * 64)
    sys.exit(1)
print('全部通过。')
print('=' * 64)
sys.exit(0)
