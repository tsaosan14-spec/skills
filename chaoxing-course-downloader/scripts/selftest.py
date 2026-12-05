#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
离线自检：不联网、不需要账号，验证脚本里最容易出错的三块逻辑。

    python selftest.py

任何一项 FAIL 都意味着下载会出问题，先修好再跑真实任务。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from chaoxing_downloader import (  # noqa: E402
    _aes_encrypt,
    _fit_path,
    cleanup_double_ext,
    parse_content_disposition,
    parse_material_html,
    repair_filename,
    repair_truncated_ext,
    sanitize_filename,
)

PASS, FAIL = 0, 0


def check(label: str, got, expect) -> None:
    global PASS, FAIL
    ok = got == expect
    if ok:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}")
        print(f"        期望: {expect!r}")
        print(f"        实际: {got!r}")


def test_aes() -> None:
    print("\n[1] 登录口令 AES 加密（对照真实 CryptoJS 输出）")
    vectors = {
        "helloword": "wJNPwem17oaJRYc32gY0mg==",
        "13800138000": "yYcVatS+4J+JGnm88UM56A==",
        "Passw0rd!@#": "p4Pinyimu8jNeYsatZyqCw==",
    }
    for plain, expect in vectors.items():
        check(f"encrypt({plain!r})", _aes_encrypt(plain), expect)


def test_parser() -> None:
    print("\n[2] 资料列表解析（覆盖四种真实条目形态）")

    # 形态 0：2026-11 实测的真实结构（<ul class="dataBody_td">）
    # 这段最容易出错：objectId 里含 "Id"，若用 id="..." 顺序正则会被抢走，
    # 导致 data_id 变成 32 位 hash 而不是数字 id。
    html_real = (
        '<ul tabindex="0" role="option" class="dataBody_td" vcount="2" '
        'dataName="第10章Linux C编程.pptx" type="pptx" id="1316176933" '
        'isdown="1" isOpen="0" loadurl="" objectId="f4acc8967b489417b5f8e2a063a7a46f" '
        'url="" source="1" order="1316176933" t="0">\n'
        '<ul tabindex="0" role="option" class="dataBody_td" vcount="1" '
        'dataName="第十章" type="afolder" id="1316176916" isdown="1" isOpen="0" '
        'loadurl="" objectId="" url="" source="1" order="1316176916" t="0">\n'
        '<ul class="dataBody_td" dataName="锁定文件.pdf" type="pdf" '
        'id="1316176999" isdown="0" objectId="aaaa1111bbbb2222cccc3333dddd4444">\n'
    )
    got_real = parse_material_html(html_real)
    check("真实结构 条目数", len(got_real), 3)
    if len(got_real) == 3:
        f, d, lk = got_real
        check("真实结构 文件 dataId（应为数字，不能被 objectId 抢走）", f.data_id, "1316176933")
        check("真实结构 文件 objectId", f.object_id, "f4acc8967b489417b5f8e2a063a7a46f")
        check("真实结构 文件 名称", f.name, "第10章Linux C编程.pptx")
        check("真实结构 文件 非目录", f.is_folder, False)
        check("真实结构 文件 可下载", f.down_ok, True)
        check("真实结构 目录 dataId", d.data_id, "1316176916")
        check("真实结构 目录 是文件夹", d.is_folder, True)
        check("真实结构 目录 objectId 为空", d.object_id, "")
        check("isdown=0 标记为不可下载", lk.down_ok, False)

    # 形态 A：dataId 属性式（其他版本 / 其他学校）
    html_a = (
        '<div class="file-item" dataid="1001" dataname="第一章-绪论.pptx" '
        'datatype="0" enc="abc123"><span class="name">第一章-绪论.pptx</span></div>\n'
        '<div class="folder-item" dataid="2001" dataname="历年真题" '
        'datatype="1" enc="def456"><span class="name">历年真题</span></div>\n'
    )
    got_a = parse_material_html(html_a)
    check("条目数", len(got_a), 2)
    if len(got_a) == 2:
        check("文件 dataId", got_a[0].data_id, "1001")
        check("文件 名称", got_a[0].name, "第一章-绪论.pptx")
        check("文件 非目录", got_a[0].is_folder, False)
        check("目录 dataId", got_a[1].data_id, "2001")
        check("目录 名称", got_a[1].name, "历年真题")
        check("目录 是文件夹", got_a[1].is_folder, True)
        check("目录 enc", got_a[1].enc, "def456")

    # 形态 B：<ul objectid="..."> 课件式
    html_b = (
        '<ul objectid="a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6" dataname="课程导学.pdf">'
        '<li><span>课程导学.pdf</span></li></ul>\n'
    )
    got_b = parse_material_html(html_b)
    check("课件 条目数", len(got_b), 1)
    if got_b:
        check("课件 objectid", got_b[0].object_id, "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6")
        check("课件 名称", got_b[0].name, "课程导学.pdf")

    # 形态 C：内联 js 调用
    html_c = "<script>downLoadData('3001','encxyz','实验指导.pdf',0)</script>\n"
    got_c = parse_material_html(html_c)
    check("js 条目数", len(got_c), 1)
    if got_c:
        check("js dataId", got_c[0].data_id, "3001")
        check("js 名称", got_c[0].name, "实验指导.pdf")

    # 混合形态：两种都有时不能互相覆盖
    got_mix = parse_material_html(html_a + html_b)
    check("混合 条目数", len(got_mix), 3)

    # 空输入
    check("空 HTML", parse_material_html(""), [])


