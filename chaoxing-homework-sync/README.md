# chaoxing-homework-sync

把学习通的**未完成作业 + 待参加考试**连截止时间一起抓下来，生成一份**会自己更新的苹果日历**。

iPhone 订阅一次，之后每天自动刷新——作业截止和考试时间直接出现在系统日历里，不用手动导入、不用打开任何 App。

全程只读：脚本里没有任何写接口，不会替你交作业、不会开始考试。

## 为什么要做「订阅」而不是「导出」

导出一份 `.ics` 再手动导入，只对那一次有效。作业一多，过两天清单变了，你又得重导一遍——实际用起来就废了。

这个 skill 走的是**订阅**：

```
hw_sync.py ics --push  →  订阅服务  →  iPhone 系统日历（订阅，只读，自动刷新）
```

订阅地址是固定的，背后的内容每天重算一遍推上去。所以日历里永远是当前这份作业清单，你什么都不用做。

排期规则是按「日历上看得下去」设计的：

| 规则 | 为什么 |
|---|---|
| 作业从每天 19:00 起排成时间块，块与块背靠背，22:30 硬上限 | 晚上是写作业的时段，白天有课；超过 22:30 的块没人会执行 |
| 考试建独立事件，按真实起止 | 考试有固定窗口，混进作业块会占掉写作业的时间 |
| 超过 6 小时的考试改成「截止前 N 分钟」的块 | 照真实起止画（比如 37 天的期末）会在日历上糊成一条巨型色块 |
| 今天 19:00 前就截止的作业**插队**，标题打 `【今天截止】` | 绝不能让它被跳过——作业从日历上消失是最危险的失败 |
| UID 稳定（作业用 taskrefId，考试用「课程名+标题」哈希） | 掺了日期或分钟数，每天重排 UID 全变，iOS 上表现为事件闪跳 |
| 每天的块都排在自己的截止时间之前 | 排晚了的任务等于没排 |

## 产物

```
<out>/
├── 日历.ics                  # 主产物：推给订阅服务，苹果日历显示的就是它
├── 待办清单-YYYY-MM-DD.md   # 按紧迫度分五档的表格，给人看
├── Tiimo-MM-DD.txt          # 可选：一天一个，整段粘进 Tiimo 的 Co-planner
├── Tiimo-排期.txt            # 可选：未来两周按天全景
├── 提示词-YYYY-MM-DD.txt    # 可选：给通用规划 AI 的纯文本提示词
└── 数据-YYYY-MM-DD.json     # 结构化原始数据
```

清单分五档：24 小时内 / 本周内 / 7 天以上 / 截止时间未知 / 已过期。

## 快速开始

```bash
python -m pip install requests pycryptodome
python scripts/selftest.py               # 172 项断言，离线

python scripts/hw_sync.py status         # 登录态有效期数天，共用下载器的缓存
python scripts/hw_sync.py sync --out ./学习通待办    # 抓数据 + 生成全部产物
python scripts/hw_sync.py ics --out ./学习通待办     # 只重生成日历.ics
```

没登录过就先 `login`：

```bash
export CHAOXING_PASSWORD='你的密码'
python scripts/hw_sync.py login --phone 13800000000
unset CHAOXING_PASSWORD
```

## 让苹果日历真的「每天自动更新」

生成 `.ics` 只是本地文件，要让它变成手机上会自己变的日历，需要三步：

```bash
# 1. 一次性：生成订阅 token
python scripts/hw_sync.py sub --init

# 2. 部署好订阅服务后，把公网地址填进来（脚本自动推导订阅地址和推送地址）
python scripts/hw_sync.py sub --set "https://your-host/path?sharecode=XXX"

# 3. 每天跑这一条：抓最新数据并推送
python scripts/hw_sync.py ics --out ./学习通待办 --push
```

