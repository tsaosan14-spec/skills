# -*- coding: utf-8 -*-
"""
学习通会话客户端（精简版）

职责只有四件事：拿登录态、发请求、列课程、判断登录是否还有效。
不碰作业解析，不碰输出格式 —— 那些在 hw_sync.py 里。

与 chaoxing-course-downloader 共用同一个 SESSION_FILE，
所以任一方登录过，另一方都能直接用，不用重复输密码。
"""

from __future__ import annotations

import base64
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

# Windows 控制台默认 GBK，中文输出会炸，统一成 utf-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


# ==========================================================================
# 常量
# ==========================================================================

# 登录口令加密：AES-128-CBC / PKCS7 / IV == KEY / 输出 Base64。
# 密钥硬编码在学习通前端 login.js 里，这里原样还原。
_AES_KEY = b"u2oh6Vu^HWe4_AES"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 用户级缓存，跨项目复用；与下载器同路径以保证登录态互通
CACHE_DIR = Path.home() / ".workbuddy" / "cache" / "chaoxing"
SESSION_FILE = CACHE_DIR / "session.json"
DEBUG_DIR = CACHE_DIR / "debug"


class Endpoints:
    """所有上游接口集中在这里。平台改版时优先改这一块。"""

    LOGIN_PAGE = "https://passport2.chaoxing.com/login"
    LOGIN_POST = "https://passport2.chaoxing.com/fanyalogin"

    # 课程列表（JSON，字段位置见 _courses_from_json 注释）
    COURSE_LIST = "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"

    # 作业列表：手机端页面，**不需要 enc**，只要 courseId + classId + cpi
    WORK_LIST = "https://mooc1-api.chaoxing.com/work/task-list"

    # 考试列表：不区分课程，一次返回当前账号的全部考试
    EXAM_LIST = "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist"

    # 上面两个接口都要求带这个 Referer，否则可能被判异常
    REFERER = "https://mooc1.chaoxing.com/"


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


# ==========================================================================
# 异常
# ==========================================================================


class CxError(RuntimeError):
    """接口层面的错误（网络、解析、平台改版）。"""


class AuthError(CxError):
    """登录态相关错误，需要用户介入。"""


# ==========================================================================
# 工具函数
# ==========================================================================


def aes_encrypt(plain: str) -> str:
    """学习通登录用的 AES 加密：CBC 模式，IV 等于 KEY，PKCS7 填充，输出 Base64。"""
    cipher = AES.new(_AES_KEY, AES.MODE_CBC, _AES_KEY)
    padded = pad(str(plain).encode("utf-8"), AES.block_size)
    return base64.b64encode(cipher.encrypt(padded)).decode("ascii")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(msg, flush=True)


def _dump(tag: str, text: str) -> None:
    DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%H%M%S")
    safe = re.sub(r"[^\w\-.]+", "_", tag)[:60] or "resp"
    (DEBUG_DIR / f"{stamp}_{safe}.txt").write_text(
        text[:2_000_000], encoding="utf-8", errors="replace"
    )


# ==========================================================================
# 客户端
# ==========================================================================


