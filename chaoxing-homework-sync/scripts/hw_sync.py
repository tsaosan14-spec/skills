# -*- coding: utf-8 -*-
"""
学习通作业 / 考试同步，并生成给时间规划 AI 的提示词。

子命令：
    login    登录（手机号+密码，或粘贴 Cookie）
    status   检查登录态是否还有效
    sync     全量扫描 → 缓存 → 输出清单 + 提示词
    list     从缓存读，按紧迫度展示
    prompt   从缓存重新生成提示词（改了参数不必重扫）

用法示例：
    python hw_sync.py login --phone 138xxxxxxxx
    python hw_sync.py sync
    python hw_sync.py sync --course 计算机组成原理 --days 7
    python hw_sync.py prompt --hours 15 --ignore "学生成长学分录入"
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import html as htmllib
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cx_client import (  # noqa: E402
    CACHE_DIR,
    AuthError,
    Client,
    Course,
    CxError,
    Endpoints,
    log,
    now_iso,
)

VERSION = "1.1.0"

CACHE_FILE = CACHE_DIR / "homework.json"
CALENDAR_CONF = CACHE_DIR / "calendar.json"
COURSES_CONF = CACHE_DIR / "courses.json"

# 状态语义（实测见 references/api-notes.md）
WORK_TODO = {"未交", "待重做", "待互评"}
WORK_DONE = {"已完成", "已互评"}
# 作业提交后等老师批的，不算待办
WORK_PENDING = {"待批阅"}

EXAM_TODO_EXAM = {"进行中", "未开始"}
EXAM_DONE_EXAM = {"已结束", "已批阅"}

# 非学术类课程：默认不进清单和提示词（用户明确不需要）。
# 子串匹配，改这里就能调整；传 --keep-nonacademic 可保留全部。
DEFAULT_IGNORE_COURSES: tuple[str, ...] = (
    "学生成长",
    "学生综合素质测评",
    "学生活动",
)

# ---- 日历（iCalendar）常量 ----
# 时区固定按 UTC+8 换算，不依赖 tzdata：Asia/Shanghai 1991 年后无夏令时，
# 减 8 小时是确定换算。Windows 上 zoneinfo 还要额外装 tzdata，多一个失败点。
ICS_CST = timezone(timedelta(hours=8))
# UID 的域名部分必须是固定假域，绝不能写真实部署域名：
# 换域名会让所有 UID 变化，iOS 侧表现为整份日历重建。
ICS_UID_DOMAIN = "chaoxing.workbuddy.local"
ICS_CALNAME = "学习通作业·考试"
# 作业时间窗口：19:00 起到 22:30 截止
ICS_START_HOUR = 19
ICS_WINDOW_END = dtime(22, 30)
# 周末全天可用：平时只有晚上，周六日从早上 9 点就能开排。
ICS_WEEKEND_START_HOUR = 9
# 下课后留几分钟再开工。20:55 打铃、20:55 就开始写，现实中做不到；
# 这段缓冲只加在「课程结束」形成的空档起点，不影响 19:00 这种固定起点。
ICS_AFTER_CLASS_GAP = 10
# 考试窗口超过这个长度就不按"真实起止"画，改成"截止前 N 分钟"的块。
# 实测毛概那场是 10-21 15:50 至 11-27 15:50，整整 37 天，
# 照真实起止画会在 Tiimo 上糊成一块盖住整个日程图。
ICS_EXAM_WINDOW_MAX = timedelta(hours=6)
ICS_MIN_BLOCK_MINUTES = 15


# ==========================================================================
# 数据模型
# ==========================================================================


@dataclass
class Task:
    kind: str  # "work" | "exam"
    course: str
    title: str
    status: str = ""
    deadline: datetime | None = None
    start: datetime | None = None
    hours_left: float | None = None
    remain_text: str = ""
    task_id: str = ""
    link: str = ""
    note: str = ""
    # 截止时间的来源：remain（剩余时长反推）/ detail（详情页绝对时间）/ table（表格自带）/ none
    source: str = "none"

    @property
    def is_todo(self) -> bool:
        if self.kind == "work":
            return self.status in WORK_TODO
        return self.status in EXAM_TODO_EXAM

    @property
    def is_done(self) -> bool:
        if self.kind == "work":
            return self.status in WORK_DONE
        return self.status in EXAM_DONE_EXAM

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["deadline"] = self.deadline.isoformat() if self.deadline else None
        d["start"] = self.start.isoformat() if self.start else None
        return d

    @staticmethod
    def from_json(d: dict[str, Any]) -> "Task":
        d = dict(d)
        for k in ("deadline", "start"):
            if d.get(k):
                d[k] = datetime.fromisoformat(d[k])
        return Task(**d)


# ==========================================================================
# HTML 小工具
# ==========================================================================

_ATTR_RE = re.compile(r"""([a-zA-Z][\w\-:]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_TAG_RE = re.compile(r"<[^>]+>")


def parse_attrs(tag: str) -> dict[str, str]:
    """
    把标签属性解析成 dict（key 统一小写）。

    必须按属性解析而非顺序正则：`objectId="..."` 里的 `Id="` 会被
    `id="([^"]*)"` 抢先匹配，拿到错误的值。
    """
    out: dict[str, str] = {}
    for m in _ATTR_RE.finditer(tag):
        key = m.group(1).lower()
        val = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        out[key] = htmllib.unescape(val)
    return out


def strip_tags(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(_TAG_RE.sub(" ", fragment))).strip()


# ==========================================================================
# 时间解析
# ==========================================================================

# "剩余146小时58分钟" / "剩余2天3小时" / "剩余45分钟"
_REMAIN_RE = re.compile(
    r"剩余\s*(?:(\d+)\s*天)?\s*(?:(\d+)\s*小时)?\s*(?:(\d+)\s*分钟)?"
)


def parse_remain(text: str) -> timedelta | None:
    """把「剩余X小时Y分钟」解析成 timedelta。解析不到返回 None。"""
    if not text:
        return None
    m = _REMAIN_RE.search(text)
    if not m or not any(m.groups()):
        return None
    d, h, mi = (int(x) if x else 0 for x in m.groups())
    return timedelta(days=d, hours=h, minutes=mi)


# 详情页：「开始时间：11-10 15:09」「截止时间：11-17 15:10」
_DETAIL_TIME_RE = re.compile(
    r"(开始时间|截止时间)\s*[：:]\s*(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})"
)

# 考试表格：「2026-10-21 15:50 至 2026-11-27 15:50」
_EXAM_RANGE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2})\s*至\s*(\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2})"
)


def guess_year_from_title(title: str) -> int | None:
    """
    从作业名里抠年份，例如「2026.4.16 宿舍自主管理项目」→ 2026。

    很多老师会把日期写进作业名，这是比"最近日期"更硬的信号：
    实测有作业名带 2026.4.16、详情页给 04-24 的情况，光靠距离会被推成 2027。
    """
    m = re.search(r"(20\d{2})\s*[.\-/年]\s*(\d{1,2})\s*[.\-/月]", title or "")
    if m:
        return int(m.group(1))
    return None


def infer_year(
    month: int,
    day: int,
    hour: int,
    minute: int,
    anchor: datetime,
    *,
    hint_year: int | None = None,
    prefer_past: bool = False,
) -> datetime | None:
    """
    详情页的时间只有 MM-DD HH:MM，没有年份，靠参照时刻补。

    优先级：
      1. hint_year（作业名里的年份）—— 最硬
      2. 距 anchor 最近的候选

    prefer_past：用于「列表没给剩余时长」的作业。这种情况下 anchor 只能是
    当前时刻，不可靠；而学习通通常只在截止后才不显示剩余时长，所以当推断出
    的未来日期久远（>90 天）时，改取最近的过去候选。
    """
    if hint_year:
        try:
            return anchor.replace(
                year=hint_year, month=month, day=day, hour=hour, minute=minute,
                second=0, microsecond=0,
            )
        except ValueError:
            pass

    cands: list[datetime] = []
    for year in (anchor.year - 1, anchor.year, anchor.year + 1):
        try:
            cands.append(
                anchor.replace(
                    year=year, month=month, day=day, hour=hour, minute=minute,
                    second=0, microsecond=0,
                )
            )
        except ValueError:
            continue
    if not cands:
        return None

    best = min(cands, key=lambda d: abs((d - anchor).total_seconds()))
    if prefer_past and best > anchor and (best - anchor).days > 90:
        past = [d for d in cands if d <= anchor]
        if past:
            return max(past)
    return best


def parse_flexible(text: str) -> datetime | None:
    """解析 'YYYY-MM-DD HH:MM' 这类绝对时间。"""
    text = (text or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


# ==========================================================================
# 解析：作业
# ==========================================================================

# 每条作业是一个 li，带 data 属性（详情直链）
_WORK_ITEM_RE = re.compile(r'<li[^>]*\bdata\s*=\s*"[^"]*"[^>]*>.*?</li>', re.S)
_WORK_TITLE_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S)
_WORK_SPAN_RE = re.compile(r"<span([^>]*)>(.*?)</span>", re.S)


def parse_work_list(html: str) -> list[dict[str, str]]:
    """
    解析作业列表页。

    条目形态（实测 2026-11）：
        <li onclick="goTask(this);" data="https://…mtaskmsgspecial?taskrefId=…&enc_task=…"
            data1="58309776">
            <div tabindex="0" role="text">
                <p>作业标题</p>
                <span>已完成</span>
                <span class="fr">剩余146小时58分钟</span>
            </div>
        </li>
    """
    items: list[dict[str, str]] = []
    for block in _WORK_ITEM_RE.findall(html):
        attrs = parse_attrs(block)
        link = attrs.get("data", "")
        title_m = _WORK_TITLE_RE.search(block)
        title = strip_tags(title_m.group(1)) if title_m else ""

        status, remain = "", ""
        for cls, inner in _WORK_SPAN_RE.findall(block):
            text = strip_tags(inner)
            if not text:
                continue
            if re.search(r"\bfr\b", cls):
                remain = text
            elif not status:
                status = text

        task_id = attrs.get("data1", "")
        if not task_id:
            m = re.search(r"taskrefId=(\d+)", link)
            task_id = m.group(1) if m else ""

        # 标题为空说明不是作业条目（可能是广告行之类），跳过
        if not title:
            continue

        items.append(
            {
                "title": title,
                "status": status,
                "remain": remain,
                "task_id": task_id,
                "link": link,
            }
        )
    return items


def parse_work_detail(
    html: str,
    anchor: datetime,
    *,
    hint_year: int | None = None,
    prefer_past: bool = False,
) -> dict[str, Any]:
    """
    解析作业详情页，拿绝对起止时间与题量。

    详情页只给 MM-DD HH:MM，年份靠 infer_year 补。
    """
    start = end = None
    for label, mo, dy, hh, mm in _DETAIL_TIME_RE.findall(html):
        dt = infer_year(
            int(mo), int(dy), int(hh), int(mm), anchor,
            hint_year=hint_year, prefer_past=prefer_past,
        )
        if "开始" in label:
            start = start or dt
        else:
            end = end or dt

    qty = ""
    m = re.search(r"共包含\s*(\d+)\s*道题(?:目)?", html)
    if m:
        qty = f"{m.group(1)}题"
    return {"start": start, "deadline": end, "qty": qty}