def test_filename() -> None:
    print("\n[3] 文件名编码修复与清洗")

    garbled = "课件.pdf".encode("utf-8").decode("latin-1")
    check(
        "RFC5987 百分号编码",
        parse_content_disposition("attachment; filename*=UTF-8''%E8%AF%BE%E4%BB%B6.pdf"),
        "课件.pdf",
    )
    check(
        "裸 UTF-8 被当 latin-1 读",
        parse_content_disposition(f'attachment; filename="{garbled}"'),
        "课件.pdf",
    )
    check(
        "纯 ASCII 不受影响",
        parse_content_disposition('attachment; filename="report.docx"'),
        "report.docx",
    )
    check("无 Content-Disposition", parse_content_disposition(""), "")

    check("非法字符替换", sanitize_filename('a/b\\c:d*e?f.pdf'), "a_b_c_d_e_f.pdf")
    check("Windows 保留名", sanitize_filename("CON.txt"), "_CON.txt")
    check("去掉结尾点", sanitize_filename("trailing. "), "trailing")
    check("超长截断", len(sanitize_filename("x" * 200 + ".pdf")), 120)
    check("正常中文名不变", sanitize_filename("第二章 数据结构.pdf"), "第二章 数据结构.pdf")

    # 纯 latin-1 文本不应被误改
    check("已是正确 UTF-8 不乱转", repair_filename("课件.pdf"), "课件.pdf")

    # 平台把 dataName 截到 35 字符，.pptx 会变成 .pp / .p（2026-11 实测）
    check(
        "截断名 .pp 补全",
        repair_truncated_ext("(8)Principles of IO System V14.0.pp"),
        "(8)Principles of IO System V14.0.pptx",
    )
    check(
        "截断名 .p 补全",
        repair_truncated_ext("(3)Computing_method_and_ALU V14.0.p"),
        "(3)Computing_method_and_ALU V14.0.pptx",
    )
    check("正常 .pptx 不动", repair_truncated_ext("(7)System Bus V14.0.pptx"),
          "(7)System Bus V14.0.pptx")
    check("短名 a.p 不误伤", repair_truncated_ext("a.p"), "a.p")

    # 服务端存的文件名自带残缺后缀 + 补回的扩展名，形成双重扩展名
    check(
        "双重扩展名 .p.pptx",
        cleanup_double_ext("(3)Computing_method_and_ALU V14.0.p.pptx"),
        "(3)Computing_method_and_ALU V14.0.pptx",
    )
    check(
        "双重扩展名 .pp.pptx",
        cleanup_double_ext("(8)Principles of IO System V14.0.pp.pptx"),
        "(8)Principles of IO System V14.0.pptx",
    )
    check("正常 .pptx 不被改", cleanup_double_ext("a.pptx"), "a.pptx")
    check("a.doc.docx 不误合", cleanup_double_ext("a.doc.docx"), "a.doc.docx")


def test_path() -> None:
    print("\n[4] 超长路径防御")
    deep = Path("C:/a/b/c/d/e")
    name = "很长的文件名" * 30 + ".pdf"
    result = _fit_path(deep, name)
    ok = len(str(result)) <= 260
    print(f"  {'PASS' if ok else 'FAIL'}  路径长度 {len(str(result))} <= 260")
    global PASS, FAIL
    if ok:
        PASS += 1
    else:
        FAIL += 1


def main() -> int:
    print("=" * 58)
    print("学习通下载器 · 离线自检")
    print("=" * 58)
    test_aes()
    test_parser()
    test_filename()
    test_path()
    print("\n" + "=" * 58)
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    print("=" * 58)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
