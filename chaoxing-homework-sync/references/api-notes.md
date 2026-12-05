# 学习通作业/考试接口备忘

本文件记录脚本依赖的接口细节与实测结论。**改脚本前先读这里**，
尤其是第 6 节——那里记着一条走不通的路，能省掉半天。

验证时间：2026-11-12，真实账号（某高校，50 门在读课程）。

---

## 1. 登录

与 `chaoxing-course-downloader` 完全一致，代码见 `cx_client.py`。

要点：手机号与密码都用 **AES-128-CBC（IV == KEY，PKCS7，Base64）** 加密后 POST
`passport2.chaoxing.com/fanyalogin`，密钥硬编码在前端 `login.js` 里：
`u2oh6Vu^HWe4_AES`。

成功后服务端下发 `_uid` Cookie，它就是后续所有接口 `ut` 参数的来源。

会话缓存 `~/.workbuddy/cache/chaoxing/session.json`，两个 skill 共用同一个文件。
**不要改动它的结构**（`cookies` / `account` 两个键），否则下载器会读不出来。

### 密码正确性自检

登录失败时先看报错文案：
- 「用户名或密码错误」→ 说明加密和参数格式都对，只是密码不对
- 「参数错误 / 解密失败」→ 加密实现有问题

> 验证：`selftest.py` 里用 openssl 独立算了两组向量
> （`13800000000` → `ZBjZ8C7FsVyCJ12TKWWRSQ==`、
> `Test#Pass123` → `ds36UrP8rUzrwJkFS9fxAQ==`），与 Python 输出逐字节一致。

---

## 2. 课程列表

`GET mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1&ut=<_uid>`

字段位置（实测确认，别凭直觉改）：

| 需要的东西 | 实际位置 |
|---|---|
| `clazzid` | `channelList[].key`（**不在** `course.data` 里） |
| `cpi` | `channelList[].cpi` |
| `courseid` | `course.data[].id` |
| 课程名 | `course.data[].name` |

**一个 channel 下可能挂多门课**（`course.data` 是数组）。只取 `[0]` 会让整门课消失，
这是「有些课明明有作业却统计不到」的常见原因。

注意响应头是 `text/html` 但响应体是 JSON，必须显式 `resp.encoding = "utf-8"`。

---

## 3. 作业列表（核心接口）

```
GET https://mooc1-api.chaoxing.com/work/task-list?courseId=<courseid>&classId=<clazzid>&cpi=<cpi>
```

**只要三个参数，不需要 `enc`、`ut`、`stuenc`。** 这是本 skill 与网上多数方案最大的区别。

Referer 带 `https://mooc1.chaoxing.com/`。

### 条目结构（2026-11 实测）

```html
<li onclick="goTask(this);"
    data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial
          ?taskrefId=58309776&msgId=0&courseId=266633292&userId=411722102
          &clazzId=153462717&type=work&enc_task=72b48f39..."
    data1="58309776">
    <img src=...>
    <div tabindex="0" role="text">
        <p>第10次课_栈与队列抽象数据类型_随堂测验</p>
        <span>已完成</span>
        <span class="fr">剩余146小时58分钟</span>
    </div>
</li>
```

| 位置 | 含义 |
|---|---|
| `data` | 详情页直链（手机端页面，自带 `enc_task`） |
| `data1` | `taskrefId`，作业唯一 ID |
| `<p>` | 作业标题 |
| 第一个无 `class` 的 `<span>` | 状态 |
| `<span class="fr">` | 剩余时长 |

### 状态取值

实测出现的全部值：

| 状态 | 含义 | 算不算待办 |
|---|---|---|
| `未交` | 没提交 | ✅ |
| `待重做` | 老师打回 | ✅ |
| `待互评` | 要评别人的作业 | ✅ |
| `待批阅` | 已交，等老师批 | ❌ 已完成动作 |
| `已完成` | 完事 | ❌ |
| `已互评` | 互评也做完了 | ❌ |

### 剩余时长

格式是**相对时间**：`剩余146小时58分钟`、`剩余21小时28分钟`、`剩余1086小时40分钟`。

- 超过 24 小时也仍用「小时」表示（1086 小时 = 45 天），不换「天」
- **已完成**的作业也可能显示剩余时长（平台没清掉），不能拿它当"未过期"的依据
- **已过期**的作业不显示剩余时长，字段为空

截止时间 = 扫描时刻 + 剩余时长。误差 < 1 分钟，对排期完全够用。

### 分页