# ==========================================================================
# 解析：考试
# ==========================================================================

_EXAM_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_EXAM_COURSE_ID_RE = re.compile(r"courseId(?:%3D|=)(\d+)", re.I)


def parse_exam_list(html: str, course_map: dict[str, str]) -> list[Task]:
    """
    解析考试列表。

    这个接口不区分课程，一次返回当前账号的全部考试。
    科目靠行内 URL 里的 courseId 回查课程列表补齐；查不到就标「未知科目」。

    表格列：编号 / 考试名称 / 考试时间 / 考试时长 / 考试状态 / 作答状态 /
            分数 / 考试方式 / 操作
    """
    out: list[Task] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [strip_tags(td) for td in _EXAM_TD_RE.findall(row)]
        if len(cells) < 6:
            continue
        # 表头行会被 <th> 占掉，这里再兜一层：编号必须是数字
        if not cells[0].isdigit():
            continue

        name = cells[1]
        time_text = cells[2]
        duration = cells[3] if len(cells) > 3 else ""
        exam_state = cells[4] if len(cells) > 4 else ""
        answer_state = cells[5] if len(cells) > 5 else ""

        start = end = None
        m = _EXAM_RANGE_RE.search(time_text)
        if m:
            start = parse_flexible(m.group(1))
            end = parse_flexible(m.group(2))

        cm = _EXAM_COURSE_ID_RE.search(row)
        cid = cm.group(1) if cm else ""
        course = course_map.get(cid, "未知科目")

        note_bits = []
        if duration and duration.isdigit():
            note_bits.append(f"{duration}分钟")

        out.append(
            Task(
                kind="exam",
                course=course,
                title=name,
                status=exam_state,
                deadline=end,
                start=start,
                task_id=f"{cid}-{cells[0]}",
                note=" / ".join(note_bits),
                # 考试表格自带完整年份，是最可靠的时间来源
                source="table" if end else "none",
            )
        )
    return out


# ==========================================================================
# 抓取
# ==========================================================================


def fetch_works(
    client: Client,
    course: Course,
    now: datetime,
    *,
    detail_limit: int,
    detail_budget: list[int],
    debug: bool = False,
) -> list[Task]:
    """拉一门课的作业列表；对「未交」的逐条补详情页。"""
    resp = client.request(
        "GET",
        Endpoints.WORK_LIST,
        tag=f"worklist_{course.courseid}",
        params={
            "courseId": course.courseid,
            "classId": course.clazzid,
            "cpi": course.cpi or client.ut,
        },
        headers={"Referer": Endpoints.REFERER},
    )
    rows = parse_work_list(resp.text)

    tasks: list[Task] = []
    for row in rows:
        remain_delta = parse_remain(row["remain"])
        # 先用「剩余时长」估一个时刻，作为详情页补年份的参照
        anchor = now + remain_delta if remain_delta else now
        est = anchor

        task = Task(
            kind="work",
            course=course.name,
            title=row["title"],
            status=row["status"],
            deadline=est if remain_delta else None,
            hours_left=(
                round(remain_delta.total_seconds() / 3600, 2) if remain_delta else None
            ),
            remain_text=row["remain"],
            task_id=row["task_id"],
            link=row["link"],
            source="remain" if remain_delta else "none",
        )

        # 只给待办项补详情：已完成的截止时间对排期没意义，还白烧请求
        need_detail = task.is_todo and row["link"] and detail_budget[0] < detail_limit
        if need_detail:
            try:
                d = client.request(
                    "GET",
                    row["link"],
                    tag=f"workdetail_{row['task_id']}",
                    headers={"Referer": Endpoints.REFERER},
                )
                detail = parse_work_detail(
                    d.text,
                    anchor,
                    hint_year=guess_year_from_title(row["title"]),
                    # 列表没给剩余时长时 anchor 只能是 now，不可靠，倾向于已过期
                    prefer_past=remain_delta is None,
                )
                if detail["deadline"]:
                    task.deadline = detail["deadline"]
                    task.source = "detail"
                    task.hours_left = round(
                        (task.deadline - now).total_seconds() / 3600, 2
                    )
                if detail["start"]:
                    task.start = detail["start"]
                if detail["qty"]:
                    task.note = detail["qty"]
                detail_budget[0] += 1
            except CxError as exc:
                if debug:
                    log(f"      [警告] 详情页失败 {row['task_id']}：{exc}")

        tasks.append(task)
    return tasks


def fetch_exams(client: Client, course_map: dict[str, str], sample: Course) -> list[Task]:
    """
    拉全部考试。

    这个接口**不按课程过滤**（实测：传任意课程都返回同一份完整列表），
    但参数不能留空 —— 空 courseId/classId 会返回另一个页面、0 行数据。
    所以固定借第一门课的参数当"钥匙"。
    """
    resp = client.request(
        "GET",
        Endpoints.EXAM_LIST,
        tag="examlist",
        params={
            "courseId": sample.courseid,
            "classId": sample.clazzid,
            "cpi": sample.cpi or client.ut,
        },
        headers={"Referer": Endpoints.REFERER},
    )
    return parse_exam_list(resp.text, course_map)


# ==========================================================================
# 分档
# ==========================================================================

BUCKET_ORDER = ["urgent", "week", "later", "unknown", "expired"]
BUCKET_LABEL = {
    "urgent": "24 小时内",
    "week": "本周内（7 天）",
    "later": "7 天以上",
    "unknown": "截止时间未知",
    "expired": "已过期",
}


def bucket_of(task: Task, now: datetime) -> str:
    if task.deadline is None:
        return "unknown"
    delta = task.deadline - now
    if delta.total_seconds() < 0:
        return "expired"
    if delta <= timedelta(hours=24):
        return "urgent"
    if delta <= timedelta(days=7):
        return "week"
    return "later"


def fmt_dt(dt: datetime | None, now: datetime) -> str:
    if not dt:
        return "—"
    if dt.year != now.year:
        return dt.strftime("%Y-%m-%d %H:%M")
    return dt.strftime("%m-%d %H:%M")


def fmt_left(task: Task, now: datetime) -> str:
    """剩余时长。统一用调用方给的 now，保证同一份清单里的口径一致。"""
    if not task.deadline:
        return "—"
    seconds = (task.deadline - now).total_seconds()
    if seconds < 0:
        return "已过期"
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分钟"


def fmt_left_short(task: Task, now: datetime) -> str:
    """剩余时长的紧凑写法，给纯文本提示词用（「3天5时」而不是「3 天 5 小时」）。"""
    if not task.deadline:
        return "—"
    seconds = (task.deadline - now).total_seconds()
    if seconds < 0:
        return "已过期"
    days, rem = divmod(int(seconds), 86400)
    hours = rem // 3600
    if days:
        return f"{days}天{hours}小时" if hours else f"{days}天"
    if hours:
        return f"{hours}小时"
    return f"{rem // 60}分钟"


def sort_key(task: Task) -> tuple[int, float]:
    if task.deadline is None:
        return (1, float("inf"))
    return (0, task.deadline.timestamp())


# ==========================================================================
# 渲染：清单
# ==========================================================================


def render_checklist(
    tasks: list[Task],
    now: datetime,
    meta: dict[str, Any],
    *,
    ignore_courses: Iterable[str] = (),
    use_default_ignore: bool = True,
) -> str:
    kept, dropped = apply_ignore(
        tasks, ignore_courses, use_default_ignore=use_default_ignore
    )
    todo = [t for t in kept if t.is_todo]
    live = [t for t in todo if not (t.deadline and t.deadline < now)]
    expired_n = len(todo) - len(live)
    lines: list[str] = []
    a = lines.append

    a(f"# 学习通待办清单 · {now.strftime('%Y-%m-%d %H:%M')}")
    a("")
    head = (
        f"扫描 {meta.get('courses_scanned', 0)} 门课程，"
        f"共 {meta.get('tasks_total', 0)} 条作业/考试记录。"
        f"未过期待办 **{len(live)}** 项"
    )
    if expired_n:
        head += f"，已过期未交 {expired_n} 项"
    a(head + "。")
    if dropped:
        names = sorted({t.course for t in dropped})
        a("")
        a(f"> 已过滤 {len(dropped)} 条非学术课程记录（{('、'.join(names))}）。")
    a("")

    grouped: dict[str, list[Task]] = {}
    for t in todo:
        grouped.setdefault(bucket_of(t, now), []).append(t)

    for key in BUCKET_ORDER:
        bucket = grouped.get(key) or []
        if not bucket:
            continue
        bucket.sort(key=sort_key)
        a(f"## {BUCKET_LABEL[key]}（{len(bucket)}）")
        a("")
        a("| 科目 | 任务 | 截止时间 | 剩余 | 类型 |")
        a("|------|------|----------|------|------|")
        for t in bucket:
            kind = "考试" if t.kind == "exam" else "作业"
            a(
                f"| {t.course} | {t.title} | {fmt_dt(t.deadline, now)} "
                f"| {fmt_left(t, now)} | {kind} |"
            )
        a("")

    done_count = sum(1 for t in tasks if t.is_done)
    pending_count = sum(1 for t in tasks if t.status in WORK_PENDING)
    excluded = done_count + pending_count
    if excluded:
        a(f"> 另有 {excluded} 条已完成 / 待批阅 / 已互评，未列入待办。")
        a("")

    return "\n".join(lines)


# ==========================================================================
# 渲染：提示词
# ==========================================================================


def apply_ignore(
    tasks: list[Task],
    ignore_courses: Iterable[str] = (),
    *,
    use_default_ignore: bool = True,
) -> tuple[list[Task], list[Task]]:
    """
    按课程名子串过滤，返回 (保留, 被过滤)。

    默认会滤掉 DEFAULT_IGNORE_COURSES 里的非学术课程；用户传的 --ignore
    在此基础上追加，不会覆盖默认值。
    """
    rules = list(DEFAULT_IGNORE_COURSES) if use_default_ignore else []
    rules += [s.strip() for s in (ignore_courses or []) if s and s.strip()]
    if not rules:
        return list(tasks), []
    kept: list[Task] = []
    dropped: list[Task] = []
    for t in tasks:
        if any(rule in t.course for rule in rules):
            dropped.append(t)
        else:
            kept.append(t)
    return kept, dropped


def render_prompt(
    tasks: list[Task],
    now: datetime,
    *,
    hours_per_week: float = 15,
    ignore_courses: Iterable[str] = (),
    extra_context: str = "",
    compact: bool = True,
    use_default_ignore: bool = True,
) -> str:
    """
    生成可直接粘贴给时间规划 AI 的提示词。

    compact=True（默认）输出纯文本：对方如果不支持 Markdown，表格会散架，
    而且行数越少粘贴越省事。
    compact=False 输出带表格的详细 Markdown 版。
    """
    kept, _ = apply_ignore(tasks, ignore_courses, use_default_ignore=use_default_ignore)
    if compact:
        return _render_prompt_text(
            kept, now, hours_per_week=hours_per_week, extra_context=extra_context
        )
    return _render_prompt_markdown(
        kept, now, hours_per_week=hours_per_week, extra_context=extra_context
    )


