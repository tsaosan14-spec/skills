#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
verify_render.py —— 单文件 HTML 的渲染验证

做四件事：
  1. 静态检查：标签配对 + 几条关键 CSS 规则是否存在
  2. 多档宽度溢出检测：逐个元素比较 scrollWidth / clientWidth
  3. 分屏截图：按宽度截长图并切片，输出可直接用视觉检查的 png
  4. JSON 报告：_verify_report.json

用法：
    python verify_render.py --html 大纲.html --widths 520,760,1010,1440 --out ./shots

为什么需要它：
  "写完看着没问题"是幻觉。公式挤成一行、窄屏横向抖动、SVG 箭头画反，
  这些只有真的渲染出来、真的看一眼才能发现。
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

VOID_TAGS = {
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
    # SVG 自闭合元素：写成 <path .../> 不会有闭合标签
    'path', 'circle', 'line', 'rect', 'polygon', 'polyline', 'ellipse',
    'stop', 'use', 'image',
}

# 只检查容器型标签，避免被自闭合元素干扰
CHECK_TAGS = [
    'html', 'head', 'body', 'style', 'script', 'title',
    'header', 'footer', 'main', 'aside', 'section', 'div',
    'table', 'thead', 'tbody', 'tr', 'td', 'th',
    'svg', 'defs', 'g', 'text', 'marker',
    'pre', 'p', 'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5',
    'code', 'span', 'b', 'strong', 'sub', 'sup', 'a',
]

CSS_RULES = [
    ('公式块保留换行', r'\.f\s*\{[^}]*white-space:\s*pre-wrap', '多行公式会挤成一行'),
    ('grid 子项防溢出', r'main\s*\{[^}]*min-width:\s*0', '窄屏整页会横向抖动'),
    ('紧凑表格宽度', r'\.tbl-tight\s*>\s*table\s*\{[^}]*width:\s*auto', '表格右边缘文字会被裁'),
    ('打印分页', r'@media\s+print', '打印会断图断表'),
    ('窄屏断点', r'@media\s*\(max-width:\s*900px\)', '手机上看会挤成一团'),
]

DEBUG_JS = r"""
<script>
document.addEventListener("DOMContentLoaded", function () {
  var r = [];
  var de = document.documentElement;
  r.push("doc=" + de.scrollWidth + "/" + de.clientWidth);
  r.push("h=" + de.scrollHeight);
  document.querySelectorAll("section,.fig,table,.f,.ov-eq,.tbl-wrap,pre,svg,.card,.cols").forEach(function (el) {
    if (el.scrollWidth > el.clientWidth + 2) {
      var cls = (el.className && el.className.baseVal !== undefined)
        ? el.className.baseVal : (el.className || "");
      var t = (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 30);
      var ox = window.getComputedStyle(el).overflowX;
      var soft = (ox === "auto" || ox === "scroll") ? "~" : "!";
      r.push(soft + el.tagName + "." + cls + " " + el.scrollWidth + ">" + el.clientWidth + " [" + t + "]");
    }
  });
  var d = document.createElement("div");
  d.id = "dbg-probe";
  d.textContent = r.join(" || ");
  document.body.appendChild(d);
});
</script>
"""


