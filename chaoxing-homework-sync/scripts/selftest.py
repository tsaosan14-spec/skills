# -*- coding: utf-8 -*-
"""
离线自检：不联网、不需要账号、不读缓存。

所有 HTML 样本都来自 2026-11-12 的真实响应（已脱敏），
解析器一旦改坏，这里会立刻报错，而不是等到跑真账号才发现漏数据。

跑法：
    python selftest.py
全 PASS 才算正常。
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cx_client  # noqa: E402
import hw_sync  # noqa: E402
from hw_sync import (  # noqa: E402
    IcsEvent,
    Task,
    _next_slot,
    _short_course,
    bucket_of,
    build_calendar,
    estimate_minutes,
    event_uid,
    exam_to_events,
    fmt_dt,
    fmt_ics_dt,
    fmt_left,
    guess_year_from_title,
    ics_escape,
    ics_fold,
    infer_year,
    parse_attrs,
    parse_exam_list,
    parse_note_minutes,
    parse_remain,
    parse_work_detail,
    parse_work_list,
    plan_days,
    plan_to_events,
    render_checklist,
    render_ics,
    render_prompt,
    render_tiimo_schedule,
    render_tiimo_today,
    strip_tags,
)

FAILS: list[str] = []
PASSES = 0


def check(cond: bool, msg: str) -> None:
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {msg}")
    else:
        FAILS.append(msg)
        print(f"  FAIL  {msg}")


def eq(got, want, msg: str) -> None:
    check(got == want, f"{msg}（得到 {got!r}，期望 {want!r}）" if got != want else msg)


# ==========================================================================
# 真实样本（2026-11-12 抓取，已脱敏）
# ==========================================================================

WORK_LIST_SAMPLE = """
<div class="workList">
  <ul>
    <li onclick="goTask(this);" data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?taskrefId=58309776&amp;msgId=0&amp;courseId=266633292&amp;userId=411722102&amp;clazzId=153462717&amp;type=work&amp;enc_task=72b48f39e9352dec1917920360e99e5f" data1="58309776">
        <img src=//mooc1-api.chaoxing.com/mooc-ans/images/work/phone/task-work.png tabindex="-1" aria-hidden="true">
        <div  tabindex="0" role="text">
            <p>第10次课_栈与队列抽象数据类型_随堂测验</p>
            <span>已完成</span>
            <span class="fr">剩余146小时58分钟</span>
        </div>
    </li>
    <li onclick="goTask(this);" data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?taskrefId=57963117&amp;msgId=0&amp;courseId=245058391&amp;userId=411722102&amp;clazzId=153529874&amp;type=work&amp;enc_task=79e5f640e2739d22964dfe9eaf069ec5" data1="57963117">
        <div  tabindex="0" role="text">
            <p>实验三</p>
            <span>未交</span>
            <span class="fr">剩余21小时28分钟</span>
        </div>
    </li>
    <li onclick="goTask(this);" data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?taskrefId=55489584&amp;msgId=0&amp;courseId=258171516&amp;userId=411722102&amp;clazzId=141298362&amp;type=work&amp;enc_task=aaa" data1="55489584">
        <div  tabindex="0" role="text">
            <p>Unit 5 口语Part 2</p>
            <span>未交</span>
        </div>
    </li>
  </ul>
</div>
"""

WORK_DETAIL_SAMPLE = """
<body>
    <input type="hidden" id="vx" value="0" />
    <input type="hidden" id="courseId" value="245058391" />
    <div class="zwork">
        <div class="tmTimeNew">
            <h3 role="none">实验四</h3>
            <span role="option">
                <span aria-label="开始时间11月10日15时09分00秒"></span>
                <h4 aria-hidden="true">开始时间：11-10 15:09</h4>
            </span>
            <span role="option">
                <span aria-label="截止时间11月17日15时10分00秒"></span>
                <h4 aria-hidden="true">截止时间：11-17 15:10</h4>
            </span>
        </div>
        <div class="zwork_info">
            <p>共包含1道题目，其中简答题1道。</p>
        </div>
    </div>