def _group_by_course(tasks: list[Task], limit: int = 72) -> list[tuple[str, str]]:
    """
    把同一科目的多个任务并成一行，控制总长度。

    返回 [(科目, 描述)]。同科目任务太多时只列前几个再补「等 N 项」，
    避免一行长到没法读。
    """
    grouped: dict[str, list[Task]] = {}
    for t in tasks:
        grouped.setdefault(t.course, []).append(t)

    out: list[tuple[str, str]] = []
    for course, items in grouped.items():
        names = [t.title.strip() for t in items]
        # 全组状态一致时补一句状态，否则逐个标
        statuses = {t.status for t in items}
        tail = ""
        if len(statuses) == 1 and items[0].status:
            tail = f"（{items[0].status}）"

        picked: list[str] = []
        for name in names:
            trial = "、".join(picked + [name])
            if picked and len(trial) > limit:
                break
            picked.append(name)
        desc = "、".join(picked)
        if len(picked) < len(names):
            desc += f" 等 {len(names)} 项"
        out.append((course, desc + tail))
    return out


def _render_prompt_text(
    tasks: list[Task],
    now: datetime,
    *,
    hours_per_week: float = 15,
    extra_context: str = "",
) -> str:
    """
    纯文本提示词，面向能力较弱的 AI（国区语音助手一类）。

    这类模型不会权衡取舍，只会照着指令填空，所以模板守四条：
    1. 单一任务：只让它排时间，不让它评估优先级或补交价值
    2. 排序前置：本地排好序、打好「今天必须做」标记，它只负责照抄
    3. 固定模板：给一段能直接模仿的输出样例
    4. 明确禁止：不提问、不加任务、不解释、不总结
    """
    todo = sorted([t for t in tasks if t.is_todo], key=sort_key)
    expired = [t for t in todo if t.deadline and t.deadline < now]
    live = [t for t in todo if not (t.deadline and t.deadline < now)]

    works = [t for t in live if t.kind == "work" and t.deadline]
    exams = [t for t in live if t.kind == "exam"]
    unknown = [t for t in live if t.deadline is None]

    # 每天排多少：按周总量折算，但不超过 3 小时
    daily = max(0.5, round(min(3.0, hours_per_week / 5) * 2) / 2)
    weekday = "一二三四五六日"[now.weekday()]

    L: list[str] = []
    a = L.append

    a("帮我排一份学习时间表。只做这一件事，不要说别的话。")
    a("")
    a(f"【我的情况】今天是 {now.strftime('%Y-%m-%d')} 周{weekday}，现在是 {now.strftime('%H:%M')}。")
    a(f"我每周能学 {hours_per_week:g} 小时，晚上和周末有空。")
    if extra_context.strip():
        a(extra_context.strip())
    a("")

    if works:
        a(f"【要做的作业】共 {len(works)} 项，已经按截止时间排好序，第 1 项最急")
        for i, t in enumerate(works, 1):
            left = t.deadline - now if t.deadline else None
            urgent = "【最优先，尽早排】" if left and left < timedelta(hours=24) else ""
            a(
                f"{i}. {t.course}-{t.title}"
                f"（{fmt_dt(t.deadline, now)} 前必须做完，还剩{fmt_left_short(t, now)}）{urgent}"
            )
        a("")

    if exams:
        a(f"【要参加的考试】{len(exams)} 项，时间固定不能改，不要排进时间表")
        for i, t in enumerate(exams, 1):
            limit = f"，限时{t.note}" if t.note else ""
            a(f"{i}. {t.course}-{t.title}（{fmt_dt(t.deadline, now)} 前完成{limit}）")
        a("")

    # 只给单行格式示例，不给整段日程示范。
    # 整段示范里必然带具体钟点，而弱 AI 会照抄：要么抄到已过去的时段，
    # 要么把明天下午就截止的任务排到晚上。示例任务也挑截止时间充裕的。
    example_task = next(
        (t for t in works if t.deadline and t.deadline > now + timedelta(days=2)),
        None,
    )
    day_hint = (now + timedelta(days=1)).strftime("%m-%d")
    day_week = "一二三四五六日"[(now + timedelta(days=1)).weekday()]

    a("【输出格式】不要加开场白，不要写总结")
    a(f"第一行写日期，例如：{day_hint} 周{day_week}")
    if example_task:
        a(
            "下面每行写「时间 任务名」，例如："
            f"19:00-20:00 {example_task.course}-{example_task.title}"
        )
    else:
        a("下面每行写「时间 任务名」，例如：19:00-20:00 任务名")
    a("同一项没做完，下一行任务名后面加「（继续）」")
    a("换一天就重新写一行日期，再接当天的几行")
    a("")
    a("【必须遵守】")
    a("1. 每项都必须排在自己的截止时间之前，排到晚了的算错")
    a("2. 标了【最优先，尽早排】的，先排掉，一个都不能漏")
    a("3. 其余按清单顺序接着排，不要跳项，所有任务都要排进去")
    a("4. 每项给 30 到 60 分钟，一次没做完就在下一天写「（继续）」")
    a(f"5. 每天最多 {daily:g} 小时，一周合计不超过 {hours_per_week:g} 小时")
    a("6. 任务名照抄，不要改写、不要合并、不要翻译")
    a("7. 只排上面清单里的作业，不要自己加新任务")
    a("8. 不要问我问题，不要解释理由，不要写总结，只输出时间表")

    skipped: list[str] = []
    for group, label in ((unknown, "没有截止时间"), (expired, "已经过期")):
        if not group:
            continue
        courses: list[str] = []
        for t in group:
            if t.course not in courses:
                courses.append(t.course)
        skipped.append(f"- {len(group)} 项{label}：{'、'.join(courses[:6])}")
    if skipped:
        a("")
        a("【不用管】下面这些不要排进时间表，也不要问我怎么处理")
        L.extend(skipped)

    return "\n".join(L)


def _render_prompt_markdown(
    tasks: list[Task],
    now: datetime,
    *,
    hours_per_week: float = 15,
    extra_context: str = "",
) -> str:
    """详细版提示词（Markdown 表格）。给支持 Markdown 的 AI 用。"""
    todo = sorted([t for t in tasks if t.is_todo], key=sort_key)
    expired = sorted(
        [t for t in todo if t.deadline and t.deadline < now],
        key=sort_key,
    )
    live = [t for t in todo if not (t.deadline and t.deadline < now)]

    works = [t for t in live if t.kind == "work" and t.deadline]
    exams = [t for t in live if t.kind == "exam"]
    expired_works = [t for t in expired if t.kind == "work"]
    expired_exams = [t for t in expired if t.kind == "exam"]

    L: list[str] = []
    a = L.append

    a("# 请帮我制定学习待办计划")
    a("")
    a(
        "下面是我从学习通同步下来的真实作业与考试数据。"
        "请你据此为我制定一份**可执行**的待办计划。"
    )
    a("")
    a("## 我的情况")
    a("")
    a("- 身份：大二在校学生，软件工程专业")
    a(f"- 当前时间：{now.strftime('%Y-%m-%d %H:%M')}（周{'一二三四五六日'[now.weekday()]}）")
    a(f"- 每周可投入学习时间：约 {hours_per_week:g} 小时（工作日晚上 + 周末，可自行分配）")
    if extra_context.strip():
        a(f"- 补充说明：{extra_context.strip()}")
    a("")

    if works:
        a(f"## 一、待完成作业（有明确截止时间，{len(works)} 项）")
        a("")
        a("| # | 科目 | 作业 | 截止时间 | 剩余 | 备注 |")
        a("|---|------|------|----------|------|------|")
        for i, t in enumerate(works, 1):
            multi = any(
                o.course == t.course and o.title == t.title for o in works[: i - 1]
            )
            title = t.title + ("（多班级）" if multi else "")
            a(
                f"| {i} | {t.course} | {title} | {fmt_dt(t.deadline, now)} "
                f"| {fmt_left(t, now)} | {t.note or '—'} |"
            )
        a("")
    else:
        a("## 一、待完成作业")
        a("")
        a("暂无带明确截止时间的作业。")
        a("")

    if exams:
        a(f"## 二、待参加考试（{len(exams)} 项）")
        a("")
        a("| # | 科目 | 考试 | 开放时间 | 截止时间 | 剩余 | 时长 |")
        a("|---|------|------|----------|----------|------|------|")
        for i, t in enumerate(exams, 1):
            a(
                f"| {i} | {t.course} | {t.title} | {fmt_dt(t.start, now)} "
                f"| {fmt_dt(t.deadline, now)} | {fmt_left(t, now)} | {t.note or '—'} |"
            )
        a("")
        a("> 考试有固定时间窗口，错过无法补考，排期时请优先锁定。")
        a("")

    unknown = [t for t in live if t.deadline is None]
    if unknown:
        a(f"## 三、截止时间未知（{len(unknown)} 项）")
        a("")
        a(
            "平台上没有显示截止时间：可能老师没设硬性截止，也可能是平台不展示。"
            "**请先帮我判断哪些还需要交**，不要默认它们不紧急，也不要盲目排进主计划。"
        )
        a("")
        a("| 科目 | 任务 | 状态 | 线索 |")
        a("|------|------|------|------|")
        for t in unknown:
            yr = guess_year_from_title(t.title)
            hint = f"名称写着 {yr} 年，疑为历史作业" if yr and yr < now.year else "—"
            a(f"| {t.course} | {t.title} | {t.status} | {hint} |")
        a("")

    if expired_works or expired_exams:
        a(f"## 四、已过期但未交（{len(expired_works) + len(expired_exams)} 项）")
        a("")
        a("这些已经过了截止时间。**不要排进主计划**，但请帮我判断哪些值得联系老师补交。")
        a("")
        a("| 科目 | 任务 | 原截止时间 | 类型 |")
        a("|------|------|-----------|------|")
        for t in sorted(expired_works + expired_exams, key=sort_key):
            kind = "考试" if t.kind == "exam" else "作业"
            a(f"| {t.course} | {t.title} | {fmt_dt(t.deadline, now)} | {kind} |")
        a("")

    a("## 请你这样帮我")
    a("")
    a(
        "1. **排优先级**：按「紧迫度 × 重要性」排序，明确告诉我今天必须做什么、"
        "明天做什么，以及哪些可以往后放。"
    )
    a(
        "2. **拆成小步骤**：把每项作业拆成 30–60 分钟能完成的具体动作"
        "（例如「读题 + 列提纲」「写完第一版代码」「跑通测试」），"
        "不要只写「完成实验三」这种无法直接执行的话。"
    )
    a(
        "3. **标出风险**：如果某项剩余时间明显不够用，单独警告我，"
        "并给出取舍建议（比如先保哪门、放弃哪门、要不要申请延期）。"
    )
    a("4. **留缓冲**：不要把时间排满，每天至少留 20% 空白应对突发情况。")
    a(
        "5. **输出格式**：按日期分组的清单，每项包含「时间段 + 具体动作 + 完成标志」，"
        "最后给一个本周总览（哪天最忙、哪天相对轻松）。"
    )
    a("")
    a("如果信息不足以判断（比如某门课的作业难度、老师要求），请直接问我，不要自己编。")
    a("")

    return "\n".join(L)


# ==========================================================================
# 缓存
# ==========================================================================


def save_cache(tasks: list[Task], meta: dict[str, Any]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": VERSION,
        "synced_at": now_iso(),
        "meta": meta,
        "tasks": [t.to_json() for t in tasks],
    }
    CACHE_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_cache() -> tuple[list[Task], dict[str, Any]]:
    if not CACHE_FILE.exists():
        raise CxError(
            f"没有找到缓存（{CACHE_FILE}）。先跑一次 sync 生成。"
        )
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise CxError(f"缓存文件损坏，重新跑一次 sync：{exc}") from exc
    tasks = [Task.from_json(d) for d in data.get("tasks") or []]
    return tasks, data.get("meta") or {}


