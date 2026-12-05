#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
学习通（超星 / 泛雅）课程资料批量下载器
================================================

只做一件事：把学习通网页版课程「资料」区里的文件，递归下载到本地，
并按「课程名 / 原文件夹层级」还原目录结构。

子命令
------
  login      登录并把会话（Cookie）缓存到本地
  courses    列出账号下的全部课程及其 courseid / clazzid / cpi
  list       列出指定课程资料区的文件（不下载），用于先确认范围
  download   递归下载资料区全部文件到本地目录
  probe      诊断模式：把接口原始响应 dump 到 debug 目录，解析失败时用

典型用法
--------
  # 1. 登录（密码从环境变量或管道读，不要写在命令行里）
  set CHAOXING_PASSWORD=xxxx        (Windows cmd)
  export CHAOXING_PASSWORD=xxxx     (bash)
  python chaoxing_downloader.py login --phone 13800000000

  # 2. 看看有哪些课
  python chaoxing_downloader.py courses

  # 3. 先干跑一遍，确认要下什么
  python chaoxing_downloader.py download --course 数据结构 --out ./课程资料 --dry-run

  # 4. 正式下载
  python chaoxing_downloader.py download --all --out ./课程资料

设计原则
--------
1. 接口路径/参数集中在 `Endpoints` 与 `PARSERS` 两处，平台改版时只改这两处。
2. 任何解析失败都保留原始响应到 debug 目录，便于事后定位，而不是静默丢数据。
3. 密码永不落盘；只在本地缓存 Cookie（含失效时间）。
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import unquote, urljoin

# --------------------------------------------------------------------------
# 依赖检查：给出可执行的修复命令，而不是甩一个 traceback
# --------------------------------------------------------------------------
_MISSING = []
try:
    import requests
except ImportError:  # pragma: no cover
    _MISSING.append("requests")
try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad as _aes_pad
except ImportError:  # pragma: no cover
    _MISSING.append("pycryptodome")

if _MISSING:  # pragma: no cover
    sys.stderr.write(
        "缺少依赖：" + ", ".join(_MISSING) + "\n"
        "请先执行：\n"
        "    python -m pip install " + " ".join(
            "pycryptodome" if m == "pycryptodome" else m for m in _MISSING
        ) + "\n"
    )
    raise SystemExit(2)

# Windows 控制台默认 GBK，中文输出容易炸，这里统一成 utf-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


# ==========================================================================
# 常量与接口定义
# ==========================================================================

VERSION = "1.0.0"

# 学习通登录口令加密：AES-128-CBC / PKCS7 / IV == KEY / 输出 Base64
# 密钥硬编码在前端 login.js 里（transferKey），这里原样还原。
_AES_KEY = b"u2oh6Vu^HWe4_AES"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Cookie 缓存位置：用户级，跨项目复用
SESSION_FILE = Path.home() / ".workbuddy" / "cache" / "chaoxing" / "session.json"
DEBUG_DIR = Path.home() / ".workbuddy" / "cache" / "chaoxing" / "debug"


class Endpoints:
    """所有上游接口集中在这里。平台改版时优先改这一块。"""

    LOGIN_PAGE = "https://passport2.chaoxing.com/login"
    LOGIN_POST = "https://passport2.chaoxing.com/fanyalogin"

    # 课程列表（JSON，最稳）
    COURSE_LIST_JSON = "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"
    # 课程列表（HTML 兜底）
    COURSE_LIST_HTML = "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata"

    # 资料区列表（服务端渲染 HTML）
    MATERIAL_LIST = "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"

    # 路径一：按 dataId 取原始文件，返回 302，跳转到 d0.cldisk.com 直链
    DOWNLOAD = "https://mooc1.chaoxing.com/coursedata/downloadData"

    # 路径二：按 objectid 取"课件"的元信息，返回 {filename, pdf, ...}
    # pdf 字段即真实下载地址。资料区的课件条目通常只有 objectid。
    ANAXAS_STATUS = "https://mooc1.chaoxing.com/ananas/status"

    # 下载 CDN 要求这个 Referer，否则 403
    CDN_REFERER = "https://pan-yz.chaoxing.com/"
    # ananas 接口要求的 Referer，换别的会被拒
    ANAXAS_REFERER = "https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=2024-1128-1842"


# 资料列表 HTML 的解析规则。平台改版后若解析为空，用 probe 子命令 dump
# 原始 HTML，再对照调整这里。
PARSERS = {
    # ---- 主通道：资料区真实结构（2026-11 实测）
    # <ul class="dataBody_td" vcount="2" dataName="第10章Linux C编程.pptx"
    #     type="pptx" id="1316176933" isdown="1" objectId="f4acc8..." ...>
    "item_tag": re.compile(
        r"""<ul\b[^>]*class\s*=\s*["'][^"']*dataBody_td[^"']*["'][^>]*>""", re.I
    ),
    # 页面级参数（当前目录的 enc / dataId）
    "page_enc_tag": re.compile(r"""<input\b[^>]*\bid\s*=\s*["']enc["'][^>]*>""", re.I),

    # ---- 兼容通道：其他版本/学校的写法
    # 条目块切分：带 dataid 属性的行内块
    "item_split": re.compile(r"<(?:li|div|tr)\b[^>]*dataid\s*=", re.I),
    "data_id": re.compile(r"""dataid\s*=\s*["']([^"']+)["']""", re.I),
    "data_name": re.compile(r"""dataname\s*=\s*["']([^"']*)["']""", re.I),
    "data_type": re.compile(r"""datatype\s*=\s*["']([^"']*)["']""", re.I),
    "enc": re.compile(r"""\benc\s*=\s*["']([^"']+)["']""", re.I),
    "name_fallback": re.compile(r"""title\s*=\s*["']([^"']+)["']""", re.I),
    # 课件条目的另一种形态
    "object_id": re.compile(r"""objectid\s*=\s*["']([^"']+)["']""", re.I),
    # js 调用形式：downLoadData('id','enc','name',type)
    "js_call": re.compile(
        r"""\w*[Dd]own\w*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]*)['"]\s*,"""
        r"""\s*['"]([^'"]+)['"]\s*,\s*(\d+)""",
        re.S,
    ),
}

# 块内挑文件名用：优先"看起来像文件名"的文本
_FILENAME_RE = re.compile(r">\s*([^<>{}]{2,120}?\.[A-Za-z0-9]{2,5})\s*<")