```
订阅服务  →  只负责存和取，不碰任何日历语义
     ↓ GET /t/<token>/calendar.ics
iPhone 系统日历（订阅，只读，定期刷新）
```

订阅服务是一个独立的小应用（`chaoxing-ics`），**本仓库不含它**。没有它也能用——`日历.ics` 可以直接 AirDrop 到手机手动导入，只是不会自动更新。

部署后必须验四项，反代往往在这里动手脚：

| 检查 | 合格值 | 不合格的后果 |
|---|---|---|
| 状态码 | `200`，不能是 301/302 | iOS 不跟重定向，订阅直接失败 |
| `Content-Type` | 含 `text/calendar` | 被当普通文件下载 |
| 首行 + 换行 | `BEGIN:VCALENDAR`、全 CRLF、无 BOM | 任一项不对，iOS 整份拒收 |
| POST 能否穿透 | `ics --push` 退出码 0 | 反代拦 POST 就只能每天手动重新部署 |

`sub --check` 会打印 HTTP 状态、事件数、CRLF 行数、异常折行数，一眼看出订阅源是否健康。

## 写 .ics 的三个致命细节

错一个 iOS 就整份拒收，而且不告诉你为什么：

| 细节 | 错了会怎样 |
|---|---|
| 换行必须 `\r\n`，写盘必须 `write_bytes` | Windows 的 `write_text` 会叠成 `\r\r\n` |
| 折行按 **75 字节**不是 75 字符，且回退到字符边界 | `line[:75]` 会把汉字切成两半 |
| 时间写 UTC 不写 TZID | 手写 VTIMEZONE 一旦有错，整份拒收 |

另外：不加 `VALARM`（Apple 订阅流程会剥离），不写 `METHOD`（会被当会议邀请）。

## 顺便想用 Tiimo 的话

Tiimo 不是对话式 AI，没有「导入清单」功能。唯一批量入口是 Co-planner（✨），它有三个硬性行为，决定了输出必须这么长：

| Tiimo 实际行为 | 对应设计 |
|---|---|
| 只管「今天」，喂两周的清单会全塞当天 | 按天切分，一天一个文件 |
| 看不到题量，估时长偏保守 | 每行自带 `60分钟` |
| 不吃 Markdown，是自然语言解析 | 一行一个任务，无标题无表格无序号 |

所以 `Tiimo-11-13.txt` 里没有标题行——要整段复制，任何 `#` 都会被当成任务名带进去。日期靠文件名传达。

```bash
python scripts/hw_sync.py tiimo --daily-hours 3 --out ./学习通待办
```

## 常用参数

| 参数 | 作用 | 默认 |
|---|---|---|
| `--course 关键词` | 只扫课名含该词的课 | 全部 |
| `--days N` | 只留 N 天内截止（过期项保留） | 全部 |
| `--daily-hours N` | 每天排几小时 | 2（上限 3.5） |
| `--start-hour N` | 每天几点开始排 | 19 |
| `--horizon N` | 只排几天内截止的 | 21 |
| `--no-exams` | 跳过考试 | 否 |
| `--detail-limit N` | 最多补多少个详情页 | 60 |
| `--keep-nonacademic` | 不过滤学生成长/素质测评类课程 | 否 |
| `--push` | 生成后推送到订阅源 | 否 |

不重新联网也能改参数重生成：`tiimo` / `ics` / `prompt` 都读本地缓存 `~/.workbuddy/cache/chaoxing/homework.json`。

## 文件

```
scripts/hw_sync.py       主脚本：抓取 / 解析 / 分档 / 日历生成 / Tiimo 排期 / CLI
scripts/cx_client.py     会话客户端：AES 登录、Cookie 缓存、课程列表
scripts/selftest.py      172 项离线自检
references/api-notes.md  接口细节与实测记录
```

完整工作流、iOS 订阅入口（iOS 26 改过菜单路径）、反代坑、故障判别见 [`SKILL.md`](SKILL.md)。