</body>
"""

EXAM_LIST_SAMPLE = """
<table class="dataTable">
  <tbody>
    <tr>
        <th width="8%">编号</th>
        <th width="20%">考试名称</th>
        <th width="16%">考试时间</th>
        <th width="10%">考试时长（分钟）</th>
        <th width="8%">考试状态</th>
        <th width="8%">作答状态</th>
        <th width="8%">分数</th>
        <th width="10%">考试方式</th>
        <th width="12%">操作</th>
    </tr>
    <tr tabindex="-1" aria-hidden="true" class="dataTr">
        <td>1</td>
        <td tabindex="0" role="option" aria-label="考试名称: 新建试卷20261021154758" >新建试卷20261021154758</td>
        <td tabindex="0" role="option" aria-label="考试时间: 2026年10月21日15时50分 ;至; 2026年11月27日15时50分 " >
             2026-10-21 15:50 至 2026-11-27 15:50
        </td>
        <td aria-label="考试时长: 100 （分钟）">100</td>
        <td aria-label="考试状态: 进行中">进行中</td>
        <td aria-label="作答状态: 未交">未交</td>
        <td>---</td>
        <td aria-label="考试方式: 未设置终端">未设置终端</td>
        <td><a class="col_blue" href="javascript:void(0);" onclick="go('/exam-ans/mycourse/transfer?moocId=266420886&amp;clazzid=152843220&amp;ut=s&amp;refer=%2Fexam-ans%2Fexam%2Ftest%2Fexamcode%2Fexamnotes%3FcourseId%3D266420886%26classId%3D152843220%26examId%3D10988534', '0')">开始考试</a></td>
    </tr>
    <tr tabindex="-1" aria-hidden="true" class="dataTr">
        <td>2</td>
        <td>军事理论结课考试</td>
        <td> 2025-09-29 16:30 至 2025-09-29 17:10 </td>
        <td>30</td>
        <td>已结束</td>
        <td>未交</td>
        <td>---</td>
        <td>学习通</td>
        <td><a href="javascript:void(0);" onclick="go('/exam-ans/transfer?moocId=999888777&amp;refer=%3FcourseId%3D999888777')">查看</a></td>
    </tr>
  </tbody>