# 标签内属性：key=value，单双引号都吃
_ATTR_RE = re.compile(r"""([a-zA-Z][\w\-:]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def _parse_tag_attrs(tag: str) -> dict[str, str]:
    """
    把一个标签的属性解析成 dict，key 统一小写。

    必须用属性解析而不是顺序正则：objectId 里含 'Id'，若用
    `id="([^"]*)"` 去抓会被 objectId 抢走，拿到错误的 ID。
    """
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(tag):
        key = m.group(1).lower()
        value = m.group(2) if m.group(2) is not None else m.group(3) or ""
        attrs[key] = value
    return attrs


def extract_page_meta(html: str) -> dict[str, str]:
    """从资料页里取页面级参数（当前目录 enc / dataId / courseId 等）。"""
    meta: dict[str, str] = {}
    for m in re.finditer(r"<input\b[^>]*>", html, re.I):
        attrs = _parse_tag_attrs(m.group(0))
        key = attrs.get("id") or attrs.get("name") or ""
        if key and "value" in attrs:
            meta.setdefault(key, attrs["value"])
    return meta


# ==========================================================================
# 数据结构
# ==========================================================================


@dataclass
class Course:
    name: str
    courseid: str
    clazzid: str
    cpi: str = ""
    teacher: str = ""
    course_type: str = ""

    @property
    def safe_name(self) -> str:
        return sanitize_filename(self.name)


@dataclass
class Material:
    name: str
    data_id: str = ""
    object_id: str = ""
    is_folder: bool = False
    enc: str = ""
    size: int = 0
    # 列表页 isdown 字段：False 表示老师关闭了该文件的下载权限
    down_ok: bool = True
    # 相对课程根目录的路径片段，例如 ["第一章", "课件"]
    rel_dirs: tuple[str, ...] = field(default_factory=tuple)

    @property
    def key(self) -> str:
        """去重/断点用的稳定标识。"""
        return self.data_id or self.object_id or self.name


# ==========================================================================
# 工具函数
# ==========================================================================

_INVALID_FS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """把任意字符串变成 Windows/macOS/Linux 都能落盘的文件名。"""
    name = unicodedata.normalize("NFKC", str(name or "")).strip()
    name = _INVALID_FS.sub("_", name)
    name = name.rstrip(". ")  # Windows 不允许结尾的点/空格
    if not name:
        name = "untitled"
    stem, dot, ext = name.rpartition(".")
    if dot and stem and stem.upper() in _WIN_RESERVED:
        name = f"_{name}"
    elif not dot and name.upper() in _WIN_RESERVED:
        name = f"_{name}"
    if len(name) > max_len:
        if dot and len(ext) <= 10:
            name = name[: max_len - len(ext) - 1] + "." + ext
        else:
            name = name[:max_len]
    return name


def repair_filename(raw: str) -> str:
    """
    修复 CDN 返回的文件名编码。

    d0.cldisk.com 的 Content-Disposition 里 filename* 是**裸 UTF-8 字节**
    （不符合 RFC 规范），requests 按 latin-1 解出来就是乱码。这里反向还原。
    同时处理标准的 RFC 5987 百分号编码。
    """
    if not raw:
        return ""
    raw = raw.strip().strip('"').strip("'")

    # RFC 5987: filename*=UTF-8''%E8%AF%BE%E4%BB%B6.pdf
    if raw.lower().startswith("utf-8''"):
        raw = unquote(raw[7:])
    elif "%" in raw and re.search(r"%[0-9A-Fa-f]{2}", raw):
        try:
            raw = unquote(raw, encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, ValueError):
            pass

    # 裸 UTF-8 被当成 latin-1 读出来的乱码，反向还原
    try:
        fixed = raw.encode("latin-1").decode("utf-8")
        if fixed != raw:
            return fixed
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return raw


# 学习通会把超长的 dataName 截断到 35 个字符，`.pptx` 因此被砍成 `.pp`（少 2 字符）
# 或 `.p`（少 3 字符）。不修的话下载到的是扩展名残缺的文件，双击打不开，
# 按扩展名筛选时也会漏掉。这两种扩展名在课件场景里不存在，可安全补全。
_TRUNC_EXT_SUFFIX = {".pp": "tx", ".p": "ptx"}
_TRUNC_MIN_LEN = 30


def repair_truncated_ext(name: str) -> str:
    """
    补全被平台截断的 Office 扩展名（.pp / .p -> .pptx）。

    只在文件名长度已经很接近截断上限时才动手，避免误伤真正叫 `a.p` 的文件。
    """
    if not name or len(name) < _TRUNC_MIN_LEN:
        return name
    low = name.lower()
    for broken, suffix in _TRUNC_EXT_SUFFIX.items():
        if low.endswith(broken):
            return name + suffix
    return name


# 平台服务端保存的文件名是"截断后的名字 + 补上的扩展名"，于是 CDN 会返回
# `xxx.p.pptx` / `xxx.pp.pptx` 这种双重扩展名。
_DOUBLE_EXT = re.compile(r"^(.*)\.(p|pp)(\.(?:pptx?|docx?|xlsx?))$", re.I)


def cleanup_double_ext(name: str) -> str:
    """清掉截断残留造成的双重扩展名：`xxx.p.pptx` -> `xxx.pptx`。"""
    if not name:
        return name
    m = _DOUBLE_EXT.match(name)
    if m:
        return m.group(1) + m.group(3)
    return name


def parse_content_disposition(value: str) -> str:
    """从 Content-Disposition 里抠出文件名，兼容 filename* 与 filename。"""
    if not value:
        return ""
    m = re.search(r"filename\*\s*=\s*([^;]+)", value, re.I)
    if m:
        cand = repair_filename(m.group(1))
        if cand:
            return cand
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', value, re.I)
    if m:
        return repair_filename(m.group(1))
    return ""


def human_size(n: int) -> str:
    if not n:
        return "?"
    step = 1024.0
    val = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if val < step:
            return f"{val:.0f}{unit}" if unit == "B" else f"{val:.1f}{unit}"
        val /= step
    return f"{val:.1f}TB"


def log(msg: str) -> None:
    print(msg, flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ==========================================================================
# 客户端
# ==========================================================================


class ChaoxingError(RuntimeError):
    pass


class AuthError(ChaoxingError):
    pass


class ChaoxingClient:
    def __init__(self, delay: float = 0.3, timeout: int = 30, debug: bool = False):
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": UA,
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self.delay = max(0.0, delay)
        self.timeout = timeout
        self.debug = debug
        self._last_request = 0.0
        self.account: dict[str, Any] = {}
        # 最近一次资料页里带的 enc（课程级），供下钻沿用
        self.last_page_enc = ""

    # ---------------------------------------------------------------- 会话
    def load_session(self) -> bool:
        if not SESSION_FILE.exists():
            return False
        try:
            data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return False
        cookies = data.get("cookies") or {}
        if not cookies:
            return False
        for k, v in cookies.items():
            self.s.cookies.set(k, v, domain=".chaoxing.com")
        self.account = data.get("account") or {}
        return True

    def save_session(self) -> None:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        cookies = {c.name: c.value for c in self.s.cookies if "chaoxing" in (c.domain or "")}
        payload = {
            "saved_at": now_iso(),
            "account": self.account,
            "cookies": cookies,
        }
        SESSION_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            SESSION_FILE.chmod(0o600)
        except OSError:
            pass

    def clear_session(self) -> None:
        if SESSION_FILE.exists():
            SESSION_FILE.unlink()

    @property
    def ut(self) -> str:
        """ut 参数就是 Cookie 里的 _uid，几乎所有业务接口都要带。"""
        for c in self.s.cookies:
            if c.name == "_uid" and c.value:
                return c.value
        return ""

    # ------------------------------------------------------------ HTTP 封装
    def _throttle(self) -> None:
        if self.delay:
            gap = time.time() - self._last_request
            if gap < self.delay:
                time.sleep(self.delay - gap)
        self._last_request = time.time()

    def _dump(self, tag: str, text: str) -> None:
        if not self.debug:
            return
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        path = DEBUG_DIR / f"{stamp}_{sanitize_filename(tag)}.txt"
        path.write_text(text[:2_000_000], encoding="utf-8", errors="replace")
        log(f"    [debug] 原始响应已存 -> {path}")

    def request(self, method: str, url: str, *, tag: str = "", **kw) -> requests.Response:
        self._throttle()
        kw.setdefault("timeout", self.timeout)
        for attempt in range(3):
            try:
                resp = self.s.request(method, url, **kw)
                break
            except requests.RequestException as exc:
                if attempt == 2:
                    raise ChaoxingError(f"网络请求失败（{url}）：{exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        else:  # pragma: no cover
            raise ChaoxingError("请求重试耗尽")

        self._dump(tag or url.split("/")[-1].split("?")[0], resp.text if resp.text else "")
        return resp

    # ---------------------------------------------------------------- 登录
    def login(self, phone: str, password: str, fid: str = "-1") -> dict[str, Any]:
        """
        账号密码登录。

        uname 与 password 都要用同一套 AES 加密后再提交；payload 里那串
        doubleFactorLogin / independentId 是前端固定写死的常量，照抄即可。
        """
        if not phone or not password:
            raise AuthError("手机号和密码都不能为空")

        # 先访问登录页拿到初始 Cookie（JSESSIONID / fid 等），否则后续可能被判异常
        try:
            self.request(
                "GET",
                Endpoints.LOGIN_PAGE,
                tag="login_page",
                params={
                    "fid": fid,
                    "newversion": "true",
                    "refer": "https%3A%2F%2Fi.chaoxing.com",
                },
            )
        except ChaoxingError as exc:
            raise AuthError(f"无法打开登录页，检查网络：{exc}") from exc

        # 下面这些默认值全部取自登录页隐藏域的真实 value，不要凭感觉改：
        #   refer 是 **URL 编码后**的字符串（页面里就是 https%3A%2F%2Fi.chaoxing.com）
        #   t == "true" 才触发前端加密，必须原样带 true
        payload = {
            "fid": fid,
            "uname": _aes_encrypt(phone),
            "password": _aes_encrypt(password),
            "refer": "https%3A%2F%2Fi.chaoxing.com",
            "t": "true",
            "forbidotherlogin": "0",
            "validate": "",
            "doubleFactorLogin": "0",
            "independentId": "0",
            "independentNameId": "0",
        }
        resp = self.request(
            "POST",
            Endpoints.LOGIN_POST,
            tag="fanyalogin",
            data=payload,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://passport2.chaoxing.com",
                "Referer": "https://passport2.chaoxing.com/login?fid=&newversion=true"
                "&refer=https%3A%2F%2Fi.chaoxing.com",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            allow_redirects=True,
        )

        result = self._parse_login_result(resp)

        # 密码对了，但账号开了二次验证 —— 这一步自动化不了，必须明确告知
        if result.get("two_factor") and not self.ut:
            raise AuthError(
                "密码验证通过，但该账号开启了『双因子验证』（短信/扫码/动态口令）。\n"
                "  脚本无法自动完成二次验证，请任选一种方式继续：\n"
                "    a) 去 chaoxing.com 手动登录后关闭双因子，再重跑 login\n"
                "    b) 浏览器登录 chaoxing.com，F12 → Network → 复制 Cookie，\n"
                "       用 --cookie \"粘贴内容\" 传给 download 子命令"
                + (f"\n  服务端给出的验证页：{result['two_factor_url']}" if result.get("two_factor_url") else "")
            )
        if not result.get("ok"):
            raise AuthError(_explain_login_failure(result))
        if not self.ut:
            raise AuthError(
                "登录返回成功，但没拿到 _uid Cookie（会话可能不完整）。\n"
                "  请尝试：把学校 fid 传进来 --fid <学校编号>，或用 --cookie 直接粘 Cookie。"
            )

        self.account = {"phone": phone, "fid": fid, "login_at": now_iso()}
        self.save_session()
        return result

    def _parse_login_result(self, resp: requests.Response) -> dict[str, Any]:
        text = (resp.text or "").strip()
        data: dict[str, Any] = {}
        if text.startswith("{"):
            try:
                data = resp.json()
            except ValueError:
                data = {}

        if isinstance(data, dict) and "status" in data:
            status = data.get("status")
            ok = status in (True, "true", "True", 1, "1")
            # msg2 才是给人看的失败原因；msg 多为内部码
            msg = data.get("msg2") or data.get("msg") or data.get("message") or ""
            return {
                "ok": ok,
                "msg": str(msg),
                "raw_status": status,
                "url": data.get("url", ""),
                # 密码正确但要求二次验证：扫码/短信，脚本无法自动完成
                "two_factor": bool(data.get("containTwoFactorLogin")),
                "two_factor_url": str(data.get("twoFactorLoginPCUrl") or ""),
                # 弱密码被强制要求改密
                "weak_pwd": bool(data.get("weakpwd")),
            }

        # 非 JSON 返回：靠 Cookie 判断
        if self.ut:
            return {"ok": True, "msg": "登录成功（依据 Cookie 判定）", "raw_status": None}
        return {"ok": False, "msg": text[:200] or "登录接口无有效返回", "raw_status": None}

    # ------------------------------------------------------------ 课程列表
    def list_courses(self) -> list[Course]:
        courses: list[Course] = []
        try:
            courses = self._courses_from_json()
        except ChaoxingError as exc:
            log(f"  [警告] JSON 课程接口失败：{exc}")
        if not courses:
            log("  [提示] JSON 接口没拿到课程，改试 HTML 接口…")
            courses = self._courses_from_html()
        if not courses:
            raise ChaoxingError(
                "没能获取到任何课程。可能原因：\n"
                "  1) 登录态已失效 —— 重新执行 login\n"
                "  2) 账号下确实没有课程\n"
                "  3) 平台改版 —— 加 --debug 重跑，把 debug 目录里的文件发出来"
            )
        # 去重（同一门课可能有多个班级）
        seen, uniq = set(), []
        for c in courses:
            key = (c.courseid, c.clazzid)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)
        return uniq

    def _courses_from_json(self) -> list[Course]:
        resp = self.request(
            "GET",
            Endpoints.COURSE_LIST_JSON,
            tag="courselist",
            params={"view": "json", "rss": "1", "ut": self.ut},
            headers={"Referer": "https://i.chaoxing.com/"},
        )
        # 这个接口的 Content-Type 是 text/html（不是 application/json），
        # 但响应体确实是 JSON。显式按 UTF-8 解码，避免被当成网页处理。
        resp.encoding = "utf-8"
        try:
            data = json.loads(resp.text)
        except (ValueError, TypeError) as exc:
            raise ChaoxingError("课程 JSON 接口返回的不是 JSON（可能登录失效）") from exc

        out: list[Course] = []
        name_count: dict[str, int] = {}

        # 关键字段位置（实测确认，勿凭直觉改）：
        #   clazzid -> channel.key      （**不在** course.data 里）
        #   cpi     -> channel.cpi
        #   courseid-> course.data[].id
        #   课程名  -> course.data[].name，班级后缀在 channel.content.name
        for channel in data.get("channelList") or []:
            content = channel.get("content") or {}
            course_block = content.get("course") or {}
            clazzid = str(channel.get("key") or content.get("id") or "")
            cpi = str(channel.get("cpi") or content.get("cpi") or "")
            channel_name = str(content.get("name") or "")

            for item in course_block.get("data") or []:
                courseid = str(item.get("id") or item.get("courseid") or "")
                name = str(item.get("name") or channel_name or "").strip()
                if not (name and courseid and clazzid):
                    continue

                # 同一门课挂多个班级时加后缀区分，否则选课时没法分辨
                display = name
                if display in name_count:
                    name_count[display] += 1
                    display = f"{name}（班级 {clazzid[-4:]}）"
                else:
                    name_count[display] = 1

                out.append(
                    Course(
                        name=display,
                        courseid=courseid,
                        clazzid=clazzid,
                        cpi=cpi,
                        teacher=str(item.get("teacherfactor") or ""),
                        course_type=str(item.get("appInfo") or ""),
                    )
                )
        return out

    def _courses_from_html(self) -> list[Course]:
        resp = self.request(
            "GET",
            Endpoints.COURSE_LIST_HTML,
            tag="courselist_html",
            params={
                "courseType": "1",
                "courseFolderId": "0",
                "courseFolderSize": "0",
                "superstarClass": "0",
            },
            headers={"Referer": "https://mooc2-ans.chaoxing.com/"},
        )
        html = resp.text or ""
        out: list[Course] = []
        # 形如  courseid=123&clazzid=456&cpi=789  的链接
        pattern = re.compile(
            r"courseid[=\"']*(\d+)[^\"']*?clazzid[=\"']*(\d+)[^\"']*?cpi[=\"']*(\d*)",
            re.I,
        )
        for m in pattern.finditer(html):
            cid, clz, cpi = m.group(1), m.group(2), m.group(3)
            # 课程名取同段落里的 title
            around = html[max(0, m.start() - 600): m.end() + 600]
            title_m = re.search(r'title\s*=\s*"([^"]{2,80})"', around) or re.search(
                r"<span[^>]*>([^<]{2,80})</span>", around
            )
            name = title_m.group(1).strip() if title_m else f"课程_{cid}"
            out.append(Course(name=name, courseid=cid, clazzid=clz, cpi=cpi))
        return out

    # ------------------------------------------------------------ 资料列表
    def list_materials(
        self,
        course: Course,
        folder_id: str = "",
        folder_enc: str = "",
        page: int = 1,
        size: int = 100,
    ) -> list[Material]:
        params = {
            "courseid": course.courseid,
            "clazzid": course.clazzid,
            "cpi": course.cpi or "0",
            "ut": self.ut,
            "t": str(int(time.time() * 1000)),
            "page": str(page),
            "size": str(size),
        }
        if folder_id:
            params["dataId"] = folder_id
        if folder_enc:
            params["enc"] = folder_enc

        resp = self.request(
            "GET",
            Endpoints.MATERIAL_LIST,
            tag=f"datalist_{course.courseid}_{folder_id or 'root'}_p{page}",
            params=params,
            headers={"Referer": "https://mooc2-ans.chaoxing.com/"},
        )
        if "login" in resp.url and "passport" in resp.url:
            raise AuthError("资料接口被重定向到登录页，登录态已失效，请重新 login")
        html = resp.text or ""
        # 页面里带当前目录的 enc，根页面的 enc 是课程级的，下钻时沿用
        meta = extract_page_meta(html)
        if meta.get("enc"):
            self.last_page_enc = meta["enc"]
        return parse_material_html(html)

    def walk_materials(
        self,
        course: Course,
        max_depth: int = 8,
        _progress: bool = True,
    ) -> list[Material]:
        """深度优先递归展开资料区的所有文件（跳过文件夹本身）。"""
        files: list[Material] = []
        visited: set[str] = set()
        course_enc = ""  # 课程级 enc；实测下钻只传 dataId 也能成，带上更稳

        def recurse(folder_id: str, rel: tuple[str, ...], depth: int) -> None:
            nonlocal course_enc
            if depth > max_depth:
                log(f"    [警告] 目录层级超过 {max_depth} 层，跳过：{'/'.join(rel)}")
                return
            if folder_id in visited:
                return
            visited.add(folder_id)

            page = 1
            while True:
                items = self.list_materials(
                    course, folder_id=folder_id, folder_enc=course_enc, page=page
                )
                if not course_enc and self.last_page_enc:
                    course_enc = self.last_page_enc
                if not items:
                    break
                new_in_page = 0
                for it in items:
                    if it.is_folder:
                        if not it.data_id:
                            if _progress:
                                log(f"      [警告] 文件夹 {it.name!r} 没有 id，无法下钻")
                            continue
                        sub_rel = rel + (sanitize_filename(it.name),)
                        if _progress:
                            log(f"      [目录] {'/'.join(sub_rel)}")
                        recurse(it.data_id, sub_rel, depth + 1)
                    else:
                        if not it.down_ok:
                            if _progress:
                                log(
                                    f"      [跳过] {'/'.join((*rel, it.name))}"
                                    "（教师未开放下载）"
                                )
                            continue
                        files.append(
                            Material(
                                name=it.name,
                                data_id=it.data_id,
                                # 别丢 object_id：dataId 路径失败时靠它兜底
                                object_id=it.object_id,
                                enc=it.enc,
                                size=it.size,
                                down_ok=True,
                                rel_dirs=rel,
                            )
                        )
                        new_in_page += 1
                # 不足一页说明到底了
                if len(items) < 100 or new_in_page == 0:
                    break
                page += 1
                if page > 200:  # 防御性上限
                    break

        recurse("", (), 0)
        return files

    # ---------------------------------------------------------------- 下载
    def download_material(
        self,
        course: Course,
        material: Material,
        dest_dir: Path,
        force: bool = False,
        max_bytes: int = 0,
    ) -> tuple[str, Path | None, str]:
        """
        双路径下载，任一成功即返回。

        返回 (状态, 落盘路径, 说明)，状态：ok / skip / fail / toobig
        """
        errors: list[str] = []

        # 路径一：dataId -> downloadData（原始文件，PPT/Word/PDF 都走这条）
        if material.data_id:
            status, path, note = self._download_by_data_id(
                course, material, dest_dir, force, max_bytes
            )
            if status in ("ok", "skip", "toobig"):
                return status, path, note
            errors.append(f"downloadData: {note}")

        # 路径二：objectid -> ananas/status（"课件"条目，换 pdf 直链）
        if material.object_id:
            status, path, note = self._download_by_object_id(
                material, dest_dir, force, max_bytes
            )
            if status in ("ok", "skip", "toobig"):
                return status, path, note
            errors.append(f"ananas: {note}")

        if not errors:
            return "fail", None, "条目既无 dataId 也无 objectid，无法定位文件"
        return "fail", None, "；".join(errors)

    def _download_by_data_id(
        self,
        course: Course,
        material: Material,
        dest_dir: Path,
        force: bool,
        max_bytes: int,
    ) -> tuple[str, Path | None, str]:
        try:
            self._throttle()
            resp = self.s.get(
                Endpoints.DOWNLOAD,
                params={
                    "dataId": material.data_id,
                    "classId": course.clazzid,
                    "cpi": course.cpi or "0",
                    "courseId": course.courseid,
                    "ut": self.ut,
                },
                headers={"Referer": Endpoints.CDN_REFERER, "User-Agent": UA},
                timeout=max(self.timeout, 60),
                stream=True,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            return "fail", None, f"网络错误：{exc}"
        with resp:
            return self._stream_to_file(resp, material, dest_dir, force, max_bytes)

    def _download_by_object_id(
        self,
        material: Material,
        dest_dir: Path,
        force: bool,
        max_bytes: int,
    ) -> tuple[str, Path | None, str]:
        """objectid 走两步：先查元信息换直链，再下载。"""
        try:
            self._throttle()
            meta_resp = self.s.get(
                f"{Endpoints.ANAXAS_STATUS}/{material.object_id}",
                headers={"Referer": Endpoints.ANAXAS_REFERER, "User-Agent": UA},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            return "fail", None, f"网络错误：{exc}"

        if meta_resp.status_code >= 400:
            return "fail", None, f"元信息 HTTP {meta_resp.status_code}"
        try:
            meta = meta_resp.json()
        except ValueError:
            return "fail", None, "元信息不是 JSON（该 objectid 可能不是课件类型）"

        link = meta.get("pdf") or meta.get("download") or meta.get("url") or ""
        if not link:
            keys = ",".join(list(meta)[:6]) or "空"
            return "fail", None, f"元信息里没有下载地址（返回字段：{keys}）"
        real_name = str(meta.get("filename") or "")

        try:
            self._throttle()
            resp = self.s.get(
                link,
                headers={"Referer": Endpoints.ANAXAS_REFERER, "User-Agent": UA},
                timeout=max(self.timeout, 60),
                stream=True,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            return "fail", None, f"下载直链网络错误：{exc}"
        with resp:
            return self._stream_to_file(
                resp, material, dest_dir, force, max_bytes, fallback_name=real_name
            )

    def _stream_to_file(
        self,
        resp,
        material: Material,
        dest_dir: Path,
        force: bool,
        max_bytes: int,
        fallback_name: str = "",
    ) -> tuple[str, Path | None, str]:
        if resp.status_code == 403:
            return "fail", None, "403 被拒（Referer 校验失败或该文件无下载权限）"
        if resp.status_code >= 400:
            return "fail", None, f"HTTP {resp.status_code}"

        # 有些情况服务端不返文件，而是返一个 200 的提示页
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            snippet = (resp.text or "")[:300].replace("\n", " ")
            return "fail", None, f"返回的是网页不是文件（多半无权限）：{snippet[:120]}"

        # 文件名优先级：响应头 > 元信息 > 列表里的名字
        raw_name = parse_content_disposition(resp.headers.get("Content-Disposition", ""))
        filename = sanitize_filename(
            cleanup_double_ext(raw_name) or fallback_name or material.name
        )

        total = int(resp.headers.get("Content-Length") or 0)
        if max_bytes and total and total > max_bytes:
            return "toobig", None, f"{human_size(total)} 超过单文件上限"

        target_dir = dest_dir.joinpath(*material.rel_dirs) if material.rel_dirs else dest_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        target = _fit_path(target_dir, filename)

        if target.exists() and not force:
            existing = target.stat().st_size
            if not total or existing == total:
                return "skip", target, "已存在，跳过"

        tmp = target.with_name(target.name + ".part")
        written = 0
        try:
            with tmp.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    written += len(chunk)
            if total and written < total:
                tmp.unlink(missing_ok=True)
                return "fail", None, f"下载不完整（{human_size(written)}/{human_size(total)}）"
            if written == 0:
                tmp.unlink(missing_ok=True)
                return "fail", None, "下载到 0 字节"
            tmp.replace(target)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            return "fail", None, f"写盘失败：{exc}"

        self._dump(
            f"dl_{material.key}",
            json.dumps(
                {
                    "resolved_url": resp.url,
                    "headers": dict(resp.headers),
                    "saved_as": filename,
                    "bytes": written,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        return "ok", target, human_size(written)


def _fit_path(directory: Path, filename: str) -> Path:
    """Windows 单路径 260 字符上限的防御：超长就砍文件名。"""
    if os.name != "nt":
        return directory / filename
    budget = 250 - len(str(directory))
    if budget <= 12:
        # 目录本身太深，砍目录没有意义，直接叠短名
        stem, dot, ext = filename.rpartition(".")
        filename = (stem[:6] or "f") + ("." + ext if dot else "")
    elif len(filename) > budget:
        stem, dot, ext = filename.rpartition(".")
        keep = max(6, budget - (len(ext) + 1 if dot else 0))
        filename = (stem[:keep] or "f") + ("." + ext if dot else "")
    return directory / filename


# ==========================================================================
# HTML 解析
# ==========================================================================


def _pick_attr(block: str, keys: tuple[str, ...]) -> str:
    for key in keys:
        m = PARSERS[key].search(block)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return ""


def _pick_text(block: str) -> str:
    """从 HTML 片段里挑一个最像文件名的可读文本。"""
    m = _FILENAME_RE.search(block)
    if m:
        return m.group(1).strip()
    for m in re.finditer(r">([^<>]{2,120})<", block):
        text = m.group(1).strip()
        if text and not text.startswith("&"):
            return text
    return ""


def _slice_until(text: str, start: int, anchors: list[int], limit: int = 4000) -> str:
    """
    从 start 截到下一个锚点之前，最多 limit 字符。

    用位置切片代替 re.split：split 会把分隔符本身吃掉，导致下一条目的
    属性（dataname / datatype）错位挂到上一条上。
    """
    end = len(text)
    for anchor in anchors:
        if anchor > start:
            end = anchor
            break
    return text[start: min(end, start + limit)]


def parse_material_html(html: str) -> list[Material]:
    """
    从资料列表 HTML 里抽条目。

    学习通资料区同时存在两种条目形态，必须都认，否则会漏文件：
      A. dataId 形态  <li dataid="123" dataname="课件.pdf" datatype="0" enc="...">
         —— 原始文件，走 downloadData 下载，能拿到 PPT/Word/PDF 原件。
      B. objectid 形态 <ul objectid="32位十六进制"> ... </ul>
         —— "课件"条目，只有 objectid，走 ananas/status 换 pdf 直链。

    另外再兜两条：内联 js 调用、裸 dataId=数字。
    所有通道产出后按 key 去重合并。
    """
    if not html or len(html) < 50:
        return []
    items: list[Material] = []
    seen: set[str] = set()

    def add(mat: Material) -> None:
        # 文件夹没有扩展名，只修文件
        if not mat.is_folder:
            mat.name = repair_truncated_ext(mat.name)
        key = mat.key
        if not key or key in seen:
            return
        seen.add(key)
        # 两种 id 都登记，避免后续通道把同一条目换个 id 再加一遍
        if mat.data_id:
            seen.add(mat.data_id)
        if mat.object_id:
            seen.add(mat.object_id)
        items.append(mat)

    # ---- 主通道：dataBody_td 结构（2026-11 实测的真实结构）
    # <ul class="dataBody_td" dataName="第10章Linux C编程.pptx" type="pptx"
    #     id="1316176933" isdown="1" objectId="f4acc8...">
    for m in PARSERS["item_tag"].finditer(html):
        attrs = _parse_tag_attrs(m.group(0))
        name = (attrs.get("dataname") or "").strip()
        if not name:
            continue
        type_ = (attrs.get("type") or "").strip().lower()
        data_id = (attrs.get("id") or "").strip()
        object_id = (attrs.get("objectid") or "").strip()
        if not data_id and not object_id:
            continue
        add(
            Material(
                name=html_unescape(name),
                data_id=data_id,
                object_id=object_id,
                is_folder=type_ in ("afolder", "folder", "dir"),
                down_ok=(attrs.get("isdown", "1") != "0"),
            )
        )

    # 所有条目起点，用于界定每个条目的文本范围
    anchors = sorted(
        [m.start() for m in re.finditer(r"""dataid\s*=\s*["']""", html, re.I)]
        + [m.start() for m in re.finditer(r"""objectid\s*=\s*["']""", html, re.I)]
    )
    covered: list[tuple[int, int]] = []  # 通道 A 已消费的区间

    # ---- 通道 A：dataid 属性式（原始文件）
    for m in re.finditer(r"""dataid\s*=\s*["']([^"']+)["']""", html, re.I):
        data_id = m.group(1).strip()
        if not data_id:
            continue
        block = _slice_until(html, m.start(), anchors)
        covered.append((m.start(), m.start() + len(block)))

        name = _pick_attr(block, ("data_name", "name_fallback")) or _pick_text(block)
        type_m = PARSERS["data_type"].search(block)
        dtype = (type_m.group(1) if type_m else "").strip()
        enc_m = PARSERS["enc"].search(block)
        obj_m = PARSERS["object_id"].search(block)
        # 只看 dataid 之前那段标签，block 尾部可能已含下一个条目的 class
        tag_prefix = html[max(0, m.start() - 120): m.start()].lower()
        add(
            Material(
                name=html_unescape(name) or f"未命名_{data_id}",
                data_id=data_id,
                object_id=obj_m.group(1).strip() if obj_m else "",
                # datatype: 1 通常是文件夹，0 是文件；class 里带 folder 也算
                is_folder=dtype == "1" or "folder" in tag_prefix,
                enc=enc_m.group(1).strip() if enc_m else "",
            )
        )

    # ---- 通道 B：<ul objectid="..."> 课件式
    for m in re.finditer(
        r"""objectid\s*=\s*["']([^"']+)["']""", html, re.I
    ):
        position = m.start()
        # 已被通道 A 的某条吃掉（说明是同一份文件的两种 id），跳过
        if any(start <= position < end for start, end in covered):
            continue
        object_id = m.group(1).strip()
        if not object_id or object_id in seen:
            continue
        block = _slice_until(html, position, anchors)
        open_tag = html[max(0, position - 120): position + 200]
        name = (
            _pick_attr(open_tag, ("data_name", "name_fallback"))
            or _pick_attr(block, ("data_name", "name_fallback"))
            or _pick_text(block)
        )
        add(
            Material(
                name=html_unescape(name) or f"课件_{object_id[:8]}",
                object_id=object_id,
            )
        )

    # ---- 通道 C：内联 js 调用
    for m in PARSERS["js_call"].finditer(html):
        data_id, enc, name, dtype = m.group(1), m.group(2), m.group(3), m.group(4)
        add(
            Material(
                name=html_unescape(name) or f"未命名_{data_id}",
                data_id=data_id,
                is_folder=str(dtype) == "1",
                enc=enc,
            )
        )

    # ---- 通道 D：裸 dataId=数字 兜底
    for m in re.finditer(r"""dataId["']?\s*[:=]\s*["']?(\d{3,})""", html, re.I):
        data_id = m.group(1)
        if data_id in seen:
            continue
        around = html[max(0, m.start() - 300): m.end() + 300]
        nm = re.search(r"""["']([^"']{2,120}\.[A-Za-z0-9]{2,5})["']""", around)
        add(
            Material(
                name=html_unescape(nm.group(1)) if nm else f"未命名_{data_id}",
                data_id=data_id,
            )
        )

    return items