class Client:
    def __init__(self, delay: float = 0.6, timeout: int = 30, debug: bool = False):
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

    # ---------------------------------------------------------------- 会话

    def load(self) -> bool:
        """从磁盘恢复 Cookie。返回是否拿到了非空登录态。"""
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

    def save(self) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cookies = {
            c.name: c.value
            for c in self.s.cookies
            if "chaoxing" in (c.domain or "")
        }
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

    def clear(self) -> None:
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

    def request(self, method: str, url: str, *, tag: str = "", **kw) -> requests.Response:
        self._throttle()
        kw.setdefault("timeout", self.timeout)
        resp: requests.Response | None = None
        for attempt in range(3):
            try:
                resp = self.s.request(method, url, **kw)
                break
            except requests.RequestException as exc:
                if attempt == 2:
                    raise CxError(f"网络请求失败（{url}）：{exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        if resp is None:  # pragma: no cover
            raise CxError("请求重试耗尽")
        if self.debug:
            _dump(tag or url.rsplit("/", 1)[-1].split("?")[0], resp.text or "")
        return resp

    # ---------------------------------------------------------------- 登录

    def login(self, phone: str, password: str, fid: str = "-1") -> dict[str, Any]:
        """
        手机号 + 密码登录。

        payload 里除 uname / password 外的字段全部照抄登录页隐藏域的真实值，
        不要凭直觉改：refer 是 URL 编码后的字符串，t 必须为 "true"。
        """
        if not phone or not password:
            raise AuthError("手机号和密码都不能为空")

        # 先 GET 登录页拿初始 Cookie（JSESSIONID 等），否则可能被判异常流量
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
        except CxError as exc:
            raise AuthError(f"无法打开登录页，检查网络：{exc}") from exc

        payload = {
            "fid": fid,
            "uname": aes_encrypt(phone),
            "password": aes_encrypt(password),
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

        if result.get("two_factor") and not self.ut:
            raise AuthError(
                "密码验证通过，但账号开启了『双因子验证』，脚本无法自动完成。\n"
                "  处理方式任一：\n"
                "    a) 网页端手动登录后关闭双因子，再重跑 login\n"
                "    b) 浏览器登录 chaoxing.com，F12 → Network → 复制 Cookie，用 --cookie 传入"
                + (
                    f"\n  验证页：{result['two_factor_url']}"
                    if result.get("two_factor_url")
                    else ""
                )
            )
        if not result.get("ok"):
            raise AuthError(self._explain_failure(result))
        if not self.ut:
            raise AuthError(
                "登录返回成功，但没拿到 _uid Cookie。\n"
                "  试试：把学校编号传进来 --fid <学校编号>，或用 --cookie 直接粘 Cookie。"
            )

        self.account = {"phone": phone, "fid": fid, "login_at": now_iso()}
        self.save()
        return result

    def login_by_cookie(self, cookie_str: str) -> None:
        """账号密码走不通时（验证码 / SSO / 双因子）手动粘 Cookie。"""
        raw = (cookie_str or "").strip()
        if not raw:
            raise AuthError("Cookie 为空")
        # 允许整段 "Cookie: xxx" 形式
        raw = re.sub(r"^\s*Cookie\s*:\s*", "", raw, flags=re.I)
        for piece in raw.split(";"):
            if "=" not in piece:
                continue
            k, _, v = piece.partition("=")
            k, v = k.strip(), v.strip()
            if k:
                self.s.cookies.set(k, v, domain=".chaoxing.com")
        if not self.ut:
            raise AuthError(
                "Cookie 里没有 _uid，它是所有业务接口 ut 参数的来源。\n"
                "  请确认复制的是完整 Cookie（登录 chaoxing.com 后从任一请求头里取）。"
            )
        self.account = {"phone": "", "fid": "-1", "login_at": now_iso(), "via": "cookie"}
        self.save()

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
            # msg2 才是给人看的原因；msg 多为内部码
            msg = data.get("msg2") or data.get("msg") or data.get("message") or ""
            return {
                "ok": ok,
                "msg": str(msg),
                "two_factor": bool(data.get("containTwoFactorLogin")),
                "two_factor_url": str(data.get("twoFactorLoginPCUrl") or ""),
                "weak_pwd": bool(data.get("weakpwd")),
            }

        if self.ut:
            return {"ok": True, "msg": "登录成功（依据 Cookie 判定）"}
        return {"ok": False, "msg": text[:200] or "登录接口无有效返回"}

    @staticmethod
    def _explain_failure(result: dict[str, Any]) -> str:
        msg = str(result.get("msg") or "")
        if "密码" in msg or "用户名" in msg:
            return (
                f"登录失败：{msg}\n"
                "  确认用的是学习通密码（不是学校统一认证密码）。\n"
                "  若忘记密码，去 chaoxing.com 用手机号找回。"
            )
        if result.get("weak_pwd"):
            return "登录失败：账号被判定为弱密码，需先在网页端改密。"
        if "验证码" in msg or "风控" in msg:
            return (
                f"登录失败：{msg}\n"
                "  触发了风控。用手机 App 正常登录一次再接再试，或改用 --cookie。"
            )
        return f"登录失败：{msg or '未知原因'}"

    # ------------------------------------------------------------ 课程列表

    def courses(self) -> list[Course]:
        resp = self.request(
            "GET",
            Endpoints.COURSE_LIST,
            tag="courselist",
            params={"view": "json", "rss": "1", "ut": self.ut},
            headers={"Referer": "https://i.chaoxing.com/"},
        )
        # 这个接口 Content-Type 是 text/html 但响应体是 JSON，显式按 UTF-8 解
        resp.encoding = "utf-8"
        try:
            data = json.loads(resp.text)
        except (ValueError, TypeError) as exc:
            raise AuthError(
                "课程列表返回的不是 JSON，登录态大概率已失效，请重新登录。"
            ) from exc

        out: list[Course] = []
        name_count: dict[str, int] = {}

        # 字段位置（实测确认，勿凭直觉改）：
        #   clazzid  -> channel.key       （**不在** course.data 里）
        #   cpi      -> channel.cpi
        #   courseid -> course.data[].id
        # 注意：一个 channel 下可能挂多门课，只取 data[0] 会漏课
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

                # 同名课程挂多个班级时加后缀区分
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
                        cpi=cpi or self.ut,
                        teacher=str(item.get("teacherfactor") or ""),
                    )
                )

        # 同一 (courseid, clazzid) 去重
        seen, uniq = set(), []
        for c in out:
            key = (c.courseid, c.clazzid)
            if key in seen:
                continue
            seen.add(key)
            uniq.append(c)
        return uniq

    def verify(self) -> tuple[bool, str]:
        """
        判断登录态是否还活着。
        返回 (是否有效, 说明)。
        """
        if not self.ut:
            return False, "本地没有登录态（session.json 不存在或缺少 _uid）"
        try:
            cs = self.courses()
        except AuthError as exc:
            return False, str(exc)
        except CxError as exc:
            return False, f"网络或接口异常：{exc}"
        if not cs:
            return False, "能连上但课程列表为空，登录态可能已过期"
        return True, f"登录态有效，共 {len(cs)} 门课程"

    def ensure_login(
        self, phone: str = "", password: str = "", fid: str = "-1"
    ) -> None:
        """有缓存就用缓存，无效且给了账号密码才去登录。"""
        if self.load():
            ok, msg = self.verify()
            if ok:
                log(f"  [会话] {msg}")
                return
            log(f"  [会话] {msg}")

        if phone and password:
            log("  [会话] 正在登录…")
            self.login(phone, password, fid)
            log("  [会话] 登录成功，已缓存")
            return

        raise AuthError(
            "需要登录。二选一：\n"
            "  a) python hw_sync.py login --phone 手机号 （密码走环境变量 CHAOXING_PASSWORD）\n"
            "  b) 浏览器登录后复制 Cookie，用 --cookie \"...\" 传给任意子命令"
        )