</table>
"""


def main() -> int:
    print("=" * 62)
    print("学习通作业同步 · 离线自检")
    print("=" * 62)

    # ---------------------------------------------------------------- AES
    print("\n[1] AES 登录加密（与 openssl 独立复算比对）")
    # 向量由 `openssl enc -aes-128-cbc -K <key> -iv <key> -nosalt -base64` 独立生成
    eq(
        cx_client.aes_encrypt("13800000000"),
        "ZBjZ8C7FsVyCJ12TKWWRSQ==",
        "手机号加密与 openssl 逐字节一致",
    )
    eq(
        cx_client.aes_encrypt("Test#Pass123"),
        "ds36UrP8rUzrwJkFS9fxAQ==",
        "含特殊字符的密码加密一致",
    )
    check(len(cx_client.aes_encrypt("abc")) % 4 == 0, "输出是合法 Base64 长度")

    # ------------------------------------------------------------ 剩余时长
    print("\n[2] 剩余时长解析")
    eq(parse_remain("剩余146小时58分钟"), timedelta(hours=146, minutes=58), "146小时58分钟")
    eq(parse_remain("剩余21小时28分钟"), timedelta(hours=21, minutes=28), "21小时28分钟")
    eq(parse_remain("剩余1086小时40分钟"), timedelta(hours=1086, minutes=40), "四位数小时")
    eq(parse_remain("剩余45分钟"), timedelta(minutes=45), "只有分钟")
    eq(parse_remain("剩余2天3小时"), timedelta(days=2, hours=3), "带天数")
    check(parse_remain("") is None, "空字符串返回 None")
    check(parse_remain("已提交") is None, "不含剩余时长的文本返回 None")
    check(parse_remain("剩余") is None, "只有「剩余」二字返回 None（不误判为 0）")

    # -------------------------------------------------------------- 年份推断
    print("\n[3] 年份推断（详情页没有年份，靠参照时刻补）")
    now = datetime(2026, 11, 12, 17, 15)
    # 参照 = now + 21h28m ≈ 11-13 14:43
    anchor = now + timedelta(hours=21, minutes=28)
    eq(infer_year(11, 13, 14, 43, anchor), datetime(2026, 11, 13, 14, 43), "同年未来日期")
    eq(infer_year(11, 17, 15, 10, anchor), datetime(2026, 11, 17, 15, 10), "同月稍后日期")
    # 过期作业：参照用 now，应落到今年而不是去年
    eq(infer_year(9, 20, 0, 0, now), datetime(2026, 9, 20, 0, 0), "已过期→今年")
    # 跨年：1 月初看 12 月底的作业，应落到去年
    eq(
        infer_year(12, 30, 23, 59, datetime(2027, 1, 5, 10, 0)),
        datetime(2026, 12, 30, 23, 59),
        "跨年→去年 12 月",
    )
    # 闰日不应崩
    check(infer_year(2, 29, 12, 0, datetime(2028, 3, 1, 0, 0)) is not None, "闰日 2-29 能解析")

    # 作业名里的年份线索：比"最近日期"更硬
    eq(guess_year_from_title("2026.4.16 宿舍自主管理项目之寓见成长----工学院"), 2026, "点号日期抠年份")
    eq(guess_year_from_title("2026.04.28 劳动实践活动之五一专项：整理大作战"), 2026, "两位月日抠年份")
    eq(guess_year_from_title("2025.12.10 阅读写作力之必读书目阅读"), 2025, "跨年年份")
    eq(guess_year_from_title("实验三"), None, "无日期不瞎猜")

    # 真实 bug 回归：作业名带 2026.4.16、详情给 04-24，曾被推成 2027
    eq(
        infer_year(4, 24, 23, 59, now, hint_year=2026),
        datetime(2026, 4, 24, 23, 59),
        "有年份线索时不看距离，直接用作业名年份",
    )
    # prefer_past：没剩余时长时，久远的未来候选要回退到过去
    eq(
        infer_year(4, 24, 23, 59, now, prefer_past=True),
        datetime(2026, 4, 24, 23, 59),
        "prefer_past：163 天后的候选回退到今年 4 月",
    )
    eq(
        infer_year(1, 5, 0, 0, now, prefer_past=True),
        datetime(2027, 1, 5),
        "prefer_past：仅 53 天后的候选保留（不误杀真·近期截止）",
    )
    eq(
        infer_year(4, 24, 23, 59, now),
        datetime(2027, 4, 24, 23, 59),
        "不传 prefer_past 时维持原来的最近日期规则",
    )

    # -------------------------------------------------------------- 属性解析
    print("\n[4] HTML 属性解析（objectId 抢 id 的经典陷阱）")
    attrs = parse_attrs(
        '<ul class="dataBody_td" dataName="第10章.pptx" type="pptx" '
        'id="1316176933" isdown="1" objectId="f4acc8967b489417b5f8e2a063a7a46f">'
    )
    eq(attrs.get("id"), "1316176933", "id 拿到数字 ID 而非 32 位 hash")
    eq(attrs.get("objectid"), "f4acc8967b489417b5f8e2a063a7a46f", "objectid 独立可取")
    eq(attrs.get("dataname"), "第10章.pptx", "属性名大小写归一")
    eq(parse_attrs('<a data="x?a=1&amp;b=2">').get("data"), "x?a=1&b=2", "属性值 HTML 实体已反转义")

    # -------------------------------------------------------------- 作业列表
    print("\n[5] 作业列表解析")
    works = parse_work_list(WORK_LIST_SAMPLE)
    eq(len(works), 3, "3 条作业全部解析到（不跨条目吞并）")
    eq(works[0]["title"], "第10次课_栈与队列抽象数据类型_随堂测验", "标题取 <p> 文本")
    eq(works[0]["status"], "已完成", "状态取无 class 的 span")
    eq(works[0]["remain"], "剩余146小时58分钟", "剩余时间取 span.fr")
    eq(works[0]["task_id"], "58309776", "taskrefId 取自 data1")
    check("enc_task=" in works[0]["link"], "详情链接完整保留")
    eq(parse_remain(works[1]["remain"]), timedelta(hours=21, minutes=28), "第二条剩余时长可解析")
    eq(works[2]["status"], "未交", "第三条未交")
    eq(works[2]["remain"], "", "无剩余时长的作业 remain 为空（不是 0）")

    # -------------------------------------------------------------- 作业详情
    print("\n[6] 作业详情解析")
    detail = parse_work_detail(WORK_DETAIL_SAMPLE, anchor)
    eq(detail["deadline"], datetime(2026, 11, 17, 15, 10), "截止时间绝对化")
    eq(detail["start"], datetime(2026, 11, 10, 15, 9), "开始时间绝对化")
    eq(detail["qty"], "1题", "题量提取")
    # aria-label 里的中文时间不应干扰 h4 的标准格式
    check(
        parse_work_detail('<h4>截止时间：12-31 23:59</h4><span aria-label="截止时间12月31日23时59分00秒">', now)[
            "deadline"
        ]
        == datetime(2026, 12, 31, 23, 59),
        "中文 aria-label 不会误匹配",
    )

    # ---------------------------------------------------------------- 考试
    print("\n[7] 考试列表解析（含 courseId → 科目映射）")
    course_map = {"266420886": "毛泽东思想和中国特色社会主义理论体系概论"}
    exams = parse_exam_list(EXAM_LIST_SAMPLE, course_map)
    eq(len(exams), 2, "表头被跳过，只留 2 条数据行")
    eq(exams[0].title, "新建试卷20261021154758", "考试名称")
    eq(exams[0].course, "毛泽东思想和中国特色社会主义理论体系概论", "courseId 映射到科目")
    eq(exams[0].deadline, datetime(2026, 11, 27, 15, 50), "截止时间（窗口末端）")
    eq(exams[0].start, datetime(2026, 10, 21, 15, 50), "开放时间（窗口起点）")
    eq(exams[0].status, "进行中", "考试状态")
    eq(exams[0].note, "100分钟", "时长提取")
    eq(exams[1].course, "未知科目", "映射不到的 courseId 标未知科目而不是丢条目")
    eq(exams[1].status, "已结束", "已结束的考试也保留（用于过期栏）")

    # ---------------------------------------------------------------- 分档
    print("\n[8] 紧迫度分档")


    def mk(deadline, status="未交", kind="work"):
        return Task(
            kind=kind, course="测试课", title="测试项", status=status, deadline=deadline
        )


    eq(bucket_of(mk(now + timedelta(hours=3)), now), "urgent", "3 小时后截止 → 24h 内")
    eq(bucket_of(mk(now + timedelta(hours=23, minutes=59)), now), "urgent", "23h59m → 24h 内")
    eq(bucket_of(mk(now + timedelta(hours=25)), now), "week", "25 小时后 → 本周")
    eq(bucket_of(mk(now + timedelta(days=6)), now), "week", "6 天后 → 本周")
    eq(bucket_of(mk(now + timedelta(days=8)), now), "later", "8 天后 → 更长")
    eq(bucket_of(mk(now - timedelta(minutes=1)), now), "expired", "刚过截止 → 已过期")
    eq(bucket_of(mk(None), now), "unknown", "无截止时间 → 未知")

    # -------------------------------------------------------------- 待办判定
    print("\n[9] 待办 / 已办判定")
    check(mk(now + timedelta(days=1), "未交").is_todo, "未交算待办")
    check(mk(now + timedelta(days=1), "待重做").is_todo, "待重做算待办")
    check(mk(now + timedelta(days=1), "待互评").is_todo, "待互评算待办")
    check(not mk(now + timedelta(days=1), "已完成").is_todo, "已完成不算待办")
    check(not mk(now + timedelta(days=1), "待批阅").is_todo, "待批阅不算待办（已提交）")
    check(mk(now + timedelta(days=1), "已互评").is_done, "已互评归入已办")
    check(mk(now + timedelta(days=1), "进行中", kind="exam").is_todo, "进行中的考试算待办")
    check(not mk(now + timedelta(days=1), "已结束", kind="exam").is_todo, "已结束的考试不算待办")

    # -------------------------------------------------------------- 格式化
    print("\n[10] 时间格式化")
    eq(fmt_dt(datetime(2026, 11, 13, 14, 43), now), "11-13 14:43", "同年省略年份")
    eq(fmt_dt(datetime(2027, 1, 5, 9, 0), now), "2027-01-05 09:00", "跨年带年份")
    eq(fmt_dt(None, now), "—", "无时间显示占位符")
    t_one = mk(now + timedelta(days=2, hours=3))
    eq(fmt_left(t_one, now), "2 天 3 小时", "剩余两天多")
    t_two = mk(now + timedelta(hours=21, minutes=28))
    eq(fmt_left(t_two, now), "21 小时 28 分", "剩余小时级")
    eq(fmt_left(mk(now - timedelta(hours=1)), now), "已过期", "过期显示已过期")
    eq(strip_tags("<b>实验</b>&nbsp;四"), "实验 四", "标签剥离 + 实体反转义")

    # -------------------------------------------------------------- 渲染
    print("\n[11] 清单与提示词渲染")
    sample_tasks = [
        mk(now + timedelta(hours=21), "未交"),
        Task(
            kind="exam",
            course="毛泽东思想和中国特色社会主义理论体系概论",
            title="期末机考",
            status="进行中",
            deadline=now + timedelta(days=15),
        ),
        mk(now - timedelta(days=3), "未交"),
        mk(None, "未交"),
    ]
    sample_tasks[0].course = "计算机组成原理"
    sample_tasks[0].title = "实验三"
    sample_tasks[0].note = "1 题"
    sample_tasks[2].course = "高等数学（2）"
    sample_tasks[2].title = "作业九"
    sample_tasks[3].course = "程序设计实训"
    sample_tasks[3].title = "作业三"

    # 再加一项较晚截止的同科目作业，用来验证「本地已排序」这件事
    later_work = mk(now + timedelta(days=4), "未交")
    later_work.course = "计算机组成原理"
    later_work.title = "实验四"
    sample_tasks.append(later_work)

    checklist = render_checklist(sample_tasks, now, {"courses_scanned": 50, "tasks_total": 4})
    check("24 小时内" in checklist, "清单含「24 小时内」分档")
    check("计算机组成原理" in checklist, "清单含科目名")
    check("已过期" in checklist, "清单含已过期分档")

    prompt = render_prompt(sample_tasks, now, hours_per_week=12)
    check("帮我排一份学习时间表" in prompt, "提示词有明确单一任务")
    check("计算机组成原理" in prompt, "提示词含待办科目")
    check("12 小时" in prompt, "提示词带上每周可投入时间")
    check("【最优先，尽早排】" in prompt, "24 小时内的任务打了最优先标记")
    check("【输出格式】" in prompt, "给了可照抄的输出样例")
    check("【必须遵守】" in prompt, "规则单独成块")
    check("不要问我问题" in prompt, "明令禁止反问")
    check("已经过期" in prompt, "过期项归入「不用管」")
    check("没有截止时间" in prompt, "未知项归入「不用管」")
    check("【不用管】" in prompt, "有「不用管」区块")

    # 面向弱能力 AI：不能留需要它自己权衡的开放指令
    check("请判断" not in prompt, "不含「请判断」这类开放指令")
    check("帮我判断" not in prompt, "不含要求 AI 代为决策的表述")
    check("信息不够" not in prompt, "不再引导 AI 反问用户")
    # 截止时间已本地排序，AI 不需要自行判断优先级
    idx_urgent = prompt.find("计算机组成原理-实验三")
    idx_later = prompt.find("计算机组成原理-实验四")
    check(
        0 < idx_urgent < idx_later,
        "作业按截止时间本地排好序（实验三在实验四之前）",
    )

    # 紧凑版必须是纯文本：粘贴到不支持 Markdown 的文本框里不能散架
    check("|" not in prompt, "紧凑版不含表格竖线")
    check(
        not any(line.startswith("#") for line in prompt.splitlines()),
        "紧凑版不含 Markdown 标题",
    )
    check(len(prompt) < 1200, f"紧凑版足够短（{len(prompt)} 字符）")

    prompt_ignored = render_prompt(sample_tasks, now, ignore_courses=["程序设计实训"])
    check("程序设计实训" not in prompt_ignored, "--ignore 能过滤指定课程")

    # 非学术课程默认过滤（学生成长 / 素质测评 / 学生活动）
    growth = mk(now + timedelta(days=2), "未交")
    growth.course = "学生成长学分录入"
    growth.title = "2025.11.20 宿舍自主管理项目"
    mixed = sample_tasks + [growth]
    check("学生成长" not in render_prompt(mixed, now), "学生成长类默认不进提示词")
    # 清单里会留一行「已过滤 N 条」的说明，所以查具体任务而不是课程名
    check(
        growth.title not in render_checklist(mixed, now, {}),
        "学生成长类任务不进清单",
    )
    check(
        "学生成长" in render_prompt(mixed, now, use_default_ignore=False),
        "关闭默认过滤后能恢复学生成长类",
    )

    # 详细版仍然可用，且明显比紧凑版长
    full = render_prompt(sample_tasks, now, compact=False)
    check("|" in full, "详细版保留 Markdown 表格")
    check(len(full) > len(prompt), "详细版比紧凑版长")

    # ------------------------------------------------------------ Tiimo 排期
    print("\n[Tiimo 适配]")

    eq(_short_course("数据结构"), "数据结构", "短课程名原样保留")
    eq(_short_course("高级英语听说（2）"), "高级英语听说", "截断时不留下没闭合的括号")
    check(
        "（" not in _short_course("高级英语听说（2）"),
        "截断结果里没有孤立左括号",
    )

    tw = mk(now + timedelta(days=1))
    eq(estimate_minutes(tw), 60, "无题量时默认 60 分钟")
    tw.note = "2 题"
    eq(estimate_minutes(tw), 60, "题量太少不缩短，仍按 60 分钟")
    tw.note = "20 题"
    eq(estimate_minutes(tw), 100, "题量足够时按时长放大")
    tw.note = "30 题"
    eq(estimate_minutes(tw), 120, "题量很大时封顶 120 分钟")

    exam_t = Task(
        kind="exam",
        course="毛概",
        title="机考",
        status="进行中",
        deadline=now + timedelta(days=3),
    )
    work_t = mk(now + timedelta(days=2))
    work_t.course = "数据结构"
    work_t.title = "作业一"
    plan = plan_days([exam_t, work_t], now, daily_minutes=120)
    planned = [t.title for items in plan.values() for t, _ in items]
    check("机考" not in planned, "考试不排进 Tiimo 时间表")
    check("作业一" in planned, "作业正常进入排期")

    far = mk(now + timedelta(days=40))
    far.course = "测试课"
    far.title = "远期作业"
    check(
        not plan_days([far], now, daily_minutes=120, horizon_days=14),
        "14 天外的作业不排期",
    )

    # 每天容量不被突破（同一天塞满时才会兜底超载，这里天数足够）
    batch = []
    for i in range(6):
        w = mk(now + timedelta(days=10))
        w.course = "测试课"
        w.title = f"作业{i}"
        batch.append(w)
    plan = plan_days(batch, now, daily_minutes=120)
    loads = [sum(m for _, m in items) for items in plan.values()]
    check(all(v <= 120 for v in loads), "每天总时长不超过上限")
    check(len(plan) == 3, "6 项作业按每天 2 项摊到 3 天")

    day, snippet = render_tiimo_today([work_t], now)
    check(bool(snippet), "有可排任务时产出今日片段")
    check(not snippet.startswith("#"), "今日片段没有标题行，可整段粘贴")
    check(not snippet.startswith("【"), "今日片段没有分节标记")
    check("分钟" in snippet, "今日片段带时长")
    check("截止" in snippet, "今日片段带截止提示")
    check(day == now.date(), "17 点生成时排到今天")

    growth2 = mk(now + timedelta(days=2))
    growth2.course = "学生成长学分录入"
    growth2.title = "志愿活动"
    _, g_snip = render_tiimo_today([growth2], now)
    eq(g_snip, "", "学生成长类不进 Tiimo 排期")

    sched = render_tiimo_schedule(
        [work_t, far], now, daily_minutes=120, horizon_days=14
    )
    check("作业一" in sched, "排期全景含两周内的任务")
    check("远期作业" in sched, "排期全景仍提示远期任务")
    check("暂不排期" in sched, "远期任务标注为暂不排期")

    # ---------------------------------------------------------------- 日历 ICS
    print("\n[日历 ICS]")
    now_t = datetime(2026, 11, 13, 9, 0)

    # --- 文本转义 ---
    eq(
        ics_escape("a,b;c\\d\ne"),
        "a\\,b\\;c\\\\d\\ne",
        "TEXT 转义：先转反斜杠，再转逗号分号换行",
    )
    eq(ics_escape(""), "", "空串转义不报错")
    eq(ics_escape("正常中文，无特殊符号"), "正常中文，无特殊符号", "中文全角逗号不是 RFC 特殊字符，不转义")
    eq(ics_escape("a,b"), "a\\,b", "ASCII 逗号转义")
    eq(ics_escape("a;b"), "a\\;b", "ASCII 分号转义")

    # --- 折行必须按字节且不切断汉字 ---
    long_line = "SUMMARY:" + "汉" * 60
    folded = ics_fold(long_line)
    parts = folded.split("\r\n ")
    check(all(len(p.encode("utf-8")) <= 75 for p in parts), "折行后每行不超过 75 字节")
    check("".join(parts) == long_line, "折行可无损还原，没在多字节字符中间切开")
    check(len(parts) > 1, "超长行确实被折了")

    # --- 时区换算 ---
    eq(fmt_ics_dt(datetime(2026, 11, 13, 19, 0)), "20261113T110000Z", "19:00 CST → 11:00Z")
    eq(fmt_ics_dt(datetime(2027, 1, 1, 0, 30)), "20261231T163000Z", "跨年换算正确")
    eq(fmt_ics_dt(datetime(2026, 11, 13, 8, 0)), "20261113T000000Z", "08:00 CST → 00:00Z")

    # --- 空日历也必须合法（iOS 遇到非法 feed 会停更） ---
    empty = render_ics([], now=now_t)
    check(empty.startswith("BEGIN:VCALENDAR\r\n"), "空日历以 BEGIN:VCALENDAR 开头")
    check(empty.endswith("END:VCALENDAR\r\n"), "空日历以 END:VCALENDAR + CRLF 结尾")
    check("BEGIN:VEVENT" not in empty, "空日历不含 VEVENT")

    # --- CRLF 纯净性 + 结构 ---
    sample_ev = IcsEvent(
        uid="x@test.local",
        start=datetime(2026, 11, 13, 19, 0),
        end=datetime(2026, 11, 13, 20, 0),
        summary="计算机组成原理-实验三,含ASCII逗号;和分号",
        description="第一行\n第二行",
        categories=["计算机组成原理", "考试"],
    )
    body = render_ics([sample_ev], now=now_t)
    check("\n" not in body.replace("\r\n", ""), "正文不含裸 LF，全部是 CRLF")
    check("\r\r\n" not in body, "没有 \\r\\r\\n（Windows 双重转换）")
    check(
        all(len(l.encode("utf-8")) <= 75 for l in body.split("\r\n")),
        "渲染结果每行不超过 75 字节",
    )
    check("CATEGORIES:计算机组成原理,考试" in body, "多分类用未转义逗号分隔")
    check("\\," in body and "\\;" in body, "摘要里的逗号和分号被转义")
    check("DESCRIPTION:第一行\\n第二行" in body, "换行在 TEXT 里写成 \\n")
    check(body.count("BEGIN:VEVENT") == body.count("END:VEVENT"), "VEVENT 开关配对")

    # --- UID 稳定性：决定 iOS 上是更新还是多出一条 ---
    w1 = Task(kind="work", course="数据结构", title="实验一", task_id="58309776")
    w2 = Task(
        kind="work",
        course="数据结构",
        title="实验一",
        task_id="58309776",
        deadline=datetime(2026, 12, 1, 12, 0),
    )
    check(event_uid(w1) == event_uid(w2), "改截止时间不影响 UID")
    w3 = Task(kind="work", course="数据结构", title="实验一改名了", task_id="58309776")
    check(event_uid(w1) == event_uid(w3), "有 task_id 时改标题不影响 UID")
    w4 = Task(kind="work", course="数据结构", title="实验二", task_id="58309777")
    check(event_uid(w1) != event_uid(w4), "不同作业 UID 不同")
    check(event_uid(w1).endswith("@chaoxing.workbuddy.local"), "UID 域名是固定假域")

    e1 = Task(kind="exam", course="毛概", title="期末", task_id="266420886-1")
    e2 = Task(kind="exam", course="毛概", title="期末", task_id="266420886-9")
    check(event_uid(e1) == event_uid(e2), "考试 task_id 行号漂移不影响 UID")

    # --- 考试：按窗口长度分两支 ---
    long_exam = Task(
        kind="exam",
        course="毛概",
        title="新建试卷",
        status="进行中",
        start=datetime(2026, 10, 21, 15, 50),
        deadline=datetime(2026, 11, 27, 15, 50),
        note="100 分钟",
    )
    evs = exam_to_events([long_exam], now=now_t)
    eq(len(evs), 1, "37 天窗口的考试生成 1 条事件")
    eq(evs[0].end, datetime(2026, 11, 27, 15, 50), "长窗口考试 DTEND 用截止时间")
    eq(evs[0].start, datetime(2026, 11, 27, 14, 10), "长窗口考试 DTSTART = 截止前 100 分钟")
    check("考试截止" in evs[0].summary, "长窗口考试标题标为考试截止")

    short_exam = Task(
        kind="exam",
        course="大英",
        title="Quiz",
        status="未开始",
        start=datetime(2026, 11, 14, 14, 0),
        deadline=datetime(2026, 11, 14, 16, 0),
        note="120 分钟",
    )
    evs = exam_to_events([short_exam], now=now_t)
    eq(len(evs), 1, "2 小时窗口的考试生成 1 条事件")
    eq(evs[0].start, datetime(2026, 11, 14, 14, 0), "短窗口考试按真实开始时间")
    eq(evs[0].end, datetime(2026, 11, 14, 16, 0), "短窗口考试按真实结束时间")

    no_start = Task(
        kind="exam",
        course="军事理论",
        title="结课",
        status="进行中",
        deadline=datetime(2026, 11, 20, 18, 0),
    )
    evs = exam_to_events([no_start], now=now_t)
    eq(evs[0].start, datetime(2026, 11, 20, 17, 0), "没有开始时间的考试默认提前 60 分钟")

    eq(parse_note_minutes("100 分钟"), 100, "解析考试时长")
    eq(parse_note_minutes(""), None, "无时长返回 None")
    eq(parse_note_minutes("超过 999 分钟"), None, "离谱时长当作无效")

    # --- 作业：19:00 起背靠背 ---
    t_a = Task(
        kind="work",
        course="A课",
        title="作业1",
        status="未交",
        deadline=datetime(2026, 11, 20, 23, 59),
        task_id="a1",
    )
    t_b = Task(
        kind="work",
        course="B课",
        title="作业2",
        status="未交",
        deadline=datetime(2026, 11, 21, 23, 59),
        task_id="b1",
    )
    plan2 = plan_days([t_a, t_b], now_t, daily_minutes=120, horizon_days=14)
    evs = plan_to_events(plan2, now=now_t)
    eq(len(evs), 2, "两项作业生成两个时间块")
    eq(evs[0].start, datetime(2026, 11, 13, 19, 0), "第一块从 19:00 开始")
    eq(evs[0].end, datetime(2026, 11, 13, 20, 0), "第一块 60 分钟")
    eq(evs[1].start, datetime(2026, 11, 13, 20, 0), "第二块背靠背接在 20:00")

    # --- blocked_from：过了 19:00 就不排今天 ---
    late_now = datetime(2026, 11, 13, 19, 30)
    plan_late = plan_days(
        [t_a], late_now, blocked_from=datetime(2026, 11, 13, 19, 0)
    )
    check(
        all(d > late_now.date() for d in plan_late),
        "过了 19:00 之后不再把任务排进今天",
    )

    # --- 最危险的边界：截止早于晚间窗口，作业不能从日历上消失 ---
    urgent = Task(
        kind="work",
        course="计组",
        title="实验三",
        status="未交",
        deadline=datetime(2026, 11, 13, 14, 43),
        task_id="u1",
    )
    plan_u = plan_days(
        [urgent], now_t, daily_minutes=120, blocked_from=datetime(2026, 11, 13, 19, 0)
    )
    evs_u = plan_to_events(plan_u, now=now_t)
    eq(len(evs_u), 1, "当天 14:43 截止的作业仍出现在日历上，不会静默消失")
    check(evs_u[0].start >= now_t, "插队块从当前时刻之后开始")
    check(evs_u[0].end <= urgent.deadline, "插队块不越过截止时间")
    check("今天截止" in evs_u[0].summary, "插队块标题标注今天截止")

    # --- _next_slot 取整 ---
    eq(
        _next_slot(datetime(2026, 11, 13, 9, 18, 45)),
        datetime(2026, 11, 13, 9, 30),
        "9:18 向上取整到 9:30",
    )
    eq(_next_slot(datetime(2026, 11, 13, 9, 0)), datetime(2026, 11, 13, 9, 0), "整点保持不动")
    eq(
        _next_slot(datetime(2026, 11, 13, 9, 45)),
        datetime(2026, 11, 13, 10, 0),
        "9:45 向上取整到 10:00",
    )

    # --- 端到端 ---
    cal = build_calendar([t_a, urgent], now_t, daily_minutes=120, horizon_days=14)
    eq(cal.count("BEGIN:VEVENT"), 2, "build_calendar 把作业汇总进日历")
    check(cal.count("BEGIN:VEVENT") == cal.count("END:VEVENT"), "端到端 VEVENT 配对")

    # --- UID 撞车时加后缀，绝不静默合并 ---
    dup1 = IcsEvent(
        uid="same@x",
        start=datetime(2026, 11, 13, 19, 0),
        end=datetime(2026, 11, 13, 20, 0),
        summary="A",
    )
    dup2 = IcsEvent(
        uid="same@x",
        start=datetime(2026, 11, 14, 19, 0),
        end=datetime(2026, 11, 14, 20, 0),
        summary="B",
    )
    cal_dup = render_ics([dup1, dup2], now=now_t)
    check(
        cal_dup.count("UID:same@x") == 1 and "UID:same-1@x" in cal_dup,
        "UID 冲突时加后缀区分，不合并成一条",
    )

    # ---------------------------------------------------------------- 汇总
    print("\n" + "=" * 62)
    total = PASSES + len(FAILS)
    if FAILS:
        print(f"结果：{PASSES}/{total} 通过，{len(FAILS)} 项失败")
        for f in FAILS:
            print(f"  ✗ {f}")
        print("=" * 62)
        return 1
    print(f"结果：{PASSES}/{total} 全部通过")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
