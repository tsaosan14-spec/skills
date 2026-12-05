#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_courseware.py —— 把课件目录解析成结构化索引

输入：一个装满了 .pdf / .pptx 的目录（可递归）
输出：
    <out>/_index.json          每份课件的页数、md5、重复标记、每页标题、是否扫描版
    <out>/pages/<slug>.md      逐页文本，用 "## P12" 分页，方便定位"第几页讲过什么"

用法：
    python extract_courseware.py --src "桌面/计算机组成原理-外教班课件" --out "./_review"

设计要点：
  · 文件级 md5 找完全相同的副本；内容级 md5 找"同一份内容改了文件名"的重复上传
  · 扫描版 PDF（无文本层）会被标记 needs_ocr，提醒不要按空文本继续做大纲
  · 只依赖 pymupdf / python-pptx，缺失时给确切的 pip 命令
"""

import argparse
import hashlib
import json
import os
import re
import sys
import datetime

SUPPORTED = ('.pdf', '.pptx')
LEGACY = ('.ppt', '.doc', '.docx', '.wps')

# 一页文本少于此长度且含图片 → 判定为图片页（扫描件 / 纯截图 PPT）
MIN_TEXT_LEN = 20


def slugify(name):
    """把文件名变成安全的 slug，保留中文"""
    s = os.path.splitext(os.path.basename(name))[0]
    for ch in '\\/:*?"<>|':
        s = s.replace(ch, '_')
    s = re.sub(r'\s+', '_', s.strip())
    s = re.sub(r'_+', '_', s)
    return s.strip('._') or 'untitled'


def md5_file(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def md5_text(pages):
    h = hashlib.md5()
    for p in pages:
        h.update(p['text'].encode('utf-8', 'ignore'))
    return h.hexdigest()


def guess_title(text):
    """从页首几行里猜标题：跳过空行、纯数字、超长行"""
    for line in text.split('\n')[:6]:
        line = line.strip()
        if 3 <= len(line) <= 60 and not re.fullmatch(r'[\d\s.\-—]+', line):
            return line
    return ''


def ratio_label(w, h):
    if not w or not h:
        return ''
    r = w / h
    if abs(r - 16 / 9) < 0.03:
        return '16:9'
    if abs(r - 4 / 3) < 0.03:
        return '4:3'
    # A4 竖向是 595×842（0.707），横向翻过来是 1.414
    if min(abs(r - 0.707), abs(r - 1.414)) < 0.06:
        return 'A4'
    return '{:.2f}:1'.format(r)


def read_pdf(path):
    try:
        import pymupdf as fitz          # 新版本推荐名
    except ImportError:
        import fitz                     # 老版本兜底

    pages = []
    doc = fitz.open(path)
    try:
        for i, page in enumerate(doc):
            rect = page.rect
            try:
                text = page.get_text().strip()
            except Exception:
                text = ''
            pages.append({
                'no': i + 1,
                'text': text,
                'w': round(rect.width, 1),
                'h': round(rect.height, 1),
                'imgs': len(page.get_images()),
            })
    finally:
        doc.close()
    return pages


def read_pptx(path):
    from pptx import Presentation

    prs = Presentation(path)
    pages = []
    for i, slide in enumerate(prs.slides):
        parts = []
        for shape in slide.shapes:
            try:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        line = ''.join(r.text for r in para.runs).strip()
                        if line:
                            parts.append(line)
                elif getattr(shape, 'has_table', False):
                    for row in shape.table.rows:
                        cells = [c.text.strip().replace('\n', ' ') for c in row.cells]
                        parts.append(' | '.join(cells))
            except Exception:
                continue
        if slide.has_notes_slide:
            try:
                note = slide.notes_slide.notes_text_frame.text.strip()
                if note:
                    parts.append('[备注] ' + note)
            except Exception:
                pass
        w = prs.slide_width / 914400 if prs.slide_width else 0
        h = prs.slide_height / 914400 if prs.slide_height else 0
        pages.append({
            'no': i + 1,
            'text': '\n'.join(parts).strip(),
            'w': round(w, 2),
            'h': round(h, 2),
            'imgs': sum(1 for s in slide.shapes if getattr(s, 'shape_type', None) == 13),
        })
    return pages


def collect_files(src):
    found = []
    for root, _dirs, files in os.walk(src):
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext in SUPPORTED:
                found.append(os.path.join(root, fn))
    return sorted(found)


def write_markdown(path, name, pages, info):
    lines = ['# {}'.format(name), '']
    meta = ['{} 页'.format(len(pages)), info.get('type', ''), info.get('ratio', '')]
    lines.append('> ' + ' ｜ '.join(x for x in meta if x))
    lines.append('')
    for pg in pages:
        lines.append('## P{}'.format(pg['no']))
        lines.append('')
        lines.append(pg['text'] if pg['text'] else '_(本页无可提取文本)_')
        lines.append('')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))


def main(argv=None):
    ap = argparse.ArgumentParser(description='课件目录 → 结构化索引 + 逐页 markdown')
    ap.add_argument('--src', required=True, help='课件目录')
    ap.add_argument('--out', required=True, help='输出目录')
    ap.add_argument('--quiet', action='store_true', help='只输出汇总，不逐文件打印')
    args = ap.parse_args(argv)

    src = os.path.abspath(args.src)
    out = os.path.abspath(args.out)
    if not os.path.isdir(src):
        print('[错误] 目录不存在: {}'.format(src), file=sys.stderr)
        return 2

    pages_dir = os.path.join(out, 'pages')
    os.makedirs(pages_dir, exist_ok=True)

    files = collect_files(src)
    if not files:
        print('[错误] 在 {} 下没找到 pdf/pptx'.format(src), file=sys.stderr)
        legacy = [f for f in os.listdir(src)
                  if os.path.splitext(f)[1].lower() in LEGACY]
        if legacy:
            print('  但发现这些旧格式，需先另存为 pdf/pptx：{}'.format(', '.join(legacy[:5])),
                  file=sys.stderr)
        return 2

    records = []
    seen_file_md5 = {}
    seen_content_md5 = {}
    total_pages = 0
    unique_pages = 0

    for fp in files:
        name = os.path.basename(fp)
        ext = os.path.splitext(name)[1].lower()
        rec = {
            'file': name,
            'path': fp,
            'type': ext.lstrip('.'),
            'pages': 0,
            'md5': '',
            'content_md5': '',
            'dup_of': None,
            'ratio': '',
            'needs_ocr': False,
            'image_pages': 0,
            'titles': [],
            'md': '',
            'error': '',
        }
        try:
            rec['md5'] = md5_file(fp)
            pages = read_pdf(fp) if ext == '.pdf' else read_pptx(fp)
        except ImportError as e:
            rec['error'] = '缺少依赖: {}'.format(e)
            records.append(rec)
            print('[跳过] {} —— {}'.format(name, rec['error']), file=sys.stderr)
            continue
        except Exception as e:
            rec['error'] = '{}: {}'.format(type(e).__name__, e)
            records.append(rec)
            print('[失败] {} —— {}'.format(name, rec['error']), file=sys.stderr)
            continue

        rec['pages'] = len(pages)
        total_pages += len(pages)

        # 文件级重复
        if rec['md5'] in seen_file_md5:
            rec['dup_of'] = seen_file_md5[rec['md5']]

        # 内容级重复（同名内容、不同文件名，常见于老师重复上传）
        rec['content_md5'] = md5_text(pages)
        if not rec['dup_of'] and rec['content_md5'] in seen_content_md5:
            rec['dup_of'] = seen_content_md5[rec['content_md5']]

        if not rec['dup_of']:
            seen_file_md5.setdefault(rec['md5'], name)
            seen_content_md5.setdefault(rec['content_md5'], name)
            unique_pages += len(pages)

        if pages:
            rec['ratio'] = ratio_label(pages[0]['w'], pages[0]['h'])

        img_only = [p for p in pages if len(p['text']) < MIN_TEXT_LEN and p['imgs'] > 0]
        rec['image_pages'] = len(img_only)
        if pages and len(img_only) / len(pages) > 0.6:
            rec['needs_ocr'] = True

        rec['titles'] = ['P{}: {}'.format(p['no'], guess_title(p['text'])) for p in pages[:40]]

        slug = slugify(name)
        md_rel = os.path.join('pages', slug + '.md')
        write_markdown(os.path.join(out, md_rel), name, pages, rec)
        rec['md'] = md_rel

        records.append(rec)

        if not args.quiet:
            flag = ' [重复: {}]'.format(rec['dup_of']) if rec['dup_of'] else ''
            ocr = ' [疑似扫描版]' if rec['needs_ocr'] else ''
            print('  {:<38} {:>4} 页  {:<6}{}{}'.format(
                name[:38], rec['pages'], rec['ratio'] or '-', flag, ocr))

    index = {
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'src': src,
        'files': records,
        'summary': {
            'files': len(records),
            'pages': total_pages,
            'unique_pages': unique_pages,
            'duplicates': sum(1 for r in records if r['dup_of']),
            'needs_ocr': sum(1 for r in records if r['needs_ocr']),
            'failed': sum(1 for r in records if r['error']),
        },
    }
    ipath = os.path.join(out, '_index.json')
    with open(ipath, 'w', encoding='utf-8') as f:
        json.dump(index, f, ensure_ascii=False, indent=2)

    s = index['summary']
    print('')
    print('=' * 64)
    print('课件 {} 份 ｜ 总 {} 页 ｜ 去重后 {} 页'.format(s['files'], s['pages'], s['unique_pages']))
    if s['duplicates']:
        print('重复文件 {} 份（已在 unique_pages 中扣除）'.format(s['duplicates']))
    if s['needs_ocr']:
        print('疑似扫描版 {} 份：无文本层，需人工看图或让用户提供文字版'.format(s['needs_ocr']))
    if s['failed']:
        print('解析失败 {} 份，见 _index.json 的 error 字段'.format(s['failed']))
    print('索引: {}'.format(ipath))
    print('逐页: {}/'.format(pages_dir))
    print('=' * 64)
    return 0 if s['failed'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
