# 学习通 · 教务系统自动化 Skill 套件

四个 [WorkBuddy](https://www.workbuddy.cn) Skill，把大学日常里最耗时间的四件事交出去：**下课件、理作业、做复习、导课表**。

它们不是玩具 demo——每一个都跑过真实账号、真实学期，`references/` 里记着踩坑记录。三套离线自检共 **270 项断言**，全部通过才算能用。

```
├── chaoxing-course-downloader/   学习通课程资料批量下载
├── chaoxing-homework-sync/       作业 + 考试 → 会自己更新的苹果日历订阅
├── chaoxing-self-review/         课件 → 可自学的单文件 HTML 复习大纲
└── jwxt-schedule-export/         正方教务课表 → .ics + Markdown
```

---

## 这是什么形态

一个 Skill 就是一个文件夹，三部分：

| 目录 | 内容 | 谁读 |
|---|---|---|
| `SKILL.md` | frontmatter 里的触发词 + 工作流、硬约束、排错表 | AI 读，决定什么时候用、怎么用 |
| `scripts/` | 可直接独立运行的 Python 脚本 | 人和 AI 都能跑，不依赖 AI 也能用 |
| `references/` | 接口逆向笔记、加密算法、实测记录 | 改代码前必读 |

装进 `~/.workbuddy/skills/` 之后，你只要说一句「帮我把这学期课件下下来」，AI 会自己加载 `SKILL.md` 按流程走——问该问的、确认该确认的、跑该跑的脚本。

**脚本本身是独立的。** 不想用 AI 也能直接 `python scripts/xxx.py --help`。

---

## 四个 Skill

### 1. chaoxing-course-downloader · 课程资料批量下载

把学习通每门课「资料」区的文件递归下下来，按 `课程名/原文件夹层级/文件名` 还原目录。

```bash
python scripts/chaoxing_downloader.py login --phone 13800000000
python scripts/chaoxing_downloader.py courses
python scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --dry-run
python scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --ext ppt,pptx
```

难点不在下载，在**平台返回的东西是坏的**：

- `filename*` 是裸 UTF-8 字节，不符 RFC，按 latin-1 解出来是乱码 → `repair_filename()`
- 平台把文件名截到 **35 字符**，`.pptx` 被砍成 `.pp`，扩展名筛选直接漏 → `repair_truncated_ext()`
- 服务器存的名本身就带双重扩展名，CDN 返回 `xxx.p.pptx` → `cleanup_double_ext()`
- 同一条目有两个 id：`id`（原件）和 `objectId`（PDF 版），互为兜底
- CDN 跳转缺 `Referer` 就是 403

支持断点续传，已存在自动跳过。自检 48 项。

### 2. chaoxing-homework-sync · 作业考试 → 苹果日历订阅

抓「未完成作业 + 待参加考试」，生成一份**会自己更新的苹果日历**：iPhone 订阅一次，之后每天自动刷新。

```
hw_sync.py ics --push  →  订阅服务  →  iPhone 系统日历（订阅，只读）
```

关键是**订阅**而不是导出。导出一份 `.ics` 只对那一次有效，作业一变就得重导；订阅地址是固定的，背后的内容每天重算一遍推上去，所以你什么都不用做，日历里永远是当前这份清单。

排期按「日历上看得下去」设计：

- 作业从每天 19:00 起排成时间块，块与块背靠背，22:30 硬上限
- 考试建独立事件按真实窗口；超过 6 小时的（实测 37 天的期末）改成截止前提醒块
- 今天 19:00 前就截止的作业**插队**，标题打 `【今天截止】`——作业从日历上消失是最危险的失败
- UID 稳定（作业用 taskrefId，考试用「课程名+标题」哈希），否则每天重排会让 iOS 上事件闪跳

另外还输出 `待办清单-*.md`（按紧迫度分五档）、`Tiimo-*.txt`（想用 Tiimo 时间轴时，迁就它「只管今天、不吃 Markdown」的行为）和 `提示词-*.txt`（给别的规划 AI）。

`.ics` 那条路上踩了三个致命坑：换行必须 `\r\n` 且必须 `write_bytes`（`write_text` 在 Windows 会叠成 `\r\r\n`，iOS 整份拒收）、折行按 **75 字节**不是 75 字符（直接切会把汉字劈两半）、时间写 UTC 不写 TZID。

自检 **172 项**。

### 3. chaoxing-self-review · 课件 → 复习大纲

课件是老师讲课用的**提词板**：只摆结论、跳过推导、默认你课堂上听过了。这个 skill 把它**反向还原**成能独立看懂的东西。

六阶段：取课件 → 解析章节 → 建考点骨架（标星）→ 生成大纲 → 渲染验证 → 逐点讲透。

产物是单文件 HTML，自带 15920 字符 CSS：sticky 侧栏目录、卡片、真值表、二进制竖式、SVG 图容器、打印样式、自测清单。骨架里的 class 用了就别重写。

阶段 5 的**渲染验证**是硬性的：标签配对检查、四档宽度（520/760/1010/1440）溢出检测、分屏截图、JSON 报告。拿到截图必须逐张看——箭头画反、两条线叠成一条、表格右边被裁，都是这么发现的。

阶段 6 讲知识点走四段式：**找认知锚点 → 打掉误解 → 给可手算的算例 → 给考场速判据**。

自检 50 项。

### 4. jwxt-schedule-export · 正方课表导出

适用于任何用 `jwglxt` 的学校，`--base` 换域名就行。

```bash
JWXT_PWD='密码' python scripts/jwxt_schedule.py login --base https://jwxt.xxx.edu.cn --user 学号
python scripts/jwxt_schedule.py fetch --xnm 2026 --xqm 3
python scripts/jwxt_schedule.py ics --out ./课表 --term-start 2026-09-07
```

**故意不用 RRULE，逐周展开。** 单双周、跳周、调课周六混在一起，用「每周重复」迟早多排或漏排，而且错了很难发现。展开成独立事件，每节课对应一个确定日期，零歧义。代价是 200 来条事件，对日历没有压力。

周次格式覆盖 `1-17周`、`第14周`、`3-7周(单)`、`10-12周(双),13-15周(单),16-17周`、`11周,14周`。

---

## 三个学习通 Skill 共用一套登录态

```
chaoxing-course-downloader  ──登录──▶  ~/.workbuddy/cache/chaoxing/session.json
        │                                        │
        │  下载的 PDF/PPTX                        │ 复用（不重复登录）
        ▼                                        ▼
chaoxing-self-review  ◀──课件────────  chaoxing-homework-sync
    复习大纲                                 苹果日历订阅
```

- 登录一次，三个 skill 都能用，Cookie 通常撑几天
- `session.json` 的 `cookies` / `account` 两个键的格式**不能改**——三家都在读它
- 只有 `jwxt-schedule-export` 是独立的（不同系统，不同加密方式：学习通是 AES，正方是 RSA）

---

## 安装

```bash
git clone git@github.com:tsaosan14-spec/skills.git /tmp/wbskills
cp -r /tmp/wbskills/chaoxing-* /tmp/wbskills/jwxt-* ~/.workbuddy/skills/
```

或者直接 clone，把四个目录手动拖进 `~/.workbuddy/skills/`。

依赖按用的部分装：

```bash
# 三个学习通 skill
python -m pip install requests pycryptodome

# self-review 额外需要（解析课件 + 处理截图）
python -m pip install pymupdf python-pptx pillow
```

`self-review` 的渲染验证会调本机 Chrome 或 Edge 无头截图，不用装 Playwright/Selenium——它会自己找浏览器。

**装完先跑自检**，离线、不需要账号：

```bash
python ~/.workbuddy/skills/chaoxing-course-downloader/scripts/selftest.py   # 48 项
python ~/.workbuddy/skills/chaoxing-homework-sync/scripts/selftest.py       # 172 项
python ~/.workbuddy/skills/chaoxing-self-review/scripts/selftest.py         # 50 项
```

任何 FAIL 都代表会静默出错，别往下走。

---

## 共同的设计取舍

**密码永不落盘。** 只经环境变量传入，会话缓存里只有 Cookie。不写进文件、不写进命令历史、不回显。

**全程只读。** 下载、抓作业、导课表都不碰任何写接口。作业不会替你交，课不会替你选。

**不猜，只问。** 同名课程多班时必须把教师名念给用户确认——这条是真实事故换来的：按课名模糊匹配下成了另一个老师的 19 个 PPT，返工重下 434 MB。

**交互输入一律禁用。** Windows 下 `getpass` 绕过 stdin 直读控制台，在 Agent 环境里会无限挂起。所有需要密码的地方都走环境变量。

**平台改版只改两处。** 所有 URL 收在 `Endpoints` 类，所有 HTML 正则收在 `PARSERS` 字典。改完先跑 selftest 再跑 `probe` 验证真实响应。

**自检写进流程。** 每个 SKILL.md 第一步都是「跑自检，全 PASS 再往下」，因为这类脚本的失败模式是**静默丢数据**，不是报错。

---

## 隐私

仓库里的所有实测记录已脱敏：学号、真实姓名、教师名、教室号、学校域名全部替换为占位符，实测结论和接口字段保持原样。

Cookie、session、下载的课件、生成的清单都不会进版本库（见 `.gitignore`），它们只存在于 `~/.workbuddy/cache/` 和你指定的输出目录。

## 使用边界

这些工具的设计前提是**访问你本人有权限的内容，用于个人学习**：备份自己的课件、整理自己的作业、复习自己的课程、导出自己的课表。

不绕过权限、不破解、不批量传播他人内容、不替代你完成课业。平台条款和学校规定请自行确认。

## License

[MIT](LICENSE)
