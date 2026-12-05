# chaoxing-homework-sync

把学习通的**未完成作业 + 待参加考试**连截止时间一起抓下来，变成四种能直接用的东西。

全程只读：脚本里没有任何写接口，不会替你交作业、不会开始考试。

## 产物

```
<out>/
├── 日历.ics                  # 推订阅源，iPhone 订阅后 Tiimo 自动显示
├── Tiimo-MM-DD.txt          # 一天一个，整段粘进 Tiimo 的 Co-planner
├── Tiimo-排期.txt            # 未来两周按天全景
├── 待办清单-YYYY-MM-DD.md   # 按紧迫度分五档的表格
├── 提示词-YYYY-MM-DD.txt    # 给通用规划 AI 的纯文本提示词
└── 数据-YYYY-MM-DD.json     # 结构化原始数据
```

清单分五档：24 小时内 / 本周内 / 7 天以上 / 截止时间未知 / 已过期。

## 快速开始

```bash
python -m pip install requests pycryptodome
python scripts/selftest.py               # 172 项断言，离线

python scripts/hw_sync.py status         # 登录态有效期数天，共用下载器的缓存
python scripts/hw_sync.py sync --out ./学习通待办
```

没登录过就先 `login`：

```bash
export CHAOXING_PASSWORD='你的密码'
python scripts/hw_sync.py login --phone 13800000000
unset CHAOXING_PASSWORD
```

## 为什么输出长这样

**Tiimo 不是对话式 AI，没有「导入清单」功能。** 唯一批量入口是 Co-planner（✨），它有三个硬性行为：

| Tiimo 实际行为 | 对应设计 |
|---|---|
| 只管「今天」，喂两周的清单会全塞当天 | 按天切分，一天一个文件 |
| 看不到题量，估时长偏保守 | 每行自带 `60分钟` |
| 不吃 Markdown，是自然语言解析 | 一行一个任务，无标题无表格无序号 |

所以 `Tiimo-11-13.txt` 里没有标题行——用户要整段复制，任何 `#` 都会被当成任务名带进去。日期靠文件名传达。

排期规则：只排作业不排考试（考试会占掉写作业的时间）、只排 14 天内、按截止从紧到松占坑、每天不超过 `--daily-hours`、截止当天留 2 小时缓冲、22 点后不往今天塞。

## 日历订阅那条路

```
hw_sync.py ics --push  →  chaoxing-ics 服务  →  iPhone 系统日历  →  Tiimo 时间轴
```

配置一次，之后每天自动更新，零操作。订阅服务是**另一个独立小应用**，本仓库不含；不打算用可以完全跳过，`Tiimo-*.txt` 那条路不依赖它。

`.ics` 的三个致命细节（错一个 iOS 就整份拒收）：

| 细节 | 错了会怎样 |
|---|---|
| 换行必须 `\r\n`，写盘必须 `write_bytes` | Windows 的 `write_text` 会叠成 `\r\r\n` |
| 折行按 **75 字节**不是 75 字符 | `line[:75]` 会把汉字切成两半 |
| 时间写 UTC 不写 TZID | 手写 VTIMEZONE 一旦有错，整份拒收 |

## 常用参数

| 参数 | 作用 | 默认 |
|---|---|---|
| `--course 关键词` | 只扫课名含该词的课 | 全部 |
| `--days N` | 只留 N 天内截止（过期项保留） | 全部 |
| `--daily-hours N` | Tiimo 每天最多几小时 | 2（上限 3.5） |
| `--no-exams` | 跳过考试 | 否 |
| `--detail-limit N` | 最多补多少个详情页 | 60 |
| `--keep-nonacademic` | 不过滤学生成长/素质测评类课程 | 否 |

不重新联网也能改参数重生成：`tiimo` / `ics` / `prompt` 三个子命令都读本地缓存 `~/.workbuddy/cache/chaoxing/homework.json`。

```bash
python scripts/hw_sync.py tiimo --daily-hours 3 --out ./学习通待办
python scripts/hw_sync.py ics --out ./学习通待办 --push
```

## 文件

```
scripts/hw_sync.py       主脚本：抓取 / 解析 / 分档 / Tiimo 排期 / 日历生成 / CLI
scripts/cx_client.py     会话客户端：AES 登录、Cookie 缓存、课程列表
scripts/selftest.py      172 项离线自检
references/api-notes.md  接口细节与实测记录
```

完整工作流、iOS 26 改掉的菜单路径、反代坑、故障判别见 [`SKILL.md`](SKILL.md)。
