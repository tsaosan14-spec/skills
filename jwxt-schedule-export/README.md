# jwxt-schedule-export

从正方教务系统（`jwglxt`）抓本人课表，导出成手机日历能直接导入的 `.ics` 和一份 Markdown 表格。

适用于任何用 `jwglxt` 的学校，换域名就能用。全程只读：不选课、不退课、不改任何数据。

## 快速开始

```bash
python -m pip install requests pycryptodome     # pycryptodome 必须有，正方登录要 RSA 加密密码

JWXT_PWD='你的密码' python scripts/jwxt_schedule.py login \
    --base https://jwxt.xxx.edu.cn --user 学号
```

`--base` **到域名就行**，不要带 `/jwglxt/` 和后面的路径，脚本自己拼。带多了会 404。

```bash
python scripts/jwxt_schedule.py status
python scripts/jwxt_schedule.py fetch --xnm 2026 --xqm 3
python scripts/jwxt_schedule.py ics --out ./课表 --term-start 2026-09-07
```

| 参数 | 说明 |
|---|---|
| `--xnm` | 学年**起始**年份。2026-2027 学年填 `2026` |
| `--xqm` | `3`=第一学期，`12`=第二学期，`16`=第三学期 |
| `--term-start` | 第 1 周的**周一**，不是开学当天 |

条目数为 0 时先换 `--xqm` 试——多半是学期参数错了，不是没课。

## 产物

```
<out>/
├── <姓名>-<年份>-课表.ics   # 传手机点开，选择添加到日历
└── <姓名>-<年份>-课表.md    # 给人核对的表格
```

建议先建一个叫「课表」的日历再导入，和后面排的学习计划分开。

## 为什么不用 RRULE 逐周展开

单双周、跳周、调课周六混在一起的课表，用「每周重复」迟早会在某天多排或漏排，而且**错了很难发现**。逐周展开成独立事件，每节课对应一个确定日期，零歧义。代价是 200 来条事件，对日历没压力。

周次格式已覆盖：

| 原始值 | 解析 |
|---|---|
| `1-17周` | 1..17 |
| `第14周` | 14 |
| `3-7周(单)` | 3, 5, 7 |
| `10-12周(双),13-15周(单),16-17周` | 10,12,13,15,16,17 |
| `11周,14周` | 11, 14 |

## 写 ICS 的三个硬要求

| 要求 | 错了会怎样 |
|---|---|
| `\r\n` 换行 + `write_bytes` | `write_text` 在 Windows 叠成 `\r\r\n`，iOS 整份拒收 |
| 折行按 75 **字节**且回退到字符边界 | 直接切会把汉字劈两半 |
| 已含 `\r\n` 的行不再 fold | 产生 `\r\r\n` |

时间统一写 UTC，不写 TZID——手写 VTIMEZONE 一旦有错，iOS 整份拒收。

## 换学校 / 换学期

- 换学校：`login --base` 传新域名，脚本覆盖 config
- 换学期：重新 `fetch --xnm --xqm`，再 `ics --term-start`
- 作息时间不同：改 `~/.workbuddy/cache/jwxt/config.json` 里的 `periods`
- 学校开了双因子：浏览器登录后复制 Cookie 写进 `session.json` 的 `cookies`（需含 `JSESSIONID`、`route`、`_path`）

## 文件

```
scripts/jwxt_schedule.py   主脚本（login / status / fetch / ics）
references/api-notes.md    RSA 公钥格式、学期参数编码、实测记录
```

完整工作流和排错表见 [`SKILL.md`](SKILL.md)。