页面里有 `<input id="pageNum" value="1">` 和 `id="totalPage"`。
实测 50 门课全部 `totalPage = 1`，未触发分页。若将来某门课超过 1 页，
需要补 `pageNum` 参数循环，脚本目前未实现——**这是一处已知缺口**。

---

## 4. 作业详情

`GET <列表里 data 属性的完整 URL>`（形如
`mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?...&enc_task=...`）

### 结构

```html
<input type="hidden" id="courseId" value="245058391" />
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
```

### 两个坑

**坑一：时间没有年份。**
`截止时间：11-17 15:10` 只有月和日。必须补年份，否则跨年作业会错一年。

**坑二：`aria-label` 是中文格式。**
`截止时间11月17日15时10分00秒` —— 正则若写成「截止时间 + 任意」会先命中它。
解析时必须要求后面跟 `[：:]` 再跟 `\d{1,2}-\d{1,2}`，只匹配 `<h4>` 里的标准格式。

### 年份推断策略（三级）

```
1. 作业名里的日期  「2026.4.16 宿舍自主管理项目」→ 2026
2. 剩余时长反推     now + 21h28m → 2026-11-13 14:43
3. 就近择取        在 anchor 的 ±1 年里挑最近的
```

第 1 级是实战中补上的：有 5 条作业名写着 `2026.4.16`，详情页给 `04-24`，
光靠「就近择取」会被推成 `2027-04-24`（163 天后）而不是 `2026-04-24`（202 天前）——
因为跨过 11 月后，明年的同月同日反而更近。

第 2 级仅在列表给了剩余时长时可用；没给时 anchor 只能是 now，
所以要额外走「倾向于过去」的修正：推断结果若在 90 天以后且存在更近的过去候选，
改取过去那个（`prefer_past=True`）。90 天这个阈值保护了「Week 17 期末考试」
这类真的在一个多月后的作业不被误杀。

---

## 5. 考试列表

```
GET https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist
    ?courseId=<任意在读课程>&classId=<对应班级>&cpi=<cpi>
```

### 关键特性：不按课程过滤

实测：用 4 门不同课程请求，返回的文件 **MD5 完全相同**
（`4795497e6240d41e762d2f24759324ad`）。
说明这个参数只是"通行证"，实际返回当前账号的**全部考试**。

但参数**不能留空**：空 `courseId`/`classId` 会返回另一个页面（36KB、0 行数据），
不是报错，是静默失败。所以脚本固定借第一门课的参数。

### 结构

标准 `<table>`，表头用 `<th>`，数据行 `<tr class="dataTr">`：

| 列 | 示例 |
|---|---|
| 编号 | `1` |
| 考试名称 | `新建试卷20261021154758` |
| 考试时间 | `2026-10-21 15:50 至 2026-11-27 15:50` |
| 考试时长（分钟） | `100` |
| 考试状态 | `进行中` / `已结束` |
| 作答状态 | `未交` / `已完成` |
| 分数 | `---` |
| 考试方式 | `未设置终端` |
| 操作 | 开始考试 / 查看 |

**考试时间自带完整年份**，是全流程里唯一不需要推断的时间来源，最可靠。

### 科目要从 courseId 反查

接口不返回科目，考试名也常常是老师随手起的（`新建试卷20261021154758`）。
但每行的 `onclick` 里藏着：

```
...go('/exam-ans/mycourse/transfer?moocId=266420886&clazzid=152843220...
   ...%2Fexamnotes%3FcourseId%3D266420886%26classId%3D152843220%26examId%3D10988534...')
```

`moocId=266420886` 或 URL 编码后的 `courseId%3D266420886`，都能回查课程名。

回查不到（往期课程已从列表消失）时标「未知科目」，**不要丢条目**。

---

## 6. 走不通的路：`mooc2/work/list` + `enc`

网上流传的方案（2024–2025 年的文章、多个 GitHub 项目）都是这条路：

```
GET mooc1.chaoxing.com/visit/stucoursemiddle   → 拿 workEnc / stuenc
GET mooc1.chaoxing.com/mooc-ans/mooc2/work/list?courseId&classId&cpi&ut&enc&stuenc&t
```

**2026-11 实测全面失效**，原因：

`stucoursemiddle` 已改版成 **Vue 单页应用**（`/mooc2-ans-vue/`），
服务端返回的 HTML 只有 10KB，正文是：

> We're sorry but doesn't work properly without JavaScript enabled.

页面里**不再渲染任何 `workEnc` / `stuenc` 隐藏域**——它们改由前端 JS 动态请求。

后果：