def html_unescape(text: str) -> str:
    import html as _html

    return _html.unescape(text).strip()


# ==========================================================================
# 登录辅助
# ==========================================================================


def _aes_encrypt(plain: str) -> str:
    cipher = AES.new(_AES_KEY, AES.MODE_CBC, _AES_KEY)
    padded = _aes_pad(plain.encode("utf-8"), AES.block_size, style="pkcs7")
    return base64.b64encode(cipher.encrypt(padded)).decode("ascii")


def _explain_login_failure(result: dict[str, Any]) -> str:
    msg = result.get("msg") or ""
    raw = result.get("raw_status")
    base = f"登录失败（服务端返回：{msg or '无消息'}）"
    hints = []
    if any(k in msg for k in ("密码", "错误", "失败")):
        hints.append("核对手机号与密码。注意：学习通登录密码 ≠ 学校统一认证密码。")
    if result.get("weak_pwd"):
        hints.append(
            "该账号被判定为弱密码，平台要求先改密。请先去 chaoxing.com 网页端完成改密。"
        )
    if any(k in msg for k in ("验证", "验证码", "频繁", "限制")):
        hints.append(
            "账号触发了风控/验证码。处理办法：\n"
            "     a) 用手机在超星 App 或浏览器正常登录一次，解除风控后再试\n"
            "     b) 改用 --cookie 方式：浏览器登录 chaoxing.com 后 F12 复制 Cookie"
        )
    if raw is None:
        hints.append("接口没返回 JSON，可能被拦截或页面改版。加 --debug 重跑看原始响应。")
    if hints:
        base += "\n  " + "\n  ".join(hints)
    return base