# ==========================================================================
# 输出文件
# ==========================================================================


# ==========================================================================
# Tiimo 适配
#
# Tiimo 的 Co-planner（✨ 按钮）只处理「今天」这一段，喂跨周清单它会
# 全部塞进当天。所以先按天切，每天一段，每段都能整段粘进去。
# ==========================================================================


def _short_course(name: str, limit: int = 8) -> str:
    """课程名太长会把 Tiimo 时间轴的标题挤爆，超长截断。"""
    name = name.strip()
    if len(name) <= limit:
        return name
    cut = name[:limit]
    # 截断点如果落在括号里，右括号就没了，补上会很怪，直接丢掉半个括号
    for left, right in (("（", "）"), ("(", ")")):
        if cut.count(left) > cut.count(right):
            cut = cut[: cut.rindex(left)]
    return cut or name[:limit]


def estimate_minutes(task: Task) -> int:
    """
    单个专注块的时长（分钟）。

    Tiimo 自己也会估，但它看不到题量。这里只在题量足够大时才按题量放大，
    否则给 60 分钟——大学生的学习任务一次坐下通常也就这么久。
    """
    m = re.search(r"(\d+)\s*题", task.note or "")
    if m:
        n = int(m.group(1))
        if n >= 5:
            return min(120, max(45, n * 5))
    return 60


# ==========================================================================
# 课程表：把上课时段视为「已占用」，作业只排进空档
# ==========================================================================
#
# 起因：`plan_to_events` 原先假定 19:00–22:30 整段空闲，而真实课表里
# 周一到周五晚上都有课（最晚 20:55 下课），作业块必然叠在课上。
# 读入课程表后，排期改成两步：先按教学周算出当天真正的空档，再往里填。
#
# 没配课程表时全部退回旧行为，不改变任何已有环境的结果。


@dataclass
class CourseSlot:
    """一节课的固定占用。weeks 是有效的教学周集合。"""

    weekday: int  # 1=周一 … 7=周日
    start: dtime
    end: dtime
    name: str
    weeks: frozenset[int]


def parse_weeks(text: str) -> frozenset[int]:
    """
    解析周次写法：'1-17' / '3,5,7' / '1-7,9-12' / '14'。

    逗号分隔多段，每段是 'a-b' 区间或单个数字。解析不出的段直接跳过，
    最终为空则由调用方丢弃该条——宁可少占用，也不要错误地挡住时间。
    """
    out: set[int] = set()
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, _, hi = part.partition("-")
            try:
                a, b = int(lo), int(hi)
            except ValueError:
                continue
            out.update(range(min(a, b), max(a, b) + 1))
        else:
            try:
                out.add(int(part))
            except ValueError:
                continue
    return frozenset(w for w in out if w >= 1)


def load_courses(path: Path | None = None) -> tuple[list[CourseSlot], date | None]:
    """
    读课程表配置，返回 (课程列表, 第一周周一)。

    文件不存在返回 ([], None)，排期退回固定窗口的老行为。
    第一周周一是「第几教学周」的基准，缺了就没法判断单双周，直接不启用。
    """
    path = path or COURSES_CONF
    if not path.exists():
        return [], None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log(f"  [课表] 读取失败（{type(exc).__name__}: {exc}），退回固定时段排期")
        return [], None

    term_start: date | None = None
    if raw.get("第一周周一"):
        try:
            term_start = date.fromisoformat(str(raw["第一周周一"]).strip())
        except ValueError:
            log("  [课表] 第一周周一 不是 YYYY-MM-DD 格式，退回固定时段排期")
            return [], None
    if term_start is None:
        log("  [课表] 缺 第一周周一，无法判断单双周，退回固定时段排期")
        return [], None

    slots: list[CourseSlot] = []
    skipped = 0
    for item in raw.get("课程", []):
        try:
            wd = int(item["周几"])
            s = parse_hhmm(str(item["开始"]))
            e = parse_hhmm(str(item["结束"]))
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        weeks = parse_weeks(str(item.get("周次", "")))
        if not (1 <= wd <= 7) or not s or not e or s >= e or not weeks:
            skipped += 1
            continue
        slots.append(CourseSlot(wd, s, e, str(item.get("名称", "")), weeks))

    if skipped:
        log(f"  [课表] 有 {skipped} 条格式不正确已跳过，请检查 {path.name}")
    return slots, term_start


def week_no(day: date, term_start: date) -> int:
    """day 属于第几个教学周（第一周周一算第 1 周）。"""
    return (day - term_start).days // 7 + 1


def busy_blocks(
    day: date, slots: list[CourseSlot], term_start: date
) -> list[tuple[dtime, dtime]]:
    """某天真正要上的课时段，重叠的合并（同一时段可能排了单双周两门课）。"""
    wk = week_no(day, term_start)
    wd = day.isoweekday()
    raw = sorted(
        (s.start, s.end) for s in slots if s.weekday == wd and wk in s.weeks
    )
    merged: list[tuple[dtime, dtime]] = []
    for s, e in raw:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def add_minutes(t: dtime, n: int) -> dtime:
    """给时刻加分钟，跨零点时回绕（排期不会用到跨零点，只求不抛异常）。"""
    return (datetime.combine(date(2000, 1, 1), t) + timedelta(minutes=n)).time()


def free_windows(
    day: date,
    slots: list[CourseSlot],
    term_start: date | None,
    *,
    day_start: dtime,
    day_end: dtime,
    min_minutes: int = 45,
    gap_minutes: int = ICS_AFTER_CLASS_GAP,
) -> list[tuple[dtime, dtime]]:
    """
    某天 [day_start, day_end) 内可以用来写作业的空档。

    gap_minutes：课程结束后先喘口气再开工。只加在「下课」形成的起点上，
    day_start 是日程本来就没有更早的空档，不需要缓冲。

    短于 min_minutes 的碎片丢掉：25 分钟塞不下一项作业，
    排上去只是「打开电脑又关掉」，反而让人以为今天有时间。
    """
    busy = busy_blocks(day, slots, term_start) if (slots and term_start) else []
    windows: list[tuple[dtime, dtime]] = []
    cur = day_start
    for s, e in busy:
        if s > cur:
            windows.append((cur, s))
        resume = add_minutes(e, gap_minutes) if gap_minutes else e
        if resume > cur:
            cur = resume
    if cur < day_end:
        windows.append((cur, day_end))
    return [
        (s, e)
        for s, e in windows
        if (e.hour * 60 + e.minute) - (s.hour * 60 + s.minute) >= min_minutes
    ]


def window_minutes(ws: list[tuple[dtime, dtime]]) -> int:
    """一组空档的总分钟数。"""
    return sum((e.hour * 60 + e.minute) - (s.hour * 60 + s.minute) for s, e in ws)


def plan_days(
    tasks: list[Task],
    now: datetime,
    *,
    daily_minutes: int = 120,
    horizon_days: int = 14,
    blocked_from: datetime | None = None,
    capacity_fn: Callable[[date], int] | None = None,
    daily_fn: Callable[[date], int] | None = None,
) -> dict[date, list[tuple[Task, int]]]:
    """
    把待办按天分配，每天不超过 daily_minutes。

    规则：
    - 只排作业，不排考试（考试有固定时间窗口，不占作业时间）
    - 只排有截止时间的，按截止时间从紧到松，紧急的先占坑
    - 超过 horizon_days 的不排：两个月后的阅读现在排上只会制造焦虑
    - 截止当天留 2 小时缓冲，别把活排到最后一刻
    - 所有天都满了就压到最后可排日，宁可超载也不漏

    blocked_from：今天的可用时段起点。日历场景从 19:00 起排，若现在已过
    19:00，今天这个窗口就作废了，得从明天开始——否则会把事件排到过去。
    传 None（默认）时行为与原来完全一致，供 Tiimo 文本方案继续使用。

    capacity_fn：某天实际能装多少分钟（按课表算空档时传入）。不传就退回
    daily_minutes 这个上限；传了就取「空档总量」和上限的较小值，
    两个约束同时生效——空档再大也不该一天堆四小时。

    daily_fn：按天给不同的每日上限（周末想多扛就传它）。不传则所有天
    统一用 daily_minutes。
    """
    today = now.date()
    horizon = today + timedelta(days=horizon_days)

    def cap(day: date) -> int:
        limit = daily_fn(day) if daily_fn else daily_minutes
        if capacity_fn is None:
            return limit
        return min(capacity_fn(day), limit)

    live = [
        t
        for t in tasks
        if t.is_todo
        and t.kind == "work"
        and t.deadline
        and t.deadline > now
        and t.deadline.date() <= horizon
    ]
    live.sort(key=sort_key)

    # 太晚了就别往今天塞：凌晨补作业只会变成第二天的事
    first_day = today if now.hour < 22 else today + timedelta(days=1)
    # 日历场景：今天的可用窗口起点已过，今天就排不进去了
    if blocked_from is not None and now >= blocked_from:
        first_day = max(first_day, today + timedelta(days=1))

    load: dict[date, int] = {}
    plan: dict[date, list[tuple[Task, int]]] = {}

    for t in live:
        need = estimate_minutes(t)
        last = min((t.deadline - timedelta(hours=2)).date(), horizon)
        if last < first_day:
            last = first_day

        day = first_day
        while day <= last and load.get(day, 0) + need > cap(day):
            day += timedelta(days=1)
        if day > last:
            day = last

        plan.setdefault(day, []).append((t, need))
        load[day] = load.get(day, 0) + need
    return plan


def _tiimo_line(task: Task, minutes: int, now: datetime) -> str:
    """
    一行一个任务，Tiimo 的 Co-planner 直接吃这种格式。

    截止信息塞进括号里，这样时间轴上的标题本身就带紧迫感。
    """
    name = f"{_short_course(task.course)}-{task.title}"
    return f"{name}（{fmt_left_short(task, now)}后截止）{minutes}分钟"


def render_tiimo_today(
    tasks: list[Task],
    now: datetime,
    *,
    daily_minutes: int = 120,
    ignore_courses: Iterable[str] = (),
    use_default_ignore: bool = True,
) -> tuple[date, str]:
    """
    渲染「下一次要做的那天」，返回 (日期, 可直接粘贴的文本)。

    刻意不带任何标题行：整段选中复制，粘进 Co-planner 就完事。
    """
    kept, _ = apply_ignore(tasks, ignore_courses, use_default_ignore=use_default_ignore)
    plan = plan_days(kept, now, daily_minutes=daily_minutes)
    if not plan:
        return (now.date(), "")

    day = min(plan)
    text = "\n".join(_tiimo_line(t, m, now) for t, m in plan[day])
    return (day, text)


