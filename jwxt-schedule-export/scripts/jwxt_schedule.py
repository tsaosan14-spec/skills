#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""正方教务系统（jwglxt）课表导出：登录 → 拉课表 → 生成 ICS / Markdown。

只读，不选课、不改任何数据。
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import sys

import requests
import urllib3

urllib3.disable_warnings()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CACHE_DIR = os.path.join(os.path.expanduser("~"), ".workbuddy", "cache", "jwxt")
CONFIG_PATH = os.path.join(CACHE_DIR, "config.json")
SESSION_PATH = os.path.join(CACHE_DIR, "session.json")
KB_PATH = os.path.join(CACHE_DIR, "kb.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# 默认节次时间（南方某校实测，可在 config.json 里按自己学校的作息覆盖）
DEFAULT_PERIODS = {
    "1": ["08:00", "08:40"], "2": ["08:50", "09:30"], "3": ["09:45", "10:25"],
    "4": ["10:35", "11:15"], "5": ["11:20", "12:00"], "6": ["12:50", "13:30"],
    "7": ["13:40", "14:20"], "8": ["14:30", "15:10"], "9": ["15:15", "15:55"],
    "10": ["16:10", "16:50"], "11": ["16:55", "17:35"], "12": ["18:45", "19:25"],
    "13": ["19:30", "20:10"], "14": ["20:15", "20:55"], "15": ["21:05", "21:45"],
}

WD = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


# ---------- 配置 & 会话 ----------

def ensure_dir():
    os.makedirs(CACHE_DIR, exist_ok=True)


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    ensure_dir()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def load_config():
    cfg = load_json(CONFIG_PATH, {})
    cfg.setdefault("base", "")
    cfg.setdefault("user", "")
    cfg.setdefault("term_start", "")
    cfg.setdefault("periods", DEFAULT_PERIODS)
    return cfg


# ---------- 网络 ----------

def new_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    return s


def dump_session(s):
    save_json(SESSION_PATH, {
        "cookies": requests.utils.dict_from_cookiejar(s.cookies),
        "base": s.headers.get("X-Base", ""),
    })


def restore_session(base):
    data = load_json(SESSION_PATH)
    if not data:
        return None
    s = new_session()
    for k, v in data.get("cookies", {}).items():
        s.cookies.set(k, v)
    return s


def is_logged_in(s, base):
    """访问首页，未登录会被重定向到登录页。"""
    try:
        r = s.get(base + "/jwglxt/xtgl/index_initMenu.html", timeout=20,
                  verify=False, allow_redirects=True)
        return "login_slogin" not in r.url and r.status_code == 200
    except Exception:
        return False


def login(base, user, pwd):
    from Crypto.PublicKey import RSA
    from Crypto.Cipher import PKCS1_v1_5

    s = new_session()
    r = s.get(base + "/jwglxt/xtgl/login_slogin.html", timeout=20, verify=False)
    m = re.search(r'id="csrftoken"[^>]*value="([^"]+)"', r.text)
    if not m:
        raise RuntimeError("登录页结构异常：没找到 csrftoken")
    csrf = m.group(1)

    k = s.get(base + "/jwglxt/xtgl/login_getPublicKey.html", timeout=20, verify=False).json()
    modulus = k["modulus"].replace("\\/", "/")
    exponent = k["exponent"].replace("\\/", "/")

    try:
        n = int.from_bytes(base64.b64decode(modulus), "big")
        e = int.from_bytes(base64.b64decode(exponent), "big")
    except Exception:
        n = int(modulus, 16)
        e = int(exponent, 16)

    enc = base64.b64encode(
        PKCS1_v1_5.new(RSA.construct((n, e))).encrypt(pwd.encode("utf-8"))
    ).decode()

    r = s.post(base + "/jwglxt/xtgl/login_slogin.html",
               data={"yhm": user, "mm": enc, "csrftoken": csrf, "language": "zh_CN"},
               timeout=20, verify=False, allow_redirects=True)

    body = r.text
    if "验证码" in body and "login_slogin" in r.url:
        raise RuntimeError("账号触发了验证码/二次验证，需要先用浏览器登录一次再粘 Cookie")
    if "用户名或密码不正确" in body or "密码错误" in body:
        raise RuntimeError("用户名或密码不正确")
    if "login_slogin" in r.url and "index_initMenu" not in r.url:
        snippet = re.sub(r"\s+", " ", body)[:200]
        raise RuntimeError("登录未成功，返回：%s" % snippet)

    return s


def fetch_kb(s, base, user, xnm, xqm):
    url = base + "/jwglxt/kbcx/xskbcx_cxXsKb.html?gnmkdm=N2151&su=" + user
    r = s.post(url, data={"xnm": str(xnm), "xqm": str(xqm)}, timeout=30, verify=False,
               headers={"X-Requested-With": "XMLHttpRequest",
                        "Referer": base + "/jwglxt/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default"})
    try:
        return r.json()
    except Exception:
        if "login_slogin" in r.text or "未登录" in r.text:
            raise RuntimeError("会话已失效，请重新 login")
        raise RuntimeError("课表接口返回的不是 JSON：%s" % r.text[:200])


# ---------- 周次 / 节次解析 ----------

def parse_zcd(zcd):
    """把 '1-17周' / '第14周' / '3-7周(单)' / '10-12周(双),16-17周' 解析成周次列表。"""
    if not zcd:
        return []
    weeks = set()
    for seg in re.split(r"[,，]", str(zcd)):
        seg = seg.strip().strip("周").strip()
        if not seg:
            continue
        odd = "单" in seg
        even = "双" in seg
        seg = re.sub(r"[（(].*?[)）]", "", seg).replace("周", "").strip()
        m = re.match(r"^第?(\d+)\s*[-~]\s*(\d+)$", seg)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            rng = range(min(a, b), max(a, b) + 1)
        else:
            m = re.match(r"^第?(\d+)$", seg)
            if not m:
                continue
            rng = [int(m.group(1))]
        for w in rng:
            if odd and w % 2 == 0:
                continue
            if even and w % 2 == 1:
                continue
            weeks.add(w)
    return sorted(weeks)


def parse_jc(jc):
    """'1-2节' -> (1,2)；'8-10节' -> (8,10)；'3节' -> (3,3)"""
    nums = [int(x) for x in re.findall(r"\d+", str(jc))]
    if not nums:
        return None
    return (min(nums), max(nums))


# ---------- ICS ----------

def fold(line, limit=75):
    raw = line.encode("utf-8")
    if len(raw) <= limit:
        return line
    chunks, pos, first = [], 0, True
    while pos < len(raw):
        cap = limit if first else limit - 1
        end = min(pos + cap, len(raw))
        while pos < end < len(raw) and (raw[end] & 0xC0) == 0x80:
            end -= 1
        chunks.append(raw[pos:end].decode("utf-8"))
        pos = end
        first = False
    return "\r\n ".join(chunks)


def to_utc(dt):
    return (dt - datetime.timedelta(hours=8)).strftime("%Y%m%dT%H%M%SZ")


def esc(s):
    return str(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")


def build_ics(kb, term_start, periods, cal_name="课表"):
    monday0 = datetime.date.fromisoformat(term_start)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//jwxt-schedule//CN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             "X-WR-CALNAME:" + fold("X-WR-CALNAME:" + esc(cal_name))[len("X-WR-CALNAME:"):],
             "X-WR-TIMEZONE:Asia/Shanghai"]
    events, skipped = [], []

    for c in kb:
        wd_raw = c.get("xqj") or ""
        try:
            wd = int(wd_raw) - 1
        except Exception:
            try:
                wd = WD.index(c.get("xqjmc", ""))
            except ValueError:
                skipped.append(("星期无法识别", c.get("kcmc")))
                continue
        rng = parse_jc(c.get("jc", ""))
        weeks = parse_zcd(c.get("zcd", ""))
        if not rng or not weeks:
            skipped.append(("节次或周次无法解析", "%s %s %s" % (c.get("kcmc"), c.get("jc"), c.get("zcd"))))
            continue
        ps, pe = rng
        try:
            st_t = periods[str(ps)][0]
            en_t = periods[str(pe)][1]
        except KeyError:
            skipped.append(("节次超出时间表", "%s %s" % (c.get("kcmc"), c.get("jc"))))
            continue

        name = c.get("kcmc", "").strip()
        room = (c.get("cdmc") or "").strip()
        teacher = (c.get("xm") or "").strip()
        h = hashlib.md5(name.encode("utf-8")).hexdigest()[:8]

        for w in weeks:
            day = monday0 + datetime.timedelta(weeks=w - 1, days=wd)
            st = datetime.datetime.combine(day, datetime.time.fromisoformat(st_t))
            en = datetime.datetime.combine(day, datetime.time.fromisoformat(en_t))
            desc = "教师：%s\\n节次：%d-%d节\\n第%d周\\n场地：%s" % (teacher, ps, pe, w, room)
            events.append([
                "BEGIN:VEVENT",
                "UID:%dw-%d-%d-%s@jwxt" % (w, wd, ps, h),
                "DTSTAMP:" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                "DTSTART:" + to_utc(st),
                "DTEND:" + to_utc(en),
                "SUMMARY:" + esc(name),
                "LOCATION:" + esc(room),
                "DESCRIPTION:" + desc,
                "CATEGORIES:课表",
                "TRANSP:OPAQUE",
                "END:VEVENT",
            ])

    for e in events:
        lines += e
    lines.append("END:VCALENDAR")
    return ("\r\n".join(fold(x) for x in lines) + "\r\n").encode("utf-8"), len(events), skipped


def build_markdown(kb, meta):
    out = ["# %s 课表（%s 第 %s 学期）" % (meta.get("XM", ""), meta.get("XNMC", ""), meta.get("XQMMC", "")), ""]
    out.append("| 星期 | 节次 | 周次 | 课程 | 场地 | 教师 |")
    out.append("|---|---|---|---|---|---|")
    order = {"星期一": 1, "星期二": 2, "星期三": 3, "星期四": 4, "星期五": 5, "星期六": 6, "星期日": 7}

    def _key(c):
        nums = re.findall(r"\d+", c.get("jc", ""))
        return (order.get(c.get("xqjmc", ""), 9), int(nums[0]) if nums else 99)

    for c in sorted(kb, key=_key):
        out.append("| %s | %s | %s | %s | %s | %s |" % (
            c.get("xqjmc", ""), c.get("jc", ""), c.get("zcd", ""),
            c.get("kcmc", ""), c.get("cdmc", ""), c.get("xm", "")))
    return "\n".join(out)


# ---------- CLI ----------

def cmd_login(args):
    cfg = load_config()
    base = (args.base or cfg["base"]).rstrip("/")
    user = args.user or cfg["user"]
    pwd = os.environ.get("JWXT_PWD", "")
    if not base or not user:
        raise SystemExit("缺少 base 或 user。用法：login --base https://xxx --user 学号")
    if not pwd:
        raise SystemExit("请用环境变量传密码：JWXT_PWD='xxx' python jwxt_schedule.py login ...")

    s = login(base, user, pwd)
    dump_session(s)
    cfg["base"], cfg["user"] = base, user
    save_json(CONFIG_PATH, cfg)
    print("登录成功，会话已缓存：%s" % SESSION_PATH)


def cmd_status(args):
    cfg = load_config()
    if not cfg["base"]:
        print("尚未配置，先运行 login")
        return
    s = restore_session(cfg["base"])
    if not s or not is_logged_in(s, cfg["base"]):
        print("会话无效或已过期，请重新 login")
        return
    print("会话有效")
    print("  站点：%s" % cfg["base"])
    print("  账号：%s" % cfg["user"])
    print("  第1周周一：%s" % (cfg.get("term_start") or "未设置"))


def _get_authed_session():
    cfg = load_config()
    if not cfg["base"]:
        raise SystemExit("尚未配置，先运行 login")
    s = restore_session(cfg["base"])
    if not s or not is_logged_in(s, cfg["base"]):
        raise SystemExit("会话已失效，请重新 login")
    return cfg, s


def cmd_fetch(args):
    cfg, s = _get_authed_session()
    d = fetch_kb(s, cfg["base"], cfg["user"], args.xnm, args.xqm)
    if not d or "kbList" not in d:
        raise SystemExit("没拿到课表数据，可能该学期无课或参数有误")
    save_json(KB_PATH, d)
    kb = d.get("kbList") or []
    meta = d.get("xsxx") or {}
    print("已抓取：%s | %s | %s 第 %s 学期" % (
        meta.get("XM", ""), meta.get("BJMC", ""), meta.get("XNMC", ""), meta.get("XQMMC", "")))
    print("课程条目：%d 条" % len(kb))
    if not kb:
        print("（这个学期没有排课，换 --xqm 试试：3=第一学期 12=第二学期 16=第三学期）")


def cmd_list(args):
    d = load_json(KB_PATH)
    if not d:
        raise SystemExit("还没有缓存，先跑 fetch")
    meta = d.get("xsxx") or {}
    print("%s | %s | %s 第 %s 学期" % (meta.get("XM", ""), meta.get("BJMC", ""),
                                       meta.get("XNMC", ""), meta.get("XQMMC", "")))
    print()
    print(build_markdown(d.get("kbList") or [], meta))


def cmd_ics(args):
    cfg = load_config()
    d = load_json(KB_PATH)
    if not d:
        raise SystemExit("还没有缓存，先跑 fetch")
    term_start = args.term_start or cfg.get("term_start")
    if not term_start:
        raise SystemExit("缺第1周周一日期。用 --term-start 2026-09-07，或写进 config.json 的 term_start")

    meta = d.get("xsxx") or {}
    cal_name = "课表 %s-%s" % (meta.get("XNMC", ""), meta.get("XQMMC", ""))
    data, n, skipped = build_ics(d.get("kbList") or [], term_start, cfg["periods"], cal_name)

    out_dir = args.out or "."
    os.makedirs(out_dir, exist_ok=True)
    name = "%s-%s-课表.ics" % (meta.get("XM") or "课表", term_start[:4])
    ic_path = os.path.join(out_dir, name)
    with open(ic_path, "wb") as f:
        f.write(data)

    md_path = os.path.join(out_dir, name.replace(".ics", ".md"))
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(build_markdown(d.get("kbList") or [], meta))

    print("ICS：%s" % ic_path)
    print("表格：%s" % md_path)
    print("事件数：%d" % n)
    if skipped:
        print("跳过 %d 条：" % len(skipped))
        for reason, item in skipped:
            print("  - %s：%s" % (reason, item))


def main():
    p = argparse.ArgumentParser(description="正方教务系统课表导出")
    sub = p.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("login", help="登录并缓存会话")
    q.add_argument("--base", help="教务系统根地址，如 https://jwxt.xxx.edu.cn")
    q.add_argument("--user", help="学号")
    q.set_defaults(func=cmd_login)

    sub.add_parser("status", help="查看会话状态").set_defaults(func=cmd_status)

    q = sub.add_parser("fetch", help="抓取课表")
    q.add_argument("--xnm", default=str(datetime.date.today().year), help="学年，如 2026")
    q.add_argument("--xqm", default="3", help="学期：3=第一学期 12=第二学期 16=第三学期")
    q.set_defaults(func=cmd_fetch)

    sub.add_parser("list", help="打印缓存的课表").set_defaults(func=cmd_list)

    q = sub.add_parser("ics", help="生成 ICS 与 Markdown")
    q.add_argument("--out", help="输出目录")
    q.add_argument("--term-start", help="第1周周一，如 2026-09-07")
    q.set_defaults(func=cmd_ics)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