def resolve_password(args) -> str:
    """
    按优先级取密码。

    默认**绝不交互**：Windows 的 getpass 会直接读控制台、绕过 stdin 重定向，
    在 Agent 环境里会无限挂起等键盘。必须人工输入时要显式加 --interactive。
    """
    if getattr(args, "password_stdin", False):
        data = sys.stdin.read().strip()
        if data:
            return data
        raise AuthError("--password-stdin 已启用，但标准输入是空的。")

    env = os.environ.get("CHAOXING_PASSWORD")
    if env:
        return env

    if getattr(args, "interactive", False):
        return getpass.getpass("学习通登录密码（输入不显示）：")

    raise AuthError(
        "没有拿到密码。请用以下任一方式提供：\n"
        "  1) 环境变量（Agent 场景推荐）：\n"
        "       export CHAOXING_PASSWORD=你的密码     (bash)\n"
        "       set CHAOXING_PASSWORD=你的密码        (cmd)\n"
        "  2) 管道：echo 密码 | python chaoxing_downloader.py login "
        "--phone 138xxx --password-stdin\n"
        "  3) 人工输入：加 --interactive（会提示你敲密码）"
    )


# ==========================================================================
# CLI 子命令
# ==========================================================================


def _client_from_args(args) -> ChaoxingClient:
    client = ChaoxingClient(delay=args.delay, timeout=args.timeout, debug=args.debug)
    if getattr(args, "cookie", ""):
        for part in args.cookie.split(";"):
            if "=" not in part:
                continue
            k, _, v = part.strip().partition("=")
            if k:
                client.s.cookies.set(k.strip(), v.strip(), domain=".chaoxing.com")
        if not client.ut:
            log("[警告] 粘贴的 Cookie 里没有 _uid，接口可能被拒")
    elif not client.load_session():
        if not getattr(args, "phone", "") and not getattr(args, "cookie", ""):
            raise AuthError(
                "本地没有登录缓存。请先执行：\n"
                "    python chaoxing_downloader.py login --phone 13800000000"
            )
    return client