def render_tiimo_schedule(
    tasks: list[Task],
    now: datetime,
    *,
    daily_minutes: int = 120,
    horizon_days: int = 14,
    ignore_courses: Iterable[str] = (),
    use_default_ignore: bool = True,
) -> str:
    """按天分段的全景排期，给人看，也方便提前粘后面几天。"""
    kept, _ = apply_ignore(tasks, ignore_courses, use_default_ignore=use_default_ignore)
    plan = plan_days(
        kept, now, daily_minutes=daily_minutes, horizon_days=horizon_days
    )

    scheduled = {id(t) for items in plan.values() for t, _ in items}
    far = [
        t
        for t in kept
        if t.is_todo
        and t.kind == "work"
        and t.deadline
        and t.deadline > now
        and id(t) not in scheduled
    ]

    if not plan and not far:
        return "最近两周没有要交的作业。\n"

    lines: list[str] = []
    a = lines.append
    a(f"# Tiimo 排期（每天上限 {daily_minutes} 分钟，只排 {horizon_days} 天内）")
    a("# 每段第一行是日期标记，复制时跳过它，只复制下面的任务行")
    a("")
    for day in sorted(plan):
        items = plan[day]
        total = sum(m for _, m in items)
        a(f"【{day.strftime('%m-%d')} 周{'一二三四五六日'[day.weekday()]}｜{len(items)}项 {total}分钟】")
        for t, m in items:
            a(_tiimo_line(t, m, now))
        a("")

    if far:
        a(f"# 另有 {len(far)} 项在 {horizon_days} 天后截止，暂不排期：")
        for t in sorted(far, key=sort_key):
            a(f"#   {_short_course(t.course)}-{t.title}（{fmt_dt(t.deadline, now)}）")
    return "\n".join(lines)


# ==========================================================================
# 日历（iCalendar / .ics）
# ==========================================================================
#
# 四条设计取舍，改之前先读 references/api-notes.md：
#   1. 时间一律写 UTC（...Z），不用 TZID + VTIMEZONE。手写 VTIMEZONE 一旦
#      有错 iOS 会整份拒收，UTC 没有子结构可写错；Asia/Shanghai 1991 年后
#      无夏令时，减 8 小时是确定换算，也不需要 Windows 上额外装 tzdata。
#   2. 折行按 75「字节」不是 75 字符。中文必须逐字符累加字节数，
#      line[:75] 会把汉字切成两半，解码出来就是乱码。
#   3. 写盘必须 write_bytes。Windows 的 write_text 会把 \n 翻成 \r\n，
#      叠上我们自己写的 \r\n 就成了 \r\r\n，解析器直接报错。
#   4. 不放任务链接。Task.link 里带 userId，属于学号类标识，不该上公网。


@dataclass
class IcsEvent:
    """一条待写入日历的事件。start/end 都是 naive 本地时间（UTC+8）。"""

    uid: str
    start: datetime
    end: datetime
    summary: str
    description: str = ""
    categories: list[str] = field(default_factory=list)


def ics_escape(text: str) -> str:
    """
    RFC 5545 的 TEXT 值转义。

    顺序很关键：必须先转反斜杠，否则后面加进去的 \\; 会被再转一遍。
    """
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def ics_fold(line: str, limit: int = 75) -> str:
    """
    按字节折行：每行不超过 limit 个 octet，续行以一个空格开头。

    边界是字节不是字符，所以逐字符累加 len(ch.encode())。
    """
    out: list[str] = []
    cur: list[str] = []
    size = 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        # 续行自带一个前导空格，可用空间少 1 字节
        cap = limit if not out else limit - 1
        if size + n > cap:
            out.append("".join(cur))
            cur = []
            size = 0
        cur.append(ch)
        size += n
    out.append("".join(cur))
    return "\r\n ".join(out)


def to_utc(dt: datetime) -> datetime:
    """naive 本地时间（UTC+8）→ aware UTC。"""
    if dt.tzinfo is None:
        return (dt - timedelta(hours=8)).replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_ics_dt(dt: datetime) -> str:
    """ICS 的 UTC 时间写法：20261113T110000Z。"""
    return to_utc(dt).strftime("%Y%m%dT%H%M%SZ")


def parse_note_minutes(note: str) -> int | None:
    """从备注里抠出考试时长，如「100 分钟」→ 100。"""
    m = re.search(r"(\d+)\s*分钟", note or "")
    if m:
        n = int(m.group(1))
        if 5 <= n <= 600:
            return n
    return None


def event_uid(task: Task) -> str:
    """
    稳定的 UID —— 决定 iOS 上是「更新同一条」还是「多出一条」。

    硬要求：同一份作业换天重排，UID 必须不变；改截止时间、改排期也不变。
    所以种子只取平台侧稳定标识，绝不掺日期或分钟数。

    考试要特殊处理：它的 task_id 形如 "{courseId}-{行号}"，行号会随新增
    考试漂移，不能当种子，退回用「课程名 + 标题」。
    """
    if task.kind == "work" and task.task_id:
        seed = "w:" + task.task_id
    elif task.kind == "exam":
        seed = "e:%s|%s" % (task.course.strip(), task.title.strip())
    else:
        seed = "%s:%s|%s" % (task.kind, task.course.strip(), task.title.strip())
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]
    return f"{digest}@{ICS_UID_DOMAIN}"


def _work_description(task: Task, now: datetime) -> str:
    """作业事件的备注。刻意不含链接，避免把 userId 带上公网。"""
    bits: list[str] = []
    if task.deadline:
        bits.append(
            f"截止：{task.deadline.strftime('%m-%d %H:%M')}"
            f"（还剩{fmt_left_short(task, now)}）"
        )
    if task.status:
        bits.append(f"状态：{task.status}")
    if task.note:
        bits.append(task.note)
    return "\n".join(bits)


def parse_hhmm(text: str) -> dtime | None:
    """
    解析 "21:10" / "7:05" 这类时刻字符串，失败返回 None。

    之所以单独写而不是 strptime：strptime("%H:%M") 对 "7:5" 会报错，
    而用户手敲参数时很自然会写这种短格式。
    """
    text = (text or "").strip()
    if not text:
        return None
    parts = text.split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return dtime(h, m)


def _next_slot(dt: datetime, step_minutes: int = 30) -> datetime:
    """向上取整到下一个 step_minutes 刻度（9:18 → 9:30）。"""
    base = dt.replace(second=0, microsecond=0)
    if base < dt:
        base += timedelta(minutes=1)
    return base + timedelta(minutes=(-base.minute) % step_minutes)


def plan_to_events(
    plan: dict[date, list[tuple[Task, int]]],
    *,
    now: datetime,
    start_hour: int = ICS_START_HOUR,
    window_end: dtime = ICS_WINDOW_END,
    windows_fn: Callable[[date], list[tuple[dtime, dtime]]] | None = None,
) -> list[IcsEvent]:
    """
    把「哪天 + 多少分钟」推成具体钟点。

    从 start_hour 起排，块与块背靠背不留间隔：每天上限 120 分钟时，
    19:00–20:00、20:00–21:00 正好铺满；留空档反而会让第三块越过 21:00。

    一个必须处理的边界：作业在「当天窗口打开之前」就截止（比如今天 14:43
    截止，而窗口是 19:00）。这种如果按常规逻辑算，可用时长为负、会被跳过，
    结果就是「今天必须交的作业在日历上完全不存在」——最危险的一种失败。
    所以这类改成从下一个整点就开始，并在标题上打【今天截止】。
    """
    if windows_fn is not None:
        return _plan_into_windows(plan, now=now, windows_fn=windows_fn)

    events: list[IcsEvent] = []
    for day in sorted(plan):
        cursor = datetime.combine(day, dtime(hour=start_hour))
        hard_stop = datetime.combine(day, window_end)

        for task, minutes in plan[day]:
            # ---- 情况一：截止时刻早于当晚窗口，改成“尽早插队” ----
            if task.deadline and task.deadline <= cursor:
                start = _next_slot(now)
                if start >= task.deadline:
                    log(f"    [警告] {task.title} 已到截止时间，无法排入日历")
                    continue
                end = min(start + timedelta(minutes=minutes), task.deadline)
                if (end - start).total_seconds() < ICS_MIN_BLOCK_MINUTES * 60:
                    log(f"    [警告] {task.title} 剩余时间不足 {ICS_MIN_BLOCK_MINUTES} 分钟")
                    continue
                flag = "【今天截止】" if task.deadline.date() == now.date() else "【即将截止】"
                events.append(
                    IcsEvent(
                        uid=event_uid(task),
                        start=start,
                        end=end,
                        summary=f"{flag}{task.course}-{task.title}",
                        description=_work_description(task, now),
                        categories=[task.course],
                    )
                )
                continue

            # ---- 情况二：常规晚间窗口，连着排 ----
            end = cursor + timedelta(minutes=minutes)
            if end > hard_stop:
                end = hard_stop
            if task.deadline and end > task.deadline:
                end = task.deadline
            if (end - cursor).total_seconds() < ICS_MIN_BLOCK_MINUTES * 60:
                log(f"    [跳过] {task.title}：当天可用窗口不足 {ICS_MIN_BLOCK_MINUTES} 分钟")
                continue
            events.append(
                IcsEvent(
                    uid=event_uid(task),
                    start=cursor,
                    end=end,
                    summary=f"{task.course}-{task.title}",
                    description=_work_description(task, now),
                    categories=[task.course],
                )
            )
            cursor = end
    return events


def _plan_into_windows(
    plan: dict[date, list[tuple[Task, int]]],
    *,
    now: datetime,
    windows_fn: Callable[[date], list[tuple[dtime, dtime]]],
) -> list[IcsEvent]:
    """
    有课程表时的排法：任务块逐个填进当天空档，不再从固定 19:00 起排。

    一个任务块不拆开——拆成两段会在 Tiimo 上变成两条莫名的事件。
    当前窗口塞不下就换下一个窗口，全都塞不下才跳过并报警，
    让「今天排不进去」这件事在日志里可见，而不是悄悄消失。
    """
    events: list[IcsEvent] = []
    for day in sorted(plan):
        wins = [[datetime.combine(day, s), datetime.combine(day, e)] for s, e in windows_fn(day)]
        first_win_start = wins[0][0] if wins else datetime.combine(day, dtime(23, 59))

        wi = 0
        for task, minutes in plan[day]:
            # 截止时刻早于当天第一个空档：课上到一半就该交了。
            # 这种情况交作业优先于上课，从当下插队并打标，绝不能让它消失。
            if task.deadline and task.deadline <= first_win_start:
                start = _next_slot(now)
                if start >= task.deadline:
                    log(f"    [警告] {task.title} 已到截止时间，无法排入日历")
                    continue
                end = min(start + timedelta(minutes=minutes), task.deadline)
                if (end - start).total_seconds() < ICS_MIN_BLOCK_MINUTES * 60:
                    log(f"    [警告] {task.title} 剩余时间不足 {ICS_MIN_BLOCK_MINUTES} 分钟")
                    continue
                flag = "【今天截止】" if task.deadline.date() == now.date() else "【即将截止】"
                events.append(
                    IcsEvent(
                        uid=event_uid(task),
                        start=start,
                        end=end,
                        summary=f"{flag}{task.course}-{task.title}",
                        description=_work_description(task, now),
                        categories=[task.course],
                    )
                )
                continue

            placed = False
            while wi < len(wins):
                ws, we = wins[wi]
                # 今天从「现在」起算时带秒，对齐到 5 分钟刻度才好看
                start = _next_slot(max(ws, now), 5)
                end = start + timedelta(minutes=minutes)
                if task.deadline and end > task.deadline:
                    end = task.deadline
                if (end - start).total_seconds() < ICS_MIN_BLOCK_MINUTES * 60 or end > we:
                    wi += 1
                    continue
                events.append(
                    IcsEvent(
                        uid=event_uid(task),
                        start=start,
                        end=end,
                        summary=f"{task.course}-{task.title}",
                        description=_work_description(task, now),
                        categories=[task.course],
                    )
                )
                wins[wi][0] = end
                placed = True
                break
            if not placed:
                log(f"    [跳过] {task.title}：{day:%m-%d} 空档放不下 {minutes} 分钟")
    return events