def find_chrome():
    """按优先级找一个可用的 Chromium 内核浏览器"""
    cands = []
    for exe in ('chrome', 'google-chrome', 'chromium', 'chromium-browser'):
        p = shutil.which(exe)
        if p:
            cands.append(p)

    home = os.path.expanduser('~')
    cands += [
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        os.path.join(home, r'AppData\Local\Google\Chrome\Application\chrome.exe'),
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        '/usr/bin/google-chrome',
        '/usr/bin/chromium',
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def _run(cmd, timeout=180):
    return subprocess.run(cmd, capture_output=True, timeout=timeout)


def run_chrome(chrome, args, timeout=180):
    """先试 headless=new，不支持则退回旧版 headless"""
    for mode in ('--headless=new', '--headless'):
        try:
            proc = _run([chrome, mode, '--disable-gpu', '--no-sandbox',
                         '--disable-dev-shm-usage'] + args, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, 'timeout'
        if proc.returncode == 0:
            return proc, ''
        err = (proc.stderr or b'').decode('utf-8', 'replace')
        if 'unrecognized' not in err.lower() and 'unknown' not in err.lower():
            return proc, err
    return proc, err


def strip_code_blocks(html):
    """剥离 style/script/注释，避免里面的 < 被当成标签"""
    h = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.S | re.I)
    h = re.sub(r'<script[^>]*>.*?</script>', '', h, flags=re.S | re.I)
    h = re.sub(r'<!--.*?-->', '', h, flags=re.S)
    return h


def check_tags(html):
    body = strip_code_blocks(html)
    problems = []
    for tag in CHECK_TAGS:
        opens = len(re.findall(r'<' + tag + r'(?=[\s>/])', body, re.I))
        # 标签名后面必须跟边界，否则 <path/> 会被当成 <p .../>
        self_close = len(re.findall(r'<' + tag + r'(?=[\s>/])[^>]*?/>', body, re.I))
        closes = len(re.findall(r'</' + tag + r'\s*>', body, re.I))
        expect = opens - self_close
        if expect != closes:
            problems.append({
                'tag': tag, 'open': expect, 'close': closes, 'self_close': self_close,
            })
    return {'ok': not problems, 'mismatch': problems}


def check_css(html):
    style = re.search(r'<style[^>]*>(.*?)</style>', html, re.S | re.I)
    css = style.group(1) if style else ''
    results = []
    for name, pattern, why in CSS_RULES:
        results.append({
            'rule': name,
            'ok': bool(re.search(pattern, css, re.S)),
            'impact': why,
        })
    return {'ok': all(r['ok'] for r in results), 'rules': results, 'css_len': len(css)}


def file_url(path):
    return Path(os.path.abspath(path)).as_uri()


def write_probe_copy(html, out_dir):
    """生成一份注入了探测脚本的副本，专门用于取回溢出数据。
    截图仍用原文件，避免探针 div 干扰布局。"""
    if '</body>' in html:
        probe = html.replace('</body>', DEBUG_JS + '</body>', 1)
    else:
        probe = html + DEBUG_JS
    path = os.path.join(out_dir, '_probe.html')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(probe)
    return path


def probe_width(chrome, url, width):
    """渲染一次，取回溢出报告与页面总高"""
    proc, err = run_chrome(chrome, [
        '--window-size={},900'.format(width),
        '--hide-scrollbars',
        '--virtual-time-budget=2500',
        '--dump-dom', url,
    ])
    if proc is None:
        return {'error': 'timeout'}
    dom = (proc.stdout or b'').decode('utf-8', 'replace')
    m = re.search(r'id="dbg-probe"[^>]*>(.*?)</div>', dom, re.S)
    if not m:
        return {'error': '没能注入探针（页面可能加载失败）', 'stderr': (err or '')[:300]}
    raw = m.group(1)
    parts = [p.strip() for p in raw.split('||') if p.strip()]
    info = {'raw': raw, 'doc': '', 'height': 0, 'overflow': []}
    for p in parts:
        if p.startswith('doc='):
            info['doc'] = p[4:]
        elif p.startswith('h='):
            try:
                info['height'] = int(p[2:])
            except ValueError:
                pass
        else:
            info['overflow'].append(p)
    # doc=a/b 时 a>b 说明整页横向溢出
    if '/' in info['doc']:
        a, b = info['doc'].split('/', 1)
        info['doc_overflow'] = (a.isdigit() and b.isdigit() and int(a) > int(b) + 2)
    return info


def shoot(chrome, url, width, height, out_png):
    height = max(600, min(int(height), 28000))
    proc, err = run_chrome(chrome, [
        '--window-size={},{}'.format(width, height),
        '--hide-scrollbars',
        '--force-device-scale-factor=1',
        '--virtual-time-budget=2500',
        '--screenshot={}'.format(out_png),
        url,
    ])
    return os.path.isfile(out_png) and os.path.getsize(out_png) > 1024, err


def slice_image(png, out_dir, stem, chunk=1000, max_slices=24):
    """切成可读的竖条，太长时只切前 max_slices 段"""
    try:
        from PIL import Image
    except ImportError:
        return [png], 'PIL 未安装，未切片'
    im = Image.open(png)
    w, h = im.size
    if h <= chunk * 1.2:
        return [png], ''
    paths = []
    for i in range(0, h, chunk):
        if len(paths) >= max_slices:
            break
        box = (0, i, w, min(i + chunk, h))
        p = os.path.join(out_dir, '{}_part{:02d}.png'.format(stem, len(paths) + 1))
        im.crop(box).save(p)
        paths.append(p)
    note = '' if len(paths) * chunk >= h else '图片过长，仅切了前 {} 段'.format(len(paths))
    return paths, note


def main(argv=None):
    ap = argparse.ArgumentParser(description='HTML 渲染验证：标签 / 溢出 / 截图')
    ap.add_argument('--html', required=True)
    ap.add_argument('--widths', default='520,760,1010,1440')
    ap.add_argument('--out', required=True, help='截图与报告输出目录')
    ap.add_argument('--no-shots', action='store_true', help='只做检查，不截图')
    args = ap.parse_args(argv)

    html_path = os.path.abspath(args.html)
    if not os.path.isfile(html_path):
        print('[错误] 文件不存在: {}'.format(html_path), file=sys.stderr)
        return 2
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)

    with open(html_path, encoding='utf-8') as f:
        html = f.read()

    report = {
        'html': html_path,
        'size': len(html),
        'tags': check_tags(html),
        'css': check_css(html),
        'chrome': '',
        'widths': {},
        'screenshots': [],
        'problems': [],
        'warnings': [],
    }

    print('检查: {}  ({:,} 字符)'.format(html_path, len(html)))

    # ---- 1. 标签 ----
    if report['tags']['ok']:
        print('  [OK]   标签配对')
    else:
        print('  [FAIL] 标签配对：{} 个不匹配'.format(len(report['tags']['mismatch'])))
        for m in report['tags']['mismatch']:
            print('         <{}> 开 {} / 闭 {}'.format(m['tag'], m['open'], m['close']))
            report['problems'].append('标签不匹配: <{}> {}/{})'.format(m['tag'], m['open'], m['close']))

    # ---- 2. CSS ----
    if report['css']['ok']:
        print('  [OK]   关键 CSS 规则齐全')
    else:
        print('  [WARN] CSS 缺失：')
        for r in report['css']['rules']:
            if not r['ok']:
                print('         × {} —— {}'.format(r['rule'], r['impact']))
                report['problems'].append('CSS 缺失: {}（{}）'.format(r['rule'], r['impact']))

    # ---- 3. 渲染探测 ----
    chrome = find_chrome()
    if not chrome:
        print('  [SKIP] 没找到 Chrome/Edge，跳过渲染检查')
        report['problems'].append('未找到 Chromium 内核浏览器，未做渲染验证')
    else:
        report['chrome'] = chrome
        print('  [..]   浏览器: {}'.format(chrome))

        widths = [int(x) for x in args.widths.split(',') if x.strip().isdigit()]
        probe_url = file_url(write_probe_copy(html, out_dir))
        shot_url = file_url(html_path)

        for w in widths:
            info = probe_width(chrome, probe_url, w)
            entry = {'doc': info.get('doc', ''), 'height': info.get('height', 0),
                     'overflow': info.get('overflow', []), 'shots': []}
            if info.get('error'):
                entry['error'] = info['error']
                print('  [{:>4}px] 探测失败: {}'.format(w, info['error']))
                report['problems'].append('{}px 渲染探测失败: {}'.format(w, info['error']))
            else:
                hard = [o for o in entry['overflow'] if o.startswith('!')]
                soft = [o for o in entry['overflow'] if o.startswith('~')]
                entry['hard'] = [o[1:] for o in hard]
                entry['soft'] = [o[1:] for o in soft]
                entry['overflow'] = [o[1:] for o in entry['overflow']]
                status = 'OK' if not hard and not info.get('doc_overflow') else 'OVERFLOW'
                print('  [{:>4}px] {:<8} 高 {:>6}px  真溢出 {} · 可横滚 {}'.format(
                    w, status, entry['height'], len(hard), len(soft)))
                for ov in hard[:6]:
                    print('           ! {}'.format(ov[1:]))
                for ov in soft[:3]:
                    print('           ~ {}  （容器 overflow-x:auto，可接受）'.format(ov[1:]))
                if info.get('doc_overflow'):
                    report['problems'].append('{}px 整页横向溢出 ({})'.format(w, entry['doc']))
                if hard:
                    report['problems'].append(
                        '{}px 有 {} 个元素真溢出（不可滚动）'.format(w, len(hard)))
                if soft:
                    report['warnings'].append(
                        '{}px 有 {} 个容器需内部横滚（表格/公式，属降级）'.format(w, len(soft)))

            # 截图只截第一档 + 最宽一档，避免产出过多文件
            if not args.no_shots and not info.get('error') and w in (widths[0], widths[-1]):
                png = os.path.join(out_dir, 'w{}.png'.format(w))
                ok, err = shoot(chrome, shot_url, w, entry['height'] or 3000, png)
                if ok:
                    parts, note = slice_image(png, out_dir, 'w{}'.format(w))
                    entry['shots'] = parts
                    report['screenshots'] += parts
                    print('           截图 {} 张（{}{}）'.format(
                        len(parts), os.path.basename(png), '，' + note if note else ''))
                else:
                    print('           截图失败: {}'.format((err or '')[:120]))
                    report['problems'].append('{}px 截图失败'.format(w))

            report['widths'][str(w)] = entry

    rpath = os.path.join(out_dir, '_verify_report.json')
    with open(rpath, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print('')
    print('=' * 64)
    if report['warnings']:
        print('可接受的降级 {} 项：'.format(len(report['warnings'])))
        for wmsg in report['warnings']:
            print('  ~ {}'.format(wmsg))
        print('')
    if report['problems']:
        print('发现 {} 个问题，逐条修完再交付：'.format(len(report['problems'])))
        for p in report['problems']:
            print('  · {}'.format(p))
    else:
        print('全部通过，没有发现结构或溢出问题。')
    if report['screenshots']:
        print('')
        print('截图（请逐张视觉检查）：')
        for p in report['screenshots']:
            print('  {}'.format(p))
    print('报告: {}'.format(rpath))
    print('=' * 64)
    return 1 if report['problems'] else 0


if __name__ == '__main__':
    sys.exit(main())