| 尝试 | 结果 |
|---|---|
| `stucoursemiddle` 抓 workEnc | 空，页面是 SPA 壳 |
| `mooc2/work/list` 只带 enc（从资料页拿的） | 「无权限的操作！」1149 字节 |
| `mooc2/work/list` 补 type/status/clazzid 各种变体 | 同上，全部 1149 字节 |
| `mooc-ans/mooc2/work/list` | 同上 |
| `mooc1.chaoxing.com/work/list`（老路径） | 404 |
| `mooc1-api.chaoxing.com/mooc-ans/work/list` | 404 |
| `gas/clazz`、`gas/course` 查 enc | 403 |

**结论：不要再去逆向 enc。** `work/task-list`（第 3 节）是这个版本的正解，
而且更简单——它连 enc 都不要。

如果将来 `work/task-list` 也失效，再回头看这条路的替代方案，
或者降级到 Playwright 驱动真实浏览器读取渲染后的 DOM。

---

## 7. 其他

- 通知接口 `notice.chaoxing.com/pc/notice/getNoticeList` 可用（返回
  `{"folders":[],"status":true}`），但参数体系是「文件夹」模型，
  与作业数据无关，本 skill 未使用
- 资料页 `mooc2-ans/coursedata/stu-datalist` 里的 `enc` 是**课程级**的，
  和作业接口无关（已实测确认传进去只会得到「无权限」）
- 频控默认 0.6s，50 门课 + 37 个详情页约 60 秒跑完，实测未触发风控
- 调试产物：`~/.workbuddy/cache/chaoxing/debug/`（加 `--debug` 才写）

---

## 8. 验证记录

### 离线（不联网、不需要账号）

| 项目 | 方式 | 结果 |
|---|---|---|
| AES 加密 | openssl 独立复算 2 组向量 | 逐字节一致 |
| 作业列表解析 | 真实 HTML 片段 3 条 | 全通过 |
| 详情页解析 | 真实片段 + 中文 aria-label 干扰 | 全通过 |
| 考试表格解析 | 真实片段 2 行 + courseId 映射 | 全通过 |
| 年份推断 | 同年 / 跨年 / 闰日 / 往年 / prefer_past | 全通过 |
| 分档与格式 | 7 种分档 + 4 种格式 | 全通过 |
| **合计** | `selftest.py` | **83/83 PASS** |

### 真实账号端到端（2026-11-12）

| 环节 | 结果 |
|---|---|
| 登录态复用 | 有效，50 门课程 |
| 作业扫描 | 171 条记录（167 作业 + 4 考试），0 报错 |
| 详情页补全 | 37 个，未触发风控 |
| 考试 | 4 场，科目全部映射成功 |
| 结果分布 | 未过期待办 27 / 已过期未交 11 / 已完成待批阅 133 |
| 交叉验证 | 「实验三」列表显示剩余 21h28m，详情页显示 `11-13 14:47`，两者一致 |

### 修掉的两个真实 bug

1. **考试接口空参数静默失败** —— 首版传 `courseId=""`，返回 200 但 0 行，
   日志只说「拿到 0 场」，看不出是参数问题。改为借第一门课的参数。
2. **跨年附近年份推错** —— 5 条 `学生成长学分录入` 作业被推成下一年。
   加「作业名年份线索」+「prefer_past」两级修正，131→修后全部归位。

### 已知缺口

- 作业列表**分页未实现**（实测全是 1 页，未验证多页场景）
- 考试列表**分页未实现**（实测 4 场 1 页）
- 若某课程作业数极多（> 100）且 `--detail-limit` 不够，部分作业的截止时间会缺失，
  显示为「截止时间未知」而非报错

## 9. 日历订阅（.ics）

### 为什么不用 Tiimo 官方接口

2026-11 核实的能力边界：

| 能力 | 免费版 | Pro |
|---|---|---|
| 视觉时间轴 / 专注计时 | ✅ | ✅ |
| AI Co-planner | ✅ 有限次数 | ✅ 无限 |
| **网页版 webapp.tiimoapp.com** | ❌ | ✅ |
| **官方日历集成（Google / iCal）** | ❌ | ✅ |
| 读 iPhone 系统日历事件 | **✅ 实测可显示** | ✅ |

官方 FAQ 原话：*"The web app is one of the premium features, and it is therefore
required to have an active trial or subscription to be able to access it."*

Tiimo 没有任何公开 API，也没有 Zapier / IFTTT / Make 连接器。免费版唯一能
被外部写入的通道是**系统日历**——这就是整条方案成立的基础。