def exam_to_events(
    tasks: list[Task],
    *,
    now: datetime,
    window_max: timedelta = ICS_EXAM_WINDOW_MAX,
) -> list[IcsEvent]:
    """
    考试事件。

    分两支，因为学习通的「考试」有两种形态：
      - 真·限时考试：窗口几十分钟到几小时，按真实起止画
      - 开放式作答：窗口长达几十天（实测毛概那场 37 天），改成「截止前
        N 分钟」的块。照真实起止画会在 Tiimo 上生成一条横跨一个多月的
        巨型块，把每天的日程图全糊住。
    """
    events: list[IcsEvent] = []
    for t in tasks:
        if not t.is_todo or t.kind != "exam":
            continue
        dur = parse_note_minutes(t.note) or 60
        s, e = t.start, t.deadline

        if s and e and (e - s) <= window_max:
            start, end = s, e
            summary = f"考试 {t.course}-{t.title}"
            desc = (
                f"考试时间：{s.strftime('%m-%d %H:%M')}–{e.strftime('%m-%d %H:%M')}"
                f"，限时 {dur} 分钟"
            )
        elif e:
            end = e
            start = e - timedelta(minutes=dur)
            summary = f"考试截止 {t.course}-{t.title}"
            span = f"{s.strftime('%m-%d %H:%M')} 至 " if s else ""
            desc = (
                f"作答窗口：{span}{e.strftime('%m-%d %H:%M')}\n"
                f"限时 {dur} 分钟，须在截止前进入"
            )
        elif s:
            start = s
            end = s + timedelta(minutes=dur)
            summary = f"考试 {t.course}-{t.title}"
            desc = f"开考：{s.strftime('%m-%d %H:%M')}，限时 {dur} 分钟"
        else:
            log(f"    [跳过] 考试「{t.title}」没有起止时间，无法落格")
            continue

        if end <= now:
            continue
        events.append(
            IcsEvent(
                uid=event_uid(t),
                start=start,
                end=end,
                summary=summary,
                description=desc,
                categories=["考试", t.course],
            )
        )
    return events


def render_ics(
    events: list[IcsEvent],
    *,
    now: datetime,
    calname: str = ICS_CALNAME,
    ttl_minutes: int = 60,
) -> str:
    """
    渲染完整的 .ics 文本。

    返回值里已经是 CRLF 了，写盘务必用 write_bytes，别用 write_text。
    """
    stamp = fmt_ics_dt(now)
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//WorkBuddy//Chaoxing Homework Sync//CN",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{ics_escape(calname)}",
        "X-WR-TIMEZONE:Asia/Shanghai",
        f"REFRESH-INTERVAL;VALUE=DURATION:PT{ttl_minutes}M",
        f"X-PUBLISHED-TTL:PT{ttl_minutes}M",
    ]

    seen: dict[str, int] = {}
    for ev in events:
        uid = ev.uid
        # 同课程同名的两场考试会撞 UID。撞了就加后缀，绝不静默合并成一条。
        if uid in seen:
            seen[uid] += 1
            uid = ev.uid.replace("@", f"-{seen[uid]}@", 1)
        else:
            seen[uid] = 0

        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{fmt_ics_dt(ev.start)}",
            f"DTEND:{fmt_ics_dt(ev.end)}",
            f"SUMMARY:{ics_escape(ev.summary)}",
        ]
        if ev.description:
            lines.append(f"DESCRIPTION:{ics_escape(ev.description)}")
        if ev.categories:
            cats = ",".join(ics_escape(c) for c in ev.categories)
            lines.append(f"CATEGORIES:{cats}")
        lines += ["STATUS:CONFIRMED", "TRANSP:OPAQUE", "SEQUENCE:0", "END:VEVENT"]

    lines.append("END:VCALENDAR")
    return "\r\n".join(ics_fold(l) for l in lines) + "\r\n"


def build_calendar(
    tasks: list[Task],
    now: datetime,
    *,
    daily_minutes: int = 120,
    weekend_daily_minutes: int = 240,
    horizon_days: int = 21,
    start_hour: int = ICS_START_HOUR,
    end_time: dtime = ICS_WINDOW_END,
    ignore_courses: Iterable[str] = (),
    use_default_ignore: bool = True,
    calname: str = ICS_CALNAME,
    ttl_minutes: int = 60,
    courses_path: Path | None = None,
    use_courses: bool = True,
) -> str:
    """一站式：过滤 → 按天排期 → 渲染，返回 .ics 文本。"""
    kept, dropped = apply_ignore(
        tasks, ignore_courses, use_default_ignore=use_default_ignore
    )

    slots, term_start = load_courses(courses_path) if use_courses else ([], None)
    windows_fn: Callable[[date], list[tuple[dtime, dtime]]] | None = None
    capacity_fn: Callable[[date], int] | None = None
    daily_fn: Callable[[date], int] | None = None
    if slots and term_start:

        def _open_hour(d: date) -> int:
            """周末从早上就能排，工作日只排晚上。"""
            return ICS_WEEKEND_START_HOUR if d.isoweekday() >= 6 else start_hour

        def _wins(d: date) -> list[tuple[dtime, dtime]]:
            ws = free_windows(
                d,
                slots,
                term_start,
                day_start=dtime(hour=_open_hour(d)),
                day_end=end_time,
            )
            # 今天只保留「现在之后」的部分：把已过去的时间算进容量，
            # 会让 plan_days 觉得今天还装得下，实际却排不进去。
            if d == now.date():
                cur = now.time()
                ws = [(max(s, cur), e) for s, e in ws if e > cur]
                ws = [
                    (s, e)
                    for s, e in ws
                    if (e.hour * 60 + e.minute) - (s.hour * 60 + s.minute) >= 45
                ]
            return ws

        def _cap(d: date) -> int:
            return window_minutes(_wins(d))

        # 周末空档本来就长（09:00–22:30），多扛一些才用得上；
        # 工作日只有课后的 85–130 分钟，上限给多大都排不满。
        def _limit(d: date) -> int:
            return weekend_daily_minutes if d.isoweekday() >= 6 else daily_minutes

        windows_fn = _wins
        capacity_fn = _cap
        daily_fn = _limit
        log(f"  [课表] 已载入 {len(slots)} 个时段（第 1 周从 {term_start} 起）")

    # 只有启用了课表，周末才按「早上就能排」算起点；没有课表时
    # 周末和平时一样从 19:00 起，保持旧行为不变。
    open_hour_today = start_hour
    if slots and term_start and now.date().isoweekday() >= 6:
        open_hour_today = ICS_WEEKEND_START_HOUR
    window_open = datetime.combine(now.date(), dtime(hour=open_hour_today))
    plan = plan_days(
        kept,
        now,
        daily_minutes=daily_minutes,
        horizon_days=horizon_days,
        # 有课表时不能再用「窗口起点已过就整天作废」这条：周末窗口从早上
        # 开到晚上，下午跑同步时今天明明还有空。改由 capacity_fn 精确判断。
        blocked_from=None if windows_fn else window_open,
        capacity_fn=capacity_fn,
        daily_fn=daily_fn,
    )
    events = plan_to_events(
        plan,
        now=now,
        start_hour=start_hour,
        window_end=end_time,
        windows_fn=windows_fn,
    )
    events += exam_to_events(kept, now=now)
    events.sort(key=lambda e: e.start)
    if dropped:
        log(f"  [日历] 已排除 {len(dropped)} 条非学术记录")
    return render_ics(events, now=now, calname=calname, ttl_minutes=ttl_minutes)