def cmd_login(args) -> int:
    client = ChaoxingClient(timeout=args.timeout, debug=args.debug)
    phone = args.phone or os.environ.get("CHAOXING_PHONE", "")
    if not phone:
        raise AuthError("缺少手机号：--phone 13800000000")
    password = resolve_password(args)

    log(f"正在登录（机构 fid={args.fid}）…")
    result = client.login(phone, password, fid=args.fid)
    log(f"[成功] {result.get('msg') or '登录成功'}")
    log(f"       _uid = {client.ut}")
    log(f"       会话已缓存 -> {SESSION_FILE}")

    # 顺手验证一下能不能拉到课程
    try:
        courses = client.list_courses()
        log(f"       检测到 {len(courses)} 门课程")
    except ChaoxingError as exc:
        log(f"       [提示] 登录成功但课程列表拉取异常：{exc}")
    return 0


def cmd_courses(args) -> int:
    client = _client_from_args(args)
    courses = client.list_courses()
    log(f"共 {len(courses)} 门课程：\n")
    for i, c in enumerate(courses, 1):
        log(f"{i:>3}. {c.name}")
        log(f"     courseid={c.courseid}  clazzid={c.clazzid}  cpi={c.cpi or '(空)'}")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps([asdict(c) for c in courses], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log(f"\n已写入 {args.json_out}")
    return 0


def _select_courses(courses: list[Course], keyword: str) -> list[Course]:
    if not keyword:
        return courses
    kw = keyword.strip()

    # 纯数字优先当序号。课名几乎不会是纯数字，而序号是明确功能；
    # 否则 `--course 5` 会被「班级 7651」这类课名里的数字带偏，选错课。
    # 超出范围时不立刻报错——"7651" 更可能是班级号，落到下面按课名再匹配一次。
    if kw.isdigit():
        idx = int(kw)
        if 1 <= idx <= len(courses):
            return [courses[idx - 1]]

    hits = [c for c in courses if kw.lower() in c.name.lower()]
    if not hits:
        if kw.isdigit():
            raise ChaoxingError(
                f"「{keyword}」既不是有效序号（共 {len(courses)} 门），"
                f"也没匹配到任何课名。用 courses 子命令看可选列表。"
            )
        raise ChaoxingError(
            f"没找到匹配「{keyword}」的课程。用 courses 子命令看可选列表。"
        )
    return hits


def cmd_list(args) -> int:
    client = _client_from_args(args)
    courses = _select_courses(client.list_courses(), args.course)
    for c in courses:
        log(f"\n=== {c.name} ===")
        files = client.walk_materials(c, max_depth=args.max_depth)
        if not files:
            log("  （资料区为空，或该课程没有开放资料下载）")
            continue
        for f in files:
            path = "/".join((*f.rel_dirs, f.name))
            log(f"  - {path}")
        log(f"  合计 {len(files)} 个文件")
    return 0


def cmd_probe(args) -> int:
    """诊断：dump 首页/课程/资料的原始响应，供解析失败时排查。"""
    client = _client_from_args(args)
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    courses = client.list_courses()
    log(f"课程数：{len(courses)}")
    target = _select_courses(courses, args.course)[0] if args.course else courses[0]
    log(f"探测目标：{target.name}")

    resp = client.request(
        "GET",
        Endpoints.MATERIAL_LIST,
        tag="probe_datalist",
        params={
            "courseid": target.courseid,
            "clazzid": target.clazzid,
            "cpi": target.cpi or "0",
            "ut": client.ut,
            "page": "1",
            "size": "100",
        },
        headers={"Referer": "https://mooc2-ans.chaoxing.com/"},
    )
    path = DEBUG_DIR / "probe_datalist_raw.html"
    path.write_text(resp.text or "", encoding="utf-8", errors="replace")
    log(f"原始 HTML 已存：{path}（{len(resp.text or '')} 字符）")

    items = parse_material_html(resp.text or "")
    log(f"解析到 {len(items)} 条：")
    for it in items[:30]:
        kind = "目录" if it.is_folder else "文件"
        log(f"  [{kind}] {it.name}  id={it.data_id}  enc={it.enc[:12]}")
    if not items:
        log(
            "\n解析为空。请打开上面的 HTML 文件，搜索 dataId / dataid / downLoad\n"
            "把条目附近的片段贴出来，然后调整脚本顶部 PARSERS 里的正则。"
        )
    return 0


def cmd_download(args) -> int:
    client = _client_from_args(args)
    courses = _select_courses(client.list_courses(), args.course)
    out_root = Path(args.out).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    log(f"输出目录：{out_root}")
    log(f"课程数：{len(courses)}")

    stats = {"ok": 0, "skip": 0, "fail": 0, "toobig": 0}
    failures: list[dict[str, str]] = []
    started = time.time()

    for ci, course in enumerate(courses, 1):
        log(f"\n[{ci}/{len(courses)}] {course.name}")
        try:
            files = client.walk_materials(course, max_depth=args.max_depth)
        except (ChaoxingError, AuthError) as exc:
            log(f"  遍历失败：{exc}")
            failures.append({"course": course.name, "file": "-", "reason": str(exc)})
            continue

        if not files:
            log("  资料区为空，跳过")
            continue

        if args.ext:
            want = {
                e.strip().lower().lstrip(".")
                for e in args.ext.split(",")
                if e.strip()
            }
            before = len(files)
            files = [
                f for f in files
                if f.name.rsplit(".", 1)[-1].lower() in want
                or (len(f.name.rsplit(".", 1)) == 1 and "" in want)
            ]
            log(f"  发现 {before} 个文件，按扩展名 {','.join(sorted(want))} 过滤后剩 {len(files)} 个")
            if not files:
                log("  没有符合扩展名的文件，跳过")
                continue
        else:
            log(f"  发现 {len(files)} 个文件")

        course_dir = out_root / course.safe_name
        for fi, m in enumerate(files, 1):
            rel = "/".join((*m.rel_dirs, m.name))
            if args.dry_run:
                log(f"  [{fi}/{len(files)}] {rel}")
                stats["ok"] += 1
                continue

            status, path, note = client.download_material(
                course,
                m,
                course_dir,
                force=args.force,
                max_bytes=args.max_size_mb * 1024 * 1024 if args.max_size_mb else 0,
            )
            stats[status] = stats.get(status, 0) + 1
            icon = {"ok": "✓", "skip": "=", "fail": "✗", "toobig": "!"}.get(status, "?")
            log(f"  {icon} [{fi}/{len(files)}] {rel}  {note}")
            if status in ("fail", "toobig"):
                failures.append({"course": course.name, "file": rel, "reason": note})

    elapsed = time.time() - started
    log("\n" + "=" * 60)
    log(
        f"完成：成功 {stats['ok']}  跳过 {stats['skip']}  "
        f"失败 {stats['fail']}  超大 {stats['toobig']}   耗时 {elapsed:.1f}s"
    )
    log(f"目录：{out_root}")

    report = out_root / "_下载报告.json"
    report.write_text(
        json.dumps(
            {
                "finished_at": now_iso(),
                "root": str(out_root),
                "courses": [c.name for c in courses],
                "stats": stats,
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    log(f"报告：{report}")

    if failures:
        log("\n失败明细（前 15 条）：")
        for f in failures[:15]:
            log(f"  - [{f['course']}] {f['file']}：{f['reason']}")
    return 0 if stats["fail"] == 0 else 1


def cmd_logout(args) -> int:
    client = ChaoxingClient()
    client.clear_session()
    log(f"已清除本地会话缓存：{SESSION_FILE}")
    return 0


# ==========================================================================
# 入口
# ==========================================================================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chaoxing_downloader",
        description="学习通课程资料批量下载器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
        "  python chaoxing_downloader.py login --phone 13800000000\n"
        "  python chaoxing_downloader.py courses\n"
        "  python chaoxing_downloader.py download --course 数据结构 --out ./课程资料\n",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--delay", type=float, default=0.3, help="请求间隔秒数，默认 0.3")
    common.add_argument("--timeout", type=int, default=30, help="超时秒数，默认 30")
    common.add_argument("--debug", action="store_true", help="保留全部原始响应到 debug 目录")
    common.add_argument("--cookie", default="", help="直接粘贴浏览器 Cookie 字符串（登录失败时的兜底）")
    common.add_argument("--phone", default="", help="登录手机号（仅 login 用）")

    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("login", parents=[common], help="登录并缓存会话")
    sp.add_argument("--fid", default="-1", help="学校机构 fid，默认 -1（手机号账号）")
    sp.add_argument("--password-stdin", action="store_true", help="从标准输入读密码")
    sp.add_argument(
        "--interactive",
        action="store_true",
        help="允许在终端交互式输入密码（Agent 环境不要加，会挂起）",
    )
    sp.set_defaults(func=cmd_login)

    sp = sub.add_parser("courses", parents=[common], help="列出全部课程")
    sp.add_argument("--json-out", default="", help="把课程列表另存为 JSON")
    sp.set_defaults(func=cmd_courses)

    sp = sub.add_parser("list", parents=[common], help="列出资料区文件（不下载）")
    sp.add_argument("--course", default="", help="课程名关键词或序号；留空=全部课程")
    sp.add_argument("--max-depth", type=int, default=8, help="文件夹递归深度上限")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("probe", parents=[common], help="诊断模式：dump 原始响应")
    sp.add_argument("--course", default="", help="课程名关键词或序号")
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("download", parents=[common], help="递归下载资料到本地")
    sp.add_argument("--course", default="", help="课程名关键词或序号；留空=全部课程")
    sp.add_argument("--out", default="./学习通资料", help="输出根目录")
    sp.add_argument("--dry-run", action="store_true", help="只列出要下载的文件，不实际下载")
    sp.add_argument("--force", action="store_true", help="已存在的文件也重新下载")
    sp.add_argument("--max-size-mb", type=int, default=0, help="单文件大小上限(MB)，0=不限")
    sp.add_argument(
        "--ext",
        default="",
        help="只下载指定扩展名，逗号分隔（如 ppt,pptx 或 pdf），留空=全部",
    )
    sp.add_argument("--max-depth", type=int, default=8, help="文件夹递归深度上限")
    sp.set_defaults(func=cmd_download)

    sp = sub.add_parser("logout", help="清除本地会话缓存")
    sp.set_defaults(func=cmd_logout)

    return p


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        return args.func(args) or 0
    except AuthError as exc:
        log(f"\n[登录问题] {exc}")
        return 3
    except ChaoxingError as exc:
        log(f"\n[出错] {exc}")
        return 1
    except KeyboardInterrupt:
        log("\n已中断。已下载的文件保留，重跑会跳过。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