登录页本身很干净（只有 Apple / Google / 邮箱密码，无 Cloudflare / reCAPTCHA），
所以如果用户升级 Pro，浏览器自动化是可行的；但免费版走不通。

### 考试窗口长度的实测分布

学习通的「考试」有两种形态，混在同一个接口里：

| 形态 | 实测样本 | 窗口长度 | 画法 |
|---|---|---|---|
| 真·限时考试 | 大学英语 Week 10&11 Quiz | 约 2 小时 | 按真实 `start`–`deadline` |
| 开放式作答 | 毛概「新建试卷20261021154758」 | **37 天**（10-21 15:50 → 11-27 15:50） | 截止前 N 分钟的块 |

按真实起止画 37 天的窗口，会在 Tiimo 时间轴上生成一条横跨一个多月的
巨型色块，把每天的日程全盖住。阈值取 6 小时（`ICS_EXAM_WINDOW_MAX`），
超过就退化成「考试截止 XX」的块，标题前缀区分。

### UID 稳定性（改之前务必想清楚）

iOS 靠 UID 判断「这是同一条事件的更新」还是「新增了一条」。UID 一变，
用户看到的是整份日历重建、事件闪跳、已完成状态丢失。

| 事件类型 | 种子 | 理由 |
|---|---|---|
| 作业 | `w:<taskrefId>` | 平台侧稳定，跨天重排不变 |
| 考试 | `e:<课程名>|<标题>` | 考试的 `task_id` 是 `{courseId}-{行号}`，**行号会随新增考试漂移**，不能用 |

硬约束：**种子绝不掺日期、分钟数、截止时间**。否则每天重排都会换 UID。
UID 的域名部分固定为 `chaoxing.workbuddy.local`，不能写真实部署域名——
换域名会让全部 UID 变化。

### ICS 格式的三个致命点

| 点 | 错误后果 | 正确做法 |
|---|---|---|
| 换行 | `\r\r\n` 会让解析器整份拒绝 | 全部 `\r\n`，写盘用 `write_bytes`（Windows 的 `write_text` 会自动把 `\n` 翻成 `\r\n`） |
| 折行 | `line[:75]` 把汉字切一半 → 乱码 | 按 **octets** 累加 `len(ch.encode('utf-8'))`，续行按 74 octets 算 |
| 时区 | 手写 VTIMEZONE 写错 → 整份拒收或时间错位 | 直接写 UTC（`DTSTART:20261113T110000Z`）。Asia/Shanghai 1991 年后无夏令时，减 8 小时是确定换算 |

另外两条：不加 `VALARM`（Apple 订阅流程默认剥离订阅源提醒）；不写 `METHOD`
（写了某些客户端会当会议邀请处理）。

### 排期的隐藏边界

**截止时刻早于当天窗口起点**：作业今天 14:43 截止，而窗口从 19:00 开始。
按常规逻辑算可用时长是负数，会被跳过——结果就是「今天必须交的作业在日历上
完全不存在」。这是最危险的一类失败，因为它静默发生。

处理：这类插到「下一个整点」，标题打 `【今天截止】`，时长不超过剩余时间。
`selftest.py` 有一条专门断言这个行为。

### 沙箱部署的注意点

服务用纯标准库 `http.server`，不引 Flask/FastAPI——沙箱装依赖是额外的失败点
（`SITES_INSTALL_FAILED` 是真实存在的错误码）。

- 必须 `bind 0.0.0.0`，端口读 `PORT` 环境变量
- `calendar.ics` **永不返回 4xx / HTML / 重定向**。iOS 某次拉取拿到错误响应
  就会判定订阅源坏掉并停止更新，之后即使修好也要重新订阅
- token 不匹配一律 404（不用 401，避免暴露路径存在）
- 写入用 `tmp + os.replace` 原子替换，避免并发读到半个文件
- 冷启动三级兜底：`data/state.json` → `seed.json`（随源码部署）→ 空日历
- 重新部署同一目录会保留原链接，所以不用怕链接变化导致订阅失效

### 验证记录（2026-11-13）

- 本地服务 6 个端点全通：状态页 200 / 订阅 200 `text/calendar` /
  错误 token 404 / 带 query string 200 / status.json 200 / HEAD 200
- POST 推送 2 条测试事件 → status.json 的 `source` 从 `seed` 变为 `state`
- `hw_sync.py ics --push` 推回 7 条真实事件，`sub --check` 报
  **CRLF 101 处、异常折行 0 处**
- 离线断言 172 项全通过（其中日历相关 52 项）