def write_ics(
    tasks: list[Task],
    now: datetime,
    out_dir: Path,
    **kwargs: Any,
) -> tuple[Path, int]:
    """写 日历.ics，返回 (路径, 事件数)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    text = build_calendar(tasks, now, **kwargs)
    path = out_dir / "日历.ics"
    # 必须 bytes：write_text 在 Windows 上会把 \n 翻成 \r\n，叠成 \r\r\n
    path.write_bytes(text.encode("utf-8"))
    return path, text.count("BEGIN:VEVENT")


# ==========================================================================
# 日历订阅：本地配置 + 推送到订阅源
# ==========================================================================


def load_calendar_conf() -> dict[str, Any]:
    if CALENDAR_CONF.exists():
        try:
            return json.loads(CALENDAR_CONF.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log(f"  [配置] 读取失败：{exc}")
    return {}


def save_calendar_conf(conf: dict[str, Any]) -> None:
    CALENDAR_CONF.parent.mkdir(parents=True, exist_ok=True)
    CALENDAR_CONF.write_text(
        json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def push_ics(
    ics_text: str,
    *,
    url: str,
    meta: dict[str, Any],
    retries: int = 3,
) -> tuple[bool, str]:
    """
    把 ICS 推到订阅服务。

    重试 3 次（2s / 5s / 10s 退避）——沙箱冷启动要几秒，第一次超时很常见。
    参数或鉴权类错误（400/401/403/404）直接放弃，重试没有意义。
    """
    payload = json.dumps({"ics": ics_text, "meta": meta}, ensure_ascii=False)
    body_bytes = payload.encode("utf-8")
    backoff = [2, 5, 10]
    last = ""

    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                data=body_bytes,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "User-Agent": f"hw_sync/{VERSION}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read(400).decode("utf-8", "replace")
                if resp.status == 200:
                    return True, body
                last = f"HTTP {resp.status}: {body}"
        except urllib.error.HTTPError as exc:
            detail = exc.read(200).decode("utf-8", "replace")
            last = f"HTTP {exc.code}: {detail}"
            if exc.code in (400, 401, 403, 404):
                break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = f"{type(exc).__name__}: {exc}"
        if attempt < retries - 1:
            time.sleep(backoff[attempt])
    return False, last


def _courses_path_arg(args) -> Path | None:
    """--courses 给了具体路径就用它；留空或写 none 时返回 None。"""
    raw = (getattr(args, "courses", "") or "").strip()
    if not raw or raw.lower() == "none":
        return None
    return Path(raw)


def _use_courses_arg(args) -> bool:
    """--courses none 表示本次关闭课表避让。"""
    return (getattr(args, "courses", "") or "").strip().lower() != "none"


def cmd_ics(args) -> int:
    """从缓存生成 日历.ics；带 --push 时推送到订阅服务。"""
    tasks, _ = load_cache()
    now = datetime.now()
    start_hour = int(getattr(args, "start_hour", ICS_START_HOUR))
    end_time = parse_hhmm(getattr(args, "end", "")) or ICS_WINDOW_END
    window_minutes = (end_time.hour * 60 + end_time.minute) - start_hour * 60
    if window_minutes <= 0:
        log(f"  [错误] 结束时刻 {end_time.strftime('%H:%M')} 必须晚于开始时刻 {start_hour:02d}:00")
        return 1
    daily = int(float(getattr(args, "daily_hours", 2)) * 60)
    weekend_daily = int(float(getattr(args, "weekend_daily_hours", 4)) * 60)
    if daily > window_minutes:
        log(
            f"  [提示] --daily-hours 要求 {daily} 分钟，但 "
            f"{start_hour:02d}:00–{end_time.strftime('%H:%M')} 只有 {window_minutes} 分钟，已压到窗口上限"
        )
        daily = window_minutes

    kwargs: dict[str, Any] = dict(
        daily_minutes=daily,
        weekend_daily_minutes=weekend_daily,
        horizon_days=int(getattr(args, "horizon", 21)),
        start_hour=start_hour,
        end_time=end_time,
        courses_path=_courses_path_arg(args),
        use_courses=_use_courses_arg(args),
        ignore_courses=split_csv(getattr(args, "ignore", "")),
        use_default_ignore=not bool(getattr(args, "keep_nonacademic", False)),
    )

    out = getattr(args, "out", "")
    out_dir = Path(out) if out else (Path.cwd() / "学习通待办")
    path, events = write_ics(tasks, now, out_dir, **kwargs)
    log(f"  [日历] 已写入 {path}（{events} 个事件）")

    if not getattr(args, "push", False):
        return 0

    conf = load_calendar_conf()
    push_url = conf.get("push_url", "")
    if not push_url:
        log("  [推送] 还没配置订阅地址，先跑：hw_sync.py sub --set <分享链接>")
        return 3

    ics_text = path.read_bytes().decode("utf-8")
    ok, detail = push_ics(
        ics_text,
        url=push_url,
        meta={
            "generated_at": now.isoformat(timespec="seconds"),
            "events": events,
            "source": f"hw_sync {VERSION}",
        },
    )
    conf["last_push_at"] = now.isoformat(timespec="seconds")
    conf["last_push_ok"] = ok
    conf["last_events"] = events
    conf["last_detail"] = detail[:200]
    save_calendar_conf(conf)

    if ok:
        log(f"  [推送] 成功，{events} 个事件")
        return 0
    log(f"  [推送] 失败：{detail[:160]}")
    # iOS「文件」App 的分享面板里没有「日历」，必须走邮件附件或 Safari
    log(f"  [推送] 本地 {path.name} 已生成；要手工导入就发到自己邮箱，在 iPhone 邮件里点附件")
    return 3


def cmd_sub(args) -> int:
    """管理日历订阅配置：生成 token / 填链接 / 自检。"""
    conf = load_calendar_conf()

    if getattr(args, "init", False):
        token = conf.get("token") or secrets.token_urlsafe(24)
        conf["token"] = token
        save_calendar_conf(conf)
        log(f"  [配置] token：{token}")
        log("  [下一步] 把它写进 chaoxing-ics/config.json，然后部署该目录")
        return 0

    target = getattr(args, "set", "")
    if target:
        token = conf.get("token", "")
        if not token:
            log("  [错误] 还没有 token，先跑：hw_sync.py sub --init")
            return 1
        parts = urllib.parse.urlsplit(target.strip())
        if not parts.netloc:
            log("  [错误] 这不是一个完整链接，需要 http(s):// 开头")
            return 1
        root = f"{parts.scheme}://{parts.netloc}"
        # 分享链接常带 ?sharecode=…，订阅和推送都要带上，否则可能是 404
        suffix = f"?{parts.query}" if parts.query else ""
        conf["share_link"] = target.strip()
        conf["subscribe_url"] = f"{root}/t/{token}/calendar.ics{suffix}"
        conf["push_url"] = f"{root}/t/{token}/update{suffix}"
        save_calendar_conf(conf)
        log(f"  [配置] 订阅地址：{conf['subscribe_url']}")
        log("  [下一步] 在 iPhone 上订阅这个地址")
        return 0

    if getattr(args, "check", False):
        url = conf.get("subscribe_url", "")
        if not url:
            log("  [检查] 还没配置订阅地址")
            return 1
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": f"hw_sync/{VERSION}"}
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                text = raw.decode("utf-8", "replace")
                first = text.split("\r\n")[0] if text else "(空)"
                crlf = raw.count(b"\r\n")
                broken = raw.count(b"\r\r\n")
                log(f"  [检查] HTTP {resp.status} | {ctype} | {len(raw)} 字节")
                log(f"  [检查] 事件 {text.count('BEGIN:VEVENT')} 个 | 首行 {first}")
                log(f"  [检查] CRLF {crlf} 处 | 异常折行 {broken} 处")
                log(
                    f"  [检查] 最后推送：{conf.get('last_push_at', '从未')}"
                    f"（{str(conf.get('last_detail', ''))[:60]}）"
                )
                ok = resp.status == 200 and "BEGIN:VCALENDAR" in text
                return 0 if ok else 1
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log(f"  [检查] 失败：{exc}")
            return 1

    token = conf.get("token", "")
    log(f"  [配置] token：{token[:12] + '…' if token else '(未生成，跑 sub --init)'}")
    log(f"  [配置] 订阅地址：{conf.get('subscribe_url') or '(未配置)'}")
    log(f"  [配置] 最后推送：{conf.get('last_push_at', '从未')}")
    return 0


def write_outputs(
    tasks: list[Task],
    meta: dict[str, Any],
    now: datetime,
    out_dir: Path,
    *,
    hours_per_week: float,
    ignore_courses: Iterable[str],
    extra_context: str,
    want_prompt: bool = True,
    want_full_prompt: bool = False,
    want_tiimo: bool = True,
    want_ics: bool = True,
    daily_minutes: int = 120,
    use_default_ignore: bool = True,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y-%m-%d")
    paths: list[Path] = []

    checklist = out_dir / f"待办清单-{stamp}.md"
    checklist.write_text(
        render_checklist(
            tasks,
            now,
            meta,
            ignore_courses=ignore_courses,
            use_default_ignore=use_default_ignore,
        ),
        encoding="utf-8",
    )
    paths.append(checklist)

    if want_tiimo:
        # 主产物：下一次要做的那天，整段可直接粘进 Tiimo 的 Co-planner
        day, snippet = render_tiimo_today(
            tasks,
            now,
            daily_minutes=daily_minutes,
            ignore_courses=ignore_courses,
            use_default_ignore=use_default_ignore,
        )
        if snippet:
            today_file = out_dir / f"Tiimo-{day.strftime('%m-%d')}.txt"
            today_file.write_text(snippet + "\n", encoding="utf-8")
            paths.append(today_file)

        schedule = out_dir / "Tiimo-排期.txt"
        schedule.write_text(
            render_tiimo_schedule(
                tasks,
                now,
                daily_minutes=daily_minutes,
                ignore_courses=ignore_courses,
                use_default_ignore=use_default_ignore,
            ),
            encoding="utf-8",
        )
        paths.append(schedule)

    if want_ics:
        # 本地日历文件：订阅没配好时的兜底，发到邮箱后在 iPhone 邮件里点附件导入
        # （「文件」App 分享面板里没有「日历」选项，文件转发这条路走不通）
        # 窗口固定 21 天，和 ics 子命令的默认值保持一致
        ics_path, _ = write_ics(
            tasks,
            now,
            out_dir,
            daily_minutes=daily_minutes,
            ignore_courses=ignore_courses,
            use_default_ignore=use_default_ignore,
        )
        paths.append(ics_path)

    if want_prompt:
        # 纯文本 + .txt 后缀：双击就能用记事本全选复制，粘到任意输入框里都不变形
        prompt = out_dir / f"提示词-{stamp}.txt"
        prompt.write_text(
            render_prompt(
                tasks,
                now,
                hours_per_week=hours_per_week,
                ignore_courses=ignore_courses,
                extra_context=extra_context,
                compact=True,
                use_default_ignore=use_default_ignore,
            ),
            encoding="utf-8",
        )
        paths.append(prompt)

    if want_full_prompt:
        full = out_dir / f"提示词详细-{stamp}.md"
        full.write_text(
            render_prompt(
                tasks,
                now,
                hours_per_week=hours_per_week,
                ignore_courses=ignore_courses,
                extra_context=extra_context,
                compact=False,
                use_default_ignore=use_default_ignore,
            ),
            encoding="utf-8",
        )
        paths.append(full)

    data_file = out_dir / f"数据-{stamp}.json"
    data_file.write_text(
        json.dumps(
            {
                "synced_at": now_iso(),
                "meta": meta,
                "tasks": [t.to_json() for t in tasks],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    paths.append(data_file)
    return paths


# ==========================================================================
# 子命令
# ==========================================================================


def resolve_password(args) -> str:
    """密码只经环境变量或 stdin 传入，绝不回显、绝不落盘。"""
    pwd = os.environ.get("CHAOXING_PASSWORD", "").strip()
    if pwd:
        return pwd
    if getattr(args, "password_stdin", False):
        return sys.stdin.readline().rstrip("\r\n")
    # 非交互环境（Agent 调用）下 getpass 会挂死，明确要求走环境变量
    if not sys.stdin.isatty():
        raise AuthError(
            "非交互环境下无法读取密码。请用环境变量传入：\n"
            "  export CHAOXING_PASSWORD='你的密码' && python hw_sync.py login --phone 138xxxx"
        )
    return getpass.getpass("学习通密码（输入不显示）：")


def build_client(args) -> Client:
    return Client(delay=getattr(args, "delay", 0.6), debug=getattr(args, "debug", False))


def cmd_login(args) -> int:
    client = build_client(args)
    if getattr(args, "cookie", ""):
        client.login_by_cookie(args.cookie)
        log("  [会话] Cookie 已保存")
        ok, msg = client.verify()
        log(f"  [会话] {msg}")
        return 0 if ok else 1

    if not args.phone:
        raise AuthError("需要 --phone 手机号（或用 --cookie 直接粘 Cookie）")
    password = resolve_password(args)
    client.login(args.phone, password, getattr(args, "fid", "-1"))
    ok, msg = client.verify()
    log(f"  [会话] {msg}")
    return 0 if ok else 1


def cmd_status(args) -> int:
    client = build_client(args)
    if not client.load():
        log("没有本地登录态。先跑 login。")
        return 1
    ok, msg = client.verify()
    log(msg)
    if ok:
        log(f"  缓存文件：{CACHE_FILE}" + ("" if CACHE_FILE.exists() else "（尚未同步过）"))
    return 0 if ok else 1


def cmd_sync(args) -> int:
    client = build_client(args)
    client.ensure_login(
        phone=getattr(args, "phone", ""),
        password=(resolve_password(args) if getattr(args, "phone", "") else ""),
        fid=getattr(args, "fid", "-1"),
    )

    now = datetime.now()
    all_courses = client.courses()
    total_courses = len(all_courses)
    # 考试接口不带科目，靠 courseId 回查；用全量课程建表，避免 --course 过滤后查不到
    course_map = {c.courseid: c.name for c in all_courses if c.courseid}

    courses = all_courses
    if getattr(args, "course", ""):
        kw = args.course.strip()
        courses = [c for c in courses if kw in c.name]
        if not courses:
            raise CxError(f"没有课程名包含「{kw}」")
        log(f"  [课程] 命中 {len(courses)} 门：{', '.join(c.name for c in courses[:5])}")

    tasks: list[Task] = []
    detail_budget = [0]
    detail_limit = max(0, int(getattr(args, "detail_limit", 60)))

    log(f"  [作业] 开始扫描 {len(courses)} 门课程…")
    errors = 0
    for i, c in enumerate(courses, 1):
        try:
            got = fetch_works(
                client,
                c,
                now,
                detail_limit=detail_limit,
                detail_budget=detail_budget,
                debug=getattr(args, "debug", False),
            )
            tasks.extend(got)
        except CxError as exc:
            errors += 1
            if getattr(args, "debug", False):
                log(f"    [警告] {c.name}：{exc}")
        if i % 10 == 0:
            log(f"    …{i}/{len(courses)}")

    work_count = len(tasks)
    log(f"  [作业] 拿到 {work_count} 条记录（补了 {detail_budget[0]} 个详情页）")

    if not getattr(args, "no_exams", False):
        try:
            exams = fetch_exams(client, course_map, all_courses[0])
            tasks.extend(exams)
            log(f"  [考试] 拿到 {len(exams)} 场")
        except (CxError, IndexError) as exc:
            log(f"  [考试] 跳过：{exc}")

    # 按天数窗口过滤（只影响待办，过期项保留用于提示词）
    if getattr(args, "days", 0):
        horizon = now + timedelta(days=int(args.days))
        before = len(tasks)
        tasks = [
            t
            for t in tasks
            if t.deadline is None or t.deadline <= horizon or t.deadline < now
        ]
        log(f"  [过滤] 只保留 {args.days} 天内截止：{before} → {len(tasks)}")

    meta = {
        "courses_total": total_courses,
        "courses_scanned": len(courses),
        "tasks_total": len(tasks),
        "works": sum(1 for t in tasks if t.kind == "work"),
        "exams": sum(1 for t in tasks if t.kind == "exam"),
        "errors": errors,
        "detail_pages_fetched": detail_budget[0],
    }
    # 局部扫描不能覆盖全局缓存：否则之后 tiimo / prompt 读到的就是残缺数据
    narrowed = bool(getattr(args, "course", "")) or bool(int(getattr(args, "days", 0) or 0))
    if narrowed:
        log("  [缓存] 局部扫描（--course / --days），保留原有全局缓存不动")
    else:
        save_cache(tasks, meta)
        log(f"  [缓存] 已写入 {CACHE_FILE}")

    out_dir = Path(getattr(args, "out", "") or (Path.cwd() / "学习通待办"))
    ignore = split_csv(getattr(args, "ignore", ""))
    keep_nonacademic = bool(getattr(args, "keep_nonacademic", False))

    # 统计口径要和输出文件一致：先过滤非学术课程再数
    kept, dropped = apply_ignore(
        tasks, ignore, use_default_ignore=not keep_nonacademic
    )
    todo = [t for t in kept if t.is_todo]
    live = [t for t in todo if not (t.deadline and t.deadline < now)]
    expired_n = len(todo) - len(live)
    tail = f"，已过期未交 {expired_n} 项" if expired_n else ""
    log(f"  [结果] 未过期待办 {len(live)} 项{tail}")
    if dropped:
        log(f"  [过滤] 已排除 {len(dropped)} 条非学术记录")

    paths = write_outputs(
        tasks,
        meta,
        now,
        out_dir,
        hours_per_week=float(getattr(args, "hours", 15)),
        ignore_courses=ignore,
        extra_context=getattr(args, "context", ""),
        want_full_prompt=bool(getattr(args, "full", False)),
        want_tiimo=not bool(getattr(args, "no_tiimo", False)),
        daily_minutes=int(float(getattr(args, "daily_hours", 2)) * 60),
        use_default_ignore=not bool(getattr(args, "keep_nonacademic", False)),
    )
    for p in paths:
        log(f"  [输出] {p}")
    return 0


def cmd_list(args) -> int:
    tasks, meta = load_cache()
    now = datetime.now()
    print(render_checklist(tasks, now, meta))
    return 0


def cmd_prompt(args) -> int:
    tasks, meta = load_cache()
    now = datetime.now()
    full = bool(getattr(args, "full", False))
    text = render_prompt(
        tasks,
        now,
        hours_per_week=float(getattr(args, "hours", 15)),
        ignore_courses=split_csv(getattr(args, "ignore", "")),
        extra_context=getattr(args, "context", ""),
        compact=not full,
        use_default_ignore=not bool(getattr(args, "keep_nonacademic", False)),
    )
    out = getattr(args, "out", "")
    if out:
        out_dir = Path(out)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y-%m-%d")
        path = out_dir / (
            f"提示词详细-{stamp}.md" if full else f"提示词-{stamp}.txt"
        )
        path.write_text(text, encoding="utf-8")
        log(f"已写入 {path}")
    else:
        print(text)
    return 0


def cmd_tiimo(args) -> int:
    """从缓存单独生成 Tiimo 排期，不重新联网。"""
    tasks, _ = load_cache()
    now = datetime.now()
    daily = int(float(getattr(args, "daily_hours", 2)) * 60)
    kwargs = dict(
        daily_minutes=daily,
        ignore_courses=split_csv(getattr(args, "ignore", "")),
        use_default_ignore=not bool(getattr(args, "keep_nonacademic", False)),
    )

    out = getattr(args, "out", "")
    day, snippet = render_tiimo_today(tasks, now, **kwargs)
    if not snippet:
        log("没有需要排期的作业（可能都没截止时间，或都已过期）")
        return 0

    if not out:
        print(f"# {day.strftime('%m-%d')} 周{'一二三四五六日'[day.weekday()]}")
        print(snippet)
        return 0

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    today_file = out_dir / f"Tiimo-{day.strftime('%m-%d')}.txt"
    today_file.write_text(snippet + "\n", encoding="utf-8")
    schedule = out_dir / "Tiimo-排期.txt"
    schedule.write_text(render_tiimo_schedule(tasks, now, **kwargs), encoding="utf-8")
    log(f"已写入 {today_file}")
    log(f"已写入 {schedule}")
    return 0


def split_csv(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[,，;；]", text or "") if s.strip()]


# ==========================================================================
# CLI
# ==========================================================================


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hw_sync",
        description="学习通作业/考试同步，并生成给时间规划 AI 的提示词",
    )
    p.add_argument("--debug", action="store_true", help="落盘原始响应，排查解析问题")
    p.add_argument("--delay", type=float, default=0.6, help="请求间隔秒数，默认 0.6")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--cookie", default="", help="直接粘贴浏览器 Cookie（含 _uid）")
        sp.add_argument("--phone", default="", help="学习通登录手机号")

    sp = sub.add_parser("login", help="登录并缓存会话")
    common(sp)
    sp.add_argument("--fid", default="-1", help="学校机构号，手机号账号用 -1")
    sp.add_argument(
        "--password-stdin", action="store_true", help="从 stdin 读密码（Agent 环境用）"
    )
    sp.set_defaults(func=cmd_login)

    sp = sub.add_parser("status", help="检查登录态")
    common(sp)
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("sync", help="全量扫描并输出清单与提示词")
    common(sp)
    sp.add_argument("--fid", default="-1")
    sp.add_argument("--password-stdin", action="store_true")
    sp.add_argument("--course", default="", help="只扫课程名包含该关键词的课")
    sp.add_argument("--days", type=int, default=0, help="只看 N 天内截止（0=全部）")
    sp.add_argument("--no-exams", action="store_true", help="跳过考试")
    sp.add_argument("--detail-limit", type=int, default=60, help="最多补多少个详情页")
    sp.add_argument("--hours", type=float, default=15, help="每周可投入小时数")
    sp.add_argument("--ignore", default="", help="额外忽略的课程名，逗号分隔")
    sp.add_argument(
        "--keep-nonacademic",
        action="store_true",
        help="不过滤学生成长/素质测评等非学术课程（默认过滤）",
    )
    sp.add_argument(
        "--full",
        action="store_true",
        help="额外生成 Markdown 表格详细版提示词",
    )
    sp.add_argument("--context", default="", help="补充说明，写进提示词")
    sp.add_argument(
        "--daily-hours",
        type=float,
        default=2,
        help="Tiimo 排期每天最多投入几小时（默认 2）",
    )
    sp.add_argument(
        "--no-tiimo",
        action="store_true",
        help="不生成 Tiimo 排期文件",
    )
    sp.add_argument("--out", default="", help="输出目录，默认 ./学习通待办")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("list", help="从缓存展示待办清单")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("prompt", help="从缓存重新生成提示词")
    sp.add_argument("--hours", type=float, default=15)
    sp.add_argument("--ignore", default="")
    sp.add_argument(
        "--keep-nonacademic",
        action="store_true",
        help="不过滤学生成长/素质测评等非学术课程（默认过滤）",
    )
    sp.add_argument(
        "--full", action="store_true", help="生成 Markdown 表格详细版而非纯文本"
    )
    sp.add_argument("--context", default="")
    sp.add_argument("--out", default="", help="写入目录；不传则打印到 stdout")
    sp.set_defaults(func=cmd_prompt)

    sp = sub.add_parser("tiimo", help="从缓存生成 Tiimo 排期（按天切分）")
    sp.add_argument("--daily-hours", type=float, default=2, help="每天最多几小时")
    sp.add_argument("--ignore", default="")
    sp.add_argument(
        "--keep-nonacademic",
        action="store_true",
        help="不过滤学生成长/素质测评等非学术课程（默认过滤）",
    )
    sp.add_argument("--out", default="", help="写入目录；不传则打印到 stdout")
    sp.set_defaults(func=cmd_tiimo)

    sp = sub.add_parser("ics", help="从缓存生成 日历.ics（可选推送到订阅源）")
    sp.add_argument("--daily-hours", type=float, default=2, help="工作日每天最多几小时，超过窗口会被压到窗口上限")
    sp.add_argument(
        "--weekend-daily-hours",
        type=float,
        default=4,
        help="周末每天最多几小时，默认 4（周末空档从 09:00 起）",
    )
    sp.add_argument("--horizon", type=int, default=21, help="只排几天内截止的，默认 21")
    sp.add_argument(
        "--start-hour", type=int, default=ICS_START_HOUR, help="每天几点开始排，默认 19"
    )
    sp.add_argument(
        "--end", default="", help="每天几点截止排期，默认 22:30，格式 HH:MM"
    )
    sp.add_argument(
        "--courses",
        default="",
        help="课程表 json 路径；留空用缓存里的 courses.json，传 none 关闭避让",
    )
    sp.add_argument("--ignore", default="")
    sp.add_argument(
        "--keep-nonacademic",
        action="store_true",
        help="不过滤学生成长/素质测评等非学术课程（默认过滤）",
    )
    sp.add_argument("--push", action="store_true", help="生成后推送到订阅源")
    sp.add_argument("--out", default="", help="输出目录，默认 ./学习通待办")
    sp.set_defaults(func=cmd_ics)

    sp = sub.add_parser("sub", help="管理日历订阅配置（token / 链接 / 自检）")
    sp.add_argument("--init", action="store_true", help="生成订阅 token")
    sp.add_argument("--set", default="", help="填入部署后拿到的分享链接")
    sp.add_argument("--check", action="store_true", help="自检订阅地址是否可用")
    sp.set_defaults(func=cmd_sub)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except AuthError as exc:
        sys.stderr.write(f"\n[登录态问题] {exc}\n")
        return 2
    except CxError as exc:
        sys.stderr.write(f"\n[执行失败] {exc}\n")
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("\n已中断\n")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
